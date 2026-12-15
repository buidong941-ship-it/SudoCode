"""Bộ hiểu lượt khách THỐNG NHẤT — DeepSeek Flash, hợp đồng v2 (cấu hình đích ARCH=target, 11/11).

Một lần gọi DeepSeek Flash mỗi lượt khách thay cho: router nghiệp vụ (Jev/Qwen), nhận diện yêu cầu, bộ trích slot khách
(rules + CERT + Jev hybrid + Qwen) và các predicate regex đoán ý khách của bảng planner (hủy, hoãn, từ chối, khách hỏi gì, lấy
thêm, gọi lại...). Không có Jev/router/regex nào hiểu lại câu khách trên đường đích.

Hợp đồng v2 (NHAN-XET-VA-YEU-CAU-CHINH-SUA-KIEN-TRUC-DICH-2026-11-11 K01/K02/K03/K07):
- intent + flags (cùng nhãn router cũ, để bảng planner không đổi hợp đồng)
- observations [{slot, span, label, stance, subject}]: stance phân biệt chọn / nêu / hỏi / phủ định / điều kiện / thuật lại;
  subject = self | other. Code kiểm span có trong câu khách rồi chuẩn hóa giá trị (llm_extract._slot_value), và chỉ nhận
  vào state observation có nghĩa + phạm vi hợp lệ (hỏi COD không phải chọn COD; giá trị của người khác không phải của khách).
- requests [{kind, evidence, target_ref, condition}]: mỗi yêu cầu PHẢI có evidence là đoạn nguyên văn trong câu khách hiện tại
  (kiểm bằng code, K02); target_ref chỉ được chọn trong danh sách ứng viên code cấp (K07); condition có kiểu.
- withdrawn [{kind, evidence}]: khách rút yêu cầu trước đó.
- response_to_agent {act, evidence}: khách đồng ý / từ chối / hoãn đề nghị nhân viên vừa nêu. Code (request_state) mới quyết
  đồng ý đó áp cho pending nào; evidence phải nằm trong câu hiện tại.
- asks [topic]: khách đang hỏi shop về chủ đề gì (thay predicate regex refund/cod/cart/bảo hành/quà/hết KM... của planner).
- refs {previous_contact, existing_order, previous_address, closing}
- safety, asks_question, ambiguity

Code vẫn giữ trạng thái, pending, đối tượng giao dịch, quyền, chính sách, tham số và kết quả tool.
Lỗi API sau một lần thử lại → KHÔNG quay về pipeline cũ: lượt đó không ghi gì, agent xin khách nói lại (goal ask_repeat).
"""
import json
import time

from core.config import settings
from core.llm.deepseek import usage_stage
from core.pii import Redactor

from harness.understanding_schema import (
    ACTS, ADDRESS_SCOPES, ADDRESS_SCOPE_PROMPT, ASKED_LOOKUP_SLOTS, ASKS, CHOICE_SLOTS, COMPACT_PROMPT,
    CONDITIONS as CONDITIONS, CONSULT_PROMPT, EXTRA_SLOTS, FACT_CONDITIONS as FACT_CONDITIONS, GOALS,
    MODES, MODE_KINDS, ORDER_KINDS, ORDER_STATE_CLAIMS, OTHER_SUBJECT_OK, PICK_PROMPT, PRODUCT_KINDS,
    REQUESTS, SAFETY, SAFETY_TO_FLAG, SCOPES, SORTS, STANCES, WRITE_PATH_PROMPT,
    _CATALOG_REFS_SKU, _catalog_refs, _conditions, _consult_schema as _consult_schema,
    _schema, _static_prompt,
)
from harness.understanding_validation import _conform, _type_hold


def enabled():
    return settings.understanding == "deepseek" or settings.arch == "target"


def _accept_consult(d, text, red, meta):
    """Tiêu chí tư vấn có kiểu. Span phải có nguyên văn trong câu; nhóm hàng do CODE tra từ span qua bộ từ nhóm hàng có sẵn
    (agent.CATEGORY_WORDS); ngân sách / diện tích do parser số tiền / số. Sai → bỏ trường đó (ghi lý do), không đoán."""
    import re
    c = d.get("consult") if isinstance(d.get("consult"), dict) else {}
    out = {"sort": c.get("sort") if c.get("sort") in SORTS else "none",
           "scope": c.get("scope") if c.get("scope") in SCOPES else "none",
           "goal": c.get("goal") if c.get("goal") in GOALS else "none",
           "category": None, "category_span": None, "budget_max_vnd": None, "room_area_m2": None}

    def span(k):
        v = red.restore(str(c.get(k) or "")).strip()
        if v and not _ok_span(v, text):
            meta["dropped"].append({"consult": k, "why": "span_not_in_text", "raw": _raw(c.get(k))})
            return None
        return v or None
    cs = span("category_span")
    if cs:
        from harness.agent import CATEGORY_WORDS
        from harness.textnorm import fold
        f = fold(cs)
        cats = list(dict.fromkeys(cat for w, cat in CATEGORY_WORDS if w in f))
        if len(cats) == 1:
            out["category"], out["category_span"] = cats[0], cs
        else:
            meta["dropped"].append({"consult": "category_span", "why": f"categories:{len(cats)}", "raw": _raw(cs)})
    bs = span("budget_span")
    if bs:
        from harness.textnorm import find_money
        m = find_money(bs)
        if len(m) == 1:
            out["budget_max_vnd"] = m[0][2]
        else:
            meta["dropped"].append({"consult": "budget_span", "why": f"money:{len(m)}"})
    a = span("area_span")
    if a:
        n = re.findall(r"\d{1,3}", a)
        if len(n) == 1:
            out["room_area_m2"] = int(n[0])
        else:
            meta["dropped"].append({"consult": "area_span", "why": f"numbers:{len(n)}"})
    return out


_STATIC = None


@usage_stage("understand")
def _call(prompt, schema, max_tokens):
    """→ (dict, ms, attempts, err). Thử lại một lần; hết thì d=None (không quay về pipeline cũ)."""
    from core.llm.deepseek import LLM
    t0, err, d, attempts = time.perf_counter(), None, None, 0
    # DEEPSEEK_SIMULATED=1: chỉ để kiểm tích hợp trên Kaggle không có Secret — Qwen đóng vai DeepSeek với CÙNG prompt / schema /
    # kiểm bằng code; trace ghi backend qwen_simulated_deepseek. Không dùng cho số báo cáo.
    provider = "qwen" if settings.deepseek_simulated else "deepseek"
    for attempts in (1, 2):
        try:
            d = LLM(provider).json(prompt, schema=schema, cache=False, max_tokens=max_tokens,
                                   timeout=settings.understanding_timeout_s * (6 if settings.deepseek_simulated else 1))
            if not isinstance(d, dict):
                raise ValueError("not_a_json_object")
            break
        except Exception as e:  # noqa: BLE001 — thử lại một lần, rồi báo lỗi thật
            d, err = None, f"{type(e).__name__}: {str(e)[:160]}"
    return d, int((time.perf_counter() - t0) * 1000), attempts, err


