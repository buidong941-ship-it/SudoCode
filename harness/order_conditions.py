"""Evaluate customer conditions using evidence from the current turn."""
from core.config import settings
from harness.request_revision import _parent


def order_qty_for(s, r):
    """v6p4 (23/11): số lượng cho một yêu cầu một món. Yêu cầu chọn theo tiêu chí chỉ dùng số lượng gắn vào chính yêu cầu
    (selection.qty, có căn cứ nguyên văn), mặc định 1; không dùng số lượng tự do của lượt (H13-046). Yêu cầu khác giữ như v6."""
    if r.get("selection"):
        q = r["selection"].get("qty")
        return q if type(q) is int and 1 <= q <= 20 else 1
    qo = s.qty_obs
    return qo[1] if qo and qo[0] >= r["turn"] and 1 <= qo[1] <= 20 else 1


def _ref_of(t, sku):
    par = _parent(sku)
    return next((k for k, v in t.s.reqs.refmap.items() if k.startswith("P") and v.get("skus") == (par,)), par)


def evaluate_condition(t, r, ctx):
    """Điều kiện của chính yêu cầu (bộ hiểu trích, căn cứ trong câu) đánh giá CHỈ từ bằng chứng đã đọc trong lượt, không gọi
    tool (v6, duyệt 12/11 — điều kiện tổng quát). → None (không có điều kiện) hoặc
    {"state": met | unmet | missing_evidence | pending | executor, "detail": [...], "goals": [...], "facts": {...}}.
    - stock: kho của ĐÚNG đối tượng (mọi đơn vị còn hàng → met; có món hết → unmet; chưa đọc → missing_evidence);
    - price_max (ngưỡng max_vnd do code tách từ lời khách): tổng = giá cuối từng đơn vị đã báo × số lượng, so như executor
      (vượt ngưỡng → unmet; ≤ ngưỡng → met); đối tượng nhiều sản phẩm → executor (giá chung đơn chỉ biết qua quote_order);
      thiếu ngưỡng / chưa báo giá → missing_evidence;
    - approval / time / other / unknown → pending (code không tự đánh giá; chờ khách).
    met không cấp quyền: executor vẫn kiểm lại khi ghi (authorize, quote_order, kho theo số lượng)."""
    from harness.tools import product_name
    cond = r.get("condition") or {}
    typ = cond.get("type")
    if not typ or (r["kind"] == "callback" and typ == "time"):
        return None
    if typ == "current_price":
        quotes = [t.quotes.get(sku) for sku in ctx.get("resolved") or []]
        if quotes and all(q and q.get("final_price_vnd") is not None for q in quotes):
            return {"state": "executor", "detail": ["current_price_executor_rechecks"], "goals": [], "facts": {}}
        return {"state": "missing_evidence", "detail": ["quote_for_current_price"], "goals": [], "facts": {}}
    resolved = list(ctx.get("resolved") or ([ctx["new_sku"]] if ctx.get("new_sku") else []))
    text = cond.get("span") or None
    if typ == "stock":
        st = [t.stock.get(rv, {}).get("in_stock") for rv in resolved]
        if st and all(x is True for x in st):
            return {"state": "met", "detail": ["stock_in"], "goals": [], "facts": {}}
        if any(x is False for x in st):
            oos = next(rv for rv in resolved if t.stock.get(rv, {}).get("in_stock") is False)
            q = t.quotes.get(oos) or {"sku": oos, "name": product_name(oos)}
            return {"state": "unmet", "detail": ["stock_condition_not_met"], "goals": ["out_of_stock", "condition_pending"],
                    "facts": {"quote": q, "restock_expected": (t.stock.get(oos) or {}).get("restock_expected") or q.get("restock_expected"),
                              "condition": {"type": "stock", "text": text}}}
        return {"state": "missing_evidence", "detail": ["stock_for_condition"], "goals": [], "facts": {}}
    if typ == "price_max":
        mx = cond.get("max_vnd")
        if not mx:
            return {"state": "pending", "detail": ["price_max_without_amount"], "goals": ["condition_pending"],
                    "facts": {"condition": {"type": "price_max", "text": text}}}
        if r["kind"] != "place_order" or len(resolved) != 1:
            return {"state": "executor", "detail": ["price_max_bundle_checked_by_executor"], "goals": [], "facts": {}}
        q = t.quotes.get(resolved[0])
        if not q or not q.get("final_price_vnd"):
            return {"state": "missing_evidence", "detail": ["price_for_condition"], "goals": [], "facts": {}}
        s = t.s
        qty = order_qty_for(s, r)
        total = q["final_price_vnd"] * qty
        if total > mx:
            return {"state": "unmet", "detail": [f"total_{total}_over_{mx}"], "goals": ["condition_unmet"],
                    "facts": {"condition": {"type": "price_max", "max_vnd": mx, "total_vnd": total}}}
        return {"state": "met", "detail": [f"total_{total}_within_{mx}"], "goals": [], "facts": {}}
    if typ == "attribute" and resolved:
        ev = r.get("condition_evidence") or {}
        values = ev.get("values") or {}
        parents = {_parent(x) for x in resolved}
        if ev.get("source") != "catalog.search" or ev.get("turn") != t.s.turn_no or ev.get("attribute") != cond.get("attribute") or not parents <= values.keys():
            return {"state": "missing_evidence", "detail": ["catalog_attribute"], "goals": [], "facts": {}}
        if not all(values[x] is cond.get("expected") for x in parents):
            # v6p9 (23/11, H13-056): kết quả điều kiện ĐÃ XÁC MINH (khóa thuộc tính, giá trị khách cần, giá trị catalog, nguồn) —
            # câu trả lời dựng từ đây, KHÔNG từ span lời khách (span chỉ là căn cứ trích, có thể bị model chọn lệch)
            bad = next(x for x in sorted(parents) if values[x] is not cond.get("expected"))
            return {"state": "unmet", "detail": ["attribute_condition_unmet"], "goals": ["condition_attribute_unmet"],
                    "facts": {"condition": {"type": "attribute", "attribute": cond.get("attribute"), "expected": cond.get("expected"),
                                            "actual": values[bad], "source": "catalog.search", "product": product_name(bad),
                                            "order_allowed": False}}}
        return {"state": "met", "detail": ["catalog_attribute_met"], "goals": [], "facts": {}}
    if settings.write_path_gate and typ in ("promo_active", "fee_free"):
        ev = (_promo_active if typ == "promo_active" else _fee_free)(t, r, ctx, resolved)
        # met: ghi bằng chứng lên CHÍNH yêu cầu để authorize kiểm lại tại biên ghi (cùng lượt)
        r["condition_evidence"] = {"type": typ, "turn": t.s.turn_no, "met": ev["state"] == "met"}
        return ev
    return {"state": "pending", "detail": [f"condition_{typ}_pending"], "goals": ["condition_pending"],
            "facts": {"condition": {"type": typ, "text": text}}}


