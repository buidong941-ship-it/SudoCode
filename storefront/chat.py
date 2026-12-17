"""Web presentation adapter. Never invokes legacy CRM, call memory or demo write tools.

Existing SudoCode Router, aliases, money parser, Generator and guardrails are reused
without patches; commerce is the single source of truth, including checkout and auth.
The LLM only sees a whitelisted, public product plan (never raw Web chat or an order).
"""
from __future__ import annotations

import os
import re
import secrets
from urllib.parse import quote

from flask import Blueprint, current_app, jsonify, request, session

from core.llm.generator import Generator
from core.llm.router import Router
from harness.guardrails import check
from harness.textnorm import find_money, fold
from harness.tools import find_products
from . import commerce

chat_bp = Blueprint("store_chat", __name__)

# Match catalog slugs, not hard-coded recommendations; short phrases map to browsing filters.
_GROUPS = (
    ("gia-dung/may-loc-khong-khi", ("may loc khong khi", "loc khong khi", "may loc bui")),
    ("gia-dung/may-loc-nuoc", ("may loc nuoc", "loc nuoc")),
    ("gia-dung/noi-chien", ("noi chien",)),
    ("gia-dung/quat", ("quat",)),
    ("thoi-trang/giay", ("giay",)),
    ("thoi-trang/ao-khoac", ("ao khoac", "ao phao")),
    ("gia-dung/phu-kien", ("loi loc", "mang loc")),
    ("me-be", ("me va be", "me be", "xe day", "binh sua", "ghe o to", "may hut sua", "may ham sua", "tiet trung")),
)
_STOP = set("toi muon xem dang cho hoi hay can tu van tim mua goi y nen nao loai mau mot tam khoang ngan sach phong gia phu hop cung em minh nhe vay con hang co khong se muon chon cac sp san pham gia bao nhieu duoi tren trong cho tam cua so sanh xem la nhu the gia giua va voi them".split())
_CONTEXT_KEY = "shop_telesale_catalog"
_STATUS = {"created":"chờ xác nhận", "pending":"chờ xác nhận", "placed":"chờ xác nhận",
           "confirmed":"đã xác nhận", "processing":"đang xử lý", "packed":"đã đóng gói",
           "packing":"đang đóng gói", "shipping":"đang giao", "shipped":"đang giao",
           "delivered":"đã giao", "cancelled":"đã hủy", "canceled":"đã hủy",
           "completed":"hoàn tất", "pending_confirmation":"chờ xác nhận", "preparing":"đang chuẩn bị"}


def _reply(text, *, cards=None, actions=None, mode="commerce", tools=None, **more):
    return jsonify({"reply":text, "text":text, "cards":cards or [], "actions":actions or [],
                    "mode":mode, "tools":tools or [], **more})


def _action(label, path):
    return {"label":label, "url":path}


def _money_limit(msg, norm):
    found = find_money(msg)
    if found:
        return found[-1][2]
    # Spoken/ASCII spelling when the original parser cannot see accented Vietnamese.
    m = re.search(r"(?<![\d.,])(\d+(?:[,.]\d+)?)\s*(trieu|tr|k|nghin|ngan)(?!\w)", norm)
    return int(float(m.group(1).replace(",", ".")) * (10**6 if m.group(2) in ("trieu", "tr") else 1000)) if m else None


