from core.config import settings
from harness import planner_table as T
from harness.request_state import _parent
from harness.planning.catalog import OP_ACTION_VI, ORDER_OP_KINDS
from harness.planning.changes import _multi_line_task, _try_ext_amend, _try_ext_cancel
from harness.planning.execution import _draft_reply
from harness.planning.readiness import _order_op_check, _place_order_check, condition_reply, readiness


PRODUCT_TARGET_KINDS = ("place_order", "add_to_cart")


def history_products(t):
    """v6p2 (23/11): các mẫu có thật trong lịch sử của khách — ứng viên P# của lượt, mẫu đã tư vấn trong Call Brief, mẫu đã bàn
    trong cuộc. SKU cha, không trùng, tối đa 4. Chỉ là dữ kiện để hỏi chọn; không cấp quyền ghi."""
    s = t.s
    skus = [v["skus"][0] for k, v in s.reqs.refmap.items() if k.startswith("P") and v.get("type") == "product"]
    skus += [a["sku"] for a in (s.brief or {}).get("products_advised") or [] if a.get("sku")]
    skus += list(s.discussed or [])
    return list(dict.fromkeys(_parent(x) for x in skus if x))[:4]


def ambiguous_product_hold(t):
    """v6p2: lượt bị giữ vì mơ hồ, khách đang muốn đặt / thêm giỏ một mẫu CHƯA xác định, và lịch sử thật có ≥ 2 mẫu → đây là
    câu hỏi chọn mẫu, không phải 'không tìm thấy lần liên hệ trước'. Theo trạng thái + nhãn có cấu trúc của bộ hiểu, không theo câu."""
    s = t.s
    if s.reqs.hold not in ("ambiguous_turn",):
        return None
    full = s.u_turn or {}
    wants = [i for i in full.get("request_items") or [] if i.get("kind") in PRODUCT_TARGET_KINDS and not i.get("target_ref")]
    if not wants and not set((full.get("route") or {}).get("understanding", {}).get("requests") or []) & set(PRODUCT_TARGET_KINDS):
        return None
    names = [T._A().product_name(x) for x in history_products(t)]
    return names if len(names) > 1 else None


def ambiguous_order_hold(t):
    """S2 v6p13: lượt bị giữ vì mơ hồ, khách muốn thao tác trên đơn (đổi / trả / đổi địa chỉ) và đơn đọc được trong lượt có ≥ 2
    → hỏi chọn đơn (danh sách do code dựng từ order.status), không hỏi "nói lại". Theo nhãn bộ hiểu + kết quả tool."""
    s = t.s
    if s.reqs.hold != "ambiguous_turn":
        return None
    kinds = [i.get("kind") for i in (s.u_turn or {}).get("request_items") or []]
    if not set(kinds) & set(ORDER_OP_KINDS):
        return None
    if t.orders is None:
        t.orders = list(s._customer_orders())             # đọc (không ghi) khi lượt dừng trước bước đọc đơn
    orders = [o for o in t.orders if o.get("status") not in ("cancelled",)]
    if len(orders) < 2:
        return None
    kind = next(k for k in kinds if k in ORDER_OP_KINDS)
    return {"which_orders": [{"order_id": x["order_id"], "product": s._order_products(x)} for x in orders[-5:]],
            "which_orders_action": OP_ACTION_VI.get(kind)}


def ambiguous_hold_goals(t):
    """Câu hỏi lại khi lượt bị giữ (hold): v6p2 hỏi chọn trong các mẫu thật khi khớp ambiguous_product_hold; còn lại giữ như v6
    (ask_prior_contact khi khách nhắc liên hệ trước, ngược lại ask_repeat)."""
    names = ambiguous_product_hold(t)
    if names:
        t.c.facts["which_products"] = names
        return ["ask_which_product"]
    if settings.pick_by_name:
        ws = ambiguous_order_hold(t)
        if ws:
            t.c.facts.update(ws)
            return ["ask_which_order"]
    prior = (t.s.u_turn or {}).get("refs", {}).get("previous_contact")
    if prior and t.s.focus is not None and "opening_returning" in t.c.goals:
        return []         # 25/11: đã nối được lần liên hệ trước (bộ nhớ / nối kênh) — câu chào nối tiếp đã nêu mẫu, không hỏi lại
    return ["ask_prior_contact" if prior else "ask_repeat"]