def _accept_observation(it, text, red, today, meta, asked=None):
    """Code kiểm một observation: slot hợp lệ, span có trong câu, stance/subject cho phép, giá trị do code chuẩn hóa."""
    from harness.llm_extract import CUSTOMER_SLOTS, _slot_value, _span_ok
    if not isinstance(it, dict) or it.get("slot") not in {**CUSTOMER_SLOTS, **EXTRA_SLOTS}:
        meta["dropped"].append({"observation": str(it)[:80], "why": "invalid"}); return None
    slot = it["slot"]
    if slot == 'callback_requested' and it.get('callback_at') is not None:
        from datetime import datetime, date
        span = red.restore(str(it.get('span') or ''))
        try:
            value = it['callback_at']
            if not isinstance(value, str) or 'T' not in value:
                raise ValueError('missing_time')
            moment = datetime.fromisoformat(value)
            if not _verbatim(span, text) or it.get('stance') not in ('chosen', 'stated') or it.get('subject', 'self') != 'self' \
                    or moment.tzinfo is not None or moment.date() < date.fromisoformat(today):
                raise ValueError('unverified_time')
            return {'slot': slot, 'span': span, 'value': moment.isoformat(timespec='minutes'),
                    'stance': it['stance'], 'subject': 'self'}
        except (ValueError, TypeError):
            meta['dropped'].append({'slot': slot, 'why': 'invalid_callback_datetime'})
            return None
    raw_span = str(it.get("span") or "")
    span = red.restore(raw_span)
    if slot == "address":
        # v6p7 (23/11): địa chỉ đã được che thành mã [ĐỊA_CHỈ_n] trước khi gửi API ngoài; model không thấy địa chỉ thật nên mọi chữ
        # nó thêm quanh mã ("…, nhận hàng", "… nha") là phần ngoài địa chỉ. Span chứa đúng MỘT mã địa chỉ + chữ khác → chỉ lấy giá
        # trị của mã (ranh giới do bộ che PII sẵn có quyết định). So chuỗi trên chính mã che, không dùng regex / danh sách từ.
        toks = [k for k in getattr(red, "value_of", {}) if k.startswith("[ĐỊA_CHỈ") and k in raw_span]
        if len(toks) == 1 and raw_span.strip() != toks[0]:
            meta["dropped"].append({"slot": "address", "why": "address_span_trimmed_to_mask",
                                    "extra_chars": len(raw_span.strip()) - len(toks[0])})
            span = red.value_of[toks[0]]
    stance = it.get("stance") if it.get("stance") in STANCES else "stated"
    subject = it.get("subject") if it.get("subject") in ("self", "other") else "self"
    drop = lambda why: meta["dropped"].append({"slot": slot, "span": span[:60], "why": why})
    if not _span_ok(span, text):                     # K02/K03: dẫn chứng phải có nguyên văn trong câu khách
        meta["dropped"].append({"slot": slot, "why": "span_not_in_text", "raw": _raw(it.get("span"))})
        return None
    neg_kids = settings.b2_two_tier and slot == "has_children" and stance == "negated" and it.get("label") == "khong"
    if stance in ("negated", "reported") and not neg_kids:
        return drop(f"stance_{stance}")
    if slot in CHOICE_SLOTS and stance not in ("chosen", "stated"):
        if stance == "asked" and slot in ASKED_LOOKUP_SLOTS and subject == "self":
            # 25/11: size / màu khách HỎI ("còn size 39 màu đen không") không là lựa chọn (không vào slot / bộ nhớ / quyền ghi) nhưng
            # vẫn là đối tượng tra cứu chỉ-đọc (tồn kho, báo giá) → kênh riêng asked_attrs
            meta.setdefault("asked_attrs", []).append({"slot": slot, "span": span})
        return drop(f"not_a_choice:{stance}")       # hỏi COD / size nào hợp không phải lựa chọn
    if subject == "other" and slot not in OTHER_SUBJECT_OK:
        return drop("subject_other")
    if slot == "qty":
        v = _qty_value(span)
    else:
        v = _slot_value(slot, span, it.get("label"), text, today)
    if v is None:
        return drop("no_value")
    if settings.b2_two_tier and slot == "has_children" and v is False:
        # B2-TT (17/11): "không" chỉ là has_children=False khi span có từ chỉ trẻ nhỏ HOẶC nhân viên vừa hỏi đúng slot này;
        # không suy mọi câu "không" (từ chối mua / rút lựa chọn) thành không có con. Căn cứ: span + asked (code cấp).
        from harness.extractor import KIDS_RX
        from harness.textnorm import fold
        if not (KIDS_RX.search(fold(span)) or asked == "has_children"):
            return drop("has_children_negation_without_basis")
    return {"slot": slot, "span": span, "value": v, "stance": stance, "subject": subject}


