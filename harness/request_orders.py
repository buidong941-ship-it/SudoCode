"""Order references and evidence shared by request binding and authorization."""
import re

from harness.request_revision import _parent
from harness.textnorm import fold
from harness.tools import mt, product_name

ACTIVE = ("open", "conditional", "needs_target")
ORDER_KINDS = ("change_order_address", "exchange", "return")
# ---------------------------------------------------------------------- V45 (duyệt 15/11, MP1): căn cứ đơn đích của KHÁCH
# Đơn đích của đổi địa chỉ / đổi / trả chỉ từ căn cứ của khách; target_ref của bộ hiểu và ref Jev chỉ là gợi ý (không cấp đơn).
ORDER_ID_RX = re.compile(r"(?<![a-z0-9])od\s?(\d{6})(?![0-9])", re.I)              # D3: mã đơn OD + 6 chữ số
TARGET_BASES = ("order_id", "product", "variant", "focus", "single_order", "accepted_proposal", "model_context")


def _skus_of_names(items):
    """V47 (I1): Call Brief của đơn nhiều dòng chỉ có `variant_sku` dòng đầu + `items` = tên MỌI sản phẩm nối ", " (do
    agent._order_products dựng từ product_name). Dựng lại SKU bằng khớp ĐÚNG NGUYÊN tên catalog giữa hai dấu phân cách."""
    if not items:
        return []
    txt = ", ".join(items) if isinstance(items, (list, tuple)) else str(items)
    pad = ", " + txt + ", "
    out = []
    for p in mt.PRODUCTS:
        for k in [v["variant_sku"] for v in p.get("variants") or []] + [p["sku"]]:
            if ", " + product_name(k) + ", " in pad and k not in out:
                out.append(k)
    return out


def _order_skus(o):
    """SKU (biến thể nếu có) của một đơn: dòng đơn → skus → sku / variant_sku; V47: cộng thêm SKU dựng từ `items` của Call Brief."""
    base = [ln.get("sku") for ln in o.get("lines") or [] if ln.get("sku")] or list(o.get("skus") or []) \
        or [x for x in (o.get("sku") or o.get("variant_sku"),) if x]
    return list(dict.fromkeys(base + _skus_of_names(o.get("items"))))


def known_orders(s):
    """Đơn của khách code đang biết (như context(): đơn tạo trong cuộc + đơn trong Call Brief), không trùng mã."""
    if getattr(s, "proxy_caller", False):
        return []
    out, seen = [], set()
    for o in list(getattr(s, "orders_created", None) or []) + list((getattr(s, "brief", None) or {}).get("orders") or []):
        oid = o.get("order_id")
        if oid and oid not in seen:
            seen.add(oid); out.append(o)
    return out


def _variant_hit(sku, text):
    """D1: câu khách nêu size / màu khớp ĐÚNG biến thể `sku` của đơn (parser có sẵn find_variant; phần câu tự đóng góp, không
    tính trường hợp chỉ nhờ giá trị của chính đơn)."""
    from harness.tools import find_variant
    p, v = mt._parent(sku)
    if not p or not v or not p.get("variants"):
        return False
    by_size = find_variant(p["sku"], text, None, v["color"]) == sku and find_variant(p["sku"], "", None, v["color"]) != sku
    by_color = find_variant(p["sku"], text, v["size"], None) == sku and find_variant(p["sku"], "", v["size"], None) != sku
    return by_size or by_color


ADDRESS_STANCES = ("stated", "chosen")      # V46 (duyệt 16/11): hợp đồng bộ hiểu dùng cả hai cho địa chỉ khách tự nêu / chọn


def order_basis(s, text, orders):
    """V45: căn cứ đơn đích trong CÂU KHÁCH trên danh sách đơn `orders`. → {"basis": order_id|product|variant|None,
    "order_id", "why"}; why (khi không có căn cứ): order_not_owned (mã không thuộc khách) | multi_order_ids | ambiguous (khớp
    nhiều đơn) | named_not_in_orders | None (câu không nêu đơn nào)."""
    from harness.agent import CATEGORY_WORDS
    from harness.extractor import ADDRESS_RX
    from harness.tools import find_products
    by_id = {str(o.get("order_id") or "").upper(): o for o in orders if o.get("order_id")}
    said = list(dict.fromkeys("OD" + m for m in ORDER_ID_RX.findall(text or "")))
    if said:
        if any(x not in by_id for x in said):
            return {"basis": None, "why": "order_not_owned", "said": said}
        if len(said) > 1:
            return {"basis": None, "why": "multi_order_ids", "said": said}
        return {"basis": "order_id", "order_id": by_id[said[0]]["order_id"]}
    t = ADDRESS_RX.sub(" ", text or "")
    f = " " + fold(t) + " "
    pars = {_parent(x) for x in find_products(t) if x}
    cats = {c for w, c in CATEGORY_WORDS if re.search(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])", f)}

    def named(o):
        for k in _order_skus(o):
            p = mt._parent(k)[0]
            if _parent(k) in pars or (p and any(p["category"].startswith(c) for c in cats)):
                return True
        return False
    cand = [o for o in orders if named(o)] if (pars or cats) else list(orders)
    if (pars or cats) and len(cand) == 1:
        return {"basis": "product", "order_id": cand[0]["order_id"]}
    var = [o for o in cand if any(_variant_hit(k, t) for k in _order_skus(o))]
    if len(var) == 1:
        return {"basis": "variant", "order_id": var[0]["order_id"]}
    if pars or cats:
        return {"basis": None, "why": "ambiguous" if cand else "named_not_in_orders"}
    return {"basis": None, "why": "ambiguous" if len(var) > 1 else None}