def _catalog_selection(msg, context_sku):
    """Rank public records, not text hallucinated by the model. Save only product choices."""
    norm = fold(msg)
    old = session.get(_CONTEXT_KEY) or {}
    items = [p for p in commerce.list_products() if p.get("active", True)]
    sku_map = {p["sku"]:p for p in items}
    mentioned = list(dict.fromkeys(s for s in find_products(msg) if s in sku_map))
    explicit_mentions = bool(mentioned)
    # Allow an admin-added product name / SKU without editing the original product lexicon.
    for p in items:
        if fold(p["name"]) in norm or fold(p["sku"]) in norm:
            if p["sku"] not in mentioned:
                mentioned.append(p["sku"])
                explicit_mentions = True
    old_skus = [s for s in old.get("skus", []) if s in sku_map]
    pointing = re.search(r"\b(mau|san pham|cai|loai) (?:thu |so )?(hai|ba|mot|dau|nhat|[123])\b", norm)
    if not mentioned and pointing:
        ix = {"hai":1, "ba":2, "mot":0, "dau":0, "nhat":0, "1":0, "2":1, "3":2}[pointing.group(2)]
        if ix < len(old_skus): mentioned = [old_skus[ix]]
    category = next((cat for cat, tags in _GROUPS if any(re.search(r"(?<!\w)"+re.escape(t)+r"(?!\w)", norm) for t in tags)), None)
    area_m = re.search(r"(\d{1,3})\s*(?:m2|met vuong)\b", norm.replace("²","2"))
    area = int(area_m.group(1)) if area_m else None
    lock = bool(re.search(r"\b(khoa tre em|tre nho|em be|con nho|tre em)\b", norm))
    cap = _money_limit(msg, norm)
    compare = bool(re.search(r"so sanh|khac nhau|hai mau|hai loai", norm))
    # Continuations are scoped to a catalog category, never to identity claims.
    prev_category = old.get("category")
    if not category and (area or lock) and not mentioned:
        category = "gia-dung/may-loc-khong-khi"
    changing = bool(category and category != prev_category)
    if not category and not mentioned and prev_category and (cap or compare or re.search(r"re hon|cao hon|mau nay|con mau", norm)):
        category = prev_category
    inherit = bool(category == prev_category and not changing and not explicit_mentions)
    if inherit:
        area = area or old.get("area")
        lock = lock or old.get("lock", False)
        cap = cap or old.get("cap")
    if not mentioned and not category and not cap and context_sku in sku_map and (
        compare or re.search(r"mau nay|san pham nay|bao hanh|con hang|gia bao nhieu|tinh nang", norm)
    ):
        mentioned = [context_sku]
    elif not mentioned and old_skus and not category and not cap and (
        compare or re.search(r"mau nay|con hang|bao hanh|gia bao nhieu|tinh nang", norm)
    ):
        mentioned = old_skus[:2 if compare else 1]
    specified_brands = {fold(p.get("brand","")) for p in items if p.get("brand") and re.search(r"(?<!\w)"+re.escape(fold(p["brand"]))+r"(?!\w)",norm)}
    subtype = next((t for t in ("chay bo","trekking","sneaker","ao phao","xe day","binh sua","ghe o to","may hut sua","may ham sua","tiet trung") if t in norm),None)
    terms = [t for t in re.findall(r"[a-z0-9]+", norm) if len(t) > 1 and t not in _STOP]
    candidates = []
    for p in items:
        sku, attr = p["sku"], p.get("attributes") or {}
        if attr.get("discontinued") and sku not in mentioned: continue
        if mentioned and sku not in mentioned: continue
        if category and not p["category"].startswith(category): continue
        if area and int(attr.get("room_area_m2") or 0) < area: continue
        if lock and p["category"].startswith("gia-dung/may-loc-khong-khi") and not attr.get("child_safe_lock"): continue
        if not mentioned and int(p.get("stock") or 0) <= 0: continue
        name_words = set(re.findall(r"[a-z0-9]+", fold(p["name"]+" "+p.get("brand",""))))
        matches = len(set(terms) & name_words)
        if not (category or mentioned or cap or matches): continue
        if not mentioned and specified_brands and fold(p.get("brand","")) not in specified_brands: continue
        if not mentioned and subtype and subtype not in fold(p["name"]): continue
        # Query pricing before comparing budgets (promotion may bring the SKU below the cap).
        pricing = commerce.quote_product(sku)
        price = pricing.get("final_price_vnd") if isinstance(pricing, dict) else None
        if price is None: continue
        if cap and price > cap: continue
        score = (mentioned.index(sku) if mentioned else 0, -matches, (attr.get("room_area_m2") or 0) - area if area else 0, price, sku)
        candidates.append((score,p,pricing))
    picks = sorted(candidates, key=lambda row: row[0])[:3]
    if picks:
        session[_CONTEXT_KEY] = {"category":category or picks[0][1]["category"], "area":area, "lock":lock,
                                 "cap":cap, "skus":[p["sku"] for _,p,_ in picks]}
    return picks, (category or mentioned or cap or area), compare