def _resolve_overlap(obs, text, today, meta):
    """5.4: span address chứa NGUYÊN span của observation payment (cả hai do model trả, đã kiểm có trong câu): span payment nằm ở
    CUỐI span address → cắt phần đó khỏi địa chỉ (chuẩn hóa lại bằng code); nằm giữa → bỏ address (không đoán ranh giới), ghi lý
    do. Không dùng danh sách từ cấm: model BỎ HẲN observation payment thì code không phát hiện được (giới hạn đã ghi)."""
    from harness.llm_extract import _slot_value
    addr = next((o for o in obs if o["slot"] == "address"), None)
    pay = next((o for o in obs if o["slot"] == "payment"), None)
    if not addr or not pay or not pay["span"]:
        return obs
    a, p = addr["span"], pay["span"]
    i = a.lower().find(p.lower())
    if i < 0:
        # v6p6 (23/11): span thanh toán KHÔNG nằm trọn trong span địa chỉ → xét vị trí hai span trong câu khách (cả hai đã kiểm có
        # nguyên văn). Chỉ cắt khi ranh giới xác định được: mỗi span xuất hiện đúng một lần và span thanh toán bắt đầu BÊN TRONG span
        # địa chỉ rồi kéo dài ra sau → địa chỉ = phần trước điểm bắt đầu span thanh toán. Ghi chẩn đoán (span thanh toán + quan hệ),
        # không ghi lại địa chỉ. Không dùng danh sách từ: hai span rời nhau thì code không phát hiện phần thừa (giới hạn, xem bước B).
        low, al, pl = text.lower(), a.lower(), p.lower()
        pos_a = [k for k in range(len(low)) if low.startswith(al, k)]
        pos_p = [k for k in range(len(low)) if low.startswith(pl, k)]
        if len(pos_a) != 1 or len(pos_p) != 1:
            meta["dropped"].append({"slot": "payment", "why": "span_relation:ambiguous_position", "payment_span": p[:60]})
            return obs
        a0, a1, p0, p1 = pos_a[0], pos_a[0] + len(a), pos_p[0], pos_p[0] + len(p)
        if a0 < p0 < a1 < p1:
            head = text[a0:p0].rstrip(" ,.;-–")
            v = _slot_value("address", head, None, text, today) if head else None
            if v:
                meta["dropped"].append({"slot": "address", "why": "span_partial_overlap_trimmed", "payment_span": p[:60]})
                return [({**o, "span": head, "value": v} if o is addr else o) for o in obs]
            meta["dropped"].append({"slot": "address", "why": "span_partial_overlap_unresolved", "payment_span": p[:60]})
            return [o for o in obs if o is not addr]
        if p0 < a0 < p1 < a1 or (p0 <= a0 and a1 <= p1):
            meta["dropped"].append({"slot": "address", "why": "span_overlap_unresolved", "payment_span": p[:60]})
            return [o for o in obs if o is not addr]
        meta["dropped"].append({"slot": "payment", "why": "span_relation:disjoint", "payment_span": p[:60]})
        return obs
    head, tail = a[:i].rstrip(" ,.;-–"), a[i + len(p):].strip(" ,.;-–")
    if head and not tail:
        v = _slot_value("address", head, None, text, today)
        if v:
            meta["dropped"].append({"slot": "address", "why": "span_overlap_trimmed", "raw": _raw(a)})
            return [({**o, "span": head, "value": v} if o is addr else o) for o in obs]
    meta["dropped"].append({"slot": "address", "why": "span_overlap_payment", "raw": _raw(a)})
    return [o for o in obs if o is not addr]


def _qty_value(span):
    """Parser số lượng trên span đã có căn cứ (số + đơn vị đếm); không đọc lịch sử, không đoán ý."""
    from harness.agent import QTY_RX, _QTY_WORD
    from harness.textnorm import fold
    m = QTY_RX.search(fold(span))
    if not m:
        return None
    n = int(m.group(1)) if m.group(1).isdigit() else _QTY_WORD[m.group(1)]
    return n if 1 <= n <= 20 else None


def _ok_span(span, text):
    from harness.llm_extract import _span_ok
    return _span_ok(span, text)


try:                                                     # v6p7: nạp NER che địa chỉ lúc khởi động tiến trình agent (PII_NER=1)
    from core.pii import ner_preload as _ner_preload
    _ner_preload()
except Exception:                                        # noqa: BLE001 — không nạp được → Redactor dùng regex như cũ
    pass

_MASK_RX = __import__("re").compile(r"\[[^\[\]\n]{1,24}\]")


def _ev_ok(ev, text):
    """Căn cứ nguyên văn. Model đôi khi chép kèm mã che không khôi phục được ([ĐỊA_CHỈ], [ĐỊA_CHỈ_2]...): bỏ mã che, MỌI phần chữ
    còn lại vẫn phải nằm nguyên văn trong câu và tổng ≥ 2 từ — không nới thành khớp gần đúng."""
    if _ok_span(ev, text):
        return True
    if not _MASK_RX.search(ev):
        return False
    parts = [p.strip(" ,.;:-") for p in _MASK_RX.split(ev)]
    parts = [p for p in parts if p]
    return bool(parts) and sum(len(p.split()) for p in parts) >= 2 and all(_ok_span(p, text) for p in parts)


def _ref_type_ok(kind, ref):
    """Loại đối tượng theo loại yêu cầu: đặt / thêm giỏ nhắm SẢN PHẨM (P#, CART, ALL); thao tác đơn nhắm ĐƠN (O#)."""
    if kind in PRODUCT_KINDS:
        return ref in ("CART", "ALL") or str(ref).startswith(("P", "M"))
    if kind in ORDER_KINDS:
        return str(ref).startswith("O")
    return False                              # callback / handoff / forget_me không có đối tượng


def _raw(v):
    """Giá trị model trả (đã che) cho trace chẩn đoán: thay chữ số bằng #, cắt ngắn."""
    return __import__("re").sub(r"\d", "#", str(v or ""))[:60]


def _verbatim(span, text):
    """v6p11: căn cứ nguyên văn (không dấu, không phân biệt hoa thường, gộp khoảng trắng) — không dùng regex (quy định 24/11)."""
    from harness.textnorm import strip_accents
    norm = lambda x: " ".join(strip_accents((x or "").lower()).split())
    return bool(span) and norm(span) in norm(text)


def _trace_raw(v):
    return "".join("#" if ch.isdigit() else ch for ch in str(v or ""))[:60]


def _address_scope_fields(it, text, red, meta):
    """v6p11: phạm vi địa chỉ + lời kể trạng thái đơn; giá trị không thuộc danh sách hoặc căn cứ không nguyên văn trong câu → unclear."""
    scope = it.get("address_scope") if it.get("address_scope") in ADDRESS_SCOPES else "unclear"
    sspan = red.restore(str(it.get("address_scope_span") or "")).strip()
    if scope != "unclear" and not (sspan and _verbatim(sspan, text)):
        meta["dropped"].append({"slot": "address_scope", "why": "span_not_in_text", "raw": _trace_raw(sspan)})
        scope = "unclear"
    claim = it.get("order_state_claim") if it.get("order_state_claim") in ORDER_STATE_CLAIMS else "unclear"
    cspan = red.restore(str(it.get("order_state_span") or "")).strip()
    if claim not in ("none", "unclear") and not (cspan and _verbatim(cspan, text)):
        meta["dropped"].append({"slot": "order_state_claim", "why": "span_not_in_text", "raw": _trace_raw(cspan)})
        claim = "unclear"
    return {"address_scope": scope, "address_scope_span": sspan if scope != "unclear" else "",
            "order_state_claim": claim, "order_state_span": cspan if claim not in ("none", "unclear") else ""}


def _mode_fields(it, text, red, meta):
    """v6p12: kiểu lời nói của đổi / trả; giá trị ngoài danh sách hoặc căn cứ không nguyên văn → unclear (không ghi)."""
    mode = it.get("mode") if it.get("mode") in MODES else "unclear"
    span = red.restore(str(it.get("mode_span") or "")).strip()
    if mode != "unclear" and not _verbatim(span, text):
        meta["dropped"].append({"slot": "mode", "why": "span_not_in_text", "raw": _trace_raw(span)})
        mode = "unclear"
    return {"mode": mode, "mode_span": span if mode != "unclear" else ""}


