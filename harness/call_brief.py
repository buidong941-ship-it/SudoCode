"""Prepare session history and refresh quotes for returning customers."""
from datetime import date, datetime

from core.config import settings
from harness.tools import mt, product_name, public_view


def _ddmm(d):
    return f"{int(d[8:10])}/{int(d[5:7])}"


# Slot do agent tự ghi về những gì đã tư vấn/báo giá/đặt đơn ở phiên trước (tầng episodic); còn lại là profile của khách
EPISODIC_SLOTS = frozenset({"product_advised", "price_quoted_vnd", "promo_code", "promo_expiry", "product_chosen",
                            "order_id", "variant_sku", "estimated_delivery"})


def _mem_layers(facts):
    """Ablation MEM_ABLATE (mặc định rỗng → trả nguyên): profile = bỏ fact về khách; episodic = bỏ fact về phiên trước.
    ttl / supersede xử lý trong Memory.current_facts."""
    # v6p12: exchanges:<mã đơn> là sổ đếm nội bộ cho fee_free, không phải thông tin về khách → không vào known / brief / prompt
    facts = {k: v for k, v in facts.items() if k != "phone_claim" and not k.startswith("exchanges:")}
    ablate = settings.mem_ablate
    if "profile" in ablate:
        facts = {k: v for k, v in facts.items() if k in EPISODIC_SLOTS}
    if "episodic" in ablate:
        facts = {k: v for k, v in facts.items() if k not in EPISODIC_SLOTS}
    return facts


def _next_action(last, blockers, open_q, orders, advised, stale):
    if open_q:
        return "trả lời câu khách hỏi lần trước chưa có câu trả lời: " + "; ".join(open_q[:2])
    pending = [o for o in orders if o.get("status") not in ("delivered", "cancelled", "returned")]
    if pending:
        return f"hỏi khách cần hỗ trợ gì với đơn {pending[-1]['order_id']} ({pending[-1].get('status')})"
    if blockers:
        return "xác nhận tiếp nối, giải quyết rào cản rồi chốt"
    if advised:
        return ("báo lại giá hiện tại vì có thay đổi, rồi chốt" if stale else "xác nhận tiếp nối mẫu đã tư vấn rồi chốt")
    if last:
        return "hỏi nhu cầu mới, không hỏi lại thông tin đã có trong profile_facts"
    return None


SEED_TRANSIENT = ("blocker", "callback_requested", "self_name", "competitor_price_vnd")
# BTC 11/2026 (2.2): tên field của seed_history.facts khác tên slot bộ nhớ của nhóm. Chỉ ánh xạ field BTC đã công bố; field trùng
# tên slot dùng thẳng; field lạ → bỏ + ghi log (không đoán), summary vẫn được trích như cũ.
SEED_FIELD_ALIASES = {"interest_sku": "product_advised"}
SEED_INT_SLOTS = ("room_area_m2", "budget_vnd", "household_size", "price_quoted_vnd", "competitor_price_vnd")
SEED_BOOL_SLOTS = ("has_children",)
SEED_SKU_SLOTS = ("product_advised", "owned_product", "unresolved_order_sku")


def _seed_value(slot, value):
    if slot in SEED_INT_SLOTS:
        return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None
    if slot in SEED_BOOL_SLOTS:
        return value if isinstance(value, bool) else None
    if slot in SEED_SKU_SLOTS:
        return value if isinstance(value, str) and mt._parent(value)[0] else None
    return value.strip() if isinstance(value, str) and value.strip() else None


def _seed_facts(raw, session_date):
    """→ ([(as_of, slot, value)], [lý do bỏ]). as_of thiếu / sai định dạng → ngày của phiên."""
    from harness.memory import TTL_DAYS
    out, bad = [], []
    for f in raw if isinstance(raw, list) else []:
        if not isinstance(f, dict):
            bad.append("not_object"); continue
        field = str(f.get("field") or "")
        slot = SEED_FIELD_ALIASES.get(field, field)
        if slot not in TTL_DAYS or slot in SEED_TRANSIENT:
            bad.append(f"unknown_field:{field[:40]}"); continue
        value = _seed_value(slot, f.get("value"))
        if value is None:
            bad.append(f"bad_value:{field[:40]}"); continue
        asof = str(f.get("as_of") or "")
        try:
            date.fromisoformat(asof)
        except ValueError:
            asof = session_date
        out.append((asof, slot, value))
    return out, bad


