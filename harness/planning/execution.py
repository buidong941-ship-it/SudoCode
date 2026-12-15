from core.config import settings
from harness import planner_table as T
from harness.request_state import ACTIVE
from harness.order_conditions import order_qty_for
from harness.planning.catalog import ORDER_OP_KINDS
from harness.planning.changes import (
    _single_cancellable_order, _try_ext_amend, _try_ext_cancel, amend_view,
)
from harness.planning.readiness import _order_op_check, _place_order_check


def _commit_request(t, req_ref, ref):
    c, s = t.c, t.s
    if req_ref == "X_CANCEL":
        if "X_CANCEL" not in t.extra_requests():
            return {"status": "blocked", "missing": ["cancel_request_with_order"]}
        oid = _single_cancellable_order(t)
        if oid and _try_ext_cancel(t, oid):                 # v6p8: tool riêng (ORDER_EXT_TOOLS=1) hủy đúng một đơn chưa giao
            return {"status": "ok", "goals": ["cancel_done"], "terminal": True, "result": {"via": "order.cancel", "order_id": oid}}
        done = list(getattr(s, "ext_cancelled", None) or [])
        if not oid and len(done) == 1 and settings.done_no_handoff and getattr(s, "done_confirm_told", None) is None:
            # G7 v6p13 (duyệt, theo BTC): tool đã xác nhận hủy → xác nhận lại với khách, chỉ chuyển người khi khách đòi lần nữa
            s.done_confirm_told = s.turn_no
            c.facts["cancel_done_confirm"] = {"order_id": done[0]}
            c.goals += [g for g in ("cancel_done_confirm",) if g not in c.goals]
            return {"status": "ok", "goals": ["cancel_done_confirm"], "terminal": True,
                    "result": {"via": "confirm_after_cancel", "order_id": done[0]}}
        if not oid and len(done) == 1:
            # v6p9b (23/11, H13-086): đơn ĐÃ hủy bằng tool trong cuộc; khách nhắc lại / xin người xác nhận → không gọi hủy lần nữa,
            # chuyển nhân viên với brief nêu rõ đơn đã hủy; câu trả lời không nói "đơn chưa hủy"
            s.handoff_task = {"action": "cancel_confirm", "order_id": done[0], "evidence": c.text[:160], "already_cancelled_by_tool": True}
            s.open_questions.append(s._record_view(c.text)[:200])
            c.facts["handoff"] = s._handoff(c.text, "khac")
            c.facts["cancel_done_handoff"] = {"order_id": done[0]}
            c.goals += [g for g in ("cancel_done_handoff",) if g not in c.goals]
            return {"status": "ok", "goals": ["cancel_done_handoff"], "terminal": True,
                    "result": {"via": "handoff_after_cancel", "order_id": done[0]}}
        T.h_cancel_request(c, None)
        return {"status": "ok", "goals": ["cancel_handoff"], "terminal": True}
    if req_ref == "X_ASK_ORDER_ADDRESS":
        if "X_ASK_ORDER_ADDRESS" not in t.extra_requests():
            return {"status": "blocked", "missing": ["unclear_continuation_address"]}
        c.goals += [g for g in ("ask_address",) if g not in c.goals]
        s.continuation_address_asked = s.turn_no
        return {"status": "ok", "goals": ["ask_address"], "terminal": True, "result": {"via": "address_boundary_unclear"}}
    if req_ref == "X_AMEND_ORDER":
        if "X_AMEND_ORDER" not in t.extra_requests():
            return {"status": "blocked", "missing": ["amend_created_order_request"]}
        a = s.amend_created
        if _try_ext_amend(t, a["order_id"], a["operation"], a["products"], None):
            a["done"] = True                                 # v6p8: tool riêng sửa đúng một dòng (ORDER_EXT_TOOLS=1)
            return {"status": "ok", "goals": ["amend_done"], "terminal": True,
                    "result": {"via": "order.update_line", "order_id": a["order_id"], "order_changed": True}}
        # v6p3 (23/11): tool BTC không có thao tác bỏ / đổi riêng một dòng của đơn nhiều món và không có hủy → chuyển nhân viên kèm
        # đúng đơn + món; chỉ báo đã tiếp nhận, không báo đơn đã sửa. Ticket trùng trong cuộc được _handoff chặn sẵn (already_queued).
        s.handoff_task = {"action": "amend_lines", "order_id": a["order_id"], "operation": a["operation"],
                          "products": a["products"], "keep": a["keep"], "evidence": a["evidence"]}
        s.open_questions.append(s._record_view(c.text)[:200])
        c.facts["handoff"] = s._handoff(c.text, "khac")
        c.facts["amend_task"] = amend_view(t)
        c.goals.append("amend_handoff")
        s.outcome = "chuyen_may"
        a["done"] = True
        return {"status": "ok", "goals": ["amend_handoff"], "terminal": True,
                "result": {"via": "handoff", "order_id": a["order_id"], "order_changed": False}}
    if req_ref == "X_COMPLETE_PAYMENT":
        n = len(c.goals)
        c.goals += [g for g in _complete_payment(t) if g not in c.goals]
        return {"status": "ok" if "payment_updated" in c.goals[n:] else "blocked", "goals": c.goals[n:]}
    if req_ref == "X_COMPLETE_ADDRESS":
        if "X_COMPLETE_ADDRESS" not in t.extra_requests():
            return {"status": "blocked", "missing": ["created_order_missing_address"]}
        n = len(c.goals)
        g_new = _complete_address(t) if settings.planner_variant == "b2_jev" else s._update_address(c.slots["address"], c.facts)
        c.goals += [g for g in g_new or [] if g not in c.goals]
        return {"status": "ok" if "address_updated" in c.goals[n:] else "blocked", "goals": c.goals[n:],
                "result": {"via": "address_completion"}}
    r = t.request(req_ref)
    if r is None or r["status"] not in ACTIVE:
        return {"status": "blocked", "missing": ["active_request"]}
    if s.reqs.hold:
        return {"status": "blocked", "missing": [s.reqs.hold], "clarify": ["ask_repeat"]}
    kind = r["kind"]
    if kind == "place_order":
        return _commit_place_order(t, r, ref)
    if kind in ORDER_OP_KINDS:
        return _commit_order_op(t, r, ref)
    n = len(c.goals)
    if kind == "callback":
        w = r.get('callback_at') or c.slots.get("callback_requested")
        if not w:
            pw = T._A().extractor.parse_relative_datetime(c.text, s.today)
            w = f"{pw[0]}T{pw[1] or '09:00'}" if pw else None
        if not w:
            return {"status": "blocked", "missing": ["callback_time"], "clarify": ["defer_ack"]}
        g = s._plan_callback(w, c.facts)
    else:
        return {"status": "blocked", "missing": ["unsupported_kind"]}
    c.goals += [x for x in g if x not in c.goals]
    st = r["status"]
    return {"status": "ok" if st in ("done", "partial") else "blocked" if st in ACTIVE else st,
            "goals": c.goals[n:], "result": {"request": r["id"], "request_status": st}}


