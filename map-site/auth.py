"""Persistent accounts and sessions; standalone loopback API or map-server mixin."""

import argparse
from game_content_policy import ContentPolicyError, validate_payload, redact_payload
import base64
import binascii
from contextlib import contextmanager
import hashlib
import hmac
from http.cookies import SimpleCookie, CookieError
from http.server import BaseHTTPRequestHandler, HTTPServer
try:
    from http.server import ThreadingHTTPServer
except ImportError:
    from socketserver import ThreadingMixIn
    class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
        daemon_threads = True
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import struct
import threading
import time
import unicodedata
from urllib.parse import urlsplit
import zlib

SESSION_SECONDS = 30 * 86400
ITERATIONS = 600_000
COOKIE = "tk_session"
PREFIX = "/api/account/"
MAX_BODY = 200_000
PASSWORD_SLOTS = threading.BoundedSemaphore(2)


class AccountError(Exception):
    def __init__(self, message, status=400):
        self.status = status
        super().__init__(message)


def username_key(value):
    if not isinstance(value, str):
        raise AccountError("请输入用户名。")
    value = unicodedata.normalize("NFKC", value).strip()
    if not 2 <= len(value) <= 24 or not all(c.isalnum() or c in "_-" for c in value):
        raise AccountError("用户名需为 2–24 个字，可使用中文、字母、数字、下划线和短横线。")
    return value, value.casefold()


def password_value(value):
    if not isinstance(value, str) or not 10 <= len(value) <= 128:
        raise AccountError("密码需为 10–128 个字符。")
    return value


def password_hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, ITERATIONS)


def avatar_png(value):
    """Accept only a small, structurally decoded PNG; discard ancillary metadata."""
    if value in (None, ""):
        return None
    try:
        if not isinstance(value, str) or len(value) > 150_000 or not value.startswith("data:image/png;base64,"):
            raise ValueError()
        data = base64.b64decode(value.split(",", 1)[1], validate=True)
        if data[:8] != b"\x89PNG\r\n\x1a\n":
            raise ValueError()
        offset, ihdr, chunks, ended = 8, None, [], False
        while offset < len(data):
            size = struct.unpack(">I", data[offset:offset + 4])[0]
            tag = data[offset + 4:offset + 8]
            payload = data[offset + 8:offset + 8 + size]
            end = offset + 12 + size
            if end > len(data) or len(tag) != 4 or binascii.crc32(tag + payload) & 0xffffffff != struct.unpack(">I", data[end - 4:end])[0]:
                raise ValueError()
            if ihdr is None and tag != b"IHDR":
                raise ValueError()
            if tag == b"IHDR":
                if ihdr is not None or size != 13:
                    raise ValueError()
                width, height, depth, color, compression, filtering, interlace = struct.unpack(">IIBBBBB", payload)
                if (width, height, depth, compression, filtering, interlace) != (128, 128, 8, 0, 0, 0) or color not in (2, 6):
                    raise ValueError()
                ihdr = payload
            elif tag == b"IDAT":
                chunks.append(payload)
            elif tag == b"IEND":
                if size or end != len(data):
                    raise ValueError()
                ended = True
            elif tag[0] & 32 == 0:
                raise ValueError()
            offset = end
        if not ended or not chunks:
            raise ValueError()
        stride = 1 + 128 * (4 if color == 6 else 3)
        decoder = zlib.decompressobj()
        pixels = decoder.decompress(b"".join(chunks), stride * 128 + 1)
        if len(pixels) != stride * 128 or not decoder.eof or decoder.unused_data or any(pixels[n] > 4 for n in range(0, len(pixels), stride)):
            raise ValueError()

        def chunk(tag, content):
            return struct.pack(">I", len(content)) + tag + content + struct.pack(">I", binascii.crc32(tag + content) & 0xffffffff)
        return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b"")
    except (ValueError, TypeError, struct.error, binascii.Error, zlib.error, IndexError):
        raise AccountError("头像读取失败，请重新选择图片。") from None


