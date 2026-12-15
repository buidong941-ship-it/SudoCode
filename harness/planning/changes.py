from harness import planner_table as T
from harness.request_state import _parent


UNCLEAR_ADDRESS_WHY = ("span_partial_overlap_unresolved", "span_overlap_unresolved", "span_overlap_payment")


def unclear_continuation_address(s):
    """v6p6 (23/11): lượt tiếp tục đơn vừa tạo, đơn còn thiếu địa chỉ, khách có nói địa chỉ nhưng bộ hiểu đã loại vì ranh giới với
    span thanh toán không xác định được → cần hỏi lại địa chỉ (không ghi). Chỉ đọc trạng thái + lý do loại do code ghi."""
    cont = getattr(s, "order_continuation", None)
    if not cont or cont.get("turn") != s.turn_no or getattr(s, "continuation_address_asked", None) == s.turn_no:
        return False
    o = next((x for x in getattr(s, "orders_created", None) or [] if x["order_id"] == cont["order_id"]), None)
    if o is None or o.get("address"):
        return False
    dropped = ((getattr(s, "u_turn", None) or {}).get("meta") or {}).get("dropped") or []
    return any(d.get("slot") == "address" and d.get("why") in UNCLEAR_ADDRESS_WHY for d in dropped)


def _ext_tools_on():
    from harness import order_ext
    return order_ext.enabled()


def _created_record(s, oid):
    return next((o for o in getattr(s, "orders_created", None) or [] if o.get("order_id") == oid), None)


def _try_ext_amend(t, oid, operation, products, new_variant):
    """v6p8: ORDER_EXT_TOOLS=1 → order.update_line cho ĐÚNG MỘT đơn vị khớp sản phẩm (bỏ) hoặc dòng đã xác định (đổi biến thể).
    Thành công → cập nhật bản ghi đơn trong cuộc + dữ kiện câu trả lời; lỗi / không xác định được dòng → False (giữ đường chuyển
    nhân viên). Không đoán dòng khi nhiều đơn vị khớp."""
    from harness import order_ext
    if operation == "change_variant" and new_variant and oid and len(products or []) == 1 and order_ext.line_sku_enabled():
        return _amend_via_order_update(t, oid, products[0], new_variant)
    if not _ext_tools_on() or not oid or len(products or []) != 1:
        return False
    s, c = t.s, t.c
    rec = _created_record(s, oid)
    units = [ln.get("sku") for ln in (rec or {}).get("lines") or [] if ln.get("sku")]
    target = products[0]
    if operation == "remove":
        hits = [u for u in units if u == target or _parent(u) == _parent(target)]
        if len(hits) != 1:
            return False
        args = {"order_id": oid, "sku": hits[0], "action": "remove"}
    elif operation == "change_variant" and new_variant:
        args = {"order_id": oid, "sku": target, "action": "change_variant", "new_variant_sku": new_variant}
    else:
        return False
    res = s.tools.call("order.update_line", reason=c.text[:160], **args)
    if not isinstance(res, dict) or res.get("status") != "updated":
        c.facts["ext_tool_error"] = res.get("error") if isinstance(res, dict) else "unknown"
        return False
    name = T._A().product_name
    if rec is not None:
        rec["lines"] = [{"sku": ln["sku"], "qty": 1, "price_vnd": ln["price_vnd"]} for ln in res["lines"]]
        rec["skus"] = list(dict.fromkeys(ln["sku"] for ln in res["lines"]))
        rec["sku"], rec["total_vnd"] = rec["skus"][0], res["total_vnd"]
    c.facts["amend_done"] = {"order_id": oid, "action": args["action"], "product": name(args["sku"]),
                             "new_variant": name(new_variant) if new_variant else None,
                             "items": [name(x) for x in dict.fromkeys(ln["sku"] for ln in res["lines"])], "total_vnd": res["total_vnd"]}
    c.goals += [g for g in ("amend_done",) if g not in c.goals]
    return True