def _commit_order_op(t, r, ref):
    """Đổi địa chỉ / đổi / trả: kiểm (_order_op_check) → authorize theo request ID → MỘT order.update. Thiếu bằng chứng / thông
    tin / điều kiện → blocked kèm phần thiếu; không tự đọc thay planner."""
    from harness import tool_outcome
    from harness.tools import public_view
    s, c = t.s, t.c
    kind = r["kind"]
    obs, ctx = _order_op_check(t, r, ref)
    if obs is not None:
        return obs
    o, oid, tgt, unique = ctx["o"], ctx["oid"], ctx["tgt"], ctx["unique"]
    n = len(c.goals)
    if kind == "change_order_address":
        if r["target"] is None:
            r["target"] = tgt
            if unique:
                r["target_basis"] = "single_order"          # V45: executor xác nhận đơn duy nhất trên order.status của lượt
        if ctx["mode"] == "no_change":
            s.reqs.settle(r, "confirmed_success", {"order_id": oid, "no_change": True})
            c.facts["order"] = {"order_id": oid, "product": s._order_products(o), "address": ctx["current"]}
            c.goals.append("confirm_delivery_address")
            return {"status": "ok", "goals": c.goals[n:], "result": {"order_id": oid, "no_change": True}}
        req = s._req_ok("change_order_address", target=tgt, unique_target=unique, req_id=r["id"], address=ctx["address"])
        if not req:
            return {"status": "blocked", "missing": [f"authorize:{getattr(s, '_req_why', None)}"],
                    "clarify": s._blocked_goals("change_order_address", c.facts, ["confirm_old_address"], orders=t.orders)}
        address = ctx["address"]
        args = dict(order_id=oid, action="update_address", reason=f"địa chỉ mới: {address}", new_address=address)
        update_key = (oid, "update_address", address)
        if update_key in s.__dict__.setdefault("unresolved_updates", set()):
            s._why("order_update_blocked_unresolved", str(update_key))
            return {"status": "blocked", "missing": ["previous_update_unresolved"]}
        s.reqs.begin(req)
        res = s.tools.call("order.update", **args)
        st = tool_outcome.classify({"name": "order.update", "args": args, "result": res})["status"]
        if st == "unresolved":
            s.unresolved_updates.add(update_key)
        s.reqs.settle(req, st, {"order_id": oid, "action": "update_address"})
        if st != "confirmed_success":
            c.goals.append("contract_error")
            return {"status": st, "goals": c.goals[n:]}
        if ctx.get("mine") is not None:
            ctx["mine"]["address"] = address
        s._addr_dispatched = True
        c.facts["address_update"] = {"orders": [oid], "address": address}
        if o.get("estimated_delivery"):
            c.facts["address_update"]["estimated_delivery_ddmm"] = T._A()._ddmm(o["estimated_delivery"])
        c.goals.append("address_updated")
        return {"status": "ok", "goals": c.goals[n:], "result": {"order_id": oid, "action": "update_address"}}
    key = ctx["key"]
    if ctx["mode"] == "already":
        c.facts["update"] = s.updates_done[key]
        c.goals.append("order_updated")
        return {"status": "ok", "goals": c.goals[n:], "result": {"order_id": oid, "already": True}}
    if kind == "return":
        req = s._req_ok("return", target=tgt, unique_target=unique, req_id=r["id"])
        args = dict(order_id=oid, action="return", reason="khach yeu cau tra hang")
    else:
        if ctx["action"] == "exchange_size":
            variant = T._A().mt._parent(ctx['new_sku'])[1] or {}
            if variant.get('size') is not None:
                s.pending_size = str(variant['size']).upper()
        req = s._req_ok("exchange", target=tgt, unique_target=unique, revision={"new_variant": ctx["new_sku"]},
                        in_stock=(t.stock.get(ctx["new_sku"]) or {}).get("in_stock") is True, req_id=r["id"])
        args = dict(order_id=oid, action=ctx["action"], new_variant_sku=ctx["new_sku"])
        if ctx.get('line_sku'):
            args['line_sku'] = ctx['line_sku']
    if not req:
        return {"status": "blocked", "missing": [f"authorize:{getattr(s, '_req_why', None)}"],
                "clarify": s._blocked_goals(kind, c.facts, None, orders=t.orders) or []}
    if key in s.__dict__.setdefault("unresolved_updates", set()):
        s._why("order_update_blocked_unresolved", str(key))
        return {"status": "blocked", "missing": ["previous_update_unresolved"]}
    s.reqs.begin(req)
    res = s.tools.call("order.update", **args)
    st = tool_outcome.classify({"name": "order.update", "args": args, "result": res})["status"]
    if st == "unresolved":
        s.unresolved_updates.add(key)
    s.reqs.settle(req, st, {"order_id": oid, "action": key[1]})
    if st == "unresolved":
        c.goals.append("contract_error")
        return {"status": "unresolved", "goals": c.goals[n:]}
    if (res or {}).get("error"):
        c.facts["order_error"] = res["error"]
        if res.get("restock_expected"):
            c.facts["restock_expected"] = res["restock_expected"]
        c.goals.append("out_of_stock" if "out_of_stock" in res["error"] else "order_failed")
        return {"status": "failed", "goals": c.goals[n:]}
    s.updates_done[key] = public_view(res)
    c.facts["update"] = public_view(res)
    c.goals.append("order_updated")
    return {"status": "ok", "goals": c.goals[n:], "result": {"order_id": oid, "action": key[1]}}


