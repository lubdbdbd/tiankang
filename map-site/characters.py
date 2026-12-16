"""Authenticated, versioned character profiles with authorship in the account DB."""

import base64
import binascii
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
import secrets
import sqlite3
import struct
import time
from urllib.parse import parse_qs, urlsplit
import zlib

from auth import AccountError
from game_content_policy import ContentPolicyError, validate_payload

PREFIX = "/api/characters"
MAX_BODY = 3_000_000
MAX_TEXT = 16_000
MAX_PLACES = 115
PLACE_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,95}")


def portrait_png(value):
    if value is None:
        return None
    try:
        if not isinstance(value, str) or len(value) > 2_800_000 or not value.startswith("data:image/png;base64,"):
            raise ValueError()
        data = base64.b64decode(value.split(",", 1)[1], validate=True)
        if data[:8] != b"\x89PNG\r\n\x1a\n":
            raise ValueError()
        offset, header, compressed, ended = 8, None, [], False
        while offset < len(data):
            size = struct.unpack(">I", data[offset:offset + 4])[0]
            tag = data[offset + 4:offset + 8]
            payload = data[offset + 8:offset + 8 + size]
            end = offset + 12 + size
            if end > len(data) or len(tag) != 4 or binascii.crc32(tag + payload) & 0xffffffff != struct.unpack(">I", data[end - 4:end])[0]:
                raise ValueError()
            if header is None and tag != b"IHDR":
                raise ValueError()
            if tag == b"IHDR":
                if header is not None or size != 13:
                    raise ValueError()
                width, height, depth, color, compression, filtering, interlace = struct.unpack(">IIBBBBB", payload)
                if not (1 <= width <= 1024 and 1 <= height <= 1024) or (depth, compression, filtering, interlace) != (8, 0, 0, 0) or color not in (2, 6):
                    raise ValueError()
                header = payload
            elif tag == b"IDAT":
                compressed.append(payload)
            elif tag == b"IEND":
                if size or end != len(data):
                    raise ValueError()
                ended = True
            elif tag[0] & 32 == 0:
                raise ValueError()
            offset = end
        if not ended or not compressed:
            raise ValueError()
        stride = 1 + width * (4 if color == 6 else 3)
        decoder = zlib.decompressobj()
        pixels = decoder.decompress(b"".join(compressed), stride * height + 1)
        if len(pixels) != stride * height or not decoder.eof or decoder.unused_data or any(pixels[n] > 4 for n in range(0, len(pixels), stride)):
            raise ValueError()

        def chunk(tag, payload):
            return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", binascii.crc32(tag + payload) & 0xffffffff)
        return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b"")
    except (ValueError, TypeError, struct.error, binascii.Error, zlib.error, IndexError):
        raise AccountError("照片读取失败，请重新选择图片。") from None


