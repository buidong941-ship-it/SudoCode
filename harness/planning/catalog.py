ORDER_OP_KINDS = ("change_order_address", "exchange", "return")
OP_ACTION_VI = {"change_order_address": "đổi địa chỉ giao", "exchange": "đổi hàng", "return": "trả hàng"}   # V45: hỏi đơn nào cho thao tác gì
# Phạm vi kỹ thuật công khai của từng hành động (tool có thể gọi bên trong). Ghi vào trace; fixture kiểm không vượt phạm vi.
SCOPE = {
    "read_quote": ("pricing.get_quote", "inventory.check"),     # view báo giá dùng chung (CallSession._quote) đọc kèm tồn kho
    "read_stock": ("inventory.check",),                         # P# sản phẩm, hoặc V# biến thể mới của yêu cầu đổi
    "read_condition": ("catalog.search",),
    "read_order": ("order.status",),
    "check_window": (),                                         # tính hạn đổi trả từ đơn đã đọc + chính sách theo phiên bản
    "read_policy": (),                                          # knowledge.search (RAG chính sách, không phải tool MCP)
    "answer_ask": ("pricing.get_quote", "inventory.check", "order.status", "pricing.quote_order", "catalog.search"),
    "commit_request:place_order": ("pricing.quote_order", "order.create", "order.update"),   # update = bổ sung địa chỉ đơn vừa tạo
    "commit_request:change_order_address": ("order.update",),
    "commit_request:exchange": ("order.update",),
    "commit_request:return": ("order.update",),
    "commit_request:callback": ("schedule.callback",),
    "commit_request:cancel": ("handoff.transfer",),
    "commit_request:complete_address": ("order.update",),
    "commit_request:amend_lines": ("handoff.transfer",),          # v6p3: X_AMEND_ORDER — sửa món đơn vừa tạo → chuyển nhân viên
    "clarify": ("pricing.quote_order", "handoff.transfer"),     # hỏi rõ nhiều đơn hàng / chuyển nhân viên đơn nhiều dòng
    # 13/11 (bàn giao cải thiện B2): báo giỏ hiện có — CHỈ ĐỌC (giá từng món + quote_order), không sửa giỏ, không order.*.
    # Giỏ chỉ đổi ở _prepare_target (một chủ duy nhất, theo yêu cầu add_to_cart / place_order của bộ hiểu).
    "report_cart": ("pricing.get_quote", "inventory.check", "pricing.quote_order"),
    "finish": (),
}
REASON_CODES = ("need_price", "need_stock", "need_order", "need_window", "need_policy", "customer_asked", "commit_ready",
                "missing_info", "conflict", "nothing_to_do", "after_blocked")
DEFER_REASONS = ("safety", "missing_source", "tool_error", "conflict")

# ask (enum bộ hiểu) → các handler trả lời có nguồn của bảng (cùng code với dòng trả lời B1)
ASK_HANDLERS = {
    "price": ("quote",), "promo": ("quote",), "promo_end": ("quote",), "stock": ("quote",), "compare": ("quote",),
    "gift": ("quote", "gift_status"), "restock": ("quote",), "cod": ("cod_check",), "cart_total": ("cart_total",), "refund_amount": ("refund_amount",),
    "return_policy": ("policy_answer",), "payment_method": ("policy_answer",), "delivery_time": ("policy_answer",),
    "policy": ("policy_answer",), "other": ("policy_answer",), "quality": ("policy_answer",),
    "warranty": ("warranty_fact", "policy_answer"), "attribute": ("attr_check", "policy_peek"),
    "delivery_address": ("order_status",), "order_status": ("order_status",), "recommend": ("recommend",),
    "budget": ("budget_fit",),        # V52: nghĩa vụ NGẦM khi khách nêu ngân sách lúc đang bàn một mẫu (_budget_turn), không phải ask bộ hiểu
}