def _card(p, q):
    attr = p.get("attributes") or {}
    facts = []
    if attr.get("room_area_m2"): facts.append(f"Phòng đến {attr['room_area_m2']} m²")
    if attr.get("child_safe_lock"): facts.append("khóa trẻ em")
    if attr.get("warranty_months"): facts.append(f"bảo hành {attr['warranty_months']} tháng")
    if not facts and attr.get("features"): facts.append(str(attr["features"])[:100])
    art = {"may-loc-khong-khi":"air","may-loc-nuoc":"water","noi-chien":"fryer","quat":"fan","giay":"shoe","ao-khoac":"coat","me-be":"baby"}.get(p["category"].split("/")[-1],"accessory")
    return {"sku":p["sku"], "title":p["name"], "price":q["final_price_vnd"], "image_url":p.get("image_url") or f"/static/media/{art}.svg",
            "illustration":not bool(p.get("image_url")),
            "url":"/products/"+quote(p["sku"],safe=""), "stock":p["stock"], "reason":" · ".join(facts) or p.get("brand",""),
            "has_variants":bool(p.get("variants")), "category":p["category"]}


def _say(card, q):
    # Same product generator / guardrails as the existing agent, with a read-only web plan.
    # User utterance & personal/order fields are deliberately not included in model calls.
    provider = current_app.config.get("STOREFRONT_CHAT_BACKEND") or os.getenv("STOREFRONT_CHAT_BACKEND", "offline")
    if provider not in ("offline","deepseek","qwen"): provider = "offline"
    facts = {"quote":{"name":card["title"], "final_price_vnd":card["price"], "list_price_vnd":q["list_price_vnd"],
                      "in_stock":card["stock"]>0, "ask_topics":["stock"], "price_context":"standalone",
                      "promo_names":[a["promo_code"] for a in q.get("applied_promos",[]) if a.get("discount_vnd",0)>0]}}
    plan = {"goals":["recommend"], "facts":facts, "question_slot":None}
    fallback = Generator("offline").generate(plan)[0]
    if provider == "offline":
        return fallback, "catalog"
    try:
        gen = Generator(provider)
        text, _, _, _ = gen.generate(plan)
        if (not gen.fill_problems and not check(text, {card["price"], q["list_price_vnd"]}, goals=plan["goals"])
            and text != fallback):
            return text, provider
    except Exception:
        # Do not log customer text, raw provider payloads or credentials.
        current_app.logger.info("Telesale product generator unavailable; using catalog rendering.")
    return fallback, "catalog"


def _my_orders(message):
    if not commerce.current_user():
        return _reply("Để xem đơn, bạn đăng nhập bằng tài khoản đã mua hàng nhé.",actions=[_action("Đăng nhập", "/account")])
    orders = commerce.customer_orders()
    if not orders:
        return _reply("Tài khoản này chưa có đơn hàng.",actions=[_action("Xem cửa hàng","/")],tools=["order.status"])
    # Never use an identifier supplied by the browser to load an unscoped order.
    ids = re.findall(r"\b(?:SC|SO|ORD)-[A-Z0-9-]{3,}\b", message.upper())
    o = next((row for row in orders if str(row.get("order_id") or row.get("id")).upper() in ids), None) if ids else orders[0]
    if not o:
        return _reply("Không tìm thấy đơn này trong tài khoản của bạn.",actions=[_action("Đơn của tôi","/orders")],tools=["order.status"])
    number = o.get("order_id") or o.get("id")
    raw = o.get("status", "")
    state = _STATUS.get(raw, "đang được cập nhật")
    label = "Đơn của bạn" if ids else "Đơn gần nhất của bạn"
    return _reply(f"{label} là {number}: {state}. Bạn có thể xem các đơn còn lại tại đây.",
                  actions=[_action("Đơn của tôi","/orders")],tools=["order.status"])


