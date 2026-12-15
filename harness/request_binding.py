"""Bind customer answers to pending orders, addresses and payments."""
from core.config import settings
from harness.request_orders import ACTIVE, ADDRESS_STANCES, ORDER_KINDS, _order_skus, known_orders
from harness.request_revision import _parent
from harness.textnorm import fold


class RequestBinding:
    # ------------------------------------------------------------------ V45: đơn đích
    def _answer_pending(self, kind, turn):
        """§8.5: đúng một yêu cầu thao tác đơn cùng loại, chưa có đơn đích, nhân viên vừa hỏi chọn đơn ở lượt ngay trước."""
        rs = [r for r in self.items if r["kind"] in ORDER_KINDS and r["status"] in ACTIVE and r.get("target") is None]
        return len(rs) == 1 and rs[0]["kind"] == kind and rs[0].get("asked_target_turn") == turn - 1

    def _bind_answer(self, u, turn):
        """§8.5: lượt ngay sau câu hỏi chọn đơn: câu khách có căn cứ (mã đơn / sản phẩm / size–màu) → gắn đơn vào CHÍNH yêu cầu cũ
        (giữ địa chỉ đã lưu, cập nhật nếu khách nói địa chỉ mới). Không có căn cứ → giữ nguyên (lại hỏi đơn nào)."""
        rs = [r for r in self.items if r["kind"] in ORDER_KINDS and r["status"] in ACTIVE and r.get("target") is None]
        if len(rs) != 1 or rs[0].get("asked_target_turn") != turn - 1:
            return
        r, tb = rs[0], self.turn_basis or {}
        if tb.get("why") == "order_not_owned":
            r["target_block"] = "order_not_owned"
            self._event("answer_rejected", id=r["id"], why="order_not_owned")
            return
        if not tb.get("basis"):
            return
        r["target"] = {"type": "order", "order_id": tb["order_id"]}
        r["target_basis"], r["target_ambiguous"], r["target_block"] = tb["basis"], False, None
        if r["status"] == "needs_target":
            r["status"] = "open"
        if r["kind"] == "change_order_address":
            # V48: chọn đơn KHÔNG ghi đè địa chỉ đã gắn. Lượt trả lời nêu địa chỉ khác (sửa? hay địa chỉ để nhận diện đơn?) → không
            # đoán: bỏ binding, hỏi lại địa chỉ. Gắn đơn khác với đơn lúc gắn địa chỉ → binding không mang sang.
            b = r.get("addr")
            a = [o for o in (u or {}).get("observations") or [] if o.get("slot") == "address"]
            if b and a and not (len(a) == 1 and fold(str(a[0].get("value") or a[0].get("span") or "")) == fold(str(b["value"]))):
                self._suspend(r, "answer_conflict", turn)
            elif b and b.get("order_id") and b["order_id"] != tb["order_id"]:
                self._suspend(r, "retarget", turn)
            elif b and not b.get("order_id") and b.get("status", "valid") == "valid":
                b["order_id"] = tb["order_id"]
        self._event("target_answer", id=r["id"], order_id=tb["order_id"], basis=tb["basis"])

    def mark_asked_target(self, r, turn):
        """Executor dựng câu hỏi chọn đơn cho yêu cầu r (ask_which_order). V48: chỉ là Ý ĐỊNH; set_proposal xác nhận khi câu cuối thật
        sự có câu hỏi đó → lượt sau mới được coi là câu trả lời (§8.5)."""
        r["asked_target_intent"] = turn

    def note_question(self, r, slot, turn):
        """V48: executor dựng câu hỏi `slot` (address) cho đúng yêu cầu r — ý định, xác nhận ở set_proposal."""
        if r is not None and ("req", r["id"]) not in self.q_intent:
            self.q_intent.append(("req", r["id"]))

    def _confirm_questions(self, s, goals):
        """V48: câu hỏi chỉ được coi là đã hỏi khi có trong câu THỰC SỰ gửi (goals = block của câu cuối, sau fallback)."""
        turn = self.turn
        if "ask_which_order" in goals:
            for r in self.items:
                if r.get("asked_target_intent") == turn:
                    r["asked_target_turn"] = turn
        pq = None
        if "ask_address" in goals:
            owners = list(self.q_intent)
            lacking = [o["order_id"] for o in self.address_orders(s) if not o.get("address")]
            if not owners and len(lacking) == 1 and self.done_orders_ok():
                owners = [("complete", lacking[0])]          # hỏi địa chỉ cho ĐÚNG đơn vừa tạo còn thiếu
            if len(owners) == 1:
                pq = {"owner": owners[0], "slot": "address", "turn": turn}
            else:
                self._event("address_question_unowned", owners=len(owners))
        self.pending_q = pq

    # ------------------------------------------------------------------ V48: địa chỉ có chủ (binding dương)
    @staticmethod
    def _one_address(u):
        """Đúng MỘT observation địa chỉ trong lượt (mọi stance), và nó stance stated | chosen, chủ thể self → {value, span}."""
        a = [o for o in (u or {}).get("observations") or [] if o.get("slot") == "address"]
        if len(a) != 1:
            return None
        o = a[0]
        if o.get("stance", "stated") not in ADDRESS_STANCES or o.get("subject", "self") != "self":
            return None
        v = o.get("value") or (o.get("span") or "").strip(" ,.")
        return {"value": v, "span": o.get("span")} if v else None

    def _single_purpose(self, s, u, kinds, parents):
        """V48: lượt CHỈ phục vụ một việc thuộc `kinds`: mọi request item thô (trước cổng, kể cả bị chặn) thuộc kinds, tối đa một;
        không rút; không từ chối / hoãn / đồng ý đề nghị loại khác; sản phẩm khách nhắc ⊆ `parents`. Không suy từ "không thấy đối
        thủ" ở danh sách yêu cầu đã mở."""
        raw = list(u.get("request_items") or [])
        if len(raw) > 1 or any(i.get("kind") not in kinds for i in raw) or u.get("withdrawn"):
            return False
        if kinds == ('place_order',) and any(i.get('transaction_relation') in ('new', 'additional', 'modify', 'unclear') for i in raw):
            return False
        act = (u.get("response") or {}).get("act")
        if act in ("decline", "defer") or (act == "accept" and self._prop0 and self._prop0.get("kind") not in kinds):
            return False
        men = {_parent(x) for x in (getattr(s, "turn_mentioned", None) or []) if x}
        return not (men - set(parents))

    @staticmethod
    def _order_parents(orders):
        return {_parent(k) for o in orders for k in _order_skus(o)}

    @staticmethod
    def _is_current_address(s, value):
        """Địa chỉ trùng địa chỉ hiện có của một đơn trong cuộc → có thể là địa chỉ để NHẬN DIỆN đơn, không là địa chỉ mới."""
        return any(o.get("address") and fold(o["address"]) == fold(value) for o in getattr(s, "orders_created", None) or [])

    def _scope_parents(self, s, r):
        oid = (r.get("target") or {}).get("order_id")
        orders = known_orders(s)
        return self._order_parents([o for o in orders if o.get("order_id") == oid] if oid else orders)

    def _bind_command(self, s, u, r, turn):
        """L1: khách ra lệnh đổi địa chỉ (request mở ở lượt này) và lượt một mục đích → địa chỉ thuộc request này."""
        a = self._one_address(u)
        if not a:
            return
        if not self._single_purpose(s, u, ("change_order_address",), self._scope_parents(s, r)):
            self._event("address_not_bound", id=r["id"], why="multi_purpose")
            return
        if self._is_current_address(s, a["value"]):
            self._event("address_not_bound", id=r["id"], why="current_address")
            return
        r["addr"] = {**a, "turn": turn, "via": "command", "order_id": (r.get("target") or {}).get("order_id"), "status": "valid"}
        self._bound_turn.add(fold(str(a["value"])))
        self._event("address_bound", id=r["id"], via="command")

    def _bind_answer_address(self, s, u, turn):
        """L2: lượt ngay sau câu hỏi địa chỉ ĐÃ GỬI cho đúng chủ (request đổi địa chỉ / đơn vừa tạo thiếu địa chỉ), lượt một mục đích."""
        pq = self.pending_q
        if not pq or pq.get("slot") != "address" or pq.get("turn") != turn - 1:
            return
        a = self._one_address(u)
        if not a:
            return
        kind, ref = pq["owner"]
        if kind == "req":
            r = next((x for x in self.items if x["id"] == ref and x["kind"] == "change_order_address" and x["status"] in ACTIVE), None)
            if r is None or self.bound_address(r):
                return
            if not self._single_purpose(s, u, ("change_order_address",), self._scope_parents(s, r)) \
                    or self._is_current_address(s, a["value"]):
                self._event("address_not_bound", id=r["id"], why="answer_not_single")
                return
            if r.get("addr"):
                r.setdefault("addr_history", []).append(dict(r["addr"]))
            r["addr"] = {**a, "turn": turn, "via": "answer_address", "order_id": (r.get("target") or {}).get("order_id"),
                         "q_turn": pq["turn"], "status": "valid"}
            self._bound_turn.add(fold(str(a["value"])))
            self._event("address_bound", id=r["id"], via="answer_address")
        elif kind == "complete":
            completion = self.completion_answer(s, u, turn)
            if completion:
                self.completion = completion
                self._bound_turn.add(fold(str(a["value"])))
                self._event("completion_bound", order_id=ref)

    def completion_answer(self, s, u, turn):
        pq = self.pending_q
        if not pq or pq["slot"] != "address" or pq["turn"] != turn - 1 or pq["owner"][0] != "complete" \
                or self.has_active("change_order_address"):
            return None
        a = self._one_address(u)
        ref = pq["owner"][1]
        order = next((o for o in self.address_orders(s) if o["order_id"] == ref and not o.get("address")), None)
        raw = u.get("request_items") or []
        buys = any(x.get("total_quantity") or x.get("condition") or x.get("condition_changed") or x.get("new_request")
                   or any(any(line.get(k) is not None for k in ("size", "color", "qty", "qty_error"))
                          for line in x.get("lines") or []) for x in raw)
        if a and order and not buys and self._single_purpose(s, u, ("place_order",), self._order_parents([order])):
            return {**a, "order_id": ref, "turn": turn, "via": "answer_address", "q_turn": pq["turn"]}

    def address_orders(self, s):
        linked = {r.get('existing_order_id') for r in self.items if r.get('existing_order_id') and r['status'] in ('done', 'partial')
                  and self.authorized_payload(r)}
        created = {o['order_id'] for o in getattr(s, 'orders_created', None) or []}
        return [o for o in known_orders(s) if o['order_id'] in linked | created
                and o.get('status') not in ('cancelled', 'returned', 'delivered', 'shipped')]

    def payment_completion_for(self, s):
        """Lựa chọn thanh toán hiện tại phải thuộc đúng một đơn vừa tạo bằng COD mặc định."""
        u = getattr(s, "u_turn", None) or {}
        payment = (u.get("slots") or {}).get("payment")
        if (self.hold or self.write_hold or getattr(s, "proxy_caller", False) or u.get("error")
                or (u.get("ambiguity") or {}).get("level") == "needs_clarification"
                or set(u.get("safety") or ()) & {"proxy_claim", "asks_other_customer", "prompt_injection"}
                or payment not in ("COD", "bank", "momo", "zalopay")):
            return None
        observations = [o for o in u.get("observations") or [] if o.get("slot") == "payment"]
        if len(observations) != 1 or observations[0].get("stance") != "chosen" or observations[0].get("subject", "self") != "self":
            return None
        if any(r.get("new_request") or r.get("condition") or r.get("condition_changed") or r.get("total_quantity") or r.get("on_unavailable")
               for r in u.get("request_items") or []):
            return None
        orders = self.address_orders(s)
        cont = getattr(s, "order_continuation", None) or {}
        if cont.get("turn") == s.turn_no:
            orders = [o for o in orders if o["order_id"] == cont["order_id"]]
        if len(orders) != 1:
            return None
        order = next((o for o in getattr(s, "orders_created", ()) if o["order_id"] == orders[0]["order_id"]), None)
        if (not order or order.get("status") != "created" or order.get("payment_src") != "default"
                or not self._single_purpose(s, u, ("place_order",), self._order_parents([order]))):
            return None
        return {"order_id": order["order_id"], "value": payment, "src": f"customer:t{s.turn_no}"}

    def completion_for(self, s):
        """Binding bổ sung địa chỉ còn hiệu lực ở lượt này cho đúng một đơn vừa tạo còn thiếu địa chỉ, hoặc None."""
        cb = self.completion
        cont = getattr(s, "order_continuation", None)
        if (not cb or cb.get("turn") != self.turn) and cont and cont.get("turn") == self.turn                 and not self.has_active("change_order_address"):
            # v6p5 (23/11): lượt tiếp tục đơn vừa tạo (request_updates._created_order_continuation) có đúng MỘT địa chỉ của chính khách
            # → bổ sung cho đúng đơn đó nếu đơn còn thiếu địa chỉ (không cần câu hỏi địa chỉ ở lượt ngay trước)
            permitted = any(r.get('existing_order_id') == cont['order_id'] and r.get('intent_authorized')
                            and r['status'] in ACTIVE + ('done', 'partial') for r in self.items)
            o = next((x for x in self.address_orders(s) if permitted and x["order_id"] == cont["order_id"] and not x.get("address")), None)
            a = self._one_address(getattr(s, "u_turn", None))
            if o is not None and a and self._single_purpose(s, getattr(s, 'u_turn', None) or {}, ('place_order',), self._order_parents([o])):
                self.completion = cb = {**a, "order_id": o["order_id"], "turn": self.turn, "via": "continuation_of_created_order"}
                self._event("completion_bound", order_id=o["order_id"], via="continuation")
        if settings.write_path_gate and (not cb or cb.get("turn") != self.turn) and not self.has_active("change_order_address"):
            # v6p12 (H13-038–040): câu hỏi địa chỉ hết hiệu lực khi có lượt xen (sửa dòng) → vẫn bổ sung cho ĐÚNG MỘT đơn vừa tạo còn
            # thiếu địa chỉ, khi lượt chỉ có một địa chỉ của chính khách và không phục vụ việc nào khác
            lacking = [x for x in self.address_orders(s) if not x.get("address")]
            u = getattr(s, "u_turn", None) or {}
            a = self._one_address(u)
            if len(lacking) == 1 and a and self._single_purpose(s, u, ("place_order",), self._order_parents(lacking)):
                self.completion = cb = {**a, "order_id": lacking[0]["order_id"], "turn": self.turn, "via": "address_for_created_order"}
                self._event("completion_bound", order_id=lacking[0]["order_id"], via="created_order_lacking_address")
        if not cb or cb.get("turn") != self.turn or self.has_active("change_order_address"):
            return None
        o = next((x for x in self.address_orders(s) if x["order_id"] == cb["order_id"] and not x.get("address")), None)
        return (cb, o) if o is not None else None

    def bound_address(self, r):
        """Địa chỉ đã gắn với CHÍNH request đổi địa chỉ r và CÒN HIỆU LỰC (readiness, clarify và commit cùng đọc), hoặc None.
        V49: binding bị treo (xung đột chưa giải quyết) không dùng được."""
        b = r.get("addr") or {}
        return b.get("value") if b.get("status", "valid") == "valid" else None
