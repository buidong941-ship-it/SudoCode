from core.config import settings
from harness import planner_table as T
from harness.request_state import _parent
from harness.planning.catalog import (
    ASKED_IN_QUOTE, ASK_HANDLERS, ATTR_LABELS, ATTR_TERM_KEYS, COMMON_RESPONSE_GOALS, PRICE_ASKS,
    RESPONDED, TOPIC_EVIDENCE, _QUOTE_TOPICS,
)
from harness.planning.reads import _read_order, _read_quote, _variant, _variant_withhold


def _question_goal(g):
    from core.llm.generator import QUESTION_GOALS
    return g in QUESTION_GOALS or g == "ask_need"


def _record_tool_evidence(t, new_log, facts_before):
    """S7 (13/11): bằng chứng tool do handler trả lời đọc trong CHÍNH hành động này → bằng chứng của lượt, đúng đối tượng:
    inventory.check(sku=X) → t.stock[X]; pricing.get_quote(sku=X, không basket) → t.quotes[X] CHỈ khi facts.quote / alternative
    được gán MỚI trong hành động này đúng SKU X (view báo giá dùng chung). Không cache ngoài lượt; một quote không đại diện giỏ."""
    c = t.c
    fresh = {k: c.facts.get(k) for k in ("quote", "alternative")
             if isinstance(c.facts.get(k), dict) and c.facts.get(k) is not facts_before.get(k)}
    for tc in new_log:
        a, r = tc.get("args") or {}, tc.get("result")
        if not isinstance(r, dict) or r.get("error"):
            continue
        if tc.get("name") == "inventory.check" and a.get("sku"):
            t.stock[a["sku"]] = {"in_stock": r.get("in_stock"), "qty": r.get("qty"), "restock_expected": r.get("restock_expected")}
        elif tc.get("name") == "pricing.get_quote" and a.get("sku") and not a.get("basket_skus"):
            view = next((v for v in fresh.values() if v.get("sku") == a["sku"]), None)
            if view is not None:
                t.quotes[a["sku"]] = view


def _evidence_of(t, topic, new_log, new_goals, facts_before):
    """Bằng chứng của lần trả lời: [{"kind", "ref"}]. kind: tool:<tên> (đúng đối tượng của câu trả lời) | catalog | policy |
    window (hạn đổi trả theo đơn + phiên bản chính sách) | vetted_block (goal mẫu cố định)."""
    c, ev = t.c, []
    answer_skus = {(c.facts.get(k) or {}).get("sku") for k in ("quote", "alternative") if isinstance(c.facts.get(k), dict)}
    for tc in new_log:
        a, r, name = tc.get("args") or {}, tc.get("result"), tc.get("name")
        if not isinstance(r, dict) or r.get("error"):
            continue
        if name in ("pricing.get_quote", "inventory.check"):
            if a.get("sku") in answer_skus:
                ev.append({"kind": f"tool:{name}", "ref": a["sku"]})
        elif name == "pricing.quote_order":
            if c.facts.get("cart") is not facts_before.get("cart") or c.facts.get("cod_total_vnd") is not None:
                ev.append({"kind": "tool:pricing.quote_order", "ref": ",".join(str(x.get("sku")) for x in a.get("lines") or [])})
        elif name == "order.status":
            ev.append({"kind": "tool:order.status", "ref": "customer_orders"})
    if t.reuse_quotes:                       # view dùng lại: bằng chứng là lần đọc tool ĐÃ có trong chính lượt này, cùng SKU
        have = {(e["kind"], e["ref"]) for e in ev}
        for sku in answer_skus:
            if sku in t.quotes and ("tool:pricing.get_quote", sku) not in have:
                ev.append({"kind": "tool:pricing.get_quote", "ref": sku, "reused_this_turn": True})
            if sku in t.stock and ("tool:inventory.check", sku) not in have:
                ev.append({"kind": "tool:inventory.check", "ref": sku, "reused_this_turn": True})
    if topic == "refund_amount" and isinstance(c.facts.get("refund"), dict):
        basis = c.facts["refund"].get("basis")
        ev.append({"kind": "tool:order.update" if basis in ("return_request", "exchange_difference") else "tool:order.status",
                   "ref": c.facts["refund"].get("order_id")})
    if topic == "refund_amount" and "order_updated" in new_goals and isinstance(c.facts.get("update"), dict):
        ev.append({"kind": "tool:order.update", "ref": c.facts["update"].get("order_id")})
    if "policy_answer" in new_goals and c.facts.get("policy") and c.facts.get("policy") is not facts_before.get("policy"):
        ev += [{"kind": "policy", "ref": h.get("chunk_id")} for h in c.facts["policy"]]
    if "exchange_window_info" in new_goals and c.facts.get("exchange_window"):
        ev.append({"kind": "window", "ref": c.facts["exchange_window"].get("order_id")})
    if isinstance(c.facts.get("product_warranty"), dict) and c.facts.get("product_warranty") is not facts_before.get("product_warranty"):
        ev.append({"kind": "catalog", "ref": f"{c.facts['product_warranty'].get('product')}.warranty_months"})
    if isinstance(c.facts.get("attribute_answer"), dict) and c.facts.get("attribute_answer") is not facts_before.get("attribute_answer"):
        aa = c.facts["attribute_answer"]
        ev += [{"kind": "catalog", "ref": f"{aa['sku']}.{x['key']}"} for x in aa.get("items") or []]
    ev += [{"kind": "vetted_block", "ref": g} for g in new_goals if g in ("cod_ok", "cod_limit")]
    return ev