@chat_bp.post("/api/chat")
def chat():
    token = request.headers.get("X-CSRF-Token")
    if token and (not token.isascii() or not secrets.compare_digest(token,session.get("csrf",""))):
        return jsonify(error="csrf", message="Phiên đã thay đổi. Vui lòng tải lại trang."),403
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify(error="invalid_message", message="Vui lòng gửi một tin nhắn văn bản."), 400
    msg = body.get("text", body.get("message"))
    if not isinstance(msg,str) or not msg.strip() or len(msg)>900:
        return jsonify(error="invalid_message",message="Tin nhắn cần từ 1 đến 900 ký tự."), 400
    msg=msg.strip(); norm=fold(msg)
    # Offline routing does not transmit raw web utterances or access CallSession customer bindings.
    intent=Router("rules").route(msg,{})["intent"]
    if re.search(r"\b(?:gia von|gia nhap|nha cung cap|du lieu noi bo|don cua nguoi khac)\b",norm):
        return _reply("Mình chỉ có thể tư vấn theo thông tin bán hàng công khai và đơn thuộc tài khoản của bạn.")
    if re.search(r"yeu cau (?:ho tro |goi lai )?(?:da gui|cua toi|cua minh)|kiem tra yeu cau",norm):
        if not commerce.current_user():
            return _reply("Bạn đăng nhập để xem các yêu cầu do tài khoản của mình đã gửi.",actions=[_action("Đăng nhập","/account")])
        from .chat_support import own_requests
        recent=own_requests()
        if not recent: return _reply("Tài khoản này chưa gửi yêu cầu gọi lại hoặc chuyển nhân viên.",tools=["support.status"])
        labels={"open":"chờ tiếp nhận","assigned":"đang xử lý","resolved":"đã xử lý"}
        lines=[r["id"]+" · "+("Gọi lại" if r["kind"]=="callback" else "Hỗ trợ")+" · "+labels[r["status"]] for r in recent[:3]]
        return _reply("Yêu cầu gần nhất của bạn:\n"+"\n".join(lines),tools=["support.status"])
    if intent=="order_status" or re.search(r"don (?:hang )?(?:cua toi|cua minh|cua em|dang o dau)|kiem tra don|tra don|tra cuu don",norm):
        return _my_orders(msg)
    add_request = bool(re.search(r"them .*(?:vao )?gio|them vao gio",norm))
    if add_request and (find_products(msg) or isinstance(session.get(_CONTEXT_KEY),dict)):
        focus=session.get(_CONTEXT_KEY) or {}
        picks,_,_=_catalog_selection(msg,None)
        if not picks and focus.get("skus"):
            p=commerce.get_product(focus["skus"][0])
            if p and p.get("active"): picks=[((),p,commerce.quote_product(p["sku"]))]
        if picks:
            return _reply("Bạn chọn phiên bản hoặc bấm Thêm vào giỏ trên đúng thẻ bên dưới. Chưa tạo đơn hàng.",cards=[_card(p,q) for _,p,q in picks],actions=[_action("Xem giỏ","/cart")],tools=["catalog.search","pricing.get_quote"])
    if intent=="place_order" or re.search(r"(?:dat|chot|len) (?:hang|don)(?: giup)?|thanh toan|dat giup|mua giup|them vao gio|xem gio",norm):
        cart=commerce.current_cart()
        if cart.get("items"):
            rows = cart["items"]
            summary = "; ".join(f'{i["qty"]} × {i["name"]}' for i in rows[:3])
            if len(rows)>3: summary += f" và {len(rows)-3} dòng khác"
            return _reply(f"Giỏ đang có: {summary}. Vào thanh toán để xem báo giá COD và tự xác nhận; chưa có đơn nào được tạo.",
                          actions=[_action("Kiểm tra và xác nhận COD","/checkout"),_action("Xem giỏ","/cart")],tools=["cart.read"])
        return _reply("Giỏ của bạn đang trống. Bạn chọn sản phẩm rồi bấm “Thêm vào giỏ”; mình sẽ dùng đúng giỏ đó khi thanh toán.",actions=[_action("Khám phá sản phẩm","/")],tools=["cart.read"])
    if intent in ("callback","out_of_scope") or re.search(r"nhan vien|goi lai|tong dai|chuyen nguoi",norm):
        kind="callback" if intent=="callback" or "goi lai" in norm else "handoff"
        if not commerce.current_user():
            return _reply("Bạn đăng nhập để gửi yêu cầu cho nhân viên. Mình chưa đặt lịch hoặc chuyển thông tin cho ai.",actions=[_action("Đăng nhập","/account")])
        label="gọi lại" if kind=="callback" else "hỗ trợ"
        return _reply(f"Bạn có thể gửi yêu cầu {label} cho nhân viên cửa hàng. Mình chỉ ghi vào hàng đợi sau khi bạn xác nhận; không tự gọi điện hoặc chuyển cuộc trò chuyện.",
                      form={"type":"support_request","kind":kind},actions=[_action("Đơn của tôi","/orders")])
    if intent=="order_change":
        return _reply("Không có đơn nào bị thay đổi. Vui lòng mở đúng đơn trong tài khoản để xem các thao tác đang được hỗ trợ.",actions=[_action("Xem đơn của tôi","/orders")])
    if intent=="meta":
        return _reply("Mình là trợ lý mua sắm tự động của cửa hàng, không phải nhân viên trực tổng đài. Mình không thể tự đổi thông tin tài khoản.")
    if intent=="negotiate":
        return _reply("Mình không thể tự đổi giá. Bạn có thể hỏi giá của một mã hàng; số cuối cùng được tính lại cùng ưu đãi đủ điều kiện ở bước xác nhận.")
    if intent=="policy_question" and re.search(r"doi tra|hoan tien|doi hang",norm):
        return _reply("Chính sách BTC cho phép yêu cầu đổi/trả trong 7 ngày kể từ ngày nhận, với hàng đủ điều kiện. Một số sản phẩm vệ sinh đã bóc seal không áp dụng. Gia dụng và mẹ & bé bị lỗi nhà sản xuất có quy định đổi mới riêng.",
                      actions=[_action("Đơn của tôi","/orders")],tools=["policy.lookup"])
    ctx=body.get("context"); sku=ctx.get("sku") if isinstance(ctx,dict) else None
    if not isinstance(sku,str) or len(sku)>100: sku=None
    picks, constrained, compare=_catalog_selection(msg,sku)
    if not picks:
        if constrained:
            return _reply("Mình chưa tìm được mẫu khớp các tiêu chí và giá hiện tại. Bạn có thể nới ngân sách, đổi nhóm sản phẩm hoặc hỏi bằng tên mẫu cụ thể.",mode="catalog",tools=["catalog.search","pricing.get_quote","inventory.check"])
        return _reply("Mình có thể tìm và so sánh sản phẩm có thật, kiểm tra giá/tồn hoặc tra đơn của bạn. Bạn đang tìm sản phẩm nào và khoảng ngân sách bao nhiêu?",mode="catalog")
    cards=[_card(p,q) for _,p,q in picks]
    if "bao hanh" in norm:
        lines=[f'{p["name"]}: {p["attributes"]["warranty_months"]} tháng' for _,p,_ in picks if p.get("attributes",{}).get("warranty_months")]
        text=("Theo catalog BTC, thời hạn bảo hành: " + "; ".join(lines) + ".") if lines else "Catalog chưa ghi thời hạn bảo hành cho mẫu này."
        mode="catalog"
    elif compare and len(cards)>1:
        text="Đây là các mẫu để so sánh. Giá là báo cho một sản phẩm; bạn xem thông số và tình trạng từng mẫu ngay trên thẻ."
        mode="catalog"
    else:
        text,mode=_say(cards[0],picks[0][2])
    return _reply(text,cards=cards,mode=mode,tools=["catalog.search","inventory.check","pricing.get_quote"])


from .chat_support import register_support
register_support(chat_bp)
