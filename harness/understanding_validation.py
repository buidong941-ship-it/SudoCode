"""Validate structured model output before interpreting customer intent."""
_JSON_TYPES = {"string": str, "boolean": bool, "object": dict, "array": list, "null": type(None),
               "integer": int}          # v6p4: quantity là số nguyên (bool vẫn bị loại ở _type_ok)


def _type_ok(v, t):
    ts = t if isinstance(t, list) else [t]
    return any(isinstance(v, _JSON_TYPES[x]) and not (x != "boolean" and isinstance(v, bool)) for x in ts if x in _JSON_TYPES)


def _conform(v, schema, path, dropped):
    """Kiểm KIỂU JSON của output model theo đúng schema đã gửi (14/11, GEN-T25: model trả object ở chỗ cần chuỗi → so với tập
    hằng ném TypeError, mất cả lượt). Chỉ kiểm kiểu, KHÔNG kiểm enum / ý nghĩa (phần đó code phía sau vẫn làm như cũ):
    trường sai kiểu bị bỏ (như model không trả), phần tử mảng sai kiểu bị loại; mỗi lần bỏ ghi vào meta.dropped."""
    t = schema.get("type")
    if t is not None and not _type_ok(v, t):
        dropped.append({"field": path, "why": "type_invalid", "got": type(v).__name__})
        return _DROP
    if isinstance(v, dict) and "properties" in schema:
        out, bad = {}, []
        for k, x in v.items():
            sub = schema["properties"].get(k)
            if sub is None:
                out[k] = x
                continue
            y = _conform(x, sub, f"{path}.{k}", dropped)
            if y is not _DROP:
                out[k] = y
            else:
                bad.append(k)
        if bad:
            out["_invalid"] = bad          # khóa bị bỏ vì sai kiểu: phía sau phải đóng (không coi như "không có")
        return out
    if isinstance(v, list) and "items" in schema:
        out = []
        for i, x in enumerate(v):
            y = _conform(x, schema["items"], f"{path}[{i}]", dropped)
            if y is not _DROP:
                out.append(y)
        return out
    return v


_DROP = object()
_HOLD_FIELDS = ("requests", "withdrawn", "ambiguity", "response_to_agent")


def _type_hold(dropped):
    """Đường dẫn trường bị bỏ vì sai kiểu thuộc phần quyết định quyền ghi (yêu cầu / rút lại / đồng ý / mơ hồ) → danh sách
    đường dẫn (giữ lượt). Riêng condition / target_ref của MỘT yêu cầu thì xử lý tại chỗ (điều kiện chưa xác định / cần hỏi đối
    tượng) nên không giữ cả lượt. Chỉ đọc đường dẫn do _conform dựng, không đọc lời khách."""
    out = []
    for x in dropped:
        if x.get("why") != "type_invalid":
            continue
        parts = x["field"].replace("[", ".[").split(".")          # "$.requests.[0].condition.type"
        if len(parts) < 2 or parts[1] not in _HOLD_FIELDS:
            continue
        if parts[1] == "requests" and len(parts) >= 4 and parts[2].startswith("[") and parts[3] in ("condition", "target_ref"):
            continue
        if parts[1] == "requests" and parts[-1] == "quantity":
            continue                                   # v6p4: số lượng sai kiểu → dòng đó thành qty_error, không giữ cả lượt
        out.append(x["field"])
    return out