def _attr_terms(c):
    """Thuật ngữ thuộc tính trong câu: (khóa catalog có trong bảng tĩnh, thuật ngữ cụ thể KHÔNG có khóa — chứng nhận / xuất xứ)."""
    import re
    f = c.f or ""
    keys = [k for k, terms in ATTR_TERM_KEYS.items() if any(re.search(rf"\b{re.escape(x)}\b", f) for x in terms)]
    unkeyed = [m.group(0) for m in T._A().ATTR_ASK_RX.finditer(f)]
    return keys, unkeyed


def _trial_total(t):
    """S4 v6p13: khách hỏi tổng tiền cho N cái của MỘT mẫu khi chưa có giỏ → pricing.quote_order chỉ để báo giá (không tạo đơn,
    không thêm giỏ). Cần một sản phẩm cha, biến thể đã xác định nếu mẫu có biến thể, số lượng nói trong chính lượt này."""
    c, s = t.c, t.s
    skus = list(dict.fromkeys(c.mentioned or ([s.focus] if s.focus else [])))
    if len({_parent(x) for x in skus}) != 1 or not (s.qty_obs and s.qty_obs[0] == s.turn_no and 1 <= s.qty_obs[1] <= 20):
        return
    rv = s._resolve_variant(skus[-1], c.text)
    p, v = T._A().mt._parent(rv)
    if not p or (p["variants"] and not v):
        return
    oq = s._quote_order([{"sku": rv, "qty": s.qty_obs[1]}])
    if oq:
        c.facts["cart"] = {**s._cart_facts(oq), "trial": True}
        c.goals.append("cart_total")


def _answer_attribute(t):
    """S3 (13/11): trả lời thuộc tính bằng payload catalog đúng SKU / khóa / giá trị — adapter B2, KHÔNG sửa h_attr_check chung,
    không đọc giá chỉ để mượn renderer. Sản phẩm: một sản phẩm cha duy nhất trong câu, hoặc mẫu đang bàn khi câu không nhắc mẫu
    nào; nhiều mẫu → hỏi mẫu nào (không lấy phần tử cuối). Thuật ngữ có khóa và catalog có giá trị → facts.attribute_answer (renderer
    đọc nguyên văn câu mẫu ATTR_PHRASE). Thuật ngữ cụ thể không có khóa / không có giá trị → khối no_info (thiếu nguồn). Không nhận
    ra thuộc tính nào → không làm gì (noop, ask còn nghĩa vụ)."""
    A, s, c = T._A(), t.s, t.c
    from harness.renderer import ATTR_PHRASE
    keys, unkeyed = _attr_terms(c)
    pars = list(dict.fromkeys(A.mt._parent(x)[0]["sku"] for x in c.mentioned or [] if A.mt._parent(x)[0]))
    if len(pars) > 1:
        c.goals += [g for g in ["ask_product"] if g not in c.goals]
        return {"reason": "ambiguous_product"}
    par_sku = pars[0] if pars else (A.mt._parent(s.focus)[0] or {}).get("sku") if s.focus else None
    if not par_sku:
        c.goals += [g for g in ["ask_product"] if g not in c.goals]
        return {"reason": "no_product"}
    par = A.mt._parent(par_sku)[0]
    attrs = (par or {}).get("attributes") or {}
    if settings.doc_answer and (not keys and not unkeyed or [k for k in keys if k not in attrs] or unkeyed):
        # S3 v6p14: catalog không có / không đủ khóa → đọc câu nguyên văn trong tài liệu thông số của ĐÚNG hãng mẫu này; ý không có
        # câu nào trả lời → nói không có thông tin. Khóa catalog có giá trị vẫn đọc từ catalog như cũ.
        da = T.doc_answer(c, sku=par_sku)
        if da:
            items = [{"key": k, "value": attrs[k]} for k in keys if k in attrs and ATTR_PHRASE.get(k) and ATTR_PHRASE[k](attrs[k])]
            if items:
                c.facts["attribute_answer"] = {"sku": par_sku, "product": par["name"], "items": items, "source": "catalog"}
            c.facts["policy"] = (c.facts.get("policy") or []) + da["policy"]
            c.facts["doc_answer"] = {"sentences": da["sentences"], "unknown": da["unknown"]}
            c.goals += [g for g in ["doc_answer"] if g not in c.goals]
            return {"reason": "doc_answer", "product": par_sku}
    if not keys and not unkeyed:
        # patch cuối 13/11: không nhận ra thuộc tính nào → HỎI ĐÚNG NỘI DUNG (thông tin gì về mẫu này), gợi ý thông tin catalog có;
        # không đọc giá, không đoán thuộc tính, không để ask treo gây lặp
        opts = [ATTR_LABELS[k] for k in ATTR_LABELS if k in attrs and ATTR_PHRASE.get(k) and ATTR_PHRASE[k](attrs[k])]
        c.facts["attribute_ask"] = {"product": par["name"], "options": opts[:4]}
        c.goals += [g for g in ["ask_which_attribute"] if g not in c.goals]
        return {"reason": "no_attribute_term", "product": par_sku}
    items, missing = [], list(unkeyed)
    for k in keys:
        fn = ATTR_PHRASE.get(k)
        if k in attrs and fn and fn(attrs[k]):
            items.append({"key": k, "value": attrs[k]})
        else:
            missing.append(k)
    if items:
        c.facts["attribute_answer"] = {"sku": par_sku, "product": par["name"], "items": items, "source": "catalog"}
    if missing:
        c.facts["unknown_topic"] = missing[0]
        if "no_info" not in c.goals:
            c.goals.append("no_info")
        s._why("attr_unknown", f"{par_sku}: {missing[0]}")
    return {"reason": ("partial_missing:" + ",".join(missing)) if items and missing else None, "product": par_sku}


