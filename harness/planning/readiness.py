from core.config import settings
from harness import planner_table as T
from harness.request_state import _parent
from harness.order_conditions import _ref_of, evaluate_condition
from harness.planning.catalog import OP_ACTION_VI, ORDER_OP_KINDS


def _order_for(t, r, ref):
    """Đơn đích của yêu cầu thao tác đơn, CHỈ từ bằng chứng order.status đã đọc trong lượt: target của yêu cầu (O#) / ref Jev
    chọn → phải có trong danh sách đơn của khách; không có target → chỉ khi khách có đúng một đơn. → (đơn | None, unique, lý do)."""
    if t.orders is None:
        return None, False, "read_order"
    if not t.orders:
        return None, False, "no_order"
    if settings.planner_variant == "b2_jev" and r["kind"] in ORDER_OP_KINDS:
        return _order_for_v45(t, r)
    oid = (r.get("target") or {}).get("order_id")
    if oid is None and ref:
        tg = t.order_ref(ref)
        oid = tg["order_id"] if tg else None
    if oid is not None:
        o = t.order_of(oid)
        # E1 v3: Jev chọn đúng đơn DUY NHẤT của khách bằng mã đơn → coi như đơn duy nhất (trước đây unique=False làm authorize
        # báo target_unresolved). Khách có nhiều đơn mà yêu cầu không có target → vẫn không cấp (Jev không đoán thay khách);
        # authorize / điều kiện / hạn đổi trả vẫn kiểm đầy đủ ở _commit_order_op.
        unique = bool(o) and (r.get("target") or {}).get("order_id") is None and len(t.orders) == 1
        return (o, unique, None) if o else (None, False, "order_target")
    if r["status"] != "needs_target" and len(t.orders) == 1:
        return t.orders[0], True, None
    return None, False, "order_target"


def _order_for_v45(t, r):
    """V45 (MP1, duyệt 15/11): đơn đích CHỈ từ căn cứ của khách đã ghi trên yêu cầu (request_state: mã đơn / sản phẩm / size–màu /
    focus / đồng ý đề nghị cho đơn cụ thể), đối chiếu danh sách order.status ĐÃ ĐỌC trong lượt. ref Jev và target_ref của bộ hiểu
    KHÔNG được dùng. Không có căn cứ → chỉ khi khách có đúng MỘT đơn (và câu không nêu đơn mơ hồ). Mã đơn lạ → chặn hẳn."""
    if r.get("target_block"):
        return None, False, r["target_block"]
    tgt = r.get("target") or {}
    if tgt.get("type") == "order" and r.get("target_basis"):
        o = t.order_of(tgt["order_id"])
        return (o, False, None) if o else (None, False, "order_target")
    if not tgt and not r.get("target_ambiguous") and r["status"] != "needs_target" and len(t.orders) == 1:
        return t.orders[0], True, None
    return None, False, "order_target"


def _turn_line_change(t):
    """v6p9: size / màu MỚI + lời gọi món của dòng trong yêu cầu đổi / trả của lượt (đã kiểm nguyên văn ở bộ hiểu)."""
    for it in (t.s.u_turn or {}).get("request_items") or []:
        if it.get("kind") in ("exchange", "return"):
            for ln in it.get("line_change") or []:
                if ln.get("size") or ln.get("color"):
                    return ln.get("size"), ln.get("color"), ln.get("product_span") or ""
    return None, None, ""


def _multi_line_variant(t, o):
    """v6p9 (23/11, H13-037): đơn NHIỀU món — dòng bị đổi + biến thể mới từ dữ liệu: size / màu mới (dòng của yêu cầu, rồi
    observation) + thuộc tính KHÔNG đổi lấy từ biến thể hiện tại của chính dòng đó → tra biến thể cùng sản phẩm trong catalog.
    Chỉ nhận khi có ĐÚNG MỘT dòng cho ra biến thể; không có / nhiều dòng → (None, None, "variant"), không đoán."""
    A, s = T._A(), t.s
    lsize, lcolor, pspan = _turn_line_change(t)
    slots = (s.u_turn or {}).get("slots") or {}
    size = lsize or slots.get("size") or s.pending_size
    color = lcolor or slots.get("color")
    if not size and not color:
        return None, None, "new_size"
    from harness.textnorm import strip_accents
    norm = lambda value: ' '.join(strip_accents(str(value)).casefold().split())
    named = {p['sku'] for p in A.mt.PRODUCTS if pspan and norm(pspan) in norm(p['name'])}
    cands = []
    for sku in dict.fromkeys(ln.get("sku") for ln in o.get("lines") or [] if ln.get("sku")):
        parent, ov = A.mt._parent(sku)
        if not parent or not ov or (named and parent["sku"] not in named):
            continue
        ts, tc = str(size or ov["size"]).upper(), color or ov["color"]
        if ts == str(ov["size"]).upper() and tc == ov["color"]:
            continue
        new = next((v["variant_sku"] for v in parent["variants"] if str(v["size"]).upper() == ts and v["color"] == tc), None)
        if new:
            cands.append((sku, new, "exchange_size" if tc == ov["color"] else "exchange_product"))
    if len(cands) == 1:
        return cands[0][1], cands[0][2], None
    return None, None, "variant"


