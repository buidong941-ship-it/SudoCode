"""Isolated HTTP storefront; the competition harness and fixtures stay unchanged."""
from __future__ import annotations

import os
import secrets
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

from flask import Flask, abort, jsonify, redirect, render_template, request


def _dev_key(directory: Path) -> str:
    """Keep local sessions on restart; never generate a world-readable key."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    keyfile = directory / 'storefront.secret'
    try:
        with keyfile.open(encoding='ascii') as f:
            return f.read().strip()
    except FileNotFoundError:
        pass
    value = secrets.token_urlsafe(48)
    # Write complete bytes before publishing the final name to other workers.
    from tempfile import mkstemp
    fd, name = mkstemp(prefix='.storefront-key-', dir=directory)
    try:
        with os.fdopen(fd, 'w', encoding='ascii') as f:
            f.write(value)
        try:
            os.link(name, keyfile)
        except FileExistsError:
            return keyfile.read_text(encoding='ascii').strip()
    finally:
        Path(name).unlink(missing_ok=True)
    return value


def create_app(config=None):
    from .commerce import commerce_bp, current_user
    from .chat import chat_bp
    root = Path(__file__).resolve().parent
    data_dir = Path(os.getenv('STOREFRONT_DATA_DIR', str(root / 'instance'))).expanduser().resolve()
    app = Flask(__name__, instance_path=str(data_dir))
    app.config.update(
        SECRET_KEY=os.getenv('STOREFRONT_SECRET_KEY'), STOREFRONT_DB=os.getenv('STOREFRONT_DB', str(data_dir / 'storefront.sqlite3')),
        STOREFRONT_ADMIN_EMAIL=os.getenv('STOREFRONT_ADMIN_EMAIL', ''),
        STOREFRONT_ADMIN_PASSWORD=os.getenv('STOREFRONT_ADMIN_PASSWORD', ''),
        STOREFRONT_STAFF_EMAIL=os.getenv('STOREFRONT_STAFF_EMAIL', ''),
        STOREFRONT_STAFF_PASSWORD=os.getenv('STOREFRONT_STAFF_PASSWORD', ''),
        SESSION_COOKIE_NAME='sudo_shop_session', SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Lax', SESSION_COOKIE_SECURE=os.getenv('STOREFRONT_HTTPS') == '1',
        PERMANENT_SESSION_LIFETIME=timedelta(days=7), MAX_CONTENT_LENGTH=64 * 1024,
    )
    if config:
        app.config.update(config)
    if not app.config['SECRET_KEY']:
        app.config['SECRET_KEY'] = _dev_key(data_dir)
    # Support a user-selected persistent database location in addition to the default.
    db_value = str(app.config.get('STOREFRONT_DB') or '')
    if db_value and db_value != ':memory:' and not db_value.startswith('file:'):
        Path(db_value).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)

    @app.before_request
    def same_origin_api():
        if not (request.path.startswith('/api/') and request.method not in ('GET','HEAD','OPTIONS')):
            return None
        origin = request.headers.get('Origin')
        if request.headers.get('Sec-Fetch-Site') == 'cross-site' or (origin and (urlsplit(origin).scheme, urlsplit(origin).netloc) != (request.scheme, request.host)):
            return jsonify(error='origin_mismatch', message='Yêu cầu phải xuất phát từ cửa hàng.'), 403
        return None

    @app.after_request
    def headers(response):
        response.headers.setdefault('X-Content-Type-Options', 'nosniff')
        response.headers.setdefault('Referrer-Policy', 'same-origin')
        response.headers.setdefault('X-Frame-Options', 'SAMEORIGIN')
        if not request.path.startswith('/static/'):
            response.headers['Cache-Control'] = 'no-store'
        return response

    app.register_blueprint(commerce_bp)
    app.register_blueprint(chat_bp)

    @app.get('/')
    @app.get('/products/<sku>')
    @app.get('/cart')
    @app.get('/checkout')
    @app.get('/orders')
    @app.get('/account')
    def shop(sku=None):
        return render_template('shop.html', sku=sku or '')

    @app.get('/admin')
    @app.get('/staff')
    def ops():
        user = current_user()
        if not user:
            return redirect('/account?next=' + request.path)
        if user['role'] not in ({'admin'} if request.path == '/admin' else {'staff','admin'}):
            abort(403)
        return render_template('ops.html', role=user['role'])

    @app.errorhandler(403)
    def denied(error):
        if request.path.startswith('/api/'):
            return jsonify(error='forbidden', message='Tài khoản không có quyền thực hiện thao tác này.'), 403
        return render_template('status.html', code=403, heading='Khu vực dành cho nhân viên', message='Tài khoản hiện tại không có quyền truy cập trang này.'), 403

    @app.errorhandler(404)
    def missing(error):
        if request.path.startswith('/api/'):
            return jsonify(error='not_found', message='Không tìm thấy tài nguyên.'), 404
        return render_template('status.html', code=404, heading='Không tìm thấy trang', message='Đường dẫn không tồn tại. Bạn có thể tiếp tục mua sắm từ trang chủ.'), 404

    return app