class AccountStore:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self.connect() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY, username TEXT NOT NULL, username_key TEXT NOT NULL UNIQUE,
                    salt BLOB NOT NULL, password_hash BLOB NOT NULL, avatar BLOB, created_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    expires_at INTEGER NOT NULL, created_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS session_user ON sessions(user_id);
                CREATE TABLE IF NOT EXISTS attempts (bucket TEXT PRIMARY KEY, starts_at INTEGER NOT NULL, count INTEGER NOT NULL);
                PRAGMA user_version=1;
            """)
        os.chmod(self.path, 0o600)
        self.dummy_salt = b"tiankang-unknown-account"
        self.dummy_hash = password_hash("unassigned-dummy-password", self.dummy_salt)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(str(self.path), timeout=8)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def throttle(self, bucket, limit, window):
        now = int(time.time())
        bucket = hashlib.sha256(bucket.encode()).hexdigest()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM attempts WHERE starts_at < ?", (now - 86400,))
            row = db.execute("SELECT * FROM attempts WHERE bucket=?", (bucket,)).fetchone()
            if row and row["starts_at"] > now - window:
                if row["count"] >= limit:
                    raise AccountError("操作过于频繁，请稍后再试。", 429)
                db.execute("UPDATE attempts SET count=count+1 WHERE bucket=?", (bucket,))
            else:
                db.execute("INSERT OR REPLACE INTO attempts VALUES (?, ?, 1)", (bucket, now))

    @staticmethod
    def token_hash(token):
        return hashlib.sha256(token.encode()).hexdigest()

    def new_session(self, db, user_id, old_token):
        now, token = int(time.time()), secrets.token_urlsafe(32)
        db.execute("DELETE FROM sessions WHERE expires_at<=? OR token_hash=?", (now, self.token_hash(old_token)))
        db.execute("DELETE FROM sessions WHERE token_hash IN (SELECT token_hash FROM sessions WHERE user_id=? ORDER BY created_at DESC LIMIT -1 OFFSET 9)", (user_id,))
        db.execute("INSERT INTO sessions VALUES (?, ?, ?, ?)", (self.token_hash(token), user_id, now + SESSION_SECONDS, now))
        return token

    @staticmethod
    def public_user(row):
        return {"id": row["id"], "username": row["username"], "isAdmin": row["username_key"] == '陆白', "avatarUrl": (
            PREFIX + "avatar?v=" + hashlib.sha256(row["avatar"]).hexdigest()[:16] if row["avatar"] else None)}

    def current(self, token):
        if not token or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
            return None
        with self.connect() as db:
            return db.execute("SELECT users.* FROM sessions JOIN users ON users.id=sessions.user_id WHERE token_hash=? AND expires_at>?", (self.token_hash(token), int(time.time()))).fetchone()

    def register(self, payload, ip, old_token=""):
        self.throttle("register:" + ip, 5, 3600)
        username, key = username_key(payload.get("username"))
        password = password_value(payload.get("password"))
        avatar = avatar_png(payload.get("avatar"))
        salt = secrets.token_bytes(32)
        digest = password_hash(password, salt)
        try:
            with self.connect() as db:
                identity = secrets.token_hex(16)
                db.execute("INSERT INTO users VALUES (?, ?, ?, ?, ?, ?, ?)", (identity, username, key, salt, digest, avatar, int(time.time())))
                token = self.new_session(db, identity, old_token)
                row = db.execute("SELECT * FROM users WHERE id=?", (identity,)).fetchone()
        except sqlite3.IntegrityError:
            raise AccountError("这个用户名已被使用，请换一个。", 409) from None
        return self.public_user(row), token

    def login(self, payload, ip, old_token=""):
        self.throttle("login:" + ip, 30, 900)
        try:
            _, key = username_key(payload.get("username"))
            password = password_value(payload.get("password"))
        except AccountError:
            raise AccountError("用户名或密码不正确。", 401) from None
        self.throttle("login-user:" + key + ":" + ip, 10, 900)
        with self.connect() as db:
            row = db.execute("SELECT * FROM users WHERE username_key=?", (key,)).fetchone()
        candidate = password_hash(password, row["salt"] if row else self.dummy_salt)
        if not hmac.compare_digest(candidate, row["password_hash"] if row else self.dummy_hash) or row is None:
            raise AccountError("用户名或密码不正确。", 401)
        with self.connect() as db:
            token = self.new_session(db, row["id"], old_token)
        return self.public_user(row), token

    def logout(self, token):
        with self.connect() as db:
            db.execute("DELETE FROM sessions WHERE token_hash=?", (self.token_hash(token),))

    def set_avatar(self, token, value):
        row = self.current(token)
        if row is None:
            raise AccountError("请先登录。", 401)
        avatar = avatar_png(value)
        with self.connect() as db:
            db.execute("UPDATE users SET avatar=? WHERE id=?", (avatar, row["id"]))
            row = db.execute("SELECT * FROM users WHERE id=?", (row["id"],)).fetchone()
        return self.public_user(row)


class AccountHandlerMixin:
    def account_cookie(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
            return cookie[COOKIE].value if COOKIE in cookie else ""
        except (ValueError, AttributeError, CookieError):
            return ""

    def account_response(self, status, data, token=None, mime="application/json; charset=utf-8", headers=None):
        if not isinstance(data, bytes):
            data = redact_payload(data)
        body = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        if token is not None:
            age = SESSION_SECONDS if token else 0
            secure = "; Secure" if self.server.account_origin.startswith("https:") else ""
            self.send_header("Set-Cookie", f"{COOKIE}={token}; Path=/; Max-Age={age}; HttpOnly; SameSite=Lax{secure}")
            self.send_header("Set-Cookie", f"{COOKIE}=; Path=/api/account/; Max-Age=0; HttpOnly; SameSite=Lax{secure}")
        if status == 429:
            self.send_header("Retry-After", "900")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def current_account(self, required=True):
        row = self.server.accounts.current(self.account_cookie())
        if row is None and required:
            raise AccountError("请先登录。", 401)
        return row

    def require_account_write(self):
        expected = self.server.account_origin or "http://127.0.0.1:" + str(self.server.server_port)
        allowed = {expected}
        if not self.server.account_origin:
            allowed.add("http://localhost:" + str(self.server.server_port))
        if (self.headers.get("Origin") not in allowed or self.headers.get("X-Tiankang-Request") != "1"
                or self.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none")):
            raise AccountError("请求来源无效，请刷新页面。", 403)
        if self.headers.get_content_type() != "application/json" or self.headers.get("Transfer-Encoding"):
            raise AccountError("请求格式无效。", 415)

    def read_account_json(self, maximum=MAX_BODY):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise AccountError("请求格式无效。") from None
        if not 0 < length <= maximum:
            raise AccountError("请求内容过大或为空。", 413)
        self.connection.settimeout(10)
        try:
            payload = json.loads(self.rfile.read(length))
        except (ValueError, UnicodeError):
            raise AccountError("请求格式无效。") from None
        if not isinstance(payload, dict):
            raise AccountError("请求格式无效。")
        try:
            validate_payload(payload)
        except ContentPolicyError as exc:
            raise AccountError(str(exc)) from None
        return payload

    def handle_account(self):
        path = urlsplit(self.path).path
        if not path.startswith(PREFIX):
            return False
        self.close_connection = True
        try:
            store, token = self.server.accounts, self.account_cookie()
            if self.command in ("GET", "HEAD"):
                row = store.current(token)
                if path == PREFIX + "session":
                    self.account_response(200, {"user": store.public_user(row) if row else None}, token=token if row else ("" if token else None))
                elif path == PREFIX + "avatar":
                    if row is None or not row["avatar"]:
                        raise AccountError("头像不存在。", 404)
                    self.account_response(200, row["avatar"], mime="image/png")
                else:
                    raise AccountError("接口不存在。", 404)
                return True
            if self.command != "POST":
                raise AccountError("不支持此操作。", 405)
            if path not in {PREFIX + action for action in ("register", "login", "logout", "avatar")}:
                raise AccountError("接口不存在。", 404)
            self.require_account_write()
            payload = self.read_account_json()
            ip = self.client_address[0]
            if self.server.account_proxy and ip == "127.0.0.1":
                ip = self.headers.get("X-Real-IP", ip)
            if path in (PREFIX + "register", PREFIX + "login"):
                if not PASSWORD_SLOTS.acquire(blocking=False):
                    raise AccountError("登录服务繁忙，请稍后重试。", 503)
                try:
                    action = store.register if path.endswith("register") else store.login
                    user, fresh = action(payload, ip, token)
                finally:
                    PASSWORD_SLOTS.release()
                self.account_response(201 if path.endswith("register") else 200, {"user": user}, fresh)
            elif path == PREFIX + "logout":
                store.logout(token)
                self.account_response(200, {"user": None}, "")
            else:
                store.throttle("avatar:" + ip, 30, 900)
                self.account_response(200, {"user": store.set_avatar(token, payload.get("avatar"))})
        except AccountError as exc:
            self.account_response(exc.status, {"error": str(exc)})
        except sqlite3.Error:
            self.account_response(503, {"error": "账号服务暂时不可用，请稍后重试。"})
        return True


class AccountHandler(AccountHandlerMixin, BaseHTTPRequestHandler):
    def do_GET(self):
        if not self.handle_account():
            self.account_response(404, {"error": "接口不存在。"})

    do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_GET

    def log_message(self, *_args):
        pass


def attach_accounts(server, path, origin="", proxy=False):
    server.accounts = AccountStore(path)
    server.account_origin, server.account_proxy = origin.rstrip("/"), proxy
    server.daemon_threads = True
    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8790)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--proxy", action="store_true")
    args = parser.parse_args()
    server = attach_accounts(ThreadingHTTPServer(("127.0.0.1", args.port), AccountHandler), args.database, args.origin, args.proxy)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
