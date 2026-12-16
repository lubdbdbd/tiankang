"""Authenticated workspace routing and independent module identities."""
from http.cookiejar import CookieJar
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener

SITE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SITE))
import server


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix=".workspace-test-", dir=SITE / "tests")
        self.addCleanup(self.temp.cleanup)
        self.http = server.make_server(SITE, 0, Path(self.temp.name) / "accounts.sqlite3")
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)
        self.base = "http://127.0.0.1:" + str(self.http.server_port)
        self.client = build_opener(HTTPCookieProcessor(CookieJar()))

    def stop(self):
        self.http.shutdown()
        self.http.server_close()
        self.thread.join(3)

    def register(self):
        request = Request(self.base + "/api/account/register", data=json.dumps({"username":"游戏入口验收", "password":"workspace-test-password"}).encode(),
            headers={"Origin":self.base, "Content-Type":"application/json", "X-Tiankang-Request":"1"})
        with self.client.open(request) as response:
            self.assertEqual(response.status, 201)

    def test_anonymous_modules_require_login_but_login_styles_remain_available(self):
        for path in ("/", "/map.html", "/characters.html"):
            with self.client.open(self.base + path) as response:
                self.assertIn("/login.html?next=", response.url)
                self.assertNotIn("天康城全圖", response.read().decode("utf-8"))
        with self.client.open(self.base + "/auth.css") as response:
            self.assertEqual(response.status, 200)
        for path in ("/workspace.css", "/workspace.js"):
            with self.assertRaises(HTTPError) as error:
                self.client.open(self.base + path)
            self.assertEqual(error.exception.code, 401)

    def test_root_is_game_and_map_branding_belongs_to_setting_view(self):
        self.register()
        with self.client.open(self.base + "/") as response:
            home = response.read().decode("utf-8")
            self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertRegex(home, r'<h1(?:\s[^>]*)?>游戏</h1>')
        self.assertIn('id="game-waiting"', home)
        self.assertNotIn('src="/dashboard.js"', home)
        self.assertNotIn("总控台", home)
        self.assertIn('href="/map.html">设定集查看</a>', home)
        self.assertEqual((SITE / "public/index.html").read_text(encoding="utf-8"), (SITE / "public/play.html").read_text(encoding="utf-8"))
        for alias in ("/index.html", "/play.html"):
            with self.client.open(self.base + alias) as response:
                self.assertEqual(response.read().decode("utf-8"), home)
        self.assertIn('href="/map.html"', home)
        self.assertIn('href="/characters.html"', home)
        self.assertNotIn("天康城全圖", home)
        self.assertNotIn("行政院監製", home)
        with self.client.open(self.base + "/map.html") as response:
            map_page = response.read().decode("utf-8")
        self.assertIn("<h1>天康城全圖</h1>", map_page)
        self.assertIn("徵羽出版社地圖部製 行政院監製", map_page)
        self.assertIn('class="app-navigation" aria-label="网站导航"', map_page)
        self.assertIn('href="/map.html" aria-current="page"', map_page)
        self.assertIn('href="/characters.html"', map_page)
        self.assertIn('data-account-open', map_page)
        self.assertIn('src="/workspace.js"', map_page)
        self.assertNotIn('class="map-character-link"', map_page)

    def test_administrator_documents_reject_encoded_and_duplicate_query_bypasses(self):
        self.register()
        for path in ('/admin.html', '/%61dmin.html', '/map.html?admin=1', '/%6dap.html?admin=1', '/map.html?admin=1&admin=2'):
            with self.subTest(path=path), self.assertRaises(HTTPError) as error:
                self.client.open(self.base + path)
            self.assertEqual(error.exception.code, 403)

    def test_admin_document_denial_is_html_without_admin_content_and_head_is_empty(self):
        for logged_in,status in ((False,401),(True,403)):
            if logged_in:self.register()
            with self.assertRaises(HTTPError) as error:self.client.open(self.base+'/admin.html')
            self.assertEqual(error.exception.code,status)
            self.assertIn('text/html',error.exception.headers['Content-Type'])
            body=error.exception.read().decode('utf-8')
            self.assertIn('darkreader-lock',body)
            self.assertIn('返回游戏',body);self.assertIn('href="/"',body)
            self.assertNotIn('admin-workspace',body);self.assertNotIn('管理员指令',body)
            with self.assertRaises(HTTPError) as head:self.client.open(Request(self.base+'/admin.html',method='HEAD'))
            self.assertEqual(head.exception.code,status);self.assertEqual(head.exception.read(),b'')
        for path in ('/api/admin/bootstrap','/api/admin/runs','/api/admin/profiles','/api/admin/map'):
            with self.subTest(path=path), self.assertRaises(HTTPError) as error:
                self.client.open(self.base + path)
            self.assertEqual(error.exception.code, 403)

    def test_role_system_keeps_single_editor_and_preset_catalogue(self):
        self.register()
        with self.client.open(self.base + "/characters.html") as response:
            html = response.read().decode("utf-8")
        self.assertIn("<h1>角色系统</h1>", html)
        self.assertNotIn("天康城全圖", html)
        self.assertNotIn("行政院監製", html)
        self.assertEqual(html.count("<textarea"), 1)
        self.assertIn("请尽量涵盖角色的年龄，性别，外貌，性格，能力，经历", html)
        self.assertIn('type="file"', html)
        self.assertIn('class="characters-introduction"', html)
        self.assertIn("所有人都可以定制自己的角色，以下是一些设定中明确表示的可玩角色", html)
        self.assertIn("在游戏开始时选择任意一名角色开始游玩", html)
        self.assertIn("玩家书写的角色会在需要联系时优先利用", html)
        self.assertIn("玩家之间不知道谁是真人", html)
        self.assertIn('写角色请参照设定集：<a href="/map.html">设定集链接</a>', html)
        with self.client.open(self.base + "/api/characters") as response:
            self.assertEqual(len(json.load(response)["characters"]), 38)


if __name__ == "__main__":
    unittest.main()