# ---------------------------------------------------------------------- hỏi rõ / dừng

def _clarify_from(t, r, obs, c, s):
    """Câu hỏi / câu báo có nguồn cho đúng phần chặn của yêu cầu r (obs = kết quả kiểm MỚI NHẤT). → goals."""
    c.facts.update(obs.get("clarify_facts") or {})
    if obs.get("window_passed"):
        g = [] if s.window_told else list(obs.get("clarify") or [])
        s.window_told = True
        return g
    if obs.get("addr_block"):
        told = s.__dict__.setdefault("addr_block_told", set())     # V51: báo một lần cho mỗi đơn trong cuộc
        g = [] if obs["addr_block"] in told else list(obs.get("clarify") or [])
        told.add(obs["addr_block"])
        return g
    if obs.get("clarify"):
        if "ask_which_order" in obs["clarify"] and r is not None and r.get("kind") in ORDER_OP_KINDS:
            s.reqs.mark_asked_target(r, s.turn_no)          # V45 §8.5: lượt sau khách trả lời chọn đơn cho CHÍNH yêu cầu này
        return list(obs["clarify"])
    fn = obs.get("clarify_fn")
    if fn == "semantic_intent":
        return ["ask_repeat"]
    if getattr(t, "halting", False) and fn in ("handoff_multi_line", "multi_request"):
        return []                                   # dừng sớm: chỉ phản hồi từ bằng chứng đã có, không thực hiện thêm nghiệp vụ
    if fn == "handoff_multi_line":
        s._why("multi_line_order_change_limit", r["id"])
        task = _multi_line_task(t, r)                 # v6p7 (23/11): brief + câu trả lời nêu đúng đơn / dòng / biến thể mới (H13-037)
        if task and task.get("new_variant") and len(task["products"]) == 1 \
                and _try_ext_amend(t, task["order_id"], "change_variant", task["products"], task["new_variant"]):
            # v6p9b (23/11): tool đã xác nhận → yêu cầu đổi ĐÃ XONG (như tạo đơn thành công); lượt sau không chạy lại nhánh này
            s.reqs.settle(r, "confirmed_success", {"via": "order.update_line", "order_id": task["order_id"]})
            return ["amend_done"]                       # v6p8: tool riêng đổi biến thể đúng một dòng
        if task:
            s.handoff_task = task
        c.facts["handoff"] = s._handoff(c.text, "khac")
        s.open_questions.append(s._record_view(c.text)[:200])
        s.outcome = "chuyen_may"
        if task:
            name = T._A().product_name
            c.facts["amend_task"] = {"order_id": task["order_id"], "operation": task["operation"],
                                     "products": [name(x) for x in task["products"]], "keep": [name(x) for x in task["keep"]],
                                     "new_variant": name(task["new_variant"]) if task.get("new_variant") else None,
                                     "order_changed": False}
            return ["amend_handoff"]
        return ["handoff"]
    if fn == "ask_product_target":
        return s._ask_product_target(r, c.facts)
    if fn == "multi_request":
        return s._plan_order_target(c.text, c.facts)              # nhánh multi_request của B1: hỏi trước khi ghi, không gộp
    if fn == "additional_order":
        dup = next(o for o in s.orders_created if o["order_id"] == obs["dup"])
        if obs.get("rel") == "overlap":
            return s._ask_overlap_order(r, dup, obs["resolved"], c.facts)
        from harness.tools import product_name
        s.reqs.park(r, "same_products_as_existing_order")
        c.facts["additional_order"] = {"products": [product_name(x) for x in obs["resolved"]], "order_id": dup["order_id"]}
        c.facts["proposal"] = {"skus": tuple(obs["resolved"]), "names": [product_name(x) for x in obs["resolved"]], "additional": True}
        return s._order_exists_goals(dup, c.facts) + ["ask_additional_order"]
    return []