def character_name(value):
    if (not isinstance(value, str) or not value.strip() or len(value.strip()) > 64
            or re.search(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", value)):
        raise AccountError("请填写角色标题，最多64字。")
    return value.strip()


def profile_title(value):
    if (not isinstance(value, str) or len(value.strip()) > 64
            or re.search(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", value)):
        raise AccountError("档案标题最多64字。")
    return value.strip()


def profile_hint(text):
    excerpt = " ".join(text.split())
    return excerpt[:60] + "..." if len(excerpt) > 60 else excerpt


def request_hash(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def request_identity(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,80}", value):
        raise AccountError("请刷新页面后重试。")
    return value


class CharacterStore:
    def __init__(self, accounts, catalogue, places=None):
        self.accounts = accounts
        catalogue = Path(catalogue) if catalogue else None
        catalogue_root = catalogue.parent if catalogue else Path(__file__).resolve().parent
        if catalogue and catalogue.parent.name == "public":
            catalogue_root = catalogue_root.parent
        self.places_path = Path(places) if places else catalogue_root / "data" / "buildings.json"
        self.places_provider = None
        self.places_stamp = None
        self.places = {}
        self.known_places = set()
        self.active_places()
        self.catalogue = {}
        self.order = []
        if catalogue and catalogue.is_file():
            document = json.loads(catalogue.read_text(encoding="utf-8"))
            if document.get("schemaVersion") not in (1, 2) or not isinstance(document.get("characters"), list):
                raise ValueError("Invalid character catalogue")
            for item in document["characters"]:
                if (not isinstance(item, dict) or not re.fullmatch(r"tkc-[a-z0-9-]{1,64}", item.get("id", ""))
                        or item["id"] in self.catalogue or not isinstance(item.get("name"), str) or not item["name"].strip()
                        or not isinstance(item.get("hint"), str) or not isinstance(item.get("group"), str)):
                    raise ValueError("Invalid or duplicate character identity")
                links = item.get("placeIds", [])
                if (not isinstance(links, list) or len(links) > MAX_PLACES
                        or any(not isinstance(value, str) or not PLACE_ID.fullmatch(value) for value in links)
                        or len(set(links)) != len(links)
                        or self.places_path.is_file() and any(value not in self.known_places for value in links)):
                    raise ValueError("Invalid character place identities")
                self.catalogue[item["id"]] = item
                self.order.append(item["id"])
        with accounts.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS characters (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, is_custom INTEGER NOT NULL,
                    creator_id TEXT REFERENCES users(id), created_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS character_profiles (
                    id TEXT PRIMARY KEY, character_id TEXT NOT NULL REFERENCES characters(id),
                    author_id TEXT NOT NULL REFERENCES users(id), text TEXT NOT NULL,
                    photo BLOB, revision INTEGER NOT NULL, created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL, UNIQUE(character_id, author_id)
                );
                CREATE TABLE IF NOT EXISTS character_profile_history (
                    profile_id TEXT NOT NULL, revision INTEGER NOT NULL, text TEXT NOT NULL,
                    photo BLOB, saved_at INTEGER NOT NULL, PRIMARY KEY(profile_id, revision)
                );
                CREATE TABLE IF NOT EXISTS character_requests (
                    author_id TEXT NOT NULL, request_id TEXT NOT NULL, payload_hash TEXT NOT NULL,
                    profile_id TEXT NOT NULL, PRIMARY KEY(author_id, request_id)
                );
                CREATE TABLE IF NOT EXISTS character_mutations (
                    author_id TEXT NOT NULL, request_id TEXT NOT NULL, action TEXT NOT NULL,
                    target_id TEXT NOT NULL, payload_hash TEXT NOT NULL,
                    PRIMARY KEY(author_id, request_id)
                );
                CREATE TABLE IF NOT EXISTS character_profile_places (
                    profile_id TEXT NOT NULL REFERENCES character_profiles(id) ON DELETE CASCADE,
                    place_id TEXT NOT NULL, PRIMARY KEY(profile_id, place_id)
                );
                CREATE INDEX IF NOT EXISTS character_places_location ON character_profile_places(place_id);
                CREATE TABLE IF NOT EXISTS character_profile_place_history (
                    profile_id TEXT NOT NULL, revision INTEGER NOT NULL, place_ids TEXT NOT NULL,
                    PRIMARY KEY(profile_id, revision),
                    FOREIGN KEY(profile_id, revision) REFERENCES character_profile_history(profile_id, revision) ON DELETE CASCADE
                );
                INSERT OR IGNORE INTO character_profile_place_history
                    SELECT profile_id, revision, '[]' FROM character_profile_history;
                CREATE TABLE IF NOT EXISTS character_profile_titles (
                    profile_id TEXT PRIMARY KEY REFERENCES character_profiles(id) ON DELETE CASCADE,
                    title TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS character_profile_title_history (
                    profile_id TEXT NOT NULL, revision INTEGER NOT NULL, title TEXT NOT NULL,
                    PRIMARY KEY(profile_id, revision),
                    FOREIGN KEY(profile_id, revision) REFERENCES character_profile_history(profile_id, revision) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS character_profile_reviews (
                    profile_id TEXT PRIMARY KEY REFERENCES character_profiles(id) ON DELETE CASCADE,
                    revision INTEGER NOT NULL, status TEXT NOT NULL CHECK(status IN ('pending','approved','rejected')),
                    reason TEXT NOT NULL DEFAULT '', reviewer_id TEXT REFERENCES users(id), reviewed_at INTEGER
                );
                CREATE TABLE IF NOT EXISTS character_canonical_profiles (
                    character_id TEXT PRIMARY KEY REFERENCES characters(id) ON DELETE CASCADE,
                    profile_id TEXT NOT NULL REFERENCES character_profiles(id) ON DELETE CASCADE,
                    revision INTEGER NOT NULL, reviewer_id TEXT NOT NULL REFERENCES users(id),
                    reviewed_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS character_admin_requests (
                    administrator_id TEXT NOT NULL REFERENCES users(id), request_id TEXT NOT NULL,
                    action TEXT NOT NULL, target_id TEXT NOT NULL, payload_hash TEXT NOT NULL,
                    PRIMARY KEY(administrator_id, request_id)
                );
                CREATE TABLE IF NOT EXISTS character_admin_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, administrator_id TEXT NOT NULL REFERENCES users(id),
                    action TEXT NOT NULL, character_id TEXT NOT NULL, profile_id TEXT NOT NULL,
                    revision INTEGER NOT NULL, reason TEXT NOT NULL DEFAULT '',
                    payload_hash TEXT NOT NULL, created_at INTEGER NOT NULL
                );
                INSERT OR IGNORE INTO character_profile_titles SELECT id, '' FROM character_profiles;
                INSERT OR IGNORE INTO character_profile_title_history
                    SELECT profile_id, revision, '' FROM character_profile_history;
                INSERT OR IGNORE INTO character_profile_reviews (profile_id, revision, status)
                    SELECT id, revision, 'pending' FROM character_profiles;
            """)

    def active_places(self):
        """Follow validated catalogue updates without exposing removed/hidden locations."""
        if callable(self.places_provider):
            document = self.places_provider()
            if (not isinstance(document, dict) or "revision" not in document
                    or not isinstance(document.get("buildings"), list)):
                raise ValueError("Invalid dynamic place catalogue")
            stamp = ("provider", document["revision"])
        else:
            try:
                stat = self.places_path.stat()
            except FileNotFoundError:
                self.places, self.places_stamp = {}, None
                self.known_places = set()
                return self.places
            stamp = (stat.st_mtime_ns, stat.st_size)
            document = None
        if self.places_stamp != stamp:
            document = document if document is not None else json.loads(self.places_path.read_text(encoding="utf-8"))
            if document.get("schemaVersion", 1) != 1 or not isinstance(document.get("buildings"), list):
                raise ValueError("Invalid place catalogue")
            places, seen, known = {}, set(), set()
            for item in document["buildings"]:
                if (not isinstance(item, dict) or not isinstance(item.get("id"), str)
                        or not PLACE_ID.fullmatch(item["id"]) or item["id"] in seen
                        or not isinstance(item.get("name"), str) or not item["name"].strip()):
                    raise ValueError("Invalid or duplicate place identity")
                seen.add(item["id"])
                if item.get("status", "visible") != "deleted":
                    known.add(item["id"])
                if item.get("status", "visible") in ("visible", "destroyed"):
                    places[item["id"]] = {key: item.get(key, "") for key in ("id", "name", "section", "region", "kind")}
            self.places, self.known_places, self.places_stamp = places, known, stamp
        return self.places

    def validate_place(self, identity):
        if not isinstance(identity, str) or not PLACE_ID.fullmatch(identity):
            raise AccountError("地点格式无效。")
        if identity not in self.active_places():
            raise AccountError("地点不存在。", 404)
        return identity

    def normalize_places(self, values):
        if not isinstance(values, list) or len(values) > MAX_PLACES:
            raise AccountError("请选择有效地点，最多115处。")
        for identity in values:
            self.validate_place(identity)
        return sorted(set(values))

    def default_places(self, identity):
        return sorted(value for value in self.catalogue.get(identity, {}).get("placeIds", []) if value in self.places)

    @staticmethod
    def profile_places(db, profile_id):
        return [row["place_id"] for row in db.execute("SELECT place_id FROM character_profile_places WHERE profile_id=? ORDER BY place_id", (profile_id,))]

    def listing(self, user_id, place_id=None):
        self.active_places()
        if place_id is not None:
            self.validate_place(place_id)
        with self.accounts.connect() as db:
            db.execute("BEGIN")
            custom = db.execute("SELECT * FROM characters WHERE is_custom=1 ORDER BY created_at, id").fetchall()
            stats = {r["character_id"]: r for r in db.execute(
                "SELECT character_id, count(*) AS count, max(CASE WHEN author_id=? THEN 1 ELSE 0 END) AS mine FROM character_profiles GROUP BY character_id", (user_id,))}
            hints = {}
            for row in db.execute(
                    "SELECT p.character_id, p.text FROM character_profiles p JOIN characters c ON c.id=p.character_id "
                    "WHERE c.is_custom=1 ORDER BY CASE WHEN p.author_id=c.creator_id THEN 0 ELSE 1 END, p.created_at, p.id"):
                if row["character_id"] not in hints:
                    hints[row["character_id"]] = profile_hint(row["text"])
            links = {}
            for row in db.execute("SELECT p.character_id, l.place_id FROM character_profile_places l JOIN character_profiles p ON p.id=l.profile_id"):
                if row["place_id"] in self.places:
                    links.setdefault(row["character_id"], set()).add(row["place_id"])
            titles, my_titles, approved = {}, {}, {}
            for row in db.execute("SELECT p.*, u.username FROM character_profiles p JOIN users u ON u.id=p.author_id ORDER BY p.created_at,p.id"):
                archive = self.profile(row, db=db)
                titles.setdefault(row["character_id"], []).append({
                    "id": row["id"], "title": archive["title"], "authorId": row["author_id"], "review": archive["review"]})
                if row["author_id"] == user_id:
                    my_titles[row["character_id"]] = archive["title"]
                if archive["review"]["effective"]:
                    approved[row["character_id"]] = row["id"]
        result = [dict(self.catalogue[key], custom=False) for key in self.order]
        result += [{"id": row["id"], "name": row["name"], "hint": hints.get(row["id"], ""), "group": "玩家创建", "custom": True,
                    "createdByMe": row["creator_id"] == user_id} for row in custom]
        for item in result:
            row = stats.get(item["id"])
            item["profileCount"] = row["count"] if row else 0
            item["writtenByMe"] = bool(row and row["mine"])
            item["profileTitles"] = titles.get(item["id"], [])
            item["myTitle"] = my_titles.get(item["id"], "")
            item["approvedProfileId"] = approved.get(item["id"])
            item["defaultPlaceIds"] = self.default_places(item["id"])
            item["placeIds"] = sorted(set(item["defaultPlaceIds"]) | links.get(item["id"], set()))
        return [item for item in result if place_id is None or item["profileCount"] and place_id in item["placeIds"]]

    def profile(self, row, place_ids=None, db=None):
        if db is None:
            with self.accounts.connect() as connection:
                return self.profile(row, place_ids, db=connection)
        title = db.execute("SELECT title FROM character_profile_titles WHERE profile_id=?", (row["id"],)).fetchone()
        review = db.execute("SELECT * FROM character_profile_reviews WHERE profile_id=?", (row["id"],)).fetchone()
        current_review = review is not None and review["revision"] == row["revision"]
        effective = bool(current_review and review["status"] == "approved" and db.execute(
            "SELECT 1 FROM character_canonical_profiles WHERE character_id=? AND profile_id=? AND revision=?",
            (row["character_id"], row["id"], row["revision"])).fetchone())
        return {"id": row["id"], "characterId": row["character_id"], "title": title["title"] if title else "",
                "author": {"id": row["author_id"], "username": row["username"]},
                "text": row["text"], "revision": row["revision"],
                "placeIds": [value for value in (self.profile_places(db, row["id"]) if place_ids is None else place_ids) if value in self.places],
                "review": {"status": review["status"] if current_review else "pending", "effective": effective,
                           "reason": review["reason"] if current_review else "", "revision": row["revision"],
                           "reviewedAt": review["reviewed_at"] if current_review else None},
                "createdAt": row["created_at"], "updatedAt": row["updated_at"],
                "photoUrl": PREFIX + "/photos/" + row["id"] + "?v=" + str(row["revision"]) if row["photo"] else None}

    def detail(self, identity, user_id=None):
        self.active_places()
        with self.accounts.connect() as db:
            db.execute("BEGIN")
            record = db.execute("SELECT * FROM characters WHERE id=?", (identity,)).fetchone()
            if identity not in self.catalogue and (record is None or not record["is_custom"]):
                raise AccountError("角色不存在。", 404)
            item = dict(self.catalogue[identity], custom=False) if identity in self.catalogue else {
                "id": record["id"], "name": record["name"], "hint": "", "group": "玩家创建", "custom": True,
                "createdByMe": record["creator_id"] == user_id}
            item["profiles"] = [self.profile(row, db=db) for row in db.execute(
                "SELECT p.*, u.username FROM character_profiles p JOIN users u ON p.author_id=u.id WHERE p.character_id=? ORDER BY p.created_at, p.id", (identity,))]
            item["defaultPlaceIds"] = self.default_places(identity)
            item["placeIds"] = sorted(set(item["defaultPlaceIds"]).union(*(set(profile["placeIds"]) for profile in item["profiles"])))
            item["approvedProfileId"] = next((p["id"] for p in item["profiles"] if p["review"]["effective"]), None)
            return item

    def _resolve_playable(self, db, identity):
        if not isinstance(identity, str):
            raise AccountError("角色不存在。", 404)
        if identity in self.catalogue:
            item = self.catalogue[identity]
        else:
            record = db.execute("SELECT id,name FROM characters WHERE id=? AND is_custom=1", (identity,)).fetchone()
            if record is None:
                raise AccountError("角色不存在。", 404)
            item = dict(record)
        if item.get('group') == '历史与传说':
            raise AccountError("请选择当代人物。", 409)
        if db.execute("SELECT 1 FROM character_profiles WHERE character_id=? AND trim(text)<>''", (identity,)).fetchone() is None:
            raise AccountError("此角色尚未书写档案。", 409)
        profile = db.execute(
            "SELECT p.id,p.text,p.revision,p.photo IS NOT NULL AS has_photo,t.title FROM character_canonical_profiles c "
            "JOIN character_profiles p ON p.id=c.profile_id AND p.character_id=c.character_id AND p.revision=c.revision "
            "JOIN character_profile_reviews r ON r.profile_id=p.id AND r.revision=p.revision AND r.status='approved' "
            "LEFT JOIN character_profile_titles t ON t.profile_id=p.id "
            "WHERE c.character_id=?", (identity,)).fetchone()
        if profile is None:
            raise AccountError("此角色档案需管理员审核定档。", 409)
        photo = PREFIX + '/photos/' + profile['id'] + '?v=' + str(profile['revision']) if profile['has_photo'] else None
        return {'characterId': identity, 'name': item['name'], 'title': profile['title'] or '', 'text': profile['text'],
                'profileId': profile['id'], 'profileRevision': profile['revision'], 'photoUrl': photo,
                'placeIds': sorted(set(self.default_places(identity)) | {value for value in self.profile_places(db, profile['id']) if value in self.places})}

    def resolve_playable(self, user_id, character_id):
        self.active_places()
        with self.accounts.connect() as db:
            db.execute('BEGIN')
            return self._resolve_playable(db, character_id)

    @contextmanager
    def claim_profile(self, user_id, character_id):
        """Hold the chosen archive stable until its game claim is committed."""
        self.active_places()
        with self.accounts.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            yield self._resolve_playable(db, character_id)

    def playable_characters(self, user_id=None):
        self.active_places()
        with self.accounts.connect() as db:
            db.execute('BEGIN')
            identities = list(self.order)
            identities.extend(row['id'] for row in db.execute("SELECT id FROM characters WHERE is_custom=1 ORDER BY created_at,id"))
            approved = {row['character_id'] for row in db.execute('SELECT character_id FROM character_canonical_profiles')}
            result = []
            for identity in identities:
                if identity not in approved:
                    continue
                try:
                    profile = self._resolve_playable(db, identity)
                except AccountError:
                    continue
                result.append({'id': identity, 'characterId': identity, 'name': profile['name'], 'portraitUrl': profile['photoUrl']})
            return result

    def save(self, user, payload):
        try:
            validate_payload(payload)
        except ContentPolicyError as exc:
            raise AccountError(str(exc)) from None
        if set(payload) - {"characterId", "name", "title", "text", "photo", "revision", "requestId", "placeIds"}:
            raise AccountError("角色请求格式无效。")
        text, identity, request_id = payload.get("text"), payload.get("characterId"), payload.get("requestId")
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT or "\0" in text:
            raise AccountError("请填写角色描述，最多16000字。")
        text = text.strip()
        request_id = request_identity(request_id)
        name = character_name(payload["name"]) if "name" in payload else None
        title = profile_title(payload["title"]) if "title" in payload else None
        if identity is not None and (not isinstance(identity, str) or not re.fullmatch(r"(?:tkc-[a-z0-9-]{1,64}|custom-[a-f0-9]{32})", identity)):
            raise AccountError("角色不存在。", 404)
        revision = payload.get("revision", 0)
        if type(revision) is not int or revision < 0:
            raise AccountError("档案版本无效。")
        place_ids = self.normalize_places(payload["placeIds"]) if "placeIds" in payload else None
        self.active_places()
        digest = request_hash(dict(payload, placeIds=place_ids) if place_ids is not None else payload)
        photo = portrait_png(payload["photo"]) if "photo" in payload else None
        now = int(time.time() * 1000)
        with self.accounts.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if (identity is not None and identity not in self.catalogue
                    and db.execute("SELECT 1 FROM characters WHERE id=? AND is_custom=1", (identity,)).fetchone() is None):
                raise AccountError("角色不存在。", 404)
            if db.execute("SELECT 1 FROM character_mutations WHERE author_id=? AND request_id=?", (user["id"], request_id)).fetchone():
                raise AccountError("此提交已删除或已用于其他操作，请重新保存。", 409)
            old_request = db.execute("SELECT * FROM character_requests WHERE author_id=? AND request_id=?", (user["id"], request_id)).fetchone()
            if old_request:
                if old_request["payload_hash"] != digest:
                    raise AccountError("提交内容已变化，请重新保存。", 409)
                row = db.execute("SELECT p.*, u.username FROM character_profiles p JOIN users u ON u.id=p.author_id WHERE p.id=?", (old_request["profile_id"],)).fetchone()
                if row is None:
                    raise AccountError("此档案已删除，请重新保存。", 409)
                return self.profile(row, db=db)
            if identity is None:
                if name is None:
                    raise AccountError("请填写角色标题，最多64字。")
                identity = "custom-" + secrets.token_hex(16)
                db.execute("INSERT INTO characters VALUES (?, ?, 1, ?, ?)", (identity, name, user["id"], now))
            elif identity in self.catalogue:
                if name is not None:
                    raise AccountError("预设角色名称不能修改。")
                db.execute("INSERT OR IGNORE INTO characters VALUES (?, ?, 0, NULL, ?)", (identity, self.catalogue[identity]["name"], now))
            elif name is not None:
                creator = db.execute("SELECT creator_id,name FROM characters WHERE id=?", (identity,)).fetchone()
                if creator["creator_id"] != user["id"]:
                    raise AccountError("只能修改自己创建的角色标题。", 403)
                if name != creator["name"]:
                    selected = db.execute("SELECT profile_id,revision FROM character_canonical_profiles WHERE character_id=?", (identity,)).fetchone()
                    if selected is not None:
                        self.invalidate_profile(db, selected["profile_id"], selected["revision"])
                db.execute("UPDATE characters SET name=? WHERE id=?", (name, identity))
            previous = db.execute("SELECT * FROM character_profiles WHERE character_id=? AND author_id=?", (identity, user["id"])).fetchone()
            if previous and revision != previous["revision"] or not previous and revision != 0:
                raise AccountError("档案已更新，请关闭窗口并重新打开后编辑。", 409)
            if previous:
                profile_id = previous["id"]
                next_revision = previous["revision"] + 1
                if title is None:
                    old_title = db.execute("SELECT title FROM character_profile_titles WHERE profile_id=?", (profile_id,)).fetchone()
                    title = old_title["title"] if old_title else ""
                if place_ids is None:
                    place_ids = self.profile_places(db, profile_id)
                photo = photo if "photo" in payload else previous["photo"]
                db.execute("UPDATE character_profiles SET text=?, photo=?, revision=?, updated_at=? WHERE id=?", (text, photo, next_revision, now, profile_id))
            else:
                profile_id, next_revision = secrets.token_hex(16), 1
                db.execute("INSERT INTO character_profiles VALUES (?, ?, ?, ?, ?, 1, ?, ?)", (profile_id, identity, user["id"], text, photo, now, now))
                title = title or ""
            place_ids = place_ids or []
            db.execute("DELETE FROM character_profile_places WHERE profile_id=?", (profile_id,))
            db.executemany("INSERT INTO character_profile_places VALUES (?, ?)", [(profile_id, value) for value in place_ids])
            db.execute("INSERT INTO character_profile_history VALUES (?, ?, ?, ?, ?)", (profile_id, next_revision, text, photo, now))
            db.execute("INSERT INTO character_profile_place_history VALUES (?, ?, ?)", (profile_id, next_revision, json.dumps(place_ids)))
            db.execute("INSERT OR REPLACE INTO character_profile_titles VALUES (?, ?)", (profile_id, title))
            db.execute("INSERT INTO character_profile_title_history VALUES (?, ?, ?)", (profile_id, next_revision, title))
            self.invalidate_profile(db, profile_id, next_revision)
            db.execute("INSERT INTO character_requests VALUES (?, ?, ?, ?)", (user["id"], request_id, digest, profile_id))
            row = db.execute("SELECT p.*, u.username FROM character_profiles p JOIN users u ON u.id=p.author_id WHERE p.id=?", (profile_id,)).fetchone()
            return self.profile(row, place_ids, db=db)

    @staticmethod
    def invalidate_profile(db, profile_id, revision):
        db.execute("DELETE FROM character_canonical_profiles WHERE profile_id=?", (profile_id,))
        db.execute("INSERT OR REPLACE INTO character_profile_reviews VALUES (?, ?, 'pending', '', NULL, NULL)", (profile_id, revision))

    def require_admin(self, user, db=None):
        if db is None:
            with self.accounts.connect() as connection:
                return self.require_admin(user, db=connection)
        try:
            identity = user["id"]
        except (TypeError, KeyError, IndexError):
            raise AccountError("仅管理员可操作。", 403) from None
        if not isinstance(identity, str):
            raise AccountError("仅管理员可操作。", 403)
        row = db.execute("SELECT id,username,username_key FROM users WHERE id=?", (identity,)).fetchone()
        if row is None or row["username_key"] != "陆白":
            raise AccountError("仅管理员可操作。", 403)
        return dict(row)

    @staticmethod
    def _admin_request(db, user_id, action, profile_id, payload):
        request_id = request_identity(payload.get("requestId"))
        digest = request_hash(payload)
        previous = db.execute("SELECT * FROM character_admin_requests WHERE administrator_id=? AND request_id=?", (user_id, request_id)).fetchone()
        if previous is not None:
            if (previous["action"], previous["target_id"], previous["payload_hash"]) != (action, profile_id, digest):
                raise AccountError("提交内容已变化，请重新操作。", 409)
            return True
        return False

    @staticmethod
    def _admin_audit(db, user_id, action, row, payload, now, reason=""):
        digest = request_hash(payload)
        db.execute("INSERT INTO character_admin_requests VALUES (?, ?, ?, ?, ?)", (user_id, payload["requestId"], action, row["id"], digest))
        db.execute("INSERT INTO character_admin_audit (administrator_id,action,character_id,profile_id,revision,reason,payload_hash,created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                   (user_id, action, row["character_id"], row["id"], row["revision"], reason, digest, now))

    @staticmethod
    def _profile_row(db, profile_id):
        if not isinstance(profile_id, str) or not re.fullmatch(r"[a-f0-9]{32}", profile_id):
            raise AccountError("档案不存在。", 404)
        row = db.execute("SELECT p.*,u.username FROM character_profiles p JOIN users u ON u.id=p.author_id WHERE p.id=?", (profile_id,)).fetchone()
        if row is None:
            raise AccountError("档案不存在。", 404)
        return row

    def admin_profiles(self, user, filters=None):
        self.active_places()
        with self.accounts.connect() as db:
            db.execute("BEGIN")
            self.require_admin(user, db=db)
            filters = filters or {}
            if (not isinstance(filters, dict) or set(filters) - {"query", "status", "characterId"}
                    or any(not isinstance(value, str) for value in filters.values())
                    or filters.get("status", "") not in ("", "all", "pending", "approved", "rejected", "effective")):
                raise AccountError("筛选条件无效。")
            query, status, identity = filters.get("query", "").strip().casefold(), filters.get("status", ""), filters.get("characterId", "")
            records = {r["id"]: dict(r) for r in db.execute("SELECT * FROM characters")}
            identities = list(self.order) + [key for key in records if key not in self.catalogue]
            by_character = {}
            for row in db.execute("SELECT p.*,u.username FROM character_profiles p JOIN users u ON u.id=p.author_id ORDER BY p.created_at,p.id"):
                archive = self.profile(row, db=db)
                by_character.setdefault(row["character_id"], []).append(archive)
            result, profiles = [], []
            for key in identities:
                if identity and key != identity:
                    continue
                if key in self.catalogue:
                    character = dict(self.catalogue[key], custom=False)
                else:
                    record = records[key]
                    character = {"id": key, "name": record["name"], "custom": bool(record["is_custom"]),
                                 "group": "玩家创建" if record["is_custom"] else "已停用", "hint": "", "retired": not bool(record["is_custom"])}
                archives = by_character.get(key, [])
                character["approvedProfileId"] = next((p["id"] for p in archives if p["review"]["effective"]), None)
                character["profileCount"] = len(archives)
                selected = []
                for archive in archives:
                    if status == "effective" and not archive["review"]["effective"]:
                        continue
                    if status not in ("", "all", "effective") and archive["review"]["status"] != status:
                        continue
                    if query and query not in " ".join((character["name"], archive["title"], archive["text"], archive["author"]["username"])).casefold():
                        continue
                    selected.append(archive)
                    profiles.append(dict(archive, characterName=character["name"], characterGroup=character["group"]))
                if (status not in ("", "all") or query) and not selected:
                    continue
                character["profiles"] = selected
                character["defaultPlaceIds"] = self.default_places(key)
                character["placeIds"] = sorted(set(character["defaultPlaceIds"]).union(*(set(p["placeIds"]) for p in selected)))
                result.append(character)
            return {"characters": result, "profiles": profiles}

    def admin_save_profile(self, user, profile_id, payload):
        self.require_admin(user)
        if not isinstance(payload, dict) or set(payload) - {"title", "text", "photo", "placeIds", "revision", "requestId"}:
            raise AccountError("档案请求格式无效。")
        text, revision = payload.get("text"), payload.get("revision")
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT or "\0" in text:
            raise AccountError("请填写角色描述，最多16000字。")
        if type(revision) is not int or revision < 1:
            raise AccountError("档案版本无效。")
        title = profile_title(payload["title"]) if "title" in payload else None
        self.active_places()
        places = self.normalize_places(payload["placeIds"]) if "placeIds" in payload else None
        photo = portrait_png(payload["photo"]) if "photo" in payload else None
        with self.accounts.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            administrator = self.require_admin(user, db=db)
            repeated = self._admin_request(db, administrator["id"], "edit-profile", profile_id, payload)
            row = self._profile_row(db, profile_id)
            if repeated:
                return self.profile(row, db=db)
            if row["revision"] != revision:
                raise AccountError("档案已更新，请重新读取后编辑。", 409)
            if title is None:
                old_title = db.execute("SELECT title FROM character_profile_titles WHERE profile_id=?", (profile_id,)).fetchone()
                title = old_title["title"] if old_title else ""
            if places is None:
                places = self.profile_places(db, profile_id)
            if "photo" not in payload:
                photo = row["photo"]
            now, next_revision = int(time.time() * 1000), revision + 1
            db.execute("UPDATE character_profiles SET text=?,photo=?,revision=?,updated_at=? WHERE id=?", (text.strip(), photo, next_revision, now, profile_id))
            db.execute("INSERT INTO character_profile_history VALUES (?, ?, ?, ?, ?)", (profile_id, next_revision, text.strip(), photo, now))
            db.execute("DELETE FROM character_profile_places WHERE profile_id=?", (profile_id,))
            db.executemany("INSERT INTO character_profile_places VALUES (?, ?)", [(profile_id, value) for value in places])
            db.execute("INSERT INTO character_profile_place_history VALUES (?, ?, ?)", (profile_id, next_revision, json.dumps(places)))
            db.execute("INSERT OR REPLACE INTO character_profile_titles VALUES (?, ?)", (profile_id, title))
            db.execute("INSERT INTO character_profile_title_history VALUES (?, ?, ?)", (profile_id, next_revision, title))
            self.invalidate_profile(db, profile_id, next_revision)
            updated = self._profile_row(db, profile_id)
            self._admin_audit(db, administrator["id"], "edit-profile", updated, payload, now)
            return self.profile(updated, db=db)

    def admin_review_profile(self, user, profile_id, payload):
        with self.accounts.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            administrator = self.require_admin(user, db=db)
            if not isinstance(payload, dict) or set(payload) - {"revision", "approved", "reason", "requestId"}:
                raise AccountError("审核请求格式无效。")
            revision, approved, reason = payload.get("revision"), payload.get("approved"), payload.get("reason", "")
            if type(revision) is not int or revision < 1 or type(approved) is not bool:
                raise AccountError("审核版本或结果无效。")
            if not isinstance(reason, str) or len(reason) > 2000 or "\0" in reason:
                raise AccountError("审核意见最多2000字。")
            repeated = self._admin_request(db, administrator["id"], "review-profile", profile_id, payload)
            row = self._profile_row(db, profile_id)
            if repeated:
                return self.profile(row, db=db)
            if row["revision"] != revision:
                raise AccountError("档案已更新，请重新读取后审核。", 409)
            now, status = int(time.time() * 1000), "approved" if approved else "rejected"
            db.execute("INSERT OR REPLACE INTO character_profile_reviews VALUES (?, ?, ?, ?, ?, ?)", (profile_id, revision, status, reason.strip(), administrator["id"], now))
            if approved:
                db.execute("INSERT OR REPLACE INTO character_canonical_profiles VALUES (?, ?, ?, ?, ?)", (row["character_id"], profile_id, revision, administrator["id"], now))
            else:
                db.execute("DELETE FROM character_canonical_profiles WHERE profile_id=?", (profile_id,))
            self._admin_audit(db, administrator["id"], "review-profile", row, payload, now, reason.strip())
            return self.profile(row, db=db)

    def admin_delete_profile(self, user, profile_id, payload):
        with self.accounts.connect() as db:
            db.execute("PRAGMA secure_delete=ON")
            db.execute("BEGIN IMMEDIATE")
            administrator = self.require_admin(user, db=db)
            if not isinstance(payload, dict) or set(payload) != {"revision", "requestId"} or type(payload.get("revision")) is not int or payload["revision"] < 1:
                raise AccountError("删除请求格式无效。")
            if self._admin_request(db, administrator["id"], "delete-profile", profile_id, payload):
                return {"deleted": True}
            row = self._profile_row(db, profile_id)
            if row["revision"] != payload["revision"]:
                raise AccountError("档案已更新，请重新读取后删除。", 409)
            self._admin_audit(db, administrator["id"], "delete-profile", row, payload, int(time.time() * 1000))
            self.purge_profile(db, profile_id)
            return {"deleted": True}

    @staticmethod
    def deletion_request(db, user_id, payload, action, target_id, fields):
        if set(payload) != set(fields):
            raise AccountError("删除请求格式无效。")
        request_id = request_identity(payload.get("requestId"))
        digest = request_hash(payload)
        old = db.execute("SELECT * FROM character_mutations WHERE author_id=? AND request_id=?", (user_id, request_id)).fetchone()
        if old:
            if (old["action"], old["target_id"], old["payload_hash"]) != (action, target_id, digest):
                raise AccountError("提交内容已变化，请重新操作。", 409)
            return True
        if db.execute("SELECT 1 FROM character_requests WHERE author_id=? AND request_id=?", (user_id, request_id)).fetchone():
            raise AccountError("此请求已用于保存档案，请重新操作。", 409)
        return False

    @staticmethod
    def purge_profile(db, profile_id):
        # Retain only request identifiers and hashes, so a delayed save retry
        # cannot resurrect the removed text or photos after deletion.
        db.execute("INSERT INTO character_mutations SELECT author_id, request_id, 'deleted-save', profile_id, payload_hash FROM character_requests WHERE profile_id=?", (profile_id,))
        db.execute("DELETE FROM character_requests WHERE profile_id=?", (profile_id,))
        db.execute("DELETE FROM character_profile_places WHERE profile_id=?", (profile_id,))
        db.execute("DELETE FROM character_canonical_profiles WHERE profile_id=?", (profile_id,))
        db.execute("DELETE FROM character_profile_reviews WHERE profile_id=?", (profile_id,))
        db.execute("DELETE FROM character_profile_titles WHERE profile_id=?", (profile_id,))
        db.execute("DELETE FROM character_profile_title_history WHERE profile_id=?", (profile_id,))
        db.execute("DELETE FROM character_profile_place_history WHERE profile_id=?", (profile_id,))
        db.execute("DELETE FROM character_profile_history WHERE profile_id=?", (profile_id,))
        db.execute("DELETE FROM character_profiles WHERE id=?", (profile_id,))

    def delete_profile(self, user, profile_id, payload):
        revision = payload.get("revision")
        if type(revision) is not int or revision < 1:
            raise AccountError("档案版本无效。")
        with self.accounts.connect() as db:
            db.execute("PRAGMA secure_delete=ON")
            db.execute("BEGIN IMMEDIATE")
            if self.deletion_request(db, user["id"], payload, "delete-profile", profile_id, {"requestId", "revision"}):
                return {"deleted": True}
            row = db.execute("SELECT * FROM character_profiles WHERE id=?", (profile_id,)).fetchone()
            if row is None:
                raise AccountError("档案不存在。", 404)
            if row["author_id"] != user["id"]:
                raise AccountError("只能删除自己的档案。", 403)
            if row["revision"] != revision:
                raise AccountError("档案已更新，请关闭窗口并重新打开后删除。", 409)
            self.purge_profile(db, profile_id)
            db.execute("INSERT INTO character_mutations VALUES (?, ?, ?, ?, ?)",
                       (user["id"], payload["requestId"], "delete-profile", profile_id, request_hash(payload)))
        return {"deleted": True}

    def delete_character(self, user, identity, payload):
        with self.accounts.connect() as db:
            db.execute("PRAGMA secure_delete=ON")
            db.execute("BEGIN IMMEDIATE")
            if self.deletion_request(db, user["id"], payload, "delete-character", identity, {"requestId"}):
                return {"deleted": True}
            row = db.execute("SELECT * FROM characters WHERE id=?", (identity,)).fetchone()
            if identity in self.catalogue:
                raise AccountError("预设角色不能删除。", 403)
            if row is None or not row["is_custom"]:
                raise AccountError("角色不存在。", 404)
            if row["creator_id"] != user["id"]:
                raise AccountError("只能删除自己创建的角色。", 403)
            profiles = db.execute("SELECT id, author_id FROM character_profiles WHERE character_id=?", (identity,)).fetchall()
            if any(profile["author_id"] != user["id"] for profile in profiles):
                message = "此角色已有其他玩家的档案，暂不能删除角色。"
                if any(profile["author_id"] == user["id"] for profile in profiles):
                    message = "此角色已有其他玩家的档案，可单独删除自己的档案。"
                raise AccountError(message, 409)
            for profile in profiles:
                self.purge_profile(db, profile["id"])
            db.execute("DELETE FROM characters WHERE id=?", (identity,))
            db.execute("INSERT INTO character_mutations VALUES (?, ?, ?, ?, ?)",
                       (user["id"], payload["requestId"], "delete-character", identity, request_hash(payload)))
        return {"deleted": True}


def attach_characters(server, catalogue=None):
    handler_root = getattr(server.RequestHandlerClass, "keywords", {}).get("site_root", Path(__file__).resolve().parent)
    root = Path(getattr(server, "site_root", handler_root))
    if catalogue is None:
        catalogue = root / "public" / "character-presets.json"
        if not catalogue.is_file():
            catalogue = root / "character-presets.json"
    server.characters = CharacterStore(server.accounts, catalogue, root / "data" / "buildings.json")
    return server


class CharacterHandlerMixin:
    def handle_characters(self):
        path = urlsplit(self.path).path
        if path != PREFIX and not path.startswith(PREFIX + "/"):
            return False
        if path == PREFIX + "/":
            path = PREFIX
        self.close_connection = True
        try:
            user = self.current_account(required=True)
            store = self.server.characters
            if self.command in ("GET", "HEAD"):
                if path == PREFIX:
                    values = parse_qs(urlsplit(self.path).query, keep_blank_values=True).get("placeId", [])
                    if len(values) > 1:
                        raise AccountError("请选择一个地点。")
                    result = {"characters": store.listing(user["id"], values[0] if values else None), "user": {"id": user["id"], "username": user["username"]}}
                elif path == PREFIX + "/places":
                    result = {"places": list(store.active_places().values())}
                elif re.fullmatch(PREFIX + r"/photos/[a-f0-9]{32}", path):
                    with store.accounts.connect() as db:
                        row = db.execute("SELECT p.photo, p.character_id, c.is_custom FROM character_profiles p JOIN characters c ON c.id=p.character_id WHERE p.id=?", (path.rsplit("/", 1)[-1],)).fetchone()
                    if (row is None or row["photo"] is None
                            or row["character_id"] not in store.catalogue and not row["is_custom"]):
                        raise AccountError("照片不存在。", 404)
                    self.account_response(200, row["photo"], mime="image/png")
                    return True
                elif re.fullmatch(PREFIX + r"/(?:tkc-[a-z0-9-]{1,64}|custom-[a-f0-9]{32})", path):
                    result = {"character": store.detail(path.rsplit("/", 1)[-1], user["id"])}
                else:
                    raise AccountError("角色不存在。", 404)
                self.account_response(200, result)
            elif self.command == "POST" and (path == PREFIX + "/profiles"
                    or re.fullmatch(PREFIX + r"/profiles/[a-f0-9]{32}/delete", path)
                    or re.fullmatch(PREFIX + r"/(?:tkc-[a-z0-9-]{1,64}|custom-[a-f0-9]{32})/delete", path)):
                self.require_account_write()
                if self.headers.get("Transfer-Encoding"):
                    raise AccountError("请求格式无效。", 415)
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    raise AccountError("请求格式无效。") from None
                if not 0 < length <= MAX_BODY:
                    raise AccountError("照片或描述过大，请缩小后重试。", 413)
                self.connection.settimeout(15)
                try:
                    payload = json.loads(self.rfile.read(length))
                except (ValueError, UnicodeError):
                    raise AccountError("请求格式无效。") from None
                if not isinstance(payload, dict):
                    raise AccountError("请求格式无效。")
                store.accounts.throttle("character-write:" + user["id"], 120, 3600)
                if path == PREFIX + "/profiles":
                    result = {"profile": store.save(user, payload)}
                elif path.startswith(PREFIX + "/profiles/"):
                    result = store.delete_profile(user, path.split("/")[-2], payload)
                else:
                    result = store.delete_character(user, path.split("/")[-2], payload)
                self.account_response(200, result)
            else:
                raise AccountError("不支持此操作。", 405)
        except AccountError as exc:
            self.account_response(exc.status, {"error": str(exc)})
        except sqlite3.Error:
            self.account_response(503, {"error": "角色保存暂时不可用，请稍后重试。"})
        return True