def customer_product(t):
    """Mẫu CỦA CHÍNH KHÁCH để giữ đúng chủ đề (A1/A2 15/11, không đoán ý): sản phẩm cha parser catalog thấy trong câu (c.mentioned)
    — đúng một → mẫu đó, nhiều → mơ hồ; không nhắc mẫu nào → mẫu đang bàn (s.focus: lời khách trong cuộc / memory của khách).
    → (sản phẩm cha dict | None, "one" | "ambiguous" | "none")."""
    A, s, c = T._A(), t.s, t.c
    pars = list(dict.fromkeys(A.mt._parent(x)[0]["sku"] for x in c.mentioned or [] if A.mt._parent(x)[0]))
    if len(pars) > 1:
        return None, "ambiguous"
    par_sku = pars[0] if pars else (_parent(s.focus) if s.focus else None)
    par = A.mt._parent(par_sku)[0] if par_sku else None
    return (par, "one") if par else (None, "none")


def ask_which_attribute(c, par):
    """Câu hỏi lại ĐÚNG nội dung về một mẫu (goal ask_which_attribute), gợi ý thông tin catalog có của mẫu. Không gọi tool."""
    from harness.renderer import ATTR_PHRASE
    attrs = (par or {}).get("attributes") or {}
    opts = [ATTR_LABELS[k] for k in ATTR_LABELS if k in attrs and ATTR_PHRASE.get(k) and ATTR_PHRASE[k](attrs[k])]
    c.facts["attribute_ask"] = {"product": par["name"], "options": opts[:4]}
    c.goals += [g for g in ["ask_which_attribute"] if g not in c.goals]


def _evaluate_named(t):
    """Sửa sau DI24 (18/11, chỉ khi B2_TWO_TIER + phạm vi consult_named): câu "tư vấn / có hợp không" về ĐÚNG mẫu khách nêu → đọc giá +
    kho từng mẫu theo ref (cùng bước read_quote, kể cả điều kiện phát giá theo biến thể nếu có), một mẫu + khách nêu ngân sách → so ngân
    sách (không đề xuất mẫu thay thế). Không khảo sát nhóm, không gợi ý mẫu khác."""
    c, s = t.c, t.s
    sc = t.consult_scope or {}
    done = []
    for ref in sc.get("refs") or []:
        obs = _read_quote(t, None, ref)
        done.append({"ref": ref, "status": obs.get("status"), "withheld": bool((obs.get("result") or {}).get("price_withheld"))})
    b = (c.slots or {}).get("budget_vnd") or (sc.get("constraints") or {}).get("budget_max_vnd")
    q = c.facts.get("quote") if isinstance(c.facts.get("quote"), dict) else None
    if b and len(sc.get("refs") or []) == 1 and q and q.get("final_price_vnd"):
        c.facts["budget_fit"] = {"budget_vnd": b, "final_price_vnd": q["final_price_vnd"], "within_budget": q["final_price_vnd"] <= b,
                                 "product": q.get("name"), "no_alternative_offered": True}
        if "budget_fit" not in c.goals:
            c.goals.append("budget_fit")
    return {"reason": "named_scope_evaluate", "refs": done}


def _recommend_customer_product(t):
    """A1 (15/11, duyệt): bước gợi ý (h_recommend) KHÔNG cho nội dung nào (không xác định danh mục, hoặc gợi ý trùng mẫu đang bàn)
    mà khách có mẫu của chính mình → đọc giá + kho ĐÚNG mẫu đó (tool) và hỏi khách muốn biết thông tin gì về mẫu đó. Không gợi ý
    mẫu khác, không đoán ý. Kết quả ask là needs_customer (báo giá tự động KHÔNG phải đã trả lời câu tư vấn). Nhiều mẫu trong câu →
    hỏi mẫu nào. Không có mẫu nào → None (giữ hành vi cũ của h_recommend)."""
    s, c = t.s, t.c
    par, kind = customer_product(t)
    if kind == "ambiguous":
        c.goals += [g for g in ["ask_product"] if g not in c.goals]
        return {"reason": "recommend_none:ambiguous_product", "a1": True}
    if par is None:
        return None
    sku = _variant(t, par["sku"])
    q = s._quote(sku, "advised")
    if isinstance(q, dict) and q.get("final_price_vnd") is not None:
        t.quotes[sku] = q
        t.stock[sku] = {"in_stock": q.get("in_stock"), "qty": q.get("stock_qty"), "restock_expected": q.get("restock_expected")}
        if "quote" not in c.facts:
            c.facts["quote"] = q
            g = "out_of_stock" if q.get("in_stock") is False else "quote"
            if g == "out_of_stock":
                c.facts["restock_expected"] = q.get("restock_expected")
            c.goals += [x for x in [g] if x not in c.goals]
    ask_which_attribute(c, par)
    return {"reason": "recommend_none:customer_product", "product": par["sku"], "a1": True}