def _clarify(t, req_ref, ref):
    """Hỏi lại ĐÚNG điều cần làm rõ (duyệt 12/11): phần chặn được TÍNH LẠI từ cùng các kiểm của commit (không dựa observation
    cũ); điều kiện chưa thỏa / bị cấm → báo đúng điều đó; chỉ thiếu bằng chứng tool hoặc đã đủ để thử → KHÔNG hỏi khách gì
    (bước bị chặn `nothing_to_clarify`, không kết thúc lượt — planner đọc / thực hiện tiếp). Không rơi về câu chính sách chung.
    Không ghi gì (trừ chuyển nhân viên đơn nhiều dòng — scope công khai)."""
    s, c, n = t.s, t.c, len(t.c.goals)
    if getattr(t, "pending_asks", lambda: [])():
        return {"status": "blocked", "missing": ["answer_customer_questions_first"]}
    r = t.request(req_ref) if req_ref else None
    if r is None and not req_ref:
        last = next((o for o in reversed(t.steps) if o["status"] == "blocked" and o.get("request_ref")), None)
        r = t.request(last["request_ref"]) if last else None
    if r is None and getattr(s.reqs, "write_hold", None) == "target_only_turn":
        # V45 §8.4: câu chỉ thiếu đơn đích → hỏi đơn nào cho đúng yêu cầu vừa mở, không xin khách nói lại cả câu
        r = next((x for x in reversed(t.active_requests()) if x["kind"] in ORDER_OP_KINDS and x.get("target") is None), None)
    if s.reqs.hold or (r is None and (t.c.u or {}).get("ambiguity") == "needs_clarification"):
        g = ambiguous_hold_goals(t)
    elif r is None:
        return {"status": "blocked", "missing": ["nothing_to_clarify:no_request"]}
    elif r.get("semantic") and r["status"] == "held":
        if r["kind"] == "callback":
            c.facts["pending_callback"] = r.get("callback_at")
            g = ["confirm_callback_time"]
        elif r.get("missing") in ("transaction_unresolved", "created_order_change_unresolved"):
            g = ["ask_purchase_relation"]
        elif r.get("missing") in ("target_unresolved", "cart_line_unresolved"):
            names = [T._A().product_name(v["skus"][0]) for k, v in s.reqs.refmap.items()
                     if k.startswith("P") and v.get("type") == "product"]
            c.facts["which_products"] = list(dict.fromkeys(names))[:4]
            g = ["ask_which_product"] if len(c.facts["which_products"]) > 1 else ["ask_product"]
        elif r.get("missing") == "variant":
            c.facts['need_variant_for'] = ', '.join(T._A().product_name(line['sku']) for line in r.get('lines') or [])
            g = ['ask_variant']
        elif not r.get("missing") and not r.get("purchase_consent") and r.get("lines"):
            # v6p5 (23/11): giỏ nháp khách CHƯA đồng ý đặt (không thiếu gì) — không xin khách "nói lại"; có điều kiện tồn kho thì
            # tra kho rồi theo nhánh khách đã dặn (H13-031/032)
            g = _draft_reply(t, r)
        elif r.get("missing") == "quantity":
            # v6p4 (23/11): món đã rõ, chỉ thiếu số lượng kiểm được → hỏi đúng số lượng của món đó, không hỏi lại tên mẫu
            names = [T._A().product_name(x["sku"]) for x in r.get("lines") or [] if x.get("qty") is None]                 or [T._A().product_name(x) for x in ((r.get("target") or {}).get("skus") or ())]
            c.facts["quantity_for"] = list(dict.fromkeys(names))[:4]
            g = ["ask_quantity"]
        elif r.get("condition"):
            c.facts["condition"] = {"type": r["condition"]["type"], "text": r["condition"].get("span")}
            g = ["condition_pending"]
        else:
            g = ["ask_repeat"]
    elif any(str(m).startswith(("authorize:", "not_executed:")) for m in (t.blocked.get(r["id"]) or {}).get("missing") or [])             and (t.blocked[r["id"]].get("clarify") or t.blocked[r["id"]].get("goals")):
        # executor đã thử và bị từ chối (điều kiện / revision / hết hàng / COD…): câu trả lời có nguồn executor đã dựng
        last = t.blocked[r["id"]]
        g = list(last.get("clarify") or [])
    else:
        rd = readiness(t, r)
        if r["kind"] == "place_order" and set(rd["detail"]) & {"out_of_stock", "stock_condition_not_met"} \
                and (r.get("on_unavailable") or {}).get("action") == "cancel":
            _, ctx = _place_order_check(t, r, ref)
            sku = next(x for x in ctx["resolved"] if t.stock.get(x, {}).get("in_stock") is False)
            c.facts["quote"] = t.quotes.get(sku) or {"sku": sku, "name": T._A().product_name(sku)}
            c.facts["restock_expected"] = t.stock[sku].get("restock_expected")
            s.reqs._withdraw("place_order", s.turn_no, "stock_branch_withdraw", req_id=r["id"])
            c.goals += ["out_of_stock", "defer_ack"]
            return {"status": "ok", "goals": c.goals[n:], "terminal": True}
        if "new_variant_out_of_stock" in rd["detail"] and (r.get("on_unavailable") or {}).get("action") == "cancel":
            s.handoff_task = {"action": "cancel", "order_id": (r.get("target") or {}).get("order_id"),
                              "evidence": r["on_unavailable"]["evidence"]}
            if not _try_ext_cancel(t, (r.get("target") or {}).get("order_id")):
                T.h_cancel_request(c, None)
            s.reqs.settle(r, "confirmed_success", {"handoff_only": True})
            return {"status": "ok", "goals": c.goals[n:], "terminal": True}
        if rd["state"] in ("missing_evidence", "ready_executor_rechecks"):
            return {"status": "blocked", "missing": [f"nothing_to_clarify:{rd['state']}"], "readiness": rd}
        if r["kind"] == "place_order":
            obs, ctx = _place_order_check(t, r, ref)
        elif r["kind"] in ORDER_OP_KINDS:
            obs, ctx = _order_op_check(t, r, ref)
        else:
            obs, ctx = ({"status": "blocked", "missing": ["callback_time"], "clarify": ["defer_ack"]}, {}) \
                if rd["detail"] == ["callback_time"] else (None, {})
        if obs is not None:
            g = _clarify_from(t, r, obs, c, s)
        elif rd["state"] == "condition_unmet" and "out_of_stock" in rd["detail"]:
            from harness.tools import product_name
            oos = next(rv for rv in ctx.get("resolved") or [] if t.stock.get(rv, {}).get("in_stock") is False)
            c.facts["quote"] = t.quotes.get(oos) or {"sku": oos, "name": product_name(oos)}
            c.facts["restock_expected"] = (t.stock.get(oos) or {}).get("restock_expected") or c.facts["quote"].get("restock_expected")
            g = ["out_of_stock"]
        elif rd["state"] == "condition_unmet":
            g = condition_reply(t, r)                    # điều kiện của khách chưa thỏa / chờ: nói đúng điều kiện, chưa lên đơn
        else:
            g = []
        if not g and not (obs or {}).get("window_passed"):
            return {"status": "blocked", "missing": [f"nothing_to_clarify:{rd['state']}"], "readiness": rd}
    if "ask_address" in g and r is not None and r.get("kind") == "change_order_address":
        s.reqs.note_question(r, "address", s.turn_no)       # V48: ý định hỏi địa chỉ cho ĐÚNG request này (xác nhận khi câu gửi có)
    c.goals += [x for x in g if x not in c.goals]
    return {"status": "ok", "goals": c.goals[n:], "terminal": True}


def _finish(t, req_ref, ref):
    """Kết thúc lượt: còn ask chưa trả lời, hoặc yêu cầu CÓ ĐIỀU KIỆN mở trong lượt chưa được phản hồi (chưa thử thực hiện /
    chưa hỏi rõ / chưa báo điều kiện) → bị chặn. Phản hồi điều kiện KHÔNG bắt thực hiện hay đánh dấu hoàn thành khi điều kiện
    chưa thỏa (executor / request_state giữ yêu cầu ở trạng thái conditional)."""
    pend = t.pending_asks()
    cond = [r["id"] for r in t.pending_requests() if (r.get("condition") or (r.get("semantic") and r.get("purchase_consent")))
            and r["turn"] == t.s.turn_no and r["id"] not in t.addressed]
    # patch cuối 13/11: yêu cầu add_to_cart của lượt phải được phản hồi về giỏ (report_cart) — chỉ khi B2 bật reuse_quotes
    cart = ["respond_cart"] if t.reuse_quotes and t.cart_obligation() and not t.cart_reported else []
    if pend or cond or cart:
        return {"status": "blocked", "missing": [f"ask:{a}" for a in pend] + [f"respond_request:{x}" for x in cond] + cart}
    return {"status": "ok", "terminal": True}
