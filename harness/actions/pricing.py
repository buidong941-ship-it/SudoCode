from core.config import settings
from harness.call_brief import _ddmm
from harness.textnorm import fold
from harness.tools import find_variant, mt, product_name, public_view


class PricingActions:
    def _quote(self, sku, role="advised", basket=None):
        from harness.agent import STACKABLE_SKIP

        c = self.customer or {}
        q = public_view(self.tools.call("pricing.get_quote", sku=sku, customer_phone=c.get("phone"),
                                        address=self.known.get("address"), basket_skus=basket))
        inv = self.tools.call("inventory.check", sku=sku)
        promos = [a["promo_code"] for a in q.get("applied_promos", []) if a["promo_code"] not in STACKABLE_SKIP]
        names = []
        for code in promos:
            pr = next((x for x in mt.PROMOS if x["promo_code"] == code), None)
            if pr: names.append(f"{pr['name']} (đến {_ddmm(pr['end'])})")
        view = {"sku": sku, "name": product_name(sku), "list_price_vnd": q.get("list_price_vnd"), "final_price_vnd": q.get("final_price_vnd"),
                "promo_codes": promos, "promo_names": names, "freeship": q.get("freeship"),
                "expired_promos": [x.get("promo_code") if isinstance(x, dict) else x for x in q.get("expired_promos", [])],
                "in_stock": inv.get("in_stock"), "restock_expected": inv.get("restock_expected"),
                "discontinued": inv.get("discontinued"), "successor_sku": inv.get("successor_sku"),
                **({"stock_qty": inv["qty"]} if settings.arch == "target" and isinstance(inv.get("qty"), int) else {})}
        if settings.planner_variant == "b2_jev":
            # F1 (13/11, B2): tình trạng KM không áp dụng / đã hết hạn, nguyên văn từ pricing.get_quote (chỉ thêm trường; giá không đổi)
            pname = {x["promo_code"]: x.get("name") for x in mt.PROMOS}
            view["ineligible_promos"] = [{"code": x.get("promo_code"), "name": pname.get(x.get("promo_code")), "reason": x.get("reason")}
                                         for x in q.get("ineligible_promos") or [] if isinstance(x, dict)]
            view["expired_promo_names"] = [pname.get(x) for x in view["expired_promos"] if pname.get(x)]
            # F1b (13/11): có KM loại quà tặng đang áp dụng không (catalog/promotions.json type = gift)
            ptype = {x["promo_code"]: x.get("type") for x in mt.PROMOS}
            view["has_gift"] = any(ptype.get(c) == "gift" for c in promos)
        p, _ = mt._parent(sku)
        if p: view["attributes"] = {k: v for k, v in p["attributes"].items() if not str(k).startswith("_")}
        pr_end = next((x["end"] for x in mt.PROMOS if promos and x["promo_code"] == promos[0]), None)
        view["promo_end"] = pr_end
        if role in ("advised", "chosen"):
            self.quote = view
        par = p["sku"] if p else sku
        if par not in [mt._parent(d)[0]["sku"] for d in self.discussed if mt._parent(d)[0]]:
            self.discussed.append(sku)
        if q.get("final_price_vnd") and self.customer and self.customer.get("customer_id"):
            self.mem.add_quote(self.customer["customer_id"], self.session_id, sku, role, q.get("list_price_vnd"), q["final_price_vnd"],
                               promos[0] if promos else None, pr_end, self.today)
        return view

    def _recommend(self, text):
        from harness.agent import CATEGORY_WORDS

        f = fold(text)
        cat = next((c for w, c in CATEGORY_WORDS if w in f), None) or self.category
        if not cat:
            return None
        self.category = cat
        if cat == "gia-dung/may-loc-khong-khi" and not ({"has_children", "budget_vnd"} & set(self.known)):
            return "ASK_NEED"
        area, budget, kids = self.known.get("room_area_m2"), self.known.get("budget_vnd"), self.known.get("has_children")
        res = self.tools.call("catalog.search", category=cat)
        items = res.get("items") or []
        self.tools.log[-1]["result"] = {"total": len(items)}
        cands = []
        for it in items:
            a = it["attributes"]
            if it["list_price_vnd"] < 400000 or not self.tools.call("inventory.check", sku=it["sku"]).get("in_stock"):
                continue
            if area and a.get("room_area_m2") and a["room_area_m2"] < area:
                continue
            score = (2 if kids and a.get("child_safe_lock") else 0) - (1 if budget and it["list_price_vnd"] > budget * 1.1 else 0)
            cands.append((-score, it["list_price_vnd"], it["sku"]))
        return sorted(cands)[0][2] if cands else None

    def _cart_add(self, sku):
        if sku and sku not in self.cart and mt._parent(sku)[0]:
            par = mt._parent(sku)[0]["sku"]
            self.cart = [x for x in self.cart if mt._parent(x)[0]["sku"] != par] + [sku]

    def _resolve_variant(self, sku, text):
        p, v = mt._parent(sku)
        if not p or not p["variants"] or v:
            return sku
        found = find_variant(p["sku"], text, self.known.get("size"), self.known.get("color"))
        if found:
            return found
        # 10/11 (V3-018): D54 nhớ variant_sku khách đã chọn và được báo giá nhưng chưa lên đơn, để lần sau chốt đúng biến thể
        # mà không hỏi lại — nhưng trước đây chỉ size/màu được đọc lại. Dùng variant_sku nhớ được khi cùng sản phẩm cha và
        # không trái size/màu đã biết (khách nói size/màu khác trong cuộc này thì known đã đổi → không dùng bản nhớ).
        mem = self.known.get("variant_sku")
        mp, mv = mt._parent(mem) if mem else (None, None)
        if mv and mp and mp["sku"] == p["sku"] and \
                (self.known.get("size") is None or str(mv.get("size")).upper() == str(self.known["size"]).upper()) and \
                (self.known.get("color") is None or mv.get("color") == self.known["color"]):
            return mem
        return sku

    def _price_depends_on_size(self, sku, text):
        p, v = mt._parent(sku)
        if not p or not p["variants"] or v or self._resolve_variant(sku, text) != sku:
            return False
        return any(x.get("price_delta_vnd") for x in p["variants"]) or self._promo_depends_on_size(sku)

    def _promo_depends_on_size(self, sku):
        p, _ = mt._parent(sku)
        for pr in mt.PROMOS:
            if (p["sku"] in pr.get("applies_to", []) or any(p["category"].startswith(c) for c in pr.get("applies_to_categories", []))) \
                    and (pr.get("conditions") or {}).get("exclude_variant_size"):
                return True
        return False

    def _cart_quote(self, text):
        selected = [r["lines"] for r in self.reqs.items
                    if r["kind"] == "place_order" and r.get("semantic") and not r.get("missing")
                    and r["status"] in ("open", "conditional", "held") and r.get("lines")
                    and [ln["sku"] for ln in r["lines"]] == self.cart
                    and all(type(ln.get("qty")) is int and ln["qty"] > 0 for ln in r["lines"])] \
            if settings.arch == "target" and settings.jev_write_gate else []
        lines = [{k: ln[k] for k in ("sku", "qty")} for ln in selected[0]] if len(selected) == 1 else [
            {"sku": self._resolve_variant(sku, text), "qty": 1} for sku in self.cart]
        items = [ln["sku"] for ln in lines]
        if settings.arch == "target":
            # BTC 11/2026: tổng / giá từng máy của giỏ từ pricing.quote_order (một máy được AIR-2ND-50, TRADE-IN tối đa một máy)
            for s in items:
                self._quote(s, "chosen")              # thông tin từng mẫu + giá một máy cho bộ nhớ (không basket)
            oq = self._quote_order(lines) if lines else None
            return self._cart_facts(oq) if oq else {"items": [], "total_vnd": None, "budget_vnd": self.known.get("budget_vnd")}
        qs = [self._quote(s, "chosen", basket=[x for x in items if x != s]) for s in items]
        return {"items": [{"name": q["name"], "final_price_vnd": q["final_price_vnd"], "promo_names": q["promo_names"],
                           **({"sku": q["sku"]} if settings.arch == "target" else {})} for q in qs],   # đích: ref từng món → báo giá của chính SKU
                "total_vnd": sum(q["final_price_vnd"] or 0 for q in qs), "budget_vnd": self.known.get("budget_vnd")}