def build_brief(session):
    c = session.customer or {}
    cid = c.get("customer_id")
    past = session.mem.past_sessions(cid, session.session_id) if cid and "episodic" not in settings.mem_ablate else []
    facts = _mem_layers(session.mem.current_facts(cid, session.today, include_expired=True)) if cid else {}
    stale, advised = [], []
    for slot, fct in facts.items():
        if fct["expired"]:
            stale.append(f"{slot} đã quá hạn (ghi ngày {fct.get('expires_on')}) — chỉ hỏi xác nhận")
            session.known.pop(slot, None); session.expired[slot] = fct["value"]
    seen = set()
    for q in reversed(session.prev_quotes):
        if q["sku"] in seen or q["role"] not in ("advised", "chosen"):
            continue
        seen.add(q["sku"])
        now = public_view(session.tools.call("pricing.get_quote", sku=q["sku"], customer_phone=c.get("phone")))
        inv = session.tools.call("inventory.check", sku=q["sku"])
        active = bool(q["promo_code"]) and any(a["promo_code"] == q["promo_code"] for a in now.get("applied_promos", []))
        if q["promo_code"] and not active:
            stale.append(f"KM {q['promo_code']} báo cho {q['sku']} đã hết hạn")
        if now.get("final_price_vnd") != q["final_price_vnd"]:
            stale.append(f"giá {q['sku']} đổi {q['final_price_vnd']} → {now.get('final_price_vnd')}")
        if not inv.get("in_stock"):
            stale.append(f"{q['sku']} đang hết hàng")
        advised.append({"sku": q["sku"], "price_quoted_vnd": q["final_price_vnd"], "promo_code": q["promo_code"],
                        "promo_still_active": active if q["promo_code"] else None, "quoted_on": q["quoted_on"],
                        "current_price_vnd": now.get("final_price_vnd"), "in_stock_now": inv.get("in_stock")})
    last = past[-1] if past else None
    must_not_ask = sorted(k for k, v in facts.items() if not v["expired"])
    blockers = [session.known["blocker"]] if session.known.get("blocker") else []
    orders = []
    phone = c.get("phone") or session.phone
    if phone:
        for o in (session.tools.call("order.status", customer_phone=phone).get("orders") or []):
            orders.append({k: v for k, v in {"order_id": o.get("order_id"), "sku": o.get("sku"), "variant_sku": o.get("sku"), "status": o.get("status"),
                                             "lines": [{k: line[k] for k in ("sku", "qty", "price_vnd") if k in line} for line in o.get("lines") or []],
                                             "qty": o.get("qty"), "total_vnd": o.get("total_vnd"), "address": o.get("address"),
                                             "created_on": o.get("created_on") or o.get("date"),
                                             "estimated_delivery": o.get("estimated_delivery"),
                                             # BTC 11/2026: đơn nhiều dòng — `sku` cấp đơn chỉ là dòng đầu
                                             "items": session._order_products(o) if len(o.get("lines") or []) > 1 else None}.items() if v is not None})
    open_q = list((last or {}).get("open_questions") or [])
    opening = None
    if last and session.focus:
        opening = f"Dạ em chào {c.get('honorific')} {c.get('name') or ''}, hôm {_ddmm(last['started_on'])} bên em có tư vấn mẫu {product_name(session.focus)}."
    return {"customer_phone": c.get("phone") or session.phone, "customer_name": c.get("name"), "honorific": c.get("honorific"),
            "is_returning": bool(past), "n_previous_sessions": len(past),
            "last_session": {"session_id": last["session_id"], "date": last["started_on"], "channel": last["channel"],
                             "summary": last["summary"], "outcome": last["outcome"] or "khac"} if last else None,
            "profile_facts": {k: v["value"] for k, v in facts.items() if not v["expired"]},
            "products_advised": advised, "orders": orders, "open_blockers": blockers, "open_questions": open_q,
            "must_not_ask": must_not_ask, "stale_warnings": stale, "suggested_opening": opening,
            "suggested_next_action": _next_action(last, blockers, open_q, orders, advised, stale),
            "generated_at": datetime.now().isoformat(timespec="seconds"), "latency_ms": None,
            "precomputed_parts": ["sessions.summary", "facts"], "ambiguous_candidates": [x["name"] for x in session.candidates]}