# ---------------------------------------------------------------------- 13/11: kết quả trả lời ask có trạng thái thật
# Bàn giao docs/PLAN/BAN-GIAO-CAI-THIEN-B2-SAU-DO-V6-2026-11-13.md (chốt sau vòng 2): `ask_outcome[topic]` lưu outcome + evidence
# refs + reason RIÊNG, không nhét vào DEFER_REASONS.
#   answered            có nội dung đúng chủ đề + bằng chứng thuộc loại TOPIC_EVIDENCE của chủ đề (tool đúng đối tượng / catalog /
#                       chính sách / khối mẫu cố định được phép) — chỉ có tool call hoặc goal thì CHƯA đủ;
#   responded_no_source có khối nói chưa có thông tin (no_info) — đã phản hồi, không phải đã trả lời dữ kiện;
#   needs_customer      có câu hỏi cụ thể cho khách về phần thiếu (goal câu hỏi của generator.QUESTION_GOALS / ask_need);
#   noop | blocked | error  ghi rõ; KHÔNG append answered; ask vẫn còn nghĩa vụ (không âm thầm xóa để cho finish).
#   responded_common    (patch cuối 13/11) ask `other` đã được khối chung CỐ ĐỊNH của lượt phản hồi (is_bot / refuse_internal,
#                       tạo trước vòng planner) — không phải câu trả lời dữ kiện; ghi vetted_block + dòng nguồn.
ASK_OUTCOMES = ("answered", "responded_no_source", "needs_customer", "responded_common", "noop", "blocked", "error")
RESPONDED = frozenset({"answered", "responded_no_source", "needs_customer", "responded_common"})
COMMON_RESPONSE_GOALS = ("is_bot", "refuse_internal")
# nhãn thông tin catalog để hỏi lại khách đúng nội dung (chỉ khóa renderer có câu mẫu)
ATTR_LABELS = {"room_area_m2": "diện tích phòng phù hợp", "features": "tính năng", "warranty_months": "bảo hành",
               "child_safe_lock": "khóa trẻ em", "material": "chất liệu", "stages": "số cấp lọc", "max_weight_kg": "tải trọng",
               "volume_ml": "dung tích"}
_PRICE_EV = frozenset({"tool:pricing.get_quote"})
_POLICY_EV = frozenset({"policy", "window"})
TOPIC_EVIDENCE = {
    "price": _PRICE_EV, "promo": _PRICE_EV, "promo_end": _PRICE_EV, "compare": _PRICE_EV, "gift": _PRICE_EV,
    "stock": frozenset({"tool:inventory.check"}),           # kho đọc trực tiếp (view báo giá luôn đọc kèm inventory.check)
    "restock": frozenset({"tool:inventory.check"}),
    "recommend": _PRICE_EV,
    "budget": _PRICE_EV,
    "cod": frozenset({"tool:pricing.get_quote", "tool:pricing.quote_order", "vetted_block"}),   # cod_ok / cod_limit là mẫu cố định
    "cart_total": frozenset({"tool:pricing.quote_order"}),
    "refund_amount": frozenset({"tool:order.update", "tool:order.status"}),
    "return_policy": _POLICY_EV, "payment_method": _POLICY_EV, "delivery_time": _POLICY_EV, "policy": _POLICY_EV,
    "other": _POLICY_EV, "quality": _POLICY_EV,
    "warranty": frozenset({"catalog", "policy"}),
    "attribute": frozenset({"catalog"}),
    "delivery_address": frozenset({"tool:order.status"}), "order_status": frozenset({"tool:order.status"}),
}
# Thuộc tính: thuật ngữ khách (đã bỏ dấu, khớp theo ranh giới từ) → khóa catalog. Bảng TĨNH rà tay, chỉ gồm khóa renderer có câu
# mẫu (renderer.ATTR_PHRASE). Không phải bộ hiểu ý: chỉ ánh xạ tên thuộc tính khách nói ra sang khóa dữ liệu; thuật ngữ chứng nhận /
# xuất xứ (ATTR_ASK_RX) không có khóa catalog → phản hồi thiếu nguồn.
ATTR_TERM_KEYS = {
    "room_area_m2": ("dien tich", "met vuong", "m2", "phong bao nhieu", "phong rong"),
    "features": ("tinh nang", "chuc nang"),
    "warranty_months": ("bao hanh",),
    "child_safe_lock": ("khoa tre em", "khoa an toan"),
    "material": ("chat lieu", "lam bang"),
    "stages": ("cap loc", "may loi", "bao nhieu loi"),
    "max_weight_kg": ("tai trong", "chiu tai", "nang toi da"),
    "volume_ml": ("dung tich",),
}


PRICE_ASKS = ("price", "promo", "promo_end", "compare", "gift")      # khách hỏi giá / KM của một mẫu = giá MUA RIÊNG
ASKED_IN_QUOTE = ("stock", "restock", "promo", "promo_end", "gift")             # F1 (+gift F1b): chủ đề khối báo giá phải trả lời thành lời
PRODUCT_ASKS = frozenset({"price", "promo", "promo_end", "stock", "compare", "gift", "recommend"})   # F2
ORDER_GOAL_DONE = ("order_created", "order_exists", "order_partial", "order_unresolved", "order_failed", "confirm_order",
                   "confirm_new_price", "ask_variant", "ask_payment", "out_of_stock", "cod_limit")


_QUOTE_TOPICS = ("price", "promo", "promo_end", "stock", "restock", "compare", "gift")