def _amend_via_order_update(t, oid, line_sku, new_variant):
    """v6p15: đổi biến thể của ĐÚNG một dòng bằng tool BTC order.update (exchange_size cùng sản phẩm cha, khác thì
    exchange_product) + tham số riêng line_sku. Tool chỉ tạo ticket như mock; bản ghi đơn trong cuộc cập nhật theo chênh lệch tool
    trả để câu trả lời nêu đúng đơn sau đổi. Lỗi → False (giữ đường chuyển nhân viên)."""
    s, c = t.s, t.c
    rec = _created_record(s, oid)
    lines = [dict(ln) for ln in (rec or {}).get("lines") or []]
    i = next((k for k, ln in enumerate(lines) if ln.get("sku") == line_sku), None)
    if i is None or int(lines[i].get("qty") or 1) != 1:
        return False                                       # không thấy đúng dòng / dòng nhiều đơn vị (tool đổi một đơn vị) → không gọi
    action = "exchange_size" if _parent(new_variant) == _parent(line_sku) else "exchange_product"
    res = s.tools.call("order.update", order_id=oid, action=action, new_variant_sku=new_variant, line_sku=line_sku,
                       reason=c.text[:160])
    if not isinstance(res, dict) or res.get("error") or not res.get("status"):
        c.facts["ext_tool_error"] = res.get("error") if isinstance(res, dict) else "unknown"
        return False
    name = T._A().product_name
    lines[i] = {**lines[i], "sku": new_variant, "price_vnd": (lines[i].get("price_vnd") or 0) + (res.get("price_diff_vnd") or 0)}
    rec["lines"], rec["skus"] = lines, list(dict.fromkeys(ln["sku"] for ln in lines))
    rec["sku"] = rec["skus"][0]
    rec["total_vnd"] = sum((ln.get("price_vnd") or 0) * int(ln.get("qty") or 1) for ln in lines)
    c.facts["amend_done"] = {"order_id": oid, "action": "change_variant", "product": name(line_sku), "new_variant": name(new_variant),
                             "items": [name(x) for x in rec["skus"]], "total_vnd": rec["total_vnd"]}
    c.goals += [g for g in ("amend_done",) if g not in c.goals]
    return True


def _single_cancellable_order(t):
    """v6p8: đúng MỘT đơn của chính khách biết được trong cuộc (vừa tạo / Call Brief / đã tra), chưa hủy / chưa giao → order_id."""
    s = t.s
    seen = {}
    for o in list(getattr(s, "orders_created", None) or []) + list((s.brief or {}).get("orders") or []) + list(t.orders or []):
        oid = o.get("order_id")
        if oid and o.get("status") not in ("cancelled", "delivered", "da_giao", "shipped"):
            seen[oid] = o
    for oid in getattr(s, "ext_cancelled", None) or ():   # v6p9b: Call Brief / bản đọc cũ còn ghi "created" cho đơn vừa hủy
        seen.pop(oid, None)
    return next(iter(seen)) if len(seen) == 1 else None


def _try_ext_cancel(t, oid):
    if not _ext_tools_on() or not oid:
        return False
    s, c = t.s, t.c
    res = s.tools.call("order.cancel", order_id=oid, reason=c.text[:160])
    if not isinstance(res, dict) or res.get("status") != "cancelled":
        c.facts["ext_tool_error"] = res.get("error") if isinstance(res, dict) else "unknown"
        return False
    rec = _created_record(s, oid)
    if rec is not None:
        rec["status"] = "cancelled"
    s.ext_cancelled = list(dict.fromkeys(list(getattr(s, "ext_cancelled", None) or []) + [oid]))
    c.facts["cancel_done"] = {"order_id": oid}
    c.goals += [g for g in ("cancel_done",) if g not in c.goals]
    s.outcome = s.outcome or "tu_choi"
    return True


def _multi_line_task(t, r):
    """v6p7: yêu cầu đổi / trả trên đơn NHIỀU dòng (tool BTC không nhắm được dòng) → dữ kiện bàn giao: mã đơn, dòng bị đổi (nếu xác
    định được từ biến thể mới đã kiểm V#, cùng sản phẩm cha), biến thể mới, các dòng giữ. Không đoán dòng khi không xác định được."""
    oid = (r.get("target") or {}).get("order_id")
    o = next((x for x in (t.orders or []) if x.get("order_id") == oid), None)         or next((x for x in getattr(t.s, "orders_created", None) or [] if x.get("order_id") == oid), None)
    if not oid or o is None:
        return None
    lines = [ln.get("sku") for ln in o.get("lines") or [] if ln.get("sku")]
    t.variant_refs()
    nv = next((v["sku"] for v in t.vrefs.values() if v.get("order_id") == oid), None)
    hit = [x for x in lines if nv and _parent(x) == _parent(nv)]
    affected = hit if len(hit) == 1 else []
    return {"action": "amend_lines", "operation": "update" if r["kind"] == "exchange" else r["kind"], "order_id": oid,
            "products": affected, "new_variant": nv if affected else None,
            "keep": [x for x in lines if x not in affected] if affected else [], "evidence": t.c.text}


def amend_view(t):
    """v6p3: dữ kiện sửa đơn vừa tạo cho planner / câu trả lời (tên món, không SKU nội bộ)."""
    a = getattr(t.s, "amend_created", None) or {}
    name = T._A().product_name
    return {"order_id": a.get("order_id"), "operation": a.get("operation"),
            "products": [name(x) for x in a.get("products") or []], "keep": [name(x) for x in a.get("keep") or []],
            "order_changed": False}
