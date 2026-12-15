"""Dispatch B2 actions and record tool evidence for the current turn."""
import time

from core.config import settings
from harness import planner_table as T
from harness.request_state import ACTIVE, _parent
from harness.order_conditions import _ref_of, evaluate_condition, order_qty_for
from harness.planning.catalog import (
    ASKED_IN_QUOTE, ASK_HANDLERS, ASK_OUTCOMES, ATTR_LABELS, ATTR_TERM_KEYS, COMMON_RESPONSE_GOALS,
    DEFER_REASONS, OP_ACTION_VI, ORDER_GOAL_DONE, ORDER_OP_KINDS, PRICE_ASKS, PRODUCT_ASKS,
    REASON_CODES, RESPONDED, SCOPE, TOPIC_EVIDENCE,
)
from harness.planning.changes import UNCLEAR_ADDRESS_WHY, amend_view, unclear_continuation_address
from harness.planning.clarification import (
    PRODUCT_TARGET_KINDS, _clarify, _finish, ambiguous_hold_goals, ambiguous_order_hold,
    ambiguous_product_hold, history_products,
)
from harness.planning.consultation import (
    CATEGORY_LABEL, _answer_ask, _budget_turn, _report_cart, ask_object, ask_which_attribute,
    customer_product, outside_question_scope, question_scope,
)
from harness.planning.cost import step_cost
from harness.planning.execution import (
    _commit_order_op, _commit_place_order, _commit_request, _complete_address, _complete_payment,
)
from harness.planning.gates import (
    OPENING_FOCUS_STOPS, apply_opening_focus, apply_order_gate, reconcile_price_context,
)
from harness.planning.readiness import (
    CONDITION_UNMET, EVIDENCE_PREFIX, FORBIDDEN, MISSING_INFO, TERMINAL_ORDER_STATUS,
    _exchange_variant, _order_for, _order_op_check, _place_order_check, condition_reply, readiness,
)
from harness.planning.reads import (
    _check_window, _clarify_field, _read_condition, _read_order, _read_policy, _read_quote,
    _read_stock, _variant, _variant_withhold, resume_pending_clarify,
)


__all__ = (
    "ACTIONS", "ASKED_IN_QUOTE", "ASK_HANDLERS", "ASK_OUTCOMES", "ATTR_LABELS", "ATTR_TERM_KEYS",
    "CATEGORY_LABEL", "COMMON_RESPONSE_GOALS", "CONDITION_UNMET", "DEFER_REASONS",
    "EVIDENCE_PREFIX", "FORBIDDEN", "MISSING_INFO", "OPENING_FOCUS_STOPS", "OP_ACTION_VI",
    "ORDER_GOAL_DONE", "ORDER_OP_KINDS", "PRICE_ASKS", "PRODUCT_ASKS", "PRODUCT_TARGET_KINDS",
    "REASON_CODES", "RESPONDED", "SCOPE", "TERMINAL_ORDER_STATUS", "TOPIC_EVIDENCE", "Turn",
    "UNCLEAR_ADDRESS_WHY", "_commit_order_op", "_commit_place_order", "_complete_address",
    "_complete_payment", "_exchange_variant", "_order_for", "_order_op_check", "_place_order_check",
    "_variant", "_variant_withhold", "ambiguous_hold_goals", "ambiguous_order_hold",
    "ambiguous_product_hold", "amend_view", "apply_opening_focus", "apply_order_gate", "ask_object",
    "ask_which_attribute", "condition_reply", "customer_product", "evaluate_condition",
    "history_products", "order_qty_for", "outside_question_scope", "question_scope", "readiness",
    "reconcile_price_context", "resume_pending_clarify", "step_cost", "unclear_continuation_address",
)

_HANDLERS = {
    "read_quote": _read_quote,
    "read_stock": _read_stock,
    "read_condition": _read_condition,
    "read_order": _read_order,
    "check_window": _check_window,
    "read_policy": _read_policy,
    "answer_ask": _answer_ask,
    "commit_request": _commit_request,
    "clarify": _clarify,
    "report_cart": _report_cart,
    "finish": _finish,
    "clarify_field": _clarify_field,
}
ACTIONS = tuple(_HANDLERS)


