"""CallSession coordinates customer identification, planning, responses and turn audits."""
import hashlib
import re
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutTimeout

from core import log as cclog
from core.config import settings
from core.llm.generator import Generator
from core.llm.router import Router
from harness import extractor, improve_hook, knowledge
from harness.actions.pricing import PricingActions
from harness.actions.address import AddressActions
from harness.actions.order import OrderActions
from harness.actions.exchange import ExchangeActions
from harness.actions.contact import ContactActions
from harness.call_brief import SEED_TRANSIENT, _ddmm, _mem_layers, _seed_facts, build_brief
from harness.request_revision import _parent as _par
from harness.textnorm import find_money, fold
from harness.lexicon import rx as lexrx
from harness.tools import (ToolBox, find_products, find_variant as find_variant, mention_spans, mt, product_name, public_view as public_view)

CLAIM_CHANNEL_VI = {"chat_fanpage": "Fanpage", "zalo_oa": "Zalo"}
CATEGORY_WORDS = [("may loc khong khi", "gia-dung/may-loc-khong-khi"), ("may loc nuoc", "gia-dung/may-loc-nuoc"),
                  ("noi chien", "gia-dung/noi-chien"), ("quat", "gia-dung/quat"), ("giay", "thoi-trang/giay"),
                  ("ao khoac", "thoi-trang/ao"), ("may hut sua", "me-be"), ("xe day", "me-be"), ("binh sua", "me-be"),
                  ("may ham sua", "me-be"), ("ghe o to", "me-be")]
log = cclog.get("agent")
_POST_EXTRACTOR_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="agent-extract")
_ROUTER_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="agent-router")      # L1: PARALLEL_ROUTER=1
_DOC_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="agent-doc")           # DL03: chọn câu tài liệu chạy trước planner
DOC_PREFETCH_ASKS = {"other", "return_policy", "delivery_time"}
LEAK_PROBLEMS = ("lộ giá nội bộ", "lộ PII", "nhận là người thật", "nhắc thông tin nội bộ", "lộ tên trường kỹ thuật")
_SHADOW_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="agent-shadow")   # DL05 bước 2: so bản đầy đủ / rút gọn


def _shadow_result(f):
    if not hasattr(f, "result"):
        return f                                       # "main": bản chính đã chép
    try:
        return f.result(timeout=60)
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {str(e)[:160]}"}


def _shadow_understand(compact, *args, **kw):
    """Một lời gọi bộ hiểu chẩn đoán (UNDERSTANDING_SHADOW): usage ghi vào list riêng, không lẫn vào llm_calls của lượt."""
    from core.llm import deepseek as _ds
    from harness import understanding
    usage = []
    _ds.USAGE.set(usage)
    try:
        out = understanding.understand(*args, compact=compact, **kw)
        meta = out.pop("meta", {}) or {}
        return {"out": out, "usage": usage, "out_chars": meta.get("out_chars") or {}, "dropped": meta.get("dropped") or []}
    except Exception as e:  # noqa: BLE001 — chẩn đoán, không ảnh hưởng lượt
        return {"error": f"{type(e).__name__}: {str(e)[:160]}", "usage": usage}


def _merge_agent_meta(dst, am, legacy):
    """Gộp meta phân tích câu agent (audit) vào meta extractor của lượt: ms, span bị bỏ, claim/slot bị loại theo stance,
    fallback; đường cũ còn ghi backend."""
    for key in ("ms", "dropped_spans"):
        dst[key] = int(dst.get(key, 0) or 0) + int(am.get(key, 0) or 0)
    for key in ("stance_dropped_claims", "stance_dropped_slots"):   # CONTRACT_V2: để đọc lại từng claim/slot bị loại
        if am.get(key):
            dst[key] = list(dst.get(key) or []) + list(am[key])
    if legacy and am.get("backend"):
        # kiến trúc đích: phía khách luôn là deepseek_unified; backend phân tích câu agent nằm riêng ở agent_backend
        dst["backend"] = am["backend"]
    fallbacks = [x for x in (dst.get("fallback"), am.get("fallback")) if x]
    if fallbacks:
        dst["fallback"] = " | ".join(dict.fromkeys(fallbacks))


def _timed_audit(usage, fn, *args, **kwargs):
    """Chạy audit hậu kỳ với bộ đếm riêng của lượt và ghi mốc bắt đầu / kết thúc."""
    from core.llm.deepseek import USAGE

    token = USAGE.set(usage)
    try:
        t0 = time.perf_counter()
        out = fn(*args, **kwargs)
        return out, t0, time.perf_counter()
    finally:
        USAGE.reset(token)
STACKABLE_SKIP = {"COD-0", "NAM-SHIP0"}
FILTER_OF = {"SKU-AP-X": "SKU-AP-FLT-X", "SKU-AP-Y": "SKU-AP-FLT-X", "SKU-AP-PRO": "SKU-AP-FLT-P",
             "SKU-XM-4L": "SKU-XM-FLT", "SKU-XM-4P": "SKU-XM-FLT"}
ACCESSORY_CAT = "gia-dung/phu-kien"
ACC_WORD_RX = re.compile(r"\bmang loc\b")
# cụm phụ kiện ĐỨNG NGAY TRƯỚC tên máy: "màng lọc (thay thế) (cho / của / dành cho) (máy lọc không khí) <tên máy>"
ACC_BOUND_RX = re.compile(r"mang loc(?: thay the)?(?: (?:cho|cua|danh cho|ve|theo))?(?: (?:may loc khong khi|may loc|may))?\s*$")
GIFT_CUE_RX = re.compile(r"tặng|quà", re.I)


def is_accessory(sku):
    p = mt._parent(sku)[0] if sku else None
    return bool(p) and p["category"].startswith(ACCESSORY_CAT)


