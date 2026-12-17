"""Optional: python -m storefront.tests.browser_smoke [--screenshots DIR].
Requires playwright + Chromium. No public URL or external accounts used.
"""
from __future__ import annotations
import argparse
import os
from pathlib import Path
import re
import secrets
import shutil
import tempfile
from threading import Thread
from werkzeug.serving import make_server
from playwright.sync_api import sync_playwright, expect
from storefront import create_app


def run(out=None):
    with tempfile.TemporaryDirectory() as d, sync_playwright() as pw:
        db=str(Path(d)/"browser.sqlite3"); password=secrets.token_urlsafe(20)
        app=create_app(dict(TESTING=True,SECRET_KEY=secrets.token_hex(),STOREFRONT_DB=db,
                       STOREFRONT_CHAT_BACKEND="offline",STOREFRONT_ADMIN_EMAIL="admin@example.test",
                       STOREFRONT_ADMIN_PASSWORD=password,STOREFRONT_STAFF_EMAIL="nv@example.test",STOREFRONT_STAFF_PASSWORD=password))
        server=make_server("127.0.0.1",0,app,threaded=True); started=Thread(target=server.serve_forever,daemon=True); started.start()
        origin=f"http://127.0.0.1:{server.server_port}"
        exe=os.environ.get("CHROMIUM_EXECUTABLE") or shutil.which("chromium") or None
        br=pw.chromium.launch(executable_path=exe)
        errors=[]
        try:
            ctx=br.new_context(viewport={"width":1440,"height":960},locale="vi-VN")
            page=ctx.new_page();page.on("pageerror",lambda e: errors.append(str(e)))
            page.goto(origin); page.locator(".loading").wait_for(state="detached")
            page.locator('a[href*="/products/"]').first.wait_for()
            if out:
                out.mkdir(exist_ok=True,parents=True);page.screenshot(path=str(out/"SudoCode-cua-hang.png"))
            page.get_by_role("button",name="Mở trợ lý tư vấn mua sắm").click()
            page.get_by_role("button",name=re.compile("Chọn máy lọc cho phòng")).click()
            card=page.locator(".st-product-card").filter(has_text="AirPure Y").first
            expect(card).to_be_visible()
            assert card.locator("a").first.get_attribute("href")=="/products/SKU-AP-Y"
            img=card.locator("img");expect(img).to_be_visible();assert img.evaluate("(e) => e.complete && e.naturalWidth > 0")
            if out: page.screenshot(path=str(out/"SudoCode-tu-van-AI.png"))
            card.get_by_role("button",name=re.compile("Thêm")).click(); expect(page.locator("#cart-count")).to_have_text("1")
            page.get_by_role("button",name="Thu gọn hội thoại").click()
            page.goto(origin+"/account?mode=register&next=/checkout")
            page.locator('#auth [name=name]').fill("Khách Demo")
            page.locator('#auth [name=email]').fill("nguoi-mua@example.test")
            page.locator('#auth [name=password]').fill(password)
            page.locator("#sign-btn").click(); page.wait_for_url("**/checkout")
            page.locator('#shipping [name=phone]').fill("0900000000")
            page.locator('#shipping [name=address]').fill("Địa chỉ kiểm thử, Hà Nội")
            page.locator("#quote-btn").click();expect(page.locator("#place-btn")).to_be_visible()
            page.locator("#place-btn").click();page.wait_for_url("**/orders?new=*")
            oid=page.locator(".order").first.get_attribute("data-order");assert oid.startswith("SC-")
            page.reload();expect(page.locator(".order summary").first).to_contain_text(oid)
            staff=br.new_context(locale="vi-VN").new_page();staff.on("pageerror",lambda e: errors.append(str(e)))
            staff.goto(origin+"/staff");staff.wait_for_url("**/account?next=/staff")
            staff.locator('#auth [name=email]').fill("nv@example.test")
            staff.locator('#auth [name=password]').fill(password)
            staff.locator('#sign-btn').click();staff.wait_for_url("**/staff")
            staff.get_by_role("button",name="Xem đơn").click()
            staff.get_by_role("button",name="Tiếp nhận đơn").click()
            expect(staff.locator("dialog")).not_to_be_visible()
            staff.get_by_role("button",name="Xem đơn").click()
            staff.locator("dialog select").select_option("confirmed")
            staff.get_by_role("button",name="Xem xác nhận").click()
            staff.get_by_role("button",name="Xác nhận đơn",exact=True).click()
            expect(staff.locator("dialog")).not_to_be_visible()
            page.reload();expect(page.locator(".order summary").first).to_contain_text("Đã xác nhận")
            admin=br.new_context(locale="vi-VN").new_page()
            admin.goto(origin+"/admin");admin.locator('#auth [name=email]').fill("admin@example.test")
            admin.locator('#auth [name=password]').fill(password);admin.locator('#sign-btn').click();admin.wait_for_url("**/admin")
            expect(admin.get_by_role("button",name="Xem đơn")).to_be_visible()
            # Mobile storefront + chat should fit the viewport without horizontal document scrolling.
            mob=br.new_context(viewport={"width":390,"height":844},is_mobile=True,device_scale_factor=1).new_page()
            mob.goto(origin);mob.locator('a[href*="/products/"]').first.wait_for()
            assert mob.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1")
            mob.get_by_role("button",name="Mở trợ lý tư vấn mua sắm").click()
            expect(mob.get_by_role("dialog")).to_be_visible()
            if out: mob.screenshot(path=str(out/"SudoCode-di-dong.png"))
            assert not errors, errors
        finally:
            br.close(); server.shutdown(); server.server_close(); started.join(timeout=2)
    print("PASS: Chromium storefront → chat card → cart → signup → COD → staff confirmation → order history; admin shell + mobile viewport")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__); p.add_argument("--screenshots",type=Path)
    run(p.parse_args().screenshots)
