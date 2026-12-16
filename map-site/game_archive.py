"""Durable round archives and a single source for developer logs/player replays."""

import base64
import gzip
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time

from auth import AccountError
from game_log import GAME_TABLES, JOURNAL_TABLES, compact_archive, dialogue_rows, export_text, narrative


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def plain(value):
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {'encoding': 'base64', 'data': base64.b64encode(bytes(value)).decode('ascii')}
    if isinstance(value, dict):
        return {key: plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    return value


def restored(value):
    if isinstance(value, dict) and set(value) == {'encoding', 'data'} and value['encoding'] == 'base64':
        return base64.b64decode(value['data'], validate=True)
    return value


def table_names(db):
    return {row['name'] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}


def rows(db, table):
    if not re.fullmatch(r'[a-zA-Z_][a-zA-Z_0-9]*', table):
        raise ValueError('Invalid table')
    return [plain(dict(row)) for row in db.execute('SELECT * FROM "' + table + '" ORDER BY rowid')]


_barriers = {}
_end_mutexes = {}
_barriers_guard = threading.Lock()


class RoundBarrier:
    """Concurrent model workers; exclusive lifecycle transitions wait for all of them."""

    def __init__(self):
        self.condition = threading.Condition(threading.RLock())
        self.workers = {}
        self.owner = None
        self.depth = 0
        self.waiting = 0

    @contextmanager
    def worker(self):
        identity = threading.get_ident()
        with self.condition:
            while self.owner not in (None, identity) or self.waiting and self.owner != identity:
                self.condition.wait()
            self.workers[identity] = self.workers.get(identity, 0) + 1
        try:
            yield
        finally:
            with self.condition:
                self.workers[identity] -= 1
                if not self.workers[identity]:
                    del self.workers[identity]
                self.condition.notify_all()

    def __enter__(self):
        identity = threading.get_ident()
        with self.condition:
            self.waiting += 1
            try:
                while self.owner not in (None, identity) or any(worker != identity for worker in self.workers):
                    self.condition.wait()
                self.owner = identity
                self.depth += 1
            finally:
                self.waiting -= 1
        return self

    def __exit__(self, *_):
        with self.condition:
            self.depth -= 1
            if self.depth == 0:
                self.owner = None
                self.condition.notify_all()


class GameArchiveMixin:
    """The game transaction is authoritative; files are durable, recoverable copies."""

    def _init_archives(self):
        with _barriers_guard:
            self._round_barrier = _barriers.setdefault(str(self.path), RoundBarrier())
            self._end_lock = _end_mutexes.setdefault(str(self.path), threading.RLock())
        self._worker_local = threading.local()
        self.archive_dir = self.path.parent / 'game-logs'
        self.archive_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS game_sessions (
                    id TEXT PRIMARY KEY, number INTEGER NOT NULL UNIQUE,
                    started_at INTEGER NOT NULL, ended_at INTEGER, baseline TEXT NOT NULL,
                    payload TEXT, sha256 TEXT, filename TEXT);
                CREATE TABLE IF NOT EXISTS game_change_journal (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL,
                    source_table TEXT NOT NULL, operation TEXT NOT NULL,
                    before_row TEXT, after_row TEXT, created_at INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS game_journal_session ON game_change_journal(session_id,seq);
                CREATE TABLE IF NOT EXISTS model_call_traces (
                    id TEXT PRIMARY KEY REFERENCES model_calls(id), trace TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS game_archive_assets (sha256 TEXT PRIMARY KEY, data BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS game_replay_assets (session_id TEXT NOT NULL,sha256 TEXT NOT NULL,
                    PRIMARY KEY(session_id,sha256));
                CREATE TABLE IF NOT EXISTS game_replay_entries (
                    session_id TEXT NOT NULL,seq INTEGER NOT NULL,kind TEXT NOT NULL,category TEXT NOT NULL,
                    at INTEGER NOT NULL,actor_ids TEXT NOT NULL,search_text TEXT NOT NULL,
                    preview TEXT NOT NULL,detail TEXT NOT NULL,PRIMARY KEY(session_id,seq));
                CREATE TABLE IF NOT EXISTS game_replay_characters (
                    session_id TEXT NOT NULL,seq INTEGER NOT NULL,actor_id TEXT NOT NULL,
                    search_text TEXT NOT NULL,detail TEXT NOT NULL,PRIMARY KEY(session_id,seq));
            ''')
            # Schema checks and journal replacement form one writer transaction.
            # Concurrent service readers must never remove each other's triggers
            # or admit a story write while its journal is temporarily absent.
            db.execute('BEGIN IMMEDIATE')
            session_columns = {row['name'] for row in db.execute('PRAGMA table_info(game_sessions)')}
            for column in ('summary', 'replay_metadata'):
                if column not in session_columns:
                    db.execute('ALTER TABLE game_sessions ADD COLUMN ' + column + ' TEXT')
            columns = {row['name'] for row in db.execute('PRAGMA table_info(model_calls)')}
            if 'session_id' not in columns:
                db.execute('ALTER TABLE model_calls ADD COLUMN session_id TEXT')
            state = self._game_status(db)
            if state['status'] == 'ending':
                # A process death during a pending end must never resume gameplay.
                raw = json.loads(db.execute("SELECT value FROM metadata WHERE key='game_lifecycle'").fetchone()['value'])
                raw.update(status='paused', paused=True)
                db.execute("UPDATE metadata SET value=? WHERE key='game_lifecycle'", (encode(raw),))
            self._install_game_journal(db)
            if hasattr(self, 'migrate_progression_session'):
                self.migrate_progression_session(db)
        self._install_account_journal()
        with self.accounts.connect() as accounts:
            accounts.execute('UPDATE game_archive_context SET session_id=? WHERE singleton=1', (self.game_status()['sessionId'],))
        with self.connect() as db:
            for row in db.execute('SELECT * FROM game_sessions WHERE payload IS NOT NULL ORDER BY number').fetchall():
                if row['summary'] is None:
                    self._compact_session(db, row)
                    row = db.execute('SELECT * FROM game_sessions WHERE id=?', (row['id'],)).fetchone()
                target = self.archive_dir / (row['id'] + '.json')
                checksum = None
                if target.is_file():
                    digest = hashlib.sha256()
                    with open(target, 'rb') as archived:
                        for chunk in iter(lambda: archived.read(1024 * 1024), b''):
                            digest.update(chunk)
                    checksum = digest.hexdigest()
                if checksum != row['sha256']:
                    payload = db.execute('SELECT payload FROM game_sessions WHERE id=?', (row['id'],)).fetchone()['payload']
                    self._write_session_file(row['id'], payload.encode('utf-8'))

    @staticmethod
    def _game_status(db):
        row = db.execute("SELECT value FROM metadata WHERE key='game_lifecycle'").fetchone()
        raw = json.loads(row['value']) if row else {}
        active = raw.get('started') is True
        status = raw.get('status', 'running' if active else 'not_started')
        if status not in ('running', 'paused', 'ending') or not active:
            status, active = 'not_started', False
        return {'started': active, 'startedAt': raw.get('startedAt') if active else None,
                'status': status, 'paused': status == 'paused',
                'sessionId': raw.get('sessionId') if active else None,
                'sessionNumber': raw.get('sessionNumber', 0)}

    @staticmethod
    def _journal_expression(db, table, alias):
        columns = list(db.execute('PRAGMA table_info("' + table + '")'))
        values = []
        for column in columns:
            name = column['name']
            expression = alias + '."' + name + '"'
            if 'BLOB' in column['type'].upper():
                expression = 'CASE WHEN ' + expression + ' IS NULL THEN NULL ELSE json_object(\'encoding\',\'hex\',\'data\',hex(' + expression + ')) END'
            values.extend(("'" + name + "'", expression))
        return 'json_object(' + ','.join(values) + ')'

    def _install_game_journal(self, db):
        # Remove the old catch-all triggers, including multi-megabyte model traces
        # and map snapshots. Rebuilding is safe inside the caller's transaction.
        for trigger in db.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND name LIKE 'archive_%'").fetchall():
            db.execute('DROP TRIGGER "' + trigger['name'].replace('"', '""') + '"')
        for table in sorted(table_names(db) & JOURNAL_TABLES):
            if not re.fullmatch(r'[a-z_]+', table):
                continue
            for operation in ('INSERT', 'UPDATE', 'DELETE'):
                before = 'NULL' if operation == 'INSERT' else self._journal_expression(db, table, 'OLD')
                after = 'NULL' if operation == 'DELETE' else self._journal_expression(db, table, 'NEW')
                db.execute('CREATE TRIGGER IF NOT EXISTS "archive_' + table + '_' + operation.lower() + '" AFTER ' + operation +
                           ' ON "' + table + '" WHEN json_extract((SELECT value FROM metadata WHERE key=\'game_lifecycle\'),\'$.sessionId\') IS NOT NULL BEGIN '
                           'INSERT INTO game_change_journal(session_id,source_table,operation,before_row,after_row,created_at) '
                           "VALUES(json_extract((SELECT value FROM metadata WHERE key='game_lifecycle'),'$.sessionId'),'" + table + "','" + operation.lower() + "'," + before + ',' + after +
                           ",CAST((julianday('now')-2440587.5)*86400000 AS INTEGER)); END")

    def _install_account_journal(self):
        with self.accounts.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS game_archive_context (singleton INTEGER PRIMARY KEY CHECK(singleton=1),session_id TEXT);
                INSERT OR IGNORE INTO game_archive_context VALUES (1,NULL);
                CREATE TABLE IF NOT EXISTS game_profile_journal (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,session_id TEXT NOT NULL,
                    source_table TEXT NOT NULL,operation TEXT NOT NULL,before_row TEXT,after_row TEXT,created_at INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS game_profile_journal_session ON game_profile_journal(session_id,seq);
            ''')
            for table in sorted(table_names(db)):
                if table != 'characters' and not table.startswith('character_'):
                    continue
                for operation in ('INSERT', 'UPDATE', 'DELETE'):
                    before = 'NULL' if operation == 'INSERT' else self._journal_expression(db, table, 'OLD')
                    after = 'NULL' if operation == 'DELETE' else self._journal_expression(db, table, 'NEW')
                    db.execute('CREATE TRIGGER IF NOT EXISTS "archive_' + table + '_' + operation.lower() + '" AFTER ' + operation + ' ON "' + table +
                               '" WHEN (SELECT session_id FROM game_archive_context WHERE singleton=1) IS NOT NULL BEGIN '
                               'INSERT INTO game_profile_journal(session_id,source_table,operation,before_row,after_row,created_at) VALUES('
                               "(SELECT session_id FROM game_archive_context WHERE singleton=1),'" + table + "','" + operation.lower() + "'," + before + ',' + after +
                               ",CAST((julianday('now')-2440587.5)*86400000 AS INTEGER)); END")

    def _accounts_snapshot(self, db):
        data = {table: rows(db, table) for table in sorted(table_names(db))
                if table == 'characters' or table.startswith('character_')}
        data['users'] = [plain(dict(row)) for row in db.execute('SELECT id,username,avatar,created_at FROM users ORDER BY created_at,id')]
        return data

    def _baseline(self, db, accounts):
        tables = table_names(db)
        result = {'game': {table: rows(db, table) for table in
                          ('actors', 'resources', 'players', 'secretaries', 'acquaintances', 'npc_portrait_jobs',
                           'game_projects', 'game_commitments', 'game_institutions') if table in tables},
                  'accounts': self._accounts_snapshot(accounts), 'worldRevision': self.world_revision(db), 'peopleRulesVersion': 1,
                  'actorProfileMetadata': [dict(row) for row in db.execute("SELECT * FROM metadata WHERE key LIKE 'canonical-profile:%' OR key LIKE 'awakened:%' OR key LIKE 'profile-relations:%' OR key LIKE 'npc-source:%' OR key LIKE 'profile-paused:%' OR key LIKE 'actor-disabled:%'")]}
        if 'world_versions' in tables:
            result['world'] = plain(dict(db.execute('SELECT * FROM world_versions ORDER BY revision DESC LIMIT 1').fetchone()))
        return result

    def _start_session(self, user, payload):
        self.require_owner(user)
        if not isinstance(payload, dict) or set(payload) != {'requestId'}:
            raise AccountError('结构化结果字段无效。')
        with self.connect() as db:
            old = self._request(db, user, payload, 'game-start')
            if old is not None:
                return old
            if self._game_status(db)['status'] == 'ending':
                raise AccountError('游戏正在结束，请稍候。', 409)
        with self._round_barrier:
            with self.connect() as db:
                old = self._request(db, user, payload, 'game-start')
                if old is not None:
                    return old
                state = self._game_status(db)
                if state['started']:
                    if state['status'] != 'running':
                        raise AccountError('请先恢复或结束当前游戏。', 409)
                    return self._remember(db, user, payload, 'game-start', state)
            profile_changes = self.sync_profile_actors()
            with self.accounts.connect() as accounts:
                accounts.execute('BEGIN IMMEDIATE')
                with self.connect() as db:
                    db.execute('BEGIN IMMEDIATE')
                    state = self._game_status(db)
                    if state['started']:
                        raise AccountError('游戏状态已更新，请刷新后重试。', 409)
                    self._retire_prelude_bindings(db)
                    self._retire_unintroduced_candidates(db, prelude=True)
                    self._install_game_journal(db)
                    number = db.execute('SELECT COALESCE(MAX(number),0)+1 FROM game_sessions').fetchone()[0]
                    identity, now = 'session-' + secrets.token_hex(16), int(time.time() * 1000)
                    baseline = self._baseline(db, accounts)
                    state = {'started': True, 'startedAt': now, 'status': 'running', 'paused': False,
                             'sessionId': identity, 'sessionNumber': number}
                    db.execute('INSERT INTO game_sessions(id,number,started_at,baseline) VALUES (?,?,?,?)',
                               (identity, number, now, encode(baseline)))
                    db.execute("UPDATE metadata SET value=? WHERE key='game_lifecycle'", (encode(dict(state, startedBy=user['id'])),))
                    if hasattr(self, 'start_progression'):
                        self.start_progression(db, identity)
                    db.execute('UPDATE model_calls SET session_id=? WHERE session_id IS NULL AND task_id IN (SELECT id FROM tasks)', (identity,))
                    if not profile_changes:
                        db.execute("UPDATE metadata SET value=CAST(value AS INTEGER)+1 WHERE key='world_revision'")
                    self._audit(db, user, 'game-start', state)
                    result = self._remember(db, user, payload, 'game-start', state)
                accounts.execute('UPDATE game_archive_context SET session_id=? WHERE singleton=1', (identity,))
            return result

    def _change_lifecycle(self, user, payload, action):
        self.require_owner(user)
        if not isinstance(payload, dict) or set(payload) != {'requestId'}:
            raise AccountError('结构化结果字段无效。')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old = self._request(db, user, payload, action)
            if old is not None:
                return old
            state = self._game_status(db)
            if not state['started']:
                raise AccountError('游戏尚未开始。', 409)
            if state['status'] == 'ending':
                raise AccountError('游戏正在结束，请稍候。', 409)
            if hasattr(self, 'progression_tick'):
                # Account for play up to this exact pause/resume boundary.
                self.progression_tick(db)
            state.update(status='paused' if action == 'game-pause' else 'running', paused=action == 'game-pause')
            raw = json.loads(db.execute("SELECT value FROM metadata WHERE key='game_lifecycle'").fetchone()['value'])
            raw.update(state)
            db.execute("UPDATE metadata SET value=? WHERE key='game_lifecycle'", (encode(raw),))
            if hasattr(self, 'progression_anchor'):
                self.progression_anchor(db)
            self._audit(db, user, action, state)
            result = self._remember(db, user, payload, action, state)
        if action == 'game-pause' and not getattr(self._worker_local, 'in_model', False):
            with self._round_barrier:
                pass
        return result

    def pause_game(self, user, payload):
        return self._change_lifecycle(user, payload, 'game-pause')

    def resume_game(self, user, payload):
        return self._change_lifecycle(user, payload, 'game-resume')

    def _write_session_file(self, session_id, data):
        if not re.fullmatch(r'session-[a-f0-9]{32}', session_id):
            raise ValueError('Invalid session identity')
        target = self.archive_dir / (session_id + '.json')
        temporary = self.archive_dir / ('.' + session_id + '-' + secrets.token_hex(8) + '.tmp')
        try:
            with open(temporary, 'xb') as output:
                os.chmod(temporary, 0o600)
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, target)
        finally:
            if temporary.exists():
                temporary.unlink()
        return target

    @staticmethod
    def _session_summary(row, payload=None):
        counts = payload['session']['counts'] if payload is not None else (
            json.loads(row['counts']) if 'counts' in row.keys() else json.loads(row['payload'])['session']['counts'])
        identity = row['id']
        return {'id': identity, 'number': row['number'], 'startedAt': row['started_at'], 'endedAt': row['ended_at'],
                'counts': counts,
                'logUrl': '/api/admin/game/sessions/' + identity + '/log',
                'replayUrl': '/api/game/replays/' + identity}

    def _archive_payload(self, db, accounts, session, ended_at, user):
        baseline = json.loads(session['baseline'])
        source = {table: rows(db, table) for table in sorted(table_names(db))
                  if table in GAME_TABLES - {'model_calls', 'npc_portrait_calls', 'metadata'}}
        source['metadata'] = [dict(row) for row in db.execute("SELECT * FROM metadata WHERE key LIKE 'npc-source:%' OR key LIKE 'awakened:%' OR key LIKE 'profile-relations:%' OR key LIKE 'canonical-profile:%' OR key LIKE 'profile-paused:%' OR key LIKE 'actor-disabled:%'")]
        if 'world_versions' in table_names(db):
            world = db.execute('SELECT * FROM world_versions ORDER BY revision DESC LIMIT 1').fetchone()
            source['world_versions'] = [plain(dict(world))] if world else []
        session_id = session['id']
        # Persistent finance/admin records remain live; the archive contains this round only.
        for table in ('model_calls', 'npc_portrait_calls'):
            source[table] = [plain(dict(row)) for row in db.execute('SELECT * FROM ' + table + ' WHERE session_id=? ORDER BY created_at,id', (session_id,))]
        source['model_call_inputs'] = [{'id': row['id'], 'payload': encode({'role': row['role']})} for row in db.execute(
            "SELECT i.id,json_extract(i.payload,'$.role') AS role FROM model_call_inputs i JOIN model_calls c ON c.id=i.id WHERE c.session_id=?", (session_id,))]
        source['admin_audit'] = [row for row in source.get('admin_audit', []) if row['created_at'] >= session['started_at']]
        changes = [dict(row) for row in db.execute('SELECT * FROM game_change_journal WHERE session_id=? AND source_table IN (' + ','.join('?' for _ in JOURNAL_TABLES) + ') ORDER BY seq', (session_id, *sorted(JOURNAL_TABLES)))]
        profile_changes = [dict(row) for row in accounts.execute('SELECT * FROM game_profile_journal WHERE session_id=? ORDER BY seq', (session_id,))]
        for change in changes + profile_changes:
            for field in ('before_row', 'after_row'):
                change[field] = json.loads(change[field]) if change[field] else None
        counts = {key: len(source[table]) for key, table in
                  (('characters', 'actors'), ('events', 'events'), ('news', 'news'), ('messages', 'messages'),
                   ('directMessages', 'direct_messages'), ('modelCalls', 'model_calls'))}
        archive = {'schemaVersion': 1, 'kind': 'tiankang-game-log',
                'session': {'id': session_id, 'number': session['number'], 'startedAt': session['started_at'],
                            'endedAt': ended_at, 'endedBy': user['id'], 'counts': counts},
                'initialState': baseline, 'source': {'game': source, 'accounts': self._accounts_snapshot(accounts)},
                'changes': {'game': changes, 'profiles': profile_changes}}
        return compact_archive(archive, lambda digest, data: self._save_archive_asset(db, session_id, digest, data))

    @staticmethod
    def _save_archive_asset(db, session_id, digest, data):
        db.execute('INSERT OR IGNORE INTO game_archive_assets VALUES (?,?)', (digest, data))
        db.execute('INSERT OR IGNORE INTO game_replay_assets VALUES (?,?)', (session_id, digest))

    def _compact_session(self, db, row):
        raw = row['payload'].encode('utf-8')
        if hashlib.sha256(raw).hexdigest() != row['sha256']:
            raise AccountError('日志校验失败。', 503)
        archive = json.loads(raw)
        if archive.get('schemaVersion') != 2:
            backup = self.archive_dir / 'legacy'
            backup.mkdir(mode=0o700, exist_ok=True)
            target = backup / (row['id'] + '-' + row['sha256'] + '.json.gz')
            if not target.exists():
                temporary = target.with_suffix('.tmp')
                with open(temporary, 'wb') as stream:
                    os.chmod(temporary, 0o600)
                    with gzip.GzipFile(fileobj=stream, mode='wb', mtime=0) as zipped:
                        zipped.write(raw)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, target)
            archive = compact_archive(archive, lambda digest, data: self._save_archive_asset(db, row['id'], digest, data))
            data = encode(archive).encode('utf-8')
            self._write_session_file(row['id'], data)
            db.execute('UPDATE game_sessions SET payload=?,sha256=?,baseline=? WHERE id=?',
                       (data.decode('utf-8'), hashlib.sha256(data).hexdigest(), '{}', row['id']))
        self._index_session(db, row, archive)
        db.execute('DELETE FROM game_change_journal WHERE session_id=?', (row['id'],))

    def _index_session(self, db, row, archive):
        replay = self._replay_document(row, archive)
        sid = row['id']
        db.execute('DELETE FROM game_replay_entries WHERE session_id=?', (sid,))
        timeline = dialogue_rows(archive['source']['game'])
        for table, kind in (('news', 'news'), ('events', 'event'), ('tasks', 'task')):
            timeline.extend({'type': kind, 'at': item.get('created_at', 0), 'data': item} for item in archive['source']['game'].get(table, []))
        timeline.sort(key=lambda item: (item['at'], item['type'], str(item['data'].get('id', item['data'].get('seq', '')))))
        for seq, entry in enumerate(timeline):
            item, kind = entry['data'], entry['type']
            category = 'conversation' if kind in ('message', 'communication', 'model_call') else kind
            actors = list({str(item[key]) for key in ('actor_id', 'actorId', 'sender_actor_id', 'recipient_actor_id') if item.get(key)})
            prose = item.get('body') or item.get('text') or item.get('summary') or item.get('message') or narrative(item.get('output')) or ''
            preview = {key: item[key] for key in ('id', 'seq', 'actor_id', 'sender_actor_id', 'recipient_actor_id', 'role', 'phase', 'state', 'title', 'error') if key in item}
            preview['text'] = prose[:1200]
            more = len(prose) > 1200 or bool(item.get('proposal') or item.get('mutations'))
            projected = {'id': str(seq), 'type': kind, 'category': category, 'at': entry['at'], 'data': preview, 'hasDetail': more}
            db.execute('INSERT INTO game_replay_entries VALUES (?,?,?,?,?,?,?,?,?)',
                       (sid, seq, kind, category, entry['at'], encode(actors), encode(item).lower(), encode(projected), encode(entry)))
        db.execute('DELETE FROM game_replay_characters WHERE session_id=?', (sid,))
        initial = {item['id']: item for item in replay['initialCharacters']}
        for seq, character in enumerate(replay['characters']):
            actor = character['id']
            item = dict(character, initial=initial.get(actor),
                        resources=[item for item in replay['resources'] if item.get('actor_id') == actor],
                        memories=[item for item in replay['memories'] if item.get('actor_id') == actor],
                        plans=[item for item in replay['plans'] if item.get('actor_id') == actor])
            db.execute('INSERT INTO game_replay_characters VALUES (?,?,?,?,?)', (sid, seq, actor, encode(item).lower(), encode(item)))
        summary = self._session_summary(row, archive)
        summary['logBytes'] = len(export_text(archive, replay).encode('utf-8'))
        counts = dict(summary['counts'], conversations=sum(entry['type'] in ('message', 'communication', 'model_call') for entry in timeline))
        metadata = {'counts': counts, 'characters': [{'id': item['id'], 'name': item['name']} for item in replay['characters']],
                    'placeNames': replay['placeNames']}
        db.execute('UPDATE game_sessions SET summary=?,replay_metadata=? WHERE id=?', (encode(summary), encode(metadata), sid))

    @staticmethod
    def _insert_rows(db, table, values):
        for row in values:
            columns = list(row)
            db.execute('INSERT INTO "' + table + '" (' + ','.join('"' + key + '"' for key in columns) + ') VALUES (' + ','.join('?' for _ in columns) + ')',
                       tuple(restored(row[key]) for key in columns))

    def _reset_round(self, db, baseline, session_id, user):
        self.npc_library.capture(self, db)
        # Clear transient story state in dependency order; preserve the cost ledger.
        db.execute('DELETE FROM recruitment_slots')
        db.execute('DELETE FROM recruitment_candidates')
        db.execute('DELETE FROM game_adjudications')
        if hasattr(self, 'reset_progression'):
            # These rows may reference round-only actors. Restore their opening
            # state only after the actors below have been restored.
            self.reset_progression(db, {})
        for table in ('news', 'events', 'memories', 'plans', 'communications', 'direct_reads', 'direct_messages', 'binding_history', 'secretary_prompt_history'):
            db.execute('DELETE FROM ' + table)
        db.execute('DELETE FROM messages')
        db.execute('DELETE FROM tasks')
        db.execute('DELETE FROM player_tasks')
        db.execute("DELETE FROM requests WHERE action NOT IN ('game-start','game-pause','game-resume','game-end')")
        if 'admin_operation_journal' in table_names(db):
            db.execute('DELETE FROM admin_operation_journal')
        if 'admin_news_versions' in table_names(db):
            db.execute('DELETE FROM admin_news_versions')
        initial_actors = {row['id']: row for row in baseline['game']['actors']}
        if not baseline.get('peopleRulesVersion'):
            prior_people = {row['actor_id'] for table in ('players', 'resources') for row in baseline['game'].get(table, [])}
            for original in initial_actors.values():
                if original.get('character_id') and original['id'] not in prior_people:
                    original['active'] = 0
        db.execute('DELETE FROM players')
        db.execute('DELETE FROM resources')
        db.execute('DELETE FROM acquaintances')
        # Paid portrait assets keep the same person across rounds. World state
        # resets below; a later awakening attaches its already generated photo.
        for row in db.execute('SELECT * FROM actors').fetchall():
            original = initial_actors.get(row['id'])
            if original:
                columns = [key for key in original if key != 'id']
                db.execute('UPDATE actors SET ' + ','.join('"' + key + '"=?' for key in columns) + ' WHERE id=?',
                           tuple(original[key] for key in columns) + (row['id'],))
            elif not db.execute('SELECT 1 FROM tasks WHERE actor_id=?', (row['id'],)).fetchone():
                db.execute('DELETE FROM actors WHERE id=?', (row['id'],))
            else:
                db.execute("UPDATE actors SET location_id=NULL,status='',revision=0,observed_location_id=NULL,observed_status='',visibility='public',known_by='[]' WHERE id=?", (row['id'],))
        for identity, row in initial_actors.items():
            if not db.execute('SELECT 1 FROM actors WHERE id=?', (identity,)).fetchone():
                self._insert_rows(db, 'actors', [row])
        for table in ('resources', 'players'):
            self._insert_rows(db, table, baseline['game'][table])
        self._queue_missing_npc_portraits(db)
        self._insert_rows(db, 'acquaintances', baseline['game'].get('acquaintances', []))
        db.execute("DELETE FROM metadata WHERE key LIKE 'canonical-profile:%' OR key LIKE 'awakened:%' OR key LIKE 'profile-relations:%' OR key LIKE 'npc-source:%' OR key LIKE 'npc-library:%' OR key LIKE 'profile-paused:%' OR key LIKE 'actor-disabled:%'")
        self._insert_rows(db, 'metadata', baseline.get('actorProfileMetadata', []))
        self._retire_prelude_bindings(db)
        self._retire_unintroduced_candidates(db, prelude=True)
        if hasattr(self, 'reset_progression'):
            self.reset_progression(db, baseline)
        if baseline.get('world') and 'world_versions' in table_names(db):
            opening = baseline['world']
            revision = db.execute('SELECT COALESCE(MAX(revision),0)+1 FROM world_versions').fetchone()[0]
            db.execute('INSERT INTO world_versions VALUES (?,?,?,?,?,?)',
                       (revision, opening['snapshot'], opening['sha256'], user['id'], int(time.time() * 1000),
                        encode([{'type': 'game_reset', 'sessionId': session_id}])))
        db.execute("UPDATE metadata SET value=CAST(value AS INTEGER)+1 WHERE key='world_revision'")

    def end_game(self, user, payload):
        self.require_owner(user)
        if getattr(self._worker_local, 'in_model', False):
            raise AccountError('模型调用尚未结束，请稍后结束游戏。', 409)
        with self._end_lock:
            return self._end_game(user, payload)

    def _end_game(self, user, payload):
        self.require_owner(user)
        if not isinstance(payload, dict) or set(payload) != {'requestId'}:
            raise AccountError('结构化结果字段无效。')
        if getattr(self._worker_local, 'in_model', False):
            raise AccountError('模型调用尚未结束，请稍后结束游戏。', 409)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old = self._request(db, user, payload, 'game-end')
            if old is not None:
                return old
            state = self._game_status(db)
            if not state['started']:
                raise AccountError('游戏尚未开始。', 409)
            if state['status'] == 'ending':
                raise AccountError('游戏正在结束，请稍候。', 409)
            previous_state = dict(state)
            state.update(status='ending', paused=False)
            db.execute("UPDATE metadata SET value=? WHERE key='game_lifecycle'", (encode(state),))
        try:
            with self._round_barrier, self.accounts.connect() as accounts:
                accounts.execute('BEGIN IMMEDIATE')
                with self.connect() as db:
                    db.execute('BEGIN IMMEDIATE')
                    session = db.execute('SELECT * FROM game_sessions WHERE id=?', (state['sessionId'],)).fetchone()
                    if session is None:
                        raise AccountError('当前游戏存档尚未就绪，请暂停后重新开始。', 409)
                    if db.execute("SELECT 1 FROM model_calls WHERE session_id=? AND state='reserved'", (session['id'],)).fetchone():
                        # Another process still owns a provider call; never reset over it.
                        raise AccountError('模型调用尚未结束，请稍后结束游戏。', 409)
                    ended_at = int(time.time() * 1000)
                    self._audit(db, user, 'game-end', {'sessionId': session['id'], 'endedAt': ended_at})
                    archive = self._archive_payload(db, accounts, session, ended_at, user)
                    data = encode(archive).encode('utf-8')
                    self._write_session_file(session['id'], data)
                    db.execute('UPDATE game_sessions SET ended_at=?,payload=?,sha256=?,filename=? WHERE id=?',
                               (ended_at, data.decode('utf-8'), hashlib.sha256(data).hexdigest(), session['id'] + '.json', session['id']))
                    self._index_session(db, dict(session, ended_at=ended_at), archive)
                    # Stop journals before resetting; archived records are immutable.
                    closed = {'started': False, 'startedAt': None, 'status': 'not_started', 'paused': False,
                              'sessionId': None, 'sessionNumber': session['number']}
                    db.execute("UPDATE metadata SET value=? WHERE key='game_lifecycle'", (encode(closed),))
                    self._reset_round(db, json.loads(session['baseline']), session['id'], user)
                    db.execute("UPDATE game_sessions SET baseline='{}' WHERE id=?", (session['id'],))
                    db.execute('DELETE FROM game_change_journal WHERE session_id=?', (session['id'],))
                    summary_row = dict(session, ended_at=ended_at)
                    summary = self._session_summary(summary_row, archive)
                    result = self._remember(db, user, payload, 'game-end', dict(closed, session=summary))
                accounts.execute('UPDATE game_archive_context SET session_id=NULL WHERE singleton=1')
                accounts.execute('DELETE FROM game_profile_journal WHERE session_id=?', (session['id'],))
            return result
        except Exception:
            with self.connect() as db:
                current = self._game_status(db)
                if current['sessionId'] == state['sessionId'] and current['status'] == 'ending':
                    db.execute("UPDATE metadata SET value=? WHERE key='game_lifecycle'", (encode(previous_state),))
            raise

    @staticmethod
    def _require_replay_user(user):
        try:
            identity = user['id']
        except (KeyError, TypeError, IndexError):
            identity = None
        if not identity:
            raise AccountError('请先登录。', 401)

    def list_sessions(self, user):
        self._require_replay_user(user)
        with self.connect() as db:
            return {'sessions': [json.loads(row['summary']) for row in db.execute(
                'SELECT summary FROM game_sessions WHERE summary IS NOT NULL ORDER BY number DESC')]}

    def _session_payload(self, session_id):
        if not isinstance(session_id, str) or not re.fullmatch(r'session-[a-f0-9]{32}', session_id):
            raise AccountError('复盘不存在。', 404)
        with self.connect() as db:
            row = db.execute('SELECT * FROM game_sessions WHERE id=? AND payload IS NOT NULL', (session_id,)).fetchone()
        if not row:
            raise AccountError('复盘不存在。', 404)
        if hashlib.sha256(row['payload'].encode('utf-8')).hexdigest() != row['sha256']:
            raise AccountError('日志校验失败。', 503)
        return row, json.loads(row['payload'])

    def session_log(self, user, session_id):
        self.require_owner(user)
        return self._session_payload(session_id)[1]

    def session_log_text(self, user, session_id):
        self.require_owner(user)
        row, archive = self._session_payload(session_id)
        return export_text(archive, self._replay_document(row, archive)).encode('utf-8')

    def replay_page(self, user, session_id, query=None):
        self._require_replay_user(user)
        query = query or {}
        if (set(query) - {'view', 'type', 'actor', 'q', 'cursor', 'limit'} or
                any(len(values) != 1 for values in query.values())):
            raise AccountError('复盘参数无效。')
        values = {key: value[0] for key, value in query.items()}
        view, kind = values.get('view', 'timeline'), values.get('type', '')
        if view not in ('timeline', 'news', 'conversation', 'characters') or kind not in ('', 'event', 'news', 'conversation', 'task', 'audit'):
            raise AccountError('复盘参数无效。')
        try:
            cursor, limit = int(values.get('cursor', 0)), int(values.get('limit', 40))
        except (ValueError, TypeError):
            raise AccountError('复盘游标无效。')
        if not 0 <= cursor < 2**63 or not 1 <= limit <= 80 or len(values.get('q', '')) > 200 or len(values.get('actor', '')) > 128:
            raise AccountError('复盘参数无效。')
        with self.connect() as db:
            row = db.execute('SELECT summary,replay_metadata FROM game_sessions WHERE id=? AND summary IS NOT NULL', (session_id,)).fetchone()
            if not row:
                raise AccountError('复盘不存在。', 404)
            metadata = json.loads(row['replay_metadata'])
            where, args = ['session_id=?'], [session_id]
            table = 'game_replay_characters' if view == 'characters' else 'game_replay_entries'
            if view != 'characters' and (view != 'timeline' or kind):
                where.append('category=?')
                args.append(view if view != 'timeline' else kind)
            elif view == 'timeline':
                where.append("category!='task'")
            if values.get('actor'):
                where.append('actor_id=?' if view == 'characters' else 'EXISTS (SELECT 1 FROM json_each(actor_ids) WHERE value=?)')
                args.append(values['actor'])
            if values.get('q', '').strip():
                where.append('instr(search_text,?)>0')
                args.append(values['q'].strip().lower())
            clause = ' AND '.join(where)
            total = db.execute('SELECT COUNT(*) FROM ' + table + ' WHERE ' + clause, args).fetchone()[0]
            field = 'detail' if view == 'characters' else 'preview'
            page = [json.loads(item[field]) for item in db.execute('SELECT ' + field + ' FROM ' + table + ' WHERE ' + clause + ' ORDER BY seq LIMIT ? OFFSET ?', (*args, limit, cursor))]
        return {'session': json.loads(row['summary']), **metadata, 'view': view,
                'entries': page, 'total': total, 'nextCursor': cursor + len(page) if cursor + len(page) < total else None}

    def replay_entry(self, user, session_id, seq):
        self._require_replay_user(user)
        if not re.fullmatch(r'[0-9]{1,12}', seq):
            raise AccountError('复盘记录不存在。', 404)
        with self.connect() as db:
            row = db.execute('SELECT detail FROM game_replay_entries WHERE session_id=? AND seq=?', (session_id, int(seq))).fetchone()
        if not row:
            raise AccountError('复盘记录不存在。', 404)
        return json.loads(row['detail'])

    def replay_asset(self, user, session_id, digest):
        self._require_replay_user(user)
        with self.connect() as db:
            row = db.execute('SELECT data FROM game_archive_assets JOIN game_replay_assets USING(sha256) WHERE session_id=? AND sha256=?', (session_id, digest)).fetchone()
        if not row:
            raise AccountError('照片不存在。', 404)
        return bytes(row['data'])

    @staticmethod
    def _archived_rows(archive, table, account=False, keys=('id',)):
        namespace = 'accounts' if account else 'game'
        journal = 'profiles' if account else 'game'
        merged = {}
        snapshots = list(archive['initialState'].get(namespace, {}).get(table, []))
        for change in archive['changes'][journal]:
            if change['source_table'] == table:
                snapshots.extend(value for value in (change['before_row'], change['after_row']) if value)
        snapshots.extend(archive['source'][namespace].get(table, []))
        for value in snapshots:
            identity = tuple(value.get(key) for key in keys)
            merged[identity] = dict(merged.get(identity, {}), **value)
        return list(merged.values())

    @staticmethod
    def _photo_data_url(photo):
        if not isinstance(photo, dict):
            return None
        if photo.get('asset') and photo.get('url', '').startswith('/api/game/replays/'):
            return photo['url']
        if photo.get('encoding') == 'base64':
            return 'data:image/png;base64,' + photo['data']
        if photo.get('encoding') == 'hex':
            return 'data:image/png;base64,' + base64.b64encode(bytes.fromhex(photo['data'])).decode('ascii')
        return None

    @staticmethod
    def _replay_characters(actors, accounts, portraits=None):
        profiles = {row['id']: row for row in accounts.get('character_profiles', [])}
        approved = {row['character_id']: row for row in accounts.get('character_canonical_profiles', [])}
        result = []
        generated = {row['actor_id']: row for row in portraits or [] if row.get('state') == 'ready'}
        for actor in actors:
            item = dict(actor)
            canonical = approved.get(actor.get('character_id'))
            profile = profiles.get(canonical['profile_id']) if canonical else None
            photo = profile.get('photo') if profile else None
            if not photo and actor['id'] in generated:
                photo = generated[actor['id']].get('photo')
            item['photoDataUrl'] = GameArchiveMixin._photo_data_url(photo)
            item['profile'] = profile
            result.append(item)
        return result

    def replay_session(self, user, session_id):
        self._require_replay_user(user)
        row, archive = self._session_payload(session_id)
        return self._replay_document(row, archive)

    def _replay_document(self, row, archive):
        game = archive['source']['game']
        initial = archive['initialState']
        result = {'session': self._session_summary(row, archive),
                  'characters': self._replay_characters(self._archived_rows(archive, 'actors'), archive['source']['accounts'], game.get('npc_portrait_jobs', [])),
                  'initialCharacters': self._replay_characters(initial['game']['actors'], initial['accounts'], initial['game'].get('npc_portrait_jobs', []))}
        users = {person['id']: person['username'] for person in archive['source']['accounts'].get('users', [])}
        character_names = {character['id']: character['name'] for character in self._archived_rows(archive, 'characters', True)}
        titles = {title['profile_id']: title['title'] for title in self._archived_rows(archive, 'character_profile_titles', True, ('profile_id',))}
        historical_titles = {(title['profile_id'], title['revision']): title['title'] for title in
                             self._archived_rows(archive, 'character_profile_title_history', True, ('profile_id', 'revision'))}
        result['profiles'] = []
        histories = self._archived_rows(archive, 'character_profile_history', True, ('profile_id', 'revision'))
        known_history = {(history['profile_id'], history['revision']) for history in histories}
        profile_snapshots = list(initial['accounts'].get('character_profiles', []))
        for change in archive['changes']['profiles']:
            if change['source_table'] == 'character_profiles':
                profile_snapshots.extend(value for value in (change['before_row'], change['after_row']) if value)
        profile_snapshots.extend(archive['source']['accounts'].get('character_profiles', []))
        for profile in profile_snapshots:
            key = (profile['id'], profile['revision'])
            if key not in known_history:
                histories.append({'profile_id': profile['id'], 'revision': profile['revision'], 'text': profile['text'],
                                  'photo': profile.get('photo'), 'saved_at': profile.get('updated_at', profile.get('created_at'))})
                known_history.add(key)
        for history in histories:
            history['title'] = historical_titles.get((history['profile_id'], history['revision']), titles.get(history['profile_id'], ''))
            history['photoDataUrl'] = self._photo_data_url(history.pop('photo', None))
        live_profiles = {profile['id'] for profile in archive['source']['accounts'].get('character_profiles', [])}
        for profile in self._archived_rows(archive, 'character_profiles', True):
            item = dict(profile, title=titles.get(profile['id'], ''), authorName=users.get(profile['author_id'], ''),
                        characterName=character_names.get(profile['character_id'], ''),
                        deleted=profile['id'] not in live_profiles,
                        history=sorted([history for history in histories if history['profile_id'] == profile['id']], key=lambda value: value['revision']))
            photo = item.pop('photo', None)
            item['photoDataUrl'] = self._photo_data_url(photo)
            result['profiles'].append(item)
        live_actors = {actor['id'] for actor in game['actors']}
        for character in result['characters']:
            character['deleted'] = character['id'] not in live_actors
            character['profiles'] = [profile for profile in result['profiles'] if profile['character_id'] == character.get('character_id')]
        inputs = {item['id']: json.loads(item['payload']) for item in game.get('model_call_inputs', [])}
        traces = {item['id']: json.loads(item['trace']) for item in game.get('model_call_traces', [])}
        task_actors = {item['id']: item['actor_id'] for item in game.get('tasks', [])}
        result['agentRuns'] = [dict(call, input=inputs.get(call['id']), trace=traces.get(call['id']),
                                    role=call.get('role') or inputs.get(call['id'], {}).get('role', call['phase']),
                                    actor_id=task_actors.get(call['task_id']),
                                    output=json.loads(call['output']) if call.get('output') else None,
                                    usage=json.loads(call['usage']) if call.get('usage') else None)
                               for call in game.get('model_calls', [])]
        result.update(resources=game.get('resources', []), memories=game.get('memories', []), plans=game.get('plans', []),
                      tasks=game.get('tasks', []), changes=archive['changes'],
                      bindingHistory=game.get('binding_history', []), secretaryPromptHistory=game.get('secretary_prompt_history', []),
                      worldVersions=game.get('world_versions', []),
                      initialState={key: value for key, value in archive['initialState'].items() if key != 'accounts'})
        result['portraitCalls'] = game.get('npc_portrait_calls', [])
        result['costs'] = {'textCny': sum(call['cost'] if call.get('cost') is not None else call['reserved'] for call in game.get('model_calls', [])) / 1000000.0,
                           'portraitCny': sum(call['cost'] if call.get('cost') is not None else call['reserved'] for call in game.get('npc_portrait_calls', [])) / 1000000.0}
        world = archive.get('map', {}).get('state', {})
        result['places'] = world.get('placesDocument', {}).get('buildings', [])
        result['placeNames'] = {place['id']: place.get('name', place['id']) for place in result['places']}
        timeline = []
        for table, kind in (('news', 'news'), ('events', 'event'), ('messages', 'message'), ('communications', 'communication')):
            result[table] = list(game.get(table, []))
            for item in result[table]:
                timeline.append({'type': kind, 'at': item.get('created_at', 0), 'data': item})
        result['directMessages'] = game.get('direct_messages', [])
        result['directReads'] = game.get('direct_reads', [])
        result['acquaintances'] = game.get('acquaintances', [])
        for message in result['directMessages']:
            # Existing replay conversation rendering understands sender/recipient/text.
            projected = dict(message, id='direct-' + str(message['id']), channel='direct')
            result['communications'].append(projected)
            timeline.append({'type': 'communication', 'at': message['created_at'], 'data': projected})
        for run in result['agentRuns']:
            timeline.append({'type': 'model_call', 'at': run['created_at'], 'data': run})
        result['timeline'] = sorted(timeline, key=lambda item: (item['at'], item['type']))
        groups = {item.get('character_id') or item['id']: item for item in result['characters']}
        for profile in result['profiles']:
            if profile['character_id'] not in groups:
                item = {'id': 'archive-' + profile['character_id'], 'name': profile.get('characterName') or profile.get('title') or '人物档案',
                        'character_id': profile['character_id'], 'profiles': []}
                result['characters'].append(item)
                groups[profile['character_id']] = item
            person = groups[profile['character_id']]
            if not any(old['id'] == profile['id'] for old in person.get('profiles', [])):
                person.setdefault('profiles', []).append(profile)
        return result
