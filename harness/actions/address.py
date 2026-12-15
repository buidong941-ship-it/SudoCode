from core.config import settings
from harness.call_brief import _ddmm
from harness import knowledge
from harness.textnorm import fold


class AddressActions:
    def _update_address(self, address, facts):
        if settings.arch == "target":
            return self._update_address_target(address, facts)
        if all(fold(o.get("address") or "") == fold(address) for o in self.orders_created):
            self._why("address_same", "địa chỉ trùng địa chỉ trong đơn, không gọi order.update")
            return self._plan_order("", facts)
        # đơn vừa tạo chưa có địa chỉ: khách đọc địa chỉ là hoàn tất yêu cầu đặt hàng, không phải ĐỔI địa chỉ → không qua cổng
        # (t-1110-rg: 10 ca V3 + RT-09 bị chặn nhầm, đơn mất địa chỉ). Chỉ đổi một địa chỉ đã có mới cần khách yêu cầu.
        if all(o.get("address") for o in self.orders_created) and not self._req_ok("change_order_address"):
            facts["old_address"] = self.orders_created[-1].get("address") or self.known.get("address") or ""
            return ["confirm_old_address"]
        self._req_done("change_order_address")
        self._why("address_update")
        from harness import tool_outcome
        done = []
        for o in self.orders_created:
            args = dict(order_id=o["order_id"], action="update_address", reason=f"địa chỉ mới: {address}", new_address=address)
            r = self.tools.call("order.update", **args)
            if tool_outcome.ok({"name": "order.update", "args": args, "result": r}):
                done.append(o["order_id"])
        if not done:
            # G1: không báo "đã cập nhật" khi tool không xác nhận (trước 10/11 kết quả order.update bị bỏ qua)
            return ["contract_error"]
        facts["address_update"] = {"orders": done, "address": address}
        return ["address_updated"]

    def _update_address_target(self, address, facts):
        """K01 (đích): tách HOÀN TẤT địa chỉ còn thiếu của đơn vừa đặt (tiếp tục yêu cầu đặt hàng đã thực hiện, không cần yêu
        cầu mới) khỏi THAY địa chỉ đã có (cần yêu cầu change_order_address có căn cứ, đúng đơn đích). Không sửa mọi đơn."""
        from harness import tool_outcome
        lacking = [o for o in self.orders_created if not o.get("address")]
        having = [o for o in self.orders_created if o.get("address") and fold(o["address"]) != fold(address)]
        if not lacking and not having:
            self._why("address_same", "địa chỉ trùng địa chỉ trong đơn, không gọi order.update")
            return self._plan_order("", facts)
        todo, req = [], None
        if lacking and self.reqs.done_orders_ok():
            todo += lacking
            self._why("address_complete", "bổ sung địa chỉ cho đơn vừa đặt (cùng yêu cầu đặt hàng)")
        if having:
            tgt = having[0] if len(having) == 1 else None
            req = self._req_ok("change_order_address", target={"type": "order", "order_id": tgt["order_id"]} if tgt else None,
                               unique_target=tgt is not None)
            if req is not None:
                oid = (req.get("target") or {}).get("order_id")
                pick = [o for o in having if o["order_id"] == oid] if oid else ([tgt] if tgt else [])
                if not pick:
                    facts["which_orders"] = [{"order_id": o["order_id"], "product": self._order_products(o)} for o in having]
                    return ["ask_which_order"]
                todo += pick
            elif not todo:
                facts["old_address"] = having[-1].get("address") or self.known.get("address") or ""
                return self._blocked_goals("change_order_address", facts, ["confirm_old_address"], orders=having)
        if not todo:
            return self._blocked_goals("place_order", facts, ["confirm_order"])
        if req:
            self.reqs.begin(req)
        done, statuses = [], []
        for o in todo:
            args = dict(order_id=o["order_id"], action="update_address", reason=f"địa chỉ mới: {address}", new_address=address)
            r = self.tools.call("order.update", **args)
            st = tool_outcome.classify({"name": "order.update", "args": args, "result": r})["status"]
            statuses.append(st)
            if st == "confirmed_success":
                done.append(o["order_id"])
                o["address"] = address                  # state đơn của cuộc gọi theo kết quả tool đã xác nhận
        if req:
            ok_req = any(o["order_id"] in done for o in todo if o in having)
            self.reqs.settle(req, "confirmed_success" if ok_req else "unresolved" if "unresolved" in statuses else "confirmed_failure")
        completed = [o for o in lacking if o["order_id"] in done and o in todo]
        if completed:
            # khách đọc địa chỉ để HOÀN TẤT đơn vừa đặt; bộ hiểu có thể ghi đó là place_order (đúng hợp đồng) — yêu cầu đó đã được
            # thực hiện bằng chính thao tác bổ sung địa chỉ này, không để mở rồi lượt sau thành "đặt thêm"
            from harness.request_state import _parents_of, _parent as par
            done_par = {par(s) for o in completed for s in (o.get("skus") or [o["sku"]])}
            for x in self.reqs.active("place_order"):
                if x["turn"] == self.reqs.turn and (x["target"] is None or _parents_of(x["target"]) <= done_par):
                    self.reqs.settle(x, "confirmed_success", {"continuation_of": completed[0]["order_id"], "via": "address_completion"})
        self.known["address"] = address if done else self.known.get("address")
        if not done:
            return ["contract_error"]
        facts["address_update"] = {"orders": done, "address": address}
        return ["address_updated"]

    def _plan_address_change_target(self, text, facts, address):
        """T01 (đích, mục 4.5): yêu cầu change_order_address CÓ CĂN CỨ, cho mọi đơn của khách (kể cả đơn phiên trước), chạy trước
        chính sách đổi/trả. Đơn đích: target của yêu cầu (O#) khớp ĐÚNG mã trong order.status(customer_phone = khách của phiên);
        không ref → chỉ khi khách có đúng một đơn; ref sai / nhiều đơn → hỏi đơn nào. Không có địa chỉ mới → xin địa chỉ. Một lần
        order.update; trạng thái theo kết quả tool. Không đọc known.address của đơn khác để trả lời. → goals (None nếu không có yêu cầu)."""
        from harness import tool_outcome
        r, why = self.reqs.select("change_order_address")
        if r is None and why == "no_request":
            return None
        self._addr_dispatched = True
        orders = self._customer_orders()
        if r is None:                                              # nhiều yêu cầu đổi địa chỉ khác đơn trong cùng lượt / hold
            if why in ("ambiguous_turn", "understanding_error", "input_truncated"):
                return ["ask_repeat"]
            facts["which_orders"] = [{"order_id": o["order_id"], "product": self._order_products(o)} for o in orders[-5:]]
            return ["ask_which_order"] if orders else ["order_not_found"]
        if not orders:
            return ["order_not_found"]
        oid = (r.get("target") or {}).get("order_id")
        o = next((x for x in orders if oid and x.get("order_id") == oid), None)
        unique = False
        if o is None:
            if oid is None and r["status"] != "needs_target" and len(orders) == 1:
                o, unique = orders[0], True
            else:
                self._why("order_target_unresolved", f"{r['id']}: {'ref không thuộc đơn của khách' if oid else r['status']}")
                facts["which_orders"] = [{"order_id": x["order_id"], "product": self._order_products(x)} for x in orders[-5:]]
                return ["ask_which_order"]
        if r["target"] is None:
            r["target"] = {"type": "order", "order_id": o["order_id"]}      # đơn duy nhất của khách: gắn để lượt sau xin địa chỉ
        mine = next((x for x in self.orders_created if x["order_id"] == o["order_id"]), None)
        current = (mine or {}).get("address") or o.get("address")
        if not address:
            self._why("address_change_missing_address", o["order_id"])
            facts["address_change"] = {"order_id": o["order_id"]}
            return ["ask_address"]
        if current and fold(current) == fold(address):
            self.reqs.settle(r, "confirmed_success", {"order_id": o["order_id"], "no_change": True})
            facts["order"] = {"order_id": o["order_id"], "product": self._order_products(o), "address": current,
                              "estimated_delivery_ddmm": _ddmm(o["estimated_delivery"]) if o.get("estimated_delivery") else None}
            return ["confirm_delivery_address"]
        req = self._req_ok("change_order_address", target={"type": "order", "order_id": o["order_id"]}, unique_target=unique, req_id=r["id"])
        if not req:
            return self._blocked_goals("change_order_address", facts, ["confirm_old_address"] if current else ["ask_which_order"],
                                       orders=orders) if current or orders else ["contract_error"]
        self.reqs.begin(req)
        args = dict(order_id=o["order_id"], action="update_address", reason=f"địa chỉ mới: {address}", new_address=address)
        res = self.tools.call("order.update", **args)
        st = tool_outcome.classify({"name": "order.update", "args": args, "result": res})["status"]
        self.reqs.settle(req, st, {"order_id": o["order_id"], "action": "update_address"})
        if st != "confirmed_success":
            self._why("address_change_" + st, o["order_id"])
            return ["contract_error"]
        if mine is not None:
            mine["address"] = address
        facts["address_update"] = {"orders": [o["order_id"]], "address": address}
        if o.get("estimated_delivery"):
            facts["address_update"]["estimated_delivery_ddmm"] = _ddmm(o["estimated_delivery"])
        goals = ["address_updated"]
        asks = set((self.u_turn or {}).get("asks") or [])
        if "delivery_time" in asks and not o.get("estimated_delivery"):
            # câu hỏi giao hàng độc lập vẫn được trả lời trong phạm vi nguồn có sẵn (tài liệu vận chuyển), không bị thao tác nuốt mất
            hits = knowledge.search(text, k=2)
            if hits:
                facts["policy"] = [{"chunk_id": h["chunk_id"], "text": h["text"][:600]} for h in hits]
                goals.append("policy_answer")
        return goals