def _promo_active(t, r, ctx, resolved):
    """v6p12: "có giảm thì chốt" — đạt khi báo giá ĐÃ ĐỌC của mọi đối tượng có giá cuối thấp hơn giá niêm yết."""
    from harness.tools import product_name
    if not resolved:
        return {"state": "pending", "detail": ["promo_target_unresolved"], "goals": ["condition_pending"],
                "facts": {"condition": {"type": "promo_active", "text": (r.get("condition") or {}).get("span") or None}}}
    missing = [f"read_quote:{_ref_of(t, x)}" for x in resolved if not (t.quotes.get(x) or {}).get("list_price_vnd")]
    if missing:
        return {"state": "missing_evidence", "detail": missing, "goals": [], "facts": {}}
    flat = [x for x in resolved if not t.quotes[x]["final_price_vnd"] < t.quotes[x]["list_price_vnd"]]
    if flat:
        q = t.quotes[flat[0]]
        return {"state": "unmet", "detail": ["promo_not_active"], "goals": ["condition_fact_unmet"],
                "facts": {"condition": {"type": "promo_active", "product": product_name(flat[0]), "price_vnd": q["final_price_vnd"]}}}
    return {"state": "met", "detail": ["promo_active"], "goals": [], "facts": {}}


def _fee_free(t, r, ctx, resolved):
    """v6p12: "không tốn gì thì đổi" — DT-03 (bản 2026-10): đổi size / màu lần ĐẦU của đơn miễn phí; cộng chênh lệch giá biến thể
    mới (giá đã đọc) phải không dương. Số lần đổi chỉ tin fact exchanges:<mã đơn> do agent ghi cho đơn nó theo dõi; thiếu → chưa xác
    minh, không tự áp miễn phí."""
    oid, new_sku, o = ctx.get("oid"), ctx.get("new_sku"), ctx.get("o") or {}
    pend = lambda why: {"state": "pending", "detail": [why], "goals": ["condition_fact_unmet"],
                        "facts": {"condition": {"type": "fee_free", "why": why, "order_id": oid}}}
    if r["kind"] != "exchange" or not oid or not new_sku:
        return pend("fee_target_unresolved")
    window = t.windows.get(oid) or {}
    if window.get("version") != "2026-10":
        # shortcut: chỉ DT-03 bản 2026-10 có lần đổi đầu miễn phí; bản 2026-06 tính phí mỗi lần — thêm bảng phí theo bản khi có bản mới
        return {"state": "unmet", "detail": ["fee_policy_version"], "goals": ["condition_fact_unmet"],
                "facts": {"condition": {"type": "fee_free", "why": "policy_version", "order_id": oid}}}
    cid = (t.s.customer or {}).get("customer_id")
    fact = (t.s.mem.current_facts(cid, t.s.today) if cid else {}).get(f"exchanges:{oid}") or {}
    if type(fact.get("value")) is not int:
        return pend("fee_unverified")
    if fact["value"] > 0:
        return {"state": "unmet", "detail": ["not_first_exchange"], "goals": ["condition_fact_unmet"],
                "facts": {"condition": {"type": "fee_free", "why": "not_first_exchange", "order_id": oid}}}
    q = t.quotes.get(new_sku) or {}
    if not q.get("final_price_vnd") or not o.get("price_vnd"):
        return pend("fee_unverified")
    diff = q["final_price_vnd"] - o["price_vnd"]
    if diff > 0:
        return {"state": "unmet", "detail": ["price_diff"], "goals": ["condition_fact_unmet"],
                "facts": {"condition": {"type": "fee_free", "why": "price_diff", "order_id": oid, "extra_vnd": diff}}}
    return {"state": "met", "detail": ["fee_free"], "goals": [], "facts": {}}
