"""Check evidence and revisions before a request can be committed."""
from core.config import settings
from harness.request_orders import ACTIVE, ORDER_KINDS, TARGET_BASES
from harness.request_revision import _parent, _revision_changed, _same_target
from harness.textnorm import fold


class RequestAuthorization:
    @staticmethod
    def authorized_payload(r):
        from harness.request_updates import payload_revision
        gate = r.get('write_gate') or {}
        return bool(r.get('intent_authorized') and gate.get('request_id') == r['id'] and gate.get('evidence_turn') == r.get('turn')
                    and gate.get('payload_revision') == payload_revision(r))

    def authorize(self, kind, target=None, total_vnd=None, *, unique_target=False, in_stock=None, revision=None, req_id=None,
                  address=None):
        """→ (request | None, lý do). target: {"type":"product","skus":(...)} hoặc {"type":"order","order_id":...}.
        unique_target: executor xác nhận chỉ có đúng một đối tượng ứng viên (cho phép gắn yêu cầu chưa có target).
        in_stock: executor đã kiểm tồn kho bằng tool trong lượt. revision: {"units": [[cha, giá từng đơn vị]...], "qty": n,
        "new_variant": sku, "payment"/"address": {"value", "src"}}. req_id: executor đã chọn yêu cầu (select) → kiểm CHÍNH yêu
        cầu đó còn hiệu lực, không chọn lại theo loại sau khi đã lấy dữ liệu."""
        self.last_blocked = None
        if self.hold:
            return None, self.hold
        if self.write_hold:
            return None, self.write_hold                    # V45 §8.4: lượt chỉ thiếu đơn đích → không ghi gì trong lượt
        act = [r for r in self.items if r["status"] in ACTIVE and r["kind"] == kind]
        if kind in ("exchange", "return"):
            other = "return" if kind == "exchange" else "exchange"
            if any(r["status"] in ACTIVE and r["kind"] == other for r in self.items) and act:
                return None, "conflicting_exchange_return"
        if req_id is not None:
            r = next((x for x in self.items if x["id"] == req_id), None)
            if r is None or r["kind"] != kind or r["status"] not in ACTIVE:
                return None, "request_closed"
        else:
            if not act:
                return None, "no_request"
            if len(act) > 1:
                self.last_blocked = act[-1]
                return None, "multi_request"
            r = act[-1]
        self.last_blocked = r
        if kind == "place_order" and r.get("selection"):
            selection, ev = r["selection"], r.get("selection_evidence") or {}
            prices = ev.get("prices") or {}
            if ev.get("turn") != self.turn or len(prices) < 2 or set(prices) != set(selection["skus"]) \
                    or not all(type(value) is int and value > 0 for value in prices.values()):
                return None, "selection_evidence_missing"
            best = (min if selection["sort"] == "cheapest" else max)(prices.values())
            winners = [sku for sku, value in prices.items() if value == best]
            actual = tuple(_parent(x) for x in (target or {}).get("skus") or ())
            if len(winners) != 1 or actual != tuple(winners):
                return None, "selection_target_mismatch"
        if settings.jev_write_gate and kind in ("place_order",) + ORDER_KINDS:
            wg = r.get("write_gate") or {}
            if wg.get("request_id") != r["id"] or wg.get("evidence_turn") != r["turn"]:
                return None, "jev_write_gate_missing"
            if r.get("semantic"):
                if not self.authorized_payload(r):
                    return None, "semantic_payload_changed"
        if r["status"] == "needs_target":
            return None, "target_unresolved"
        if kind in ORDER_KINDS and settings.planner_variant == "b2_jev":
            # V44: trước order.update — yêu cầu phải mang bằng chứng kiểm của CHÍNH nó, đúng loại thao tác và nguồn; đơn đích lúc kiểm
            # (nếu có) không được bị đổi sang đơn khác
            cs = r.get("consent") or {}
            if cs.get("kind") != r["kind"] or cs.get("source") != r.get("source"):
                return None, "consent_missing"
            tgt_now = (target or {}).get("order_id") if (target or {}).get("type") == "order" else None
            if cs.get("target") and tgt_now and tgt_now != cs["target"]:
                return None, "consent_target_changed"
            # V45 (MP1) — kiểm tại biên ghi, trước order.update: đơn sắp ghi phải là đơn của CĂN CỨ của khách (mã đơn / sản phẩm /
            # size–màu / focus / đồng ý đề nghị cho đơn đó / đơn duy nhất do executor xác nhận trên order.status của lượt)
            if r.get("target_block"):
                return None, r["target_block"]
            basis = r.get("target_basis") if r.get("target") else ("single_order" if unique_target and not r.get("target_ambiguous") else None)
            if basis not in TARGET_BASES:
                return None, "target_basis_missing"
            if r.get("target") and tgt_now and r["target"].get("order_id") != tgt_now:
                return None, "target_basis_mismatch"
            if r.get("target") is None:
                r["target_basis"] = basis
            if kind == "change_order_address":
                # V48: payload địa chỉ phải đúng binding của CHÍNH request, đúng đơn lúc gắn (nếu đã có)
                b = r.get("addr") or {}
                if not b.get("value"):
                    return None, "address_unbound"
                if b.get("status", "valid") != "valid":
                    return None, "address_suspended"          # V49: xung đột chưa giải quyết
                if address is None or fold(str(address)) != fold(str(b["value"])):
                    return None, "address_binding_mismatch"
                if b.get("order_id") and tgt_now and b["order_id"] != tgt_now:
                    return None, "address_binding_order"
                if not b.get("order_id") and tgt_now:
                    b["order_id"] = tgt_now
        if kind == "callback":
            pass                                                # gọi lại không có đơn / sản phẩm đích; giờ hẹn là nội dung yêu cầu
        elif r["target"] is None:
            same_turn_order = kind == "place_order" and r["turn"] == self.turn
            if target is None or not (same_turn_order or unique_target):
                return None, "target_unresolved"
        elif target is not None and not _same_target(r["target"], target):
            return None, "target_mismatch"
        # so revision chỉ khi đồng ý có TỪ TRƯỚC lần thực thi này (yêu cầu lượt trước, hoặc "ok" cho đề nghị đã nêu): nội dung khách
        # đã nghe khác nội dung sắp ghi → không dùng đồng ý cũ. Khách nói yêu cầu và thực thi cùng lượt thì revision là chính lượt này.
        prior = r["turn"] < self.turn or str(r.get("source", "")).startswith("accept:") or bool(r.get("bound"))
        if prior and r.get("revision") and revision and _revision_changed(r["revision"], revision, r["turn"]):
            return None, "revision_changed"
        cond = r.get("condition")
        if cond and kind == "callback" and cond["type"] == "time":
            cond = None                                         # giờ hẹn là nội dung của chính yêu cầu gọi lại, không phải điều kiện
        if cond:
            if cond["type"] == "stock":
                if in_stock is not True:
                    return None, "condition_pending"        # chưa có kết quả tồn kho xác nhận trong lượt
            elif cond["type"] == "attribute":
                ev = r.get("condition_evidence") or {}
                skus = (target or r.get("target") or {}).get("skus") or ()
                if ev.get("source") != "catalog.search" or ev.get("turn") != self.turn or not skus \
                        or ev.get("attribute") != cond.get("attribute") \
                        or not all((ev.get("values") or {}).get(_parent(x)) is cond.get("expected") for x in skus):
                    return None, "condition_pending"
            elif cond["type"] == "price_max" and cond.get("max_vnd") and total_vnd is not None:
                if total_vnd > cond["max_vnd"]:
                    return None, "condition_unmet"
            elif cond["type"] == "current_price":
                if total_vnd is None or not revision or not revision.get("units"):
                    return None, "condition_pending"
            elif settings.write_path_gate and cond["type"] in ("promo_active", "fee_free"):
                ev = r.get("condition_evidence") or {}
                if ev.get("type") != cond["type"] or ev.get("turn") != self.turn or ev.get("met") is not True:
                    return None, "condition_pending"
            else:
                return None, "condition_pending"            # chờ người nhà / thời điểm / điều kiện code không tự đánh giá được
        if r["target"] is None and target is not None:
            r["target"] = target
            self._event("bound", id=r["id"], target=self._target_name(target))
        if revision and not prior:
            r["revision"] = revision        # thực thi ngay trong lượt khách đồng ý: revision = đúng giá / số lượng vừa báo
        self.last_blocked = None
        return r, "ok"