def _accept_requests(d, text, red, refs_ok, meta, open_ids=(), observations=()):
    out = []
    for it in d.get("requests") or []:
        if not isinstance(it, dict) or it.get("kind") not in REQUESTS:
            meta["dropped"].append({"request": str(it)[:80], "why": "invalid"}); continue
        ev = red.restore(str(it.get("evidence") or "")).strip()
        if not ev:
            meta["dropped"].append({"request": it["kind"], "why": "evidence_missing"}); continue
        if not _ev_ok(ev, text):                     # K02: căn cứ phải nằm trong câu khách hiện tại
            meta["dropped"].append({"request": it["kind"], "why": "evidence_not_in_text", "raw": _raw(it.get("evidence"))}); continue
        ref, bad_ref = it.get("target_ref"), False
        invalid = set(it.get("_invalid") or [])
        if "target_ref" in invalid:
            # target sai kiểu (14/11): KHÔNG hạ thành "chưa có target" (sẽ lấy mẫu đang bàn rồi ghi) → cần hỏi lại đối tượng
            ref, bad_ref = None, True
        elif ref is not None and ref not in refs_ok:
            # target sai KHÔNG hạ thành "chưa có target": yêu cầu giữ lại nhưng ở trạng thái cần hỏi lại đối tượng (không ghi)
            meta["dropped"].append({"request": it["kind"], "why": f"unknown_target_ref:{str(ref)[:12]}"})
            ref, bad_ref = None, True
        elif ref is not None and not _ref_type_ok(it["kind"], ref):
            # đúng mã ứng viên nhưng SAI LOẠI (vd đặt hàng mới nhắm một đơn cũ) → cũng là target chưa xác định, hỏi lại
            meta["dropped"].append({"request": it["kind"], "why": f"target_ref_wrong_type:{str(ref)[:12]}"})
            ref, bad_ref = None, True
        cond = it.get("condition") if isinstance(it.get("condition"), dict) else None
        cond_out = None
        if "condition" in invalid or (cond and "type" in (cond.get("_invalid") or [])):
            # điều kiện sai kiểu (14/11): KHÔNG hạ thành "không điều kiện" (mở quyền ghi) → điều kiện CHƯA XÁC ĐỊNH, không thực thi
            out.append({"kind": it["kind"], "evidence": ev, "target_ref": ref, "target_invalid": bad_ref,
                        "condition": {"type": "unknown", "span": ""}})
            meta["dropped"].append({"request": it["kind"], "why": "condition_type_invalid"})
            continue
        if cond and cond.get("type") not in (None, "none"):
            cspan = red.restore(str(cond.get("span") or "")).strip()
            ctype = cond["type"] if cond.get("type") in _conditions() else "unknown"
            cond_out = {"type": ctype, "span": cspan if _ok_span(cspan, text) else ""}
            if not cond_out["span"]:
                # điều kiện không có căn cứ trong câu → CHƯA XÁC ĐỊNH (không thực thi), không chỉ ghi log rồi đi tiếp
                meta["dropped"].append({"request": it["kind"], "why": "condition_span_not_in_text"})
                cond_out["type"] = "unknown"
            elif ctype == "attribute":
                attr, expected = cond.get("attribute"), cond.get("expected")
                if isinstance(attr, str) and attr and isinstance(expected, bool):
                    cond_out.update(attribute=attr, expected=expected)
                else:
                    cond_out["type"] = "unknown"
            elif ctype == "price_max":
                from harness.textnorm import find_money
                money = find_money(cond_out["span"])
                if money:
                    cond_out["max_vnd"] = money[0][2]
                else:
                    cond_out["type"] = "unknown"    # không tách được ngưỡng giá bằng code → không tự đánh giá được
        if cond and cond.get("type") == "none":
            cond_out = {"type": "none", "span": ev}
        # DL05: trường vắng ≡ null (mọi chỗ đọc bằng .get) → chỉ chép trường có giá trị, để output đầy đủ / rút gọn cho cùng dữ liệu
        # yêu cầu (kể cả proposed_update gửi JEV)
        extra = {k: it[k] for k in ("request_id", "order_group", "new_request", "target_basis", "operation", "replacement_ref", "condition_changed", "transaction_relation")
                 if it.get(k) is not None}
        order_ref = it.get("transaction_order_ref")
        if "transaction_order_ref" in invalid or (order_ref is not None and (
                extra.get("transaction_relation") != "reconfirm" or order_ref not in refs_ok or not order_ref.startswith("O"))):
            extra["transaction_order_ref_invalid"] = True
            meta["dropped"].append({"request": it["kind"], "why": "invalid_transaction_order_ref"})
        elif order_ref:
            extra["transaction_order_ref"] = order_ref
        if extra.get("transaction_relation"):
            span = red.restore(str(it.get("transaction_span") or "")).strip()
            extra["transaction_span"] = span if _verbatim(span, text) else ""
            if not extra["transaction_span"]:
                extra["transaction_relation"] = "unclear"
        if settings.address_scope_gate and it["kind"] == "change_order_address":
            extra.update(_address_scope_fields(it, text, red, meta))
        if settings.write_path_gate and it["kind"] in MODE_KINDS:
            extra.update(_mode_fields(it, text, red, meta))
        if it["kind"] in ("place_order", "add_to_cart") and (it.get("total_quantity") is not None or it.get("total_quantity_span") is not None
                or {"total_quantity", "total_quantity_span"} & invalid):
            total, span = it.get("total_quantity"), red.restore(str(it.get("total_quantity_span") or "")).strip()
            if type(total) is int and total > 0 and _verbatim(span, text) and not any(
                    o["slot"] == "qty" and o["span"] == span and o["value"] != total for o in observations):
                extra.update(total_quantity=total, total_quantity_span=span)
            else:
                extra["line_error"] = "quantity"
                meta["dropped"].append({"request": it["kind"], "why": "invalid_total_quantity"})
        lines = it.get("lines") or ([{"target_ref": ref, **{k: it[k] for k in
            ("quantity", "quantity_span", "size_span", "color_span", "_invalid") if k in it}}] if it["kind"] in PRODUCT_KINDS else [])
        checked = []
        # v6p9 (23/11, H13-029): lời TIẾP TỤC đúng một yêu cầu đang mở (request_id có trong pending, không phải yêu cầu mới) chỉ
        # cập nhật trường có căn cứ trong câu hiện tại; size / màu / tên món model chép lại từ lượt trước (không nguyên văn) bị bỏ
        # riêng trường đó, giữ giá trị đã lưu của yêu cầu — không làm hỏng đối tượng. Yêu cầu mới vẫn kiểm như cũ.
        cont = bool(it.get("request_id")) and it.get("request_id") in open_ids and it.get("new_request") is not True
        bad_before = bad_ref
        for line in lines:
            entry = {"target_ref": line.get("target_ref")}
            if entry["target_ref"] is not None and (entry["target_ref"] not in refs_ok
                    or not _ref_type_ok(it["kind"], entry["target_ref"])):
                bad_ref = True
            # v6p4 (23/11): số lượng do model trả dạng số nguyên (quantity) kèm căn cứ nguyên văn (quantity_span); code chỉ kiểm căn
            # cứ + khoảng 1–20, không đổi chữ ra số bằng regex. Số lượng không kiểm được KHÔNG làm hỏng đối tượng của dòng
            # (qty_error → giữ chờ và hỏi riêng số lượng). Không có quantity thì giữ đường cũ (parser định dạng trên span).
            qspan = red.restore(str(line.get("quantity_span") or "")).strip()
            qnum = line.get("quantity")
            if not qspan and ("quantity" in (line.get("_invalid") or []) or qnum is not None):
                # v6p4b (23/11): số lượng KHÔNG có căn cứ nguyên văn = khách không nói số lượng → bỏ giá trị model tự điền, dùng mặc
                # định như v6; không chặn đơn (H13-029/030: "Thanh toán COD em nhé" bị hỏi số lượng ở v6p4)
                meta["dropped"].append({"slot": "qty", "why": "quantity_without_span"})
            elif "quantity" in (line.get("_invalid") or []):
                entry["qty_error"] = "type_invalid"          # có căn cứ nhưng số sai kiểu → không mặc định 1, hỏi lại số lượng
            elif qnum is not None or qspan:
                if type(qnum) is int and 1 <= qnum <= 20 and qspan and _ok_span(qspan, text):
                    entry["qty"], entry["quantity_span"] = qnum, qspan
                elif qnum is None and qspan:
                    value = _accept_observation({"slot": "qty", "span": qspan, "stance": "chosen", "subject": "self"},
                                                text, red, "", meta)
                    if value is None:
                        entry["qty_error"] = "unparsed"
                    else:
                        entry["qty"], entry["quantity_span"] = value["value"], qspan
                else:
                    entry["qty_error"] = "unverified"
                    meta["dropped"].append({"slot": "qty", "why": "quantity_unverified", "raw": _raw(qspan or str(qnum))})
            for key, slot in (("size_span", "size"), ("color_span", "color")):
                span = red.restore(str(line.get(key) or "")).strip()
                if not span:
                    continue
                if it["kind"] in PRODUCT_KINDS and len({
                        o["value"] for o in observations if o["slot"] == slot and o["stance"] == "chosen"
                        and _verbatim(o["span"], span)}) > 1:
                    extra["line_error"] = "variant"
                    meta["dropped"].append({"slot": slot, "why": "multiple_choices_in_line"})
                    continue
                value = _accept_observation({"slot": slot, "span": span, "stance": "chosen", "subject": "self"},
                                            text, red, "", meta)
                if value is None:
                    if cont:
                        meta["dropped"].append({"slot": slot, "why": "continuation_unverified_kept_state", "raw": _raw(span)})
                    else:
                        bad_ref = True
                else:
                    entry["qty" if slot == "qty" else slot] = value["value"]
                    entry[key] = span
            pspan = red.restore(str(line.get("product_span") or "")).strip()
            if pspan and not _verbatim(pspan, text):
                contextual = it.get("target_basis") in ("context", "cart") and not bad_ref \
                    and entry["target_ref"] in refs_ok and _ref_type_ok(it["kind"], entry["target_ref"])
                if cont or contextual:
                    meta["dropped"].append({"slot": "product_span", "why": "continuation_unverified_kept_state" if cont else "context_reference_without_current_name", "raw": _trace_raw(pspan)})
                    pspan = ""
                else:
                    bad_ref = True
            entry["product_span"] = pspan
            checked.append(entry)
        if (it["kind"] in ("place_order", "add_to_cart") and len(d["requests"]) == len(checked) == 1
                and len(d.get("product_mentions") or []) == 1 and it.get("target_basis") == "named"
                and checked[0].get("product_span") and any(len({
                    o["value"] for o in observations if o["slot"] == slot and o["stance"] == "chosen"
                }) > 1 for slot in ("size", "color"))):
            if extra.get("line_error") != "variant":
                meta["dropped"].append({"request": it["kind"], "why": "multiple_choices_in_line"})
            extra["line_error"] = "variant"
        if it["kind"] in ORDER_KINDS:
            # v6p9 (H13-037): dòng của thao tác ĐƠN (đổi / trả) chỉ mang size / màu MỚI + lời gọi món → trường riêng line_change
            # (không phải dòng sản phẩm để mua); dòng không kiểm được thì bỏ, KHÔNG làm hỏng yêu cầu đổi đơn
            line_bad, bad_ref = bad_ref, bad_before
            extra["line_change"] = [] if line_bad else [e for e in checked if e.get("size") or e.get("color")]
            if line_bad:
                meta["dropped"].append({"request": it["kind"], "why": "line_change_unverified"})
            checked = []
        fallback = it.get("on_unavailable") or {}
        if fallback:
            span = red.restore(str(fallback.get("evidence") or "")).strip()
            if fallback.get("action") == "cancel" and span and _ev_ok(span, text):
                extra["on_unavailable"] = {"action": "cancel", "evidence": span}
            else:
                bad_ref = True
        out.append({"kind": it["kind"], "evidence": ev, "target_ref": ref, "target_invalid": bad_ref,
                    "condition": cond_out, "lines": checked, **extra})
    return out


