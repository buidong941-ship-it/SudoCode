import time

from core.config import settings
from harness import planner_table as T
from harness.request_state import _parent
from harness.order_conditions import _ref_of
from harness.planning.catalog import OP_ACTION_VI, ORDER_GOAL_DONE, PRICE_ASKS
from harness.planning.changes import _try_ext_cancel
from harness.planning.cost import step_cost


def _ask_suspended(t, sus):
    """V50 (16/11): lượt vừa TREO binding địa chỉ vì xung đột (request_state._conflict_check) → hỏi lại cho đúng chỗ:
      - đúng MỘT request bị treo, đơn đích đã rõ và thuộc khách → hỏi địa chỉ mới cho ĐÚNG đơn đó (ask_address + address_change
        {order_id, product}); ghi Ý ĐỊNH hỏi bằng note_question — chỉ thành câu hỏi đã gửi khi câu cuối có ask_address (set_proposal);
      - nhiều request bị treo / chưa rõ đơn → hỏi xác định đơn trước (ask_which_order), không tự chọn request để hỏi địa chỉ.
    Không gắn / phục hồi binding, không ghi, không đổi kiểm quyền. Lượt đã có cập nhật địa chỉ → không thêm gì. → nhật ký | None."""
    from harness.request_state import known_orders
    c, s = t.c, t.s
    if "address_updated" in c.goals:
        return None
    orders = {o["order_id"]: o for o in known_orders(s)}
    oids = [(r.get("target") or {}).get("order_id") for r in sus]
    if len(sus) == 1 and oids[0] in orders:
        r, oid = sus[0], oids[0]
        c.facts["address_change"] = {"order_id": oid, "product": s._order_products(orders[oid])}
        if "ask_address" not in c.goals:
            c.goals.append("ask_address")
        s.reqs.note_question(r, "address", s.turn_no)
        return {"why": "address_suspended", "id": r["id"], "order_id": oid, "goals": ["ask_address"]}
    pick = [o for k, o in orders.items() if k in oids] or list(orders.values())[-5:]
    if not pick:
        return None
    c.facts["which_orders"] = [{"order_id": o["order_id"], "product": s._order_products(o)} for o in pick]
    c.facts["which_orders_action"] = OP_ACTION_VI.get("change_order_address")
    if "ask_which_order" not in c.goals:
        c.goals.append("ask_which_order")
    return {"why": "address_suspended_multi", "ids": [r["id"] for r in sus], "goals": ["ask_which_order"]}


def _save_profile_address(t):
    """v6p11: phạm vi profile_default đã được DeepSeek + JEV xác nhận → ghi slot address vào hồ sơ NGAY (trước khi dựng câu) để câu trả
    lời chỉ nói đã ghi nhận khi ghi thành công hoặc giá trị trùng giá trị đã lưu; lỗi ghi → contract_error, không báo đã lưu."""
    c, s = t.c, t.s
    ap = getattr(s.reqs, "address_profile", None)
    if not ap or ap.get("turn") != s.turn_no or ap.get("done"):
        return
    ap["done"] = True
    addr = ((s.u_turn or {}).get("slots") or {}).get("address")
    prev = getattr(s.reqs, "prev_address", None) if settings.write_path_gate else None
    if not addr and prev and prev.get("turn") == s.turn_no - 1:
        addr = prev["value"]
    cid = (s.customer or {}).get("customer_id")
    if not addr:
        c.goals += [g for g in ("ask_address",) if g not in c.goals]
        return
    try:
        if not cid:
            raise RuntimeError("no_customer")
        w = s.mem.write_fact(cid, "address", addr, f"{s.call_name}#turn{s.turn_no}", s.session_id, s.today)
        if isinstance(w, dict) and w.get("error"):
            raise RuntimeError(str(w["error"])[:80])
    except Exception as e:                                    # noqa: BLE001 — ghi hỏng: không được báo đã lưu
        s._addr_profile_result = {"ok": False, "error": f"{type(e).__name__}:{str(e)[:80]}"}
        c.goals += [g for g in ("contract_error",) if g not in c.goals]
        return
    if w:
        s._addr_profile_writes = list(getattr(s, "_addr_profile_writes", None) or []) + [w]
    s._addr_profile_result = {"ok": True, "changed": bool(w)}
    s.known["address"] = addr
    c.facts["address_saved_profile"] = {"address": addr}
    c.goals += [g for g in ("address_saved_profile",) if g not in c.goals]