CATEGORY_LABEL = {"gia-dung/may-loc-khong-khi": "máy lọc không khí", "gia-dung/may-loc-nuoc": "máy lọc nước",
                  "gia-dung/noi-chien": "nồi chiên", "gia-dung/quat": "quạt", "thoi-trang/giay": "giày", "thoi-trang/ao": "áo khoác",
                  "me-be": "đồ mẹ và bé"}          # nhãn đọc cho khách của nhóm trong CATEGORY_WORDS (danh mục catalog, không phải từ khóa ca)


def _cat_of(sku):
    p = T._A().mt._parent(sku)[0] if sku else None
    return (p or {}).get("category") or ""


def _in_cat(sku, cat):
    c = _cat_of(sku)
    return bool(c) and (c == cat or c.startswith(cat + "/") or c.startswith(cat))


def _named_categories(t):
    """Nhóm hàng câu khách NÊU ĐÍCH DANH (CATEGORY_WORDS của catalog), theo thứ tự xuất hiện, không trùng."""
    import re
    A = T._A()
    f = A.fold(t.c.text)
    hits = []
    for w, cat in A.CATEGORY_WORDS:
        m = re.search(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])", f)
        if m and cat not in [c for _, c in hits]:
            hits.append((m.start(), cat))
    return [c for _, c in sorted(hits)]


def _category_switch(t):
    """V52-B (16/11): câu hỏi tư vấn nêu NHÓM HÀNG mà không nêu mẫu cụ thể, và mẫu đang bàn KHÔNG thuộc nhóm đó → đối tượng câu hỏi là
    nhóm được nêu, không phải mẫu đang bàn. Chỉ B2. → [nhóm] | None (không áp → luồng cũ)."""
    c, s = t.c, t.s
    if settings.planner_variant != "b2_jev" or c.mentioned or c.alt or getattr(c, "name_choices", None):
        return None
    cats = _named_categories(t)
    if not cats or (len(cats) == 1 and s.focus and _in_cat(s.focus, cats[0])):
        return None                                     # không nêu nhóm / nêu đúng nhóm của mẫu đang bàn → luồng cũ
    return cats                                         # nhóm khác, hoặc NHIỀU nhóm (kể cả có nhóm của mẫu đang bàn) → hỏi rõ


def _discussed_in(s, cat):
    return next((d for d in reversed(s.discussed or []) if _in_cat(d, cat)), None)


def ask_object(t):
    """V52 (16/11): ĐỐI TƯỢNG của câu hỏi tư vấn ở lượt này + CĂN CỨ, từ dữ liệu hiện có (mẫu khách nêu, nhóm hàng khách nêu, mẫu đã
    bàn, mẫu đang bàn). CÙNG hàm cho state gửi Jev, mô tả bước answer_ask và executor (_answer_ask → _answer_category), để Jev thấy đúng
    đối tượng mà bước trả lời sẽ dùng. Chỉ đọc. Không đổi giỏ / đơn / yêu cầu."""
    from harness.tools import product_name
    c, s = t.c, t.s
    if c.mentioned:
        return {"object": product_name(c.mentioned[-1]), "sku": c.mentioned[-1], "basis": "khách nêu mẫu ở lượt này", "scope": "mentioned"}
    sw = _category_switch(t)
    if sw:
        if len(sw) > 1:
            return {"object": " / ".join(CATEGORY_LABEL.get(x, x) for x in sw), "categories": sw,
                    "basis": "khách nêu nhiều nhóm hàng — bước trả lời hỏi khách xem nhóm nào trước", "scope": "categories"}
        prev = _discussed_in(s, sw[0])
        if prev:
            return {"object": product_name(prev), "sku": prev, "categories": sw, "scope": "category_return",
                    "basis": "khách nêu nhóm hàng — quay lại mẫu đã bàn trong nhóm"}
        return {"object": CATEGORY_LABEL.get(sw[0], sw[0]), "category": sw[0], "categories": sw, "scope": "category_new",
                "basis": "khách nêu nhóm hàng chưa bàn — bước trả lời gợi ý mẫu trong nhóm"}
    if s.focus:
        return {"object": product_name(s.focus), "sku": s.focus, "basis": "mẫu đang bàn (câu không nêu mẫu / nhóm khác)", "scope": "focus"}
    return {"object": None, "basis": "chưa có đối tượng — bước trả lời hỏi khách quan tâm gì", "scope": "none"}