def _context_block(state_ctx, safe_state):
    if not state_ctx:
        return ""
    return "TRẠNG THÁI (code cấp, chỉ để hiểu đối tượng; không phải lời khách):\n" + json.dumps(safe_state, ensure_ascii=False) + "\n"


def understand(text, today, recent, summary="", asked=None, state_ctx=None, _feedback=None, compact=None, _ug=None):
    """→ dict {route, slots, observations, requests, request_items, withdrawn, response, asks, refs, safety, asks_question,
    ambiguity, meta}. Ném lỗi khi API hỏng cả hai lần (agent xin nói lại, không quay về pipeline cũ).

    state_ctx (K07): {"candidates": [{"ref","kind","name",...}], "pending": [...], "agent_proposal": goal|None, ...} — gọn, đã
    lọc bởi request_state.context(); chỉ thực thể được phép (sản phẩm đang bàn, giỏ, đơn của chính khách)."""
    global _STATIC
    from core.llm.router import FLAGS, INTENTS
    if _STATIC is None:
        _STATIC = _static_prompt()
    from harness import understanding_guidance as UG
    # 27/11 candidate: _ug = guide đã chọn do lần gọi trước truyền sang (retry); lần đầu tự chọn on_state. Tắt → None, prompt như cũ
    ug_state = UG.select("on_state", text, state_ctx, asked) if _ug is None and UG.enabled() else None
    ug_used = _ug if _ug is not None else ug_state
    red = Redactor()                                     # API ngoài: che SĐT / địa chỉ, khôi phục span sau khi trả về
    from core.pii import ner_enabled, ner_preload
    if ner_enabled() and not ner_preload():
        raise RuntimeError("address_ner_unavailable: cannot preserve address/payment boundaries")
    safe = red.redact({"text": text, "recent": recent[-6:], "summary": summary or "", "state": state_ctx or {}})
    prompt = (_STATIC + (CONSULT_PROMPT if settings.b2_two_tier else "") + (ADDRESS_SCOPE_PROMPT if settings.address_scope_gate else "")
              + (WRITE_PATH_PROMPT if settings.write_path_gate else "")
              + ("\nasks: khách hỏi phí giao hàng / phí ship / có mất phí vận chuyển không → delivery_time.\n" if settings.doc_answer else "")
              + ((PICK_PROMPT + "DANH MỤC: " + "; ".join(f"{k} {v}" for k, v in _catalog_refs().items())) if settings.pick_by_name else "")
              + (COMPACT_PROMPT if (settings.understanding_compact if compact is None else compact) else "")
              + UG.block(ug_used)
              + f"\n\nHôm nay: {today}\nTóm tắt phiên trước: {safe['summary'] or '(không có)'}\n"
              + _context_block(state_ctx, safe["state"])
              + f"Hội thoại gần đây: {json.dumps(safe['recent'], ensure_ascii=False)}\n"
              + (f"Nhân viên vừa hỏi về: {asked}\n" if asked else "") + f"Câu khách hiện tại: {safe['text']}"
              + (("\nLẦN TRÍCH TRƯỚC BỊ CODE LOẠI vì: " + "; ".join(_feedback) + ". Trích lại đúng hợp đồng: mọi span phải NGUYÊN VĂN "
                  "trong câu khách hiện tại, không có thì null; chỉ đặt ambiguity=needs_clarification khi khách thật sự chưa nói rõ "
                  "món / đối tượng.") if _feedback else ""))
    schema = _schema()
    d, ms, attempts, err = _call(prompt, schema, 1600)
    if d is None:
        raise RuntimeError(f"understanding_failed after {attempts} attempts: {err}")
    meta = {"backend": "qwen_simulated_deepseek" if settings.deepseek_simulated else "deepseek",
            "model": settings.qwen_model if settings.deepseek_simulated else settings.deepseek_model,
            "ms": ms, "attempts": attempts, "dropped": [], "contract": "v2",
            # DL05: độ dài JSON từng trường cấp ngoài của output model (chẩn đoán phần dài; token thật lấy từ usage DL01)
            "out_chars": {k: len(json.dumps(v, ensure_ascii=False)) for k, v in d.items()} if isinstance(d, dict) else {}}
    if ug_used is not None:
        meta["guidance"] = UG.stamp(ug_used, on_state=ug_state)
    d = _conform(d, schema, "$", meta["dropped"])
    hold_type = _type_hold(meta["dropped"])
    intent =d.get("intent") if d.get("intent") in INTENTS else None
    if intent is None:
        meta["dropped"].append({"intent": str(d.get("intent"))[:40], "why": "invalid"})
        intent = "greeting_or_other"
    flag_names = set(FLAGS) | {"medical_question", "asks_internal_cost"}
    on = {f for f in (d.get("flags") or []) if f in flag_names}
    safety = sorted({s for s in (d.get("safety") or []) if s in SAFETY})
    on |= {SAFETY_TO_FLAG[s] for s in safety if s in SAFETY_TO_FLAG}
    flags = {k: (1.0 if k in on else 0.0) for k in flag_names}
    slots, obs, addr_ref = {}, [], False
    for it in d.get("observations") or []:
        if settings.write_path_gate and isinstance(it, dict) and it.get("slot") == "address" and it.get("value_kind") == "reference":
            # v6p12 (H13-059 c3): lời nhắc địa chỉ đã nói trước không phải giá trị địa chỉ → không vào slot, dùng refs.previous_address
            meta["dropped"].append({"slot": "address", "why": "address_reference", "raw": _trace_raw(it.get("span"))})
            addr_ref = True
            continue
        o = _accept_observation(it, text, red, today, meta, asked=asked)
        if o is None:
            continue
        obs.append(o)
    obs = _resolve_overlap(obs, text, today, meta)
    for o in obs:
        if o["slot"] == "claimed_price_vnd":
            slots.setdefault("claimed_prices", []).append(o["value"])
        else:
            slots[o["slot"]] = o["value"]
    refs_ok = {c.get("ref") for c in (state_ctx or {}).get("candidates") or []} | {"CART", "ALL"}
    open_ids = {x.get("id") for x in (state_ctx or {}).get("pending") or [] if x.get("id")}
    items = _accept_requests(d, text, red, refs_ok, meta, open_ids, obs)
    withdrawn = []
    for it in d.get("withdrawn") or []:
        if isinstance(it, dict) and it.get("kind") in REQUESTS:
            ev = red.restore(str(it.get("evidence") or "")).strip()
            if ev and _ev_ok(ev, text):
                withdrawn.append({"kind": it["kind"], "evidence": ev,
                                  "request_id": it.get("request_id"), "target_ref": it.get("target_ref")})
            else:
                meta["dropped"].append({"withdrawn": it["kind"], "why": "evidence_not_in_text", "raw": _raw(it.get("evidence"))})
    resp = d.get("response_to_agent") if isinstance(d.get("response_to_agent"), dict) else {}
    act = resp.get("act") if resp.get("act") in ACTS else "none"
    rev = red.restore(str(resp.get("evidence") or "")).strip()
    if act != "none" and not (rev and _ev_ok(rev, text)):
        meta["dropped"].append({"response_to_agent": act, "why": "evidence_not_in_text", "raw": _raw(resp.get("evidence"))})
        act, rev = "none", ""
    asks = sorted({a for a in (d.get("asks") or []) if a in ASKS})
    question_target = d.get("question_target") or "general"
    refs = {k: bool((d.get("refs") or {}).get(k)) for k in ("previous_contact", "existing_order", "previous_address", "closing")}
    refs["previous_address"] = refs["previous_address"] or addr_ref
    amb = (d.get("ambiguity") or {}).get("level")
    amb = amb if amb in ("none", "needs_clarification") else "none"
    if hold_type:
        # 14/11: phần yêu cầu / rút lại / đồng ý / mơ hồ sai kiểu → không biết khách yêu cầu gì → lượt mơ hồ (request_state giữ,
        # không mở yêu cầu mới, không dùng yêu cầu cũ để ghi); hỏi lại thay vì mở quyền ghi
        amb = "needs_clarification"
        meta["type_hold"] = hold_type
    requests = sorted({r["kind"] for r in items})
    ev = {r["kind"]: r["evidence"] for r in items}
    asks_q = bool(d.get("asks_question"))
    consult = _accept_consult(d, text, red, meta) if settings.b2_two_tier else None
    pick = _accept_pick(d, text, red, meta) if settings.pick_by_name else None
    mention_targets = {c.get("ref"): c.get("sku") for c in (state_ctx or {}).get("candidates") or [] if c.get("sku")}
    _catalog_refs()
    mention_targets.update(_CATALOG_REFS_SKU)
    mentions = []
    for mention in d.get("product_mentions") or []:
        span = red.restore(str(mention.get("span") or "")).strip()
        sku = mention_targets.get(mention.get("target_ref"))
        qualifiers = mention.get("qualifiers") or []
        from harness.tools import product_name
        identity_ok = all(q and _verbatim(q, span) and q.casefold() in product_name(sku).casefold() for q in qualifiers) if sku else False
        if sku and span and _verbatim(span, text) and identity_ok:
            mentions.append({"sku": sku, "span": span})
        else:
            meta["dropped"].append({"slot": "product_mention", "why": "invalid_source_or_target" if identity_ok else "identity_qualifier_mismatch"})
            if not identity_ok:
                amb = "needs_clarification"
    if question_target == 'accessory':
        from harness.agent import is_accessory
        if not any(is_accessory(m['sku']) for m in mentions):
            asks = sorted((set(asks) - {'price', 'stock'}) | {'other'})
    route = {"intent": intent, "confidence": 1.0, "probabilities": {}, "flags": flags,
             "understanding": {"requests": requests, "asks_question": asks_q, "safety": safety, "asks": asks,
                               "response": act, "refs": refs, "ambiguity": amb, "withdrawn": [w["kind"] for w in withdrawn],
                               **({"consult": consult} if consult is not None else {})}}
    res = {"route": route, "slots": slots, "observations": obs, "requests": requests, "request_items": items,
           "request_evidence": ev, "withdrawn": withdrawn, "response": {"act": act, "evidence": rev}, "asks": asks,
           "refs": refs, "safety": safety, "asks_question": asks_q, "product_mentions": mentions, "question_target": question_target,
           "ambiguity": {"level": amb, "reason": str((d.get("ambiguity") or {}).get("reason") or "")[:160]}, "meta": meta,
           "asked_attrs": list(meta.get("asked_attrs") or []),
           **({"consult": consult} if consult is not None else {}), **({"name_pick": pick} if pick else {})}
    if _feedback is None:
        why = _retry_reasons(res, refs_ok, hold_type, meta) if settings.understanding_retry else []
        # 27/11 candidate: guide on_error khớp mã lỗi của lần gọi này → đi cùng lượt trích lại (vẫn tối đa một lần)
        ug_err = UG.select("on_error", text, state_ctx, asked, meta["dropped"]) if UG.enabled() else None
        if ug_err is not None and not ug_err["guides"]:
            meta["guidance"] = {**(meta.get("guidance") or UG.stamp(None, on_error=ug_err)), "on_error": ug_err["trace"]}
        err_hit = ug_err is not None and bool(ug_err["guides"])
        if why or err_hit:
            # v6p7 (23/11): trích lại TỐI ĐA một lần, kèm lý do; kết quả mới qua đúng các kiểm cũ (không nới). Lỗi API lần 2 →
            # giữ kết quả lần 1 (hành vi hiện có: hỏi khách / giữ yêu cầu).
            fb = why + ([UG.retry_note(ug_err)] if err_hit else [])
            try:
                res2 = understand(text, today, recent, summary, asked, state_ctx, _feedback=fb, compact=compact,
                                  _ug=ug_err if err_hit else ug_used)
                res2["meta"]["retry"] = {"reasons": fb, "first_ms": ms, "first_dropped": meta["dropped"][:8],
                                         "still": _retry_reasons(res2, refs_ok, res2["meta"].get("type_hold"), res2["meta"])}
                res2["meta"]["ms_total"] = ms + res2["meta"].get("ms", 0)
                if ug_err is not None:
                    res2["meta"]["guidance"] = {**(res2["meta"].get("guidance") or {}), "first": meta.get("guidance"),
                                                "on_error": ug_err["trace"],
                                                "still_codes": sorted(UG.error_codes(res2["meta"]["dropped"]))}
                return res2
            except Exception as e:                       # noqa: BLE001 — giữ kết quả lần 1
                meta["retry"] = {"reasons": fb, "error": str(e)[:160]}
                if err_hit:
                    meta["guidance"] = {**(meta.get("guidance") or {}), "on_error": ug_err["trace"], "retry_failed": True}
    return res


