from core.config import settings
from harness import planner_table as T
from harness.request_state import _parent
from harness.planning.catalog import PRICE_ASKS


def _variant(t, sku):
    lines = [line for r in t.pending_requests() if r.get("semantic") for line in r.get("lines") or []
             if _parent(line["sku"]) == _parent(sku)]
    if len({line["sku"] for line in lines}) == 1:
        return lines[0]["sku"]
    return t.s._target_variant(sku, t.c.text)


def _size_group_quote(t, a):
    """Báo giá theo nhóm size cùng phụ thu: nhóm phụ thu thấp nhất là giá chính (SKU đại diện, không ghi như lựa chọn của khách); mỗi
    nhóm khác thêm size_groups[] {sizes, giá} — mọi giá đều từ pricing.get_quote. Thiếu dữ liệu → None (giữ đường hỏi size)."""
    from harness import variant_gate as VG
    from harness.tools import mt
    s, c = t.s, t.c
    if "quote" in c.facts:
        return None
    p, _ = mt._parent(a["target"])
    known = a.get("known") or {}
    rel = [x for x in (p or {}).get("variants") or []
           if all(VG._norm(x.get(f)) == VG._norm(v) for f, v in known.items()) and x.get("variant_sku")]
    excl = VG._promos_excluding(p or {}, getattr(s, "today", None)) if p else set()
    groups = {}
    for x in rel:
        groups.setdefault(VG._sig(x, excl), []).append(x)
    if len(groups) < 2:
        return None
    rep = lambda xs: next((x for x in xs if x.get("stock")), xs[0])["variant_sku"]          # noqa: E731
    deltas = sorted(groups)
    sizes = lambda xs: sorted({x.get("size") for x in xs}, key=VG._order)                  # noqa: E731
    q = s._quote(rep(groups[deltas[0]]), "advised")
    if q.get("final_price_vnd") is None:
        return None
    others = []
    for d in deltas[1:]:
        o = s._quote(rep(groups[d]), "alternative")
        if o.get("final_price_vnd") is None:
            return None
        others.append({"sizes": sizes(groups[d]), "final_price_vnd": o["final_price_vnd"]})
    q.update(representative=True, name=a["name"] + "".join(f" {VG.FIELD_VI.get(f, f)} {v}" for f, v in known.items()),
             base_sizes=sizes(groups[deltas[0]]), size_groups=others)
    t.quotes[q["sku"]] = q
    t.stock[q["sku"]] = {"in_stock": q.get("in_stock"), "qty": q.get("stock_qty"), "restock_expected": q.get("restock_expected")}
    c.facts["quote"] = q
    goals = ["out_of_stock"] if q.get("in_stock") is False else ["quote"]
    if q.get("in_stock") is False:
        c.facts["restock_expected"] = q.get("restock_expected")
    T._price_claim_target(c, q)
    if s.focus is None or _parent(s.focus) != _parent(a["target"]):
        s.focus, s.focus_by = a["target"], "planner"             # mẫu gốc: biến thể đại diện không là lựa chọn của khách
    c.goals += [g for g in goals if g not in c.goals]
    return {"status": "ok", "goals": goals, "result": {"sku": q["sku"], "final_price_vnd": q["final_price_vnd"],
                                                       "size_groups": others, "use": "size_group_quote"}}