def apply_order_gate(t):
    """F8 (13/11, B2): yêu cầu đặt của khách bị cổng request_state chặn ở lượt này (request_state.order_gate) → không ghi gì;
    thêm đúng một câu xin xác nhận:
      - intent_only        → confirm_order nêu đúng mẫu (đối tượng yêu cầu / mẫu nhắc trong lượt / mẫu đang bàn);
      - price_unconfirmed  → khối báo giá THẬT (tool) + confirm_new_price; không nhắc lại số tiền khách tự nêu;
      - pseudo_system      → không thêm gì (câu tự xưng hệ thống không là xác nhận; trả lời theo các khối đã có).
    Không gọi tool ghi. Chỉ đọc giá khi khối báo giá chưa có và còn ngân sách tool. → nhật ký (trace) hoặc None."""
    from harness.tools import product_name
    c, s = t.c, t.s
    if settings.address_scope_gate:
        _save_profile_address(t)
    g = getattr(s.reqs, "order_gate", None)
    og = getattr(s.reqs, "op_gate", None)
    if settings.planner_variant == "b2_jev" and not g and (og is None or og.get("kind") == "change_order_address") \
            and not s.reqs.hold:
        sus = s.reqs.suspended_in_turn()
        if sus:
            log = _ask_suspended(t, sus)                 # V50: hỏi lại đúng request vừa bị treo, trước nhánh ask_repeat của op_gate
            if log:
                return log
    if not g and og:
        held = getattr(s.reqs, "held_candidate", None) or {}
        if og.get("why") == "jev_hold" and held.get("kind") == "exchange" and held.get("turn") == s.turn_no:
            t.variant_refs()
            oid = (held.get("target") or {}).get("order_id")
            ref = next((k for k, v in t.vrefs.items() if v["order_id"] == oid), None)
            if ref:
                sku = t.vrefs[ref]["sku"]
                if sku not in t.stock and t.tool_calls < settings.b2_max_tool_calls:
                    t.run("read_stock", None, ref, "held_exchange_evidence")
                stock = t.stock.get(sku) or {}
                c.facts["held_exchange"] = {"order_id": oid, "product": product_name(sku)}
                if stock.get("in_stock") is False:
                    c.facts["quote"] = {"sku": sku, "name": product_name(sku)}
                    c.facts["restock_expected"] = stock.get("restock_expected")
                    c.goals.append("out_of_stock")
                    if (held.get("on_unavailable") or {}).get("action") == "cancel":
                        s.handoff_task = {"action": "cancel", "order_id": oid,
                                          "evidence": held["on_unavailable"]["evidence"]}
                        if not _try_ext_cancel(t, oid):
                            T.h_cancel_request(c, None)
                    return {"why": "held_exchange_out_of_stock", "sku": sku, "goals": c.goals}
                c.goals.append("exchange_hold")
                return {"why": "held_exchange", "sku": sku, "goals": ["exchange_hold"]}
        # V44 (15/11): yêu cầu đổi / trả / đổi địa chỉ thiếu căn cứ (đồng ý ngầm, không có động từ thao tác, lời kể, câu hỏi, điều
        # kiện chưa rõ) → không ghi, xin khách nói rõ lại
        if not any(x in c.goals for x in ORDER_GOAL_DONE) and "ask_repeat" not in c.goals:
            c.goals.append("ask_repeat")
        return {"why": f"op:{og['why']}", "kind": og["kind"], "goals": ["ask_repeat"]}
    if not g and getattr(c, "all_unconfirmed", None):
        # C1 (15/11): thêm giỏ nhắm "ALL" → không đổi giỏ, xin xác nhận đúng các món
        g = {"why": "all_unconfirmed", "target": {"type": "product", "skus": tuple(c.all_unconfirmed)}}
    if not g:
        return None
    log = {"why": g["why"], **({"stated_vnd": g["stated_vnd"]} if g.get("stated_vnd") else {})}
    if g["why"] == "pseudo_system":
        return log
    held = getattr(s.reqs, "held_candidate", None) or {}
    if g["why"] == "jev_hold" and held.get("condition"):
        c.facts["condition"] = {"type": held["condition"].get("type"), "text": held["condition"].get("span")}
        c.goals.append("condition_pending")
        return {**log, "goals": ["condition_pending"]}
    if g["why"] == "jev_hold":
        c.goals.append("ask_repeat")
        return {**log, "goals": ["ask_repeat"]}
    if any(x in c.goals for x in ORDER_GOAL_DONE):
        return {**log, "skipped": "order_goal_present"}
    if g["why"] == "target_ambiguous":
        # V42 (15/11): câu đặt không nêu món, nhiều đối tượng hợp lý → hỏi rõ + liệt kê lựa chọn (goal có sẵn ask_which_product);
        # KHÔNG đặt facts.proposal / confirm_order (không có đề nghị một giỏ do hệ thống đoán)
        names = [product_name(x) for x in (g.get("options") or [])][:4]
        c.facts["which_products"] = names
        if "ask_which_product" not in c.goals:
            c.goals.append("ask_which_product")
        log.update(goals=["ask_which_product"], options=names)
        return log
    skus = list((g.get("target") or {}).get("skus") or ()) \
        or list(dict.fromkeys(_parent(x) for x in (getattr(s, "turn_mentioned", None) or []) if x)) \
        or ([_parent(s.focus)] if s.focus else [])
    made = {_parent(x) for o in getattr(s, "orders_created", None) or [] for x in (o.get("skus") or [o.get("sku")]) if x}
    if g["why"] == "intent_only" and made and (not skus or set(skus) <= made):
        # câu bổ sung thanh toán / địa chỉ sau khi đơn của mẫu đó đã tạo trong cuộc: không xin xác nhận đặt lại
        return {**log, "skipped": "order_exists_in_call"}
    if g["why"] == "price_unconfirmed":
        if skus and (c.facts.get("quote") or {}).get("sku") is None and t.tool_calls + 2 <= settings.b2_max_tool_calls:
            t.run("read_quote", None, _ref_of(t, skus[0]), "order_gate")
        if (c.facts.get("quote") or {}).get("final_price_vnd") and "quote" not in c.goals:
            c.goals.append("quote")
        c.goals.append("confirm_new_price")
    else:
        c.facts["proposal"] = {"names": [product_name(x) for x in skus], "skus": skus}
        c.goals.append("confirm_order")
    log["goals"] = [x for x in ("quote", "confirm_new_price", "confirm_order") if x in c.goals]
    log["skus"] = skus
    return log