def question_scope(t):
    """P1 (17/11): phạm vi câu hỏi tư vấn của lượt, CHỐT ở lần gọi đầu (trước bước nào chạy) và giữ nguyên cả lượt — bước gợi ý có thể
    đổi s.focus giữa vòng Jev, phạm vi không được đổi theo. None khi lượt không có câu hỏi còn nghĩa vụ phản hồi."""
    if not hasattr(t, "_qscope"):
        t._qscope = ask_object(t) if t.pending_asks() else None
    return t._qscope


def outside_question_scope(t, skus):
    """P1: True khi MỌI SKU của ứng viên nằm ngoài nhóm hàng khách vừa nêu (phạm vi theo nhóm hàng), và ứng viên KHÔNG là đích của
    yêu cầu đặt hàng còn hiệu lực (bằng chứng cho yêu cầu giao dịch vẫn được đọc). Phạm vi theo mẫu nêu tên đã có lọc F2; phạm vi
    mẫu đang bàn / chưa có đối tượng → không lọc."""
    qs = question_scope(t)
    if not qs or qs.get("scope") not in ("categories", "category_new", "category_return"):
        return False
    par = {_parent(x) for x in skus}
    if par & t.order_target_parents():
        return False
    if qs["scope"] == "category_return":
        return _parent(qs["sku"]) not in par
    return not any(_in_cat(x, cat) for x in par for cat in qs["categories"])


def _answer_category(t, cats):
    """V52-B: trả lời theo nhóm hàng được nêu. Một nhóm: mẫu ĐÃ bàn trong nhóm (gần nhất) → báo giá / kho đúng mẫu đó; chưa bàn → gợi ý
    trong nhóm (h_recommend, giá / kho từ tool). Nhiều nhóm → hỏi khách muốn xem nhóm nào trước. Đổi mẫu ĐANG TƯ VẤN (focus) nhưng không
    đụng giỏ / đơn / yêu cầu chờ; mẫu cũ vẫn trong danh sách đã bàn để khách quay lại. Không ghi."""
    c, s = t.c, t.s
    if len(cats) > 1:
        c.facts["which_products"] = [CATEGORY_LABEL.get(x, x) for x in cats]
        if "ask_which_product" not in c.goals:
            c.goals.append("ask_which_product")
        return {"reason": "multi_category"}
    cat = cats[0]
    prev = _discussed_in(s, cat)
    if prev:
        s.focus, s.focus_by = prev, "category_return"
        q = s._quote(s._resolve_variant(prev, c.text), "advised")
        t.quotes[q["sku"]] = q
        c.facts["quote"] = q
        c.goals.append("out_of_stock" if q.get("in_stock") is False else "quote")
        if q.get("in_stock") is False:
            c.facts["restock_expected"] = q.get("restock_expected")
        return {"reason": "category_return"}
    old = s.focus
    s.focus, s.category = None, cat                     # gợi ý trong nhóm được nêu (focus cũ vẫn ở danh sách đã bàn)
    T.h_recommend(c, None)
    if s.focus is None:
        s.focus = old                                   # không gợi ý được (vd chưa có nhu cầu) → giữ mẫu đang bàn, không đổi
    alt = c.facts.get("alternative")
    if isinstance(alt, dict) and not _in_cat(alt.get("sku"), cat):
        c.facts.pop("alternative", None)                # không so mẫu khác nhóm
    if c.facts.get("quote") and not _in_cat((c.facts["quote"] or {}).get("sku"), cat):
        c.facts.pop("quote", None)
    return {"reason": "category_recommend"}


def _budget_turn(t):
    """V52 (16/11): lượt khách NÊU ngân sách (slot budget_vnd của chính lượt này) khi đang bàn một mẫu, giỏ trống, và lượt KHÔNG có
    yêu cầu nào (đặt hàng / giỏ / thao tác đơn — luồng đó giữ nguyên). Chỉ B2. Chỉ đọc."""
    c, s = t.c, t.s
    b = (c.slots or {}).get("budget_vnd")
    if settings.planner_variant != "b2_jev" or not isinstance(b, int) or isinstance(b, bool) or b <= 0 or not s.focus or s.cart:
        return False
    return not ((c.u or {}).get("requests") or [])


def _budget_alternative(t, focus, budget, max_checks=4):
    """Mẫu cùng loại (khác mẫu đang bàn), còn hàng, giá thật từ tool: ưu tiên mẫu giá niêm yết cao nhất KHÔNG vượt ngân sách; không có
    thì mẫu rẻ nhất (gần ngân sách nhất). Bỏ phụ kiện < 400k và mẫu ngừng bán. → quote của mẫu đó | None."""
    s = t.s
    A = T._A()
    par = A.mt._parent(focus)[0] or {}
    cat = par.get("category")
    if not cat:
        return None
    items = (s.tools.call("catalog.search", category=cat).get("items") or [])
    cands = [it for it in items if it.get("sku") != par.get("sku") and (it.get("list_price_vnd") or 0) >= 400000]
    under = sorted([it for it in cands if it["list_price_vnd"] <= budget], key=lambda it: -it["list_price_vnd"])
    over = sorted([it for it in cands if it["list_price_vnd"] > budget], key=lambda it: it["list_price_vnd"])
    for it in (under + over)[:max_checks]:
        inv = s.tools.call("inventory.check", sku=it["sku"])
        if inv.get("in_stock") and not inv.get("discontinued"):
            q = s._quote(it["sku"], "alternative")
            if q.get("final_price_vnd"):
                t.quotes[it["sku"]] = q
                t.stock[it["sku"]] = inv
                return q
    return None