def _exchange_variant(t, o):
    """Biến thể mới cho yêu cầu đổi của đơn o (logic B1, dữ liệu đã kiểm): mẫu khác parser catalog thấy trong câu → đổi mẫu;
    size bộ hiểu trả (hoặc size khách nói ở lượt trước của cùng yêu cầu) → đổi size cùng màu. → (sku | None, action, thiếu)."""
    A, s, c = T._A(), t.s, t.c
    if len({_parent(ln.get("sku")) for ln in o.get("lines") or [] if ln.get("sku")}) > 1:
        return _multi_line_variant(t, o)            # v6p9: đơn nhiều món không lấy dòng đầu làm dòng bị đổi
    parent, ov = A.mt._parent(o["sku"])
    other = [x for x in A.find_products(c.text) if x != parent["sku"]]
    if other:
        return A.find_variant(other[0], c.text, None, None) or other[0], "exchange_product", None
    slots = (s.u_turn or {}).get("slots") or {}
    proposed = (getattr(s.reqs, "exchange_choices", None) or {}).get(o["order_id"], {})
    color = slots.get("color") or proposed.get("color")
    if ov and color and color != ov["color"]:
        size = str(slots.get("size") or proposed.get("size") or ov["size"]).upper()
        new_sku = next((v["variant_sku"] for v in parent["variants"]
                        if str(v["size"]).upper() == size and v["color"] == color), None)
        return (new_sku, "exchange_product", None) if new_sku else (None, None, "variant")
    size = slots.get("size") or proposed.get("size") or s.pending_size
    if not size:
        return None, None, "new_size"
    size = str(size).upper()
    if not ov or size == str(ov["size"]).upper():
        return None, None, "new_size"
    new_sku = next((v["variant_sku"] for v in parent["variants"] if str(v["size"]).upper() == size and v["color"] == ov["color"]), None)
    return (new_sku, "exchange_size", None) if new_sku else (None, None, "variant")


# ---------------------------------------------------------------------- kiểm điều kiện ghi (KHÔNG tác dụng phụ) — v5