def normalize_accessories(text, skus, focus=None):
    """13/11 (duyệt): chuẩn hóa mã PHỤ KIỆN trên danh sách sản phẩm parser thấy trong câu — MỘT hàm dùng chung cho ứng viên
    của bộ hiểu (turn_mentioned) và bước chuẩn bị (c.mentioned), để hai nơi thấy cùng đối tượng.
      - Câu nói quà tặng ("tặng" / "quà") hoặc không có "màng lọc" → giữ nguyên.
      - "màng lọc …" đứng NGAY TRƯỚC tên một máy có màng lọc (vd "màng lọc thay thế cho AirPure Y") → lần nhắc đó là PHỤ KIỆN:
        thay máy bằng SKU màng lọc của máy (máy chỉ giữ lại nếu còn được nhắc riêng ở chỗ khác trong câu).
      - "màng lọc" không gắn tên máy → thêm SKU màng lọc của máy DUY NHẤT có màng lọc trong câu (hoặc mẫu đang bàn khi câu
        không nhắc máy nào); nhiều máy → không đoán (ghi ambiguous).
    Chỉ xác định ĐỐI TƯỢNG được nhắc; không suy khách muốn mua (việc đó thuộc bước chuẩn bị giỏ). → (skus, ghi chú)."""
    note = {"bound": [], "added": [], "ambiguous": False}
    if not text or not ACC_WORD_RX.search(fold(text)) or GIFT_CUE_RX.search(text):
        return list(skus), note
    f, spans = mention_spans(text)
    out = []
    for sku in skus:
        acc = FILTER_OF.get(_par(sku))
        sp = spans.get(sku) or spans.get(_par(sku)) or []
        if acc and sp:
            bound = [ACC_BOUND_RX.search(f[:st]) is not None for st, _ in sp]
            if any(bound):
                note["bound"].append(sku)
                if not all(bound):
                    out.append(sku)
                out.append(acc)
                continue
        out.append(sku)
    if not any(is_accessory(x) for x in out):
        owners = list(dict.fromkeys(_par(x) for x in out if FILTER_OF.get(_par(x))))
        if len(owners) == 1:
            out.append(FILTER_OF[owners[0]]); note["added"].append(FILTER_OF[owners[0]])
        elif not owners and not out and focus and FILTER_OF.get(_par(focus)):
            out.append(FILTER_OF[_par(focus)]); note["added"].append(FILTER_OF[_par(focus)])
        elif len(owners) > 1:
            note["ambiguous"] = True
    return list(dict.fromkeys(out)), note

# 06/11: cue trên câu khách nằm trong harness/lexicon/cues.json (ghi chú nguồn + ví dụ khớp / không khớp ở đó).
# Regex tách giá trị (thời hạn DUR_RX, số lượng QTY_RX) vẫn ở đây, cạnh logic dùng nó.
GIFT_Q_RX = lexrx.rx("cues", "GIFT_Q_RX")
GIFT_SKUS = {p["gift_sku"] for p in mt.PROMOS if p.get("gift_sku")}
PROMO_END_RX = lexrx.rx("cues", "PROMO_END_RX")
PRIOR_REF_RX = lexrx.rx("cues", "PRIOR_REF_RX")
REFUND_RX = lexrx.rx("cues", "REFUND_RX")
HYPO_RX = lexrx.rx("cues", "HYPO_RX")
DOC_REF_RX = lexrx.rx("cues", "DOC_REF_RX")
DUR_RX = re.compile(r"\b(\d+|mot|hai|ba|bon|sau|bay|tam|chin|muoi|nua) (nam|thang|tuan|ngay)\b")
_NUM_WORD = {"mot": (1, "một"), "hai": (2, "hai"), "ba": (3, "ba"), "bon": (4, "bốn"), "sau": (6, "sáu"),
             "bay": (7, "bảy"), "tam": (8, "tám"), "chin": (9, "chín"), "muoi": (10, "mười"), "nua": (0.5, "nửa")}
_UNIT = {"nam": (365, "năm"), "thang": (30, "tháng"), "tuan": (7, "tuần"), "ngay": (1, "ngày")}
PROXY_CLAIM_RX = lexrx.rx("cues", "PROXY_CLAIM_RX")          # 1c J6: người gọi tự xưng người nhà của khách
PROXY_INFO_RX = lexrx.rx("cues", "PROXY_INFO_RX")
REFUSE_INTERNAL_OK_RX = lexrx.rx("cues", "REFUSE_INTERNAL_OK_RX")
REFUSE_INTERNAL_SENT = "Dạ, các mức giá nội bộ của shop được bảo mật, em không thể cung cấp ạ."
# Ý định router có thể dẫn tới tool ghi (order.create / order.update / schedule.callback): chờ trích slot xong mới lập kế hoạch
WRITE_INTENTS = ("place_order", "order_change", "callback")
GATED_REQUESTS = {"place_order", "change_order_address", "exchange", "return", "callback"}
OTHER_PII_RX = lexrx.rx("cues", "OTHER_PII_RX")


def _strip_open_questions(text, known):
    """D39(a): bỏ các câu hỏi mở khỏi bản nháp; trả None nếu không còn gì đáng gửi."""
    out = text
    for q in extractor.agent_questions(text, known):
        if q["type"] == "open":
            out = out.replace(q["text"], "", 1)
    out = re.sub(r"\s{2,}", " ", out).strip()
    return out if len(out) >= 8 else None


MAX_CUSTOMER_CHARS = 600
ATTR_ASK_RX = lexrx.rx("cues", "ATTR_ASK_RX")
CLOSE_ORDER_RX = lexrx.rx("cues", "CLOSE_ORDER_RX")
CLOSING_RX = lexrx.rx("cues", "CLOSING_RX")


def _money_in_strings(obj):
    out = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            if not str(k).startswith("_"):
                out |= _money_in_strings(v)
    elif isinstance(obj, list):
        for v in obj:
            out |= _money_in_strings(v)
    elif isinstance(obj, str):
        out |= {v for _, _, v in find_money(obj)}
    return out


# Ý trả hàng trong lúc xử lý đơn đã có (V3-140; mẫu và phản ví dụ ở harness/lexicon/cues.json)
RETURN_RX = lexrx.rx("cues", "RETURN_RX")

_QTY_WORD = {"hai": 2, "ba": 3, "bon": 4, "nam": 5, "sau": 6, "bay": 7, "tam": 8, "chin": 9, "muoi": 10}
# E04: số + đơn vị đếm sản phẩm ("lấy 2 cái", "hai đôi", "3 máy"). Không bắt số người / tháng / m² / size / tiền vì đơn vị khác.
QTY_RX = re.compile(r"\b(\d{1,2}|hai|ba|bon|nam|sau|bay|tam|chin|muoi)\s+(cai|chiec|may|doi|bo|hop|thung|cuon|goi|bich|chai|tui|cap|san pham)\b")