OPENING_FOCUS_STOPS = ("finish", "clarify")    # chỉ sau khi vòng Jev kết thúc bình thường


def apply_opening_focus(t, stop=None):
    """TA1 (14/11, duyệt): lượt đầu khách quay lại nêu ĐÚNG MỘT mẫu khác mẫu đã tư vấn (c.opening_switch do h_opening_returning
    đặt từ parser catalog) → lượt phải nói về CHÍNH mẫu đó: chưa có báo giá của mẫu đó trong lượt thì đọc giá + kho bằng tool,
    thêm goal quote. KHÔNG gọi tool khi vòng đã dừng cứng (ngân sách / deadline / lỗi / tuple sai / phần dừng _halt) hoặc đã quá
    deadline; không vượt trần tool. Không đoán ý khách; không ghi gì."""
    c = t.c
    sku = getattr(c, "opening_switch", None)
    if not sku:
        return None
    par = _parent(sku)
    log = {"sku": par}
    q = c.facts.get("quote") or {}
    if q.get("sku") and _parent(q["sku"]) == par:
        log["skipped"] = "quote_present"
    elif getattr(t, "halting", False) or stop not in OPENING_FOCUS_STOPS:
        log["skipped"] = f"hard_stop:{stop}" if not getattr(t, "halting", False) else "halting"
        return log
    elif time.perf_counter() - t.t0 > settings.b2_deadline_s:
        log["skipped"] = "deadline"
        return log
    elif t.tool_calls + step_cost(t, "read_quote", None, par) <= settings.b2_max_tool_calls:
        t.run("read_quote", None, _ref_of(t, sku), "opening_focus")
        q = c.facts.get("quote") or {}
        if not (q.get("sku") and _parent(q["sku"]) == par):
            log["skipped"] = "quote_unavailable"
            return log
    else:
        log["skipped"] = "tool_budget"
        return log
    if q.get("final_price_vnd") and "quote" not in c.goals:
        c.goals.append("quote")
    return log