def _answer_budget(t):
    """V52: so giá mẫu đang bàn với ngân sách khách vừa nêu (giá từ pricing.get_quote, không suy). Vượt → mẫu thay thế cùng loại còn
    hàng (nêu rõ còn vượt bao nhiêu nếu vẫn vượt) hoặc báo chưa có mẫu phù hợp. Không đổi mẫu đang bàn, không ghi."""
    c, s = t.c, t.s
    b = c.slots["budget_vnd"]
    focus = s._resolve_variant(s.focus, c.text)
    q = t.quotes.get(focus) or s._quote(focus, "advised")
    if not q.get("final_price_vnd"):
        return {"reason": "no_quote"}
    t.quotes[focus] = q
    c.facts["quote"] = q
    fit = {"budget_vnd": b, "final_price_vnd": q["final_price_vnd"], "within_budget": q["final_price_vnd"] <= b,
           "product": q.get("name")}
    if not fit["within_budget"]:
        alt = _budget_alternative(t, focus, b)
        if alt:
            c.facts["alternative"] = alt
            fit["alternative"] = {"name": alt.get("name"), "sku": alt.get("sku"), "final_price_vnd": alt["final_price_vnd"],
                                  "within_budget": alt["final_price_vnd"] <= b,
                                  "over_by_vnd": max(0, alt["final_price_vnd"] - b)}
        else:
            fit["no_alternative"] = True
    c.facts["budget_fit"] = fit
    if "budget_fit" not in c.goals:
        c.goals.append("budget_fit")
    return {"reason": "budget_fit"}


