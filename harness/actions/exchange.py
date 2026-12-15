import re

from core.config import settings
from harness.call_brief import _ddmm
from harness import knowledge
from harness.textnorm import fold
from harness.tools import find_products, find_variant, mt, product_name, public_view


class ExchangeActions:
    def _plan_order_change(self, text, facts, action_override=None):
        from harness.agent import RETURN_RX

        if settings.arch == "target":
            return self._plan_order_change_target(text, facts)
        orders = self._customer_orders()
        if not orders:
            hits = knowledge.search(text, k=2)
            facts["policy"] = [{"chunk_id": h["chunk_id"], "text": h["text"][:600]} for h in hits]
            return ["policy_answer"] if hits else ["order_not_found"]
        want = self.known.get("variant_sku") or self.known.get("product_chosen")
        o = next((x for x in reversed(orders) if want and x.get("sku") == want), orders[-1])
        f = fold(text)
        od = o.get("created_on") or o.get("date")
        from harness.planner_policy import exchange_window
        # cụm 2 (10/11): một cách tính hạn cho MỌI selector (trước đây rules dùng heuristic ngày đặt + 11)
        decision = exchange_window(o, self.today) if od else None
        if decision is not None:
            facts["exchange_policy"] = decision
        if decision is not None and decision["eligible"] is False:
            facts["old_order"] = {"order_id": o["order_id"], "product": product_name(o["sku"]), "date": od}
            if not self.window_told:
                self.focus, self.focus_by = o["sku"], "memory"
            return ["WINDOW_PASSED"]
        if action_override is None and re.search(r"\bdia chi\b", f) and not RETURN_RX.search(f) and not re.search(r"\b(size|co|mau)\b", f) and not find_products(text):
            eta = self.known.get("estimated_delivery") if o["order_id"] == self.known.get("order_id") else None
            facts["order"] = {"order_id": o["order_id"], "product": product_name(o["sku"]), "address": self.known.get("address") or o.get("address"),
                              "estimated_delivery_ddmm": _ddmm(eta) if eta else None}
            return ["confirm_delivery_address"]
        if decision is not None and decision["eligible"] is None:
            # G2 + cụm 2: chưa xác định được hạn (thiếu ngày nhận, giữa hai mốc chắc chắn) → không tạo yêu cầu đổi HAY trả
            # (trước đây chỉ chặn trả hàng); trả lời theo chính sách, không ghi.
            self._why("exchange_window_undetermined", o["order_id"])
            hits = knowledge.search("thời hạn đổi trả tính từ ngày nhận hàng", k=2)
            facts["policy"] = [{"chunk_id": h["chunk_id"], "text": h["text"][:600]} for h in hits]
            return ["policy_answer"] if hits else ["contract_error"]
        if action_override is None and self.u_turn is not None and not self.u_turn.get("error"):
            # kiến trúc đích: trả hay đổi theo yêu cầu bộ hiểu thống nhất, không theo RETURN_RX
            ureq = set(self.u_turn.get("requests") or [])
            if "return" in ureq and "exchange" not in ureq:
                action_override = "return"
            elif "exchange" in ureq:
                action_override = "exchange"
        if action_override == "return" or (action_override is None and RETURN_RX.search(f)):
            key = (o["order_id"], "return", None)
            if key in self.updates_done:
                facts["update"] = self.updates_done[key]
                return ["order_updated"]
            if not self._req_ok("return", "exchange"):
                return self._req_policy(text, facts)
            r = self.tools.call("order.update", order_id=o["order_id"], action="return", reason="khach yeu cau tra hang")
            self._req_done("return", "exchange")
            if not r.get("error"):
                self.updates_done[key] = public_view(r)
        else:
            parent, ov = mt._parent(o["sku"])
            m = None
            other = [s for s in find_products(text) if s != parent["sku"]]
            if other:
                new_sku = find_variant(other[0], text, None, None) or other[0]
                action = "exchange_product"
            else:
                m = re.search(r"(?:đổi|lên|sang|lấy|thành)\s*(?:size|cỡ|số)?\s*(\d{2}|xs|s|m|l|xl|xxl)\b", text.lower())
                if not m and self.updates_done:
                    facts["update"] = list(self.updates_done.values())[-1]
                    return ["order_updated"]
                size = m.group(1).upper() if m else self.pending_size
                if not ov or not size or str(size) == str(ov["size"]).upper():
                    facts["current_variant"] = product_name(o["sku"])
                    return ["ask_new_size"]
                self.pending_size = size
                new_sku = next((v["variant_sku"] for v in parent["variants"] if str(v["size"]).upper() == size and v["color"] == ov["color"]), None)
                if not new_sku:
                    return ["ask_variant"]
                action = "exchange_size"
            key = (o["order_id"], action, new_sku)
            if key in self.updates_done:
                facts["update"] = self.updates_done[key]
                return ["order_updated"]
            if not re.search(r"(lam thu tuc|doi (cho|giup|luon)|dong y|ok|duoc|chot)", f) and m and "?" in text:
                facts["exchange_preview"] = {"order_id": o["order_id"], "new_variant": product_name(new_sku),
                                             "in_stock": self.tools.call("inventory.check", sku=new_sku).get("in_stock")}
                hits = knowledge.search("đổi size phí lần đầu", k=1)
                facts["policy"] = [{"chunk_id": h["chunk_id"], "text": h["text"][:600]} for h in hits]
                return ["exchange_offer"]
            if not self._req_ok("exchange", "return"):
                return self._req_policy(text, facts)
            r = self.tools.call("order.update", order_id=o["order_id"], action=action, new_variant_sku=new_sku)
            self._req_done("exchange", "return")
            if not r.get("error"):
                self.updates_done[key] = public_view(r)
        from harness import tool_outcome
        status = tool_outcome.classify({"name": "order.update", "args": {"order_id": o["order_id"], "action": key[1]}, "result": r})["status"]
        if status == "unresolved":
            self.updates_done.pop(key, None)
            self._why("order_update_unresolved", o["order_id"])
            return ["contract_error"]          # G1: không biết yêu cầu đã tạo chưa → không báo đã tạo, không báo thất bại
        if r.get("error"):
            facts["order_error"] = r["error"]
            if r.get("restock_expected"): facts["restock_expected"] = r["restock_expected"]
            return ["out_of_stock" if "out_of_stock" in r["error"] else "order_failed"]
        facts["update"] = public_view(r)
        return ["order_updated"]

    def _plan_order_change_target(self, text, facts):
        """Đổi / trả trên cấu hình đích (K05/K06): loại thao tác theo yêu cầu có căn cứ của bộ hiểu (không RETURN_RX, không regex
        size, không regex 'hỏi hay chốt'); đơn đích theo target_ref (O#) nếu có; quyền ghi theo request_state đúng LOẠI;
        trạng thái theo kết quả tool."""
        from harness import tool_outcome
        from harness.planner_policy import exchange_window
        u = self.u_turn or {}
        reqs, asks = set(u.get("requests") or []), set(u.get("asks") or [])
        if self._addr_dispatched and not (reqs & {"exchange", "return"}) \
                and not any(self.reqs.has_active(k) for k in ("exchange", "return")):
            return []        # lượt này chỉ đổi địa chỉ (T01 đã xử lý): không đi qua hạn đổi trả / đọc chính sách không liên quan
        orders = self._customer_orders()
        if not orders:
            hits = knowledge.search(text, k=2)
            facts["policy"] = [{"chunk_id": h["chunk_id"], "text": h["text"][:600]} for h in hits]
            return ["policy_answer"] if hits else ["order_not_found"]
        # đơn đích: mã ứng viên khách nhắm (O#) trong lượt, hoặc target của yêu cầu đổi/trả còn hiệu lực; chỉ tự chọn khi khách
        # có ĐÚNG MỘT đơn. Nhiều đơn mà chưa rõ → hỏi khách đơn nào (không tự lấy đơn mới nhất / đơn khớp sản phẩm đang bàn).
        ref_oid = None
        for it in u.get("request_items") or []:
            t = self.reqs.refmap.get(it.get("target_ref")) if it.get("target_ref") else None
            if it["kind"] in ("exchange", "return", "change_order_address") and t and t.get("type") == "order":
                ref_oid = t["order_id"]
        if ref_oid is None:
            prev = next((r for r in reversed(self.reqs.items) if r["kind"] in ("exchange", "return") and r["status"] in ("open", "conditional")
                         and (r.get("target") or {}).get("type") == "order"), None)
            ref_oid = (prev or {}).get("target", {}).get("order_id") if prev else None
        unique = len(orders) == 1
        o = next((x for x in orders if ref_oid and x.get("order_id") == ref_oid), None) or (orders[0] if unique else None)
        if o is None:
            if (reqs & {"exchange", "return", "change_order_address"}) or any(self.reqs.has_active(k) for k in ("exchange", "return")) \
                    or "delivery_address" in asks:
                facts["which_orders"] = [{"order_id": x["order_id"], "product": product_name(x["sku"]) if x.get("sku") else None}
                                         for x in orders[-5:]]
                self._why("order_target_unresolved", "nhiều đơn, khách chưa nói rõ đơn nào → hỏi lại, không ghi")
                return ["ask_which_order"]
            return self._req_policy(text, facts)                      # hỏi chung về đổi trả, không gắn đơn nào
        wants_change = bool(reqs & {"exchange", "return"}) or any(self.reqs.has_active(k) for k in ("exchange", "return"))
        if wants_change and len({ln.get("sku") for ln in o.get("lines") or []}) > 1:
            # Giới hạn API BTC 11/2026: order.update chỉ nhận order_id, chưa có tham số chọn MỘT món trong đơn nhiều dòng →
            # không tự chọn món, không tự chia tiền hoàn, không nói đã đổi/trả một món; chuyển nhân viên xử lý đúng món.
            self._why("multi_line_order_change_limit", o["order_id"])
            facts["handoff"] = self._handoff(text, "khac")
            self.open_questions.append(self._record_view(text)[:200])
            self.outcome = "chuyen_may"
            return ["handoff"]
        od = o.get("created_on") or o.get("date")
        decision = exchange_window(o, self.today) if od else None
        if decision is not None:
            facts["exchange_policy"] = decision
        if decision is not None and decision["eligible"] is False:
            facts["old_order"] = {"order_id": o["order_id"], "product": self._order_products(o), "date": od}
            if not self.window_told:
                self.focus, self.focus_by = o["sku"], "memory"
            return ["WINDOW_PASSED"]
        kinds = reqs & {"exchange", "return"}
        active = [k for k in ("exchange", "return") if self.reqs.has_active(k)]
        kind = "return" if kinds == {"return"} else "exchange" if kinds == {"exchange"} else None
        if kinds == {"exchange", "return"} or (kind is None and len(active) == 2):
            self._why("exchange_return_conflict", "khách nói cả đổi và trả → hỏi rõ, không ghi")
            return ["ask_exchange_or_return"]
        if kind is None and len(active) == 1:
            kind = active[0]                           # yêu cầu còn hiệu lực từ lượt trước (vd lượt này chỉ đọc size)
        if kind is None:
            if "delivery_address" in asks:
                # CHỈ ĐỌC: địa chỉ của CHÍNH đơn này (bản ghi đơn trong cuộc hoặc order.status) — không đọc known.address của đơn khác.
                # Yêu cầu đổi địa chỉ có căn cứ đi dispatch T01, không vào nhánh đọc này.
                mine = next((x for x in self.orders_created if x["order_id"] == o["order_id"]), None)
                eta = (mine or {}).get("estimated_delivery") or o.get("estimated_delivery")
                facts["order"] = {"order_id": o["order_id"], "product": self._order_products(o),
                                  "address": (mine or {}).get("address") or o.get("address"),
                                  "estimated_delivery_ddmm": _ddmm(eta) if eta else None}
                return ["confirm_delivery_address"] if facts["order"]["address"] else self._order_status(facts)
        if decision is not None and decision["eligible"] is None:
            # 5.1: thiếu ngày nhận → CHƯA XÁC ĐỊNH (không coi là đủ điều kiện, không coi là quá hạn). Nói đúng phiên bản / số ngày theo
            # ngày tạo của CHÍNH đơn này; truy hồi tài liệu theo ngày đó (không theo bản hiện hành).
            self._why("exchange_window_undetermined", o["order_id"])
            facts["exchange_window"] = {"order_id": o["order_id"], "created_ddmm": _ddmm(od), "days": decision["days"],
                                        "version": decision["version"], "action": "trả hàng" if kind == "return" else "đổi hàng"}
            return ["exchange_window_info"]
        tgt = {"type": "order", "order_id": o["order_id"]}
        if kind == "return":
            key = (o["order_id"], "return", None)
            if key in self.updates_done:
                facts["update"] = self.updates_done[key]
                return ["order_updated"]
            req = self._req_ok("return", target=tgt, unique_target=unique)
            if not req:
                return self._blocked_goals("return", facts, None) or self._req_policy(text, facts)
            self.reqs.begin(req)
            args = dict(order_id=o["order_id"], action="return", reason="khach yeu cau tra hang")
        else:
            parent, ov = mt._parent(o["sku"])
            other = [s for s in find_products(text) if s != parent["sku"]]          # parser catalog: mẫu khác được nhắc
            size = (u.get("slots") or {}).get("size") or (self.pending_size if kind == "exchange" else None)
            if other:
                new_sku = find_variant(other[0], text, None, None) or other[0]
                action = "exchange_product"
            else:
                if not size:
                    if kind is None:
                        return self._req_policy(text, facts)                          # hỏi chung về đổi trả, không ghi
                    if self.updates_done:
                        facts["update"] = list(self.updates_done.values())[-1]
                        return ["order_updated"]
                    facts["current_variant"] = product_name(o["sku"])
                    return ["ask_new_size"]
                size = str(size).upper()
                if not ov or size == str(ov["size"]).upper():
                    facts["current_variant"] = product_name(o["sku"])
                    return ["ask_new_size"]
                self.pending_size = size
                new_sku = next((v["variant_sku"] for v in parent["variants"] if str(v["size"]).upper() == size and v["color"] == ov["color"]), None)
                if not new_sku:
                    return ["ask_variant"]
                action = "exchange_size"
            key = (o["order_id"], action, new_sku)
            if key in self.updates_done:
                facts["update"] = self.updates_done[key]
                return ["order_updated"]
            if kind is None:
                # khách HỎI về đổi (chưa yêu cầu): xem trước tồn kho + chính sách, xin xác nhận; không ghi
                facts["exchange_preview"] = {"order_id": o["order_id"], "new_variant": product_name(new_sku), "new_variant_sku": new_sku,
                                             "in_stock": self.tools.call("inventory.check", sku=new_sku).get("in_stock")}
                hits = knowledge.search("đổi size phí lần đầu", k=1)
                facts["policy"] = [{"chunk_id": h["chunk_id"], "text": h["text"][:600]} for h in hits]
                return ["exchange_offer"]
            req = self._req_ok("exchange", target=tgt, unique_target=unique, revision={"new_variant": new_sku})
            if not req:
                return self._blocked_goals("exchange", facts, None) or self._req_policy(text, facts)
            self.reqs.begin(req)
            args = dict(order_id=o["order_id"], action=action, new_variant_sku=new_sku)
        r = self.tools.call("order.update", **args)
        status = tool_outcome.classify({"name": "order.update", "args": args, "result": r})["status"]
        self.reqs.settle(req, status, {"order_id": o["order_id"], "action": key[1]})
        if status == "unresolved":
            self._why("order_update_unresolved", o["order_id"])
            return ["contract_error"]
        if r.get("error"):
            facts["order_error"] = r["error"]
            if r.get("restock_expected"): facts["restock_expected"] = r["restock_expected"]
            return ["out_of_stock" if "out_of_stock" in r["error"] else "order_failed"]
        self.updates_done[key] = public_view(r)
        facts["update"] = public_view(r)
        return ["order_updated"]