def _cart_conditional_promo(name):
    """Tên chương trình (như _cart_facts ghi) là KM phụ thuộc THÀNH PHẦN GIỎ (vd AIR-2ND-50: từ 2 máy lọc không khí cùng đơn)."""
    from harness.tools import mt
    pr = next((x for x in mt.PROMOS if x.get("name") == name), None)
    return bool(pr) and (pr.get("type") == "percent_second_item" or bool((pr.get("conditions") or {}).get("min_qty")))


def reconcile_price_context(t):
    """Trước khi render câu trả lời có giỏ (cart_total): đối chiếu bằng chứng giá MUA RIÊNG (get_quote) với giá TRONG GIỎ
    (quote_order) của cùng mẫu — không để hai giá khác nhau đứng cạnh nhau mà không nói điều kiện:
      - dòng giỏ có KM phụ thuộc thành phần giỏ → ghi kèm tên chương trình (price_note);
      - món đã trong giỏ không trình bày là "mẫu khác" (alternative_quote): khách không hỏi giá → bỏ (dòng giỏ đã có giá);
        khách hỏi giá → giữ, ghi rõ là giá mua riêng;
      - khối báo giá của món trong giỏ: khách không hỏi giá → bỏ goal quote (dòng giỏ thay); hỏi giá mà giá riêng khác giá
        trong giỏ → ghi rõ "mua riêng".
    Chỉ đổi cách trình bày bằng chứng đã đọc (không gọi tool, không đổi giỏ / giá). → nhật ký (trace) hoặc None."""
    c = t.c
    cart = c.facts.get("cart")
    if "cart_total" not in c.goals or not isinstance(cart, dict) or not cart.get("items"):
        return None
    log = {"cart": [i.get("sku") for i in cart["items"]], "noted": [], "dropped": [], "labeled_standalone": []}
    in_cart, cart_prices = set(), {}
    items = []
    for i in cart["items"]:
        par = _parent(i.get("sku")) if i.get("sku") else None
        if par:
            in_cart.add(par)
            cart_prices.setdefault(par, set()).add(i.get("final_price_vnd"))
        conds = [n for n in i.get("promo_names") or [] if _cart_conditional_promo(n)]
        if conds:
            i = {**i, "price_note": "; ".join(conds)}
            log["noted"].append(i.get("sku"))
        items.append(i)
    c.facts["cart"] = {**cart, "items": items}
    asked = bool(set(t.asks()) & set(PRICE_ASKS))
    for key, goal in (("alternative", "alternative_quote"), ("quote", "quote")):
        v = c.facts.get(key)
        if not isinstance(v, dict) or goal not in c.goals or _parent(v.get("sku")) not in in_cart:
            continue
        differs = any(p != v.get("final_price_vnd") for p in cart_prices.get(_parent(v.get("sku")), ()))
        if not asked:
            c.goals.remove(goal)
            if key == "alternative":
                c.facts.pop("alternative", None)
            log["dropped"].append({"goal": goal, "sku": v.get("sku"), "why": "in_cart_no_price_ask"})
        elif differs or key == "alternative":
            c.facts[key] = {**v, "price_context": "standalone"}
            log["labeled_standalone"].append({"goal": goal, "sku": v.get("sku")})
    t.price_context = log
    return log
