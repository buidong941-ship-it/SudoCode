import re

from core.config import settings
from harness.call_brief import _ddmm
from core.llm.generator import question_slot
from harness.textnorm import fold
from harness.tools import mt, product_name


class OrderActions:
    def _plan_order(self, text, facts):
        from harness.agent import order_qty

        if settings.arch == "target":
            return self._plan_order_target(text, facts)
        c = self.customer or {}
        items = list(self.cart) or ([self.focus] if self.focus else [])
        if not items:
            return ["ask_product"]
        resolved = []
        for sku in items:
            r = self._resolve_variant(sku, text)
            p, v = mt._parent(r)
            if p and p["variants"] and not v:
                facts["need_variant_for"] = product_name(sku)
                return ["ask_variant"]
            resolved.append(r)
        new = [s for s in resolved if not any(s in (o.get("skus") or [o["sku"]]) for o in self.orders_created)]
        if not new:
            o = self.orders_created[-1]
            facts["order"] = {"order_id": o["order_id"], "total_vnd": o["total_vnd"], "estimated_delivery": o.get("estimated_delivery"),
                              "estimated_delivery_ddmm": _ddmm(o["estimated_delivery"]) if o.get("estimated_delivery") else None,
                              "payment": self.known.get("payment", "COD"), "address": self.known.get("address"),
                              "items": [product_name(s) for s in (o.get("skus") or [o["sku"]])]}
            return ["order_exists"]
        target = settings.arch == "target"
        wants_old = bool(((self.u_turn or {}).get("refs") or {}).get("previous_address")) if target \
            else bool(re.search(r"(dia chi cu|cho cu|nhu cu)", fold(text)))
        if not self.known.get("address") and self.expired.get("address") and wants_old:
            if self.old_addr_asked:
                self.known["address"] = self.expired["address"]
            else:
                self.old_addr_asked = True
                facts["old_address"] = self.expired["address"]
                return ["confirm_old_address"]
        payment = self.known.get("payment", "COD")
        # đích (BTC 11/2026): basket của get_quote không phân định đúng AIR-2ND-50 → giá đơn lấy từ pricing.quote_order;
        # get_quote (không basket) chỉ cho thông tin từng mẫu (tên, tồn kho, KM của một máy)
        quotes = [self._quote(s, "chosen", basket=None if target else [x for x in new if x != s]) for s in new]
        # E04 (ORDER_QTY): chỉ áp số lượng khi chốt đúng 1 SKU; nhiều SKU thì mỗi SKU 1 cái như cũ
        qty = 1
        if settings.order_qty and len(new) == 1 and target:
            # đích: số lượng từ observation có căn cứ, chỉ khi nói cùng hoặc sau lượt mở yêu cầu đặt hàng đang hiệu lực
            act = next((r for r in reversed(self.reqs.items) if r["kind"] == "place_order" and r["status"] in ("open", "conditional")), None)
            if act and self.qty_obs and self.qty_obs[0] >= act["turn"] and 1 <= self.qty_obs[1] <= 20:
                qty = self.qty_obs[1]
                self.known["qty"] = qty
        elif settings.order_qty and len(new) == 1:
            said = [text] + [h["text"] for h in reversed(self.history[-8:]) if h.get("role") == "customer"]
            qty = order_qty(said) or 1
            if qty > 1:
                self.known["qty"] = qty
        total = sum(q["final_price_vnd"] or 0 for q in quotes) * qty
        if any(q.get("in_stock") is False for q in quotes):
            bad = next(q for q in quotes if q.get("in_stock") is False)
            facts["quote"], facts["restock_expected"] = bad, bad.get("restock_expected")
            return ["out_of_stock"]
        if settings.planner_selector != "rules":
            if not self.known.get("address"):
                return ["ask_address"]
            if not self.known.get("payment"):
                return ["ask_payment"]
        cod_before = sum(o.get("total_vnd") or 0 for o in self.orders_created if o.get("payment") == "COD")
        if payment == "COD" and total + cod_before > 10_000_000:
            total += cod_before
            facts["cod_total_vnd"] = total; facts["cart"] = {"items": [{"name": q["name"], "final_price_vnd": q["final_price_vnd"]} for q in quotes], "total_vnd": total}
            return ["cod_limit"]
        self._req_total = total
        rev = {"units": [[q["sku"], q["final_price_vnd"]] for q in quotes], "qty": qty}
        req = self._req_ok("place_order", target={"type": "product", "skus": tuple(resolved)}, total=total,
                           in_stock=all(q.get("in_stock") is True for q in quotes), revision=rev)
        if not req:
            if target and len(quotes) == 1:
                facts.setdefault("quote", quotes[0])          # đổi giá / biến thể / số lượng: báo lại đúng giá hiện tại
            return self._blocked_goals("place_order", facts, ["confirm_order"]) if target else ["confirm_order"]
        self._req_done("place_order")
        if target:
            self.reqs.begin(req)
        goals = self._create_orders(quotes, new, qty, payment, facts, c)
        if target:
            st = "confirmed_success" if "order_created" in goals else "partial" if "order_partial" in goals \
                else "unresolved" if "order_unresolved" in goals else "confirmed_failure"
            self.reqs.settle(req, st, {"orders": [o["order_id"] for o in self.orders_created if o["sku"] in new]})
        return goals

    # ------------------------------------------------------------------ đích: executor đặt hàng lấy đối tượng từ YÊU CẦU (11/11)
    def _target_variant(self, sku, text):
        """Biến thể cho đối tượng của yêu cầu: size/màu khách nói TRONG LƯỢT này thắng biến thể cũ (ref sản phẩm ở mức cha,
        hoặc biến thể của đề nghị đã nêu); còn lại theo size/màu đã biết (parser find_variant)."""
        p, v = mt._parent(sku)
        said = (self.u_turn or {}).get("slots") or {}
        if p and v and (("size" in said and str(said["size"]).upper() != str(v.get("size")).upper())
                        or ("color" in said and said["color"] != v.get("color"))):
            sku = p["sku"]
        out = self._resolve_variant(sku, text)
        asked = self.asked_variants.get(p["sku"]) if p else None
        if p and out == p["sku"] and asked and len(asked) == 1 and not ({"size", "color"} & set(said)):
            out = next(iter(asked))
            self.used_asked_variant = out
        return out

    def _note_asked_variant(self):
        """Biến thể khách hỏi trong lượt (asked_attrs): khớp đúng MỘT biến thể của mẫu khách nêu / đang bàn → ghi cho cuộc gọi."""
        if not (self.u_turn or {}).get("asked_attrs"):
            return
        from harness import variant_gate as VG
        for sku in dict.fromkeys([*(self.turn_mentioned or []), self.focus]):
            p, _ = mt._parent(sku) if sku else (None, None)
            if not p or not p.get("variants"):
                continue
            size, color = VG._asked_value(self, "size", p), VG._asked_value(self, "color", p)
            hits = [x["variant_sku"] for x in p["variants"] if (size is None or str(x.get("size")) == str(size))
                    and (color is None or x.get("color") == color)]
            if (size is not None or color is not None) and len(hits) == 1:
                self.asked_variants.setdefault(p["sku"], set()).add(hits[0])

    def _pay_terms(self):
        """Thanh toán / địa chỉ sẽ ghi vào đơn KÈM NGUỒN (5.4/9.2): customer:tN | memory | default."""
        out = {}
        for k, default in (("payment", "COD"), ("address", None)):
            if self.known.get(k):
                out[k] = {"value": self.known[k], "src": self.known_src.get(k, "memory")}
            elif default:
                out[k] = {"value": default, "src": "default"}
        return out

    def _order_overlap(self, resolved):
        """Holdout mục 2 (duyệt 12/11): đơn đã tạo trong cuộc có CÙNG tập sản phẩm (`same`) hoặc CHỨA một phần sản phẩm của lựa
        chọn mới (`overlap`, so ở mức sản phẩm cha). → (đơn | None, quan hệ). Trước đây chỉ bắt `same`, nên đơn sau chứa lại sản
        phẩm đã đặt ở đơn trước bị tạo trùng (V3-058)."""
        from harness.request_state import _parent as par
        want = {par(x) for x in resolved}
        owned = [(o, {par(x) for x in (o.get("skus") or [o["sku"]])}) for o in reversed(self.orders_created)]
        same = next((o for o, have in owned if have == want), None)
        if same is not None:
            return same, "same"
        part = next((o for o, have in owned if have & want), None)
        return (part, "overlap") if part is not None else (None, None)

    def _ask_overlap_order(self, r, dup, resolved, facts):
        """Lựa chọn mới chứa sản phẩm đã có trong đơn vừa tạo: không ghi, giữ yêu cầu (parked) và hỏi khách có đặt thêm đơn gồm
        cả sản phẩm đó không. Khách đồng ý (đề nghị additional) thì mới tạo; không tự bỏ dòng trùng."""
        from harness.request_state import _parent as par
        have = {par(x) for x in (dup.get("skus") or [dup["sku"]])}
        overlap = [x for x in resolved if par(x) in have]
        self.reqs.park(r, "overlaps_existing_order")
        self._why("duplicate_order_check", f"{r['id']} chứa sản phẩm đã có trong đơn {dup['order_id']} → hỏi, không ghi")
        facts["additional_order"] = {"products": [product_name(x) for x in resolved], "order_id": dup["order_id"],
                                     "overlap": [product_name(x) for x in overlap]}
        facts["proposal"] = {"skus": tuple(resolved), "names": [product_name(x) for x in resolved], "additional": True}
        return self._order_exists_goals(dup, facts) + ["ask_additional_order"]

    def _order_exists_goals(self, o, facts):
        facts["order"] = {"order_id": o["order_id"], "total_vnd": o.get("total_vnd"), "estimated_delivery": o.get("estimated_delivery"),
                          "estimated_delivery_ddmm": _ddmm(o["estimated_delivery"]) if o.get("estimated_delivery") else None,
                          "payment": o.get("payment"), "address": o.get("address"),
                          "items": [product_name(s) for s in (o.get("skus") or [o["sku"]])]}
        return ["order_exists"]

    def _ask_product_target(self, r, facts):
        """Yêu cầu đặt hàng chưa rõ đối tượng (ref sai / không ref mà mơ hồ): KHÔNG ghi. Một ứng viên → xin xác nhận ĐÚNG sản
        phẩm đó (đề nghị có đối tượng); nhiều → hỏi chọn; không có → hỏi sản phẩm."""
        from harness.request_state import _parent as par
        cands = list(dict.fromkeys(par(x) for x in list(self.turn_mentioned) + ([self.focus] if self.focus else []) + list(self.cart) if x))[:3]
        self._why("order_target_unresolved", f"{r['id']}: {r['status']}, {len(cands)} ứng viên")
        if len(cands) == 1:
            facts["proposal"] = {"skus": (cands[0],), "names": [product_name(cands[0])]}
            return ["confirm_order"]
        if cands:
            facts["which_products"] = [product_name(x) for x in cands]
            return ["ask_which_product"]
        return ["ask_product"]

    def _plan_order_target(self, text, facts):
        """Đặt hàng trên cấu hình đích (mục 4.1/4.2/9.1): chọn đúng MỘT yêu cầu còn hiệu lực; đối tượng = target của yêu cầu
        (hoặc lựa chọn không mơ hồ khi yêu cầu không có ref) — KHÔNG đọc cart/focus làm payload; tồn kho / báo giá chỉ cho đối tượng
        đó; ghi bằng chính request ID; giỏ / mẫu đang bàn / known không liên quan không đổi payload."""
        from harness.request_state import RequestState, _parent as par
        c = self.customer or {}
        r, why = self.reqs.select("place_order")
        if r is None:
            if why == "multi_request":
                act = self.reqs.active("place_order")
                skus = tuple(dict.fromkeys(par(s) for x in act for s in ((x.get("target") or {}).get("skus") or ())))
                self._why("request_multi", ", ".join(x["id"] for x in act) + ": nhiều yêu cầu đặt hàng khác đối tượng → hỏi, không gộp")
                if len(skus) < 2:
                    return ["ask_which_product"] if skus else ["ask_product"]
                facts["multi_request"] = {"products": [product_name(s) for s in skus]}
                facts["proposal"] = {"skus": skus, "names": [product_name(s) for s in skus]}
                # giá khi lên CHUNG một đơn (quote_order phân bổ KM theo đơn vị) đọc cho khách trước khi xin xác nhận: đồng ý lượt sau
                # mới đúng nội dung đã nghe (revision của đề nghị = báo giá này)
                oq = self._quote_order([{"sku": x, "qty": 1} for x in skus])
                if oq is not None:
                    facts["cart"] = self._cart_facts(oq)
                    return ["cart_total", "ask_multi_request"]
                return ["ask_multi_request"]
            if why in ("ambiguous_turn", "understanding_error", "input_truncated"):
                return ["ask_repeat"]
            self._req_why = why
            self._why("request_blocked", f"place_order: {why}")
            if self.orders_created:
                return self._order_exists_goals(self.orders_created[-1], facts)
            sel = RequestState.unambiguous_selection(self)
            if sel:
                facts["proposal"] = {"skus": sel, "names": [product_name(x) for x in sel]}
            return ["confirm_order"]
        if r["status"] == "needs_target" or r["target"] is None:
            sel = None if r["status"] == "needs_target" else RequestState.unambiguous_selection(self, r.get("inherit"))
            if sel is None:
                return self._ask_product_target(r, facts)
            skus, picked = tuple(sel), True
        else:
            skus, picked = tuple(r["target"]["skus"]), False
        resolved = []
        for sku in skus:
            rv = self._target_variant(sku, text)
            p, v = mt._parent(rv)
            if p and p["variants"] and not v:
                facts["need_variant_for"] = product_name(sku)
                return ["ask_variant"]
            resolved.append(rv)
        if not r.get("additional"):
            dup, rel = self._order_overlap(resolved)
            if dup is not None and rel == "overlap":
                return self._ask_overlap_order(r, dup, resolved, facts)
            if dup is not None:
                u = self.u_turn or {}
                completes = bool(set(u.get("slots") or {}) & {"address", "payment"}) or bool((u.get("refs") or {}).get("previous_address"))
                if completes:
                    # khách đọc thêm thông tin cho ĐƠN VỪA ĐẶT cùng tập sản phẩm: là hoàn tất đơn đó, không tạo đơn mới
                    self.reqs.settle(r, "confirmed_success", {"continuation_of": dup["order_id"]})
                    self._why("order_continuation", f"{r['id']} → {dup['order_id']}")
                    return self._order_exists_goals(dup, facts)
                # cùng sản phẩm với đơn đã tạo mà không có thông tin bổ sung: có thể là xác nhận lặp hoặc đặt THÊM một đơn — hợp đồng
                # chưa phân biệt được → không ghi, hỏi rõ; khách đồng ý thì mới tạo (không chặn hẳn yêu cầu đặt thêm hợp lệ)
                self.reqs.park(r, "same_products_as_existing_order")
                self._why("duplicate_order_check", f"{r['id']} trùng sản phẩm đơn {dup['order_id']} → hỏi đặt thêm, không ghi")
                facts["additional_order"] = {"products": [product_name(x) for x in resolved], "order_id": dup["order_id"]}
                facts["proposal"] = {"skus": tuple(resolved), "names": [product_name(x) for x in resolved], "additional": True}
                return self._order_exists_goals(dup, facts) + ["ask_additional_order"]
        facts["proposal"] = {"skus": tuple(resolved), "names": [product_name(x) for x in resolved]}
        quotes = [self._quote(s, "chosen") for s in resolved]
        qty = 1
        if settings.order_qty and len(resolved) == 1 and self.qty_obs and self.qty_obs[0] >= r["turn"] and 1 <= self.qty_obs[1] <= 20:
            qty = self.qty_obs[1]                     # số lượng từ observation có căn cứ, nói cùng / sau lượt mở yêu cầu
            self.known["qty"] = qty
        goals = self._order_target(facts, c, r, resolved, quotes, qty, self._pay_terms(), unique=picked)
        parked = self.reqs.parked_now("place_order")
        if parked and not any(question_slot([g], facts) for g in goals):
            names = [self.reqs._target_name(x["target"]) for x in parked if x.get("target")]
            if names:
                facts["parked_request"] = {"products": names}
                goals = goals + ["ask_parked_request"]
        return goals

    # ------------------------------------------------------------------ BTC 11/2026: đơn nhiều đơn vị trên cấu hình đích
    @staticmethod
    def _order_products(o):
        """Tên MỌI sản phẩm của một đơn (BTC 11/2026: đơn nhiều dòng có `lines`; trường `sku` cấp đơn chỉ là dòng đầu)."""
        skus = [ln.get("sku") for ln in o.get("lines") or [] if ln.get("sku")] or list(o.get("skus") or []) \
            or ([o["sku"]] if o.get("sku") else [])
        return ", ".join(dict.fromkeys(product_name(s) for s in skus)) or None

    def _cart_facts(self, oq):
        """Giỏ theo TỪNG đơn vị từ pricing.quote_order (hai máy cùng SKU có thể khác giá) — không nhân một giá cho số lượng."""
        from harness.agent import STACKABLE_SKIP

        names = {x["promo_code"]: x["name"] for x in mt.PROMOS}
        items = [{"sku": u["sku"], "name": product_name(u["sku"]), "final_price_vnd": u["final_price_vnd"],
                  "promo_names": [names.get(a["promo_code"], a["promo_code"]) for a in u.get("applied_promos") or []
                                  if a.get("promo_code") not in STACKABLE_SKIP]} for u in oq["units"]]
        return {"items": items, "total_vnd": oq["total_vnd"], "budget_vnd": self.known.get("budget_vnd")}

    def _quote_order(self, lines):
        """Một nguồn báo giá cho đơn (BTC pricing.quote_order). → (result | None). Response hỏng → None (không đoán giá)."""
        from harness import tool_outcome
        c = self.customer or {}
        phone = c.get("phone") or self.phone or getattr(self, "contact_phone", None)
        r = self.tools.call("pricing.quote_order", lines=lines, customer_phone=phone, address=self.known.get("address"))
        if not tool_outcome.ok({"name": "pricing.quote_order", "args": {"lines": lines}, "result": r}):
            self._why("quote_order_invalid", str((r or {}).get("error") if isinstance(r, dict) else "no_response")[:40])
            return None
        return r

    def _order_target(self, facts, c, r, resolved, quotes, qty, terms, unique=False):
        """Tạo đơn trên cấu hình đích theo hợp đồng BTC 11/2026, cho ĐÚNG yêu cầu r (đã select/resolve):
        - giá / phân bổ KM / tổng lấy từ pricing.quote_order (từng đơn vị), không tự tính lại công thức KM;
        - tồn kho theo SỐ LƯỢNG đặt; - MỘT order.create cho cả đối tượng (lines; một đơn vị → dạng sku cũ), một order_id;
        - snapshot thực thi (req_id, đối tượng, đơn vị, số lượng, thanh toán / địa chỉ kèm nguồn) gắn vào bản ghi yêu cầu; payload
          dựng TỪ snapshot; quyền ghi kiểm bằng chính request ID;
        - price_mismatch (expected_units): KHÔNG tự sửa giá rồi tạo lại — báo giá lại, revision cũ hết hiệu lực, xin xác nhận;
        - timeout / transport → unresolved, không tạo lại."""
        from harness import tool_outcome
        if settings.jev_write_gate and self.proxy_caller:
            self._why("order_identity_blocked", "proxy_claim")
            return ["refuse_other_customer"]
        if settings.jev_write_gate and self.contact_phone and not self.phone and not (self.customer or {}).get("phone"):
            self._why("order_identity_blocked", "phone_claim chưa xác minh")
            facts["handoff"] = self._handoff(self.turn_text, "khac")
            self.outcome = "chuyen_may"
            return ["handoff"]
        new = list(resolved)
        payment_term = terms.get("payment") or {}
        payment = payment_term.get("value") or "COD"
        line_qty = {line["sku"]: line["qty"] for line in r.get("lines") or []} if r.get("semantic") else {}
        n_of = {s: line_qty.get(s, qty if len(new) == 1 else 1) for s in new}
        for q in quotes:
            stock = q.get("stock_qty")
            if q.get("in_stock") is False or (isinstance(stock, int) and stock < n_of.get(q["sku"], 1)):
                facts["quote"], facts["restock_expected"] = q, q.get("restock_expected")
                self._why("stock_insufficient", f"{q['sku']}: cần {n_of.get(q['sku'], 1)}, tồn {stock}")
                return ["out_of_stock"]
        lines = [{"sku": s, "qty": n_of[s]} for s in new]
        oq = self._quote_order(lines)
        if oq is None:
            return ["contract_error"]
        units = [(u["sku"], u["final_price_vnd"]) for u in oq["units"]]
        total = oq["total_vnd"]
        if len(units) > 1:
            facts["cart"] = self._cart_facts(oq)
        cod_before = sum(o.get("total_vnd") or 0 for o in self.orders_created if o.get("payment") == "COD")
        if payment == "COD" and total + cod_before > 10_000_000:
            facts["cod_total_vnd"] = total + cod_before
            return ["cod_limit"]
        self._req_total = total
        rev = {"units": sorted(units), "qty": qty, **{k: v for k, v in terms.items() if k in ("payment", "address")}}
        req = self._req_ok("place_order", target={"type": "product", "skus": tuple(resolved)}, total=total, in_stock=True, revision=rev,
                           req_id=r["id"], unique_target=unique)
        if not req:
            if len(quotes) == 1 and len(units) == 1:
                facts.setdefault("quote", quotes[0])          # đổi giá / biến thể / số lượng: báo lại đúng giá hiện tại
            goals = self._blocked_goals("place_order", facts, ["confirm_order"])
            return (["cart_total"] + goals) if "cart" in facts and goals == ["confirm_order"] else goals
        if settings.jev_write_gate and req.get("semantic") and not payment_term.get("value"):
            req["revision"] = {**(req.get("revision") or {}), **rev, "exact_units": True}
            self._why("order_payment_required", req["id"])
            return (["cart_total"] if "cart" in facts else []) + ["ask_payment"]
        # snapshot thực thi gắn vào CHÍNH bản ghi yêu cầu (không phải ledger thứ hai); LLM không sửa; payload dựng từ đây
        snap = {"req_id": req["id"], "skus": list(new), "units": [list(u) for u in units], "qty": qty, "total_vnd": total,
                "payment": terms.get("payment"), "address": terms.get("address"),
                "quote_ref": {"tool": "pricing.quote_order", "total_vnd": total}}
        req["snapshot"] = snap
        payment = snap["payment"]["value"] if snap.get("payment") else "COD"
        address = (snap.get("address") or {}).get("value")
        self.reqs.begin(req)
        phone = c.get("phone") or self.phone or getattr(self, "contact_phone", None) or ""
        if any((phone, s) in self.unresolved_writes or self.known.get("unresolved_order_sku") == s for s in new):
            self._why("order_create_blocked_unresolved", ",".join(new))
            facts["unresolved_order"] = {"product": ", ".join(product_name(s) for s in new)}
            self.reqs.settle(req, "unresolved", {"reason": "previous_create_unresolved"})
            return ["order_unresolved"]
        if len(units) == 1:
            args = dict(customer_phone=phone, sku=units[0][0], qty=1, price_vnd=units[0][1], payment=payment, address=address)
            olines = [{"sku": units[0][0], "qty": 1, "price_vnd": units[0][1]}]
        else:
            olines = []
            for sku, price in units:                       # giữ thứ tự đơn vị; gộp đơn vị liền kề CÙNG SKU CÙNG GIÁ
                if olines and olines[-1]["sku"] == sku and olines[-1]["price_vnd"] == price:
                    olines[-1]["qty"] += 1
                else:
                    olines.append({"sku": sku, "qty": 1, "price_vnd": price})
            args = dict(customer_phone=phone, lines=olines, payment=payment, address=address)
        r = self.tools.call("order.create", **args)
        status = tool_outcome.classify({"name": "order.create", "args": args, "result": r})["status"]
        if status == "unresolved":
            for s in new:
                self.unresolved_writes.add((phone, s))
            self.known["unresolved_order_sku"] = new[0]
            self._why("order_outcome_unresolved", ",".join(new))
            facts["unresolved_order"] = {"product": ", ".join(product_name(s) for s in new)}
            self.reqs.settle(req, "unresolved")
            return ["order_unresolved"]
        if status != "confirmed_success":
            err = (r or {}).get("error") if isinstance(r, dict) else None
            self.reqs.settle(req, "confirmed_failure", {"reason": err})
            if err == "price_mismatch":
                # giá / phân bổ đã đổi so với lúc khách đồng ý: không tự thay giá rồi tạo lại; báo lại và xin xác nhận mới
                self._why("price_mismatch", "báo giá lại theo pricing.quote_order, xin khách xác nhận")
                oq2 = self._quote_order(lines)
                if oq2 is None:
                    return ["contract_error"]
                if len(oq2["units"]) > 1:
                    facts["cart"] = self._cart_facts(oq2)
                    return ["cart_total", "confirm_new_price"]
                facts["quote"] = self._quote(new[0], "chosen")
                return ["quote", "confirm_new_price"]
            if err == "out_of_stock":
                facts["quote"] = quotes[0] if len(quotes) == 1 else None
                facts["restock_expected"] = (r or {}).get("restock_expected")
                return ["out_of_stock"]
            if err == "cod_limit_exceeded":
                facts["cod_total_vnd"] = total
                return ["cod_limit"]
            facts["order_error"] = err
            return ["order_failed"]
        rec = {"order_id": r["order_id"], "sku": new[0], "skus": list(new), "lines": olines, "total_vnd": r["total_vnd"],
               "price_vnd": units[0][1], "payment": payment, "payment_src": payment_term.get("src"),
               "address": args.get("address"), "status": "created",
               **({"estimated_delivery": r["estimated_delivery"]} if r.get("estimated_delivery") else {})}
        rec["request_id"] = req["id"]
        rec["request_lines"] = __import__("copy").deepcopy(req.get("lines") or [])
        self.orders_created.append(rec)
        facts["order"] = {"order_id": r["order_id"], "total_vnd": r["total_vnd"], "estimated_delivery": r.get("estimated_delivery"),
                          "estimated_delivery_ddmm": _ddmm(r["estimated_delivery"]) if r.get("estimated_delivery") else None,
                          "payment": payment, "address": address,
                          "items": [product_name(ln["sku"]) + (f" x{ln['qty']}" if ln["qty"] > 1 else "") for ln in olines],
                          # D2 (13/11, B2): khách chưa chọn thanh toán → vẫn COD như tool mặc định, câu xác nhận nói rõ
                          **({"payment_default": True} if (snap.get("payment") or {}).get("src") == "default"
                             and settings.planner_variant == "b2_jev" else {})}
        self.reqs.settle(req, "confirmed_success", {"orders": [r["order_id"]]})
        self._why("order_terms_source", f"payment={payment} ({(snap.get('payment') or {}).get('src')}), "
                                        f"address={'có' if address else 'thiếu'} ({(snap.get('address') or {}).get('src', '-')})")
        sku = new[0]
        self.known["product_chosen"] = sku
        self.known["order_id"] = r["order_id"]
        if r.get("estimated_delivery"):
            self.known["estimated_delivery"] = r["estimated_delivery"]
        if sku != mt._parent(sku)[0]["sku"]:
            self.known["variant_sku"] = sku
        self.outcome = "chot_don"
        goals = ["order_created"]
        if not phone:
            goals.append("ask_phone")
        elif not address:
            goals.append("ask_address")
        return goals

    def _create_orders(self, quotes, new, qty, payment, facts, c):
        made = []
        # D13 (02/11, SAMPLE-06): kênh chat/Zalo chưa có SĐT → ToolBox bỏ đối số None nên order.create thiếu customer_phone
        # và mock báo tool_exception. Vẫn lên đơn (khách đã chốt) với SĐT rỗng, rồi xin SĐT ngay để shipper liên hệ.
        phone = c.get("phone") or self.phone or getattr(self, "contact_phone", None) or ""
        from harness import tool_outcome
        for q in quotes:
            args = dict(customer_phone=phone, sku=q["sku"], qty=qty, price_vnd=q["final_price_vnd"],
                        promo_code=(q["promo_codes"] or [None])[0], payment=payment, address=self.known.get("address"),
                        basket_skus=[x for x in new if x != q["sku"]] or None)
            status = "unresolved"
            if (phone, q["sku"]) in self.unresolved_writes or self.known.get("unresolved_order_sku") == q["sku"]:
                # cụm 2: nhớ qua phiên (memory) — cuộc sau cũng không tạo lại khi lần trước chưa rõ kết quả
                # G1 (FINAL 10/11): lần tạo trước chưa rõ kết quả → không tạo lại tự động (có thể trùng đơn), chờ nhân viên đối soát
                self._why("order_create_blocked_unresolved", q["sku"])
                r = None
            else:
                r = self.tools.call("order.create", **args)
                if r.get("error") == "price_mismatch" and "expected_price_vnd" in r:      # mock cũ; mock 11/2026 trả expected_units → không tự sửa giá
                    args["price_vnd"] = r["expected_price_vnd"]; r = self.tools.call("order.create", **args)
                status = tool_outcome.classify({"name": "order.create", "args": args, "result": r})["status"]
                if status == "unresolved":
                    self.unresolved_writes.add((phone, q["sku"]))
                    self.known["unresolved_order_sku"] = q["sku"]
                    self._why("order_outcome_unresolved", q["sku"])
            if status != "confirmed_success":
                if status == "unresolved":
                    facts["unresolved_order"] = {"product": product_name(q["sku"])}
                else:
                    facts["order_error"] = r["error"]
                if made:
                    self.orders_created += made
                    self.known['order_id'] = made[0]['order_id']
                    self.known['product_chosen'] = made[0]['sku']
                    facts['partial_orders'] = [{'order_id': o['order_id'], 'total_vnd': o['total_vnd']} for o in made]
                    return ['order_partial']
                return ["order_unresolved" if status == "unresolved" else "order_failed"]
            made.append({**r, "sku": q["sku"], "price_vnd": args["price_vnd"], "payment": payment, "address": args["address"]})
        self.orders_created += made
        facts["order"] = {"order_id": ", ".join(o["order_id"] for o in made), "total_vnd": sum(o["total_vnd"] for o in made),
                          "estimated_delivery": made[0].get("estimated_delivery"),
                          "estimated_delivery_ddmm": _ddmm(made[0]["estimated_delivery"]) if made[0].get("estimated_delivery") else None,
                          "payment": payment,
                          "address": self.known.get("address"), "items": [product_name(o["sku"]) for o in made]}
        sku = made[0]["sku"]
        self.known["product_chosen"] = sku
        self.known["order_id"] = made[0]["order_id"]
        if made[0].get("estimated_delivery"):
            self.known["estimated_delivery"] = made[0]["estimated_delivery"]
        if sku != mt._parent(sku)[0]["sku"]:
            self.known["variant_sku"] = sku
        self.outcome = "chot_don"
        goals = ["order_created"]
        if not phone:
            goals.append("ask_phone")
        elif not self.known.get("address"):
            goals.append("ask_address")
        return goals

    def _customer_orders(self):
        c = self.customer or {}
        r = self.tools.call("order.status", customer_phone=c.get("phone") or self.phone)
        return r.get("orders", [])
