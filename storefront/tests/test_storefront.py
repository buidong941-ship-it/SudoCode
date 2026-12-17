"""End-to-end HTTP contracts. Only temporary databases and synthetic accounts."""
import secrets
import tempfile
import unittest
from pathlib import Path

from storefront import create_app


class StorefrontFlow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # Per-test local credentials; no bundled administrator or production data.
        self.pw = secrets.token_urlsafe(16)
        self.cfg = dict(TESTING=True, SECRET_KEY=secrets.token_hex(), STOREFRONT_DB=str(Path(self.tmp.name)/"shop.sqlite3"),
                        STOREFRONT_ADMIN_EMAIL="admin@example.test", STOREFRONT_ADMIN_PASSWORD=self.pw,
                        STOREFRONT_STAFF_EMAIL="staff@example.test", STOREFRONT_STAFF_PASSWORD=self.pw)
        self.app = create_app(self.cfg)
        self.client = self.app.test_client()
        self.address = dict(recipient="Khách kiểm thử", address="Địa chỉ kiểm thử, Hà Nội", phone="0900000000")

    def req(self, client, method, path, obj=None, codes=(200,201)):
        response = client.open(path, method=method, json=obj) if obj is not None else client.open(path, method=method)
        self.assertIn(response.status_code, codes, f"{method} {path}: {response.get_data(as_text=True)[:350]}")
        return response.get_json()

    def register(self, c, email="khach@example.test"):
        result = self.req(c, "POST", "/api/auth/register", {"name":"Khách demo","email":email,"password":self.pw})
        self.assertEqual(result["user"]["role"],"customer")

    def login(self,c,email):
        return self.req(c,"POST","/api/auth/login",{"email":email,"password":self.pw})

    def order(self):
        c=self.client
        self.req(c,"POST","/api/cart",{"sku":"SKU-AP-Y","qty":1})
        self.register(c)
        basket=self.req(c,"GET","/api/cart")
        self.assertEqual(basket["items"][0]["sku"],"SKU-AP-Y")
        q=self.req(c,"POST","/api/checkout/quote",self.address)
        self.assertTrue(q["cod_allowed"])
        js=dict(self.address,quote_token=q["quote_token"],idempotency_key=secrets.token_hex(),payment="COD")
        order=self.req(c,"POST","/api/checkout",js)
        self.assertEqual(order["total_vnd"],q["total_vnd"])
        return order,js

    def test_routes_and_guest(self):
        for path in ("/","/products/SKU-AP-Y","/cart","/checkout","/orders","/account"):
            with self.subTest(path=path):
                response=self.client.get(path)
                self.assertEqual(response.status_code,200)
                self.assertIn('lang="vi"',response.get_data(as_text=True))
        self.assertIn(self.client.get("/admin").status_code,(302,303))
        self.assertEqual(self.client.get("/api/session").get_json()["role"],"guest")
        self.assertEqual(self.client.get("/api/orders").status_code,401)

    def test_catalog_matches_fixture(self):
        c=self.client
        cat=self.req(c,"GET","/api/catalog")
        self.assertTrue(cat["items"])
        p=self.req(c,"GET","/api/products/SKU-AP-Y")
        self.assertIn("AirPure Y",p["name"])
        self.assertEqual(p["attributes"]["room_area_m2"],30)
        self.assertGreater(p["stock"],0)
        self.assertGreater(p["price_vnd"],0)
        self.assertIsNone(p.get("customer_phone"))

    def test_order_replay_and_persistence(self):
        c=self.client
        order, payload=self.order(); oid=order["id"]
        again=self.req(c,"POST","/api/checkout",payload)
        self.assertEqual(again["id"],oid)
        self.assertEqual(len(self.req(c,"GET","/api/orders")["items"]),1)
        reopened=create_app(self.cfg).test_client()
        self.login(reopened,"khach@example.test")
        self.assertEqual(self.req(reopened,"GET","/api/orders/"+oid)["id"],oid)
        self.assertEqual(self.req(reopened,"GET","/api/cart")["items"],[])

    def test_chat_catalog_and_shared_cart(self):
        c=self.client
        answer=self.req(c,"POST","/api/chat",{"text":"Phòng 25 m² có trẻ nhỏ, tầm 6 triệu thì mua máy lọc nào?"})
        card=next(i for i in answer["cards"] if i["sku"]=="SKU-AP-Y")
        self.assertEqual(card["url"],"/products/SKU-AP-Y")
        self.assertGreater(card["stock"],0)
        self.assertGreater(card["price"],0)
        self.assertLessEqual(card["price"],6000000)
        self.assertEqual(c.get(card["url"]).status_code,200)
        self.req(c,"POST","/api/cart",{"sku":card["sku"],"qty":1})
        checkout=self.req(c,"POST","/api/chat",{"text":"Đặt giúp mình"})
        self.assertIn("/checkout",[action["url"] for action in checkout["actions"]])
        self.assertEqual(self.req(c,"GET","/api/cart")["count"],1)

    def test_chat_orders_follow_logged_in_customer(self):
        order,_=self.order()
        me=self.req(self.client,"POST","/api/chat",{"text":"Đơn của tôi đến đâu rồi?"})
        self.assertIn(order["id"],str(me))
        other=self.app.test_client()
        self.register(other,"khac@example.test")
        them=self.req(other,"POST","/api/chat",{"text":"Đơn của tôi đến đâu rồi?"})
        self.assertNotIn(order["id"],str(them))
        self.assertNotIn(self.address["phone"],str(them))

    def test_requote_after_price_change(self):
        c=self.client
        self.register(c)
        self.req(c,"POST","/api/cart",{"sku":"SKU-AP-Y","qty":1})
        q=self.req(c,"POST","/api/checkout/quote",self.address)
        admin=self.app.test_client(); self.login(admin,"admin@example.test")
        self.req(admin,"PATCH","/api/admin/products/SKU-AP-Y",{"price_vnd":5250000})
        result=self.req(c,"POST","/api/checkout",dict(self.address,quote_token=q["quote_token"],idempotency_key=secrets.token_hex()),(409,))
        self.assertEqual(result["error"],"requote")
        self.assertEqual(self.req(c,"GET","/api/orders")["items"],[])

    def test_request_queue_and_resolution(self):
        order,_=self.order()
        customer=self.client; oid=order["id"]
        rq=self.req(customer,"POST","/api/orders/"+oid+"/requests",{"type":"support","message":"Kiểm tra đơn mẫu"})
        self.assertEqual(rq["status"],"open")
        staff=self.app.test_client(); self.login(staff,"staff@example.test")
        self.req(staff,"PATCH","/api/staff/orders/"+oid,{"action":"claim"})
        self.req(staff,"POST","/api/staff/requests/"+rq["id"],{"status":"resolved"})
        fresh=self.req(customer,"GET","/api/orders/"+oid)
        self.assertEqual(fresh["requests"][0]["status"],"resolved")

    def test_admin_role_change_and_audit(self):
        c=self.client; self.register(c)
        user=self.req(c,"GET","/api/session")["user"]
        admin=self.app.test_client(); self.login(admin,"admin@example.test")
        self.req(admin,"PATCH","/api/admin/users/"+user["id"],{"role":"staff"})
        self.assertEqual(self.req(c,"GET","/api/session")["role"],"staff")
        self.assertEqual(c.get("/api/staff/orders").status_code,200)
        self.req(admin,"PATCH","/api/admin/users/"+user["id"],{"role":"customer"})
        self.assertEqual(c.get("/api/staff/orders").status_code,403)
        audit=self.req(admin,"GET","/api/admin/audit")["items"]
        self.assertTrue(any(x["action"]=="user.role" and x["target"]==user["id"] for x in audit))

    def test_chat_callback_queue(self):
        c=self.client;self.register(c)
        headers={"X-CSRF-Token":self.req(c,"GET","/api/session")["csrf_token"]}
        q={"kind":"callback","confirmed":True,"phone":"0900000000","idempotency_key":secrets.token_hex()}
        def submit(client,method,path,body,token,expected):
            r=client.open(path,method=method,json=body,headers=token)
            self.assertIn(r.status_code,expected,r.json)
            return r.json
        first=submit(c,"POST","/api/chat/requests",q,headers,(201,))
        again=submit(c,"POST","/api/chat/requests",q,headers,(200,))
        self.assertEqual(first["id"],again["id"])
        staff=self.app.test_client();self.login(staff,"staff@example.test")
        auth={"X-CSRF-Token":self.req(staff,"GET","/api/session")["csrf_token"]}
        tickets=self.req(staff,"GET","/api/staff/chat-requests")["items"]
        self.assertNotIn("contact_phone",tickets[0])
        path="/api/staff/chat-requests/"+first["id"]
        claimed=submit(staff,"PATCH",path,{"action":"claim"},auth,(200,))
        self.assertEqual(claimed["contact_phone"],q["phone"])
        submit(staff,"PATCH",path,{"action":"resolve"},auth,(200,))
        self.assertEqual(self.req(c,"GET","/api/chat/requests")["items"][0]["status"],"resolved")

    def test_roles_and_staff_transition(self):
        order,_=self.order(); oid=order["id"]
        c2=self.app.test_client()
        self.register(c2,"khac@example.test")
        self.assertIn(c2.get("/api/orders/"+oid).status_code,(403,404))
        self.assertEqual(self.client.get("/api/staff/orders").status_code,403)
        self.assertEqual(self.client.get("/admin").status_code,403)
        staff=self.app.test_client(); self.login(staff,"staff@example.test")
        self.assertEqual(staff.get("/staff").status_code,200)
        self.assertEqual(staff.get("/api/admin/users").status_code,403)
        admin=self.app.test_client(); self.login(admin,"admin@example.test")
        self.assertEqual(admin.get("/admin").status_code,200)
        self.assertTrue(self.req(admin,"GET","/api/admin/products")["items"])
        self.assertEqual(len(self.req(admin,"GET","/api/admin/users")["items"]),4)
        # The operator is assigned or claims the order; customers cannot do this.
        items=self.req(staff,"GET","/api/staff/orders")["items"]
        self.assertIn(oid,[r["id"] for r in items])
        self.req(staff,"PATCH","/api/staff/orders/"+oid,{"status":"confirmed"})
        self.assertEqual(self.req(self.client,"GET","/api/orders/"+oid)["status"],"confirmed")
        self.assertTrue(self.req(admin,"GET","/api/admin/audit")["items"])


if __name__ == "__main__":
    unittest.main()