def _order_op_check(t, r, ref):
    """Mọi kiểm trước ghi của đổi địa chỉ / đổi / trả, KHÔNG ghi, KHÔNG authorize, KHÔNG đổi state yêu cầu.
    → (observation bị chặn | None, ctx). ctx["mode"]: write | no_change | already. Dùng chung cho commit (rồi mới authorize + ghi),
    cho `readiness` (dữ kiện gửi planner) và cho `clarify` (hỏi đúng phần thiếu)."""
    from harness.tools import product_name
    s, c = t.s, t.c
    kind = r["kind"]
    if getattr(s, "proxy_caller", False):
        return {"status": "blocked", "missing": ["identity"], "clarify": ["refuse_other_customer"]}, {}
    if kind in ("exchange", "return"):
        other = "return" if kind == "exchange" else "exchange"
        if s.reqs.has_active(other) or {kind, other} <= set((c.u or {}).get("requests") or []):
            return {"status": "blocked", "missing": ["exchange_or_return"], "clarify": ["ask_exchange_or_return"]}, {}
    o, unique, why = _order_for(t, r, ref)
    if o is None:
        if why == "read_order":
            return {"status": "blocked", "missing": ["read_order"]}, {}
        if why == "no_order":
            return {"status": "blocked", "missing": ["no_order"], "clarify": ["order_not_found"]}, {}
        return {"status": "blocked", "missing": [why if why == "order_not_owned" else "order_target"], "clarify": ["ask_which_order"],
                "clarify_facts": {"which_orders": [{"order_id": x["order_id"], "product": s._order_products(x)} for x in t.orders[-5:]],
                                  "which_orders_action": OP_ACTION_VI.get(kind)}}, {}
    oid = o["order_id"]
    ctx = {"o": o, "oid": oid, "unique": unique, "tgt": {"type": "order", "order_id": oid}, "mode": "write"}
    if kind == "change_order_address":
        # V45 §8.5: địa chỉ của lượt; không có thì địa chỉ khách đã nói cho CHÍNH yêu cầu (lượt hỏi chọn đơn trước đó)
        # V48: B2 chỉ dùng địa chỉ ĐÃ GẮN với chính request (lệnh trực tiếp / trả lời câu hỏi địa chỉ đã gửi); không lấy địa chỉ
        # mức lượt hay known. B3 giữ đường cũ.
        if settings.planner_variant == "b2_jev":
            # V51-A (16/11 — issue GEN-T10). (1) Trạng thái kết thúc theo order.status → không đổi địa chỉ (giới hạn an toàn do agent
            # chọn; mock BTC vẫn nhận). Chỉ change_order_address; đổi / trả giữ nguyên.
            if str(o.get("status") or "").lower() in TERMINAL_ORDER_STATUS:
                return {"status": "blocked", "missing": ["address_change_order_closed"], "clarify": ["address_change_unavailable"],
                        "clarify_facts": {"address_block": {"order_id": oid, "product": s._order_products(o), "why": "terminal",
                                                            "status": o.get("status")}}, "addr_block": oid}, ctx
            claim = r.get("order_state_claim") if settings.address_scope_gate else None
            if claim in ("delivered", "cancelled", "returned") and str(o.get("status") or "").lower() not in TERMINAL_ORDER_STATUS:
                # v6p11: khách kể đơn đã kết thúc nhưng hệ thống còn mở → không ghi, hỏi xác minh
                return {"status": "blocked", "missing": ["order_state_conflict"], "clarify": ["address_state_verify"],
                        "clarify_facts": {"address_state_verify": {"order_id": oid, "product": s._order_products(o), "claim": claim,
                                                                   "status": o.get("status")}}}, ctx
            # (2) Đơn ngoài cuộc chỉ được chọn vì khách có đúng một đơn (không căn cứ của khách) → hỏi xác nhận đơn, không ghi.
            if unique and oid not in {x["order_id"] for x in s.orders_created}:
                return {"status": "blocked", "missing": ["order_target"], "clarify": ["ask_which_order"],
                        "clarify_facts": {"which_orders": [{"order_id": oid, "product": s._order_products(o)}],
                                          "which_orders_action": OP_ACTION_VI.get(kind)}}, ctx
        address = s.reqs.bound_address(r) if settings.planner_variant == "b2_jev" else (c.slots.get("address") or r.get("op_address"))
        mine = next((x for x in s.orders_created if x["order_id"] == oid), None)
        current = (mine or {}).get("address") or o.get("address")
        if not address:
            return {"status": "blocked", "missing": ["address"], "clarify": ["ask_address"],
                    "clarify_facts": {"address_change": {"order_id": oid}}}, ctx
        ctx.update(address=address, mine=mine, current=current)
        if current and T._A().fold(current) == T._A().fold(address):
            ctx["mode"] = "no_change"
        return None, ctx
    multi_line = len({ln.get("sku") for ln in o.get("lines") or []}) > 1
    if multi_line:
        from harness import order_ext
        if kind != 'exchange' or not order_ext.line_sku_enabled():
            return {"status": "blocked", "missing": ["multi_line_order"], "clarify_fn": "handoff_multi_line"}, ctx
    if oid not in t.windows:
        return {"status": "blocked", "missing": [f"check_window:{t.oref_of(oid)}"]}, ctx
    d = t.windows[oid]
    od = o.get("created_on") or o.get("date")
    if d is not None and d.get("eligible") is False:
        return {"status": "blocked", "missing": ["window_passed"], "clarify": [] if s.window_told else ["exchange_window_passed"],
                "clarify_facts": {"old_order": {"order_id": oid, "product": s._order_products(o), "date": od}}, "window_passed": True}, ctx
    if d is not None and d.get("eligible") is None:
        return {"status": "blocked", "missing": ["window_undetermined"], "clarify": ["exchange_window_info"],
                "clarify_facts": {"exchange_window": {"order_id": oid, "created_ddmm": T._A()._ddmm(od), "days": d["days"],
                                                      "version": d["version"], "action": "trả hàng" if kind == "return" else "đổi hàng"}}}, ctx
    if kind == "return":
        ctx["key"] = (oid, "return", None)
        ctx["mode"] = "already" if ctx["key"] in s.updates_done else "write"
        return None, ctx
    new_sku, action, miss = _exchange_variant(t, o)
    if new_sku is None:
        return {"status": "blocked", "missing": [miss], "clarify": ["ask_variant" if miss == "variant" else "ask_new_size"],
                "clarify_facts": {"current_variant": product_name(o["sku"])}}, ctx
    if multi_line:
        lines = [line for line in o.get('lines') or [] if _parent(line.get('sku')) == _parent(new_sku)]
        if len(lines) != 1 or int(lines[0].get('qty') or 1) != 1:
            return {'status': 'blocked', 'missing': ['multi_line_order'], 'clarify_fn': 'handoff_multi_line'}, ctx
        ctx['line_sku'] = lines[0]['sku']
    vref = next((k for k, v in t.vrefs.items() if v["sku"] == new_sku), None)
    if vref is None:
        t.variant_refs()                       # chỉ đăng ký ref V# (ánh xạ tất định, không tool)
        vref = next((k for k, v in t.vrefs.items() if v["sku"] == new_sku), "V?")
    if new_sku not in t.stock:
        return {"status": "blocked", "missing": [f"read_stock:{vref}"]}, ctx
    if t.stock[new_sku].get("in_stock") is False:
        return {"status": "blocked", "missing": ["new_variant_out_of_stock"], "clarify": ["out_of_stock"],
                "clarify_facts": {"quote": {"sku": new_sku, "name": product_name(new_sku)},
                                  "restock_expected": t.stock[new_sku].get("restock_expected")}}, ctx
    ctx.update(new_sku=new_sku, action=action, key=(oid, action, new_sku))
    ctx["mode"] = "already" if ctx["key"] in s.updates_done else "write"
    return None, ctx