def _read_quote(t, req_ref, ref):
    p = t.product_ref(ref)
    if p is None:
        return {"status": "blocked", "missing": ["valid_product_ref"]}
    s, c = t.s, t.c
    sku = p["skus"][0] if p.get("exact_variant") else _variant(t, p["skus"][0])
    for_commit = _parent(sku) in t.order_target_parents()
    if settings.b2_two_tier and not for_commit:
        # bước 2 (18/11): ĐỌC ≠ CÔNG BỐ. Giá / KM phụ thuộc thuộc tính biến thể khách chưa nói → không phát giá mẫu gốc; ghi lý do +
        # trường còn thiếu cho planner (chọn clarify_field). Mọi biến thể liên quan như nhau → báo giá ngay bằng SKU đại diện.
        from harness import variant_gate as VG
        a = VG.analyze(s, sku, c.text)
        if a["state"] == "needs" and a.get("fields") == ["size"]:
            # 25/11 (SAMPLE-04): giá chỉ còn phụ thuộc SIZE (phụ thu / KM loại trừ size) → báo giá ngay theo nhóm size cùng chữ ký
            # giá (mỗi nhóm một lời gọi pricing.get_quote, tool tự áp KM đúng size), không bắt khách nói size mới được biết giá
            ranged = _size_group_quote(t, a)
            if ranged is not None:
                return ranged
        if a["state"] in ("needs", "unavailable"):
            t.withheld = {**(getattr(t, "withheld", None) or {}), a["target"]: a}
            return {"status": "ok", "goals": [], "result": {"sku": a["target"], "price_withheld": True,
                                                            "why": "price_depends_on_variant" if a["state"] == "needs" else "variant_unavailable",
                                                            "missing_fields": a.get("fields"), "options": a.get("options")}}
        if a["state"] == "uniform":
            sku = a["sku"]
    q = s._quote(sku, "chosen" if for_commit else "advised")
    if settings.b2_two_tier and not for_commit and a["state"] == "uniform":
        VG.present(q, a)
    t.quotes[sku] = q
    t.stock[sku] = {"in_stock": q.get("in_stock"), "qty": q.get("stock_qty"), "restock_expected": q.get("restock_expected")}
    if q.get('discontinued'):
        c.facts['discontinued_name'] = q['name']
        c.facts['successor_name'] = T._A().product_name(q['successor_sku']) if q.get('successor_sku') else None
        if 'discontinued' not in c.goals:
            c.goals.append('discontinued')
    if for_commit and not any(a in t.asks() for a in ("price", "promo", "stock")):
        # bằng chứng cho yêu cầu đặt hàng (như B1 đọc trong executor): không thành block báo giá riêng trong câu trả lời
        return {"status": "ok", "goals": [], "result": {"sku": sku, "final_price_vnd": q.get("final_price_vnd"),
                                                         "in_stock": q.get("in_stock"), "stock_qty": q.get("stock_qty"),
                                                         "use": "commit_evidence"}}
    goals = []
    first = "quote" not in c.facts
    if first:
        c.facts["quote"] = q
        if not (q.get("discontinued") and q.get("successor_sku")):
            if q.get("in_stock") is False:
                goals.append("out_of_stock"); c.facts["restock_expected"] = q.get("restock_expected")
            else:
                goals.append("quote")
        T._price_claim_target(c, q)                 # khách nhắc giá khác: chỉ giải thích khi có provenance (dùng chung B1)
        if s.focus is None or _parent(s.focus) != _parent(sku):
            s.focus, s.focus_by = sku, "planner"
    elif _parent(c.facts["quote"]["sku"]) != _parent(sku):
        c.facts["alternative"] = q; goals.append("alternative_quote")
    c.goals += [g for g in goals if g not in c.goals]
    return {"status": "ok", "goals": goals, "result": {"sku": sku, "final_price_vnd": q.get("final_price_vnd"),
                                                      "in_stock": q.get("in_stock"), "stock_qty": q.get("stock_qty")}}


def _read_condition(t, req_ref, ref):
    r = t.request(req_ref)
    if not r or r["kind"] != "place_order" or (r.get("condition") or {}).get("type") != "attribute":
        return {"status": "blocked", "missing": ["valid_product_condition"]}
    skus = (r.get("target") or {}).get("skus") or (r.get("selection") or {}).get("skus") or ()
    if not skus:
        return {"status": "blocked", "missing": ["target"]}
    attribute = r["condition"].get("attribute")
    evidence = {}
    for sku in skus:
        parent = _parent(sku)
        rows = (t.s.tools.call("catalog.search", sku=parent) or {}).get("items") or []
        row = next((x for x in rows if x.get("sku") == parent), None)
        if row is None or not isinstance((row.get("attributes") or {}).get(attribute), bool):
            return {"status": "blocked", "missing": [f"attribute_evidence:{parent}:{attribute}"]}
        evidence[parent] = row["attributes"][attribute]
    r["condition_evidence"] = {"source": "catalog.search", "turn": t.s.turn_no, "attribute": attribute, "values": evidence}
    t.s.reqs._event("condition_evidence", id=r["id"], source="catalog.search", values=evidence)
    return {"status": "ok", "result": evidence}


def _variant_withhold(t):
    """Bước 2: đối tượng câu hỏi giá của lượt (như h_quote: mẫu so sánh / mẫu đang bàn; khách nêu đúng một mẫu thì mẫu đó) có phải
    giữ giá không → analysis | None."""
    from harness import variant_gate as VG
    c, s = t.c, t.s
    men = list(dict.fromkeys(_parent(x) for x in (getattr(s, "turn_mentioned", None) or []) if x))
    target = men[0] if len(men) == 1 else ((c.alt or (c.mentioned[-1] if c.mentioned else None)) if c.compare else s.focus)
    return VG.withhold(s, target, c.text) if target else None