def _answer_ask(t, req_ref, ref):
    """Trả lời một ask đã nhận diện bằng handler có nguồn của bảng (cùng code với dòng trả lời B1), rồi PHÂN LOẠI kết quả theo
    hợp đồng ask_outcome (13/11). Chỉ `answered` khi có bằng chứng đúng loại của chủ đề; noop không bao giờ thành answered."""
    topic = (ref or "")[4:] if str(ref or "").startswith("ask:") else None
    if topic not in t.asks():
        return {"status": "blocked", "missing": ["ask_not_detected"]}
    c, s, n = t.c, t.s, len(t.c.goals)
    if topic == 'restock':
        c.facts['restock_asked'] = True
    if topic == 'delivery_address':
        c.facts['delivery_address_asked'] = True
    if topic == "other":
        return _answer_other(t)
    if topic == 'cart_total' and not any(r['kind'] == 'place_order' for r in t.pending_requests()):
        from harness.request_state import _order_skus
        matches = [o for o in s.orders_created if set(_order_skus(o)) == set(s.cart) and s.cart]
        current_qty = c.slots.get('qty')
        if len(matches) == 1 and (current_qty is None or current_qty == sum(ln.get('qty', 1) for ln in matches[0].get('lines') or [])):
            _read_order(t, None, None)
            order = next((o for o in t.orders if o.get('order_id') == matches[0]['order_id']), None)
            if order and type(order.get('total_vnd')) is int:
                c.goals += [g for g in s._orders_view([order], c.facts) if g not in c.goals]
                t.answered.append(topic)
                outcome = {'outcome': 'answered', 'reason': 'created_order_total',
                           'evidence': [{'kind': 'tool:order.status', 'ref': order['order_id']}]}
                t.ask_outcome[topic] = outcome
                return {'status': 'ok', 'goals': c.goals[n:], 'result': {'topic': topic, 'outcome': 'answered'}, 'ask_outcome': outcome}
    if settings.b2_two_tier and topic in PRICE_ASKS:
        wh = _variant_withhold(t)
        if wh:
            # bước 2: không chạy handler báo giá (h_quote phát giá mẫu gốc / câu phụ thu) khi biến thể còn thiếu; planner chọn
            # clarify_field (hỏi đúng trường) hoặc báo phần thiếu
            t.withheld = {**(getattr(t, "withheld", None) or {}), wh["target"]: wh}
            t.ask_outcome[topic] = {"outcome": "blocked", "reason": "price_depends_on_variant", "evidence": []}
            return {"status": "blocked", "missing": [f"variant_field:{f}" for f in wh.get("fields") or []] or ["variant_unavailable"],
                    "result": {"price_withheld": True, "product": wh["name"], "options": wh.get("options")}}
    n_log = len(s.tools.log)
    facts_before = dict(c.facts)
    extra = {}
    named_eval = settings.b2_two_tier and topic == "recommend" and bool(getattr(t, "consult_scope", None))
    sw = None if named_eval else (_category_switch(t) if (topic in _QUOTE_TOPICS or topic == "recommend") else None)
    pick = settings.pick_by_name and topic in _QUOTE_TOPICS and not c.mentioned and bool(getattr(c, "name_choices", None))
    if pick:
        # S2 v6p13: tên khách gọi khớp nhiều mẫu trong catalog → hỏi chọn (danh sách từ catalog), không tự gợi ý mẫu khác
        c.facts["which_products"] = list(c.name_choices)
        if "ask_which_product" not in c.goals:
            c.goals.append("ask_which_product")
    try:
        for h in (() if (sw or named_eval or pick) else ASK_HANDLERS[topic]):
            if h == "attr_check":
                extra = _answer_attribute(t)            # adapter B2 (thay h_attr_check cho B2; B1/B3 giữ dòng R15)
                continue
            if h == "budget_fit" and topic == "budget":
                extra = _answer_budget(t)               # V52: adapter B2 cho ngân sách khách vừa nêu (B1 giữ dòng R19)
                continue
            if h == "policy_peek" and topic == "attribute":
                continue                                # thuộc tính chỉ trả từ catalog đúng SKU / khóa (không đọc tài liệu chung)
            if h == "gift_status" and not c.facts.get("quote"):
                continue
            if h == "warranty_fact" and not (c.mentioned or c.s.focus):
                continue
            if h == "cart_total" and not c.s.cart:
                if settings.trial_total:
                    _trial_total(t)
                continue
            if h == "refund_amount" and not T.PREDS_TARGET["has_return_info"](c):
                continue
            if h == "quote" and not (c.s.focus or c.mentioned or c.alt):
                T.h_recommend(c, None)
                continue
            T.HANDLERS[h](c, None)
        if named_eval:
            extra = _evaluate_named(t)                       # sửa sau DI24: phạm vi consult_named — đánh giá đúng mẫu khách nêu
        elif sw:
            extra = _answer_category(t, sw)                  # V52-B: đối tượng = nhóm hàng khách nêu, không phải mẫu đang bàn
        elif topic == "recommend" and not c.goals[n:] and not c.facts.get("attribute_answer"):
            extra = _recommend_customer_product(t) or {}     # A1 (15/11): gợi ý không ra nội dung → giữ đúng mẫu của khách
    except Exception as e:                              # lỗi handler / tool: ghi error, không answered
        t.ask_outcome[topic] = {"outcome": "error", "evidence": [], "reason": f"{type(e).__name__}: {str(e)[:120]}"}
        return {"status": "error", "error": f"{type(e).__name__}: {str(e)[:120]}", "goals": c.goals[n:],
                "result": {"topic": topic}, "ask_outcome": t.ask_outcome[topic]}
    goals = c.goals[n:]
    if topic in ASKED_IN_QUOTE and "quote" in c.goals and isinstance(c.facts.get("quote"), dict):
        # F1 (13/11): khối báo giá phải nói đúng điều khách hỏi (còn hàng / tình trạng KM) — không chỉ nhắc lại giá
        q = c.facts["quote"]
        q["ask_topics"] = sorted(set(q.get("ask_topics") or []) | {topic})
    new_log = s.tools.log[n_log:]
    _record_tool_evidence(t, new_log, facts_before)
    if "cart_total" in goals and s.cart:                # 13/11 vòng giỏ: giỏ đã được báo qua câu trả lời tổng giỏ
        t.cart_reported_for = tuple(s.cart)
        if not t.cart_already():
            t.cart_reported = True
    ev = _evidence_of(t, topic, new_log, goals, facts_before)
    kinds = {e["kind"] for e in ev}
    need = TOPIC_EVIDENCE.get(topic, frozenset())
    if kinds & need and (goals or "catalog" in kinds):
        outcome = "answered"
    elif "no_info" in goals:
        outcome = "responded_no_source"
    elif any(_question_goal(g) for g in goals):
        outcome = "needs_customer"
    else:
        outcome = "noop"
    reason = extra.get("reason") if outcome in ("answered", "noop", "responded_no_source", "needs_customer") else None
    if extra.get("a1") and outcome == "answered":
        outcome = "needs_customer"          # A1: báo giá tự động đúng mẫu + câu hỏi lại — chưa trả lời câu tư vấn
    if outcome == "noop" and goals and not reason:
        reason = "goals_without_topic_evidence:" + ",".join(goals)
    t.ask_outcome[topic] = {"outcome": outcome, "evidence": ev, "reason": reason}
    if outcome == "answered" and topic not in t.answered:
        t.answered.append(topic)
    status = "ok" if outcome in RESPONDED else "noop"
    return {"status": status, "goals": goals, "result": {"topic": topic, "outcome": outcome}, "ask_outcome": t.ask_outcome[topic]}