def _place_order_check(t, r, ref):
    """Mọi kiểm trước ghi của đặt hàng, KHÔNG ghi / authorize / park. → (observation bị chặn | None, ctx).
    ctx["mode"]: write | continuation (khách chỉ đọc thêm địa chỉ / thanh toán cho đơn vừa tạo cùng sản phẩm)."""
    from harness.request_state import RequestState
    from harness.tools import product_name
    s, c = t.s, t.c
    multi = [x for x in t.active_requests() if x["kind"] == "place_order" and not x.get("semantic")]
    if len(multi) > 1:
        return {"status": "blocked", "missing": ["which_request"], "clarify_fn": "multi_request"}, {}
    if r["status"] == "needs_target":
        return {"status": "blocked", "missing": ["target"], "clarify_fn": "ask_product_target"}, {}
    if r.get("semantic") and not r.get("intent_authorized"):
        return {"status": "blocked", "missing": [r.get("missing") or "purchase_intent"],
                "clarify_fn": "ask_product_target" if not r.get("target") else "semantic_intent"}, {}
    picked = False
    if r.get("selection"):
        skus = tuple(r["selection"]["skus"])
    elif r["target"] is not None:
        skus = tuple(r["target"]["skus"])
    else:
        p = t.product_ref(ref)
        sel = p["skus"] if p else RequestState.unambiguous_selection(s, r.get("inherit"))
        if not sel:
            return {"status": "blocked", "missing": ["target"], "clarify_fn": "ask_product_target"}, {}
        skus, picked = tuple(sel), True
    cheaper = None
    if settings.jev_write_gate and (r.get("selection") or r.get("cheaper_scope")):
        selection = r.get("selection") or {"sort": "cheapest", "skus": r.get("cheaper_scope")}
        compared = selection.get("skus") or []
        if len(compared) < 2:
            return {"status": "blocked", "missing": ["cheaper_scope_ambiguous"], "clarify": ["ask_which_product"]}, {}
        missing_prices = [f"read_quote:{_ref_of(t, x)}" for x in compared if x not in t.quotes]
        if missing_prices:
            return {"status": "blocked", "missing": missing_prices}, {}
        prices = {x: t.quotes[x].get("final_price_vnd") for x in compared}
        if not all(type(v) is int and v > 0 for v in prices.values()):
            return {"status": "blocked", "missing": ["cheaper_price_unresolved"], "clarify": ["ask_which_product"]}, {}
        best = (min if selection["sort"] == "cheapest" else max)(prices.values())
        winners = [sku for sku, value in prices.items() if value == best]
        if len(winners) != 1:
            return {"status": "blocked", "missing": ["cheaper_price_tie"], "clarify": ["ask_which_product"]}, {}
        cheaper = winners[0]
        previous = r.get("selection_resolved")
        if previous and previous != {"sku": cheaper, "prices": prices}:
            return {"status": "blocked", "missing": ["selection_price_changed"], "clarify": ["confirm_new_price"]}, {}
        skus = (cheaper,)
    resolved = []
    for sku in skus:
        rv = sku if r.get("semantic") and r.get("lines") and not r.get("selection") else s._target_variant(sku, c.text)
        p, v = T._A().mt._parent(rv)
        if p and p["variants"] and not v:
            return {"status": "blocked", "missing": [f"variant:{_ref_of(t, sku)}"], "clarify": ["ask_variant"],
                    "clarify_facts": {"need_variant_for": product_name(sku)}}, {}
        resolved.append(rv)
    ctx = {"resolved": resolved, "picked": picked, "mode": "write", "cheaper_target": cheaper}
    if r.get('existing_order_id'):
        if not s.reqs.authorized_payload(r):
            return {'status': 'blocked', 'missing': ['authorize:semantic_payload_changed']}, ctx
        if t.orders is None:
            return {'status': 'blocked', 'missing': ['read_order']}, ctx
        from harness.request_updates import line_quantities
        order = next((o for o in t.orders if o.get('order_id') == r['existing_order_id']), None)
        if not order or order.get('status') in ('cancelled', 'returned', 'delivered'):
            return {'status': 'blocked', 'missing': ['order_target'], 'clarify': ['ask_purchase_relation']}, ctx
        if line_quantities(order.get('lines') or []) != line_quantities(r.get('lines') or []):
            return {'status': 'blocked', 'missing': ['order_lines_incomplete'], 'clarify': ['ask_purchase_relation']}, ctx
        ctx.update(mode='existing_order', dup=order)
        return None, ctx
    if not r.get("additional"):
        dup, rel = s._order_overlap(resolved)
        if dup is not None and rel == "same":
            u = s.u_turn or {}
            if bool(set(u.get("slots") or {}) & {"address", "payment"}) or bool((u.get("refs") or {}).get("previous_address")):
                ctx.update(mode="continuation", dup=dup)
                return None, ctx
        if dup is not None:
            return {"status": "blocked", "missing": ["confirm_additional_order"], "clarify_fn": "additional_order",
                    "dup": dup["order_id"], "rel": rel, "resolved": resolved}, ctx
    missing = []
    exact = t.purchase_variant_refs()
    for rv in resolved:
        read_ref = rv if rv in exact else _ref_of(t, rv)
        if rv not in t.quotes or (rv in exact and type(t.quotes[rv].get("final_price_vnd")) is not int):
            missing.append(f"read_quote:{read_ref}")
        if rv not in t.stock or (rv in exact and type(t.stock[rv].get("in_stock")) is not bool):
            missing.append(f"read_stock:{read_ref}")
    if missing:
        return {"status": "blocked", "missing": missing}, ctx
    return None, ctx