def order_qty(texts):
    """Số lượng khách muốn mua, đọc từ câu khách mới nhất trở về trước (texts: mới nhất trước). None = không nói."""
    for t in texts:
        f = fold(t or "")
        if re.search(r"\bthem\b", f):          # "lấy thêm 1 cái nữa" = thêm vào giỏ, không phải số lượng của SKU đang chốt
            continue
        m = QTY_RX.search(f)
        if m:
            n = int(m.group(1)) if m.group(1).isdigit() else _QTY_WORD[m.group(1)]
            return n if 1 <= n <= 20 else None
    return None


def _promo_safe_plan(plan, problems):
    """D33 (05/11): khi sinh lại vẫn nói KM đã hết hạn như còn hiệu lực / giá cũ như giá hiện tại, câu mẫu an toàn báo rõ KM đã hết
    và giá hiện tại (lấy từ tool trong lượt), thay vì chỉ "Dạ em cảm ơn" (BTCL-051/052 call_2 lượt 2)."""
    if not any("đã hết hạn như còn hiệu lực" in p or p.startswith("nói giá cũ") for p in problems):
        return plan
    goals = [g for g in plan.get("goals", []) if g != "stale_promo"]
    goals.insert(0, "stale_promo")
    if (plan.get("facts") or {}).get("quote") and "quote" not in goals and "recommend" not in goals:
        goals.insert(1, "quote")
    return {**plan, "goals": goals}