def _accept_pick(d, text, red, meta):
    """S2 v6p13: tên khách gọi → các SKU cha khớp. Span phải nguyên văn; mã ngoài danh mục bị bỏ; kind none / không span → None."""
    it = d.get("product_mention") if isinstance(d.get("product_mention"), dict) else {}
    kind, span = it.get("kind"), red.restore(str(it.get("span") or "")).strip()
    if kind not in ("model", "line"):
        return None
    if not _verbatim(span, text):
        meta["dropped"].append({"product_mention": kind, "why": "span_not_in_text", "raw": _raw(it.get("span"))})
        return None
    _catalog_refs()
    skus = list(dict.fromkeys(_CATALOG_REFS_SKU[r] for r in it.get("refs") or [] if r in _CATALOG_REFS_SKU))
    return {"kind": kind, "span": span, "skus": skus} if skus else None


def _retry_reasons(res, refs_ok, hold_type, meta):
    """v6p7: các mâu thuẫn TỰ THÂN trong output đã kiểm (không đọc lời khách bằng rule): (1) ambiguity=needs_clarification trong
    khi mọi mục mua / thêm giỏ đều có dòng hàng với mã ứng viên hợp lệ và tên sản phẩm nguyên văn; (2) số lượng có căn cứ không
    nguyên văn trong câu. Trả danh sách lý do (để gửi lại model) hoặc []."""
    out = []
    if any(d.get("why") == "condition_span_not_in_text" for d in meta.get("dropped", [])):
        out.append("condition.span phải nguyên văn trong câu hiện tại; lượt chỉ bổ sung địa chỉ/thanh toán không lặp điều kiện từ lịch sử")
    if any(d.get("why") == "identity_qualifier_mismatch" for d in meta.get("dropped", [])):
        out.append("Phiên bản trong product_mentions.qualifiers phải khớp tên SKU trong danh mục; không thay bằng mẫu kế nhiệm")
    if any(d.get("why") == "multiple_choices_in_line" for d in meta.get("dropped", [])):
        out.append("Một dòng chứa nhiều size/màu đã chọn; tách thành các dòng riêng có đúng bằng chứng, giữ tổng nếu khách nêu")
    if hold_type:
        # v6p7b (23/11, người dùng duyệt): trường quyết định (requests / withdrawn / ambiguity / response_to_agent) sai kiểu JSON
        # → cả lượt bị giữ; đây là lỗi định dạng của output → trích lại một lần, kèm đường dẫn trường (không kèm lời khách)
        out.append("các trường sai kiểu JSON so với schema: " + ", ".join(hold_type)[:240] + " — trả đúng kiểu theo schema")
    items = [it for it in res.get("request_items") or [] if it.get("kind") in PRODUCT_KINDS]
    if res["ambiguity"]["level"] == "needs_clarification" and not hold_type and items and all(
            not it.get("target_invalid") and it.get("lines")
            and all(ln.get("target_ref") in refs_ok and ln.get("product_span") for ln in it["lines"]) for it in items):
        out.append("ambiguity=needs_clarification nhưng mọi dòng hàng đều có mã ứng viên hợp lệ và tên sản phẩm nguyên văn")
    if any(x.get("slot") == "qty" and x.get("why") in ("quantity_unverified", "span_not_in_text") for x in meta.get("dropped") or []):
        out.append("quantity_span không có nguyên văn trong câu khách (trả nguyên văn, hoặc null cả quantity lẫn quantity_span)")
    return out