def _commit_place_order(t, r, ref):
    """Đặt hàng: kiểm (_place_order_check) → pricing.quote_order + authorize theo request ID + order.create trong executor B1
    (_order_target, dùng chung). Lựa chọn trùng / chứa sản phẩm của đơn đã tạo → hỏi (holdout 2); khách chỉ đọc thêm địa chỉ /
    thanh toán cho chính đơn đó → tiếp tục đơn."""
    from harness.tools import product_name
    s, c = t.s, t.c
    obs, ctx = _place_order_check(t, r, ref)
    if obs is not None:
        return obs
    resolved = ctx["resolved"]
    if r.get("selection"):
        r["selection_evidence"] = {"turn": s.turn_no, "prices": {
            sku: t.quotes[sku]["final_price_vnd"] for sku in r["selection"]["skus"]}}
    if ctx.get("cheaper_target") and tuple((r.get("target") or {}).get("skus") or ()) != tuple(resolved):
        r["selection_resolved"] = {"sku": ctx["cheaper_target"], "prices": {
            sku: t.quotes[sku]["final_price_vnd"] for sku in r.get("selection", {}).get("skus", r.get("cheaper_scope", []))}}
        r["target"] = {"type": "product", "skus": tuple(resolved)}
        r["revision"] = {**(r.get("revision") or {}), **s.reqs.selection_revision(s, resolved)}
        s.reqs._event("cheaper_target_from_tool", id=r["id"], sku=resolved[0])
    if ctx['mode'] == 'existing_order':
        order, n = ctx['dup'], len(c.goals)
        c.goals += [g for g in s._orders_view([order], c.facts) if g not in c.goals]
        s.reqs.settle(r, 'confirmed_success', {'continuation_of': order['order_id'], 'via': 'order.status'})
        got = s.reqs.completion_for(s)
        if got and got[1]['order_id'] == order['order_id']:
            c.goals += [g for g in _complete_address(t) or [] if g not in c.goals]
        elif not order.get('address'):
            s.reqs.q_intent.append(('complete', order['order_id']))
            c.goals += [g for g in ['ask_address'] if g not in c.goals]
        return {'status': 'ok', 'goals': c.goals[n:], 'result': {'continuation_of': order['order_id'], 'via': 'order.status'}}
    if ctx["mode"] == "continuation":
        dup = ctx["dup"]
        n = len(c.goals)
        if settings.planner_variant == "b2_jev":
            got = s.reqs.completion_for(s)
            if got and got[1]["order_id"] == dup["order_id"]:
                c.goals += [g for g in _complete_address(t) or [] if g not in c.goals]
            elif c.slots.get("address") and not dup.get("address"):
                c.goals += [g for g in ("ask_address",) if g not in c.goals]     # V48: địa chỉ chưa có chủ → hỏi, không ghi
        elif c.slots.get("address") and not dup.get("address"):
            c.goals += [g for g in s._update_address(c.slots["address"], c.facts) if g not in c.goals]
        s.reqs.settle(r, "confirmed_success", {"continuation_of": dup["order_id"]})
        c.goals += [g for g in s._order_exists_goals(dup, c.facts) if g not in c.goals]
        return {"status": "ok", "goals": c.goals[n:], "result": {"continuation_of": dup["order_id"]}}
    quotes = [t.quotes[rv] for rv in resolved]
    for rv in resolved:                                       # bằng chứng kho mới nhất của lượt (read_stock có thể sau read_quote)
        st = t.stock[rv]
        t.quotes[rv].update(in_stock=st["in_stock"], **({"stock_qty": st["qty"]} if isinstance(st.get("qty"), int) else {}))
    qty = 1
    if r.get("selection"):
        qty = order_qty_for(s, r)                             # v6p4: chọn theo tiêu chí → chỉ số lượng gắn vào yêu cầu
    elif settings.order_qty and len(resolved) == 1 and s.qty_obs and s.qty_obs[0] >= r["turn"] and 1 <= s.qty_obs[1] <= 20:
        qty = s.qty_obs[1]
        s.known["qty"] = qty
    c.facts["proposal"] = {"skus": tuple(resolved), "names": [product_name(x) for x in resolved]}
    n = len(c.goals)
    s._req_why = None
    g = s._order_target(c.facts, s.customer or {}, r, resolved, quotes, qty, s._pay_terms(), unique=ctx["picked"])
    c.goals += [x for x in g if x not in c.goals]
    st = r["status"]
    out = {"status": "ok" if st in ("done", "partial") else "blocked" if st in ACTIVE else st,
           "goals": c.goals[n:], "result": {"request": r["id"], "request_status": st,
                                            "orders": (r.get("outcome") or {}).get("orders")}}
    if st in ACTIVE:
        # chưa ghi: hết hàng / vượt hạn mức COD / điều kiện / revision… — executor đã dựng câu trả lời có nguồn (B1 dùng chung)
        out["missing"] = ["not_executed:" + (getattr(s, "_req_why", None) or ",".join(out["goals"]) or "unknown")]
    return out


