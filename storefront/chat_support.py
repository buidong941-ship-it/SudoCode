"""Web-only human-assistance queue. A submitted request does not dial or message anyone."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from datetime import datetime, timedelta, timezone

from flask import jsonify, request, session
from . import commerce

_SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_requests (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL REFERENCES users(id),
    idem TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    assigned TEXT REFERENCES users(id),
    phone TEXT NOT NULL,
    preferred TEXT NOT NULL,
    topic TEXT NOT NULL,
    created TEXT NOT NULL,
    updated TEXT NOT NULL,
    UNIQUE(owner,idem)
)
"""


def _conn():
    c = commerce.db()
    c.execute(_SCHEMA)
    return c


def _checked_post():
    if not request.is_json:
        commerce.fail("json_required", "Vui lòng gửi biểu mẫu JSON.",415)
    csrf = request.headers.get("X-CSRF-Token","")
    expected = session.get("csrf","")
    if not csrf or not expected or not csrf.isascii() or not hmac.compare_digest(csrf,expected):
        commerce.fail("csrf","Phiên đã thay đổi. Vui lòng tải lại trang.",403)
    b = request.get_json(silent=True)
    if not isinstance(b,dict):
        commerce.fail("invalid_form","Biểu mẫu không hợp lệ.")
    return b


def _dto(row, details=False):
    out = {"id":row["id"],"kind":row["kind"],"status":row["status"],
           "created_at":row["created"],"assigned_to":row["assigned"]}
    if details:
        out.update(contact_phone=row["phone"],preferred_at=row["preferred"],topic=row["topic"],
                   customer_name=row["customer_name"] if "customer_name" in row.keys() else None)
    return out


def own_requests():
    user=commerce.require()
    rows=_conn().execute("SELECT id,kind,status,created AS created_at FROM chat_requests WHERE owner=? ORDER BY created DESC LIMIT 20",(user["id"],))
    return [dict(r) for r in rows]


def register_support(bp):
    @bp.get("/api/chat/requests")
    def my_chat_requests():
        return {"items":own_requests()}

    @bp.post("/api/chat/requests")
    def create_chat_request():
        u=commerce.require(); b=_checked_post()
        kind=b.get("kind"); idem=b.get("idempotency_key")
        if kind not in ("callback","handoff") or b.get("confirmed") is not True:
            commerce.fail("confirmation_required","Hãy xác nhận trước khi gửi yêu cầu hỗ trợ.")
        if not isinstance(idem,str) or not re.fullmatch(r"[A-Za-z0-9_-]{12,80}",idem):
            commerce.fail("invalid_key","Thiếu mã xác nhận yêu cầu.")
        note=b.get("topic","")
        if not isinstance(note,str) or len(note)>250: commerce.fail("invalid_topic","Lời nhắn tối đa 250 ký tự.")
        phone=""; pref=""
        if kind=="callback":
            ph=b.get("phone")
            if not isinstance(ph,str) or not re.fullmatch(r"[+0-9 ()-]{9,25}",ph):
                commerce.fail("invalid_phone","Vui lòng nhập số điện thoại Việt Nam hợp lệ.")
            phone=re.sub(r"[ ()-]","",ph)
            if not re.fullmatch(r"(?:0|\+84)[1-9][0-9]{8}",phone):
                commerce.fail("invalid_phone","Số liên hệ cần bắt đầu bằng 0 hoặc +84.")
            pref=b.get("preferred_at","")
            if not isinstance(pref,str) or len(pref)>40: commerce.fail("invalid_time","Khung giờ không hợp lệ.")
            if pref:
                try:
                    dt=datetime.fromisoformat(pref.replace("Z","+00:00"))
                    if dt.tzinfo is None: raise ValueError()
                    when=datetime.now(timezone.utc)
                    if dt < when or dt > when + timedelta(days=90):raise ValueError()
                    pref=dt.astimezone(timezone(timedelta(hours=7))).isoformat(timespec="minutes")
                except (ValueError,OverflowError):
                    commerce.fail("invalid_time","Chọn giờ mong muốn trong 90 ngày tới (giờ Việt Nam).")
        fingerprint=hashlib.sha256(json.dumps([kind,phone,pref,note.strip()],ensure_ascii=False).encode()).hexdigest()
        c=_conn()
        with c:
            c.execute("BEGIN IMMEDIATE")
            previous=c.execute("SELECT * FROM chat_requests WHERE owner=? AND idem=?",(u["id"],idem)).fetchone()
            if previous:
                if not hmac.compare_digest(previous["fingerprint"],fingerprint):commerce.fail("request_conflict","Mã xác nhận đã dùng cho yêu cầu khác.",409)
                return jsonify(_dto(previous)),200
            # One outstanding ticket of a given type per user; retry cannot double-book.
            exists=c.execute("SELECT * FROM chat_requests WHERE owner=? AND kind=? AND status!='resolved'",(u["id"],kind)).fetchone()
            if exists: commerce.fail("open_request","Bạn đã có yêu cầu loại này đang chờ xử lý.",409)
            tid="CS-"+secrets.token_hex(5).upper(); stamp=commerce.now()
            c.execute("INSERT INTO chat_requests VALUES(?,?,?,?,?,'open',NULL,?,?,?,?,?)",
                      (tid,u["id"],idem,fingerprint,kind,phone,pref,note.strip(),stamp,stamp))
            commerce.audit("support.create",tid,kind)
            return jsonify(_dto(c.execute("SELECT * FROM chat_requests WHERE id=?",(tid,)).fetchone())),201

    @bp.get("/api/staff/chat-requests")
    def staff_chat_requests():
        u=commerce.require("staff","admin")
        query="SELECT t.*,u.name AS customer_name FROM chat_requests t JOIN users u ON u.id=t.owner "
        where,params=("",()) if u["role"]=="admin" else (" WHERE t.assigned=? OR t.status='open' ",(u["id"],))
        rows=_conn().execute(query+where+" ORDER BY t.created DESC,t.id DESC LIMIT 150",params)
        return {"items":[_dto(r,u["role"]=="admin" or r["assigned"]==u["id"]) for r in rows]}

    @bp.patch("/api/staff/chat-requests/<ticket_id>")
    def update_chat_request(ticket_id):
        u=commerce.require("staff","admin"); b=_checked_post(); c=_conn(); action=b.get("action")
        if action not in ("claim","resolve"): commerce.fail("invalid_action","Thao tác không hợp lệ.")
        with c:
            c.execute("BEGIN IMMEDIATE")
            row=c.execute("SELECT * FROM chat_requests WHERE id=?",(ticket_id,)).fetchone()
            if not row or (u["role"]!="admin" and row["assigned"] not in (None,u["id"])):
                commerce.fail("not_found","Không tìm thấy yêu cầu.",404)
            if action=="claim":
                if row["status"]!='open':commerce.fail("bad_state","Yêu cầu không còn chờ tiếp nhận.",409)
                c.execute("UPDATE chat_requests SET status='assigned',assigned=?,updated=? WHERE id=?",(u["id"],commerce.now(),ticket_id))
            else:
                if row["status"]!="assigned":commerce.fail("bad_state","Cần nhận xử lý trước khi hoàn tất.",409)
                c.execute("UPDATE chat_requests SET status='resolved',updated=? WHERE id=?",(commerce.now(),ticket_id))
            commerce.audit("support."+action,ticket_id)
            return _dto(c.execute("SELECT * FROM chat_requests WHERE id=?",(ticket_id,)).fetchone(),True)