def _clarify_field(t, req_ref, ref):
    """Bước 2 (18/11): hỏi khách ĐÚNG MỘT thuộc tính biến thể còn thiếu cho tác vụ báo giá rồi kết thúc lượt. ref = "<field>@<P#>".
    Code đã kiểm trường có ảnh hưởng + còn thiếu (danh mục chỉ dựng từ variant_gate). Lưu tác vụ đang chờ (đối tượng, trường, lý do,
    các câu hỏi giá của lượt) vào s.pending_clarify để lượt sau gắn câu trả lời rồi tiếp tục. Không tool, không ghi."""
    from harness import variant_gate as VG
    field, _, pref = str(ref or "").partition("@")
    p = t.product_ref(pref)
    if p is None or field not in VG.FIELDS:
        return {"status": "blocked", "missing": ["valid_clarify_target"]}
    s, c = t.s, t.c
    a = VG.analyze(s, p["skus"][0], c.text)
    if a["state"] != "needs" or field not in (a.get("fields") or []):
        return {"status": "blocked", "missing": ["field_not_needed"], "result": {"state": a["state"]}}
    if field == "size" and (c.facts.get("quote") or {}).get("size_groups"):
        return {"status": "blocked", "missing": ["quoted_by_size_group"]}   # đã báo đủ giá theo nhóm size trong lượt
    asks = [x for x in t.pending_asks() if x in PRICE_ASKS] or [x for x in t.asks() if x in PRICE_ASKS] or ["price"]
    prev = getattr(s, "pending_clarify", None) or {}
    same = prev.get("target") == a["target"] and prev.get("field") == field
    s.pending_clarify = {"task": "quote", "target": a["target"], "field": field, "purpose": "price_depends_on_variant",
                         "basis": a.get("basis"), "asks": asks, "turn": s.turn_no,
                         "tries": int(prev.get("tries") or 0) if same else 0}          # hỏi lại cùng trường: không đặt lại số lần
    c.facts["clarify_field"] = {"field": field, "field_vi": VG.FIELD_VI.get(field, field), "product": a["name"],
                                "options": (a.get("options") or {}).get(field) or []}
    goal = "ask_size_for_price" if field == "size" else "ask_variant"
    if goal not in c.goals:
        c.goals.append(goal)
    for x in asks:
        t.ask_outcome[x] = {"outcome": "needs_customer", "reason": f"clarify_field:{field}", "evidence": []}
    return {"status": "ok", "terminal": True, "goals": [goal], "result": {"asked": field, "product": a["name"]}}


def resume_pending_clarify(t):
    """Bước 2: đầu lượt — gắn câu trả lời của khách với tác vụ đang chờ. Khách nêu mẫu KHÁC / rút / từ chối → bỏ tác vụ. Thuộc tính đã
    đủ (biến thể rõ hoặc nhóm còn lại cùng giá-điều kiện) → mở lại đúng các câu hỏi giá đã chờ (planner phải trả lời). Khách nêu giá trị
    không có → báo phần thiếu (variant_unavailable). Vẫn thiếu → giữ thêm MỘT lượt rồi bỏ (không hỏi vòng lặp). → trace dict | None."""
    from harness import variant_gate as VG
    s, c = t.s, t.c
    pc = getattr(s, "pending_clarify", None)
    if not settings.b2_two_tier or not pc:
        return None
    u = c.u if isinstance(c.u, dict) else None
    full = s.u_turn or {}
    men = {_parent(x) for x in (getattr(s, "turn_mentioned", None) or []) if x}
    out = {"pending": {k: pc.get(k) for k in ("target", "field", "purpose", "asks", "turn")}}
    if men and pc["target"] not in men:
        s.pending_clarify = None
        return {**out, "action": "dropped", "why": "target_changed"}
    if (full.get("response") or {}).get("act") in ("decline", "defer") or full.get("withdrawn"):
        s.pending_clarify = None
        return {**out, "action": "dropped", "why": "declined_or_withdrawn"}
    a = VG.analyze(s, pc["target"], c.text)
    if a["state"] in ("resolved", "uniform", "no_variants"):
        if u is not None:
            u["asks"] = list(dict.fromkeys(list(u.get("asks") or []) + list(pc["asks"])))
        s.pending_clarify = None
        return {**out, "action": "resumed", "state": a["state"], "sku": a.get("sku")}
    if a["state"] == "unavailable":
        c.facts["variant_unavailable"] = {"product": a["name"], "said": a.get("known"), "fields": a.get("fields"), "options": a.get("options")}
        if "variant_unavailable" not in c.goals:
            c.goals.append("variant_unavailable")
        s.pending_clarify = {**pc, "turn": s.turn_no}
        return {**out, "action": "told_unavailable"}
    pc["tries"] = int(pc.get("tries") or 0) + 1
    if pc["tries"] > 1:
        s.pending_clarify = None
        return {**out, "action": "dropped", "why": "unanswered_twice"}
    return {**out, "action": "kept", "missing": a.get("fields")}


def _has_fee_condition(t):
    return any((r.get("condition") or {}).get("type") == "fee_free" for r in t.order_ops_active())