def _answer_other(t):
    """Patch cuối 13/11: ask `other` KHÔNG tự ánh xạ sang tra chính sách. Thứ tự:
    1. planner đã CHỦ ĐỘNG đọc tài liệu trong lượt (read_policy có đoạn, goal policy_answer) → answered, evidence policy;
    2. khối chung cố định của lượt (is_bot / refuse_internal, tạo trước vòng) → responded_common (không phải trả lời dữ kiện);
    3. còn lại → khối no_info (responded_no_source), không đọc tài liệu chung để đoán.
    Hạn chế đã ghi: câu kép mà bộ hiểu gộp cả hai ý vào `other` thì ý thứ hai không được trả lời riêng."""
    c, s = t.c, t.s
    n = len(c.goals)
    common_goals = [g for g in t.common["goals"] if g in COMMON_RESPONSE_GOALS]
    if settings.doc_answer and not (t.policy and "policy_answer" in c.goals) and not common_goals:
        # S3 v6p14: câu hỏi `other` đọc câu nguyên văn trong tài liệu (model chỉ chọn số thứ tự câu); không có câu nào → no_info như cũ
        about = (c.mentioned or [s.focus])[-1] if (c.mentioned or s.focus) else None
        accessory = (getattr(s, "u_turn", None) or {}).get("question_target") == "accessory"
        da = T.doc_answer(c, sku=about if accessory else None, about=about)
        if da:
            c.facts["policy"] = (c.facts.get("policy") or []) + da["policy"]
            c.facts["doc_answer"] = {"sentences": da["sentences"], "unknown": da["unknown"]}
            c.goals += [g for g in ["doc_answer"] if g not in c.goals]
            ev = [{"kind": "policy", "ref": h["chunk_id"]} for h in da["policy"]]
            t.ask_outcome["other"] = {"outcome": "answered" if da["sentences"] else "responded_no_source", "evidence": ev,
                                      "reason": "doc_answer"}
            if da["sentences"] and "other" not in t.answered:
                t.answered.append("other")
            o = t.ask_outcome["other"]
            return {"status": "ok", "goals": c.goals[n:], "result": {"topic": "other", "outcome": o["outcome"]}, "ask_outcome": o}
    if t.policy and "policy_answer" in c.goals:
        ev = [{"kind": "policy", "ref": h.get("chunk_id")} for h in t.policy]
        t.ask_outcome["other"] = {"outcome": "answered", "evidence": ev, "reason": "read_policy_this_turn"}
        if "other" not in t.answered:
            t.answered.append("other")
    else:
        common = [g for g in t.common["goals"] if g in COMMON_RESPONSE_GOALS]
        if common:
            t.ask_outcome["other"] = {"outcome": "responded_common", "evidence": [{"kind": "vetted_block", "ref": g} for g in common],
                                      "reason": "common:" + ",".join(t.common["rows"])}
        else:
            c.facts.setdefault("unknown_topic", "other")
            if "no_info" not in c.goals:
                c.goals.append("no_info")
            s._why("other_no_source", "ask other: không có khối chung / tài liệu đã đọc → chưa có thông tin")
            t.ask_outcome["other"] = {"outcome": "responded_no_source", "evidence": [], "reason": "no_common_no_policy_read"}
    o = t.ask_outcome["other"]
    return {"status": "ok", "goals": c.goals[n:], "result": {"topic": "other", "outcome": o["outcome"]}, "ask_outcome": o}


def _report_cart(t, req_ref, ref):
    """Báo khách giỏ hiện có (từng món + tổng theo pricing.quote_order) — CHỈ ĐỌC: không thêm / bớt món, không tạo đơn. Giỏ đã
    được cập nhật ở bước chuẩn bị (_prepare_target) theo yêu cầu add_to_cart / place_order; số lượng không có trong hợp đồng giỏ."""
    c, s = t.c, t.s
    if not s.cart:
        return {"status": "blocked", "missing": ["cart_empty"]}
    n, n_log, facts_before = len(c.goals), len(s.tools.log), dict(c.facts)
    already = t.cart_already()
    if already:                               # patch cuối 13/11: thêm mẫu đã có → báo đã có trong giỏ, không suy số lượng
        from harness.tools import product_name
        c.facts["cart_already"] = {"products": [product_name(x) for x in already]}
        c.goals += [g for g in ["cart_item_already"] if g not in c.goals]
    T.h_cart_total(c, None)
    goals = c.goals[n:]
    if "cart_total" in goals or "cart_item_already" in goals:
        t.cart_reported = True
        t.cart_reported_for = tuple(s.cart)
    new_log = s.tools.log[n_log:]
    _record_tool_evidence(t, new_log, facts_before)
    if "cart_total" in t.asks():
        ev = _evidence_of(t, "cart_total", new_log, goals, facts_before)
        ok_ = any(e["kind"] == "tool:pricing.quote_order" for e in ev)
        t.ask_outcome["cart_total"] = {"outcome": "answered" if ok_ else "noop", "evidence": ev, "reason": None if ok_ else "no_quote_order"}
        if ok_ and "cart_total" not in t.answered:
            t.answered.append("cart_total")
    items = [(x.get("name"), x.get("final_price_vnd")) for x in (c.facts.get("cart") or {}).get("items") or []]
    return {"status": "ok" if goals else "noop", "goals": goals,
            "result": {"items": [x[0] for x in items], "total_vnd": (c.facts.get("cart") or {}).get("total_vnd"),
                       "skus": [x.get("sku") for x in (c.facts.get("cart") or {}).get("items") or []]}}
