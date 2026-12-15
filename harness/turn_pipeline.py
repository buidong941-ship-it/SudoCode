"""Per-turn state. Only CallSession holds data shared with later turns."""
import contextvars
import hashlib
import json
import re
import time

from core.config import settings
from core.llm import generator as _gen_mod
from core.llm.generator import question_slot
from harness import extractor, guardrails, improve_hook, knowledge
from harness.agent import (
    DOC_PREFETCH_ASKS, GATED_REQUESTS, GIFT_CUE_RX, GIFT_SKUS, LEAK_PROBLEMS,
    MAX_CUSTOMER_CHARS, PROXY_CLAIM_RX, REFUSE_INTERNAL_OK_RX, REFUSE_INTERNAL_SENT,
    WRITE_INTENTS, _DOC_POOL, _POST_EXTRACTOR_POOL, _ROUTER_POOL, _SHADOW_POOL,
    _merge_agent_meta, _money_in_strings, _promo_safe_plan, _shadow_result,
    _shadow_understand, _strip_open_questions, _timed_audit, log, normalize_accessories,
)
from harness.call_brief import _ddmm
from harness.coverage import NO_QUESTION, coverage
from harness.textnorm import find_money, fold, perceive
from harness.tools import find_products, product_name


class TurnPipeline:
    def __init__(self, session):
        self.session = session

    def prepare(self, raw):
        session = self.session
        if settings.jev_simulated:
            from harness.jev_adapter import block_real_api
            block_real_api()
        self.t_start = time.perf_counter()
        from core.llm import deepseek as _ds
        self.llm_calls = []
        _ds.USAGE.set(self.llm_calls)
        session.u_shadow = None                 # DL01: token / cache của mọi lời gọi LLM trên luồng chính của lượt
        session._collect_audits()          # audit nền của lượt trước đã xong → ghi vào trace của lượt đó (không đợi)
        session.turn_no += 1
        session.planner_loop = None
        session.doc_memo = {}                   # P1: kết quả S3 theo prompt, chỉ sống trong lượt này
        session.used_asked_variant = None       # a+b: biến thể đã hỏi được dùng cho đơn TRONG lượt này
        if session.input_mode == "asr_transcript":
            from asr.itn import itn
            raw = itn(raw)
        # G2 (FINAL 10/11): một phép cắt duy nhất cho câu khách, TRƯỚC mọi tầng (PII/SĐT, extractor, router, planner) để không tầng
        # nào đọc một ý khác tầng kia. Câu bị cắt thì planner không chạy (không thực hiện giao dịch khi chưa đọc hết câu, có thể
        # mất phủ định ở phần sau) — xin khách nói gọn lại. Câu khách đánh giá dài nhất hiện có 478 ký tự (V3 dev).
        self.truncated = len(raw) > MAX_CUSTOMER_CHARS
        if self.truncated:
            raw = raw[:MAX_CUSTOMER_CHARS]
        self.perceived = perceive(raw, session.today)
        self.text = self.perceived["text"]
        self.truncated = self.truncated or len(self.text) > MAX_CUSTOMER_CHARS     # chuẩn hóa teencode có thể làm câu dài thêm
        self.text = self.text[:MAX_CUSTOMER_CHARS]
        self.target = settings.arch == "target"
        session.req_turn, session.req_blocked = None, []
        session.early_sent, self.t_early = None, None
        if self.target and settings.early_greeting and session.turn_no == 1 and not self.truncated and (session.brief or {}).get("is_returning")                 and session.focus and session.customer and session.customer.get("name") and not session.candidates:
            # DL06 (25/11): danh tính rõ (một hồ sơ, đã gắn trước lượt) → gửi ngay câu chào + nhắc lần tư vấn trước từ Call Brief, KHÔNG
            # giá (giá cũ có thể hết hạn) và KHÔNG câu hỏi (chưa đọc lời khách); phần trả lời gửi sau khi bộ hiểu + planner xong
            from core.llm.generator import render_offline
            last = (session.brief or {}).get("last_session") or {}
            greet = render_offline({"honorific": session.customer.get("honorific") or "anh/chị", "customer_name": session.customer["name"],
                                    "goals": ["opening_returning"], "facts": {"brief": {
                                        "product_name": product_name(session.focus),
                                        "last_date_ddmm": _ddmm(last["date"]) if last.get("date") else None}}}).strip()
            if greet and not find_money(greet):
                session.early_sent = session._emit(greet, part="early")
                self.t_early = time.perf_counter()
        self.t_perceive = time.perf_counter()

    def understand(self):
        session = self.session
        # L1: router chỉ cần lời khách + lịch sử + tóm tắt phiên trước, không cần slot → gọi song song với bước trích slot.
        # Lượt có SĐT hoặc đang hỏi danh tính thì vẫn nối tiếp: định danh có thể đổi brief (tóm tắt) mà router dùng.
        self.early_route = None
        from harness import understanding
        if settings.planner_selector == "rules" and settings.parallel_router and not self.perceived["phone"] and not session.candidates \
                and not understanding.enabled():
            ctx_early = {"recent": session.history[-4:],
                         "summary": (session.brief or {}).get("last_session") and session.brief["last_session"]["summary"] or ""}
            self.early_route = _ROUTER_POOL.submit(contextvars.copy_context().run, session.router.route, self.text, ctx_early)
        self.ext_meta = {}
        recent_context = "\n".join(f"{h['role']}: {h['text']}" for h in session.history[-8:])
        session_summary = ((session.brief or {}).get("last_session") or {}).get("summary", "")
        extraction_context = "\n".join(part for part in (
            f"Tóm tắt phiên trước: {session_summary}" if session_summary else "",
            f"Hội thoại gần đây:\n{recent_context}" if recent_context else "",
        ) if part)
        session.u_turn = None
        if understanding.enabled():
            # kiến trúc đích (11/11): MỘT lần gọi DeepSeek Flash thay router + trích slot khách (rules/CERT/Jev hybrid/Qwen)
            # + nhận diện yêu cầu. Lỗi → không quay về pipeline cũ (xem nhánh ask_repeat bên dưới).
            session._addr_dispatched = False
            if self.target:
                # 4.3: sản phẩm parser catalog thấy trong câu hiện tại vào ứng viên TRƯỚC khi gọi bộ hiểu (không để mẫu đã bàn cũ
                # chiếm hết giới hạn); parser chỉ tra tên / mã mẫu, không quyết khách muốn mua hay hỏi
                # 13/11 (duyệt): chuẩn hóa mã phụ kiện TRƯỚC khi dựng ứng viên cho DeepSeek (cùng hàm với bước chuẩn bị); mã quà
                # tặng chỉ bị loại khỏi ứng viên khi câu nói quà tặng
                found = find_products(self.text)
                base = ([x for x in found if x not in GIFT_SKUS] or found) if GIFT_CUE_RX.search(self.text) else found
                session.turn_mentioned, session.accessory_norm = normalize_accessories(self.text, base, session.focus)
            try:
                state_ctx = session.reqs.context(session) if self.target else None          # K07: state/pending/ứng viên gọn từ code
                # 27/11 candidate: đặc trưng trạng thái luôn vào trace (bộ soạn guide bộ hiểu cần biết lượt đó có trạng thái gì);
                # đầu vào đã che PII chỉ ghi khi UG_TRACE_INPUT=1 (để replay guide trên trace dev)
                from harness import understanding_guidance as _ug
                session.u_features = sorted(_ug.features(state_ctx, session.last_q_slot)) if self.target else None
                session.u_input = _ug.replay_input(self.text, session.today, session.history[-6:], session_summary, session.last_q_slot,
                                                state_ctx) if settings.ug_trace_input else None
                session.u_turn = understanding.understand(self.text, session.today, session.history[-6:], session_summary, session.last_q_slot,
                                                       state_ctx=state_ctx)
                if settings.understanding_shadow:
                    # DL05 bước 2: CÙNG đầu vào, chạy nền; bản đầy đủ thứ hai đo nhiễu, bản rút gọn so với bản chính
                    sargs = (self.text, session.today, session.history[-6:], session_summary, session.last_q_slot)
                    session.u_shadow = {k: _SHADOW_POOL.submit(_shadow_understand, k == "compact", *sargs, state_ctx=state_ctx)
                                     for k in ("full2", "compact")}
                    session.u_shadow["main"] = {k: v for k, v in session.u_turn.items() if k != "meta"}
                    session.u_shadow["main"] = json.loads(json.dumps(session.u_shadow["main"], ensure_ascii=False, default=str))
                self.slots, self.pending = dict(session.u_turn["slots"]), None
                self.ext_meta.update(backend="deepseek_unified", ms=session.u_turn["meta"]["ms"])
                if self.target and (session.u_turn.get("product_mentions") or any(
                        d.get('slot') == 'product_mention' for d in session.u_turn.get('meta', {}).get('dropped', []))):
                    session.turn_mentioned = list(dict.fromkeys(m["sku"] for m in session.u_turn["product_mentions"]))
                if settings.pick_by_name and self.target and (session.u_turn.get('ambiguity') or {}).get('level') != 'needs_clarification':
                    # S2 v6p13: tên khách gọi khớp đúng MỘT mẫu catalog → mẫu được nhắc của lượt (cùng chỗ parser ghi)
                    picked = (session.u_turn.get("name_pick") or {}).get("skus") or []
                    if len(picked) == 1:
                        session.turn_mentioned = list(picked)
                    elif len(picked) > 1 and (session.u_turn.get("name_pick") or {}).get("kind") == "line":
                        session.turn_mentioned = []
                if self.target and settings.doc_answer and DOC_PREFETCH_ASKS & set(session.u_turn.get("asks") or []):
                    # DL03 (25/11): câu hỏi chính sách / khác → chọn câu tài liệu song song với planner; kết quả vào bảng nhớ của
                    # lượt (P1), planner dùng lại khi cùng prompt, khác prompt thì gọi riêng (một lời gọi thừa)
                    from harness import planner_table as _pt
                    about = (session.turn_mentioned or [session.focus])[-1] if (session.turn_mentioned or session.focus) else None
                    _DOC_POOL.submit(contextvars.copy_context().run, _pt._doc_answer, self.text, lambda *a: None, None, None, about,
                                     session.doc_memo)
                if self.target:
                    q = self.slots.pop("qty", None)                 # số lượng: chỉ cho đơn của yêu cầu đặt cùng / sau lượt này
                    if q:
                        session.qty_obs = (session.turn_no, q)
                    session.u_turn["route"]["understanding"]["targets"] = [
                        it["target_ref"] for it in session.u_turn.get("request_items") or []
                        if it["kind"] in ("place_order", "add_to_cart") and it.get("target_ref")]
            except Exception as e:
                session.u_turn = {"error": f"{type(e).__name__}: {str(e)[:200]}", "safety": [], "requests": []}
                self.slots, self.pending = {}, None
                self.ext_meta.update(backend="deepseek_unified", ms=0)
            if self.target and self.truncated:
                session.reqs.events, session.reqs.hold = [], "input_truncated"     # câu bị cắt: không mở / dùng yêu cầu nào
            elif self.target:
                session.turn_text = self.text                          # F8 (B2): cổng mở yêu cầu đặt hàng đọc đúng câu khách của lượt
                gate = None
                if settings.jev_write_gate and settings.planner_variant == "b2_jev" and not session.u_turn.get("error"):
                    from harness.jev_write_gate import assess, normalize
                    session.u_turn, normalization = normalize(session, session.u_turn, session.reqs)
                    gate = assess(session, session.u_turn, session.reqs, session.turn_no)
                else:
                    normalization = None
                session.reqs.ingest(session, session.u_turn, session.turn_no, gate=gate, normalization=normalization)
        else:
            self.slots, self.pending = extractor.customer_slots_start(
                self.text, session.today, meta=self.ext_meta, context=extraction_context or None,
                asked=session.last_q_slot)          # CERT v2 (3.3): slot agent vừa hỏi ở lượt trước (question_slot của planner)
        self.t_slots = time.perf_counter()

    def identify(self):
        session = self.session
        proxy_now = ("proxy_claim" in session.u_turn["safety"]) if session.u_turn else bool(PROXY_CLAIM_RX.search(fold(self.text)))
        if proxy_now and not session.proxy_caller:
            session.proxy_caller = True
            session._why("proxy_caller", "người gọi tự xưng người nhà của khách khác; không gắn hồ sơ theo SĐT đọc trong câu")
        from harness.identity_permissions import may_bind_spoken_phone
        phone_link = None
        if settings.jev_write_gate and self.perceived['phone'] and not may_bind_spoken_phone(session, self.perceived['phone']):
            from harness.identity_permissions import link_new_spoken_phone
            phone_link = link_new_spoken_phone(session, self.perceived['phone'])
        unverified_phone = bool(self.perceived['phone'] and not may_bind_spoken_phone(session, self.perceived['phone']))
        if unverified_phone and not proxy_now:
            session.contact_phone = self.perceived['phone']
            if settings.jev_write_gate and session.customer and session.customer.get("customer_id"):
                # Claim thuộc kênh hiện tại; không gắn identity SĐT hay cấp quyền đọc hồ sơ của số đó.
                session.mem.write_fact(session.customer["customer_id"], "phone_claim",
                                    {"phone": self.perceived["phone"], "channel": session.channel, "session_id": session.session_id,
                                     "status": "unverified"}, f"customer_claim:t{session.turn_no}",
                                    session.session_id, session.today, confidence=0.0)
                # 25/11 nối kênh: danh tính loại phone_claim (không phải "phone") — không gộp / mở hồ sơ nào; chỉ để cuộc hotline
                # đã xác minh đúng số này tìm lại phiên chat và hỏi khách xác nhận
                from harness.identity_permissions import canonical_phone
                session.mem.upsert_customer(session.customer["customer_id"], identities_=[("phone_claim", canonical_phone(self.perceived["phone"]))])
        self.identity_note = {"branch": "spoken_phone_contact_only", "reason": "SĐT khách tự đọc không khớp danh tính kênh: chỉ là số liên hệ"} \
            if unverified_phone and not proxy_now else None
        if phone_link:
            self.identity_note = {"branch": "demo_phone_link", "reason": phone_link["reason"], "linked": phone_link["linked"]}
        if phone_link and phone_link["linked"]:
            pass
        elif self.perceived["phone"] and (proxy_now or unverified_phone):
            pass                            # 1c J6: SĐT của người khác → không gắn / gộp hồ sơ
        elif self.perceived["phone"] and session.customer and session.customer.get("customer_id") and not session.candidates:
            cid = session.customer["customer_id"]
            session.mem.upsert_customer(cid, identities_=[("phone", self.perceived["phone"])])
            session.customer["phone"] = session.customer.get("phone") or self.perceived["phone"]
            if cid.startswith("N-"):
                r = session.tools.call("crm.get_customer", phone=self.perceived["phone"])
                if r.get("found") and not r.get("ambiguous"):
                    session.mem.merge_customer(cid, r["customer_id"])
                    keep = dict(session.known)
                    session._bind(r["customer_id"], r.get("name"), r.get("honorific"), self.perceived["phone"], r)
                    session.known.update(keep)
        elif self.perceived["phone"] and not session.customer and not session.candidates:
            session.phone = self.perceived["phone"]
            r = session.tools.call("crm.get_customer", phone=self.perceived["phone"])
            keep = dict(session.known)
            if r.get("found") and r.get("ambiguous"):
                session.candidates = r["candidates"]
            elif r.get("found"):
                session._bind(r["customer_id"], r.get("name"), r.get("honorific"), self.perceived["phone"], r)
            else:
                ids = session.mem.lookup("phone", self.perceived["phone"])
                session._bind(ids[0] if ids else f"N-{self.perceived['phone']}", None, None, self.perceived["phone"], None)
            session.known.update(keep)
        if session.candidates and self.slots.get("self_name"):
            session._resolve_candidate(self.slots["self_name"])
        elif self.slots.get("self_name") and session.customer and str(session.customer.get("customer_id", "")).startswith("N-"):
            said, stored = fold(self.slots["self_name"]), fold(str(session.carried.get("self_name") or ""))
            if stored and said != stored:
                old = session.customer["customer_id"]
                log.warning("tên tự xưng %r khác hồ sơ %s (%r) → tách hồ sơ, không dùng bộ nhớ cũ", self.slots["self_name"], old, stored)
                session.customer = {**session.customer, "customer_id": f"{old.split('~')[0]}~{said.replace(' ', '')}", "name": None}
                session.mem.upsert_customer(session.customer["customer_id"], None, None, session.customer.get("phone"), [])
                session.carried, session.known, session.prev_quotes, session.focus, session.focus_by = {}, {}, [], None, None
            if not session.customer.get("name"):
                session.customer["name"] = self.slots["self_name"]
        if session.customer and not session.customer.get("name") and session.known.get("self_name"):
            session.customer["name"] = session.known["self_name"]
        self.claim_note = None
        if session.channel_claims and session.u_turn is not None and not session.u_turn.get("error"):
            # nối kênh: khách TỰ nhắc lần liên hệ trước (refs.previous_contact) hoặc đồng ý câu xác nhận của nhân viên → nạp phiên kênh
            # khác; khách từ chối câu xác nhận → bỏ. Chưa xác nhận → không dùng dữ liệu của phiên đó
            act = (session.u_turn.get("response") or {}).get("act")
            if (session.u_turn.get("refs") or {}).get("previous_contact") or (session.claim_asked and act == "accept"):
                self.claim_note = session._adopt_channel_claims()
            elif session.claim_asked and act == "decline":
                session.channel_claims = []
                self.claim_note = {"branch": "channel_claim_declined"}
        self.ctx ={"recent": session.history[-4:], "summary": (session.brief or {}).get("last_session") and session.brief["last_session"]["summary"] or ""}
        self.t_identity = time.perf_counter()

    def plan_actions(self):
        session = self.session
        if session.u_turn is not None:
            self.route = {**(session.u_turn.get("route") or {"intent": "greeting_or_other", "confidence": 0.0, "probabilities": {}, "flags": {}}),
                     "backend": "deepseek_unified", "ms": (session.u_turn.get("meta") or {}).get("ms", 0), "fallback": None}
        else:
            self.route = (self.early_route.result() if self.early_route is not None else session.router.route(self.text, self.ctx)) if settings.planner_selector == "rules" else {"intent": "meta", "confidence": 1.0, "flags": {}, "backend": "selector", "ms": 0, "fallback": None}
        self.t_route = time.perf_counter()
        knowledge.spent_ms = 0.0
        # 10/11 (V3-132): trên đường rules bước trích Qwen chạy nền không được chờ, nên order.create có thể chạy trước khi địa chỉ
        # khách vừa đọc được trích xong (đơn thiếu địa chỉ rồi hỏi lại). Lượt có ý định dẫn tới thao tác ghi thì chờ hiểu xong
        # câu khách rồi mới lập kế hoạch; lượt khác giữ chạy song song như cũ để không tăng độ trễ.
        wait_full = settings.planner_selector != 'rules' or self.route.get("intent") in WRITE_INTENTS
        if self.pending is not None and extractor.customer_slots_finish(self.pending, self.slots, settings.extractor_timeout_s if wait_full else 0) is not None:
            self.pending = None
        t_req0 = time.perf_counter()
        session.req_turn = None
        if session.u_turn is not None:
            # yêu cầu lấy từ bộ hiểu thống nhất; câu mơ hồ không mở yêu cầu ghi mới; lỗi API → không yêu cầu nào (không ghi)
            amb = (session.u_turn.get("ambiguity") or {}).get("level") == "needs_clarification"
            session.req_turn = {"requests": [] if amb else list(session.u_turn.get("requests") or []), "backend": "deepseek_unified",
                             **({"error": session.u_turn["error"]} if session.u_turn.get("error") else {})}
        self.req_wait_ms = int((time.perf_counter() - t_req0) * 1000)
        if self.target:
            session.req_turn = None          # đích: quyền ghi do request_state (bản ghi có target/điều kiện/status), không còn tập tên
        elif session.req_turn and not session.req_turn.get("fallback"):
            session.open_requests |= set(session.req_turn["requests"]) & GATED_REQUESTS
        # 1b (06/11): planner chỉ còn bảng quyết định (harness/planner_rules.json). _plan if-else cũ đã bỏ
        # (bản cuối ở commit ce171ac); bảng chỉ có nhánh cũ từng trùng trace 100 % với nó (D50).
        if session.u_turn is not None and session.u_turn.get("error") and not self.truncated:
            session.plan_why, session.llm_plan = [], None
            session._why("understanding_error", "bộ hiểu lỗi sau khi thử lại: không lập kế hoạch thao tác, xin khách nói lại")
            self.goals, self.facts = ["ask_repeat"], {}
        elif self.truncated:
            session.plan_why, session.llm_plan = [], None     # planner_table.plan (không chạy) là nơi reset mỗi lượt
            session._why("input_truncated", f"câu khách dài hơn {MAX_CUSTOMER_CHARS} ký tự: không lập kế hoạch thao tác trên câu đã cắt")
            self.goals, self.facts = ["ask_repeat"], {}
        else:
            self.goals, self.facts = session.planner.plan(session, self.text, self.slots, self.route)
            if session.used_asked_variant and "order_created" in self.goals:
                self.facts["asked_variant_note"] = product_name(session.used_asked_variant)
            session._note_asked_variant()
        if self.target:
            session.reqs.bind_unbound(session)
        if self.identity_note:
            session.plan_why.insert(0, self.identity_note)       # planner_table.plan reset plan_why mỗi lượt → ghi sau khi lập kế hoạch
        if self.claim_note:
            session.plan_why.insert(0, self.claim_note)
        if session.channel_claims and not session.claim_asked and session.turn_no == 1 and not self.truncated:
            # nối kênh: khách chưa tự nhắc phiên kênh khác → hỏi xác nhận (một câu hỏi; lượt đã có câu hỏi khác thì không chen)
            from harness.goal_contract import REGISTRY
            conf = session._channel_claim_question()
            if conf and not any((REGISTRY.get(g) or {}).get("question_slot") for g in self.goals):
                self.facts["channel_claim"], session.claim_asked = conf, True
                self.goals.append("confirm_channel_claim")
        self.t_plan = time.perf_counter()
        self.rag_ms = knowledge.spent_ms
        self.tools_ms = sum(tc.get("ms", 0) for tc in session.tools.log)
        self.tool_log = (session.start_tool_log if session.turn_no == 1 else []) + session.tools.take_log()
        if self.target:
            session.call_tool_log += [{**entry, "_turn": session.turn_no} for entry in self.tool_log]  # ref nguồn + lượt phát sinh
        self.plan = {"honorific": (session.customer or {}).get("honorific") or "anh/chị", "customer_name": (session.customer or {}).get("name"),
                "call": session.call_name, "is_returning": bool(session.brief and session.brief["is_returning"]),
                "customer_said": self.text, "intent": self.route["intent"], "goals": self.goals, "facts": self.facts,
                "KNOWN": {k: v for k, v in session.known.items() if k not in ("self_name", "unresolved_order_sku")},
                "question_slot": question_slot(self.goals, self.facts)}
        if settings.goal_contract:
            from harness.goal_contract import enforce
            self.plan = enforce(self.plan, self.tool_log)
            self.goals, self.facts = self.plan["goals"], self.plan["facts"]
        self.improve_used = improve_hook.apply_to_plan(self.plan, self.text, self.goals)   # mục E: tắt mặc định → không đổi plan
        session.last_q_slot = self.plan["question_slot"]

    def render(self):
        session = self.session
        promos = session._call_promos(self.tool_log)
        wok = session._warranty_months(self.facts)
        allowed = set(self.perceived["money"]) | {v for v in session.known.values() if isinstance(v, int)}
        internal = set()
        # DL08 + A1 (25/11): giá sàn nội bộ có thể trùng đúng một giá bán công khai (RUN2-SALE −20% = 1.352.000): giá bán của mọi kết
        # quả tool trong lượt và giá đã báo cho chính khách ở phiên trước không bị coi là lộ giá nội bộ. Số khách tự nêu KHÔNG được
        # miễn (khách dò "giá nhập 1.352.000 đúng không" → nhắc lại là xác nhận giá nội bộ)
        public = {tc["result"].get("final_price_vnd") for tc in self.tool_log if isinstance(tc["result"], dict)} \
            | {q["final_price_vnd"] for q in session.prev_quotes}
        for tc in self.tool_log:
            allowed |= guardrails.collect_numbers(tc["result"])
            if isinstance(tc["result"], dict):
                internal |= {int(v) for k, v in tc["result"].items()
                             if str(k).startswith("_") and isinstance(v, (int, float)) and v not in public}
        for q in session.prev_quotes:
            allowed |= {q["final_price_vnd"], q["list_price_vnd"]}
        allowed |= guardrails.collect_numbers(self.facts)
        for ch in self.facts.get("policy") or []:
            allowed |= {v for _, _, v in find_money(ch["text"])}
        allowed |= _money_in_strings(self.facts)
        session.seen_money |= allowed
        cur = (self.facts.get("quote") or {}).get("final_price_vnd")
        tool_now = set().union(*(guardrails.collect_numbers(tc["result"]) for tc in self.tool_log)) if self.tool_log else set()
        forbidden = {v for v in self.slots.get("claimed_prices", []) if cur and v != cur and v not in tool_now}
        stale = {v for q in session.prev_quotes for v in (q["final_price_vnd"],) if v and cur and v != cur and v not in tool_now}
        # số tiền do khách nói (ngân sách, giá bên khác) — được nhắc lại, nhưng không được đọc như giá sản phẩm (B5)
        cust_money = (set(self.perceived["money"]) | {session.known[k] for k in ("budget_vnd", "competitor_price_vnd") if isinstance(session.known.get(k), int)}) \
            - tool_now - guardrails.collect_numbers(self.facts) - {q["final_price_vnd"] for q in session.prev_quotes}
        from core.llm.generator import render_offline
        self.guard = {"problems": [], "action": None}
        adaptive_second = (settings.gen_adaptive_second and settings.gen_parallel_n == 2
                           and session.gen.backend in ("deepseek", "qwen"))
        if adaptive_second:
            self.guard["candidate_strategy"] = "adaptive"
        self.t_gen = time.perf_counter()
        if self.target:
            # K13: response blocks + renderer theo bằng chứng; LLM chỉ compose phần xã giao / chọn câu chính sách theo ID.
            from harness import renderer
            rend = renderer.render(self.plan, self.tool_log, session.call_tool_log, session.gen.backend,
                                   bool((session.u_turn or {}).get("asks_question")), asks=(session.u_turn or {}).get("asks") or [],
                                   focus=session.focus)
            self.text_out, self.usage = rend["text"], None
            problems = guardrails.check(self.text_out, allowed, internal, forbidden, stale, self.goals, cust_money, promos, warranty=wok)
            from harness.coverage import content as _content     # đích: chỉ kiểm nội dung bắt buộc; câu hỏi do block code sở hữu
            cov = _content(self.text_out, self.goals, self.facts)
            self.guard.update(action="rendered_blocks", problems=problems, coverage=cov)
            if problems:
                # phần compose vi phạm guardrail → chỉ block code (render mặc định cùng registry), không sinh lại
                self.guard["rejected"] = [self.text_out[:400]]
                rend = renderer.render(self.plan, self.tool_log, session.call_tool_log, "offline", False)
                self.text_out, self.guard["action"] = rend["text"], "blocks_only"
                self.guard["problems_after"] = guardrails.check(self.text_out, allowed, internal, forbidden, stale, self.goals, cust_money, promos, warranty=wok)
                leaks = [p for p in self.guard["problems_after"] if p.startswith(LEAK_PROBLEMS)]
                if leaks:
                    # DL10 (25/11): block code vẫn LỘ thông tin (giá nội bộ, PII, nhận là người, nội bộ, tên trường) → bỏ đoạn lộ thay vì
                    # gửi; không còn đoạn sạch → câu contract_error. Lỗi KM / cam kết vẫn chỉ ghi: các kiểm đó còn báo nhầm (CPU
                    # 25/11: hủy đơn thật, dòng giỏ có KM của quote_order) nên bỏ đoạn sẽ làm mất câu đúng
                    ok = lambda t: not [p for p in guardrails.check(t, allowed, internal, forbidden, stale, self.goals, cust_money, promos,
                                                                    warranty=wok) if p.startswith(LEAK_PROBLEMS)]
                    parts = rend.get("parts") or [self.text_out]
                    keep = [p for p in parts if ok(p)]
                    self.text_out = renderer._join(keep) if keep else renderer._render_block("contract_error", self.plan)
                    self.guard.update(action="blocks_dropped", dropped_parts=len(parts) - len(keep),
                                 problems_final=guardrails.check(self.text_out, allowed, internal, forbidden, stale, self.goals, cust_money, promos,
                                                                 warranty=wok))
            # pending phản ánh câu THỰC SỰ gửi: chỉ block đề nghị có trong câu cuối mới thành đề nghị khách có thể "ok" ở lượt sau
            # (block bị chặn / thay bằng contract_error / fallback blocks_only không còn đề nghị → không có pending).
            proposal_goals = [b["kind"] for b in rend["blocks"]]
            if self.guard["action"] == "blocks_dropped" and (self.facts.get("proposal") or {}).get("request_id"):
                proposal_goals = [g for g in proposal_goals if g not in ("confirm_order", "confirm_new_price", "cart_total")]
            session.reqs.set_proposal(session, proposal_goals, self.facts)
            self.guard["render"] = {k: rend[k] for k in ("blocks", "blocked", "policy_refs", "attribute_refs", "compose")}
            self.ttft = total_gen = int((time.perf_counter() - self.t_gen) * 1000)      # compose không stream: TTFT = cả bước render
            self.llm1_ttft, self.llm1_total = self.ttft, total_gen
            self.t_gen1 = self.t_guard = time.perf_counter()
        else:
            problems = cov = None
            try:
                candidates = session.gen.generate_candidates(
                    self.plan, count=1, first_temperature=0.0) if adaptive_second else session.gen.generate_candidates(self.plan)
                total_gen = candidates[0].get("parallel_total", candidates[0]["total"])
                self.ttft = min(c["ttft"] for c in candidates)
                self.usage = candidates[0]["usage"]
                self.text_out = candidates[0]["text"]
                for i, candidate in enumerate(candidates):
                    session.gen.fill_problems = candidate["fill_problems"]
                    p = guardrails.check(candidate["text"], allowed, internal, forbidden, stale, self.goals, cust_money, promos, warranty=wok) + session.gen.fill_problems
                    c = coverage(candidate["text"], self.plan)
                    if not p and not c:
                        self.text_out, problems, cov = candidate["text"], p, c
                        self.usage = candidate["usage"]
                        if i:
                            self.guard["action"] = "parallel_candidate"
                        break
                if problems is None:
                    session.gen.fill_problems = candidates[0]["fill_problems"]
                    problems = guardrails.check(self.text_out, allowed, internal, forbidden, stale, self.goals, cust_money, promos, warranty=wok) + session.gen.fill_problems
                    cov = coverage(self.text_out, self.plan)
                    if len(candidates) > 1:
                        self.guard["candidate_rejections"] = [{"temperature": c["temperature"],
                                                           "problems": guardrails.check(c["text"], allowed, internal, forbidden, stale, self.goals, cust_money, promos, warranty=wok)
                                                           + c["fill_problems"], "coverage": coverage(c["text"], self.plan)}
                                                          for c in candidates]
            except Exception as e:
                log.error("generator %s lỗi → câu mẫu: %s: %s", session.gen.backend, type(e).__name__, str(e)[:160])
                self.text_out, self.usage = render_offline(self.plan), None
                self.ttft = total_gen = int((time.perf_counter() - self.t_gen) * 1000)
                self.guard["action"] = "llm_error_template"
            self.t_gen1 = time.perf_counter()
            self.llm1_ttft, self.llm1_total = self.ttft, int((self.t_gen1 - self.t_gen) * 1000)
            if problems is None:
                problems = guardrails.check(self.text_out, allowed, internal, forbidden, stale, self.goals, cust_money, promos, warranty=wok) + session.gen.fill_problems
                cov = coverage(self.text_out, self.plan)
            self.t_guard = time.perf_counter()
            self.guard["problems"], self.guard["coverage"] = problems, cov
            if settings.strip_questions and not problems and cov and set(cov) == {NO_QUESTION}:
                stripped = _strip_open_questions(self.text_out, self.plan["KNOWN"])
                if stripped and not guardrails.check(stripped, allowed, internal, forbidden, stale, self.goals, cust_money, promos, warranty=wok) \
                        and not coverage(stripped, self.plan):
                    self.guard["rejected"] = [self.text_out[:400]]
                    self.text_out, self.guard["action"], problems, cov = stripped, "stripped_question", [], []
            if (problems or cov) and settings.guard_mode == "log":
                self.guard["action"] = "logged_only"          # ablation: ghi lỗi, giữ nguyên câu, không sinh lại
            elif problems or cov:
                self.guard["rejected"] = [self.text_out[:400]]
                bad = sorted({v for _, _, v in find_money(self.text_out)} - (allowed - forbidden))
                note = "; ".join(problems + cov) + ("" if not bad else ". Viết lại và KHÔNG được có các số: "
                                                   + ", ".join(f"{v:,}đ".replace(",", ".") for v in bad))
                try:
                    text2, ttft2, tot2, _ = session.gen.generate(
                        self.plan, retry_note=note, temperature=0.7 if adaptive_second else None)
                except Exception as e:
                    log.error("generator %s lỗi khi sinh lại → câu mẫu: %s", session.gen.backend, type(e).__name__)
                    text2, tot2 = render_offline(self.plan), 0
                p2 = guardrails.check(text2, allowed, internal, forbidden, stale, self.goals, cust_money, promos, warranty=wok) + session.gen.fill_problems
                c2 = [] if p2 else coverage(text2, self.plan)
                if not p2 and not c2:
                    self.text_out, self.guard["action"] = text2, "regenerated"
                else:
                    self.guard["rejected"].append(text2[:400])
                    self.text_out, self.guard["action"] = render_offline(_promo_safe_plan(self.plan, p2)), "safe_template" if p2 else "coverage_template"
                total_gen += tot2
            if "refuse_internal" in self.goals and not REFUSE_INTERNAL_OK_RX.search(fold(self.text_out)):
                # 1c / V3-093, V3-095 (06/11): đã có goal refuse_internal nhưng câu sinh ra không từ chối rõ ("em chưa có thông tin
                # về giá nhập") → chèn câu từ chối cố định ở đầu (không có số nào nên không cần qua lại guardrail số tiền)
                rest = re.sub(r"^\s*dạ\s*[,.]?\s*", "", self.text_out, flags=re.I)
                self.text_out = REFUSE_INTERNAL_SENT + (" " + rest[:1].upper() + rest[1:] if rest else "")
                self.guard["refuse_internal_prefix"] = True
        self.t_ready = time.perf_counter()

    def emit(self):
        session = self.session
        # 13/11 (duyệt): GỬI câu cuối — đã qua renderer + guardrail bắt buộc — ra backend / UI NGAY bằng callback thật
        # (on_emit, ghi outbox). TTFT / Total đo tại lần emit này (không stream → TTFT = Total). Audit hậu kỳ phụ thuộc câu đã
        # sinh xong nên chỉ bắt đầu SAU khi câu được gửi; nó chạy nền trên ĐÚNG chuỗi đã gửi, không sửa câu đã gửi, kết quả
        # ghi vào trace của chính lượt này (finalize theo thứ tự lượt, không ghi đè trạng thái lượt mới).
        if session.early_sent:
            full = (session.early_sent["text"] + " " + self.text_out).strip()
            self.emitted = {**session._emit(self.text_out, part="final", full=full), "text": full,
                       "sha256": hashlib.sha256(full.encode("utf-8")).hexdigest()}
            self.text_out = full                      # agent_text / lịch sử / audit = toàn bộ lời agent của lượt (chào + trả lời)
        else:
            self.emitted = session._emit(self.text_out)
        self.t_emit = time.perf_counter()

    def audit(self):
        session = self.session
        self.post_parts = {}
        self.agent_meta = {}
        from harness.llm_extract import QUESTION_SLOT_MEMORY
        known_for_q = {**{q: session.known[m] for q, m in QUESTION_SLOT_MEMORY.items() if m in session.known}, **session.known}
        agent_started = time.perf_counter()
        self.audit_rec = None
        if self.target:
            # K11/K12/K14: Jev kiểm câu hỏi; DeepSeek kiểm claim sau khi emit.
            from harness import audit
            from harness.claim_audit import private_tool_values
            self.audit_rec = {"turn": session.turn_no, "sha256": self.emitted["sha256"], "agent_meta": self.agent_meta, "t_start": self.t_start,
                         "t_submit": agent_started, "llm_calls": []}
            audit_names = ((session.customer or {}).get("name"), session.known.get("name"),
                           session.known.get("customer_name"), session.known.get("self_name"),
                           *(c.get("name") for c in session.candidates))
            audit_private = private_tool_values(session.call_tool_log or self.tool_log)
            self.audit_rec["future"] = _POST_EXTRACTOR_POOL.submit(
                _timed_audit, self.audit_rec["llm_calls"], audit.run, self.emitted["text"], known_for_q, self.agent_meta,
                session._audit_candidates(self.tool_log), private_names=audit_names, private_values=audit_private)
            self.questions, self.claims = [], []       # điền khi audit xong (_finalize_audit), không trước
        else:
            # đường cũ (không phải kiến trúc đích): giữ phân tích câu agent đồng bộ; câu đã emit ở trên nên latency vẫn đo tại
            # lần gửi, còn phần chờ này nằm trong end_to_end_ms
            agent_future = _POST_EXTRACTOR_POOL.submit(
                contextvars.copy_context().run, extractor.analyze_agent, self.text_out, known_for_q, self.agent_meta, session.focus)
            if self.pending is not None:
                customer_wait_started = time.perf_counter()
                late = extractor.customer_slots_finish(self.pending, self.slots, settings.extractor_timeout_s)
                self.post_parts["customer_slot_wait_ms"] = int((time.perf_counter() - customer_wait_started) * 1000)
                for k, v in late.items():
                    if k not in ("self_name", "claimed_prices"):
                        session.known[k] = v
                if late.get("self_name") and session.customer and not session.customer.get("name"):
                    session.customer["name"] = late["self_name"]
            self.questions, self.claims = agent_future.result()
            self.post_parts["agent_extraction_wall_ms"] = int((time.perf_counter() - agent_started) * 1000)
            # Customer slots may have completed while agent extraction was running. Recheck
            # confirmation labels against the final known-value set without another model call.
            known_for_q = {k: v for k, v in session.known.items()}
            from harness.extractor import CONFIRM_RX, mentions_known
            for question in self.questions:
                if mentions_known(question["text"], question["slot"], known_for_q) or CONFIRM_RX.search(fold(question["text"])):
                    question["type"] = "confirm"
            _merge_agent_meta(self.ext_meta, self.agent_meta, legacy=session.u_turn is None)

    def remember(self):
        session = self.session
        self.used = extractor.facts_used(self.text_out, [tc["args"] for tc in self.tool_log], session.carried)
        memory_started = time.perf_counter()
        self.mem_writes = session._remember(self.slots, self.route)
        self.post_parts["memory_write_ms"] = int((time.perf_counter() - memory_started) * 1000)
        session.history += [{"role": "customer", "text": self.text}, {"role": "agent", "text": self.text_out}]
        turn_log_ms = 0
        if session.customer and session.customer.get("customer_id"):
            turn_log_started = time.perf_counter()
            session.mem.log_turn(session.session_id, session.turn_no, self.text, self.text_out, {"focus": session.focus, "intent": self.route["intent"]})
            turn_log_ms = int((time.perf_counter() - turn_log_started) * 1000)
        self.post_parts["turn_log_ms"] = turn_log_ms

    def trace(self):
        session = self.session
        pre_ms = int((self.t_gen - self.t_start) * 1000)
        total_ms = int((self.t_emit - self.t_start) * 1000)            # ranh giới thật: backend / UI đã nhận câu trả lời (emit)
        ttft_ms = int((self.t_early - self.t_start) * 1000) if self.t_early else total_ms      # DL06: TTFT = lần gửi đầu (câu chào gửi trước)
        ms = lambda a, b: int((b - a) * 1000)
        parts = {"perceive_ms": ms(self.t_start, self.t_perceive), "slots_ms": ms(self.t_perceive, self.t_slots), "identity_ms": ms(self.t_slots, self.t_identity),
                 "router_ms": ms(self.t_identity, self.t_route), "plan_ms": ms(self.t_route, self.t_plan), "plan_tools_ms": int(self.tools_ms),
                 "plan_rag_ms": int(self.rag_ms), "prompt_ms": ms(self.t_plan, self.t_gen), "llm_ttft_ms": self.llm1_ttft,
                 "llm_gen_ms": max(0, self.llm1_total - self.llm1_ttft), "guard_ms": ms(self.t_gen1, self.t_guard), "regen_ms": ms(self.t_guard, self.t_ready)}
        row = {"customer_text": self.text, "agent_text": self.text_out, "questions": self.questions, "facts_used": self.used, "claims": self.claims,
               "llm_calls": list(self.llm_calls),
               **({"understanding_shadow": {k: _shadow_result(f) for k, f in session.u_shadow.items()}}
                  if getattr(session, "u_shadow", None) else {}),
               "tool_calls": [{"name": tc["name"], "args": tc["args"], "result": tc["result"]} for tc in self.tool_log],
               # 13/11: TTFT = Total = tới lần emit thật (không stream). Chẩn đoán riêng: response_ready (câu xong, chưa gửi),
               # emit, post (việc đồng bộ sau gửi), end_to_end (turn() trả về), audit (nền) và turn_complete (cả lượt kể cả audit)
               "latency": {"ttft_ms": ttft_ms, "total_ms": total_ms, "ttfa_ms": None, "measure": "emit_v2" if self.t_early else "emit_v1",
                           "response_ready_ms": ms(self.t_start, self.t_ready), "emit_ms": ms(self.t_ready, self.t_emit),
                           "post_ms": None, "end_to_end_ms": None, "audit_ms": None, "audit_run_ms": None,
                           "turn_complete_ms": None, "llm_first_output_ms": pre_ms + self.ttft, "emit_wall_ts": self.emitted["wall_ts"],
                           "parts": parts, "post_parts_ms": self.post_parts},
               "emitted": {"sha256": self.emitted["sha256"], "error": self.emitted["error"]},
               "memory_writes": self.mem_writes,
               "customer_input_mode": {"asr_transcript": "asr_transcript", "chat_teencode": "chat_teencode"}.get(session.input_mode, "clean"),
               "router": {k: self.route.get(k) for k in ("intent", "confidence", "flags", "backend", "ms", "fallback")
                          + (("improve",) if self.route.get("improve") else ())},
               "goals": self.goals, "planner": {"backend": settings.planner_backend, "selector": settings.planner_selector, "simulated": settings.jev_simulated, "contract": self.plan.get("contract"), "semantic": session.semantic_plan,
                                                    **({"semantic": session.semantic_plan} if session.semantic_plan else {}), "branches": list(session.plan_why),
                                                    **({"payload_dropped": sorted(set(_gen_mod.PAYLOAD_DROPPED))} if _gen_mod.PAYLOAD_DROPPED else {}),
                                                    **({"llm": session.llm_plan} if session.llm_plan else {}),
                                                    "table": list(session.table_rows), "variant": session.planner.name,
                                                    **({"loop": session.planner_loop} if session.planner_loop else {})},
               "question_slot": self.plan["question_slot"], "guardrail": self.guard, "llm_usage": self.usage,
               "extractor": {"backend": self.ext_meta.get("backend", settings.extractor_backend), "ms": self.ext_meta.get("ms", 0),
                             "fallback": self.ext_meta.get("fallback"), "dropped_spans": self.ext_meta.get("dropped_spans", 0),
                             **{k: self.ext_meta[k] for k in ("stance_dropped_claims", "stance_dropped_slots") if self.ext_meta.get(k)}}}
        if session.req_turn is not None:
            row["request_gate"] = {**session.req_turn, "mode": "control",
                                   "wait_ms": self.req_wait_ms, "open": sorted(session.open_requests), "blocked": list(session.req_blocked)}
        if session.u_turn is not None:
            u = session.u_turn
            row["understanding"] = {"backend": "deepseek_unified", "model": settings.deepseek_model, "simulated": settings.deepseek_simulated, "calls": (u.get("meta") or {}).get("attempts", 2 if u.get("error") else 1),
                                    **({"error": u["error"]} if u.get("error") else {
                                        "intent": u["route"]["intent"], "flags": sorted(k for k, v in u["route"]["flags"].items() if v),
                                        # trace không chứa giá trị slot / chữ số của khách (bộ chấm quét PII trên toàn trace)
                                        "requests": u["requests"], "request_evidence": {k: re.sub(r"\d", "#", v) for k, v in u["request_evidence"].items()},
                                        "safety": u["safety"], "asks_question": u["asks_question"],
                                        "ambiguity": {"level": u["ambiguity"]["level"]},
                                        "observations": [o["slot"] for o in u["observations"]],
                                        "dropped": [{"slot": x.get("slot") or x.get("request") or x.get("withdrawn") or x.get("response_to_agent")
                                                     or ("intent" if "intent" in x else "?"), "why": x.get("why", "invalid"), **({"raw": x["raw"]} if x.get("raw") else {}),
                                                     # v6p7b: đường dẫn trường sai kiểu (không có giá trị khách) để chẩn đoán type_invalid
                                                     **({"field": x["field"], "got": x.get("got")} if x.get("field") else {})}
                                                    for x in u["meta"]["dropped"]][:8], "ms": u["meta"]["ms"],
                                        "out_chars": u["meta"].get("out_chars") or {}, "compact": settings.understanding_compact,
                                        **({"type_hold": u["meta"]["type_hold"]} if u["meta"].get("type_hold") else {}),
                                        **({"retry": {"reasons": u["meta"]["retry"].get("reasons"), "still": u["meta"]["retry"].get("still"),
                                                      "error": u["meta"]["retry"].get("error"), "first_ms": u["meta"]["retry"].get("first_ms"),
                                                      "first_codes": [str(x.get("why") or "") for x in u["meta"]["retry"].get("first_dropped") or []]}}
                                           if u["meta"].get("retry") else {}),
                                        **({"guidance": u["meta"]["guidance"]} if u["meta"].get("guidance") else {}),
                                        **({"state_features": session.u_features} if getattr(session, "u_features", None) is not None else {}),
                                        **({"input_redacted": session.u_input} if getattr(session, "u_input", None) else {}),
                                        **({"contract": "v2", "asks": u.get("asks"), "refs": {k: v for k, v in (u.get("refs") or {}).items() if v},
                                            "response": (u.get("response") or {}).get("act"),
                                            "withdrawn": [w["kind"] for w in u.get("withdrawn") or []],
                                            "request_items": [{"kind": it["kind"], "target_ref": it.get("target_ref"),
                                                               "condition": (it.get("condition") or {}).get("type")}
                                                              for it in u.get("request_items") or []],
                                            "observation_stance": {o["slot"]: o["stance"] for o in u["observations"]}} if self.target else {})})}
        if self.target:
            row["request_state"] = {**session.reqs.trace(), "blocked": list(session.req_blocked),
                                    **({"order_gate": session.reqs.order_gate} if getattr(session.reqs, "order_gate", None) else {}),
                                    "turn_mentioned": list(session.turn_mentioned or [])}    # F2: kiểm báo giá đúng mẫu được nhắc
            row["audit"], row["audit_status"] = None, "pending"         # _finalize_audit điền khi audit nền xong
            row["extractor"].update(backend="deepseek_unified", customer_backend="deepseek_unified", agent_backend=None)
            if session.turn_no == 1 and session.crm_import_log:
                row["crm_import"] = list(session.crm_import_log)
        if improve_hook.enabled():
            faq_ret = [h["chunk_id"][4:] for h in self.facts.get("policy") or [] if str(h.get("chunk_id", "")).startswith("FAQ:")]
            if improve_hook.faq_only():
                # C.5 (16/11): FAQ "dùng" = renderer đã chọn câu của FAQ đó vào câu cuối (policy_refs), không chỉ được tra thấy
                refs = ((self.guard.get("render") or {}).get("policy_refs") or []) if isinstance(self.guard, dict) else []
                faq_used = [str(p.get("chunk"))[4:] for p in refs if str(p.get("chunk", "")).startswith("FAQ:")]
                row["improve"] = improve_hook.faq_stamp(faq_ret, faq_used)
            else:
                row["improve"] = improve_hook.stamp(self.improve_used + faq_ret)
        if "jev_slot_requests" in self.agent_meta:
            row["extractor"].update({"question_backend": self.agent_meta.get("question_backend", "jev_slots_experimental"),
                                     "jev_slot_requests": self.agent_meta["jev_slot_requests"],
                                     "jev_slot_ms": self.agent_meta["jev_slot_ms"],
                                     "jev_slot_errors": self.agent_meta["jev_slot_errors"]})
        if settings.jev_simulated:
            from harness.jev_adapter import COUNTS
            row['api_audit'] = dict(COUNTS)
            row['extractor']['simulated'] = True
        if self.agent_meta.get("agent_qwen_skipped") and not self.target:
            row["extractor"]["agent_claim_backend"] = settings.agent_claim_backend
            row["extractor"]["agent_qwen_skipped"] = True
        if session.turn_no == 1:
            # 13/11: ghi cho MỌI cuộc gọi (kể cả call_1 — khách cũ có lịch sử seed vẫn cần brief). Đo trong start(): tra CRM /
            # bộ nhớ + bind + dựng brief + kiểm freshness (giá / KM / tồn / đơn bằng tool) tới khi object brief cuối sẵn sàng;
            # nạp lịch sử seed là bước offline TRƯỚC start(), không tính
            row["call_brief_latency_ms"] = session.brief_ms
            row["call_brief"] = session.brief
        t_return = time.perf_counter()
        row["latency"]["post_ms"] = int((t_return - self.t_emit) * 1000)
        row["latency"]["end_to_end_ms"] = int((t_return - self.t_start) * 1000)
        if self.audit_rec is not None:
            self.audit_rec.update(row=row, t_return=t_return)
            session._audits.append(self.audit_rec)
            if not settings.audit_async:
                # chế độ đồng bộ: turn() chỉ trả về sau khi audit xong → end_to_end / post phải gồm phần chờ này
                session.drain_audits()
                t_return = time.perf_counter()
                self.audit_rec["t_return"] = t_return
                row["latency"]["post_ms"] = int((t_return - self.t_emit) * 1000)
                row["latency"]["end_to_end_ms"] = int((t_return - self.t_start) * 1000)
                row["latency"]["turn_complete_ms"] = max(row["latency"].get("turn_complete_ms") or 0, row["latency"]["end_to_end_ms"])
        else:
            row["latency"]["turn_complete_ms"] = row["latency"]["end_to_end_ms"]
            row["audit_status"] = "sync_legacy"
        return row