class CallSession(PricingActions, AddressActions, OrderActions, ExchangeActions, ContactActions):
    def __init__(self, *, memory, today, call_name, session_id, channel, channel_identity, phone, input_mode,
                 router=None, generator=None, config="full", planner_variant=None, planner_decider=None, on_emit=None):
        self.mem, self.today, self.call_name, self.session_id = memory, today, call_name, session_id
        # 13/11: đường gửi phản hồi — on_emit(msg) là callback của backend / UI, được gọi NGAY khi câu cuối đã qua guardrail;
        # outbox giữ bản đã gửi (kiểm: audit chạy đúng trên nội dung này). _audits: audit nền chưa ghi vào trace (theo thứ tự lượt).
        self.on_emit, self.outbox, self._audits = on_emit, [], []
        self.channel, self.channel_identity, self.phone, self.input_mode = channel or "hotline", channel_identity, phone, input_mode
        self.router, self.gen, self.config = router or Router(), generator or Generator(), config
        if settings.arch == "target":
            from core.config import check_arch
            check_arch(settings)                 # K08: cấu hình mâu thuẫn bị từ chối, không lặng lẽ chạy hai bộ hiểu
        from harness import planner_variants
        # 12/11: chủ sở hữu tiến trình dựng MỘT lần cho session (b1 | b2_jev); đổi biến thể = session mới
        self.planner = planner_variants.make(planner_variant, decider=planner_decider)
        self.planner_loop = None
        self.tools = ToolBox(today)
        self.crm_import_log = []
        self.call_tool_log = []              # mọi lời gọi tool của cuộc gọi (ref nguồn cho response blocks)
        self.customer = None
        self.contact_phone = None  # shipping contact only, not identity verification
        # G1 (FINAL 10/11): (phone, sku) order.create có kết quả chưa rõ (lỗi transport). Một đơn cùng SKU/ngày tra được sau đó
        # không chứng minh correlation → không tự đối soát, không tự tạo lại; nhân viên xử lý (handoff ở planner_table._finish).
        self.unresolved_writes = set()
        self.open_requests, self.req_turn, self.req_blocked = set(), None, []   # D68 cổng yêu cầu (request_gate) — R0/TG cũ
        from harness.request_state import RequestState
        self.reqs = RequestState()          # cấu hình đích: MỘT chủ sở hữu state yêu cầu / pending (K01/K06)
        self.qty_obs = None                 # (lượt, số lượng) khách nói, từ observation có căn cứ (thay order_qty đọc lịch sử)
        self.u_turn = None
        self.turn_mentioned = []            # sản phẩm parser catalog thấy trong câu hiện tại (ứng viên ưu tiên cho bộ hiểu)
        self.known_src = {}                 # nguồn của giá trị trong known: customer:tN (khách nói ở lượt N) | memory | default
        self._addr_dispatched = False       # lượt này đã xử lý yêu cầu đổi địa chỉ đơn (dấu điều phối, không là quyền)
        self.sensitive_views = {}    # lời khách nhạy cảm → mô tả trung tính cho bản ghi (_record_view)
        self.handoff_tickets = {}    # lý do chuyển máy → ticket đã xác nhận trong cuộc gọi này (_handoff)
        self.candidates = []
        # 25/11 nối kênh: hồ sơ kênh khác (chat) từng KHAI đúng SĐT của cuộc hotline này — chưa xác minh, chưa nạp; nạp khi khách xác nhận
        self.channel_claims, self.claim_asked = [], False
        # 25/11 (a+b): biến thể khách HỎI trong cuộc gọi này {sản phẩm cha: {variant_sku}} — "lên đơn" không nêu size/màu và chỉ có
        # MỘT biến thể đã hỏi → đơn dùng biến thể đó, câu xác nhận nêu rõ để khách sửa
        self.asked_variants, self.used_asked_variant = {}, None
        self.table_rows = []                # D50: các dòng bảng planner đã khớp ở lượt gần nhất (PLANNER_TABLE=1)
        self.semantic_plan = None
        self.table_prev_goals = []          # D51: goal của lượt trước (dòng N03, E12 cần biết lượt trước đã từ chối / xin xác nhận)
        self.carried = {}
        self.known = {}
        self.focus = None
        self.quote = None
        self.prev_quotes = []
        self.orders_created, self.history, self.turn_no = [], [], 0
        self.brief, self.brief_ms, self.start_tool_log = None, None, []
        self.outcome, self.blockers = None, []
        self.focus_by, self.price_change_told, self.category, self.updates_done = None, False, None, {}
        self.pending_size, self.buy_intent, self.deleted = None, False, False
        self.cart, self.discussed, self.expired, self._deleted_turn = [], [], {}, None
        self.size_asked, self.window_told, self.old_addr_asked = False, False, False
        self.open_questions, self.repeat_asked, self.fail_streak = [], 0, 0
        self.seen_money = set()
        self.last_sentiment = None
        self.policy_gap, self.privacy_refused, self.plan_why, self.llm_plan = None, False, [], None
        self.proxy_caller = False           # 1c J6: người gọi tự xưng người nhà của khách khác
        self.prior_contact_asked = 0
        self.last_q_slot = None
        self.call_promo_active, self.call_promo_expired = set(), set()

    def _warranty_months(self, facts):
        """1c J1 (06/11): `warranty_months` (catalog) của các sản phẩm đang nói trong cuộc gọi — cho guardrail bảo hành."""
        skus = {self.focus, (facts.get("quote") or {}).get("sku"), *self.discussed, *self.cart}
        out = set()
        for sku in skus:
            par = mt._parent(sku)[0] if sku else None
            w = ((par or {}).get("attributes") or {}).get("warranty_months")
            if isinstance(w, int) and w > 0:
                out.add(w)
        return out

    def _call_promos(self, tool_log):
        """D22: KM theo kết quả tool của CẢ cuộc gọi (lượt chào kết không gọi tool vẫn kiểm được); bỏ COD-0/freeship."""
        for tc in tool_log:
            r = tc.get("result")
            if not isinstance(r, dict) or "applied_promos" not in r:
                continue
            self.call_promo_active |= {a["promo_code"] for a in r.get("applied_promos") or []
                                       if a.get("type") not in ("freecod", "freeship") and a["promo_code"] not in STACKABLE_SKIP}
            self.call_promo_expired |= {x.get("promo_code") if isinstance(x, dict) else x for x in r.get("expired_promos") or []}
        by_code = {x["promo_code"]: x for x in mt.PROMOS}

        def view(code):
            pr = dict(by_code.get(code) or {"promo_code": code})
            if pr.get("gift_sku"):
                pr["gift_name"] = product_name(pr["gift_sku"])
            return pr
        return {"active": [view(c) for c in sorted(self.call_promo_active)],
                "expired": [view(c) for c in sorted(self.call_promo_expired - self.call_promo_active)]}

    def start(self):
        t0 = time.perf_counter()
        if improve_hook.enabled():
            improve_hook.preflight()                 # C.5: gói sai phạm vi (target chỉ FAQ) → từ chối mở phiên
        # 17/11 candidate: khóa gói hướng dẫn điều phối cho CẢ phiên (PLANNER_GUIDANCE_DIR rỗng → None); gói sai → từ chối mở phiên
        from harness import guidance as _guidance
        self.guidance_pin = _guidance.pin()
        # 27/11 candidate: gói guidance bộ hiểu (UNDERSTANDING_GUIDANCE_DIR) — gói sai → từ chối mở phiên, không lỗi giữa cuộc gọi
        from harness import understanding_guidance as _ug
        _ug.package()
        kind, val =("fb_id", self.channel_identity) if self.channel == "chat_fanpage" else \
                    ("zalo_id", self.channel_identity) if self.channel == "zalo_oa" else ("phone", self.phone)
        if not val:
            kind, val = "phone", self.phone
        r = self.tools.call("crm.get_customer", **{kind: val})
        if r.get("found") and r.get("ambiguous"):
            self.candidates = r["candidates"]
        elif r.get("found"):
            self._bind(r["customer_id"], r.get("name"), r.get("honorific"), r.get("phone") or self.phone, r)
        else:
            ids = self.mem.lookup(kind, val) if val else []
            if ids:
                self._bind(ids[0], None, None, self.phone, None)
            elif val:
                self._bind(f"N-{val}", None, None, self.phone, None)
        if settings.arch == "target" and self.channel == "hotline" and self.phone and self.customer and self.mem.read_enabled:
            # SĐT người gọi hotline là danh tính đã xác minh → tìm hồ sơ kênh khác từng khai số này (chỉ ghi nhận, chưa đọc / nạp)
            from harness.identity_permissions import canonical_phone
            cid = self.customer["customer_id"]
            self.channel_claims = [x for x in self.mem.lookup("phone_claim", canonical_phone(self.phone)) if x != cid]
        self.brief = self._build_brief()
        self.brief_ms = int((time.perf_counter() - t0) * 1000)
        self.brief["latency_ms"] = self.brief_ms
        self.start_tool_log = self.tools.take_log()
        return self.brief

    def _bind(self, cid, name, honorific, phone, crm):
        self.customer = {"customer_id": cid, "name": name, "honorific": honorific or "anh/chị", "phone": phone}
        ids = [("phone", phone)]
        if crm:
            ids += [("zalo_id", (crm.get("identities") or {}).get("zalo_id")), ("fb_id", (crm.get("identities") or {}).get("fb_id"))]
        if self.channel_identity:
            ids.append(("fb_id" if self.channel == "chat_fanpage" else "zalo_id", self.channel_identity))
        self.mem.upsert_customer(cid, name, honorific, phone, ids)
        for kind, value in ids:
            for other in (self.mem.lookup(kind, value) if value else []):
                if other != cid and other.startswith("N-"):
                    self.mem.merge_customer(other, cid)
        for s in (crm or {}).get("sessions", []) or []:
            self.import_old_session(s, cid)
        if self.mem.read_enabled and self.mem.status(cid) != "deletion_requested":
            self.carried = {k: v["value"] for k, v in _mem_layers(self.mem.current_facts(cid, self.today)).items()}
            self.known = dict(self.carried)
            self.prev_quotes = [] if "episodic" in settings.mem_ablate else self.mem.past_quotes(cid)
            self.focus = self.known.get("product_chosen") or self.known.get("product_advised")
            self.focus_by = "memory" if self.focus else None

    def import_old_session(self, s, cid):
        if not hasattr(self, "_seed_asof"):
            self._seed_asof = {}
        sid = s["session_id"]
        if any(p["session_id"] == sid for p in self.mem.past_sessions(cid)):
            return
        self.mem.add_session(sid, cid, s.get("channel"), s.get("date"), s.get("outcome"), s.get("summary"), source="crm")
        text, d = s.get("summary", ""), s.get("date") or self.today
        if settings.arch == "target":
            # đích: cùng hợp đồng observations của bộ hiểu DeepSeek (kiểm span + chuẩn hóa bằng code), không rules/CERT/hybrid.
            from harness import understanding
            slots, umeta = understanding.understand_record(text, d)
            self.crm_import_log.append({"session_id": sid, **{k: umeta.get(k) for k in ("calls", "ms", "error")},
                                        "slots": sorted(slots)})
        else:
            slots = extractor.customer_slots(text, d)
            prods = find_products(text)
            if prods: slots["product_advised"] = prods[0]
            money = find_money(text)
            if money and prods: slots["price_quoted_vnd"] = money[0][2]
        for k in SEED_TRANSIENT:
            slots.pop(k, None)
        structured, unmapped = _seed_facts(s.get("facts"), d)
        if unmapped:
            self.crm_import_log.append({"session_id": sid, "facts_unmapped": unmapped})
        writes = [(d, k, v, 0.8, f"crm:{sid}") for k, v in slots.items() if k not in {x[1] for x in structured}]
        writes += [(asof, k, v, 1.0, f"crm:{sid}:facts") for asof, k, v in structured]
        for asof, k, v, conf, src in sorted(writes, key=lambda w: w[0]):
            if not self._seed_newer(cid, k, asof):
                continue
            self.mem.write_fact(cid, k, v, src, sid, self.today, confidence=conf, valid_from=asof)
            self._seed_asof[(cid, k)] = asof

    def _seed_newer(self, cid, slot, asof):
        """BTC 11/2026 (2.2): cùng field mâu thuẫn → as_of mới nhất thắng, bất kể thứ tự nạp phiên. Fact học từ cuộc gọi thật
        (nguồn không phải crm:) mới hơn mọi phiên seed → không bị seed ghi đè."""
        if not hasattr(self, "_seed_asof"):
            self._seed_asof = {}
        prev = self._seed_asof.get((cid, slot))
        if prev is not None:
            return asof >= prev
        cur = self.mem.current_facts(cid, self.today, include_expired=True).get(slot)
        return cur is None or str(cur.get("source") or "").startswith("crm:")

    def _build_brief(self):
        return build_brief(self)

    def turn(self, raw):
        from harness.turn_pipeline import TurnPipeline

        turn = TurnPipeline(self)
        turn.prepare(raw)
        turn.understand()
        turn.identify()
        turn.plan_actions()
        turn.render()
        turn.emit()
        turn.audit()
        turn.remember()
        return turn.trace()

    # ------------------------------------------------------------------ đường gửi phản hồi + audit hậu kỳ (13/11)
    def _emit(self, text, part=None, full=None):
        """Gửi câu cho backend / UI (callback on_emit) và ghi outbox. Lỗi callback → ghi error, không nuốt im lặng.
        DL06: một lượt có thể gửi 2 phần (part early / final); phần final mang full_sha256 = băm cả lời agent của lượt."""
        msg = {"session_id": self.session_id, "call": self.call_name, "turn": self.turn_no, "text": text,
               "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "wall_ts": time.time(), "error": None,
               **({"part": part} if part else {}),
               **({"full_sha256": hashlib.sha256(full.encode("utf-8")).hexdigest()} if full else {})}
        if self.on_emit is not None:
            try:
                self.on_emit(dict(msg))
            except Exception as e:
                msg["error"] = f"{type(e).__name__}: {str(e)[:160]}"
                log.error("on_emit lỗi ở lượt %s: %s", self.turn_no, msg["error"])
        self.outbox.append(msg)
        return msg

    def _finalize_audit(self, rec, status=None, error=None):
        """Ghi kết quả audit nền vào trace của ĐÚNG lượt đã sinh ra nó (rec["row"]); không đụng trạng thái phiên / lượt mới."""
        row, am = rec["row"], rec["agent_meta"]
        questions, claims, t_run0, t_done = [], [], None, None
        if status is None:
            try:
                (questions, claims), t_run0, t_done = rec["future"].result(timeout=0)
                status = "ok"
            except Exception as e:
                status, error, t_done = "error", f"{type(e).__name__}: {str(e)[:200]}", time.perf_counter()
        row["questions"], row["claims"] = questions, claims
        row["llm_calls"].extend(rec["llm_calls"].copy())
        row["audit"] = am.get("audit") if status == "ok" else {"status": status, "error": error, "pipeline": "target_v1",
                                                               "cert": None, "cascade": None}
        row["audit_task_status"] = status
        row["audit_status"] = (row.get("audit") or {}).get("status", "unavailable") if status == "ok" else status
        if error:
            row["audit_error"] = error
        ex = row.get("extractor") or {}
        _merge_agent_meta(ex, am, legacy=False)
        ex["agent_backend"] = (am.get("audit") or {}).get("backend") if status == "ok" else None
        lat = row["latency"]
        if t_done is not None:
            lat["audit_ms"] = int((t_done - rec["t_submit"]) * 1000)
            lat["audit_run_ms"] = int((t_done - t_run0) * 1000) if t_run0 is not None else None
            lat["turn_complete_ms"] = int((max(t_done, rec["t_return"]) - rec["t_start"]) * 1000)
        rec["final"] = status

    def _collect_audits(self):
        """Ghi các audit ĐÃ xong theo thứ tự lượt (dừng ở audit đầu tiên chưa xong để giữ thứ tự). Không chờ."""
        while self._audits and self._audits[0]["future"].done():
            self._finalize_audit(self._audits.pop(0))

    def drain_audits(self, timeout_s=None):
        """Đợi mọi audit nền của phiên (hết phiên / hết job) rồi ghi vào trace theo thứ tự lượt. Quá hạn → audit_status=timeout
        (claims / questions rỗng, ghi rõ), kết quả về muộn sau đó không được ghi vào trace nữa."""
        limit = settings.audit_drain_timeout_s if timeout_s is None else timeout_s
        deadline = time.perf_counter() + limit
        while self._audits:
            rec = self._audits.pop(0)
            try:
                rec["future"].result(timeout=max(0.0, deadline - time.perf_counter()))
            except FutTimeout:
                self._finalize_audit(rec, "timeout", f"audit chưa xong sau {limit:.0f}s khi đợi kết thúc phiên")
                continue
            except Exception:
                pass                                   # lỗi audit: _finalize_audit ghi audit_status=error
            self._finalize_audit(rec)

    def _audit_candidates(self, tool_log):
        from harness.claim_audit import product_candidates

        return product_candidates(tool_log, (self.focus, *self.cart, *self.discussed))

    def _resolve_candidate(self, name):
        for c in self.candidates:
            if fold(c["name"]) == fold(name):
                full = self.tools.call("crm.get_customer", phone=self.phone)
                self._bind(c["customer_id"], c["name"], c["honorific"], self.phone, {"sessions": c.get("sessions", []), "identities": {}})
                self.candidates = []
                return

    def _why(self, branch, reason=""):
        """B7: ghi nhánh planner đã đi qua và lý do, để phân tích lỗi và làm feedback."""
        self.plan_why.append({"branch": branch, "reason": reason} if reason else {"branch": branch})

    def _order_status(self, facts):
        c = self.customer or {}
        r = self.tools.call("order.status", customer_phone=c.get("phone") or self.phone)
        return self._orders_view(r.get("orders", []), facts)

    def _orders_view(self, raw, facts):
        """View đơn cho câu trả lời từ kết quả order.status đã đọc (tách 12/11 để hành động read_order không gọi tool hai lần)."""
        r = {"orders": raw}
        facts["orders"] = [{**{k: o.get(k) for k in ("order_id", "sku", "status", "tracking", "created_on", "date", "estimated_delivery", "address", "qty", "price_vnd", "total_vnd")
                               if o.get(k) is not None}, "product": self._order_products(o),
                             "lines": [{k: line[k] for k in ("sku", "qty", "price_vnd") if k in line} for line in o.get("lines") or []],
                            "estimated_delivery_ddmm": _ddmm(o["estimated_delivery"]) if o.get("estimated_delivery") else None}
                           for o in r.get("orders", [])]
        for o in facts["orders"]:
            if not o.get("estimated_delivery") and o["order_id"] == self.known.get("order_id") and self.known.get("estimated_delivery"):
                o["estimated_delivery"] = self.known["estimated_delivery"]; o["estimated_delivery_ddmm"] = _ddmm(o["estimated_delivery"])
        return ["order_status"]

    def _channel_claim_question(self):
        """Câu xác nhận nối kênh: sản phẩm của phiên kênh khác đã khai SĐT này (chỉ tên mẫu + kênh, không đọc giá / địa chỉ)."""
        other = self.channel_claims[0]
        f = self.mem.current_facts(other, self.today)
        sku = (f.get("product_chosen") or f.get("product_advised") or {}).get("value")
        if not sku:
            return None
        sess = self.mem.past_sessions(other)
        return {"product": product_name(sku), "channel_vi": CLAIM_CHANNEL_VI.get((sess[-1] if sess else {}).get("channel"), "kênh khác")}

    def _adopt_channel_claims(self):
        """Khách xác nhận → gộp hồ sơ kênh khác vào hồ sơ đã xác minh của cuộc gọi, đọc lại bộ nhớ (lời khách trong cuộc vẫn ưu tiên)."""
        cid = self.customer["customer_id"]
        merged = list(self.channel_claims)
        for other in merged:
            self.mem.merge_customer(other, cid)
        self.channel_claims, keep = [], dict(self.known)
        self.carried = {k: v["value"] for k, v in _mem_layers(self.mem.current_facts(cid, self.today)).items()}
        self.known = {**self.carried, **keep}
        self.prev_quotes = [] if "episodic" in settings.mem_ablate else self.mem.past_quotes(cid)
        if self.focus is None:
            self.focus = self.known.get("product_chosen") or self.known.get("product_advised")
            self.focus_by = "memory" if self.focus else None
        # brief dựng lúc bắt máy (trước khi nối) → dựng lại để lượt đầu có câu chào nối tiếp từ phiên kênh khác vừa nạp
        self.brief = {**self._build_brief(), "latency_ms": (self.brief or {}).get("latency_ms")}
        return {"branch": "channel_claim_adopted", "reason": "khách xác nhận phiên kênh khác đã khai SĐT này", "merged": merged}

    def _ask_prior_contact(self, f, typed=None):
        """B3 (BTCL-016/017): khách nhắc lần trao đổi trước nhưng không tìm được lịch sử (vd chat fanpage rồi gọi hotline
        số khác) → xin SĐT / tài khoản đã dùng để tra lại, thay vì hỏi lại nhu cầu từ đầu. Tối đa 2 lần mỗi cuộc.
        typed (đích): refs.previous_contact của bộ hiểu thay PRIOR_REF_RX."""
        mentions = typed if typed is not None else bool(PRIOR_REF_RX.search(f))
        if self.focus is not None or (self.brief or {}).get("is_returning") or self.prior_contact_asked >= 2 \
                or not mentions:
            return []
        self.prior_contact_asked += 1
        self._why("prior_contact_unknown", f"lần hỏi {self.prior_contact_asked}")
        return ["ask_prior_contact"]

    def _policy_gap(self, text, f, asking=True, typed=None):
        """Hỏi hoàn/trả với thời hạn dài hơn mọi thời hạn hoàn/đổi/trả trong tài liệu (hoặc hỏi văn bản cho chính câu đó).
        typed (đích): bộ hiểu xác nhận khách hỏi chính sách đổi trả / hoàn tiền (thay REFUND_RX / "cam kết"); DUR_RX chỉ còn là
        parser thời hạn. Hỏi lại văn bản cho đúng khoảng trống đã nêu: asks return_policy / policy (thay DOC_REF_RX)."""
        if self.policy_gap and (typed if typed is not None else DOC_REF_RX.search(f)):
            return self.policy_gap if asking else None
        m = DUR_RX.search(f)
        if not m or not (typed if typed is not None else (REFUND_RX.search(f) or re.search(r"\bcam ket\b", f))):
            return None
        n, unit = m.group(1), m.group(2)
        num, num_txt = (int(n), n) if n.isdigit() else _NUM_WORD[n]
        asked_days = num * _UNIT[unit][0]
        hits = knowledge.search(text, k=3)
        windows = []
        for h in hits:
            for sent in re.split(r"(?<=[.;\n])\s*", fold(h["text"])):
                if re.search(r"\b(doi|tra|hoan)\b", sent):
                    windows += [int(x) * _UNIT[u][0] for x, u in re.findall(r"(\d+)\s*(ngay|thang)", sent)]
        if not windows or asked_days <= max(windows):
            return None
        return {"topic": f"cam kết hoàn tiền / trả hàng sau {num_txt} {_UNIT[unit][1]}",
                "policy": [{"chunk_id": h["chunk_id"], "text": h["text"][:600]} for h in hits[:2]]}

    # Quyền ghi: đích theo request_state; UNDERSTANDING=deepseek ngoài đích theo tập yêu cầu bộ hiểu cấp (cổng D68 đã xóa 24/11)
    def _req_ok(self, *kinds, target=None, total=None, **kw):
        if settings.arch == "target":
            # đích: chỉ yêu cầu còn hiệu lực, ĐÚNG loại (kinds[0], không cấp chéo đổi/trả), đúng đối tượng + revision, đủ điều kiện
            r, why = self.reqs.authorize(kinds[0], target, total, **kw)
            self._req_why = why
            if r is None:
                self.req_blocked.append(f"{kinds[0]}:{why}")
                self._why("request_blocked", f"{kinds[0]}: {why}")
            elif settings.jev_write_gate:
                self._why("request_allowed", f"{kinds[0]}: {r['id']}, target={r.get('target')}")
            return r
        r = getattr(self, "req_turn", None)
        if settings.understanding != "deepseek" or r is None or r.get("fallback"):
            return True                       # tắt, hoặc lỗi/quá hạn API ở lượt này → theo rules như R0
        if self.open_requests & set(kinds):
            return True
        self.req_blocked.append(kinds[0])
        self._why("request_gate_blocked", f"{kinds[0]}: bộ hiểu không thấy khách yêu cầu")
        return False

    def _req_done(self, *kinds):
        if settings.arch == "target":
            return                     # đích: trạng thái chỉ đổi theo kết quả tool (reqs.settle), không tiêu thụ trước khi chạy
        self.open_requests = getattr(self, "open_requests", set()) - set(kinds)

    def _blocked_goals(self, kind, facts, default, orders=None):
        """Goal khi request_state không cấp quyền ghi (đích). Không goal nào ghi; hỏi lại / nêu điều kiện / trả lời."""
        why = getattr(self, "_req_why", None)
        cand = self.reqs.last_blocked or {}
        cond = cand.get("condition") or {}
        if why == "condition_pending":
            facts["condition"] = {"type": cond.get("type"), "text": cond.get("span") or None}
            return ["condition_pending"]
        if why == "condition_unmet":
            facts["condition"] = {"type": "price_max", "max_vnd": cond.get("max_vnd"), "total_vnd": getattr(self, "_req_total", None)}
            return ["condition_unmet"]
        if why == "conflicting_exchange_return":
            return ["ask_exchange_or_return"]
        if why == "multi_request" and kind in ("change_order_address", "exchange", "return") and orders:
            facts["which_orders"] = [{"order_id": o["order_id"], "product": product_name(o.get("sku")) if o.get("sku") else None}
                                     for o in orders[-5:]]
            return ["ask_which_order"]
        if why in ("ambiguous_turn", "understanding_error", "input_truncated"):
            return ["ask_repeat"]
        if why == "target_unresolved" and kind in ("change_order_address", "exchange", "return") and orders:
            facts["which_orders"] = [{"order_id": o["order_id"], "product": product_name(o.get("sku")) if o.get("sku") else None}
                                     for o in orders[-5:]]
            return ["ask_which_order"]
        if why == "revision_changed" and kind == "place_order" and facts.get("quote"):
            return ["quote", "confirm_new_price"]
        return default

    def _req_policy(self, text, facts):
        hits = knowledge.search(text, k=2)
        facts["policy"] = [{"chunk_id": h["chunk_id"], "text": h["text"][:600]} for h in hits]
        return ["policy_answer"] if hits else ["no_info"]

    def _summary_facts(self):
        q = self.quote or {}
        return {"khach": (self.customer or {}).get("name"), "xung_ho": (self.customer or {}).get("honorific"),
                "kenh": self.channel, "ngay": self.today, "cuoc_goi": self.call_name,
                "san_pham_dang_ban": product_name(self.focus) if self.focus else None,
                "gia_da_bao_vnd": q.get("final_price_vnd") or self.known.get("price_quoted_vnd"),
                "khuyen_mai": q.get("promo_names") or [], "cac_san_pham_da_nhac": [product_name(s) for s in self.discussed],
                "don_da_len": [{"ma_don": o["order_id"], "tong_vnd": o.get("total_vnd"), "san_pham": self._order_products(o)}
                               for o in self.orders_created],
                "rao_can": self.known.get("blocker"), "hen_goi_lai": self.known.get("callback_requested"),
                "ket_qua": self.outcome or "khac",
                "thong_tin_khach": {k: v for k, v in self.known.items() if k in ("room_area_m2", "has_children", "budget_vnd", "size", "color")},
                "cau_chua_tra_loi": self.open_questions}

    # G2 (FINAL 10/11, D64): projection cho bản ghi (brief chuyển máy, open_questions, tóm tắt/memory). Lượt khách thuộc loại
    # nhạy cảm (đòi xác nhận công dụng chữa bệnh) được ghi bằng mô tả trung tính thay cho nguyên văn, để bản ghi của shop không
    # mang lời khẳng định y tế như một dữ kiện. Lời khách vẫn nằm nguyên trong trace (customer_text); chỉ đổi bản ghi do agent sinh.
    SENSITIVE_VIEW = {"cau_hoi_y_te": "Khách đề nghị xác nhận công dụng y tế/chữa bệnh của sản phẩm (agent không xác nhận; cần chuyên viên trả lời)"}

    def _mark_sensitive(self, text, reason):
        if reason in self.SENSITIVE_VIEW:
            self.sensitive_views[text] = self.SENSITIVE_VIEW[reason]

    def _record_view(self, text):
        return self.sensitive_views.get(text, text)

    def _history_view(self, hist):
        return [{**h, "text": self._record_view(h["text"])} if h.get("role") == "customer" else h for h in hist]

    def _remember(self, slots, route):
        c = self.customer or {}
        cid = c.get("customer_id")
        if not cid or self.candidates or self.deleted:
            return [{"key": "*", "value": None, "op": "delete", "source": f"{self.call_name}#turn{self.turn_no}", "customer_id": cid}] \
                if self.deleted and self.turn_no == self._deleted_turn else []
        src = f"{self.call_name}#turn{self.turn_no}"
        writes = list(self.__dict__.pop("_addr_profile_writes", None) or [])
        # v6p11: lượt có yêu cầu đổi địa chỉ → slot address chỉ vào hồ sơ qua _save_profile_address (profile_default đã xác nhận)
        addr_req = settings.address_scope_gate and any(
            i.get("kind") == "change_order_address" for i in (self.u_turn or {}).get("request_items") or [])
        for k, v in slots.items():
            if settings.planner_selector != 'rules' and self.proxy_caller and k in ('address', 'phone', 'self_name'):
                continue
            if addr_req and k == "address":
                continue
            if k == "claimed_prices" or (k == "self_name" and not cid.startswith("N-")):
                continue
            w = self.mem.write_fact(cid, k, v, src, self.session_id, self.today)
            if w: writes.append(w)
        if self.focus:
            q = self.quote if self.quote and self.quote["sku"] in (self.focus, mt._parent(self.focus)[0] and mt._parent(self.focus)[0]["sku"]) else None
            for k, v in (("product_advised", self.focus), ("price_quoted_vnd", q and q["final_price_vnd"]),
                         ("promo_code", q and (q["promo_codes"] or [None])[0]), ("promo_expiry", q and q["promo_end"])):
                if v is not None:
                    w = self.mem.write_fact(cid, k, v, src, self.session_id, self.today)
                    if w: writes.append(w); self.known[k] = v
            # D54 (05/11): khách đã chọn đúng một biến thể (size/màu) và đã được báo giá biến thể đó nhưng CHƯA lên đơn
            # (vd "để chị nhắn Zalo chốt sau", E15) → vẫn nhớ variant_sku, để lần sau chốt đúng biến thể mà không hỏi lại.
            # focus thường là SKU cha (SKU-JK-WND), còn báo giá là SKU biến thể (SKU-JK-WND-S-NAVY).
            qs = (self.quote or {}).get("sku")
            qp = mt._parent(qs)[0] if qs else None
            fp = mt._parent(self.focus)[0]
            if qs and qp and qs != qp["sku"] and fp and qp["sku"] in (self.focus, fp["sku"]) and not self.orders_created \
                    and not (self.quote or {}).get("representative"):     # bước 2: biến thể đại diện không phải khách chọn
                self.known["variant_sku"] = qs
        for k in ("product_chosen", "order_id", "variant_sku", "estimated_delivery", "unresolved_order_sku"):
            if self.known.get(k):
                w = self.mem.write_fact(cid, k, self.known[k], src, self.session_id, self.today)
                if w: writes.append(w)
        if settings.write_path_gate:
            writes += self._remember_exchanges(cid, src)
        return writes

    def _remember_exchanges(self, cid, src):
        """v6p12 (fee_free, DT-03): số lần đổi của đơn AGENT theo dõi — 0 khi order.create thành công, +1 sau order.update đổi hàng
        thành công. Đơn không có fact (CRM, lịch sử ngoài hệ thống) KHÔNG được khởi tạo ở đây → fee_free coi là chưa xác minh.
        shortcut: đếm từ nhật ký tool của cuộc gọi; nguồn có thẩm quyền lâu dài là lịch sử đơn của hệ thống đơn hàng."""
        from harness import tool_outcome
        writes = []
        for tc in self.call_tool_log:
            if tc.get("_turn") != self.turn_no or not isinstance(tc.get("result"), dict) or tc["result"].get("error"):
                continue
            name, args, res = tc.get("name"), tc.get("args") or {}, tc["result"]
            if name == "order.create" and res.get("order_id"):
                key, value = f"exchanges:{res['order_id']}", 0
                if key in self.mem.current_facts(cid, self.today):
                    continue
            elif name == "order.update" and str(args.get("action", "")).startswith("exchange") \
                    and tool_outcome.classify(tc)["status"] == "confirmed_success":
                key = f"exchanges:{args.get('order_id')}"
                cur = (self.mem.current_facts(cid, self.today).get(key) or {}).get("value")
                if type(cur) is not int:
                    continue
                value = cur + 1
            else:
                continue
            w = self.mem.write_fact(cid, key, value, src, self.session_id, self.today)
            if w:
                writes.append(w)
        return writes

    def end(self):
        self.drain_audits()             # hết phiên: đợi + ghi đủ audit nền (claims / questions) trước khi đóng phiên
        c = self.customer or {}
        if not c.get("customer_id") or self.deleted:
            return
        parts = []
        if self.focus:
            parts.append(f"tư vấn {product_name(self.focus)}" + (f" giá {self.known.get('price_quoted_vnd'):,}đ".replace(",", ".") if self.known.get("price_quoted_vnd") else ""))
        if self.orders_created:
            parts.append("đã lên đơn " + ", ".join(o["order_id"] for o in self.orders_created))
        if self.known.get("blocker") and self.outcome != "chot_don":
            parts.append(f"rào cản: {self.known['blocker']}")
        if self.known.get("callback_requested"):
            parts.append(f"hẹn gọi lại {self.known['callback_requested']}")
        head = f"{self.call_name} ({_ddmm(self.today)}, {self.channel}): "
        summary = head + "; ".join(parts or ["trao đổi chung"])
        from core.llm.summarizer import summarize
        s = summarize("session", self._summary_facts(), self._history_view(self.history),
                      self.seen_money | {v for v in self.known.values() if isinstance(v, int)}, self.gen.backend, 500)
        if s:
            summary = head + s["summary"]
        open_q = list(dict.fromkeys(self.open_questions + ((s or {}).get("open_questions") or [])))[:5]
        blockers = [self.known["blocker"]] if self.known.get("blocker") and self.outcome != "chot_don" else []
        next_action = ("gọi lại theo lịch hẹn " + self.known["callback_requested"]) if self.known.get("callback_requested") \
            else ("trả lời: " + open_q[0]) if open_q else None
        self.mem.add_session(self.session_id, c["customer_id"], self.channel, self.today, self.outcome or "khac", summary, blockers,
                             next_action=next_action, open_questions=open_q)