def _draft_reply(t, r):
    """v6p5 (23/11): phản hồi giỏ nháp đang giữ (chưa có đồng ý đặt). Điều kiện tồn kho (condition=stock hoặc nhánh on_unavailable)
    → đọc inventory.check từng biến thể (chỉ ĐỌC, không cần quyền ghi); hết hàng + khách dặn hủy → báo hết hàng, rút yêu cầu và bỏ
    món khỏi giỏ nháp; hết hàng không có nhánh → báo hết hàng, giữ nháp; còn hàng / không có điều kiện → báo đã lưu giỏ nháp.
    Ghi trace từng điều kiện: loại, căn cứ, kết quả tra, nhánh đã chọn. Không tạo đơn."""
    s, c = t.s, t.c
    name = T._A().product_name
    skus = [ln["sku"] for ln in r.get("lines") or [] if ln.get("sku")]
    branch = r.get("on_unavailable") or {}
    cond = r.get("condition") or {}
    trace = []
    out = []
    # v6p6 (23/11): LUÔN tra kho biến thể đang nằm trong giỏ nháp (chỉ đọc, không gọi model) — kể cả khi bộ hiểu bỏ sót lời dặn
    # "hết thì thôi" (H13-032): không lưu im lặng một biến thể đang hết; không khôi phục biến thể cũ khách đã đổi
    if skus:
        for sku in skus:
            if sku not in t.stock:
                inv = s.tools.call("inventory.check", sku=sku)
                t.stock[sku] = {"in_stock": inv.get("in_stock"), "qty": inv.get("qty"), "restock_expected": inv.get("restock_expected")}
            st = t.stock[sku]
            trace.append({"condition": "stock", "sku": sku, "evidence": branch.get("evidence") or cond.get("span"),
                          "lookup": {"tool": "inventory.check", "in_stock": st.get("in_stock")}})
            if st.get("in_stock") is False:
                out.append(sku)
    c.facts["draft_items"] = [name(x) for x in skus]
    if out:
        c.facts["quote"] = t.quotes.get(out[0]) or {"sku": out[0], "name": name(out[0])}
        c.facts["restock_expected"] = t.stock[out[0]].get("restock_expected")
        if branch.get("action") == "cancel":
            s.reqs._withdraw("place_order", s.turn_no, "stock_branch_withdraw", req_id=r["id"])
            s.cart = [x for x in s.cart if x not in out]
            c.facts["draft_removed"] = [name(x) for x in out]
            for x in trace:
                x["branch"] = "customer_cancel_if_unavailable" if x["sku"] in out else "in_stock"
            r["condition_trace"] = trace
            return ["out_of_stock", "draft_withdrawn"]
        for x in trace:
            x["branch"] = "unavailable_ask_customer" if x["sku"] in out else "in_stock"
        r["condition_trace"] = trace
        c.facts["draft_unavailable"] = [name(x) for x in out]
        return ["out_of_stock", "ask_draft_alternative"]
    for x in trace:
        x["branch"] = "in_stock"
    if trace:
        r["condition_trace"] = trace
    return ["draft_saved"]