# ---------------------------------------------------------------------- mức sẵn sàng (DỮ KIỆN dẫn xuất — duyệt 12/11)

MISSING_INFO = {"address", "new_size", "variant", "order_target", "target", "which_request", "confirm_additional_order",
                "order_lines_incomplete", "previous_product_ambiguous",
                "exchange_or_return", "callback_time", "order_not_owned"}      # V45: mã đơn khách nói không thuộc khách → hỏi đơn nào
CONDITION_UNMET = {"window_undetermined", "new_variant_out_of_stock"}
FORBIDDEN = {"identity", "window_passed", "multi_line_order", "no_order",
             "address_change_order_closed"}                 # V51-A: đổi địa chỉ đơn đã kết thúc (giới hạn an toàn của agent)
TERMINAL_ORDER_STATUS = {"delivered", "cancelled", "canceled", "returned", "completed"}
EVIDENCE_PREFIX = ("read_order", "check_window:", "read_stock:", "read_quote:")


def _classify(missing):
    for m in missing:
        if m in FORBIDDEN:
            return "forbidden"
    for m in missing:
        if m in MISSING_INFO or m.startswith("variant:"):
            return "missing_info"
    for m in missing:
        if m in CONDITION_UNMET:
            return "condition_unmet"
    if any(m == "read_order" or m.startswith(EVIDENCE_PREFIX) for m in missing):
        return "missing_evidence"
    return "missing_info"


