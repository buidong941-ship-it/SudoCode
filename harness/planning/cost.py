from core.config import settings
from harness import planner_table as T
from harness.planning.catalog import _QUOTE_TOPICS
from harness.planning.consultation import _category_switch, _named_categories
from harness.planning.reads import _has_fee_condition


def _cart_cost(t):
    s = t.s
    return sum(0 if s._resolve_variant(x, t.c.text) in t.quotes else 2 for x in s.cart) + (1 if s.cart else 0)


def step_cost(t, action, rq, tg):
    """Số tool call TỐI ĐA bước này có thể gọi ở trạng thái hiện tại (cận trên, theo SCOPE + bằng chứng đã có trong lượt).
    Vòng B2 chỉ cho chạy bước khi tool_calls + chi phí ≤ trần → trần tool là cứng ở mức lượt (trước đây chỉ kiểm trước bước)."""
    s = t.s
    if action in ("check_window", "read_policy", "finish", "clarify_field"):
        return 0
    if action == "read_quote":
        return 2
    if action == "read_condition":
        r = t.request(rq)
        return len((r.get("target") or {}).get("skus") or ()) if r else 0
    if action == "read_stock" and settings.write_path_gate and str(tg or "").startswith("V") and _has_fee_condition(t):
        return 2
    if action in ("read_stock", "read_order"):
        return 1
    if action == "report_cart":
        return _cart_cost(t)
    if action == "clarify":
        r = t.request(rq) if rq else None
        return 0 if r is None else (2 if r["kind"] == "place_order" else 1)
    if action == "answer_ask":
        topic = str(tg or "")[4:]
        if (topic in _QUOTE_TOPICS or topic == "recommend") and _category_switch(t):
            # V52-B: đối tượng là nhóm hàng khách nêu → báo giá mẫu đã bàn (2) hoặc gợi ý trong nhóm (catalog + kho từng mẫu + báo giá)
            A = T._A()
            cats = _named_categories(t)
            n = sum(1 for p in A.mt.PRODUCTS if any(p["category"].startswith(x) for x in cats) and p["list_price_vnd"] >= 400000)
            return 0 if len(cats) > 1 else max(2, 1 + n + 2)        # quay lại mẫu đã bàn (giá + kho) | catalog + kho từng mẫu + giá + kho
        if topic in _QUOTE_TOPICS and (s.focus or t.c.mentioned or t.c.alt):
            f = s.focus and s._resolve_variant(s.focus, t.c.text)
            return (0 if f and f in t.quotes and not t.c.compare else 2) + 2   # +2: mẫu thay thế khi ngừng bán
        if topic in ("recommend",) or topic in _QUOTE_TOPICS:
            # đúng nhánh của CallSession._recommend: không xác định danh mục / máy lọc không khí chưa có nhu cầu → không tool;
            # còn lại catalog.search + inventory.check từng mẫu ≥ 400k của danh mục + báo giá mẫu gợi ý (+ mẫu đang bàn)
            A = T._A()
            f = A.fold(t.c.text)
            cat = next((cc for w, cc in A.CATEGORY_WORDS if w in f), None) or s.category
            if not cat:
                # A1 (15/11): gợi ý không ra nội dung → đọc giá mẫu của khách (2 tool) nếu có mẫu
                return 2 if topic == "recommend" and (s.focus or t.c.mentioned) else 0
            if cat == "gia-dung/may-loc-khong-khi" and not ({"has_children", "budget_vnd"} & set(s.known)):
                return 0
            n = sum(1 for p in A.mt.PRODUCTS if p["category"].startswith(cat) and p["list_price_vnd"] >= 400000)
            return 1 + n + 2 + (2 if s.focus else 0)
        if topic == "budget":
            return 2 + 1 + 4 + 2                                  # V52: báo giá + kho mẫu đang bàn, catalog, ≤4 kho, báo giá + kho mẫu thay thế
        if topic in ("cart_total", "cod"):
            return _cart_cost(t) if s.cart else 0
        if topic in ("refund_amount", "order_status", "delivery_address", "return_policy", "warranty", "policy", "quality",
                     "payment_method", "delivery_time"):
            return 1                                              # có thể tra order.status để xác định đơn / phiên bản chính sách
        return 0                                                  # attribute (catalog) / other (khối chung / no_info)
    if action == "commit_request":
        if rq in ("X_CANCEL", "X_COMPLETE_ADDRESS", "X_COMPLETE_PAYMENT", "X_AMEND_ORDER", "X_ASK_ORDER_ADDRESS"):
            return 1
        r = t.request(rq)
        return 3 if (r or {}).get("kind") == "place_order" else 1
    return 2
