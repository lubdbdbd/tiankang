"""Account integration checks use isolated SQLite databases and loopback HTTP."""
import base64
import binascii
from concurrent.futures import ThreadPoolExecutor
from http.cookiejar import CookieJar
import json
from pathlib import Path
import sqlite3
import struct
import sys
import tempfile
import threading
import time
import unittest
from urllib.error import HTTPError
from urllib.request import build_opener, HTTPCookieProcessor, Request
import zlib

SITE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SITE))
import auth
import server as map_server


def png_avatar(color=(45, 81, 75, 255)):
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", binascii.crc32(tag + data) & 0xffffffff)
    data = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 128, 128, 8, 6, 0, 0, 0))
    data += chunk(b"IDAT", zlib.compress((b"\0" + bytes(color) * 128) * 128)) + chunk(b"IEND", b"")
    return "data:image/png;base64," + base64.b64encode(data).decode()


class AccountTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix=".account-test-", dir=SITE / "tests")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "public").mkdir()
        (self.root / "public/index.html").write_text("test", encoding="utf-8")
        (self.root / "public/login.html").write_text("login", encoding="utf-8")
        (self.root / "public/account.js").write_text("// login", encoding="utf-8")
        (self.root / "data").mkdir()
        (self.root / "data/map.json").write_text(json.dumps({'schemaVersion':1,'width':10240,'height':10240}), encoding="utf-8")
        (self.root / "data/buildings.json").write_text(json.dumps({'schemaVersion':1,'revision':1,'buildings':[]}), encoding="utf-8")
        self.path = self.root / ".accounts/accounts.sqlite3"
        self.start()
        self.addCleanup(self.stop)
        self.jar = CookieJar()
        self.client = build_opener(HTTPCookieProcessor(self.jar))

    def start(self):
        self.http = map_server.make_server(self.root, 0, self.path)
        self.base = "http://127.0.0.1:" + str(self.http.server_port)
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.http.shutdown()
        self.http.server_close()
        self.thread.join(3)

    def api(self, action="session", payload=None, headers=None, client=None):
        request_headers = {"Origin": self.base, "Content-Type": "application/json", "X-Tiankang-Request": "1"}
        if headers:
            request_headers.update(headers)
        request = Request(self.base + auth.PREFIX + action, data=json.dumps(payload).encode() if payload is not None else None, headers=request_headers)
        try:
            response = (client or self.client).open(request)
        except HTTPError as error:
            response = error
        with response:
            data = response.read()
            return response.status, json.loads(data) if response.headers.get_content_type() == "application/json" else data, response.headers

    def register(self, name="测试用户", avatar=None):
        return self.api("register", {"username": name, "password": "sample-password-987", "avatar": avatar})

    def test_registration_auto_login_cookie_and_private_hash_storage(self):
        status, result, headers = self.register()
        self.assertEqual(status, 201)
        self.assertEqual(result["user"]["username"], "测试用户")
        self.assertIsNone(result["user"]["avatarUrl"])
        cookie = headers["Set-Cookie"]
        for required in ("HttpOnly", "SameSite=Lax", "Max-Age=2592000", "Path=/;"):
            self.assertIn(required, cookie)
        self.assertEqual(self.api()[1], result)
        with self.http.accounts.connect() as db:
            row = db.execute("SELECT salt, password_hash FROM users").fetchone()
            session = db.execute("SELECT token_hash FROM sessions").fetchone()[0]
        self.assertEqual((len(row[0]), len(row[1]), len(session)), (32, 32, 64))
        self.assertNotIn("sample-password", str(row))
        self.assertNotIn(session, cookie)

    def test_username_normalization_and_duplicate_conflict(self):
        self.assertEqual(self.register("Ａlice")[0], 201)
        self.assertEqual(self.register("alice")[0], 409)
        self.assertEqual(self.api("logout", {})[0], 200)
        self.assertEqual(self.api("login", {"username": " ALICE ", "password": "sample-password-987"})[0], 200)

    def test_password_and_username_validation(self):
        for name, password in (("a", "long-password"), ("bad<script>", "long-password"), ("valid", "short"), ("valid", "x" * 129)):
            self.assertEqual(self.api("register", {"username": name, "password": password})[0], 400)
        with self.http.accounts.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM users").fetchone()[0], 0)

    def test_wrong_password_and_unknown_user_have_same_error(self):
        self.register()
        known = self.api("login", {"username": "测试用户", "password": "wrong-password"})
        unknown = self.api("login", {"username": "不存在的用户", "password": "wrong-password"})
        self.assertEqual(known[:2], unknown[:2])
        self.assertEqual(known[0], 401)

    def test_logout_revokes_cookie_replay_and_is_idempotent(self):
        self.register()
        cookie = next(iter(self.jar)).value
        self.assertEqual(self.api("logout", {})[0], 200)
        self.assertIsNone(self.api()[1]["user"])
        replay = self.api(headers={"Cookie": "tk_session=" + cookie})
        self.assertIsNone(replay[1]["user"])
        self.assertIn("Max-Age=0", replay[2]["Set-Cookie"])
        self.assertEqual(self.api("logout", {})[0], 200)

    def test_login_rotates_existing_session(self):
        self.register()
        old = next(iter(self.jar)).value
        self.assertEqual(self.api("login", {"username": "测试用户", "password": "sample-password-987"})[0], 200)
        self.assertNotEqual(next(iter(self.jar)).value, old)
        self.assertIsNone(self.api(headers={"Cookie": "tk_session=" + old})[1]["user"])

    def test_cookie_survives_server_and_database_reopen(self):
        result = self.register()[1]
        self.stop()
        self.start()
        self.assertEqual(self.api()[1], result)

    def test_expired_and_forged_sessions_are_cleared(self):
        self.register()
        with self.http.accounts.connect() as db:
            db.execute("UPDATE sessions SET expires_at=?", (int(time.time()) - 1,))
        self.assertIsNone(self.api()[1]["user"])
        self.assertIsNone(self.api(headers={"Cookie": "tk_session=forged"})[1]["user"])

    def test_cross_origin_and_form_posts_are_rejected(self):
        body = {"username": "测试用户", "password": "sample-password-987"}
        for headers in ({"Origin": "https://other.example"}, {"Origin": "null"}, {"X-Tiankang-Request": ""}, {"Sec-Fetch-Site": "cross-site"}):
            self.assertEqual(self.api("register", body, headers=headers)[0], 403)
        self.assertEqual(self.api("register", body, headers={"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.api("missing", {})[0], 404)

    def test_avatar_register_update_remove_and_authentication(self):
        image = png_avatar()
        status, result, _ = self.register(avatar=image)
        self.assertEqual(status, 201)
        self.assertTrue(result["user"]["avatarUrl"].startswith(auth.PREFIX))
        response = self.api("avatar")
        self.assertEqual((response[0], response[2].get_content_type()), (200, "image/png"))
        self.assertTrue(response[1].startswith(b"\x89PNG"))
        self.assertEqual(self.api("avatar", {"avatar": png_avatar((255, 0, 0, 255))})[0], 200)
        self.assertIsNone(self.api("avatar", {"avatar": None})[1]["user"]["avatarUrl"])
        self.assertEqual(self.api("avatar")[0], 404)
        self.api("logout", {})
        self.assertEqual(self.api("avatar", {"avatar": image})[0], 401)

    def test_invalid_avatar_does_not_create_account(self):
        bad = "data:image/png;base64," + base64.b64encode(b"<svg onload=alert(1)></svg>").decode()
        self.assertEqual(self.register(avatar=bad)[0], 400)
        corrupted = png_avatar()[:-5] + "AAAAA"
        self.assertEqual(self.register(avatar=corrupted)[0], 400)
        with self.http.accounts.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM users").fetchone()[0], 0)

    def test_avatar_is_isolated_between_accounts(self):
        self.register("用户甲", png_avatar())
        first = self.api()[1]["user"]["id"]
        second = build_opener(HTTPCookieProcessor(CookieJar()))
        self.api("register", {"username": "用户乙", "password": "sample-password-987"}, client=second)
        self.assertEqual(self.api("avatar", client=second)[0], 404)
        self.api("avatar", {"avatar": None, "userId": first}, client=second)
        self.assertEqual(self.api("avatar")[0], 200)

    def test_attempt_limits_persist_across_store_reopen(self):
        store = self.http.accounts
        for _ in range(3):
            store.throttle("test-bucket", 3, 900)
        reopened = auth.AccountStore(self.path)
        with self.assertRaises(auth.AccountError) as error:
            reopened.throttle("test-bucket", 3, 900)
        self.assertEqual(error.exception.status, 429)

    def test_concurrent_registration_uniqueness(self):
        store = self.http.accounts
        def create(_):
            try:
                store.register({"username": "并发用户", "password": "sample-password-987"}, "local-test")
                return 201
            except auth.AccountError as error:
                return error.status
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(create, range(2))), [201, 409])

    def test_accounts_do_not_expose_database_or_map_write_routes(self):
        for route in ("/.accounts/accounts.sqlite3", "/auth.py", "/runtime/auth.py", "/accounts.sqlite3", "/api/account/../auth.py"):
            with self.assertRaises(HTTPError) as error:
                self.client.open(self.base + route)
            self.assertEqual(error.exception.code, 404)
        with self.assertRaises(HTTPError) as error:
            self.client.open(Request(self.base + "/data/buildings.json", data=b"{}"))
        self.assertEqual(error.exception.code, 405)

    def test_https_configuration_marks_cookie_secure(self):
        self.http.account_origin = "https://map.example"
        status, _, headers = self.api("register", {"username": "安全用户", "password": "sample-password-987"}, {"Origin": "https://map.example"})
        self.assertEqual(status, 201)
        self.assertIn("; Secure", headers["Set-Cookie"])

    def test_anonymous_users_only_get_login_resources(self):
        with self.client.open(self.base + "/") as response:
            self.assertIn("/login.html?next=", response.url)
            self.assertEqual(response.read(), b"login")
        with self.client.open(self.base + "/account.js") as response:
            self.assertEqual(response.status, 200)
        with self.assertRaises(HTTPError) as error:
            self.client.open(self.base + "/data/map.json")
        self.assertEqual(error.exception.code, 401)
        self.register()
        with self.client.open(self.base + "/") as response:
            self.assertEqual(response.read(), b"test")
        with self.client.open(self.base + "/data/map.json") as response:
            self.assertEqual(json.loads(response.read())['width'], 10240)


if __name__ == "__main__":
    unittest.main()
