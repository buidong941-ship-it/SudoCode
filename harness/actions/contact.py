from datetime import datetime, timedelta

from core.config import settings
from harness.call_brief import _ddmm
from harness.tools import mt, product_name


class ContactActions:
    def _plan_callback(self, when, facts):
        c = self.customer or {}
        dt = datetime.fromisoformat(when)
        reason = None
        while dt.date().isoformat() in mt.HOLIDAYS or dt.weekday() == 6:
            reason = f"ngày {_ddmm(dt.date().isoformat())} bên em nghỉ" if dt.date().isoformat() in mt.HOLIDAYS else "chủ nhật bên em nghỉ"
            dt += timedelta(days=1)
        at = dt.strftime("%Y-%m-%dT%H:%M")
        args = dict(customer_phone=c.get("phone") or self.phone, callback_at=at, note=f"hẹn gọi lại: {self.known.get('blocker') or ''}".strip())
        req = self._req_ok("callback")
        if not req:
            return ["defer_ack"]
        if settings.arch == "target":
            self.reqs.begin(req)
        r = self.tools.call("schedule.callback", **args)
        self._req_done("callback")
        from harness import tool_outcome
        st = tool_outcome.classify({"name": "schedule.callback", "args": args, "result": r})["status"]
        if settings.arch == "target":
            self.reqs.settle(req, st, {"callback_at": (r or {}).get("callback_at") if isinstance(r, dict) else None})
        if st != "confirmed_success":
            return ["contract_error"]          # G1: lịch hẹn chưa được tool xác nhận → không báo đã hẹn
        facts["callback"] = {**r, **({"moved_reason": reason} if reason else {}), "weekday": ["thứ hai", "thứ ba", "thứ tư", "thứ năm", "thứ sáu", "thứ bảy", "chủ nhật"][dt.weekday()],
                             "ddmm": _ddmm(dt.date().isoformat())}
        self.known["callback_requested"] = at
        self.outcome = self.outcome or "hen_goi_lai"
        return ["callback_scheduled"]

    def _handoff(self, text, reason):
        """Một nơi duy nhất gọi handoff.transfer (G3, FINAL 10/11). Ticket đã được tool xác nhận (queued) cho cùng lý do trong cuộc
        gọi này thì không tạo ticket mới mỗi lượt khách nói tiếp (trace 09/11: V3-093/097 hai ticket, RT-12 ba ticket)."""
        from harness import tool_outcome
        # 14/11 (GEN-T18, duyệt: theo trạng thái): cuộc gọi đã có ticket được tool xác nhận — DÙ khác lý do (y tế rồi khách đòi
        # gặp người) — thì không chuyển máy lần hai; báo lại ticket đang có (goal handoff đọc already_queued, contract đã cho phép).
        done = self.handoff_tickets.get(reason) or next(iter(self.handoff_tickets.values()), None)
        if done:
            self._why("handoff_already_queued", done["ticket_id"] + ("" if reason in self.handoff_tickets else f" (lý do mới: {reason})"))
            return {**done, "already_queued": True}
        brief = self._handoff_brief(text, reason)
        r = self.tools.call("handoff.transfer", brief=brief)
        if tool_outcome.ok({"name": "handoff.transfer", "args": {}, "result": r}):
            self.handoff_tickets[reason] = {"ticket_id": r["ticket_id"], "status": r["status"]}
        return r

    def _handoff_brief(self, text, reason):
        c = self.customer or {}
        self._mark_sensitive(text, reason)
        view = self._record_view(text)
        conv = " / ".join(h["text"] for h in self._history_view(self.history[-6:])) or view
        fallback = f"Khách {c.get('name') or ''} ({self.call_name}): {conv}"[:780].ljust(20, ".")
        from core.llm.summarizer import summarize
        hist = self._history_view(self.history + [{"role": "customer", "text": text}])
        text = view
        s = summarize("handoff", {**self._summary_facts(), "ly_do_chuyen": reason, "cau_khach_vua_hoi": text}, hist,
                      self.seen_money | {v for v in self.known.values() if isinstance(v, int)}, self.gen.backend, 800)
        self.last_sentiment = (s or {}).get("sentiment")
        name = product_name(self.focus) if self.focus else "sản phẩm khách quan tâm"
        task = getattr(self, "handoff_task", None)
        if not task and getattr(self, "ext_cancelled", None):
            # v6p9b: chuyển nhân viên SAU khi đã hủy bằng order.cancel trong cuộc → brief nêu rõ đơn đã hủy (không để nhân viên hiểu
            # là yêu cầu hủy còn chờ)
            task = {"action": "cancel_confirm", "order_id": self.ext_cancelled[-1], "evidence": text[:160], "already_cancelled_by_tool": True}
        next_action = ("Tiếp nhận yêu cầu " + {"cancel": "hủy đơn", "exchange": "đổi hàng", "return": "trả hàng",
                                                "amend_lines": "sửa món trong đơn vừa tạo (đơn chưa thay đổi)",
                                                "cancel_confirm": "xác nhận lại với khách việc hủy đơn (đơn ĐÃ hủy bằng order.cancel)"}.get(
            task.get("action"), "hỗ trợ") + ": " + str(task) + "; kiểm tra và xử lý, sau đó thông báo kết quả cho khách") if task else \
            "Xử lý nội dung khách vừa yêu cầu: " + text
        return {"customer_phone": c.get("phone") or self.phone, "customer_name": c.get("name"), "customer_id": c.get("customer_id"),
                "channel": self.channel if self.channel in ("hotline", "chat_fanpage", "zalo_oa") else "other",
                "escalation_reason": reason, "escalation_reason_detail": text,
                "conversation_summary": s["summary"] if s else fallback,
                "summary_source": s["source"] if s else "template",
                "product_advised": self.focus or self.known.get("product_advised"),
                "price_quoted_vnd": (self.quote or {}).get("final_price_vnd") or self.known.get("price_quoted_vnd"),
                "facts_confirmed": {k: v for k, v in self.known.items() if k != "self_name"},
                "open_questions": list(dict.fromkeys([text] + ((s or {}).get("open_questions") or []))),
                "sentiment": (s or {}).get("sentiment") or "binh_thuong",
                "next_action": next_action,
                "history_refs": [self.session_id], "generated_at": datetime.now().isoformat(timespec="seconds")}