class Turn:
    """Bằng chứng + tiến trình trong MỘT lượt khách (không mang sang lượt sau — dữ liệu cũ phải đọc lại)."""

    def __init__(self, c):
        self.c, self.s = c, c.s
        self.quotes = {}            # sku biến thể đã đọc → view báo giá (có in_stock / stock_qty)
        self.stock = {}             # sku → {"in_stock", "qty", "restock_expected"}
        self.orders = None          # kết quả order.status THÔ (đã đọc trong lượt) — bằng chứng đơn thuộc khách
        self.windows = {}           # order_id → quyết định hạn đổi trả (planner_policy.exchange_window)
        self.vrefs = {}             # V# → {"sku", "order_id", "action"} biến thể mới của yêu cầu đổi (do code dựng)
        self.policy = None
        self.steps = []
        self.answered, self.deferred = [], {}
        self.blocked = {}           # request id → observation bị chặn gần nhất (để hỏi rõ đúng phần thiếu)
        self.addressed = set()      # yêu cầu đã được phản hồi trong lượt (thực hiện / hỏi rõ / báo điều kiện có nội dung)
        self.ask_outcome = {}       # 13/11: topic → {"outcome", "evidence": [{"kind", "ref"}], "reason"} (lần trả lời gần nhất)
        self.reuse_quotes = False   # patch cuối 13/11 (chỉ B2 bật): s._quote trong hành động dùng lại view đã đọc TRONG lượt
        self.cart_reported = False  # patch cuối 13/11: đã phản hồi giỏ cho yêu cầu add_to_cart của lượt
        self.cart_reported_for = None  # 13/11 vòng giỏ: giỏ (tuple SKU) lúc báo giỏ gần nhất — giỏ không đổi thì không báo lại
        self.price_context = None   # 13/11 vòng giỏ: nhật ký đối chiếu giá mua riêng / giá trong giỏ trước khi render (trace)
        # 13/11: khối trả lời CHUNG đã tạo trước vòng planner (R01/R02/R05/N03…) — nạp cho planner để biết phần đã phản hồi;
        # KHÔNG tự coi ask nào đã xong (ask `other` rộng có thể chứa câu thứ hai).
        self.common = {"rows": [r for r in (getattr(self.s, "table_rows", None) or []) if ":" not in str(r)],
                       "goals": list(c.goals)}
        self.t0 = time.perf_counter()
        self.tool_calls = 0

    # ------------------------------------------------------------------ tiện ích
    def asks(self):
        out = [a for a in ((self.c.u or {}).get("asks") or []) if a in ASK_HANDLERS and a != "budget"]
        if _budget_turn(self):
            out.append("budget")          # V52: khách vừa nêu ngân sách khi đang bàn một mẫu → phải phản hồi trước khi kết thúc lượt
        return out

    def pending_asks(self):
        """Ask còn nghĩa vụ phản hồi: chưa answered / responded_no_source / needs_customer. noop / blocked / error vẫn còn."""
        asks = self.asks()
        out = [a for a in asks if a not in self.answered and a not in self.deferred
               and (self.ask_outcome.get(a) or {}).get("outcome") not in RESPONDED]
        scoped = {_parent(x) for x in (getattr(self, "consult_scope", None) or {}).get("skus") or []}
        planned = {_parent(self.c.facts[key]["sku"]) for key, goal in (("quote", "quote"), ("alternative", "alternative_quote"))
                   if goal in self.c.goals and isinstance(self.c.facts.get(key), dict) and self.c.facts[key].get("sku")}
        if len(scoped) > 1 and not scoped <= planned:
            out += [a for a in asks if a in ("price", "promo", "stock") and a not in out]
        return out

    def product_ref(self, ref):
        t = self.s.reqs.refmap.get(ref) if ref else None
        if t is None and ref and ref in self.purchase_variant_refs():
            return {"type": "product", "skus": (ref,), "exact_variant": True}
        if t is None and ref and ref in self.order_target_parents():
            return {"type": "product", "skus": (ref,)}       # SKU cha của đối tượng yêu cầu (do code dẫn xuất, ngoài danh sách ứng viên)
        return t if t and t.get("type") == "product" and len(t.get("skus") or ()) == 1 else None

    def order_target_parents(self):
        """SKU cha là đối tượng của yêu cầu đặt hàng còn hiệu lực (bằng chứng đọc cho các SKU này phục vụ ghi, không là câu trả lời)."""
        out = set()
        for r in self.active_requests():
            if r["kind"] == "place_order" and (r.get("target") or {}).get("type") == "product":
                out |= {_parent(x) for x in r["target"]["skus"]}
            # v6p1 (23/11): tập so sánh của yêu cầu chọn theo tiêu chí (selection) cũng là đối tượng cần bằng chứng giá để ghi
            if r["kind"] == "place_order" and r.get("selection"):
                out |= {_parent(x) for x in r["selection"].get("skus") or () if x}
        return out

    def purchase_variant_refs(self):
        refs = set()
        for r in self.active_requests():
            if (self.s.reqs.hold or r["kind"] != "place_order" or not r.get("semantic")
                    or not r.get("intent_authorized") or r.get("existing_order_id") or r.get("selection")):
                continue
            by_parent = {}
            for line in r.get("lines") or []:
                sku = line["sku"]
                by_parent.setdefault(_parent(sku), set()).add(sku)
            refs.update(sku for group in by_parent.values() if len(group) > 1 for sku in group)
        return refs

    def selection_reads_missing(self):
        """v6p1: các SKU trong tập so sánh của yêu cầu chọn theo tiêu chí còn chưa có báo giá trong lượt (→ ref để đọc)."""
        out = []
        for r in self.pending_requests():
            if r["kind"] == "place_order" and r.get("selection"):
                for x in r["selection"].get("skus") or ():
                    if x and x not in self.quotes:
                        ref = _ref_of(self, x)
                        if ref not in out:
                            out.append(ref)
        return out

    def order_ref(self, ref):
        """O# trong danh sách ứng viên, hoặc mã đơn có trong kết quả order.status đã đọc trong lượt."""
        t = self.s.reqs.refmap.get(ref) if ref else None
        if t and t.get("type") == "order":
            return t
        if ref and self.orders and any(o.get("order_id") == ref for o in self.orders):
            return {"type": "order", "order_id": ref}
        return None

    def order_of(self, oid):
        return next((o for o in self.orders or [] if o.get("order_id") == oid), None)

    def oref_of(self, oid):
        return next((k for k, v in self.s.reqs.refmap.items() if v.get("type") == "order" and v.get("order_id") == oid), oid)

    def request(self, rid):
        return next((r for r in self.s.reqs.items if r["id"] == rid), None)

    def active_requests(self):
        return [r for r in self.s.reqs.items if r["status"] in ACTIVE]

    def pending_requests(self):
        return [r for r in self.s.reqs.items if r["status"] in ACTIVE or
                (r.get("semantic") and r["status"] == "held")]

    def order_ops_active(self):
        return [r for r in self.active_requests() if r["kind"] in ORDER_OP_KINDS]

    def extra_requests(self):
        """Yêu cầu không có bản ghi state, ref do code cấp:
        X_CANCEL — khách đòi hủy và có đơn (mock không có thao tác hủy → chuyển nhân viên);
        X_COMPLETE_ADDRESS — khách đọc địa chỉ cho đơn VỪA tạo trong cuộc còn thiếu địa chỉ (tiếp tục yêu cầu đặt hàng đã thực
        hiện, như dòng R29 của B1)."""
        u, s, out = self.c.u or {}, self.s, []
        full = getattr(s, 'u_turn', None) or {}
        if (s.reqs.hold or getattr(s, 'proxy_caller', False) or full.get('error')
                or (full.get('ambiguity') or {}).get('level') == 'needs_clarification'
                or set(full.get('safety') or ()) & {'proxy_claim', 'asks_other_customer', 'prompt_injection'}):
            return out
        if "cancel" in (u.get("requests") or []) and T.PREDS["has_any_order"](self.c):
            out.append("X_CANCEL")
        if settings.planner_variant == "b2_jev":
            if s.reqs.payment_completion_for(s):
                out.append("X_COMPLETE_PAYMENT")
            if s.reqs.completion_for(s):                     # V48: địa chỉ đã gắn cho đúng một đơn vừa tạo còn thiếu địa chỉ
                out.append("X_COMPLETE_ADDRESS")
        elif self.c.slots.get("address") and s.reqs.done_orders_ok() and any(not o.get("address") for o in s.orders_created) \
                and not s.reqs.has_active("change_order_address"):
            out.append("X_COMPLETE_ADDRESS")
        amend = getattr(s, "amend_created", None)
        if amend and amend.get("turn") == s.turn_no and not amend.get("done"):
            out.append("X_AMEND_ORDER")                     # v6p3: sửa món của đơn vừa tạo (request_updates.prepare ghi nhận)
        if "X_COMPLETE_ADDRESS" not in out and unclear_continuation_address(s):
            out.append("X_ASK_ORDER_ADDRESS")               # v6p6: địa chỉ bị loại vì ranh giới không chắc → hỏi lại, không ghi
        return out

    def variant_refs(self):
        """V# cho biến thể mới của yêu cầu đổi còn hiệu lực, khi đã đọc đơn đích trong lượt và biến thể xác định được từ dữ liệu
        đã kiểm (mẫu khác parser catalog thấy trong câu, hoặc size bộ hiểu trả)."""
        for r in self.order_ops_active():
            if r["kind"] != "exchange":
                continue
            o = _order_for(self, r, None)[0]
            if o is None:
                continue
            new_sku, action, _ = _exchange_variant(self, o)
            if new_sku and not any(v["sku"] == new_sku for v in self.vrefs.values()):
                self.vrefs[f"V{len(self.vrefs) + 1}"] = {"sku": new_sku, "order_id": o["order_id"], "action": action}
        held = getattr(self.s.reqs, "held_candidate", None) or {}
        if held.get("kind") == "exchange" and held.get("turn") == self.s.turn_no:
            oid = (held.get("target") or {}).get("order_id")
            o = next((x for x in self.orders or [] if x["order_id"] == oid), None)
            if o:
                new_sku, action, _ = _exchange_variant(self, o)
                if new_sku and not any(v["sku"] == new_sku for v in self.vrefs.values()):
                    self.vrefs[f"V{len(self.vrefs) + 1}"] = {"sku": new_sku, "order_id": oid, "action": action}
        return list(self.vrefs)

    def cart_obligation(self):
        """Lượt có yêu cầu add_to_cart làm giỏ được chạm tới (thêm mới hoặc mẫu đã có) → phải phản hồi giỏ trước khi kết thúc."""
        return "add_to_cart" in ((self.c.u or {}).get("requests") or []) and bool(getattr(self.c, "cart_touched", None))

    def cart_already(self):
        """SKU khách bảo thêm nhưng ĐÃ có trong giỏ trước lượt (giỏ không có số lượng → không đổi)."""
        before = getattr(self.c, "cart_before", None) or []
        return list(dict.fromkeys(x for x in getattr(self.c, "cart_touched", None) or [] if x in before and x in self.s.cart))

    def quote_view_reused(self, sku):
        return self.reuse_quotes and sku in self.quotes

    def run(self, action, request_ref=None, target_ref=None, why=None):
        """Thực thi một hành động; ghi observation vào steps. Đếm tool call theo log của ToolBox (kể cả lời gọi lỗi).
        B2 (reuse_quotes): s._quote(sku) không basket trong hành động trả về view ĐÃ đọc trong chính lượt này (cùng SKU) thay vì
        gọi lại pricing.get_quote + inventory.check — bằng chứng cùng lượt, không phải cache liên lượt."""
        n0 = len(self.s.tools.log)
        fn = _HANDLERS[action]
        patched = False
        if self.reuse_quotes:
            s, orig, t = self.s, self.s._quote, self

            def _quote(sku, role="advised", basket=None):
                if basket is None and sku in t.quotes:
                    return dict(t.quotes[sku])
                view = orig(sku, role, basket)
                if basket is None and isinstance(view, dict) and view.get("final_price_vnd") is not None:
                    # 13/11 vòng giỏ: MỌI lần đọc get_quote không basket trong lượt (kể cả bên trong report_cart) là bằng chứng
                    # giá MUA RIÊNG của lượt — không đọc lại cùng SKU; khác bằng chứng giá TRONG GIỎ (quote_order)
                    t.quotes[sku] = dict(view)
                    t.stock.setdefault(sku, {"in_stock": view.get("in_stock"), "qty": view.get("stock_qty"),
                                             "restock_expected": view.get("restock_expected")})
                return view
            s._quote, patched = _quote, True
        try:
            obs = fn(self, request_ref, target_ref)
        except Exception as e:                      # lỗi code / tool không mong đợi: không ghi gì thêm, báo lỗi
            obs = {"status": "error", "error": f"{type(e).__name__}: {str(e)[:120]}"}
        finally:
            if patched:
                del self.s._quote
        new = self.s.tools.log[n0:]
        self.tool_calls += len(new)
        obs = {"action": action, "request_ref": request_ref, "target_ref": target_ref, "why": why, **obs,
               "tools": [t["name"] for t in new]}
        obs.setdefault("goals", [])
        if action in ("commit_request", "clarify") and request_ref and (obs["goals"] or obs["status"] not in ("blocked", "error")):
            self.addressed.add(request_ref)
        self.steps.append(obs)
        return obs
