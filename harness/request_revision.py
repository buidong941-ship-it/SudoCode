"""Compare product targets and revisions against the customer approval."""
from harness.tools import mt


def _parent(sku):
    p = mt._parent(sku)[0] if sku else None
    return p["sku"] if p else sku


def _is_variant(sku):
    return bool(sku) and _parent(sku) != sku


def _parents_of(target):
    if not target or target.get("type") != "product":
        return set()
    return {_parent(x) for x in target.get("skus") or ()}


def _relation(old, new):
    """Quan hệ hai đối tượng của hai yêu cầu cùng loại: same | covers (mới bao trùm cũ) | unknown (một bên chưa có) | differ."""
    if not old or not new:
        return "unknown"
    if old.get("type") != new.get("type"):
        return "differ"
    if old["type"] == "order":
        return "same" if old.get("order_id") == new.get("order_id") else "differ"
    po, pn = _parents_of(old), _parents_of(new)
    if po == pn:
        return "same"
    return "covers" if po and po <= pn else "differ"


def _same_target(a, b):
    """Đúng đối tượng: đơn → cùng mã đơn; sản phẩm → cùng tập sản phẩm, và biến thể đã chốt (size/màu) phải trùng chính xác."""
    if a.get("type") != b.get("type"):
        return False
    if a["type"] == "order":
        return a.get("order_id") == b.get("order_id")
    ma = {_parent(x): x for x in a.get("skus") or ()}
    mb = {_parent(x): x for x in b.get("skus") or ()}
    if set(ma) != set(mb):
        return False
    return all(not (_is_variant(ma[p]) and _is_variant(mb[p])) or ma[p] == mb[p] for p in ma)


def _norm_units(rev):
    """Đơn vị chuẩn hóa: [[SKU cha, giá], ...] (hai máy cùng SKU khác giá là hai đơn vị khác nhau)."""
    return sorted([_parent(u[0]), u[1]] for u in rev.get("units") or [])


def _said_since(src, turn):
    """Nguồn 'customer:tN' với N ≥ lượt mở yêu cầu = khách tự nói giá trị đó sau khi yêu cầu (không phải thay đổi ngầm)."""
    s = str(src or "")
    if not s.startswith("customer:t"):
        return False
    try:
        return int(s[len("customer:t"):]) >= int(turn or 0)
    except ValueError:
        return False


def _revision_changed(old, new, since_turn=None):
    if old.get("exact_units") and sorted(map(tuple, old["units"])) != sorted(map(tuple, new.get("units") or [])):
        return True
    ou, nu = _norm_units(old), _norm_units(new)
    if ou and nu and ou != nu:
        return True                     # giá / phân bổ KM / số đơn vị khác nội dung khách đã nghe
    if old.get("qty") and new.get("qty") and old["qty"] != new["qty"]:
        return True
    if old.get("new_variant") and new.get("new_variant") and old["new_variant"] != new["new_variant"]:
        return True
    from harness.textnorm import fold
    for k in ("payment", "address"):    # 9.2: thanh toán / địa chỉ đổi mà KHÔNG phải do khách nói từ lượt mở yêu cầu
        o, n = old.get(k) or {}, new.get(k) or {}
        if o.get("value") and n.get("value") and fold(str(o["value"])) != fold(str(n["value"])) \
                and not _said_since(n.get("src"), since_turn):
            return True
    return False