# ------------------------------------------------------------------------------------------- tóm tắt CRM (nhập phiên cũ)

def understand_record(summary, today):
    """Nhập tóm tắt phiên CRM đầu cuộc gọi trên đường đích: CÙNG hợp đồng observations, CÙNG kiểm span/giá trị bằng code
    (thay extractor.customer_slots rules/CERT/hybrid). Lỗi API → {} + meta lỗi (không nhập fact nào, không quay về rules)."""
    from harness.llm_extract import CUSTOMER_RULES, CUSTOMER_SLOTS, LABELS
    if not (summary or "").strip():
        return {}, {"calls": 0}
    keep = {k: v for k, v in CUSTOMER_SLOTS.items() if k not in ("blocker", "callback_requested", "self_name", "competitor_price_vnd",
                                                                   "claimed_price_vnd")}
    red = Redactor()
    safe = red.redact({"summary": summary})
    prompt = ("Trích thông tin VỀ KHÁCH được nêu RÕ trong bản tóm tắt phiên CRM dưới đây (không phải lời khách nói trực tiếp). "
              "Mỗi mục {\"slot\",\"span\",\"label\",\"stance\",\"subject\"}; span NGUYÊN VĂN trong tóm tắt; stance stated nếu "
              "tóm tắt khẳng định, negated nếu phủ định; subject self khi về khách.\n" + CUSTOMER_RULES + "\nĐịnh nghĩa slot:\n"
              + "\n".join(f"- {k}: {v}" for k, v in keep.items()) + f"\nlabel thuộc {LABELS} hoặc null.\n"
              "advised: sản phẩm nhân viên đã tư vấn / khách chọn CUỐI phiên đó, {\"product_span\": tên sản phẩm NGUYÊN VĂN, "
              "\"price_span\": giá đã báo CHO CHÍNH sản phẩm đó NGUYÊN VĂN hoặc null}; null nếu tóm tắt không nêu rõ một sản phẩm.\n"
              f"Tóm tắt: {safe['summary']}\nTrả JSON {{\"observations\": [...], \"advised\": ...}}.")
    schema = {"type": "object", "required": ["observations", "advised"], "additionalProperties": False, "properties": {"observations": {
        "type": "array", "items": {"type": "object", "required": ["slot", "span"], "properties": {
            "slot": {"type": "string", "enum": list(keep)}, "span": {"type": "string"},
            "label": {"type": ["string", "null"], "enum": LABELS + [None]},
            "stance": {"type": "string", "enum": STANCES}, "subject": {"type": "string", "enum": ["self", "other"]}}}},
        "advised": {"type": ["object", "null"], "properties": {"product_span": {"type": "string"},
                                                               "price_span": {"type": ["string", "null"]}}}}}
    d, ms, attempts, err = _call(prompt, schema, 400)
    meta = {"calls": attempts, "ms": ms, "dropped": []}
    if d is None:
        meta["error"] = err
        return {}, meta
    d = _conform(d, schema, "$", meta["dropped"])
    slots = {}
    for it in d.get("observations") or []:
        o = _accept_observation(it, summary, red, today, meta)
        if o and o["slot"] in keep:
            slots[o["slot"]] = o["value"]
    # sản phẩm đã tư vấn + giá đã báo cho CHÍNH sản phẩm đó: span phải có trong tóm tắt, catalog parser ra đúng MỘT sản phẩm,
    # span giá ra đúng MỘT số tiền — không lấy "sản phẩm đầu tiên / số tiền đầu tiên" của tóm tắt nhiều sản phẩm / nhiều giá
    adv = d.get("advised") if isinstance(d.get("advised"), dict) else None
    if adv:
        from harness.textnorm import find_money
        from harness.tools import find_products
        pspan = red.restore(str(adv.get("product_span") or "")).strip()
        prods = find_products(pspan) if pspan and _ok_span(pspan, summary) else []
        if len(prods) == 1:
            slots["product_advised"] = prods[0]
            mspan = red.restore(str(adv.get("price_span") or "")).strip()
            money = find_money(mspan) if mspan and _ok_span(mspan, summary) else []
            if len(money) == 1:
                slots["price_quoted_vnd"] = money[0][2]
            elif mspan:
                meta["dropped"].append({"slot": "price_quoted_vnd", "why": "price_span_invalid"})
        elif pspan:
            meta["dropped"].append({"slot": "product_advised", "why": "product_span_not_one_catalog_item"})
    return slots, meta