def _complete_payment(t):
    from harness import tool_outcome
    s, c = t.s, t.c
    completion = s.reqs.payment_completion_for(s)
    if not completion:
        return []
    oid, payment = completion["order_id"], completion["value"]
    current = next((o for o in t.orders or [] if o["order_id"] == oid), None)
    if not current or current.get("status") != "created":
        return ["contract_error"]
    key = (oid, "update_payment", payment)
    unresolved = s.__dict__.setdefault("unresolved_updates", set())
    if key in unresolved:
        return ["contract_error"]
    args = {"order_id": oid, "customer_phone": (s.customer or {}).get("phone") or s.phone,
            "payment": payment}
    result = s.tools.call("order.update_payment", **args)
    outcome = tool_outcome.classify({"name": "order.update_payment", "args": args, "result": result})["status"]
    if outcome == "unresolved":
        unresolved.add(key)
    if outcome != "confirmed_success":
        return ["contract_error"]
    order = next(o for o in s.orders_created if o["order_id"] == oid)
    order.update(payment=payment, payment_src=completion["src"])
    s.known["payment"] = payment
    current["payment"] = payment
    c.facts["payment_update"] = {"order_id": oid, "payment": payment}
    return ["payment_updated"]


def _complete_address(t):
    """V48: bổ sung địa chỉ cho ĐÚNG MỘT đơn vừa tạo trong cuộc còn thiếu địa chỉ, theo binding bổ sung (khách trả lời câu hỏi địa
    chỉ đã gửi cho đơn đó, lượt một mục đích). Không sửa địa chỉ đã có, không ghi nhiều đơn, không đọc địa chỉ mức lượt / known.
    → goals, hoặc None khi không có binding."""
    from harness import tool_outcome
    from harness.request_state import _parents_of, _parent as par
    s, c = t.s, t.c
    full = getattr(s, 'u_turn', None) or {}
    if (s.reqs.hold or getattr(s, 'proxy_caller', False) or full.get('error')
            or (full.get('ambiguity') or {}).get('level') == 'needs_clarification'
            or set(full.get('safety') or ()) & {'proxy_claim', 'asks_other_customer', 'prompt_injection'}):
        return None
    got = s.reqs.completion_for(s)
    if not got:
        return None
    cb, o = got
    if cb["via"] == "answer_address":
        current = next((order for order in t.orders or [] if order["order_id"] == o["order_id"]), None)
        if not current or current.get("address") or current.get("status") in ("cancelled", "returned", "delivered", "shipped"):
            return ["contract_error"]
    address = cb["value"]
    args = dict(order_id=o["order_id"], action="update_address", reason=f"địa chỉ mới: {address}", new_address=address)
    key = (o["order_id"], "update_address", address)
    if key in s.__dict__.setdefault("unresolved_updates", set()):
        s._why("order_update_blocked_unresolved", str(key))
        return ["contract_error"]
    res = s.tools.call("order.update", **args)
    st = tool_outcome.classify({"name": "order.update", "args": args, "result": res})["status"]
    s.reqs.completion = None
    if st == "unresolved":
        s.unresolved_updates.add(key)
    if st != "confirmed_success":
        return ["contract_error"]
    o["address"] = address
    if res.get("estimated_delivery"):
        o["estimated_delivery"] = res["estimated_delivery"]
        s.known["estimated_delivery"] = res["estimated_delivery"]
    done_par = {par(k) for k in (o.get("skus") or [o["sku"]])}
    for x in s.reqs.active("place_order"):
        if x.get('semantic') and x.get('existing_order_id') != o['order_id']:
            continue
        if x["turn"] == s.reqs.turn and (x["target"] is None or _parents_of(x["target"]) <= done_par):
            s.reqs.settle(x, "confirmed_success", {"continuation_of": o["order_id"], "via": "address_completion"})
    s.known["address"] = address
    c.facts["address_update"] = {"orders": [o["order_id"]], "address": address}
    return ["address_updated"]