def _condition_ctx(t, r):
    """ctx (đối tượng đã resolve) cho đánh giá điều kiện, không tác dụng phụ."""
    if r["kind"] == "place_order":
        return _place_order_check(t, r, None)[1]
    if r["kind"] in ORDER_OP_KINDS:
        return _order_op_check(t, r, None)[1]
    return {}


def condition_reply(t, r):
    """Phản hồi điều kiện chỉ từ bằng chứng đã có (không tool, không thực hiện nghiệp vụ). → goals (đã ghi facts)."""
    ev = evaluate_condition(t, r, _condition_ctx(t, r))
    if not ev:
        return []
    c = t.c
    if ev["goals"]:
        c.facts.update(ev["facts"])
        return list(ev["goals"])
    cond = r.get("condition") or {}
    if ev["state"] in ("missing_evidence", "executor", "met"):
        # chưa đủ bằng chứng / chưa thử thực hiện: chỉ nói rõ yêu cầu còn kèm điều kiện, CHƯA lên đơn (không hứa, không ghi)
        c.facts["condition"] = {"type": cond.get("type"), "text": cond.get("span") or None}
        return ["condition_pending"]
    return []


def readiness(t, r):
    """Mức sẵn sàng của MỘT yêu cầu — DỮ KIỆN dẫn xuất từ cùng các kiểm của commit, gửi planner để biết còn thiếu gì. KHÔNG cấp
    quyền, KHÔNG tự commit: khi thực hiện, executor vẫn chạy lại toàn bộ kiểm + authorize (request ID / revision / điều kiện) trước
    ghi. state: missing_info (cần khách nói thêm) | missing_evidence (chưa đọc giá/kho/đơn/hạn) | condition_unmet (điều kiện nghiệp
    vụ chưa thỏa: hết hàng, chưa xác định hạn, điều kiện của khách) | forbidden (bị cấm: quá hạn, người khác, đơn nhiều dòng…) |
    ready_executor_rechecks (đủ dữ kiện để THỬ thực hiện)."""
    s = t.s
    if s.reqs.hold:
        return {"request": r["id"], "state": "missing_info", "detail": [s.reqs.hold]}
    if r.get("semantic") and not r.get("intent_authorized"):
        return {"request": r["id"], "state": "missing_info", "detail": [r.get("missing") or "purchase_intent"]}
    ctx = {}
    if r["kind"] == "place_order":
        obs, ctx = _place_order_check(t, r, None)
    elif r["kind"] in ORDER_OP_KINDS:
        obs, ctx = _order_op_check(t, r, None)
    elif r["kind"] == "callback":
        has_time = bool(r.get('callback_at') or t.c.slots.get("callback_requested")) or bool(T._A().extractor.parse_relative_datetime(t.c.text, s.today))
        obs = None if has_time else {"status": "blocked", "missing": ["callback_time"]}
    else:
        obs = None
    if obs is not None:
        return {"request": r["id"], "state": _classify(obs.get("missing") or []), "detail": list(obs.get("missing") or [])}
    cond = evaluate_condition(t, r, ctx)
    if cond and cond["state"] in ("unmet", "pending"):
        return {"request": r["id"], "state": "condition_unmet", "detail": cond["detail"]}
    if cond and cond["state"] == "missing_evidence":
        return {"request": r["id"], "state": "missing_evidence", "detail": cond["detail"]}
    if r["kind"] == "place_order" and any(t.stock.get(rv, {}).get("in_stock") is False for rv in ctx.get("resolved") or []):
        return {"request": r["id"], "state": "condition_unmet", "detail": ["out_of_stock"]}
    return {"request": r["id"], "state": "ready_executor_rechecks",
            "detail": (cond["detail"] if cond else []) + [ctx.get("mode", "write")]}