def _read_stock(t, req_ref, ref):
    if str(ref or "").startswith("V"):
        t.variant_refs()
        v = t.vrefs.get(ref)
        if v is None:
            return {"status": "blocked", "missing": ["valid_variant_ref"]}
        inv = t.s.tools.call("inventory.check", sku=v["sku"])
        t.stock[v["sku"]] = {"in_stock": inv.get("in_stock"), "qty": inv.get("qty"), "restock_expected": inv.get("restock_expected")}
        if settings.write_path_gate and _has_fee_condition(t):
            # v6p12: điều kiện fee_free cần giá biến thể mới (chênh lệch khách phải trả) — đọc cùng bước, chỉ làm bằng chứng
            q = t.s.tools.call("pricing.get_quote", sku=v["sku"], customer_phone=(t.s.customer or {}).get("phone") or t.s.phone)
            if isinstance(q, dict) and not q.get("error"):
                t.quotes.setdefault(v["sku"], q)
        return {"status": "ok", "goals": [], "result": {"sku": v["sku"], "in_stock": inv.get("in_stock"), "for": "exchange"}}
    p = t.product_ref(ref)
    if p is None:
        return {"status": "blocked", "missing": ["valid_product_ref"]}
    sku = p["skus"][0] if p.get("exact_variant") else _variant(t, p["skus"][0])
    inv = t.s.tools.call("inventory.check", sku=sku)
    t.stock[sku] = {"in_stock": inv.get("in_stock"), "qty": inv.get("qty"), "restock_expected": inv.get("restock_expected")}
    goals = []
    q = t.c.facts.get("quote")
    if inv.get("in_stock") is False and q and q.get("sku") == sku and "out_of_stock" not in t.c.goals:
        t.c.goals = [g for g in t.c.goals if g != "quote"] + ["out_of_stock"]
        t.c.facts["restock_expected"] = inv.get("restock_expected")
        goals = ["out_of_stock"]
    return {"status": "ok", "goals": goals, "result": {"sku": sku, "in_stock": inv.get("in_stock"), "qty": inv.get("qty")}}


def _read_order(t, req_ref, ref):
    """Tra đơn của khách (một lần order.status). Là câu trả lời (block tình trạng đơn) khi khách hỏi đơn / địa chỉ giao hoặc
    không có thao tác đơn nào đang chờ; là bằng chứng cho thao tác đơn thì không thêm block."""
    if ref and ref != "none" and t.order_ref(ref) is None and not t.s.reqs.refmap.get(ref):
        return {"status": "blocked", "missing": ["valid_order_ref"]}
    s, c = t.s, t.c
    t.orders = list(s._customer_orders())
    from harness.request_state import known_orders
    for record in known_orders(s):
        current = next((o for o in t.orders if o.get('order_id') == record['order_id']), None)
        if current:
            record.update({k: current[k] for k in ('sku', 'qty', 'price_vnd', 'total_vnd', 'address', 'status') if k in current})
            record['lines'] = [{k: line[k] for k in ('sku', 'qty', 'price_vnd') if k in line} for line in current.get('lines') or []]
    informational = bool({"order_status", "delivery_address"} & set(t.asks())) or c.it == "order_status" or not t.order_ops_active()
    goals = []
    if informational:
        goals = s._orders_view(t.orders, c.facts)
        c.goals += [g for g in goals if g not in c.goals]
    return {"status": "ok", "goals": goals, "result": {"orders": [o.get("order_id") for o in t.orders][-5:],
                                                      "use": "answer" if informational else "op_evidence"}}


def _check_window(t, req_ref, ref):
    """Hạn đổi / trả của MỘT đơn đã đọc trong lượt, theo phiên bản chính sách ở ngày tạo đơn (planner_policy.exchange_window).
    Kết quả là bằng chứng; quá hạn / chưa xác định được thì nêu cho khách (không ghi)."""
    from harness.planner_policy import exchange_window
    tg = t.order_ref(ref)
    if tg is None:
        return {"status": "blocked", "missing": ["valid_order_ref"]}
    if t.orders is None:
        return {"status": "blocked", "missing": ["read_order"]}
    o = t.order_of(tg["order_id"])
    if o is None:
        return {"status": "blocked", "missing": ["order_not_in_customer_orders"]}
    s, c = t.s, t.c
    od = o.get("created_on") or o.get("date")
    d = exchange_window(o, s.today) if od else None
    t.windows[o["order_id"]] = d
    if d is not None:
        c.facts["exchange_policy"] = d
    return {"status": "ok", "goals": [], "result": {"order_id": o["order_id"],
                                                   "eligible": None if d is None else d.get("eligible"),
                                                   "days": (d or {}).get("days"), "version": (d or {}).get("version")}}


def _read_policy(t, req_ref, ref):
    n = len(t.c.goals)
    T.h_policy_answer(t.c, None)
    t.policy = t.c.facts.get("policy")
    return {"status": "ok", "goals": t.c.goals[n:], "result": {"chunks": [h["chunk_id"] for h in t.policy or []]}}
