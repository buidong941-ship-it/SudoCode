"""Storefront accounting under admin repricing, with immutable organizer fixtures."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from storefront import create_app
from storefront.commerce import quote_product


class PricingBounds(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cfg=dict(TESTING=True,SECRET_KEY="isolated-pricing-test",
                      STOREFRONT_DB=str(Path(temp.name)/"shop.sqlite"),
                      STOREFRONT_REFERENCE_DATE="2026-10-15",
                      STOREFRONT_ADMIN_EMAIL="operator@example.test",
                      STOREFRONT_ADMIN_PASSWORD="isolated-shop-password")
        self.app=create_app(self.cfg)
        self.buyer=self.app.test_client()
        self.admin=self.app.test_client()
        self.dest={"recipient":"Khách thử","address":"Địa chỉ thử, Hà Nội","phone":"0900000000"}
        self.req(self.admin,"POST","/api/auth/login",{"email":"operator@example.test","password":"isolated-shop-password"})
        self.req(self.buyer,"POST","/api/auth/register",
                 {"name":"Khách thử","email":"buyer@example.test","password":"isolated-buyer-password"},201)
        # AIR-OCT is a fixed BTC offer on this product. Admins may enter a
        # clearance price smaller than the offer's nominal face value.
        self.req(self.admin,"PATCH","/api/admin/products/SKU-AP-PRO",{"price_vnd":200000})

    def req(self,client,method,path,data=None,status=200):
        r=client.open(path,method=method,**({"json":data} if data is not None else {}))
        self.assertEqual(r.status_code,status,r.get_json())
        return r.get_json()

    def add(self,sku):
        return self.req(self.buyer,"POST","/api/cart",{"sku":sku,"qty":1})

    def quote(self):
        return self.req(self.buyer,"POST","/api/checkout/quote",self.dest)

    def test_storefront_product_and_mixed_cart_cap_discount_per_unit(self):
        with self.app.test_request_context():
            p=quote_product("SKU-AP-PRO")
        self.assertEqual(p["final_price_vnd"],0)
        self.assertEqual(next(v["discount_vnd"] for v in p["applied_promos"] if v["promo_code"]=="AIR-OCT"),200000)
        self.add("SKU-AP-PRO")
        self.add("SKU-FAN-SEN")
        q=self.quote()
        charged={line["sku"]:line["unit_prices_vnd"] for line in q["items"]}
        self.assertEqual(charged,{"SKU-AP-PRO":[0],"SKU-FAN-SEN":[590000]})
        self.assertEqual(q["subtotal_vnd"],790000)
        self.assertEqual(q["discount_vnd"],200000)
        self.assertEqual(q["merchandise_vnd"],590000)
        self.assertEqual(q["shipping_vnd"],35000)
        self.assertEqual(q["total_vnd"],625000)

    def test_shipping_threshold_checkout_and_retry_use_bounded_amounts(self):
        self.req(self.admin,"PATCH","/api/admin/products/SKU-FAN-DC1",{"price_vnd":2050000})
        self.add("SKU-AP-PRO")
        self.add("SKU-FAN-DC1")
        q=self.quote()
        self.assertEqual(q["merchandise_vnd"],2050000)
        self.assertEqual(q["shipping_vnd"],0)
        self.assertTrue(q["needs_confirmation_call"])
        self.assertTrue(q["cod_allowed"])
        payload=self.dest|{"quote_token":q["quote_token"],"idempotency_key":"bounded-price-order"}
        order=self.req(self.buyer,"POST","/api/checkout",payload,201)
        self.assertEqual(order["total_vnd"],2050000)
        reopened=create_app(self.cfg).test_client()
        self.req(reopened,"POST","/api/auth/login",{"email":"buyer@example.test","password":"isolated-buyer-password"})
        again=self.req(reopened,"POST","/api/checkout",payload)
        self.assertEqual(again["id"],order["id"])
        self.assertEqual(len(self.req(reopened,"GET","/api/orders")["items"]),1)
        self.assertEqual(self.req(reopened,"GET","/api/products/SKU-AP-PRO")["stock"],4)
