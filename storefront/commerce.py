"""Persistent, role-scoped web commerce. BTC fixtures and the AI harness are read-only."""
import hashlib
import hmac
import importlib.util
import json
import os
import re
import secrets
import sqlite3
import time
import unicodedata
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from flask import Blueprint, current_app, g, jsonify, request, session
from werkzeug.security import check_password_hash, generate_password_hash

commerce_bp = Blueprint("commerce", __name__, url_prefix="/api")
ROOT = Path(__file__).resolve().parents[1]
CAT = ROOT / "catalog"
ROLES = {"customer", "staff", "admin"}
MOVES = {"pending": ("confirmed", "cancelled"), "confirmed": ("shipping", "cancelled"),
         "shipping": ("delivered",), "delivered": (), "cancelled": ()}
MAX_LINE = 30
MAX_LINES = 30
DUMMY_HASH = generate_password_hash(secrets.token_urlsafe(24))
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY,v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY,name TEXT NOT NULL,email TEXT UNIQUE NOT NULL,
  password TEXT NOT NULL,role TEXT NOT NULL CHECK(role IN ('customer','staff','admin')));
CREATE TABLE IF NOT EXISTS products(sku TEXT PRIMARY KEY,data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS stock(sku TEXT PRIMARY KEY,parent TEXT NOT NULL REFERENCES products(sku),qty INTEGER NOT NULL CHECK(qty>=0));
CREATE TABLE IF NOT EXISTS promos(code TEXT PRIMARY KEY,data TEXT NOT NULL,enabled INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS cart(owner TEXT NOT NULL,sku TEXT NOT NULL REFERENCES stock(sku),qty INTEGER NOT NULL CHECK(qty>0),PRIMARY KEY(owner,sku));
CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY,owner TEXT NOT NULL REFERENCES users(id),status TEXT NOT NULL,assigned TEXT REFERENCES users(id),
  idem TEXT NOT NULL,fingerprint TEXT NOT NULL,data TEXT NOT NULL,created TEXT NOT NULL,UNIQUE(owner,idem));
CREATE INDEX IF NOT EXISTS order_owner ON orders(owner,created);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY,actor TEXT NOT NULL,action TEXT NOT NULL,target TEXT NOT NULL,detail TEXT NOT NULL,created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS requests(id TEXT PRIMARY KEY,order_id TEXT NOT NULL REFERENCES orders(id),kind TEXT NOT NULL,message TEXT NOT NULL,status TEXT NOT NULL,created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS login_attempts(k TEXT PRIMARY KEY,n INTEGER NOT NULL,started INTEGER NOT NULL);
"""

def now(): return datetime.now(timezone.utc).isoformat(timespec="seconds")
def J(v): return json.dumps(v, ensure_ascii=False, sort_keys=True, separators=(",",":"))
def uid(): return secrets.token_hex(12)
def config(k,default=None): return current_app.config.get(k,os.environ.get(k,default))
def filedata(name,key):
    return json.loads((CAT/name).read_text(encoding="utf-8"))[key]

class CommerceError(Exception):
    def __init__(self, code, message, status=400):
        self.code,self.message,self.status=code,message,status
        super().__init__(message)
def fail(code,message,status=400): raise CommerceError(code,message,status)
@commerce_bp.app_errorhandler(CommerceError)
def handle_error(e): return jsonify(error=e.code,message=e.message),e.status

def db():
    if "shop_db" in g: return g.shop_db
    path=str(config("STOREFRONT_DB", str(Path(current_app.instance_path)/"shop.sqlite3")))
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True,exist_ok=True)
        fd=os.open(path,os.O_RDWR|os.O_CREAT,0o600); os.close(fd)
    c=sqlite3.connect(path,timeout=12,isolation_level=None); c.row_factory=sqlite3.Row
    g.shop_db=c
    c.execute("PRAGMA foreign_keys=ON")
    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone() or not c.execute("SELECT 1 FROM meta WHERE k='reference_date'").fetchone():
        c.executescript(SCHEMA)
        c.execute("BEGIN IMMEDIATE")
        try:
            if not c.execute("SELECT 1 FROM meta WHERE k='reference_date'").fetchone():
                baseday=config("STOREFRONT_REFERENCE_DATE",filedata("products.json","reference_date"))
                date.fromisoformat(baseday)
                events={}
                for event in sorted(filedata("inventory_timeline.json","events"),key=lambda e:e["date"]):
                    if event["date"]<=baseday: events[event["sku"]]=event["qty"]
                for p in filedata("products.json","products"):
                    sku=p["sku"]; p["active"]=not p["attributes"].get("discontinued",False); p["image_url"]=""
                    if p["variants"]:
                        for v in p["variants"]: v["stock"]=events.get(v["variant_sku"],v["stock"])
                    c.execute("INSERT INTO products VALUES(?,?)",(sku,J(p)))
                    for k,n in ([(v["variant_sku"],v["stock"]) for v in p["variants"]] or [(sku,events.get(sku,p["stock"]))]):
                        c.execute("INSERT INTO stock VALUES(?,?,?)",(k,sku,max(0,n) if p["active"] else 0))
                for p in filedata("promotions.json","promotions"):
                    c.execute("INSERT INTO promos VALUES(?,?,1)",(p["promo_code"],J(p)))
                for role in ("admin","staff"):
                    addr=config("STOREFRONT_"+role.upper()+"_EMAIL","")
                    pwd=config("STOREFRONT_"+role.upper()+"_PASSWORD","")
                    if addr or pwd:
                        if not addr or not pwd or len(pwd)<8: raise ValueError("Both valid bootstrap email and password (8+ characters) are required for "+role)
                        c.execute("INSERT INTO users VALUES(?,?,?,?,?)",(uid(),role.title(),addr.strip().lower(),generate_password_hash(pwd),role))
                c.execute("INSERT INTO meta VALUES('reference_date',?)",(baseday,))
            c.commit()
        except Exception:
            c.rollback(); raise
    return c

@commerce_bp.before_request
def protect():
    if request.method not in {"GET","HEAD","OPTIONS"}:
        origin=request.headers.get("Origin")
        if origin:
            want=urlsplit(request.host_url)
            actual=urlsplit(origin)
            if (actual.scheme,actual.netloc)!=(want.scheme,want.netloc): fail("origin","Yêu cầu không cùng nguồn.",403)
        if request.headers.get("Sec-Fetch-Site")=="cross-site": fail("origin","Yêu cầu không cùng nguồn.",403)
        # HTML forms cannot set application/json or this header; no CORS write handlers.
        token=request.headers.get("X-CSRF-Token","")
        if token and not secrets.compare_digest(token,session.get("csrf","")): fail("csrf","Phiên đã thay đổi. Hãy tải lại trang.",403)
        if not request.is_json and not (token and secrets.compare_digest(token,session.get("csrf",""))):
            fail("json_required","Vui lòng dùng JSON hoặc mã bảo vệ phiên.",415)
        db().execute("BEGIN IMMEDIATE")

@commerce_bp.after_request
def finish(response):
    c=g.get("shop_db")
    if c and c.in_transaction:
        if response.status_code<400: c.commit()
        else: c.rollback()
    response.headers["Cache-Control"]="no-store"
    return response

@commerce_bp.teardown_app_request
def close_db(exc):
    c=g.pop("shop_db",None)
    if c: c.close()

def body():
    val=request.get_json(silent=True) if request.is_json else {}
    if not isinstance(val,dict): fail("invalid_json","Nội dung phải là JSON object.")
    return val
def field(v,name,maxlen=200,minlen=1):
    if not isinstance(v,str) or not minlen<=len(v.strip())<=maxlen: fail("invalid_input","Trường không hợp lệ: "+name)
    return v.strip()
def integer(v,name,lo,hi):
    if type(v) is not int or not lo<=v<=hi: fail("invalid_input","Số không hợp lệ: "+name)
    return v
def boolfield(v,name):
    if type(v) is not bool: fail("invalid_input","Giá trị không hợp lệ: "+name)
    return v
def current_user():
    key=session.get("shop_uid")
    if not key: return None
    r=db().execute("SELECT id,email,name,role FROM users WHERE id=?",(key,)).fetchone()
    return dict(r) if r else None
def require(*roles):
    u=current_user()
    if not u: fail("login_required","Vui lòng đăng nhập.",401)
    if roles and u["role"] not in roles: fail("forbidden","Tài khoản không có quyền.",403)
    return u
def cart_owner():
    u=current_user()
    return "u:"+u["id"] if u else "g:"+session.setdefault("guest_key",uid())
def audit(action,target,detail=""):
    u=current_user()
    db().execute("INSERT INTO audit(actor,action,target,detail,created) VALUES(?,?,?,?,?)",((u or {}).get("email","system"),action,target,detail,now()))
def safe_session():
    u=current_user()
    return {"user":u,"role":u["role"] if u else "guest","csrf_token":session.setdefault("csrf",secrets.token_urlsafe(24))}
@commerce_bp.get("/session")
def session_info(): return safe_session()
def start_user(u):
    oldkey=session.get("guest_key")
    session.clear(); session["shop_uid"]=u
    if oldkey:
        old="g:"+oldkey; dest="u:"+u
        for r in db().execute("SELECT sku,qty FROM cart WHERE owner=?",(old,)).fetchall():
            existing=db().execute("SELECT qty FROM cart WHERE owner=? AND sku=?",(dest,r["sku"])).fetchone()
            if not existing and db().execute("SELECT COUNT(*) FROM cart WHERE owner=?",(dest,)).fetchone()[0]>=MAX_LINES: continue
            db().execute("INSERT INTO cart VALUES(?,?,?) ON CONFLICT(owner,sku) DO UPDATE SET qty=excluded.qty",(dest,r["sku"],min(MAX_LINE,r["qty"]+(existing[0] if existing else 0))))
        db().execute("DELETE FROM cart WHERE owner=?",(old,))
    return safe_session()
@commerce_bp.post("/auth/register")
def register():
    b=body(); email=field(b.get("email"),"email",254).lower(); name=field(b.get("name"),"name",90)
    pwd=b.get("password")
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+",email) or not isinstance(pwd,str) or not 8<=len(pwd)<=128:
        fail("invalid_account","Email không hợp lệ hoặc mật khẩu không đủ 8–128 ký tự.")
    u=uid()
    try: db().execute("INSERT INTO users VALUES(?,?,?,?,?)",(u,name,email,generate_password_hash(pwd),"customer"))
    except sqlite3.IntegrityError: fail("account_exists","Không thể tạo tài khoản với email này.",409)
    return start_user(u),201
@commerce_bp.post("/auth/login")
def login():
    b=body(); email=field(b.get("email"),"email",254).lower(); pwd=field(b.get("password"),"password",128)
    key=hashlib.sha256(((request.remote_addr or "")+"|"+email).encode()).hexdigest()
    now_s=int(time.time())
    old=db().execute("SELECT n,started FROM login_attempts WHERE k=?",(key,)).fetchone()
    if old and old[0]>=10 and now_s-old[1]<300: fail("rate_limit","Thử lại sau vài phút.",429)
    r=db().execute("SELECT id,password FROM users WHERE email=?",(email,)).fetchone()
    valid=check_password_hash(r["password"] if r else DUMMY_HASH,b["password"])
    if not r or not valid:
        db().execute("DELETE FROM login_attempts WHERE started<?",(now_s-300,))
        db().execute("INSERT INTO login_attempts VALUES(?,1,?) ON CONFLICT(k) DO UPDATE SET n=n+1",(key,now_s))
        db().commit();fail("bad_credentials","Email hoặc mật khẩu không đúng.",401)
    db().execute("DELETE FROM login_attempts WHERE k=?",(key,))
    return start_user(r["id"])
@commerce_bp.post("/auth/logout")
def logout():
    session.clear()
    return safe_session()

def _all_products():
    if "shop_products" in g: return g.shop_products
    stocks={r["sku"]:r["qty"] for r in db().execute("SELECT sku,qty FROM stock")}
    parents={}; by_sku={}
    for r in db().execute("SELECT data FROM products ORDER BY rowid"):
        p=json.loads(r[0]); sku=p["sku"]; vs=[]
        for v in p["variants"]:
            vk=v["variant_sku"]; vs.append(dict(v,sku=vk,stock=stocks.get(vk,0)))
        qty=sum(v["stock"] for v in vs) if vs else stocks.get(sku,0)
        out=dict(p,variants=vs,stock=qty,in_stock=p["active"] and qty>0,price_vnd=p["list_price_vnd"],parent_sku=sku)
        parents[sku]=out; by_sku[sku]=out
        for v in vs:
            vk=v["sku"]; price=p["list_price_vnd"]+v["price_delta_vnd"]
            by_sku[vk]=dict(out,sku=vk,name=p["name"]+" · "+str(v.get("size",""))+" / "+str(v.get("color","")),
                            price_vnd=price,list_price_vnd=price,stock=v["stock"],in_stock=p["active"] and v["stock"]>0,
                            selected_variant=v)
    g.shop_products=(parents,by_sku)
    return g.shop_products
def get_product(sku): return _all_products()[1].get(sku)
def _norm(s):
    return "".join(c for c in unicodedata.normalize("NFD",s.lower().replace("đ","d")) if unicodedata.category(c)!="Mn")
def list_products(q="",category="",in_stock=False):
    words=_norm(q).split()
    return [p for p in _all_products()[0].values() if p["active"] and (not category or p["category"].startswith(category)) and
            (not in_stock or p["in_stock"]) and all(w in _norm(" ".join([p["sku"],p["name"],p["category"],p["brand"]])) for w in words)]
@commerce_bp.get("/catalog")
def catalog():
    items=list_products(request.args.get("q","")[:250],request.args.get("category","")[:100],request.args.get("in_stock","").lower() in ("1","true","yes"))
    return {"items":items,"total":len(items),"categories":sorted({p["category"] for p in _all_products()[0].values() if p["active"]})}
@commerce_bp.get("/products/<sku>")
def product(sku):
    p=get_product(sku)
    if not p: fail("not_found","Không tìm thấy sản phẩm.",404)
    return p

def current_cart():
    items=[]
    for row in db().execute("SELECT sku,qty FROM cart WHERE owner=? ORDER BY rowid",(cart_owner(),)):
        p=get_product(row["sku"]); n=row["qty"]
        if p: items.append({k:p[k] for k in ("sku","parent_sku","name","price_vnd","stock","active","image_url")} | {"qty":n,"line_total_vnd":n*p["price_vnd"]})
    return {"items":items,"count":sum(i["qty"] for i in items),"subtotal_vnd":sum(i["line_total_vnd"] for i in items)}
@commerce_bp.get("/cart")
def cart(): return current_cart()
def set_line(sku,n,add=False):
    p=get_product(sku)
    if not p or not p["active"]: fail("unavailable","Sản phẩm không còn bán.",409)
    if p["variants"] and sku==p["parent_sku"]: fail("choose_variant","Vui lòng chọn kích cỡ/màu trước khi thêm.")
    n=integer(n,"qty",1,MAX_LINE)
    owner=cart_owner()
    row=db().execute("SELECT qty FROM cart WHERE owner=? AND sku=?",(owner,sku)).fetchone()
    if add and row: n+=row["qty"]
    if n>MAX_LINE or n>p["stock"]: fail("out_of_stock","Số lượng vượt quá tồn kho hoặc giới hạn mỗi dòng.",409)
    if not row and db().execute("SELECT COUNT(*) FROM cart WHERE owner=?",(owner,)).fetchone()[0]>=MAX_LINES: fail("cart_limit","Giỏ đã đạt giới hạn số dòng.",409)
    db().execute("INSERT INTO cart VALUES(?,?,?) ON CONFLICT(owner,sku) DO UPDATE SET qty=excluded.qty",(owner,sku,n))
    return current_cart()
@commerce_bp.post("/cart")
def add_line():
    b=body();return set_line(field(b.get("sku"),"sku",100),b.get("qty",1),True)
@commerce_bp.patch("/cart/<sku>")
def change_line(sku): return set_line(sku,body().get("qty"))
@commerce_bp.delete("/cart/<sku>")
def remove_line(sku):
    db().execute("DELETE FROM cart WHERE owner=? AND sku=?",(cart_owner(),sku));return current_cart()

def _pricing():
    """Bind the ORIGINAL BTC pricing functions to a request-local, persistent shop snapshot.
    No mutation of eval.mock_tools, no fixture-CRM identities sourced from entered phones.
    """
    if "shop_pricing" in g: return g.shop_pricing
    spec=importlib.util.spec_from_file_location("storefront_btc_pricing_snapshot",ROOT/"eval"/"mock_tools.py")
    mod=importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    mod.PRODUCTS=list(_all_products()[0].values())
    mod._BY_SKU={p["sku"]:p for p in mod.PRODUCTS}
    mod._VAR={v["sku"]:(p,v) for p in mod.PRODUCTS for v in p["variants"]}
    mod.PROMOS=[json.loads(r[0]) for r in db().execute("SELECT data FROM promos WHERE enabled=1 ORDER BY rowid")]
    mod.CRM=[]; mod.REF=db().execute("SELECT v FROM meta WHERE k='reference_date'").fetchone()[0]
    u=current_user(); owner=(u or {}).get("id")
    used=set();owned=set(); second_used=False
    if owner:
        for r in db().execute("SELECT status,data FROM orders WHERE owner=? AND status!='cancelled'",(owner,)):
            d=json.loads(r["data"]);codes=d.get("promotions",[])
            used.update((owner,code) for code in codes)
            if d.get("business_date")==mod.REF and "AIR-2ND-50" in codes: second_used=True
            if r["status"]=="delivered": owned.update(i["parent_sku"] for i in d["items"])
    mod._ONCE_USED=used; mod._owned_skus=lambda key:owned if owner and key==owner else set()
    g.shop_pricing=(mod,owner,second_used)
    return g.shop_pricing
def quote_product(sku):
    if not get_product(sku): fail("not_found","Không tìm thấy sản phẩm.",404)
    mod,owner,_=_pricing(); q=mod.pricing_get_quote(sku,on=mod.REF,customer_phone=owner)
    final=max(0,q["final_price_vnd"])
    savings=q["list_price_vnd"]-final
    # An admin price override can be smaller than a fixed BTC discount. Keep the
    # organizer's choice of promo, but expose only the effective savings.
    applied=[]
    for promo in q["applied_promos"]:
        discount=min(savings,max(0,promo["discount_vnd"]))
        applied.append(dict(promo,discount_vnd=discount))
        savings-=discount
    return {"sku":sku,"list_price_vnd":q["list_price_vnd"],"final_price_vnd":final,
            "applied_promos":applied,"freeship":q["freeship"]}
def _destination(b):
    addr=field(b.get("address"),"address",400,5); phone=field(b.get("phone"),"phone",30)
    if not re.fullmatch(r"[+]?[\d ()-]+",phone) or not 9<=sum(c.isdigit() for c in phone)<=15: fail("invalid_phone","Số điện thoại không hợp lệ.")
    rec=field(b.get("recipient") or (current_user() or {}).get("name") or "Khách","recipient",100)
    local=boolfield(b.get("local_delivery",False),"local_delivery")
    if str(b.get("payment","COD")).upper()!="COD": fail("payment_unavailable","Bản demo chỉ hỗ trợ COD.")
    return {"recipient":rec,"phone":phone,"address":addr,"local_delivery":local,"payment":"COD"}
def _quote(dest):
    cart=current_cart()
    if not cart["items"]: fail("empty_cart","Giỏ hàng trống.",409)
    for i in cart["items"]:
        if not i["active"] or i["qty"]>i["stock"]: fail("out_of_stock","Không đủ tồn kho cho "+i["sku"],409)
    mod,owner,second=_pricing()
    raw=mod.pricing_quote_order([{"sku":i["sku"],"qty":i["qty"]} for i in cart["items"]],on=mod.REF,customer_phone=owner,address=dest["address"],_second_item_used=second)
    if "error" in raw: fail("quote_failed","Không tính được giá từ catalog BTC.",409)
    lines=[]
    for i,line in zip(cart["items"],raw["lines"]):
        # Floor each unit, not the whole order: excess promo value on one
        # item must never reduce the price of a different item in the cart.
        units=[max(0,price) for price in line["unit_prices_vnd"]]
        lines.append({k:i[k] for k in ("sku","parent_sku","name","qty","price_vnd","image_url")} | {"unit_prices_vnd":units,"line_total_vnd":sum(units)})
    promos=sorted({p["promo_code"] for u in raw["units"] for p in u["applied_promos"]} | {p["promo_code"] for p in raw["order_promos"]})
    merchandise=sum(i["line_total_vnd"] for i in lines)
    bulky=any(any(w in (get_product(i["sku"])["category"]) for w in ("may-loc-nuoc","xe-day","ghe-o-to")) for i in lines)
    free_shipping=merchandise>=2000000 or any(code in promos for code in ("NAM-SHIP0","MOM-FREESHIP"))
    ship=0 if free_shipping else (25000 if dest["local_delivery"] else 35000)
    if bulky and not dest["local_delivery"]: ship+=30000
    # The organizer's order.create threshold applies to discounted merchandise.
    return {"items":lines,"subtotal_vnd":cart["subtotal_vnd"],"merchandise_vnd":merchandise,"discount_vnd":cart["subtotal_vnd"]-merchandise,
        "shipping_vnd":ship,"total_vnd":merchandise+ship,"promotions":promos,"cod_allowed":merchandise<=10000000,
        "needs_confirmation_call":merchandise>2000000,"business_date":mod.REF,"estimated_delivery":mod._eta(mod.REF,dest["address"])}
def _validate_price_totals(q):
    amounts=("subtotal_vnd","merchandise_vnd","discount_vnd","shipping_vnd","total_vnd")
    valid_amounts=all(type(q[k]) is int and q[k]>=0 for k in amounts)
    valid_lines=all(len(i["unit_prices_vnd"])==i["qty"] and
                    all(type(v) is int and 0<=v<=i["price_vnd"] for v in i["unit_prices_vnd"]) and
                    i["line_total_vnd"]==sum(i["unit_prices_vnd"]) for i in q["items"])
    if not (q["items"] and valid_amounts and valid_lines and
            q["subtotal_vnd"]==sum(i["price_vnd"]*i["qty"] for i in q["items"]) and
            q["merchandise_vnd"]==sum(i["line_total_vnd"] for i in q["items"]) and
            q["subtotal_vnd"]-q["discount_vnd"]==q["merchandise_vnd"] and
            q["total_vnd"]==q["merchandise_vnd"]+q["shipping_vnd"]):
        fail("invalid_quote_total","Không thể xác nhận tổng tiền. Vui lòng lấy lại báo giá.",409)
def _digest(u,dest,q):
    return hashlib.sha256(J([u["id"],dest,q]).encode()).hexdigest()
def _signer():
    from itsdangerous import URLSafeTimedSerializer
    return URLSafeTimedSerializer(current_app.secret_key,salt="sudocode-web-quote-v1")
@commerce_bp.post("/checkout/quote")
def quote_checkout():
    u=require("customer","admin","staff");dest=_destination(body());q=_quote(dest)
    _validate_price_totals(q)
    return dict(q,quote_token=_signer().dumps(_digest(u,dest,q)))
@commerce_bp.post("/checkout")
def checkout():
    from itsdangerous import BadSignature
    u=require("customer","admin","staff");b=body();dest=_destination(b)
    key=field(b.get("idempotency_key") or request.headers.get("Idempotency-Key"),"idempotency_key",120,8)
    token=field(b.get("quote_token"),"quote_token",500)
    fp=hashlib.sha256(J([token,dest]).encode()).hexdigest()
    prev=db().execute("SELECT * FROM orders WHERE owner=? AND idem=?",(u["id"],key)).fetchone()
    if prev:
        if prev["fingerprint"]!=fp: fail("idempotency_conflict","Mã xác nhận đã dùng cho giao dịch khác.",409)
        return order_dto(prev)
    q=_quote(dest)
    try: signed=_signer().loads(token,max_age=900)
    except BadSignature: fail("requote","Báo giá đã hết hạn. Vui lòng kiểm tra và xác nhận lại.",409)
    if not hmac.compare_digest(_digest(u,dest,q),signed): fail("requote","Giỏ hàng, địa chỉ hoặc báo giá đã thay đổi. Vui lòng xác nhận lại.",409)
    _validate_price_totals(q)
    if not q["cod_allowed"]: fail("cod_limit","Đơn hàng vượt hạn mức COD 10.000.000đ.",409)
    for i in q["items"]:
        cr=db().execute("UPDATE stock SET qty=qty-? WHERE sku=? AND qty>=?",(i["qty"],i["sku"],i["qty"]))
        if cr.rowcount!=1: fail("out_of_stock","Không đủ tồn kho.",409)
    oid="SC-"+secrets.token_hex(6).upper(); created=now()
    data=dict(q,**dest); data["timeline"]=[{"status":"pending","created_at":created}]
    db().execute("INSERT INTO orders VALUES(?,?,?,NULL,?,?,?,?)",(oid,u["id"],"pending",key,fp,J(data),created))
    db().execute("DELETE FROM cart WHERE owner=?",(cart_owner(),))
    audit("order.create",oid,"COD")
    return order_dto(db().execute("SELECT * FROM orders WHERE id=?",(oid,)).fetchone()),201

def order_dto(r,redact=False):
    d=json.loads(r["data"])
    out=d|{"id":r["id"],"order_id":r["id"],"created_at":r["created"],"status":r["status"],"assigned_to":r["assigned"]}
    if redact:
        out={k:out[k] for k in ("id","order_id","status","created_at","assigned_to","total_vnd","needs_confirmation_call")}
        out.update({"items":[],"requests":[],"unassigned":True})
    else:
        out["requests"]=[{"id":s["id"],"order_id":r["id"],"type":s["kind"],"status":s["status"],"message":s["message"],"created_at":s["created"]} for s in db().execute("SELECT * FROM requests WHERE order_id=? ORDER BY created DESC",(r["id"],))]
    return out
def customer_orders():
    u=require()
    return [order_dto(r) for r in db().execute("SELECT * FROM orders WHERE owner=? ORDER BY created DESC,id DESC",(u["id"],))]
def get_customer_order(order_id):
    u=require();r=db().execute("SELECT * FROM orders WHERE owner=? AND id=?",(u["id"],order_id)).fetchone()
    if not r: fail("not_found","Không tìm thấy đơn hàng của bạn.",404)
    return order_dto(r)
@commerce_bp.get("/orders")
def orders_view(): return {"items":customer_orders()}
@commerce_bp.get("/orders/<oid>")
def order_view(oid): return get_customer_order(oid)
@commerce_bp.post("/orders/<oid>/requests")
def request_support(oid):
    o=get_customer_order(oid); b=body(); kind=b.get("type")
    if kind not in {"support","exchange","return","address_change"}: fail("invalid_type","Loại yêu cầu không hợp lệ.")
    if kind in {"exchange","return"}:
        if o["status"]!="delivered": fail("not_delivered","Chỉ tiếp nhận đổi/trả sau khi giao thành công.",409)
        # Requests are triaged by staff; eligibility, inspection and any refund are separate actions.
    if kind=="address_change" and o["status"] not in {"pending","confirmed"}: fail("cannot_update","Đơn đã qua giai đoạn đổi địa chỉ.",409)
    msg=field(b.get("message"),"message",1500,3); rid="RQ-"+secrets.token_hex(5).upper()
    if db().execute("SELECT 1 FROM requests WHERE order_id=? AND kind=? AND status='open'",(oid,kind)).fetchone(): fail("already_open","Đã có yêu cầu loại này chờ xử lý.",409)
    db().execute("INSERT INTO requests VALUES(?,?,?,?,?,?)",(rid,oid,kind,msg,"open",now()))
    audit("request.create",rid,kind)
    return {"id":rid,"order_id":oid,"type":kind,"status":"open"},201
@commerce_bp.get("/staff/orders")
def staff_orders():
    u=require("staff","admin"); admin=u["role"]=="admin"
    rows=db().execute("SELECT * FROM orders WHERE ? OR assigned=? OR (assigned IS NULL AND status='pending') ORDER BY created DESC,id DESC",(admin,u["id"])).fetchall()
    return {"items":[order_dto(r,redact=not admin and not r["assigned"]) for r in rows]}
def _staff_record(oid,u):
    r=db().execute("SELECT * FROM orders WHERE id=?",(oid,)).fetchone()
    if not r or (u["role"]!="admin" and r["assigned"] not in (None,u["id"])): fail("not_found","Không tìm thấy đơn trong phạm vi xử lý.",404)
    return r
@commerce_bp.patch("/staff/orders/<oid>")
def update_staff_order(oid):
    u=require("staff","admin"); r=_staff_record(oid,u); b=body(); dest=b.get("status"); actor=r["assigned"] or u["id"]
    if b.get("action")=="claim" and not dest:
        if r["status"]!="pending": fail("not_pending","Đơn này không chờ tiếp nhận.",409)
        db().execute("UPDATE orders SET assigned=? WHERE id=?",(actor,oid))
        audit("order.claim",oid)
    else:
        if dest not in MOVES.get(r["status"],()): fail("invalid_transition","Không được chuyển sang trạng thái này.",409)
        if r["assigned"] is None and u["role"]!="admin" and dest!="confirmed": fail("must_claim","Hãy nhận đơn trước khi xử lý.",409)
        d=json.loads(r["data"]); d.setdefault("timeline",[]).append({"status":dest,"created_at":now()})
        if dest=="cancelled":
            for i in d["items"]: db().execute("UPDATE stock SET qty=qty+? WHERE sku=?",(i["qty"],i["sku"]))
        db().execute("UPDATE orders SET status=?,assigned=?,data=? WHERE id=?",(dest,actor,J(d),oid))
        audit("order.status",oid,r["status"]+" → "+dest)
    return order_dto(_staff_record(oid,u))
@commerce_bp.post("/staff/requests/<rid>")
def handle_request(rid):
    u=require("staff","admin"); ref=db().execute("SELECT * FROM requests WHERE id=?",(rid,)).fetchone()
    if not ref: fail("not_found","Không tìm thấy yêu cầu.",404)
    r=_staff_record(ref["order_id"],u)
    if not r["assigned"] and u["role"]!="admin": fail("must_claim","Hãy nhận đơn trước khi xử lý.",409)
    status=body().get("status")
    if status not in {"resolved","rejected"} or ref["status"]!="open": fail("invalid_transition","Không thể cập nhật yêu cầu.",409)
    db().execute("UPDATE requests SET status=? WHERE id=?",(status,rid))
    audit("request.status",rid,status)
    return {"id":rid,"status":status}

def _sku(s):
    s=field(s,"sku",80)
    if not re.fullmatch(r"[A-Za-z0-9_-]+",s): fail("invalid_sku","SKU chỉ gồm chữ, số, gạch ngang hoặc gạch dưới.")
    return s
def _image(s):
    if not isinstance(s,str) or len(s)>1000: fail("image_url","Đường dẫn ảnh không hợp lệ.")
    s=s.strip()
    if s and not (s.startswith("/static/") or (s.startswith("https://") and urlsplit(s).hostname and not urlsplit(s).username)):
        fail("image_url","Ảnh cần dùng HTTPS hoặc đường dẫn /static/ đã duyệt.")
    return s
@commerce_bp.get("/admin/products")
def admin_products():
    require("admin")
    return {"items":list(_all_products()[0].values())}
@commerce_bp.post("/admin/products")
def new_product():
    require("admin"); b=body(); sku=_sku(b.get("sku"));price=integer(b.get("price_vnd"),"price_vnd",0,2000000000)
    if get_product(sku): fail("sku_exists","SKU đã tồn tại.",409)
    p={"sku":sku,"name":field(b.get("name"),"name",200),"category":field(b.get("category"),"category",100),
       "brand":field(b.get("brand") or "Shop","brand",100),"list_price_vnd":price,"stock":integer(b.get("stock",0),"stock",0,1000000),
       "active":boolfield(b.get("active",True),"active"),"variants":[],"attributes":{},"image_url":_image(b.get("image_url",""))}
    db().execute("INSERT INTO products VALUES(?,?)",(sku,J(p)))
    db().execute("INSERT INTO stock VALUES(?,?,?)",(sku,sku,p["stock"]))
    audit("product.create",sku)
    g.pop("shop_products",None)
    return get_product(sku),201
@commerce_bp.patch("/admin/products/<sku>")
def edit_product(sku):
    require("admin"); b=body(); pub=get_product(sku)
    if not pub: fail("not_found","Không tìm thấy sản phẩm.",404)
    parent=pub["parent_sku"];p=json.loads(db().execute("SELECT data FROM products WHERE sku=?",(parent,)).fetchone()[0])
    allowed={"price_vnd","stock"} if parent!=sku else {"name","category","brand","price_vnd","stock","image_url","active"}
    if not b or set(b)-allowed: fail("invalid_fields","Một số trường không được chỉnh sửa ở cấp SKU này.")
    if "stock" in b:
        stock=integer(b["stock"],"stock",0,1000000)
        if p["variants"] and sku==parent:
            if stock!=pub["stock"]: fail("variant_stock","Sản phẩm có biến thể: hãy chỉnh kho trên từng SKU biến thể.")
        else: db().execute("UPDATE stock SET qty=? WHERE sku=?",(stock,sku))
    if "price_vnd" in b:
        price=integer(b["price_vnd"],"price_vnd",0,2000000000)
        if sku==parent:
            if any(price+v.get("price_delta_vnd",0)<0 for v in p["variants"]): fail("invalid_price","Giá biến thể không thể âm.")
            p["list_price_vnd"]=price
        else:
            for v in p["variants"]:
                if v["variant_sku"]==sku: v["price_delta_vnd"]=price-p["list_price_vnd"]
    for key in ("name","category","brand"):
        if key in b: p[key]=field(b[key],key,200 if key=="name" else 100)
    if "image_url" in b: p["image_url"]=_image(b["image_url"])
    if "active" in b:
        p["active"]=boolfield(b["active"],"active")
        if p["attributes"].get("discontinued") and p["active"]: fail("discontinued","Mẫu đã ngừng theo catalog BTC.")
    db().execute("UPDATE products SET data=? WHERE sku=?",(J(p),parent))
    audit("product.update",sku,", ".join(sorted(b)))
    g.pop("shop_products",None)
    return get_product(sku)
@commerce_bp.get("/admin/promotions")
def promo_list():
    require("admin")
    return {"items":[json.loads(r["data"])|{"enabled":bool(r["enabled"])} for r in db().execute("SELECT * FROM promos ORDER BY rowid")]}
@commerce_bp.patch("/admin/promotions/<code>")
def promo_toggle(code):
    require("admin");enabled=boolfield(body().get("enabled"),"enabled")
    cr=db().execute("UPDATE promos SET enabled=? WHERE code=?",(int(enabled),code))
    if cr.rowcount!=1: fail("not_found","Không tìm thấy chương trình.",404)
    audit("promotion.toggle",code,str(enabled))
    return {"promo_code":code,"enabled":enabled}
@commerce_bp.get("/admin/users")
def users():
    require("admin");return {"items":[dict(r) for r in db().execute("SELECT id,email,name,role FROM users ORDER BY name")]}
@commerce_bp.patch("/admin/users/<key>")
def users_role(key):
    actor=require("admin");role=body().get("role")
    if role not in ROLES: fail("invalid_role","Vai trò không hợp lệ.")
    old=db().execute("SELECT id,role FROM users WHERE id=?",(key,)).fetchone()
    if not old: fail("not_found","Không tìm thấy tài khoản.",404)
    if actor["id"]==key and actor["role"]!=role: fail("self_role","Không thể tự gỡ quyền quản trị.",409)
    if old["role"] in {"admin","staff"} and role=="customer":
        # Return pending claims to the queue; administrators retain visibility for later fulfillment.
        db().execute("UPDATE orders SET assigned=NULL WHERE assigned=? AND status='pending'",(key,))
    db().execute("UPDATE users SET role=? WHERE id=?",(role,key))
    audit("user.role",key,old["role"]+" → "+role)
    return dict(db().execute("SELECT id,email,name,role FROM users WHERE id=?",(key,)).fetchone())
@commerce_bp.get("/admin/audit")
def audit_list():
    require("admin")
    return {"items":[{"id":r["id"],"actor":r["actor"],"action":r["action"],"target":r["target"],"detail":r["detail"],"created_at":r["created"]}
                     for r in db().execute("SELECT * FROM audit ORDER BY id DESC LIMIT 250")]}
