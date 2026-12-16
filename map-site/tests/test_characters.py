"""Character authorship, multi-player versions, image validation and HTTP access."""
import base64
import binascii
from concurrent.futures import ThreadPoolExecutor
from http.cookiejar import CookieJar
import json
from pathlib import Path
import secrets
import shutil
import struct
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import build_opener, HTTPCookieProcessor, Request
import zlib

SITE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SITE))
import auth
import characters
import server


def portrait(width=240, height=320):
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", binascii.crc32(tag + data) & 0xffffffff)
    image = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
    image += chunk(b"tEXt", b"private-metadata")
    image += chunk(b"IDAT", zlib.compress((b"\0" + bytes((40, 90, 70, 255)) * width) * height)) + chunk(b"IEND", b"")
    return "data:image/png;base64," + base64.b64encode(image).decode()


class CharacterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix=".characters-test-", dir=SITE / "tests")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "public").mkdir()
        (self.root / "public/index.html").write_text("test map", encoding="utf-8")
        (self.root / "public/login.html").write_text("login", encoding="utf-8")
        shutil.copy2(SITE / "public/character-presets.json", self.root / "public/character-presets.json")
        (self.root / "data").mkdir()
        shutil.copy2(SITE / "data/buildings.json", self.root / "data/buildings.json")
        shutil.copy2(SITE / "data/map.json", self.root / "data/map.json")
        self.path = self.root / "private/accounts.sqlite3"
        self.start()
        self.addCleanup(self.stop)
        self.jar = CookieJar()
        self.client = build_opener(HTTPCookieProcessor(self.jar))

    def start(self):
        self.http = server.make_server(self.root, 0, self.path)
        self.base = "http://127.0.0.1:" + str(self.http.server_port)
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.http.shutdown()
        self.http.server_close()
        self.thread.join(3)

    def call(self, path="/api/characters", payload=None, client=None, extra=None, method=None):
        headers = {"Origin": self.base, "Content-Type": "application/json", "X-Tiankang-Request": "1"}
        headers.update(extra or {})
        request = Request(self.base + path, data=json.dumps(payload).encode() if payload is not None else None, headers=headers, method=method)
        try:
            response = (client or self.client).open(request)
        except HTTPError as error:
            response = error
        with response:
            body = response.read()
            return response.status, json.loads(body) if body and response.headers.get_content_type() == "application/json" else body, response.headers

    def register(self, name="角色作者甲", client=None):
        return self.call("/api/account/register", {"username": name, "password": "character-test-password"}, client=client)[1]["user"]

    def save(self, text="姓名：林秋\n年龄28岁，谨慎，擅长调查。", identity="tkc-mayor", client=None, **kwargs):
        if identity is None and "name" not in kwargs:
            kwargs["name"] = "自建人物"
        payload = {"characterId": identity, "text": text, "requestId": secrets.token_hex(16), **kwargs}
        return self.call("/api/characters/profiles", payload, client=client)

    def delete_profile(self, profile, client=None, **kwargs):
        payload = {"revision": profile["revision"], "requestId": secrets.token_hex(16), **kwargs}
        return self.call("/api/characters/profiles/" + profile["id"] + "/delete", payload, client=client)

    def delete_character(self, identity, client=None, **kwargs):
        return self.call("/api/characters/" + identity + "/delete", {"requestId": secrets.token_hex(16), **kwargs}, client=client)

    def test_every_route_requires_login_and_photos_are_private(self):
        for path in ("/api/characters", "/api/characters/places", "/api/characters?placeId=tk-001", "/api/characters/tkc-mayor", "/api/characters/photos/" + "a" * 32):
            self.assertEqual(self.call(path)[0], 401)
        self.assertEqual(self.save()[0], 401)
        self.assertEqual(self.call("/api/characters/profiles/" + "a" * 32 + "/delete", {"revision": 1, "requestId": secrets.token_hex(16)})[0], 401)
        self.assertEqual(self.delete_character("custom-" + "a" * 32)[0], 401)
        self.assertEqual(self.call("/character-presets.json")[0], 401)
        self.assertEqual(self.call("/login.html")[0], 200)

    def test_seed_priorities_and_completion_before_and_after_write(self):
        self.register()
        before = self.call()[1]["characters"]
        self.assertEqual(len(before), 38)
        self.assertEqual(len({c["id"] for c in before}), 38)
        self.assertEqual(before[0]["group"], "优先写作")
        self.assertTrue(all(c["profileCount"] == 0 for c in before))
        self.assertEqual(self.save()[0], 200)
        item = next(c for c in self.call()[1]["characters"] if c["id"] == "tkc-mayor")
        self.assertEqual(item["profileCount"], 1)
        self.assertTrue(item["writtenByMe"])

    def test_collection_accepts_proxy_added_trailing_slash(self):
        self.assertEqual(self.call("/api/characters/")[0], 401)
        self.register()
        plain = self.call()
        appended = self.call("/api/characters/?check=proxy")
        self.assertEqual(appended[0], 200)
        self.assertEqual(appended[1], plain[1])
        self.assertEqual(self.call("/api/characters/", method="HEAD")[0], 200)

    def test_generic_groups_are_removed_and_individual_positions_remain(self):
        self.register()
        entries = self.call()[1]["characters"]
        removed = {"tkc-reporter", "tkc-medical-researcher", "tkc-wenya-researcher", "tkc-lily-student",
                   "tkc-textile-worker", "tkc-breakfast-vendor", "tkc-infosphere-lawyer", "tkc-luomei-engineer",
                   "tkc-huoyun-local", "tkc-yongle-student", "tkc-xin-guard", "tkc-councillor"}
        identities = {entry["id"] for entry in entries}
        self.assertFalse(identities & removed)
        self.assertEqual(sum(entry["group"] == "优先写作" for entry in entries), 24)
        self.assertTrue({"tkc-mayor", "tkc-shendu-president", "tkc-supreme-judge", "tkc-labour-leader",
                         "tkc-church-leader", "tkc-commander", "tkc-police-chief", "tkc-huoyun-leader",
                         "tkc-medical-graduate", "tkc-wisdom-goddess"} <= identities)
        for identity in removed:
            self.assertEqual(self.call("/api/characters/" + identity)[0], 404)
            self.assertEqual(self.save(identity=identity)[0], 404)

    def test_retired_preset_cannot_return_through_saved_profiles_photos_or_retries(self):
        self.register()
        identity = "tkc-reporter"
        store = self.http.characters
        store.catalogue[identity] = {"id": identity, "name": "徵羽报纸记者", "hint": "", "group": "优先写作"}
        store.order.append(identity)
        payload = {"characterId": identity, "text": "旧版保存的档案", "photo": portrait(), "requestId": secrets.token_hex(16)}
        saved = self.call("/api/characters/profiles", payload)[1]["profile"]
        self.assertEqual(self.call(saved["photoUrl"])[0], 200)
        self.stop()
        self.start()
        self.assertNotIn(identity, {entry["id"] for entry in self.call()[1]["characters"]})
        self.assertEqual(self.call("/api/characters/" + identity)[0], 404)
        self.assertEqual(self.call("/api/characters/" + identity, method="HEAD")[0], 404)
        self.assertEqual(self.call(saved["photoUrl"])[0], 404)
        self.assertEqual(self.call(saved["photoUrl"], method="HEAD")[0], 404)
        self.assertEqual(self.call("/api/characters/profiles", payload)[0], 404)
        self.assertEqual(self.save(identity=identity, revision=1)[0], 404)
        with store.accounts.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM character_profiles WHERE id=?", (saved["id"],)).fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM character_profile_history WHERE profile_id=?", (saved["id"],)).fetchone()[0], 1)
        self.assertEqual(self.save(identity="tkc-mayor")[0], 200)
        self.assertEqual(self.save(identity=None)[0], 200)

    def test_two_authors_share_character_without_overwriting_and_can_edit_their_own(self):
        first = self.register()
        first_profile = self.save(text="甲的市长档案")[1]["profile"]
        other = build_opener(HTTPCookieProcessor(CookieJar()))
        second = self.register("角色作者乙", other)
        second_profile = self.save(text="乙的市长档案", client=other)[1]["profile"]
        self.assertNotEqual(first_profile["id"], second_profile["id"])
        self.assertEqual(first_profile["author"]["id"], first["id"])
        self.assertEqual(second_profile["author"]["id"], second["id"])
        updated = self.save(text="甲修改后的档案", revision=1)[1]["profile"]
        self.assertEqual(updated["revision"], 2)
        detail = self.call("/api/characters/tkc-mayor")[1]["character"]
        self.assertEqual({p["text"] for p in detail["profiles"]}, {"甲修改后的档案", "乙的市长档案"})
        with self.http.accounts.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM character_profile_history").fetchone()[0], 3)

    def test_author_cannot_be_forged_and_stale_versions_are_rejected(self):
        self.register()
        self.assertEqual(self.save(authorId="someone-else")[0], 400)
        self.assertEqual(self.save()[0], 200)
        self.assertEqual(self.save()[0], 409)
        self.assertEqual(self.save(revision=True)[0], 400)

    def test_request_retries_are_idempotent_including_custom_creation(self):
        self.register()
        payload = {"name": "自建人物", "text": "姓名：自建人物\n年龄24岁", "requestId": secrets.token_hex(16)}
        first = self.call("/api/characters/profiles", payload)
        second = self.call("/api/characters/profiles", payload)
        self.assertEqual(first[:2], second[:2])
        listing = self.call()[1]["characters"]
        custom = [c for c in listing if c["custom"]]
        self.assertEqual(len(custom), 1)
        self.assertEqual(custom[0]["name"], "自建人物")
        payload["text"] = "不同内容"
        self.assertEqual(self.call("/api/characters/profiles", payload)[0], 409)

    def test_another_player_can_write_the_same_custom_character(self):
        self.register()
        result = self.save(text="姓名：自建人物\n一位邮差", identity=None)[1]["profile"]
        other = build_opener(HTTPCookieProcessor(CookieJar()))
        self.register("角色作者乙", other)
        self.assertEqual(self.save(text="另一份邮差档案", identity=result["characterId"], client=other)[0], 200)
        self.assertEqual(len(self.call("/api/characters/" + result["characterId"])[1]["character"]["profiles"]), 2)

    def test_custom_title_is_explicit_validated_and_editable_by_its_creator(self):
        self.register()
        route = "/api/characters/profiles"
        for name in (None, "", " ", "x" * 65, "标题\n另一个", "标题\0", "标题\t", "标题\u2028另一行"):
            payload = {"text": "描述第一行不作为标题", "requestId": secrets.token_hex(16)}
            if name is not None:
                payload["name"] = name
            self.assertEqual(self.call(route, payload)[0], 400)
        self.assertEqual(sum(item["custom"] for item in self.call()[1]["characters"]), 0)
        result = self.save(identity=None, name="  独立角色标题  ", text="描述第一行不作为标题")[1]["profile"]
        identity = result["characterId"]
        detail = self.call("/api/characters/" + identity)[1]["character"]
        self.assertEqual(detail["name"], "独立角色标题")
        self.assertTrue(detail["createdByMe"])
        self.assertTrue(next(c for c in self.call()[1]["characters"] if c["id"] == identity)["createdByMe"])
        self.assertEqual(self.save(identity=identity, name="新标题", revision=0)[0], 409)
        self.assertEqual(self.call("/api/characters/" + identity)[1]["character"]["name"], "独立角色标题")
        edited = self.save(identity=identity, name="新标题", revision=1)[1]["profile"]
        self.assertEqual(self.call("/api/characters/" + identity)[1]["character"]["name"], "新标题")
        other = build_opener(HTTPCookieProcessor(CookieJar()))
        self.register("角色作者乙", other)
        self.assertFalse(self.call("/api/characters/" + identity, client=other)[1]["character"]["createdByMe"])
        self.assertEqual(self.save(identity=identity, name="冒名标题", client=other)[0], 403)
        self.assertEqual(self.save(identity="tkc-mayor", name="改预设")[0], 400)
        self.assertEqual(self.delete_profile(edited)[0], 200)
        self.assertEqual(self.save(identity=identity, name="删档后新标题")[0], 200)
        self.assertEqual(self.call("/api/characters/" + identity)[1]["character"]["name"], "删档后新标题")

    def test_custom_card_excerpt_uses_current_body_independently_of_title(self):
        self.register()
        body = "  首行描述\n\n第二段\t  内容\u3000最后一句  "
        saved = self.save(identity=None, name="与正文独立的标题", text=body)[1]["profile"]
        identity = saved["characterId"]
        def current():
            return next(c for c in self.call()[1]["characters"] if c["id"] == identity)
        self.assertEqual(current()["hint"], "首行描述 第二段 内容 最后一句")
        self.assertEqual(current()["name"], "与正文独立的标题")
        self.assertEqual(self.call("/api/characters/" + identity)[1]["character"]["hint"], "")
        updated = self.save(identity=identity, text="更新的正文摘录", revision=1)[1]["profile"]
        self.assertEqual(current()["hint"], "更新的正文摘录")
        self.assertEqual(current()["name"], "与正文独立的标题")
        self.assertEqual(self.delete_profile(updated)[0], 200)
        self.assertEqual(current()["hint"], "")
        self.assertEqual(self.call("/api/characters/" + identity)[1]["character"]["hint"], "")
        self.assertEqual(self.save(identity=identity, text="重新写作后的正文")[0], 200)
        self.assertEqual(current()["hint"], "重新写作后的正文")

    def test_custom_card_excerpt_truncates_at_60_unicode_code_points(self):
        self.register()
        exact = "𠮷😀" * 30
        saved = self.save(identity=None, text=exact)[1]["profile"]
        identity = saved["characterId"]
        def hint():
            return next(c for c in self.call()[1]["characters"] if c["id"] == identity)["hint"]
        self.assertEqual(len(exact), 60)
        self.assertEqual(hint(), exact)
        self.assertEqual(self.save(identity=identity, text=exact + "终", revision=1)[0], 200)
        self.assertEqual(hint(), exact + "...")
        self.assertEqual(len(hint()), 63)
        self.assertEqual(self.save(identity=identity, text="甲 " + "𠮷😀" * 40, revision=2)[0], 200)
        self.assertEqual(hint(), "甲 " + "𠮷😀" * 29 + "...")

    def test_custom_excerpt_prefers_creator_then_first_surviving_profile(self):
        self.register()
        mine = self.save(identity=None, text="创建者正文")[1]["profile"]
        identity = mine["characterId"]
        other = build_opener(HTTPCookieProcessor(CookieJar()))
        third = build_opener(HTTPCookieProcessor(CookieJar()))
        self.register("角色作者乙", other)
        self.register("角色作者丙", third)
        second = self.save(identity=identity, text="乙的现存正文", client=other)[1]["profile"]
        third_profile = self.save(identity=identity, text="丙的现存正文", client=third)[1]["profile"]
        with self.http.accounts.connect() as db:
            db.execute("UPDATE character_profiles SET created_at=1 WHERE id=?", (second["id"],))
            db.execute("UPDATE character_profiles SET created_at=1 WHERE id=?", (third_profile["id"],))
            db.execute("UPDATE character_profiles SET created_at=2 WHERE id=?", (mine["id"],))
        def current_hint():
            listing_hint = next(c for c in self.call()[1]["characters"] if c["id"] == identity)["hint"]
            self.assertEqual(self.call("/api/characters/" + identity)[1]["character"]["hint"], "")
            return listing_hint
        self.assertEqual(current_hint(), "创建者正文")
        self.assertEqual(self.delete_profile(mine)[0], 200)
        first_fallback, last_fallback = sorted((second, third_profile), key=lambda p: p["id"])
        clients = {second["id"]: other, third_profile["id"]: third}
        self.assertEqual(current_hint(), first_fallback["text"])
        edited = self.save(identity=identity, text="后备作者更新正文", client=clients[first_fallback["id"]], revision=1)[1]["profile"]
        self.assertEqual(current_hint(), "后备作者更新正文")
        self.assertEqual(self.delete_profile(edited, client=clients[first_fallback["id"]])[0], 200)
        self.assertEqual(current_hint(), last_fallback["text"])
        self.assertEqual(self.delete_profile(last_fallback, client=clients[last_fallback["id"]])[0], 200)
        self.assertEqual(current_hint(), "")

    def test_legacy_custom_titles_and_old_creation_retries_survive_upgrade(self):
        user = self.register()
        identity, profile_id, request_id = "custom-" + secrets.token_hex(16), secrets.token_hex(16), secrets.token_hex(16)
        old_payload = {"text": "姓名：旧人物\n原始描述", "requestId": request_id}
        with self.http.accounts.connect() as db:
            db.execute("INSERT INTO characters VALUES (?, ?, 1, ?, 1)", (identity, "旧人物", user["id"]))
            db.execute("INSERT INTO character_profiles VALUES (?, ?, ?, ?, NULL, 1, 1, 1)", (profile_id, identity, user["id"], old_payload["text"]))
            db.execute("INSERT INTO character_requests VALUES (?, ?, ?, ?)", (user["id"], request_id, characters.request_hash(old_payload), profile_id))
        self.assertEqual(self.call("/api/characters/" + identity)[1]["character"]["name"], "旧人物")
        self.assertEqual(self.call("/api/characters/profiles", old_payload)[1]["profile"]["id"], profile_id)
        self.assertEqual(self.save(identity=identity, revision=1)[0], 200)
        self.assertEqual(self.call("/api/characters/" + identity)[1]["character"]["name"], "旧人物")

    def test_profile_deletion_removes_all_versions_and_photos_preserving_other_authors(self):
        user = self.register()
        save_payload = {"characterId": "tkc-mayor", "text": "甲的旧版本", "photo": portrait(), "requestId": secrets.token_hex(16)}
        old = self.call("/api/characters/profiles", save_payload)[1]["profile"]
        mine = self.save(text="甲的现版本", photo=portrait(120, 160), revision=1)[1]["profile"]
        other = build_opener(HTTPCookieProcessor(CookieJar()))
        self.register("角色作者乙", other)
        theirs = self.save(text="乙应保留的档案", photo=portrait(), client=other)[1]["profile"]
        self.assertEqual(self.delete_profile(mine, client=other)[0], 403)
        self.assertEqual(self.delete_profile(mine, revision=1)[0], 409)
        self.assertEqual(self.delete_profile(mine)[0], 200)
        detail = self.call("/api/characters/tkc-mayor")[1]["character"]
        self.assertEqual([p["id"] for p in detail["profiles"]], [theirs["id"]])
        self.assertEqual(self.call(old["photoUrl"])[0], 404)
        self.assertEqual(self.call(mine["photoUrl"])[0], 404)
        self.assertEqual(self.call(theirs["photoUrl"])[0], 200)
        item = next(c for c in self.call()[1]["characters"] if c["id"] == "tkc-mayor")
        self.assertFalse(item["writtenByMe"])
        self.assertEqual(item["profileCount"], 1)
        with self.http.accounts.connect() as db:
            for table, column in (("character_profiles", "id"), ("character_profile_history", "profile_id"), ("character_requests", "profile_id")):
                self.assertEqual(db.execute("SELECT count(*) FROM " + table + " WHERE " + column + "=?", (mine["id"],)).fetchone()[0], 0)
        self.assertEqual(self.call("/api/characters/profiles", save_payload)[0], 409)
        self.assertEqual(self.save(text="重新写作")[0], 200)
        self.assertEqual(len(self.http.characters.detail("tkc-mayor")["profiles"]), 2)

    def test_creator_can_completely_delete_custom_character_and_retry_without_resurrection(self):
        self.register()
        payload = {"name": "应删除角色", "text": "完整删除描述", "photo": portrait(), "requestId": secrets.token_hex(16)}
        saved = self.call("/api/characters/profiles", payload)[1]["profile"]
        mine = self.save(identity=saved["characterId"], text="第二版", revision=1)[1]["profile"]
        request_id = secrets.token_hex(16)
        first = self.delete_character(mine["characterId"], requestId=request_id)
        second = self.delete_character(mine["characterId"], requestId=request_id)
        self.assertEqual(first[:2], (200, {"deleted": True}))
        self.assertEqual(first[:2], second[:2])
        self.assertEqual(self.call("/api/characters/" + mine["characterId"])[0], 404)
        self.assertEqual(self.call(saved["photoUrl"])[0], 404)
        self.assertNotIn(mine["characterId"], {c["id"] for c in self.call()[1]["characters"]})
        with self.http.accounts.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM characters WHERE id=?", (mine["characterId"],)).fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM character_profiles").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM character_profile_history").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM character_requests").fetchone()[0], 0)
        self.assertEqual(self.call("/api/characters/profiles", payload)[0], 409)
        self.assertEqual(self.save(identity=mine["characterId"])[0], 404)
        self.stop()
        self.start()
        self.assertEqual(self.delete_character(mine["characterId"], requestId=request_id)[0], 200)
        self.assertEqual(self.call("/api/characters/profiles", payload)[0], 409)

    def test_custom_creator_cannot_delete_other_authors_and_may_delete_after_they_remove_their_work(self):
        self.register()
        mine = self.save(identity=None)[1]["profile"]
        identity = mine["characterId"]
        other = build_opener(HTTPCookieProcessor(CookieJar()))
        self.register("角色作者乙", other)
        theirs = self.save(identity=identity, text="乙自己的内容", client=other)[1]["profile"]
        self.assertEqual(self.delete_character(identity, client=other)[0], 403)
        self.assertEqual(self.delete_character(identity)[0], 409)
        self.assertEqual(self.delete_profile(mine)[0], 200)
        self.assertEqual([p["id"] for p in self.call("/api/characters/" + identity)[1]["character"]["profiles"]], [theirs["id"]])
        self.assertEqual(self.delete_character(identity)[0], 409)
        self.assertEqual(self.delete_profile(theirs, client=other)[0], 200)
        self.assertEqual(self.delete_character(identity)[0], 200)
        self.assertEqual(self.delete_character("tkc-mayor")[0], 403)

    def test_deletion_request_validation_origin_and_retry_keys_are_enforced(self):
        self.register()
        saved = self.save()[1]["profile"]
        path = "/api/characters/profiles/" + saved["id"] + "/delete"
        request_id = secrets.token_hex(16)
        for payload in ({}, {"revision": 0, "requestId": request_id}, {"revision": True, "requestId": request_id},
                        {"revision": 1, "requestId": "short"}, {"revision": 1, "requestId": request_id, "authorId": "forged"}):
            self.assertEqual(self.call(path, payload)[0], 400)
        payload = {"revision": 1, "requestId": request_id}
        self.assertEqual(self.call(path, payload, extra={"Origin": "https://other.example"})[0], 403)
        self.assertEqual(self.call(path, payload, extra={"X-Tiankang-Request": ""})[0], 403)
        self.assertEqual(self.call(path, payload, extra={"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.call(path, payload)[0], 200)
        self.assertEqual(self.call(path, payload)[0], 200)
        self.assertEqual(self.call(path, {"revision": 2, "requestId": request_id})[0], 409)
        self.assertEqual(self.delete_profile(saved)[0], 404)
        self.assertEqual(self.save(requestId=request_id)[0], 409)

    def test_parallel_deletions_are_idempotent_and_save_delete_races_keep_valid_state(self):
        user = self.register()
        saved = self.save()[1]["profile"]
        payload = {"revision": 1, "requestId": secrets.token_hex(16)}
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.http.characters.delete_profile(user, saved["id"], payload), range(4)))
        self.assertEqual(results, [{"deleted": True}] * 4)
        for _ in range(4):
            saved = self.save(identity=None)[1]["profile"]
            identity = saved["characterId"]
            def rename():
                try:
                    self.http.characters.save(user, {"characterId": identity, "name": "并发新标题", "text": "并发更新", "revision": 1, "requestId": secrets.token_hex(16)})
                    return 200
                except auth.AccountError as exc:
                    return exc.status
            def remove():
                return self.http.characters.delete_character(user, identity, {"requestId": secrets.token_hex(16)})
            with ThreadPoolExecutor(max_workers=2) as pool:
                future_save, future_delete = pool.submit(rename), pool.submit(remove)
                self.assertIn(future_save.result(), (200, 404))
                self.assertEqual(future_delete.result(), {"deleted": True})
            self.assertEqual(self.call("/api/characters/" + identity)[0], 404)
            with self.http.accounts.connect() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM character_profiles WHERE character_id=?", (identity,)).fetchone()[0], 0)

    def test_shared_character_creation_and_deletion_race_preserves_other_author(self):
        creator = self.register()
        other_client = build_opener(HTTPCookieProcessor(CookieJar()))
        other = self.register("角色作者乙", other_client)
        for _ in range(4):
            mine = self.save(identity=None)[1]["profile"]
            identity = mine["characterId"]
            gate = threading.Barrier(2)
            def contribute():
                gate.wait()
                try:
                    profile = self.http.characters.save(other, {"characterId": identity, "text": "乙的并发档案", "requestId": secrets.token_hex(16)})
                    return 200, profile
                except auth.AccountError as exc:
                    return exc.status, None
            def remove():
                gate.wait()
                try:
                    self.http.characters.delete_character(creator, identity, {"requestId": secrets.token_hex(16)})
                    return 200
                except auth.AccountError as exc:
                    return exc.status
            with ThreadPoolExecutor(max_workers=2) as pool:
                write_future, delete_future = pool.submit(contribute), pool.submit(remove)
                write_status, profile = write_future.result()
                delete_status = delete_future.result()
            self.assertIn((write_status, delete_status), ((200, 409), (404, 200)))
            if profile:
                detail = self.http.characters.detail(identity)
                self.assertIn(profile["id"], {p["id"] for p in detail["profiles"]})
                self.assertEqual(len(detail["profiles"]), 2)
            else:
                self.assertEqual(self.call("/api/characters/" + identity)[0], 404)

    def test_profile_edit_and_deletion_race_rejects_stale_revision(self):
        user = self.register()
        for _ in range(4):
            saved = self.save(identity=None)[1]["profile"]
            identity = saved["characterId"]
            gate = threading.Barrier(2)
            def update():
                gate.wait()
                try:
                    self.http.characters.save(user, {"characterId": identity, "text": "并发的新档案", "revision": 1, "requestId": secrets.token_hex(16)})
                    return 200
                except auth.AccountError as exc:
                    return exc.status
            def remove():
                gate.wait()
                try:
                    self.http.characters.delete_profile(user, saved["id"], {"revision": 1, "requestId": secrets.token_hex(16)})
                    return 200
                except auth.AccountError as exc:
                    return exc.status
            with ThreadPoolExecutor(max_workers=2) as pool:
                edit_future, delete_future = pool.submit(update), pool.submit(remove)
                edit_status, delete_status = edit_future.result(), delete_future.result()
            self.assertIn((edit_status, delete_status), ((200, 409), (409, 200)))
            profiles = self.http.characters.detail(identity)["profiles"]
            if edit_status == 200:
                self.assertEqual([(p["revision"], p["text"]) for p in profiles], [(2, "并发的新档案")])
            else:
                self.assertEqual(profiles, [])

    def test_photo_preserves_aspect_ratio_removes_metadata_and_survives_restart(self):
        self.register()
        result = self.save(photo=portrait())[1]["profile"]
        url = result["photoUrl"]
        image = self.call(url)[1]
        self.assertEqual(struct.unpack(">II", image[16:24]), (240, 320))
        self.assertNotIn(b"private-metadata", image)
        self.stop()
        self.start()
        self.assertEqual(self.call(url)[1], image)
        updated = self.save(text="保留照片", revision=1)[1]["profile"]
        self.assertTrue(updated["photoUrl"])
        self.assertIsNone(self.save(text="移除照片", photo=None, revision=2)[1]["profile"]["photoUrl"])

    def test_place_picker_and_written_only_filter_include_default_links(self):
        self.register()
        places = self.call("/api/characters/places")[1]["places"]
        self.assertEqual(len(places), 115)
        self.assertEqual(len({place["id"] for place in places}), 115)
        self.assertTrue(all(set(place) == {"id", "name", "section", "region", "kind"} for place in places))
        self.http.characters.catalogue["tkc-mayor"]["placeIds"] = ["tk-001", "tk-002"]
        item = next(item for item in self.call()[1]["characters"] if item["id"] == "tkc-mayor")
        self.assertEqual(item["placeIds"], ["tk-001", "tk-002"])
        self.assertEqual(item["defaultPlaceIds"], ["tk-001", "tk-002"])
        self.assertEqual(self.call("/api/characters?placeId=tk-001")[1]["characters"], [])
        saved = self.save()[1]["profile"]
        self.assertEqual(saved["placeIds"], [])
        for identity in ("tk-001", "tk-002"):
            filtered = self.call("/api/characters?placeId=" + identity)[1]["characters"]
            self.assertEqual([item["id"] for item in filtered], ["tkc-mayor"])
        detail = self.call("/api/characters/tkc-mayor")[1]["character"]
        self.assertEqual(detail["defaultPlaceIds"], ["tk-001", "tk-002"])
        self.assertEqual(detail["placeIds"], ["tk-001", "tk-002"])
        self.assertEqual(detail["profiles"][0]["placeIds"], [])
        self.assertEqual(self.call("/api/characters/?placeId=tk-001")[1], self.call("/api/characters?placeId=tk-001")[1])
        self.assertEqual(self.call("/api/characters?placeId=tk-001", method="HEAD")[0:2], (200, b""))
        self.assertEqual(self.delete_profile(saved)[0], 200)
        self.assertEqual(self.call("/api/characters?placeId=tk-001")[1]["characters"], [])

    def test_player_links_are_author_owned_and_deleting_profiles_removes_only_their_links(self):
        self.register()
        mine = self.save(identity=None, placeIds=["tk-004", "tk-003", "tk-004"])[1]["profile"]
        identity = mine["characterId"]
        self.assertEqual(mine["placeIds"], ["tk-003", "tk-004"])
        other = build_opener(HTTPCookieProcessor(CookieJar()))
        self.register("地点作者乙", other)
        theirs = self.save(identity=identity, placeIds=["tk-004", "tk-005"], client=other)[1]["profile"]
        detail = self.call("/api/characters/" + identity)[1]["character"]
        self.assertEqual(detail["defaultPlaceIds"], [])
        self.assertEqual(detail["placeIds"], ["tk-003", "tk-004", "tk-005"])
        self.assertEqual({p["id"]: p["placeIds"] for p in detail["profiles"]}, {mine["id"]: ["tk-003", "tk-004"], theirs["id"]: ["tk-004", "tk-005"]})
        self.assertEqual(self.delete_profile(mine, client=other)[0], 403)
        self.assertEqual(self.call("/api/characters?placeId=tk-003")[1]["characters"][0]["id"], identity)
        self.assertEqual(self.delete_profile(mine)[0], 200)
        self.assertEqual(self.call("/api/characters?placeId=tk-003")[1]["characters"], [])
        self.assertEqual(self.call("/api/characters/" + identity)[1]["character"]["placeIds"], ["tk-004", "tk-005"])
        self.assertEqual(self.call("/api/characters?placeId=tk-004")[1]["characters"][0]["id"], identity)
        self.assertEqual(self.delete_profile(theirs, client=other)[0], 200)
        self.assertEqual(self.call("/api/characters?placeId=tk-004")[1]["characters"], [])
        with self.http.accounts.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM character_profile_places").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM character_profile_place_history").fetchone()[0], 0)

    def test_place_edits_preserve_omissions_allow_clearing_and_version_links(self):
        self.register()
        self.http.characters.catalogue["tkc-mayor"]["placeIds"] = ["tk-001"]
        first = self.save(placeIds=["tk-003", "tk-002"])[1]["profile"]
        omitted = self.save(revision=1, text="旧客户端未传地点字段")[1]["profile"]
        self.assertEqual(omitted["placeIds"], ["tk-002", "tk-003"])
        changed = self.save(revision=2, placeIds=["tk-004"])[1]["profile"]
        self.assertEqual(changed["placeIds"], ["tk-004"])
        self.assertEqual(self.call("/api/characters/tkc-mayor")[1]["character"]["placeIds"], ["tk-001", "tk-004"])
        cleared = self.save(revision=3, placeIds=[])[1]["profile"]
        self.assertEqual(cleared["placeIds"], [])
        self.assertEqual(self.call("/api/characters/tkc-mayor")[1]["character"]["placeIds"], ["tk-001"])
        self.assertEqual(self.call("/api/characters?placeId=tk-004")[1]["characters"], [])
        with self.http.accounts.connect() as db:
            history = [(row["revision"], json.loads(row["place_ids"])) for row in db.execute("SELECT revision, place_ids FROM character_profile_place_history WHERE profile_id=? ORDER BY revision", (first["id"],))]
        self.assertEqual(history, [(1, ["tk-002", "tk-003"]), (2, ["tk-002", "tk-003"]), (3, ["tk-004"]), (4, [])])

    def test_place_payloads_filters_and_idempotency_are_validated(self):
        self.register()
        for value in (None, "tk-001", {}, True, [None], [True], [1], [["tk-001"]], ["../private"], [""], ["tk-001"] * 116):
            with self.subTest(value=value):
                self.assertEqual(self.save(placeIds=value)[0], 400)
        self.assertEqual(self.save(placeIds=["tk-999999"])[0], 404)
        for query in ("placeId=", "placeId=../private", "placeId=tk-001&placeId=tk-002", "placeId=%ZZ"):
            self.assertEqual(self.call("/api/characters?" + query)[0], 400)
        self.assertEqual(self.call("/api/characters?placeId=tk-999999")[0], 404)
        payload = {"characterId": "tkc-mayor", "text": "地点重复请求", "placeIds": ["tk-004", "tk-002", "tk-004"], "requestId": secrets.token_hex(16)}
        first = self.call("/api/characters/profiles", payload)
        self.assertEqual(first[0], 200)
        payload["placeIds"] = ["tk-002", "tk-004"]
        self.assertEqual(self.call("/api/characters/profiles", payload)[1], first[1])
        payload["placeIds"] = ["tk-003"]
        self.assertEqual(self.call("/api/characters/profiles", payload)[0], 409)
        payload["placeIds"] = ["tk-004", "tk-002"]
        self.stop()
        self.start()
        self.assertEqual(self.call("/api/characters/profiles", payload)[1], first[1])

    def test_hidden_and_removed_places_disappear_from_links_and_cannot_be_selected(self):
        self.register()
        mine = self.save(identity=None, placeIds=["tk-001", "tk-002", "tk-003"])[1]["profile"]
        admin, _ = self.http.accounts.register({'username':'陆白','password':'world-admin-password'}, 'world-admin')
        self.http.world.update(admin, [{'type':'place_edit','id':identity,'patch':{'status':'hidden'}} for identity in ('tk-001','tk-002')] +
            [{'type':'place_delete','id':'tk-003','eraseMap':False}], self.http.world.read()['revision'], 'hide-remove-places-00000')
        self.assertFalse({"tk-001", "tk-002", "tk-003"} & {place["id"] for place in self.call("/api/characters/places")[1]["places"]})
        detail = self.call("/api/characters/" + mine["characterId"])[1]["character"]
        self.assertEqual(detail["placeIds"], [])
        self.assertEqual(detail["profiles"][0]["placeIds"], [])
        for identity in ("tk-001", "tk-002", "tk-003"):
            self.assertEqual(self.call("/api/characters?placeId=" + identity)[0], 404)
            self.assertEqual(self.save(identity=mine["characterId"], revision=1, placeIds=[identity])[0], 404)
        self.assertEqual(self.save(identity=mine["characterId"], revision=1, placeIds=["tk-004"])[0], 200)

    def test_hiding_a_preset_place_keeps_server_startable_and_unhide_restores_association(self):
        self.register()
        mine = self.save(placeIds=["tk-001"])[1]["profile"]
        catalogue = self.root / "public/character-presets.json"
        presets = json.loads(catalogue.read_text(encoding="utf-8"))
        mayor = next(item for item in presets["characters"] if item["id"] == "tkc-mayor")
        mayor["placeIds"] = ["tk-001"]
        catalogue.write_text(json.dumps(presets), encoding="utf-8")
        admin, _ = self.http.accounts.register({'username':'陆白','password':'world-admin-password'}, 'world-admin')
        self.http.world.update(admin,[{'type':'place_edit','id':'tk-001','patch':{'status':'hidden'}}], self.http.world.read()['revision'], 'hide-preset-place-00000')
        self.stop()
        self.start()
        detail = self.call("/api/characters/tkc-mayor")[1]["character"]
        self.assertEqual(detail["defaultPlaceIds"], [])
        self.assertEqual(detail["placeIds"], [])
        self.assertEqual(detail["profiles"][0]["placeIds"], [])
        self.assertEqual(self.save(revision=1)[1]["profile"]["placeIds"], [])
        self.http.world.update(admin,[{'type':'place_edit','id':'tk-001','patch':{'status':'visible'}}], self.http.world.read()['revision'], 'show-preset-place-00000')
        detail = self.call("/api/characters/tkc-mayor")[1]["character"]
        self.assertEqual(detail["defaultPlaceIds"], ["tk-001"])
        self.assertEqual(detail["profiles"][0]["placeIds"], ["tk-001"])
        self.assertEqual(self.call("/api/characters?placeId=tk-001")[1]["characters"][0]["id"], "tkc-mayor")
        with self.http.accounts.connect() as db:
            self.assertEqual(characters.CharacterStore.profile_places(db, mine["id"]), ["tk-001"])

    def test_legacy_profiles_gain_empty_link_history_without_changing_saved_content(self):
        self.register()
        mine = self.save()[1]["profile"]
        self.stop()
        with self.http.accounts.connect() as db:
            db.execute("DROP TABLE character_profile_place_history")
            db.execute("DROP TABLE character_profile_places")
        self.start()
        detail = self.call("/api/characters/tkc-mayor")[1]["character"]
        self.assertEqual(detail["profiles"][0], mine)
        with self.http.accounts.connect() as db:
            self.assertEqual(db.execute("SELECT place_ids FROM character_profile_place_history WHERE profile_id=? AND revision=1", (mine["id"],)).fetchone()[0], "[]")
        self.assertEqual(self.save(revision=1, placeIds=["tk-001"])[1]["profile"]["placeIds"], ["tk-001"])

    def test_custom_character_deletion_purges_relationship_versions_and_blocks_save_retry(self):
        self.register()
        payload = {"name": "地点测试人物", "text": "地点档案", "placeIds": ["tk-001", "tk-002"], "requestId": secrets.token_hex(16)}
        saved = self.call("/api/characters/profiles", payload)[1]["profile"]
        self.assertEqual(self.save(identity=saved["characterId"], revision=1, placeIds=["tk-003"])[0], 200)
        self.assertEqual(self.delete_character(saved["characterId"])[0], 200)
        self.assertEqual(self.call("/api/characters?placeId=tk-003")[1]["characters"], [])
        self.assertEqual(self.call("/api/characters/profiles", payload)[0], 409)
        with self.http.accounts.connect() as db:
            for table in ("character_profile_places", "character_profile_place_history"):
                self.assertEqual(db.execute("SELECT count(*) FROM " + table).fetchone()[0], 0)

    def test_character_catalogue_schema_versions_and_invalid_place_references(self):
        catalogue_path = self.root / "public/character-presets.json"
        document = json.loads(catalogue_path.read_text(encoding="utf-8"))
        for version in (1, 2):
            document["schemaVersion"] = version
            document["characters"][0]["placeIds"] = ["tk-001", "tk-002"]
            catalogue_path.write_text(json.dumps(document), encoding="utf-8")
            store = characters.CharacterStore(self.http.accounts, catalogue_path)
            self.assertEqual(store.catalogue[document["characters"][0]["id"]]["placeIds"], ["tk-001", "tk-002"])
        for invalid in (None, "tk-001", [None], ["tk-001", "tk-001"], ["tk-999999"], ["../private"]):
            document["characters"][0]["placeIds"] = invalid
            catalogue_path.write_text(json.dumps(document), encoding="utf-8")
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "Invalid character place identities"):
                characters.CharacterStore(self.http.accounts, catalogue_path)

    def test_image_and_text_validation_cross_origin_and_methods(self):
        self.register()
        for value in ("", "data:image/svg+xml;base64,PHN2Zz4=", portrait(1025, 1), "data:image/png;base64,broken"):
            self.assertEqual(self.save(photo=value)[0], 400)
        for value in (" ", "x" * 16001, "invalid\0text"):
            self.assertEqual(self.save(text=value)[0], 400)
        self.assertEqual(self.save(identity="../private")[0], 404)
        self.assertEqual(self.call("/api/characters/profiles", {}, extra={"Origin": "https://other.example"})[0], 403)
        self.assertEqual(self.call("/api/characters/profiles", {}, extra={"X-Tiankang-Request": ""})[0], 403)
        self.assertEqual(self.call("/api/characters/profiles", {}, extra={"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.call("/api/characters", method="HEAD")[1], b"")

    def test_parallel_saves_do_not_lose_authors_or_create_duplicate_retries(self):
        user = self.register()
        payload = {"characterId":"tkc-mayor", "text":"同一提交", "placeIds": ["tk-001", "tk-002"], "requestId":secrets.token_hex(16)}
        with ThreadPoolExecutor(max_workers=4) as pool:
            profiles = list(pool.map(lambda _: self.http.characters.save(user, payload), range(4)))
        self.assertEqual(len({p["id"] for p in profiles}), 1)
        self.assertEqual(len(self.http.characters.detail("tkc-mayor")["profiles"]), 1)
        self.assertTrue(all(profile["placeIds"] == ["tk-001", "tk-002"] for profile in profiles))
        with self.http.accounts.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM character_profile_places").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT count(*) FROM character_profile_place_history").fetchone()[0], 1)

    def test_catalogue_is_loaded_from_built_document_root(self):
        built = self.root / "built"
        built.mkdir()
        shutil.copy2(SITE / "public/character-presets.json", built / "character-presets.json")
        (built / "data").mkdir()
        shutil.copy2(SITE / "data/buildings.json", built / "data/buildings.json")
        shutil.copy2(SITE / "data/map.json", built / "data/map.json")
        (built / "index.html").write_text("test", encoding="utf-8")
        http = server.make_server(built, 0, self.path)
        self.addCleanup(http.server_close)
        self.assertEqual(len(http.characters.catalogue), 38)
        self.assertEqual(len(http.characters.active_places()), 115)

    def test_legacy_sqlite_without_pathlike_support_can_start_accounts_and_characters(self):
        actual_connect = auth.sqlite3.connect
        def legacy_connect(path, *args, **kwargs):
            if not isinstance(path, str):
                raise TypeError("argument 1 must be str, not PosixPath")
            return actual_connect(path, *args, **kwargs)
        with patch.object(auth.sqlite3, "connect", side_effect=legacy_connect):
            accounts = auth.AccountStore(self.root / "legacy.sqlite3")
            user, token = accounts.register({"username":"旧环境测试", "password":"legacy-sqlite-password"}, "127.0.0.1")
            self.assertEqual(accounts.current(token)["id"], user["id"])
            catalogue = characters.CharacterStore(accounts, self.root / "public/character-presets.json")
            saved = catalogue.save(user, {"characterId":"tkc-mayor", "text":"兼容性测试", "requestId":secrets.token_hex(16)})
            self.assertEqual(saved["author"]["id"], user["id"])


if __name__ == "__main__":
    unittest.main()
