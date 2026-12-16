"""Private, persistent shared-world runtime. Model outputs are proposals only."""

from contextlib import contextmanager, ExitStack
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time
from urllib.parse import parse_qs, urlsplit

from auth import AccountError
from game_content_policy import ContentPolicyError, validate_payload, redact_payload
from game_archive import GameArchiveMixin
from game_recruitment import GameRecruitmentMixin
from npc_library import NpcLibrary, library_path
from game_people import GamePeopleMixin
from game_contacts import GameContactsMixin
from game_portraits import GamePortraitMixin, PortraitService
from game_progression import GameProgressionMixin
from game_queries import GameQueriesMixin
from game_adjudication import GameAdjudicationMixin
from game_workflow import GameWorkflowMixin
from game_publicity import GamePublicityMixin, public_news_event, observation, visible_event
from game_map import GameMapMixin
from game_runner import resolve_runtime_directory, ModelRunError

PREFIX = '/api/game'
STATES = ('queued', 'running', 'waiting_budget', 'awaiting_player', 'awaiting_admin', 'failed', 'completed', 'rejected')
PROPOSAL_KEYS = {'summary', 'visibility', 'participants', 'relatedActorIds', 'expectedRevision', 'mutations', 'requiresAdmin'}
SECRETARY_KEYS = {'name', 'age', 'gender', 'personality', 'catchphrase'}
DEFAULT_SECRETARY_PROMPT = '回答简短清楚，帮助我理解消息、联系人物和提交行动。'


def world_contract():
    """The deployed Python and DSH adapters read the same versioned contract."""
    root = resolve_runtime_directory(site_root=Path(__file__).resolve().parent)
    return json.loads((root / 'world-contract.json').read_text(encoding='utf-8'))


def contract_limit(name, fallback):
    return world_contract().get('limits', {}).get({'text': 'textChars', 'status': 'statusChars'}.get(name, name), fallback)


def role_mutation_types(role, task):
    if role == 'secretary' and (task['kind'] in ('incoming', 'relay', 'inbox')
                               or task['phase'] in ('secretary_receive', 'secretary_relay')):
        return []
    kinds = [kind for kind in world_contract()['mutations'] if kind != 'resource_transfer']
    may_send = role == 'director' or (role == 'npc' and task['phase'] == 'npc'
                                    and task['kind'] in ('reaction', 'dialogue', 'npc_contact'))
    return kinds if may_send else [kind for kind in kinds if kind != 'message_send']


class ModelContext(dict):
    """A bounded visible context plus its same-snapshot private query capability."""

    def __init__(self, value, read_archive):
        super().__init__(value)
        self.read_archive = read_archive


@contextmanager
def provided_connection(value):
    """Borrow a transaction without committing or closing it (Python 3.6)."""
    yield value


def packed(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def unpack(value, default=None):
    return json.loads(value) if value else default


def money(value, positive=False):
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise AccountError('金额格式无效。')
    try:
        result = Decimal(str(value))
        if not result.is_finite() or result < 0 or positive and result <= 0 or result > 10 ** 12:
            raise ValueError()
        if result * 1000000 != (result * 1000000).to_integral_value():
            raise ValueError()
        return int(result * 1000000)
    except (InvalidOperation, ValueError, OverflowError):
        raise AccountError('金额需为非负数，最多六位小数。')


def text_value(value, limit=4000, empty=False):
    if not isinstance(value, str) or '\0' in value or len(value) > limit or not empty and not value.strip():
        raise AccountError('文字内容无效。')
    try:
        validate_payload(value)
    except ContentPolicyError as exc:
        raise AccountError(str(exc)) from None
    return value.strip()


def fields(value, keys):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise AccountError('结构化结果字段无效。')
    return value


def integer(value):
    if type(value) is not int or value < 0:
        raise AccountError('版本格式无效。')
    return value


def recall_terms(query):
    """Bound lexical retrieval; Chinese phrases need no external tokenizer."""
    terms = []
    for chunk in re.findall(r'[A-Za-z0-9_]{3,}|[\u3400-\u9fff]{2,}', query):
        if re.fullmatch(r'[A-Za-z0-9_]+', chunk):
            terms.append(chunk)
        else:
            pairs = [chunk[i:i + 2] for i in range(len(chunk) - 1)]
            triples = [chunk[i:i + 3] for i in range(len(chunk) - 2)]
            terms.extend(pairs[:12] + triples[:12] + pairs[-4:])
    return list(dict.fromkeys(terms))[:40]


def recalled_rows(db, table, where, parameters, query, limit=10, field='text', recent=3, transform=None):
    if table not in ('memories', 'messages', 'plans', 'events', 'communications', 'direct_messages') or field not in ('text', 'summary'):
        raise ValueError('Unsupported recall source')
    terms = recall_terms(query)
    if transform is not None:
        visible=[transform(row) for row in db.execute('SELECT rowid AS recall_index,* FROM '+table+' WHERE '+where+' ORDER BY recall_index',parameters)]
        visible=[row for row in visible if row is not None]
        result={row['recall_index']:row for row in visible[-min(recent,limit):]}
        for row in sorted(visible,key=lambda item:(sum(term in item[field] for term in terms),item['recall_index']),reverse=True):
            if len(result)>=limit:break
            result[row['recall_index']]=row
        return sorted(result.values(),key=lambda row:row['recall_index'])
    ranking = '+'.join('CASE WHEN instr(' + field + ',?)>0 THEN 1 ELSE 0 END' for _ in terms) or '0'
    rows = db.execute('SELECT rowid AS recall_index,*,(' + ranking + ') AS recall_score FROM ' + table +
                      ' WHERE ' + where + ' ORDER BY recall_score DESC,recall_index DESC LIMIT ?',
                      tuple(terms) + tuple(parameters) + (limit,)).fetchall()
    latest = db.execute('SELECT rowid AS recall_index,* FROM ' + table + ' WHERE ' + where +
                        ' ORDER BY recall_index DESC LIMIT ?', tuple(parameters) + (min(recent, limit),)).fetchall()
    result = {row['recall_index']: row for row in latest}
    for row in rows:
        if len(result) >= limit:
            break
        result[row['recall_index']] = row
    return sorted(result.values(), key=lambda row: row['recall_index'])


def excerpt(value, query, limit=200):
    start = 0
    if len(value) > limit:
        matches = [value.find(term) for term in sorted(recall_terms(query), key=len, reverse=True) if term in value]
        if matches:
            start = max(0, min(matches[0] - limit // 3, len(value) - limit))
    end = min(len(value), start + limit)
    return {'text': ('…' if start else '') + value[start:end] + ('…' if end < len(value) else ''),
            'textTruncated': start > 0 or end < len(value), 'excerptStart': start, 'excerptEnd': end}


class NeedsDecision(AccountError):
    pass


class AdministratorDecision(NeedsDecision):
    """A human request or a real service charge needs administrator authority."""
    pass


def explicit_admin_request(task):
    """Only the originating player's words can request human intervention."""
    if not task['user_id'] or task['kind'] not in ('command', 'plan_check'):
        return False
    # Quoted statements and questions about intervention confer no authority.
    content = re.sub(r'“[^”]*”|‘[^’]*’|"[^"]*"|\'[^\']*\'|`[^`]*`', '', task['text'])
    for clause in re.split(r'[。！？!?；;\n]', content):
        clause = clause.strip()
        if clause.startswith(('请问', '请询问', '请告诉')):
            continue
        request = re.match(r'^(?:(?:我(?:想|要|希望)?)|(?:现在|本次|这次|麻烦|请你|请帮我|帮我)[，, ]*)?'
                           r'(?:请|要求|申请|提交|交由|交给)(?P<prefix>.{0,12}?)管理员(?P<action>.{0,8}?)'
                           r'(?:裁决|介入|决定|核定|改写|修改|更改)', clause)
        if request and not re.search(r'不|无须|无需|别|是否|能否|要不要|用不用|需不需要|该不该|告诉|询问|问问', request.group('prefix') + request.group('action')):
            return True
    return False


class NewsRewrite(AccountError):
    pass


class ReviewAgain(AccountError):
    pass


class TaskRetired(Exception):
    pass


class GameNotStarted(AccountError):
    def __init__(self):
        super().__init__('游戏尚未开始，请先前往角色系统。', 409)


class GamePaused(AccountError):
    def __init__(self):
        super().__init__('游戏已暂停。', 409)


class GameStore(GameRecruitmentMixin, GamePeopleMixin, GameContactsMixin, GameArchiveMixin, GamePortraitMixin, GameProgressionMixin, GameQueriesMixin, GameAdjudicationMixin, GameWorkflowMixin, GamePublicityMixin, GameMapMixin):
    def __init__(self, accounts, characters, database=None, owner_username='陆白', seed_path=None):
        self.accounts, self.characters = accounts, characters
        self.path = Path(database or accounts.path.with_name('game.sqlite3')).resolve()
        if self.path == Path(accounts.path).resolve():
            raise ValueError('Game database must be separate from account database')
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.npc_library = NpcLibrary(library_path(accounts.path))
        library_seed = Path(__file__).with_name('npc-library-seed.sqlite3')
        self.npc_library.import_seed(library_seed)
        self.npc_library.import_seed(Path(accounts.path).parent / 'npc-library-import.sqlite3')
        self.owner_username = owner_username
        seed_path = Path(seed_path or Path(__file__).with_name('game-seed.json'))
        self.seed = json.loads(seed_path.read_text(encoding='utf-8')) if seed_path.is_file() else {}
        with self.connect() as db:
            db.executescript('''
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                INSERT OR IGNORE INTO metadata VALUES ('world_revision','0');
                INSERT OR IGNORE INTO metadata VALUES ('game_lifecycle','{"started":false,"startedAt":null}');
                CREATE TABLE IF NOT EXISTS actors (
                    id TEXT PRIMARY KEY, character_id TEXT UNIQUE, name TEXT NOT NULL,
                    portrait_url TEXT, description TEXT NOT NULL DEFAULT '', location_id TEXT,
                    status TEXT NOT NULL DEFAULT '', revision INTEGER NOT NULL DEFAULT 0,
                    active INTEGER NOT NULL DEFAULT 1, observed_location_id TEXT, observed_status TEXT NOT NULL DEFAULT '',
                    visibility TEXT NOT NULL DEFAULT 'public', known_by TEXT NOT NULL DEFAULT '[]');
                CREATE TABLE IF NOT EXISTS players (user_id TEXT PRIMARY KEY, actor_id TEXT NOT NULL UNIQUE REFERENCES actors(id));
                CREATE TABLE IF NOT EXISTS secretaries (user_id TEXT PRIMARY KEY, settings TEXT NOT NULL, revision INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS secretary_photos (user_id TEXT PRIMARY KEY, photo BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS resources (actor_id TEXT NOT NULL REFERENCES actors(id), resource TEXT NOT NULL,
                    balance INTEGER NOT NULL CHECK(balance>=0), revision INTEGER NOT NULL, source TEXT NOT NULL,
                    PRIMARY KEY(actor_id,resource));
                CREATE TABLE IF NOT EXISTS tasks (id TEXT PRIMARY KEY, user_id TEXT, actor_id TEXT NOT NULL REFERENCES actors(id),
                    text TEXT NOT NULL, kind TEXT NOT NULL, state TEXT NOT NULL, phase TEXT NOT NULL,
                    proposal TEXT, event_id TEXT, draft TEXT, message TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '',
                    created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, lease TEXT, lease_until INTEGER,
                    attempts INTEGER NOT NULL DEFAULT 0, trigger_key TEXT UNIQUE, admin_approved INTEGER NOT NULL DEFAULT 0,
                    generation INTEGER NOT NULL DEFAULT 0, audience TEXT NOT NULL DEFAULT '[]',
                    reviewed_revision INTEGER, review_retries INTEGER NOT NULL DEFAULT 0,
                    publish_news INTEGER, news_value_reason TEXT NOT NULL DEFAULT '', communication_id TEXT);
                CREATE INDEX IF NOT EXISTS task_queue ON tasks(state,created_at);
                CREATE TABLE IF NOT EXISTS requests (user_id TEXT NOT NULL, request_id TEXT NOT NULL,
                    action TEXT NOT NULL, digest TEXT NOT NULL, result TEXT NOT NULL, PRIMARY KEY(user_id,request_id));
                CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE,
                    task_id TEXT NOT NULL UNIQUE, actor_id TEXT NOT NULL, summary TEXT NOT NULL,
                    visibility TEXT NOT NULL, participants TEXT NOT NULL, related TEXT NOT NULL,
                    mutations TEXT NOT NULL, world_revision INTEGER NOT NULL, created_at INTEGER NOT NULL,
                    publish_news INTEGER NOT NULL DEFAULT 0, news_value_reason TEXT NOT NULL DEFAULT '');
                CREATE TABLE IF NOT EXISTS news (seq INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL UNIQUE REFERENCES events(id),
                    title TEXT NOT NULL, body TEXT NOT NULL, visibility TEXT NOT NULL, participants TEXT NOT NULL,
                    created_at INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS memories (id INTEGER PRIMARY KEY AUTOINCREMENT, actor_id TEXT NOT NULL,
                    type TEXT NOT NULL, text TEXT NOT NULL, source_event_id TEXT NOT NULL, created_at INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS plans (id TEXT PRIMARY KEY, actor_id TEXT NOT NULL, text TEXT NOT NULL,
                    trigger TEXT NOT NULL, state TEXT NOT NULL, task_id TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY AUTOINCREMENT, actor_id TEXT NOT NULL,
                    role TEXT NOT NULL, text TEXT NOT NULL, audience TEXT NOT NULL, task_id TEXT,
                    created_at INTEGER NOT NULL, channel TEXT NOT NULL DEFAULT 'legacy', user_id TEXT);
                CREATE UNIQUE INDEX IF NOT EXISTS message_once ON messages(task_id,role);
                CREATE TABLE IF NOT EXISTS model_calls (id TEXT PRIMARY KEY, task_id TEXT NOT NULL, phase TEXT NOT NULL,
                    day TEXT NOT NULL, state TEXT NOT NULL, reserved INTEGER NOT NULL, cost INTEGER,
                    usage TEXT, output TEXT, model TEXT, error TEXT, created_at INTEGER NOT NULL, world_revision INTEGER);
                CREATE TABLE IF NOT EXISTS model_call_inputs (id TEXT PRIMARY KEY REFERENCES model_calls(id), payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS admin_audit (seq INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL,
                    action TEXT NOT NULL, detail TEXT NOT NULL, created_at INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS communications (id TEXT PRIMARY KEY, sender_actor_id TEXT NOT NULL,
                    recipient_actor_id TEXT NOT NULL, text TEXT NOT NULL, dedupe_key TEXT NOT NULL UNIQUE,
                    source_task_id TEXT NOT NULL, delivery_task_id TEXT, state TEXT NOT NULL, created_at INTEGER NOT NULL,
                    reply_depth INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS binding_history (seq INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL,
                    previous_actor_id TEXT, actor_id TEXT NOT NULL, profile_id TEXT NOT NULL, profile_revision INTEGER NOT NULL, created_at INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS secretary_prompt_history (user_id TEXT NOT NULL, revision INTEGER NOT NULL,
                    prompt TEXT NOT NULL, source_task_id TEXT NOT NULL UNIQUE, created_at INTEGER NOT NULL,
                    PRIMARY KEY(user_id,revision));
            ''')
            columns = {r['name'] for r in db.execute('PRAGMA table_info(tasks)')}
            for column, declaration in (('generation', 'INTEGER NOT NULL DEFAULT 0'), ('audience', "TEXT NOT NULL DEFAULT '[]'"),
                                        ('reviewed_revision', 'INTEGER'), ('review_retries', 'INTEGER NOT NULL DEFAULT 0'),
                                        ('publish_news', 'INTEGER'), ('news_value_reason', "TEXT NOT NULL DEFAULT ''"), ('communication_id', 'TEXT')):
                if column not in columns:
                    db.execute('ALTER TABLE tasks ADD COLUMN ' + column + ' ' + declaration)
            for column, declaration in (('resolution', 'TEXT'), ('dependencies', 'TEXT'), ('repair_count', 'INTEGER NOT NULL DEFAULT 0'),
                                        ('available_at', 'INTEGER NOT NULL DEFAULT 0'), ('available_tick', 'INTEGER NOT NULL DEFAULT 0'),
                                        ('brief_published', 'INTEGER NOT NULL DEFAULT 0')):
                if column not in columns:
                    db.execute('ALTER TABLE tasks ADD COLUMN ' + column + ' ' + declaration)
            if not self._game_status(db)['started']:
                # A release upgrade never resumes an old gameplay lease before opening.
                db.execute("UPDATE tasks SET state='queued',lease=NULL,lease_until=NULL WHERE state='running' AND kind!='admin'")
            message_columns = {r['name'] for r in db.execute('PRAGMA table_info(messages)')}
            for column, declaration in (('channel', "TEXT NOT NULL DEFAULT 'legacy'"), ('user_id', 'TEXT')):
                if column not in message_columns:
                    db.execute('ALTER TABLE messages ADD COLUMN ' + column + ' ' + declaration)
            if 'reply_depth' not in {r['name'] for r in db.execute('PRAGMA table_info(communications)')}:
                db.execute('ALTER TABLE communications ADD COLUMN reply_depth INTEGER NOT NULL DEFAULT 0')
            db.execute("""UPDATE messages SET channel='secretary',user_id=(SELECT user_id FROM tasks WHERE tasks.id=messages.task_id)
                WHERE channel='legacy' AND role IN ('player','secretary') AND EXISTS
                (SELECT 1 FROM tasks WHERE tasks.id=messages.task_id AND tasks.kind='command' AND tasks.actor_id=messages.actor_id AND tasks.user_id IS NOT NULL)""")
            if 'world_revision' not in {r['name'] for r in db.execute('PRAGMA table_info(model_calls)')}:
                db.execute('ALTER TABLE model_calls ADD COLUMN world_revision INTEGER')
            event_columns = {r['name'] for r in db.execute('PRAGMA table_info(events)')}
            for column, declaration in (('publish_news', 'INTEGER NOT NULL DEFAULT 0'), ('news_value_reason', "TEXT NOT NULL DEFAULT ''")):
                if column not in event_columns:
                    db.execute('ALTER TABLE events ADD COLUMN ' + column + ' ' + declaration)
            if 'resolution' not in event_columns:
                db.execute('ALTER TABLE events ADD COLUMN resolution TEXT')
            actor_columns = {r['name'] for r in db.execute('PRAGMA table_info(actors)')}
            for column, declaration in (('observed_location_id', 'TEXT'), ('observed_status', "TEXT NOT NULL DEFAULT ''"),
                                        ('visibility', "TEXT NOT NULL DEFAULT 'public'"), ('known_by', "TEXT NOT NULL DEFAULT '[]'")):
                if column not in actor_columns:
                    db.execute('ALTER TABLE actors ADD COLUMN ' + column + ' ' + declaration)
            self._init_publicity(db)
            self._init_people(db)
            self._init_workflow(db)
            self._init_contacts(db)
            self._init_recruitment(db)
            self._init_portraits(db)
            self.init_progression(db)
            self.init_adjudication(db)
            self._resume_director_cases(db)
            if not db.execute("SELECT 1 FROM metadata WHERE key='observed_seeded'").fetchone():
                db.execute("UPDATE actors SET observed_location_id=location_id,observed_status=status WHERE visibility='public'")
                db.execute("INSERT INTO metadata VALUES ('observed_seeded','1')")
        os.chmod(str(self.path), 0o600)
        self._init_archives()
        self.npc_library.import_database(self.path)
        with self.connect() as db:
            self.npc_library.capture(self, db)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(str(self.path), timeout=10)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        try:
            with db:
                yield db
        finally:
            db.close()

    def _resume_director_cases(self, db):
        """Return legacy routine referrals to review; never grant approval."""
        for task in db.execute("SELECT * FROM tasks WHERE state='awaiting_admin' AND kind!='admin'").fetchall():
            if explicit_admin_request(task) or db.execute(
                    "SELECT 1 FROM model_calls WHERE task_id=? AND (state IN ('reserved','unknown') OR cost>reserved)",
                    (task['id'],)).fetchone():
                continue
            phase = task['phase']
            if phase in ('execute', 'action_review') and task['proposal']:
                phase = 'action_review'
            elif phase in ('news_review', 'news_write', 'publish') and task['event_id']:
                phase = 'news_write'
            elif phase not in ('secretary', 'secretary_receive', 'npc', 'npc_direct', 'director_planning'):
                continue
            db.execute("""UPDATE tasks SET state='queued',phase=?,generation=generation+1,
                lease=NULL,lease_until=NULL,resolution=NULL,adjudication=NULL,dependencies=NULL,
                reviewed_revision=NULL,available_tick=0,available_at=0,review_retries=0,repair_count=0,
                error=?,updated_at=? WHERE id=? AND state='awaiting_admin'""",
                (phase, '由总导演按当前事实裁定日常行动；不以数值预算、余额登记或普通资料缺项交管理员。',
                 int(time.time() * 1000), task['id']))

    def is_owner(self, user):
        """Pin the first real account matching the configured owner, never a model identity."""
        if not user:
            return False
        try:
            identity = user['id']
        except (KeyError, TypeError):
            return False
        with self.accounts.connect() as accounts:
            actual = accounts.execute('SELECT id,username_key FROM users WHERE id=?', (identity,)).fetchone()
        if not actual or actual['username_key'] != self.owner_username.casefold():
            return False
        with self.connect() as db:
            row = db.execute("SELECT value FROM metadata WHERE key='owner_user_id'").fetchone()
            if row:
                return row['value'] == identity
        with self.connect() as db:
            db.execute("INSERT OR IGNORE INTO metadata VALUES ('owner_user_id',?)", (identity,))
            return db.execute("SELECT value FROM metadata WHERE key='owner_user_id'").fetchone()['value'] == identity

    def require_owner(self, user):
        if not self.is_owner(user):
            raise AccountError('需要管理员权限。', 403)

    @staticmethod
    def _game_status(db):
        return GameArchiveMixin._game_status(db)

    def game_status(self):
        with self.connect() as db:
            return self._game_status(db)

    @classmethod
    def require_started(cls, db):
        status = cls._game_status(db)
        if not status['started']:
            raise GameNotStarted()
        if status['status'] != 'running':
            raise GamePaused()

    def require_game_started(self):
        with self.connect() as db:
            self.require_started(db)

    def start_game(self, user, payload):
        return self._start_session(user, payload)

    @staticmethod
    def world_revision(db):
        return int(db.execute("SELECT value FROM metadata WHERE key='world_revision'").fetchone()['value'])

    def config(self):
        with self.connect() as db:
            rows = {r['key']: r['value'] for r in db.execute("SELECT * FROM metadata WHERE key IN ('daily_budget','max_call')")}
            day = self.day()
            spent = db.execute("SELECT COALESCE(SUM(CASE WHEN cost IS NOT NULL THEN cost ELSE reserved END),0) AS n FROM model_calls WHERE day=?", (day,)).fetchone()['n']
            portrait_spent = self.portrait_spent(db, day)
        return {'dailyBudgetCny': int(rows['daily_budget']) / 1000000.0 if 'daily_budget' in rows else None,
                'maxCallCny': int(rows.get('max_call', '500000')) / 1000000.0,
                'spentCny': (spent + portrait_spent) / 1000000.0,
                'textSpentCny': spent / 1000000.0, 'portraitSpentCny': portrait_spent / 1000000.0, 'day': day}

    @staticmethod
    def day():
        return time.strftime('%Y-%m-%d', time.gmtime(time.time() + 8 * 3600))

    def _request(self, db, user, payload, action):
        rid = payload.get('requestId')
        if not isinstance(rid, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{12,100}', rid):
            raise AccountError('请求标识无效。')
        digest = hashlib.sha256(packed(payload).encode('utf-8')).hexdigest()
        old = db.execute('SELECT * FROM requests WHERE user_id=? AND request_id=?', (user['id'], rid)).fetchone()
        if old:
            if old['action'] != action or old['digest'] != digest:
                raise AccountError('请求标识已用于其他内容。', 409)
            return unpack(old['result'])
        return None

    @staticmethod
    def _remember(db, user, payload, action, result):
        db.execute('INSERT INTO requests VALUES (?,?,?,?,?)', (user['id'], payload['requestId'], action,
                   hashlib.sha256(packed(payload).encode('utf-8')).hexdigest(), packed(result)))
        return result

    @staticmethod
    def _audit(db, user, action, detail):
        db.execute('INSERT INTO admin_audit(user_id,action,detail,created_at) VALUES (?,?,?,?)',
                   (user['id'], action, packed(detail), int(time.time() * 1000)))

    @staticmethod
    def retire_claimed_tasks(db, actor_id=None):
        condition = ' AND actor_id=?' if actor_id else ''
        db.execute("""UPDATE tasks SET state='completed',phase='done',message='',error='',lease=NULL,lease_until=NULL
            WHERE kind IN ('reaction','dialogue','npc_contact') AND state NOT IN ('completed','rejected')
            AND actor_id IN (SELECT actor_id FROM players)
            AND NOT EXISTS (SELECT 1 FROM events e WHERE e.task_id=tasks.id)""" + condition,
                   (actor_id,) if actor_id else ())

    @staticmethod
    def actor_public(row):
        generated = (row['portrait_url'] or '').startswith('npc-portrait:')
        version = row['portrait_revision'] if 'portrait_revision' in row.keys() else 0
        return {'id': row['id'], 'characterId': row['character_id'], 'name': row['name'],
                'title': row['profile_title'] if 'profile_title' in row.keys() else '',
                'portraitUrl': PREFIX + '/portraits/' + row['id'] + ('?v=' + str(version) if generated else '') if row['portrait_url'] else None,
                'portraitState': 'ready' if row['portrait_url'] else row['portrait_state'] if 'portrait_state' in row.keys() else '',
                'portraitRevision': version,
                'locationId': row['observed_location_id'], 'status': row['observed_status'], 'revision': row['revision']}

    def sync_profile_actors(self, actor_id=None):
        """Refresh candidates and update only already awakened people."""
        self.characters.active_places()
        seed = {item['id']: item for item in self.seed.get('npcs', [])}
        historical = set(self.seed.get('historicalCharacterIds', []))
        changed = 0
        # Keep archive authority stable through the game update. Every caller
        # enters here before opening a game transaction.
        with self.accounts.connect() as accounts:
            accounts.execute('BEGIN IMMEDIATE')
            custom = {row['id']: dict(row) for row in accounts.execute('SELECT id,name FROM characters WHERE is_custom=1')}
            approved = {}
            for row in accounts.execute('''SELECT c.character_id,p.id,p.revision,p.text,
                    p.photo IS NOT NULL AS has_photo,COALESCE(t.title,'') AS title
                FROM character_canonical_profiles c
                JOIN character_profiles p ON p.id=c.profile_id AND p.character_id=c.character_id AND p.revision=c.revision
                JOIN character_profile_reviews r ON r.profile_id=p.id AND r.revision=p.revision AND r.status='approved'
                JOIN users reviewer ON reviewer.id=r.reviewer_id AND reviewer.username_key='陆白'
                JOIN users finalizer ON finalizer.id=c.reviewer_id AND finalizer.username_key='陆白'
                LEFT JOIN character_profile_titles t ON t.profile_id=p.id'''):
                identity = row['character_id']
                catalogue = self.characters.catalogue.get(identity)
                if (identity in historical or catalogue and catalogue.get('group') == '历史与传说'
                        or not catalogue and identity not in custom or not row['text'].strip()):
                    continue
                approved[identity] = dict(row, name=(catalogue or custom[identity])['name'])
                links = self.characters.profile_places(accounts, row['id'])
                approved[identity]['locationId'] = next(iter(sorted(set(self.characters.default_places(identity)) | {v for v in links if v in self.characters.places})), None)
            self._profile_templates = approved
            with self.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                if not getattr(self, '_profile_runtime_ready', False):
                    if 'profile_title' not in {row['name'] for row in db.execute('PRAGMA table_info(actors)')}:
                        db.execute("ALTER TABLE actors ADD COLUMN profile_title TEXT NOT NULL DEFAULT ''")
                actor_rows = db.execute('SELECT * FROM actors' + (' WHERE id=?' if actor_id else ''), (actor_id,) if actor_id else ()).fetchall()
                by_character = {row['character_id']: row for row in actor_rows if row['character_id']}
                selected = approved.items() if actor_id is None else ((key, value) for key, value in approved.items() if key == actor_id or key in by_character)
                for identity, profile in selected:
                    actor = by_character.get(identity)
                    runtime_id = actor['id'] if actor else identity
                    cache_key = 'canonical-profile:' + runtime_id
                    cached_row = db.execute('SELECT value FROM metadata WHERE key=?', (cache_key,)).fetchone()
                    cached = unpack(cached_row['value'], {}) if cached_row else {}
                    portrait = self._saved_portrait(db, runtime_id, '/api/characters/photos/' + profile['id'] + '?v=' + str(profile['revision']) if profile['has_photo'] else None)
                    if actor is None or not actor['active']:
                        continue
                    else:
                        effective = (profile['name'], profile['text'], portrait, profile['title'], 1)
                        current = (actor['name'], actor['description'], actor['portrait_url'], actor['profile_title'], actor['active'])
                        same_archive = cached.get('profileId') == profile['id'] and cached.get('profileRevision') == profile['revision']
                        if not same_archive or cached.get('title', '') != profile['title']:
                            db.execute('UPDATE actors SET name=?,description=?,portrait_url=?,profile_title=?,active=1 WHERE id=?', effective[:-1] + (runtime_id,))
                            changed += 1
                    snapshot = packed({'profileId': profile['id'], 'profileRevision': profile['revision'], 'title': profile['title']})
                    if cached_row is None or cached_row['value'] != snapshot:
                        db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', (cache_key, snapshot))
                for actor in actor_rows:
                    identity = actor['character_id']
                    if not identity or identity in approved:
                        continue
                    cache_key = 'canonical-profile:' + actor['id']
                    cached = db.execute('SELECT 1 FROM metadata WHERE key=?', (cache_key,)).fetchone()
                    is_custom = identity.startswith('custom-')
                    if not cached and not is_custom:
                        continue
                    base = seed.get(actor['id'], self.characters.catalogue.get(identity, {}))
                    name = base.get('name', custom.get(identity, {}).get('name', actor['name']))
                    description = base.get('description', base.get('hint', ''))
                    active = 0 if is_custom else actor['active']
                    if is_custom and actor['active']:
                        db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', ('profile-paused:' + actor['id'], '1'))
                    effective = (name, description, self._saved_portrait(db, actor['id']), '', active)
                    current = (actor['name'], actor['description'], actor['portrait_url'], actor['profile_title'], actor['active'])
                    if effective != current or cached:
                        db.execute('UPDATE actors SET name=?,description=?,portrait_url=?,profile_title=?,active=? WHERE id=?', effective + (actor['id'],))
                        changed += 1
                    db.execute('DELETE FROM metadata WHERE key=?', (cache_key,))
                    if is_custom:
                        db.execute("""UPDATE tasks SET state='completed',phase='done',message='',error='',lease=NULL,lease_until=NULL
                            WHERE actor_id=? AND kind IN ('reaction','dialogue','npc_contact')
                            AND state NOT IN ('completed','rejected')
                            AND NOT EXISTS (SELECT 1 FROM events e WHERE e.task_id=tasks.id)""", (actor['id'],))
                changed += self._sync_profile_relations(db, approved)
                self._queue_missing_npc_portraits(db)
                if changed:
                    db.execute("UPDATE metadata SET value=CAST(value AS INTEGER)+1 WHERE key='world_revision'")
        self._profile_runtime_ready = True
        return changed

    @contextmanager
    def binding_guard(self, user_id, actor_id):
        """Acquire archive authority before any game write transaction."""
        with ExitStack() as stack:
            profile = None
            if user_id:
                try:
                    profile = stack.enter_context(self.characters.claim_profile(user_id, actor_id))
                except AccountError:
                    raise NeedsDecision('此角色档案尚未定档，请先重新认领合格角色。', 409)
                with self.connect() as db:
                    if not db.execute('SELECT 1 FROM players WHERE user_id=? AND actor_id=?',
                                      (user_id, actor_id)).fetchone():
                        raise NeedsDecision('在玩角色已更新，请刷新后重试。', 409)
            elif actor_id:
                authority = stack.enter_context(self.accounts.connect())
                authority.execute('BEGIN IMMEDIATE')
            yield profile

    def player(self, user, validate=True):
        with self.connect() as db:
            row = db.execute('SELECT a.* FROM actors a JOIN players p ON p.actor_id=a.id WHERE p.user_id=?', (user['id'],)).fetchone()
            if not row:
                return None
            result = self.actor_public(row)
            result.update(locationId=row['location_id'], status=row['status'])
            # Historical ledgers stay in the archive; play has no numeric wallet.
            result['resources'] = []
        if validate:
            try:
                self.characters.resolve_playable(user['id'], result['id'])
            except AccountError:
                return None
        return result

    def join(self, user, payload):
        fields(payload, {'characterId', 'requestId'})
        identity = text_value(payload['characterId'], 100)
        self.require_game_started()
        self.sync_profile_actors()
        with self.characters.claim_profile(user['id'], identity) as profile, self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self.require_started(db)
            old = self._request(db, user, payload, 'join')
            if old is not None:
                return old
            if db.execute('SELECT 1 FROM metadata WHERE key=?', ('actor-disabled:' + identity,)).fetchone():
                raise AccountError('人物已由管理员停用。', 409)
            previous = db.execute('SELECT * FROM players WHERE user_id=?', (user['id'],)).fetchone()
            if previous and previous['actor_id'] != identity:
                try:
                    self.characters.resolve_playable(user['id'], previous['actor_id'])
                except AccountError:
                    pass
                else:
                    raise AccountError('当前账号已经绑定在玩角色。', 409)
            if db.execute('SELECT 1 FROM players WHERE actor_id=? AND user_id!=?', (identity, user['id'])).fetchone():
                raise AccountError('该人物当前无法认领，请选择其他人物。', 409)
            db.execute('INSERT OR IGNORE INTO actors(id,character_id,name,description) VALUES (?,?,?,?)',
                       (identity, identity, profile['name'], profile['text']))
            template = self.people_templates().get(identity, {})
            db.execute('UPDATE actors SET location_id=?,observed_location_id=? WHERE id=? AND location_id IS NULL',
                       (template.get('locationId'), template.get('locationId'), identity))
            portrait = self._saved_portrait(db, identity, profile.get('photoUrl'))
            db.execute('UPDATE actors SET active=1,name=?,description=?,portrait_url=?,portrait_state=? WHERE id=?', (profile['name'], profile['text'], portrait, 'ready' if portrait else '', identity))
            db.execute('DELETE FROM metadata WHERE key=?', ('profile-paused:' + identity,))
            db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', ('awakened:' + identity, packed({'source': {'kind': 'claim', 'id': profile['profileId']}})))
            db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', ('canonical-profile:' + identity,
                       packed({'profileId': profile['profileId'], 'profileRevision': profile['profileRevision']})))
            if previous and previous['actor_id'] != identity:
                db.execute("""UPDATE tasks SET state='completed',phase='done',lease=NULL,lease_until=NULL
                    WHERE actor_id=? AND user_id=? AND state NOT IN ('completed','rejected')
                    AND NOT EXISTS (SELECT 1 FROM events WHERE events.task_id=tasks.id)""", (previous['actor_id'], user['id']))
            db.execute('INSERT OR REPLACE INTO players VALUES (?,?)', (user['id'], identity))
            self._sync_profile_relations(db, getattr(self, '_profile_templates', {}))
            db.execute('INSERT INTO binding_history(user_id,previous_actor_id,actor_id,profile_id,profile_revision,created_at) VALUES (?,?,?,?,?,?)',
                       (user['id'], previous['actor_id'] if previous else None, identity, profile['profileId'], profile['profileRevision'], int(time.time() * 1000)))
            self.retire_claimed_tasks(db, identity)
            self.retire_direct_tasks(db)
            self._reroute_communications(db, identity)
            if previous and previous['actor_id'] != identity:
                self._reroute_communications(db, previous['actor_id'])
            return self._remember(db, user, payload, 'join', {'actorId': identity})

    def secretary(self, user, payload=None):
        if payload is not None:
            fields(payload, {'prompt', 'photo', 'revision', 'requestId'})
            prompt = text_value(payload['prompt'], 12000)
            from characters import portrait_png
            keep_photo = payload['photo'] == 'keep'
            photo = portrait_png(payload['photo']) if payload['photo'] is not None and not keep_photo else None
            with self.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                old = self._request(db, user, payload, 'secretary-profile')
                if old is not None:
                    return old
                row = db.execute('SELECT * FROM secretaries WHERE user_id=?', (user['id'],)).fetchone()
                revision = row['revision'] if row else 0
                if integer(payload['revision']) != revision:
                    raise AccountError('秘书设置已更新，请重新打开后保存。', 409)
                if not keep_photo:
                    if photo:
                        db.execute('INSERT OR REPLACE INTO secretary_photos VALUES (?,?)', (user['id'], sqlite3.Binary(photo)))
                    else:
                        db.execute('DELETE FROM secretary_photos WHERE user_id=?', (user['id'],))
                has_photo = bool(db.execute('SELECT 1 FROM secretary_photos WHERE user_id=?', (user['id'],)).fetchone())
                settings = {'prompt': prompt, 'hasPhoto': has_photo, 'profileVersion': 1,
                            'configured': True, 'confirmedSessionId': self._game_status(db).get('sessionId')}
                db.execute('INSERT OR REPLACE INTO secretaries VALUES (?,?,?)',
                           (user['id'], packed(settings), revision + 1))
                row = db.execute('SELECT * FROM secretaries WHERE user_id=?', (user['id'],)).fetchone()
                self._audit(db, user, 'secretary-profile', {'revision': revision + 1})
                return self._remember(db, user, payload, 'secretary-profile', self._secretary_settings(row))
        with self.connect() as db:
            row = db.execute('SELECT * FROM secretaries WHERE user_id=?', (user['id'],)).fetchone()
        return self._secretary_settings(row)

    def secretary_portrait(self, user):
        with self.connect() as db:
            row = db.execute('SELECT photo FROM secretary_photos WHERE user_id=?', (user['id'],)).fetchone()
        photo = row['photo'] if row else None
        if not photo:
            raise AccountError('照片不存在。', 404)
        return bytes(photo)

    @staticmethod
    def _secretary_settings(row):
        if not row:
            return {'prompt': DEFAULT_SECRETARY_PROMPT, 'revision': 0, 'configured': False,
                    'confirmedSessionId': None, 'portraitUrl': None}
        settings = unpack(row['settings'], {})
        prompt = settings.get('prompt')
        if prompt is None:
            prompt = DEFAULT_SECRETARY_PROMPT + '\n' + '\n'.join(key + '：' + str(value) for key, value in settings.items() if value not in (None, ''))
        return {'prompt': prompt, 'revision': row['revision'], 'configured': settings.get('configured', True),
                'confirmedSessionId': settings.get('confirmedSessionId'),
                'portraitUrl': '/api/game/secretary/portrait?v=' + str(row['revision']) if settings.get('hasPhoto') else None}

    @staticmethod
    def _save_secretary_prompt(db, user_id, prompt, task_id):
        text_value(prompt, 12000)
        if db.execute('SELECT 1 FROM secretary_prompt_history WHERE source_task_id=?', (task_id,)).fetchone():
            return
        previous = db.execute('SELECT * FROM secretaries WHERE user_id=?', (user_id,)).fetchone()
        revision = previous['revision'] + 1 if previous else 1
        settings = unpack(previous['settings'], {}) if previous else {}
        settings.update(prompt=prompt, configured=True)
        db.execute('INSERT OR REPLACE INTO secretaries VALUES (?,?,?)', (user_id, packed(settings), revision))
        db.execute('INSERT INTO secretary_prompt_history VALUES (?,?,?,?,?)', (user_id, revision, prompt, task_id, int(time.time() * 1000)))

    @staticmethod
    def _new_task(db, actor_id, text, kind='command', user_id=None, trigger_key=None, event_id=None, audience=None):
        identity, now = 'task-' + secrets.token_hex(16), int(time.time() * 1000)
        db.execute('''INSERT OR IGNORE INTO tasks(id,user_id,actor_id,text,kind,state,phase,created_at,updated_at,trigger_key,event_id)
                      VALUES (?,?,?,?,?,'queued',?,?,?,?,?)''',
                   (identity, user_id, actor_id, text, kind,
                    'npc' if kind in ('reaction', 'dialogue', 'npc_contact') else 'secretary_receive' if kind == 'incoming' else 'secretary', now, now, trigger_key, event_id))
        row = db.execute('SELECT * FROM tasks WHERE ' + ('trigger_key=?' if trigger_key else 'id=?'), (trigger_key or identity,)).fetchone()
        if user_id and kind == 'command':
            personal = db.execute('SELECT settings FROM secretaries WHERE user_id=?', (user_id,)).fetchone()
            if personal and unpack(personal['settings'], {}).get('profileVersion') == 1:
                db.execute('UPDATE tasks SET work_order_version=1 WHERE id=?', (row['id'],))
                row = db.execute('SELECT * FROM tasks WHERE id=?', (row['id'],)).fetchone()
        if audience:
            db.execute('UPDATE tasks SET audience=? WHERE id=?', (packed(audience), row['id']))
            row = db.execute('SELECT * FROM tasks WHERE id=?', (row['id'],)).fetchone()
        return row

    def command(self, user, payload):
        fields(payload, {'text', 'requestId'})
        content = text_value(payload['text'], 8000)
        self.require_game_started()
        player = self.player(user)
        if not player:
            raise AccountError('请先选择在玩角色。', 409)
        with self.characters.claim_profile(user['id'], player['id']) as profile, self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self.require_started(db)
            old = self._request(db, user, payload, 'command')
            if old is not None:
                return old
            actual = db.execute('SELECT * FROM players WHERE user_id=?', (user['id'],)).fetchone()
            if not actual or actual['actor_id'] != player['id']:
                raise AccountError('在玩角色已更新，请刷新后重试。', 409)
            portrait = self._saved_portrait(db, player['id'], profile.get('photoUrl'))
            db.execute('UPDATE actors SET name=?,description=?,portrait_url=?,portrait_state=? WHERE id=?', (profile['name'], profile['text'], portrait, 'ready' if portrait else '', player['id']))
            db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', ('canonical-profile:' + player['id'],
                       packed({'profileId': profile['profileId'], 'profileRevision': profile['profileRevision']})))
            if db.execute("SELECT COUNT(*) AS n FROM tasks WHERE user_id=? AND kind='command' AND state IN ('queued','running','waiting_budget')", (user['id'],)).fetchone()['n'] >= 10:
                raise AccountError('待处理指令较多，请等候。', 429)
            task = self._new_task(db, player['id'], content, user_id=user['id'])
            self._message(db, player['id'], 'player', content, [player['id']], task['id'], 'secretary', user['id'])
            return self._remember(db, user, payload, 'command', {'task': self.task_public(task)})

    @staticmethod
    def _message(db, actor, role, text, audience, task_id, channel='legacy', user_id=None, step_key=''):
        db.execute('INSERT OR IGNORE INTO messages(actor_id,role,text,audience,task_id,created_at,channel,user_id,step_key) VALUES (?,?,?,?,?,?,?,?,?)',
                   (actor, role, text, packed(audience), task_id, int(time.time() * 1000), channel, user_id, step_key))

    def _route_communication(self, db, communication):
        if self._game_status(db)['status'] != 'running':
            return
        if communication['state'] == 'delivered':
            return
        target = communication['recipient_actor_id']
        player = db.execute('SELECT user_id FROM players WHERE actor_id=?', (target,)).fetchone()
        kind, user_id = ('incoming', player['user_id']) if player else ('npc_contact', None)
        delivery_key = 'communication:' + communication['id'] + ':' + (user_id if player else 'world')
        task = self._new_task(db, target, '转达收到的人物来信。' if player else '根据自己的知情和意愿回应来信。',
                              kind, user_id, delivery_key)
        same_delivery = communication['delivery_task_id'] == task['id']
        if same_delivery and task['state'] in ('completed', 'rejected', 'failed'):
            db.execute("UPDATE communications SET state='failed' WHERE id=? AND state!='delivered'", (communication['id'],))
            return
        db.execute("""UPDATE tasks SET communication_id=?,state=CASE WHEN state IN ('completed','rejected') THEN 'queued' ELSE state END,
                      generation=generation+CASE WHEN state IN ('completed','rejected') THEN 1 ELSE 0 END,
                      phase=CASE WHEN state IN ('completed','rejected') THEN ? ELSE phase END WHERE id=?""",
                   (communication['id'], 'secretary_receive' if player else 'npc', task['id']))
        db.execute("UPDATE communications SET delivery_task_id=?,state='queued' WHERE id=?", (task['id'], communication['id']))

    def _reroute_communications(self, db, actor_id):
        for communication in db.execute("SELECT * FROM communications WHERE recipient_actor_id=? AND state!='delivered'", (actor_id,)).fetchall():
            self._route_communication(db, communication)

    def _communicate(self, db, sender, recipient, content, source_task_id, dedupe_key, reply_depth=0):
        self.require_started(db)
        text_value(content, 8000)
        if sender == recipient or not self.knows_actor(db, sender, recipient):
            raise AccountError('收信人物不存在或尚未知晓。', 404)
        source_task = db.execute('SELECT * FROM tasks WHERE id=?', (source_task_id,)).fetchone()
        population_sources = self._contact_population(db, source_task, recipient) if source_task else {}
        self.known_contact_actor(db, sender, recipient, awaken=True)
        identity = 'communication-' + hashlib.sha256(dedupe_key.encode('utf-8')).hexdigest()[:32]
        db.execute("INSERT OR IGNORE INTO communications(id,sender_actor_id,recipient_actor_id,text,dedupe_key,source_task_id,state,created_at,reply_depth) VALUES (?,?,?,?,?,?,'pending',?,?)",
                   (identity, sender, recipient, content, dedupe_key, source_task_id, int(time.time() * 1000), reply_depth))
        row = db.execute('SELECT * FROM communications WHERE id=?', (identity,)).fetchone()
        collective_roots = [root for root in population_sources.values() if root['collective']]
        if collective_roots:
            db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)',
                       ('npc-source:population-communication:' + identity, packed(collective_roots)))
        self._acquaint(db, sender, recipient, 'communication', identity, content)
        self._route_communication(db, row)
        return identity

    @staticmethod
    def task_public(row, admin=False):
        if row['kind'] == 'dialogue' and not admin:
            return {'id': row['id'], 'actorId': row['actor_id'], 'text': row['text'], 'kind': 'dialogue',
                    'state': 'completed', 'phase': 'done', 'message': '', 'error': '',
                    'createdAt': row['created_at'], 'updatedAt': row['created_at']}
        result = {'id': row['id'], 'actorId': row['actor_id'], 'text': row['text'], 'kind': row['kind'],
                  'playerTask': False,
                  'state': row['state'], 'phase': row['phase'], 'message': row['message'], 'error': row['error'],
                  'createdAt': row['created_at'], 'updatedAt': row['updated_at'], 'eventId': row['event_id']}
        proposal = unpack(row['proposal'])
        result['hasAction'] = bool(proposal or ('request_draft' in row.keys() and row['request_draft']) or row['event_id'] or row['kind'] == 'plan_check')
        if result['hasAction']:
            title = ((proposal.get('intent') or {}).get('goal') or proposal.get('summary', '')) if admin and proposal else row['text']
            title = ' '.join(title.split())
            result['taskTitle'] = title if len(title) <= 120 else title[:119] + '…'
        resolution = unpack(row['resolution']) if 'resolution' in row.keys() else None
        if resolution and (row['event_id'] or admin):
            result['resolution'] = {key: resolution[key] for key in ('outcome', 'summary', 'durationMinutes', 'costs')}
        if 'available_tick' in row.keys() and row['available_tick']:
            result['availableTick'] = row['available_tick']
        if 'consultation' in row.keys() and row['consultation'] and row['phase'] == 'npc_consult':
            result['progressMessage'] = '正在与' + unpack(row['consultation'])['target']['name'] + '商量'
        if 'brief_published' in row.keys() and row['brief_published']:
            result['briefPublished'] = True
        if row['state'] == 'awaiting_player' or admin:
            result['proposal'] = unpack(row['proposal'])
        if not admin and row['state'] == 'awaiting_admin':
            result['error'] = '等待管理员确认。'
        elif not admin and row['state'] == 'rejected':
            feedback = unpack(row['review_feedback']) if 'review_feedback' in row.keys() else None
            result['error'] = GameWorkflowMixin.feedback_text(feedback) if feedback else '当前做法未能完成，请补充目标或改用其他办法。'
        elif not admin and row['error']:
            # A director's private reasoning also persists while an action is
            # repaired in the secretary phase. It is never a player diagnosis.
            review_error = row['phase'] in ('action_review', 'news_write', 'news_review', 'director_planning', 'execute')
            review_error = review_error or any(row[key] for key in ('repair_count', 'review_retries') if key in row.keys())
            review_error = review_error or row['error'].startswith((
                '原目标保持不变；根据裁定修订可行手段：', '请按完整合同修正本次答复：',
                '请总导演依据当前事实重新裁定可行结果', '本事项由总导演裁定。'))
            if review_error:
                result['error'] = {'failed': '处理失败，可重试。', 'waiting_budget': '等待可用模型预算。'}.get(row['state'], '')
        return result

    def tasks(self, user, decisions=False):
        owner = self.is_owner(user)
        if decisions and not owner:
            raise AccountError('需要管理员权限。', 403)
        player = self.player(user) if not decisions else None
        if not decisions and not player:
            return []
        with self.binding_guard(user['id'] if player else None, player['id'] if player else None), self.connect() as db:
            if decisions:
                rows = db.execute("""SELECT * FROM tasks WHERE state='awaiting_admin' OR
                    (state='failed' AND (kind IN ('incoming','npc_contact','reaction','dialogue','direct_dialogue') OR
                    EXISTS (SELECT 1 FROM model_calls c WHERE c.task_id=tasks.id AND c.state IN ('unknown','reserved'))))
                    ORDER BY created_at LIMIT 100""").fetchall()
            else:
                return self.player_tasks(db, user['id'], player['id'])
            return [self.task_public(row, owner if decisions else False) for row in rows]

    def news(self, user, after=0):
        owner, player = self.is_owner(user), self.player(user)
        actor_id = player['id'] if player else None
        result = []
        with self.binding_guard(user['id'] if player else None, actor_id), self.connect() as db:
            # Scan only authorized rows; cursors do not expose private titles or text.
            cursor, number = integer(after), 0
            for row in db.execute('SELECT * FROM news ORDER BY seq'):
                if row['visibility'] == 'public' or owner or actor_id in unpack(row['participants'], []):
                    number += 1
                    if row['seq'] <= cursor:
                        continue
                    result.append({'id': row['seq'], 'number': number, 'eventId': row['event_id'], 'title': row['title'], 'body': row['body'],
                                   'visibility': row['visibility'], 'createdAt': row['created_at']})
                    if len(result) >= 100:
                        break
        return result

    def portrait(self, user, actor_id):
        self.sync_profile_actors()
        player, owner = self.player(user), self.is_owner(user)
        with self.binding_guard(user['id'] if player else None, player['id'] if player else None):
            return self._portrait(actor_id, player, owner)

    def _portrait(self, actor_id, player, owner):
        with self.connect() as db:
            actor = db.execute('SELECT * FROM actors WHERE id=? AND active=1', (actor_id,)).fetchone()
            if player and self.knows_actor(db, player['id'], actor_id):
                actor = self.known_contact_actor(db, player['id'], actor_id)
        with self.connect() as db:
            visible = owner or player and (self.knows_actor(db, player['id'], actor_id) or self._hall_candidate(db, actor_id))
        if not actor or not visible:
            raise AccountError('画像不存在。', 404)
        if (actor['portrait_url'] or '').startswith('npc-portrait:'):
            with self.connect() as db:
                generated = db.execute("SELECT photo,sha256 FROM npc_portrait_jobs WHERE actor_id=? AND state='ready'", (actor_id,)).fetchone()
            if not generated or not generated['photo'] or actor['portrait_url'] != 'npc-portrait:' + generated['sha256']:
                raise AccountError('画像不存在。', 404)
            return bytes(generated['photo'])
        match = re.fullmatch(r'/api/characters/photos/([a-f0-9]{32})(?:\?v=\d+)?', actor['portrait_url'] or '')
        if not match:
            raise AccountError('画像不存在。', 404)
        with self.accounts.connect() as db:
            row = db.execute('SELECT photo FROM character_profiles WHERE id=? AND character_id=?', (match.group(1), actor['character_id'])).fetchone()
        if not row or not row['photo']:
            raise AccountError('画像不存在。', 404)
        return bytes(row['photo'])

    def bootstrap(self, user):
        self.sync_profile_actors()
        owner, player = self.is_owner(user), self.player(user, False)
        needs_claim = False
        if player:
            try:
                self.characters.resolve_playable(user['id'], player['id'])
            except AccountError:
                needs_claim, player = True, None
        candidates = self.characters.playable_characters(user['id'])
        with self.binding_guard(user['id'] if player else None, player['id'] if player else None), self.connect() as db:
            actors = [self.actor_public(row) for row in (self.known_contact_actors(db, player['id']) if player else [])]
            joinable = [{'id': item['id'], 'characterId': item['id'], 'name': item['name'], 'portraitUrl': item.get('portraitUrl'), 'selectable': True}
                        for item in candidates]
            revision = self.world_revision(db)
            game_status = self._game_status(db)
            messages = []
            if player:
                rows = db.execute("SELECT * FROM messages WHERE user_id=? AND actor_id=? AND channel='secretary' ORDER BY id DESC LIMIT 100",
                                  (user['id'], player['id'])).fetchall()
                for row in reversed(rows):
                    messages.append({'id': row['id'], 'actorId': row['actor_id'], 'role': 'secretary' if row['role'] == 'secretary' else 'player', 'text': row['text'],
                                     'createdAt': row['created_at']})
            activity = [self.task_public(row) for row in db.execute("""SELECT * FROM tasks
                WHERE user_id=? AND actor_id=? AND kind IN ('command','plan_check','report','incoming')
                AND state IN ('queued','running','waiting_budget') ORDER BY created_at DESC LIMIT 3""",
                (user['id'], player['id']))] if player else []
        return {'game': game_status, 'mapScene':self.map_scene(user), 'player': player, 'secretary': self.secretary(user), 'characters': actors, 'joinableCharacters': joinable,
                'locations': [{'id': item['id'], 'name': item['name']} for item in self.characters.active_places().values()], 'news': self.news(user),
                'tasks': self.tasks(user) if player else [], 'messages': messages[-100:], 'secretaryActivity': activity, 'isAdmin': owner, 'needsClaim': needs_claim,
                'config': self.config() if owner else {'enabled': self.config()['dailyBudgetCny'] is not None}, 'worldRevision': revision,
                'directUnreadCount': self.contacts(user)['unreadCount'] if player else 0}

    def configure(self, user, payload):
        self.require_owner(user)
        fields(payload, {'dailyBudgetCny', 'maxCallCny', 'requestId'})
        daily, per_call = money(payload['dailyBudgetCny']), money(payload['maxCallCny'], True)
        if per_call > daily and daily != 0:
            raise AccountError('单次上限不可高于每日上限。')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old = self._request(db, user, payload, 'config')
            if old is not None:
                return old
            for key, value in (('daily_budget', daily), ('max_call', per_call)):
                db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', (key, str(value)))
            self._audit(db, user, 'config', {'dailyBudgetCny': daily / 1000000.0, 'maxCallCny': per_call / 1000000.0})
            return self._remember(db, user, payload, 'config', {'ok': True})

    def register_resource(self, user, payload):
        self.require_owner(user)
        raise AccountError('游戏资源按人物、机构与事件事实裁定，无需登记数值余额。', 410)

    def decide(self, user, payload, admin=False, retry=False):
        if admin:
            self.require_owner(user)
        else:
            self.require_game_started()
        if not isinstance(payload, dict):
            raise AccountError('请求格式无效。')
        with self.connect() as db:
            row = db.execute('SELECT * FROM tasks WHERE id=?', (payload.get('taskId'),)).fetchone()
            committed = row and db.execute('SELECT 1 FROM events WHERE task_id=?', (row['id'],)).fetchone()
        if not row or not admin and row['user_id'] != user['id']:
            raise AccountError('任务不存在。', 404)
        guarded = row['user_id'] and row['kind'] in ('command', 'plan_check', 'incoming') and not committed
        with self.binding_guard(row['user_id'] if guarded else None, row['actor_id']):
            return self._decide(user, payload, admin, retry)

    def _decide(self, user, payload, admin=False, retry=False):
        allowed = {'taskId', 'requestId'} | (set() if retry else {'approved'}) | ({'reason'} if admin else set())
        fields(payload, allowed)
        if admin:
            self.require_owner(user)
            text_value(payload['reason'], 2000)
        if not retry and type(payload['approved']) is not bool:
            raise AccountError('审批结果格式无效。')
        action = 'admin-decision' if admin else 'retry' if retry else 'approve'
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if not admin:
                self.require_started(db)
            old = self._request(db, user, payload, action)
            if old is not None:
                cached_task = db.execute('SELECT * FROM tasks WHERE id=?', (payload['taskId'],)).fetchone()
                if not admin and cached_task and cached_task['kind'] == 'dialogue':
                    raise AccountError('任务不存在。', 404)
                return old
            row = db.execute('SELECT * FROM tasks WHERE id=?', (payload['taskId'],)).fetchone()
            if not row or not admin and row['user_id'] != user['id']:
                raise AccountError('任务不存在。', 404)
            if row['kind'] != 'admin':
                self.require_started(db)
            if row['user_id'] and row['kind'] in ('command', 'plan_check', 'incoming') and not db.execute(
                    'SELECT 1 FROM events WHERE task_id=?', (row['id'],)).fetchone() and not db.execute(
                    'SELECT 1 FROM players WHERE user_id=? AND actor_id=?', (row['user_id'], row['actor_id'])).fetchone():
                raise AccountError('在玩角色已更新。', 409)
            if not admin and (row['kind'] not in ('command', 'plan_check') or not db.execute(
                    'SELECT 1 FROM players WHERE user_id=? AND actor_id=?', (user['id'], row['actor_id'])).fetchone()):
                raise AccountError('任务不存在。', 404)
            expected = 'failed' if retry else 'awaiting_admin' if admin else 'awaiting_player'
            recoverable_failure = admin and row['state'] == 'failed' and (row['kind'] in ('incoming', 'npc_contact', 'reaction', 'dialogue', 'direct_dialogue') or db.execute(
                "SELECT 1 FROM model_calls WHERE task_id=? AND state IN ('unknown','reserved')", (row['id'],)).fetchone())
            if row['state'] != expected and not recoverable_failure:
                raise AccountError('任务状态已更新。', 409)
            approved = retry or payload['approved']
            phase = row['phase']
            if phase == 'awaiting_plan':
                phase = 'action_review'
            proposal = unpack(row['proposal'])
            call_id = row['id'] + ':' + row['phase'] + ':' + str(row['generation'])
            previous_call = db.execute('SELECT * FROM model_calls WHERE id=?', (call_id,)).fetchone()
            missing_result = previous_call is not None and previous_call['output'] is None
            if approved and admin:
                pending = db.execute("SELECT id,reserved FROM model_calls WHERE task_id=? AND state IN ('reserved','unknown')", (row['id'],)).fetchall()
                if pending:
                    for call in pending:
                        conservative_usage = {'costCny': call['reserved'] / 1000000.0, 'estimated': True,
                                              'basis': 'reserved_upper_bound_actual_usage_unknown'}
                        db.execute("UPDATE model_calls SET state='estimated',cost=reserved,usage=? WHERE id=? AND state IN ('reserved','unknown')",
                                   (packed(conservative_usage), call['id']))
                    self._audit(db, user, 'settle-unknown-usage', {'taskId': row['id'], 'calls': [call['id'] for call in pending],
                                                               'conservativeCny': sum(call['reserved'] for call in pending) / 1000000.0})
            # Lost model results must be regenerated, including director and news-review calls.
            # An explicit human approval of an existing reviewed proposal may proceed directly.
            reviewed_revision = row['reviewed_revision']
            if approved and admin and not missing_result and proposal and phase in ('action_review', 'execute') and ('intent' not in proposal or row['resolution']):
                # An administrator confirms the latest world version explicitly; balances still validate.
                reviewed_revision = self.world_revision(db)
                phase = 'execute'
            elif approved and admin and not missing_result and phase == 'news_review':
                event = db.execute('SELECT * FROM events WHERE id=?', (row['event_id'],)).fetchone()
                try:
                    self.validate_news(unpack(row['draft']), event)
                    phase = 'publish'
                except AccountError:
                    phase = 'news_write'
            generation = row['generation'] + (1 if approved and (retry or admin and phase not in ('execute', 'publish')) else 0)
            committed = db.execute('SELECT id FROM events WHERE task_id=?', (row['id'],)).fetchone()
            if approved and committed and phase not in ('news_write', 'news_review', 'publish'):
                phase = 'news_write'
            db.execute('UPDATE tasks SET state=?,phase=?,proposal=?,admin_approved=?,error=?,updated_at=?,generation=?,event_id=?,reviewed_revision=? WHERE id=?',
                       ('queued' if approved else 'rejected', phase, packed(proposal) if proposal else None,
                        1 if approved and admin else row['admin_approved'], '' if approved else payload.get('reason', ''),
                        int(time.time() * 1000), generation, committed['id'] if committed else row['event_id'], reviewed_revision, row['id']))
            if admin:
                self._audit(db, user, action, payload)
            return self._remember(db, user, payload, action, {'task': self.task_public(db.execute('SELECT * FROM tasks WHERE id=?', (row['id'],)).fetchone(), admin)})

    def non_person_target_ids(self, db=None, actor_id=None, director=False):
        identities = set(self.characters.places)
        identities.update(item['id'] for item in self.seed.get('factions', []) if isinstance(item.get('id'), str))
        if db is not None:
            for row in db.execute('SELECT * FROM game_institutions WHERE session_id=?', (self._progression_session(db),)):
                if director or row['visibility'] == 'public' or row['actor_id'] == actor_id or actor_id in unpack(row['representatives'], []):
                    identities.add(row['id'])
        return identities

    def normalize_related_entities(self, db, proposal, actor_id):
        """Keep known organizations and places as targets, without inventing people."""
        intent = proposal.get('intent')
        if not intent:
            return proposal
        entities = self.non_person_target_ids(db, actor_id)
        misplaced = [identity for identity in proposal['relatedActorIds'] if identity in entities and
                     not db.execute('SELECT 1 FROM actors WHERE id=? AND active=1', (identity,)).fetchone()]
        if not misplaced:
            return proposal
        targets = list(intent['targetIds'])
        for identity in misplaced:
            if identity not in targets:
                targets.append(identity)
        if len(targets) > 12:
            raise AccountError('行动涉及对象过多，请按同一原目标分步办理。')
        return dict(proposal, relatedActorIds=[identity for identity in proposal['relatedActorIds'] if identity not in misplaced],
                    intent=dict(intent, targetIds=targets))

    def validate_proposal(self, proposal, actor_id, db=None):
        fields(proposal, PROPOSAL_KEYS | ({'intent'} if isinstance(proposal, dict) and 'intent' in proposal else set()))
        if 'intent' in proposal:
            intent = proposal['intent']
            fields(intent, {'goal', 'method', 'targetIds', 'constraints'} | ({'conversation'} if isinstance(intent, dict) and 'conversation' in intent else set()))
            for key in ('goal', 'method'):
                text_value(intent[key], contract_limit('text', 4000))
            for key, limit in (('targetIds', 12), ('constraints', 8)):
                if not isinstance(intent[key], list) or len(intent[key]) > limit:
                    raise AccountError('行动意图范围无效。')
                for item in intent[key]:
                    text_value(item, 4000 if key == 'constraints' else 100)
            if 'conversation' in intent:
                conversation = fields(intent['conversation'], {'targetId', 'message'})
                text_value(conversation['targetId'], 100)
                text_value(conversation['message'], 2000)
                if conversation['targetId'] not in intent['targetIds']:
                    raise AccountError('接洽对象必须属于本次委托目标。')
        text_value(proposal['summary'], 4000)
        if proposal['visibility'] not in ('public', 'private') or type(proposal['requiresAdmin']) is not bool:
            raise AccountError('提案可见性或审核标记无效。')
        integer(proposal['expectedRevision'])
        for key in ('participants', 'relatedActorIds'):
            value = proposal[key]
            if not isinstance(value, list) or len(value) > 30 or len(set(value)) != len(value) or any(not isinstance(v, str) for v in value):
                raise AccountError('提案人物范围无效。')
        if actor_id not in proposal['participants']:
            raise AccountError('提案缺少行动人物。')
        mutations = proposal['mutations']
        if not isinstance(mutations, list) or len(mutations) > contract_limit('maxMutations', 30):
            raise AccountError('提案操作数量无效。')
        schemas = {kind: set(spec['required']) for kind, spec in world_contract()['mutations'].items()}
        if sum(1 for item in mutations if isinstance(item, dict) and item.get('type') in ('npc_create', 'npc_awaken')) > 2:
            raise AccountError('同一行动创建与唤起合计最多两位人物。')
        for mutation in mutations:
            if isinstance(mutation, dict) and self.validate_progression_mutation(None, {'actor_id': actor_id}, mutation):
                continue
            if not isinstance(mutation, dict) or mutation.get('type') not in schemas:
                raise AccountError('提案包含未知操作。')
            fields(mutation, schemas[mutation['type']])
            if mutation['type'] == 'publication':
                if mutation['actorId'] != actor_id or proposal['visibility'] != 'public':
                    raise AccountError('公开发表必须以本人身份提交公开事件。')
                if mutation['kind'] not in ('advertisement', 'announcement'):
                    raise AccountError('公开发表的稿型无效。')
                text_value(mutation['outlet'], 160)
                text_value(mutation['title'], 200, empty=True)
                text_value(mutation['body'], 4000)
                self.validate_direct_prose(mutation['body'])
                continue
            if mutation['type'] == 'message_send':
                text_value(mutation['actorId'], 100)
                text_value(mutation['targetActorId'], 100)
                text_value(mutation['text'], 4000)
                self.validate_direct_prose(mutation['text'])
                if mutation['actorId'] != actor_id or mutation['targetActorId'] == actor_id:
                    raise AccountError('发送人物或收信人物无效。')
            if mutation['type'] == 'npc_awaken':
                text_value(mutation['characterId'], 100)
                text_value(mutation['reason'], 2000)
                fields(mutation['source'], {'kind', 'id'})
                if mutation['source']['kind'] not in ('player_request', 'event', 'profile'):
                    raise AccountError('人物唤起来源无效。')
                text_value(mutation['source']['id'], 100)
                continue
            if mutation['type'] == 'npc_create':
                text_value(mutation['name'], 64)
                text_value(mutation['description'], 3000)
                text_value(mutation['locationId'], 100)
                fields(mutation['source'], {'kind', 'id'})
                if mutation['source']['kind'] not in ('player_request', 'event'):
                    raise AccountError('新人物来源无效。')
                text_value(mutation['source']['id'], 100)
                if type(mutation['requiresAdmin']) is not bool or not isinstance(mutation['relatedActorIds'], list) or len(mutation['relatedActorIds']) > 20 or any(not isinstance(v, str) for v in mutation['relatedActorIds']):
                    raise AccountError('新人物关系或审核标记无效。')
                continue
            for key, value in mutation.items():
                if key.startswith('expected'):
                    integer(value)
                elif key == 'amount':
                    money(value, True)
                else:
                    text_value(value, contract_limit('text', 4000) if key == 'text' else contract_limit('status', 160) if key == 'status' else 160)
            if mutation['type'] == 'plan' and mutation['trigger'] not in ('event', 'manual'):
                raise AccountError('计划触发条件无效。')
        if sum(len(item['outlet']) + len(item['body']) + 2 for item in mutations if item['type'] == 'publication') > contract_limit('maxPublicationChars', 10000):
            raise AccountError('多份公开稿件请分为独立发表事件，继续归入同一原目标。')
        outgoing = [mutation for mutation in mutations if mutation['type'] == 'message_send']
        if outgoing:
            recipients = [mutation['targetActorId'] for mutation in outgoing]
            if len(recipients) > 3 or len(set(recipients)) != len(recipients):
                raise AccountError('同一行动最多向三位不同人物发送消息。')
            if proposal['visibility'] != 'private' or set(proposal['participants']) != {actor_id, *recipients}:
                raise AccountError('人物消息只对发信人与收信人可见。')
        if db:
            awakening = {mutation['characterId'] for mutation in mutations if mutation['type'] == 'npc_awaken'}
            for identity in set(proposal['participants'] + proposal['relatedActorIds']):
                if not db.execute('SELECT 1 FROM actors WHERE id=? AND active=1', (identity,)).fetchone():
                    if identity in awakening and identity in self.people_templates():
                        continue
                    if identity in {mutation['targetActorId'] for mutation in outgoing} and self.known_contact_actor(db, actor_id, identity):
                        if any(mutation['type'] != 'message_send' and identity in
                               [mutation.get(key) for key in ('actorId', 'fromActorId', 'toActorId', 'targetActorId', 'characterId')]
                               for mutation in mutations):
                            raise NeedsDecision('尚未唤起的人物只能先接收消息。')
                        continue
                    field = 'participants' if identity in proposal['participants'] else 'relatedActorIds'
                    raise NeedsDecision('提案涉及尚未登记的人物。' + field + ': ' + identity[:100] +
                        '。机构或地点使用intent.targetIds；具体人物须先按实际来源唤起或生成，不能把机构当作人物。')
        return proposal

    def bind_proposal_snapshot(self, task, proposal):
        """The engine owns the proposal's global snapshot metadata.

        Actor/resource expected revisions remain exactly as submitted. The raw
        provider output and trace are retained unchanged in model_calls.
        """
        identity = task['id'] + ':' + task['phase'] + ':' + str(task['generation'])
        with self.connect() as db:
            call = db.execute("SELECT world_revision FROM model_calls WHERE id=? AND state='settled'", (identity,)).fetchone()
        if call is None or type(call['world_revision']) is not int:
            raise AccountError('行动缺少本次已核定的事实快照。')
        bound = dict(proposal)
        bound['expectedRevision'] = call['world_revision']
        return bound

    def validate_resolution(self, resolution, proposal, actor_id, db=None):
        fields(resolution, {'outcome', 'summary', 'durationMinutes', 'costs', 'basisEventIds', 'mutations'})
        if resolution['outcome'] not in ('success', 'partial', 'failure'):
            raise AccountError('行动裁定结果无效。')
        text_value(resolution['summary'], 4000)
        self.validate_narration(resolution['summary'], proposal)
        if type(resolution['durationMinutes']) is not int or not 0 <= resolution['durationMinutes'] <= 525600:
            raise AccountError('行动耗时无效。')
        if not isinstance(resolution['basisEventIds'], list) or len(resolution['basisEventIds']) > 12:
            raise AccountError('行动依据无效。')
        if not isinstance(resolution['costs'], list) or len(resolution['costs']) > 30:
            raise AccountError('行动消耗无效。')
        for identity in resolution['basisEventIds']:
            text_value(identity, 100)
            if db is not None and not self.event_known(db, identity, actor_id):
                raise NeedsDecision('行动裁定引用了人物不可知的依据。')
        for cost in resolution['costs']:
            fields(cost, {'actorId', 'resource', 'amount', 'expectedRevision'})
            text_value(cost['actorId'], 100); text_value(cost['resource'], 64)
            money(cost['amount'], True); integer(cost['expectedRevision'])
        # Publication is public by definition, even when commissioned in
        # private. Only the adjudicated result becomes the committed event;
        # the original goal and preparations keep their private scope.
        published = any(isinstance(item, dict) and item.get('type') == 'publication' for item in resolution['mutations']) if isinstance(resolution['mutations'], list) else False
        effective = {**proposal, 'summary': resolution['summary'], 'mutations': resolution['mutations'],
                     'visibility': 'public' if published else proposal['visibility']}
        allowed_targets = set(proposal['participants'] + proposal['relatedActorIds'] + proposal.get('intent', {}).get('targetIds', [])) | {actor_id}
        for effect in resolution['mutations']:
            for key in ('actorId', 'fromActorId', 'toActorId', 'targetActorId'):
                if key in effect and effect[key] not in allowed_targets:
                    raise NeedsDecision('裁定不能扩大原行动涉及的人物范围。')
        effective.pop('intent', None)
        self.validate_proposal(effective, actor_id, db)
        return effective

    @staticmethod
    def review_dependencies(context, proposal, resolution=None):
        """Record the review's read set, never a newer post-model snapshot."""
        archive = context.get('readArchive') or getattr(context, 'read_archive', {}) or {}
        actors = {row['id']: row.get('revision', 0)
                  for row in archive.get('characters', []) + context.get('characters', []) if row.get('id')}
        actors.update(archive.get('preflight', {}).get('actorRevisions', {}))
        if context.get('actor', {}).get('id'):
            actors[context['actor']['id']] = context['actor'].get('revision', 0)
        candidates = {row['id'] for row in context.get('npcCandidates', []) if row.get('id')}
        identities = (set(proposal['participants']) | set(proposal.get('relatedActorIds', []))
                      | {context.get('actor', {}).get('id')})
        # Intent targets also contain places and institutions. Only identities
        # present in the review's person snapshot are actor dependencies.
        identities.update(proposal.get('intent', {}).get('targetIds', []))
        effects = proposal['mutations'] + (resolution or {}).get('mutations', [])
        for effect in effects:
            identities.update(effect.get(key) for key in ('actorId', 'fromActorId', 'toActorId', 'targetActorId'))
            if effect.get('type') == 'npc_awaken':
                identities.add(effect.get('characterId'))
            for key in ('relatedActorIds', 'participantActorIds', 'counterpartyActorIds', 'representativeActorIds'):
                identities.update(effect.get(key, []))
            for item in effect.get('conditions', []) + effect.get('resourceClaims', []):
                identities.add(item.get('actorId'))
        # A displayed candidate can legitimately be absent from runtime actors.
        # Unseen IDs are not evidence of absence and must not become null locks.
        return {'actors': {identity: actors.get(identity) for identity in sorted(identities & (actors.keys() | candidates))},
                'resources': []}

    @staticmethod
    def verify_dependencies(db, dependency):
        for identity, expected in dependency.get('actors', {}).items():
            row = db.execute('SELECT revision FROM actors WHERE id=? AND active=1', (identity,)).fetchone()
            if (row['revision'] if row else None) != expected:
                raise ReviewAgain('相关人物状态已变化，请重新裁定。', 409)

    def apply_resource_batch(self, db, task, mutations, costs):
        """Retain old event syntax without maintaining numerical game balances."""
        for mutation in mutations:
            if mutation['type'] != 'resource_transfer':
                continue
            if mutation['fromActorId'] == mutation['toActorId']:
                raise AccountError('资源不能转给同一人物。')

    @staticmethod
    def event_public(row):
        effects = []
        for mutation in unpack(row['mutations'], []):
            kind = mutation['type']
            if kind == 'resource_transfer':
                effects.append({key: mutation[key] for key in ('type', 'fromActorId', 'toActorId', 'resource', 'amount')})
            elif kind in ('status', 'location'):
                keys = ('type', 'actorId', 'status') if kind == 'status' else ('type', 'actorId', 'locationId')
                effects.append({key: mutation[key] for key in keys})
            elif kind == 'npc_create':
                effects.append({key: mutation[key] for key in ('type', 'name', 'locationId')})
            elif kind == 'npc_awaken':
                effects.append({'type': kind, 'characterId': mutation['characterId']})
            elif kind == 'acquaintance':
                effects.append({'type': kind, 'actorId': mutation['actorId'], 'targetActorId': mutation['targetActorId']})
            elif kind == 'publication':
                effects.append(dict(mutation))
            else:
                # Knowledge, private memories and plan instructions never enter reporting material.
                effects.append({'type': kind, 'actorId': mutation['actorId']})
        resolution = unpack(row['resolution']) if 'resolution' in row.keys() else None
        if resolution:
            effects.extend({'type': 'resource_consumption', **{key: cost[key] for key in ('actorId', 'resource', 'amount')}} for cost in resolution['costs'])
        result = {'id': row['id'], 'sequence': row['seq'], 'actorId': row['actor_id'], 'summary': row['summary'],
                'visibility': row['visibility'], 'participants': unpack(row['participants']), 'relatedActorIds': unpack(row['related']),
                'worldRevision': row['world_revision'], 'confirmedEffects': effects}
        if resolution:
            result['resolution'] = {key: resolution[key] for key in ('outcome', 'summary', 'durationMinutes')}
        result['newsRequired'] = bool(row['publish_news'] and (row['visibility'] == 'public' or observation(row)))
        return result

    @staticmethod
    def event_known(db, event_id, actor_id):
        event = db.execute('SELECT * FROM events WHERE id=?', (event_id,)).fetchone()
        return visible_event(event,actor_id)

    def execute(self, task_id, lease):
        with self.connect() as db:
            task = db.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()
            committed = db.execute('SELECT 1 FROM events WHERE task_id=?', (task_id,)).fetchone()
        guarded = task and task['user_id'] and task['kind'] in ('command', 'plan_check') and not committed
        with self.binding_guard(task['user_id'] if guarded else None, task['actor_id'] if task else None):
            return self._execute(task_id, lease)

    def _execute(self, task_id, lease, connection=None):
        self.characters.active_places()
        with (provided_connection(connection) if connection is not None else self.connect()) as db:
            if connection is None:
                db.execute('BEGIN IMMEDIATE')
            self.require_started(db)
            task = db.execute('SELECT * FROM tasks WHERE id=? AND lease=? AND state=\'running\'', (task_id, lease)).fetchone()
            if not task:
                raise AccountError('任务执行权已更新。', 409)
            if task['available_tick'] > db.execute('SELECT tick_ms FROM game_clock WHERE singleton=1').fetchone()[0]:
                raise AccountError('行动尚未到达结算时间。', 409)
            if task['kind'] == 'direct_dialogue':
                raise AccountError('人物直接对话不能执行行动。', 403)
            old = db.execute('SELECT * FROM events WHERE task_id=?', (task_id,)).fetchone()
            if old:
                delivered = self.deliver_committed_publication(db, old)
                if not delivered:self.deliver_public_brief(db,old)
                db.execute("UPDATE tasks SET event_id=?,phase=?,state=?,lease=NULL,lease_until=NULL WHERE id=?",
                           (old['id'], 'news_write' if old['publish_news'] and not delivered else 'done',
                            'queued' if old['publish_news'] and not delivered else 'completed', task_id))
                return self.event_public(old)
            if task['kind'] in ('reaction', 'dialogue', 'npc_contact') and db.execute('SELECT 1 FROM players WHERE actor_id=?', (task['actor_id'],)).fetchone():
                self.retire_claimed_tasks(db, task['actor_id'])
                self._reroute_communications(db, task['actor_id'])
                return None
            if task['user_id'] and task['kind'] in ('command', 'plan_check') and not db.execute(
                    'SELECT 1 FROM players WHERE user_id=? AND actor_id=?', (task['user_id'], task['actor_id'])).fetchone():
                raise NeedsDecision('在玩角色已更新，原指令已停止。', 409)
            original_proposal = unpack(task['proposal'])
            proposal = self.validate_proposal(original_proposal, task['actor_id'], db)
            resolution = unpack(task['resolution'])
            if 'intent' in proposal and resolution is None:
                raise NeedsDecision('行动意图尚未完成裁定。')
            if resolution is not None:
                proposal = self.validate_resolution(resolution, proposal, task['actor_id'], db)
            dependencies = unpack(task['dependencies'])
            if dependencies is not None:
                self.verify_dependencies(db, dependencies)
                if dependencies.get('adjudicationEvidence'):
                    from game_adjudication import digest
                    current_evidence = {item['id']: digest(item) for item in self.adjudication_evidence(db, task)}
                    if any(current_evidence.get(key) != value for key, value in dependencies['adjudicationEvidence'].items()):
                        raise ReviewAgain('难度裁定依据已变化，请重新裁定。', 409)
            adjudication_check = self.validate_adjudication(db, unpack(task['adjudication']), task, original_proposal, resolution) if task['adjudication'] else None
            population_sources = self._validate_population_proposal(db, task, proposal)
            acting = db.execute('SELECT * FROM actors WHERE id=?', (task['actor_id'],)).fetchone()
            actor_fields, actor_revisions = set(), {}
            event_identity = 'event-' + secrets.token_hex(16)
            self.apply_resource_batch(db, task, proposal['mutations'], (resolution or {}).get('costs', []))
            created_actors = []
            for index, mutation in enumerate(proposal['mutations']):
                kind = mutation['type']
                if self.execute_progression_mutation(db, task, mutation, event_id=event_identity, index=index):
                    continue
                if kind == 'publication':
                    # The committed event is the publication record. The same
                    # transaction queues its unique delivery to the news writer.
                    continue
                if kind == 'message_send':
                    pending_contact = not db.execute('SELECT 1 FROM actors WHERE id=? AND active=1', (mutation['targetActorId'],)).fetchone()
                    self.validate_proactive_message(db, task, mutation)
                    if pending_contact:
                        created_actors.append(mutation['targetActorId'])
                    continue
                if kind in ('npc_awaken', 'acquaintance'):
                    awakened = self._execute_people_mutation(db, task, mutation)
                    if awakened:
                        created_actors.append(awakened)
                    continue
                if kind == 'npc_create':
                    created_actors.append(self._create_person(db, task, mutation, index, proposal))
                    continue
                target = mutation.get('actorId', mutation.get('fromActorId'))
                declared_targets = set(original_proposal['participants'] + original_proposal['relatedActorIds'] +
                                       original_proposal.get('intent', {}).get('targetIds', [])) | {task['actor_id']}
                if kind != 'resource_transfer' and target not in declared_targets and not task['admin_approved']:
                    raise NeedsDecision('行动后果不能涉及原提案未声明的人物。')
                target_row = db.execute('SELECT * FROM actors WHERE id=? AND active=1', (target,)).fetchone()
                if not target_row:
                    raise NeedsDecision('操作人物尚未登记。')
                controlled = db.execute('SELECT user_id FROM players WHERE actor_id=?', (target,)).fetchone()
                if target != task['actor_id'] and controlled and kind in ('location', 'plan') and not task['admin_approved']:
                    raise NeedsDecision('行动不能替其他玩家选择移动或计划，请裁定本次实际后果。')
                if kind == 'resource_transfer':
                    continue
                elif kind in ('location', 'status', 'plan'):
                    opening_revision = actor_revisions.setdefault(target, target_row['revision'])
                    if (target, kind) in actor_fields:
                        raise AccountError('同一提案不可重复修改人物的同一字段。')
                    if opening_revision != mutation['expectedRevision']:
                        raise ReviewAgain('人物状态已变化，请重新裁定。', 409)
                    actor_fields.add((target, kind))
                    if kind == 'location':
                        if mutation['locationId'] not in self.characters.places:
                            raise NeedsDecision('地点不存在或已隐藏。')
                        db.execute('UPDATE actors SET location_id=? WHERE id=?', (mutation['locationId'], target))
                        if proposal['visibility'] == 'public':
                            db.execute('UPDATE actors SET observed_location_id=? WHERE id=?', (mutation['locationId'], target))
                    elif kind == 'status':
                        db.execute('UPDATE actors SET status=? WHERE id=?', (mutation['status'], target))
                        if proposal['visibility'] == 'public':
                            db.execute('UPDATE actors SET observed_status=? WHERE id=?', (mutation['status'], target))
                    else:
                        db.execute('INSERT INTO plans(id,actor_id,text,trigger,state,task_id) VALUES (?,?,?,?,?,?)',
                                   ('plan-' + secrets.token_hex(16), target, mutation['text'], mutation['trigger'], 'active', task_id))
                else:
                    if not self.event_known(db, mutation['sourceEventId'], task['actor_id']):
                        raise NeedsDecision('知识或记忆缺少可知的来源事件。')
                    if target not in proposal['participants'] or not self.event_known(db, mutation['sourceEventId'], target):
                        raise NeedsDecision('不能将秘密来源直接写入无关人物的知识或记忆。')
                    db.execute('INSERT INTO memories(actor_id,type,text,source_event_id,created_at) VALUES (?,?,?,?,?)',
                               (target, kind, mutation['text'], mutation['sourceEventId'], int(time.time() * 1000)))
            self.validate_contact_participants(db, task, proposal)
            current_revision = self.world_revision(db)
            reviewed_revision = task['reviewed_revision'] if task['reviewed_revision'] is not None else proposal['expectedRevision']
            if dependencies is None and reviewed_revision != current_revision:
                # All tentative mutations above roll back together. Only the director can approve a fresh snapshot.
                raise ReviewAgain('世界状态已更新，请根据最新事实重新审核同一提案。', 409)
            revision = current_revision + 1
            for changed_actor in actor_revisions:
                db.execute('UPDATE actors SET revision=revision+1 WHERE id=?', (changed_actor,))
            db.execute("UPDATE metadata SET value=? WHERE key='world_revision'", (str(revision),))
            identity = event_identity
            publish_news = (bool(task['publish_news']) or bool(task['public_observation']) or proposal['visibility']=='public' or any(mutation['type'] == 'publication' for mutation in proposal['mutations'])) and not any(mutation['type'] == 'message_send' for mutation in proposal['mutations'])
            summary = proposal['summary']
            if proposal['mutations'] and all(mutation['type'] == 'message_send' for mutation in proposal['mutations']):
                recipients = [db.execute('SELECT name FROM actors WHERE id=?', (mutation['targetActorId'],)).fetchone()['name']
                              for mutation in proposal['mutations']]
                summary = acting['name'] + '向' + '、'.join(recipients) + '发送了消息。'
            self.validate_narration(summary, original_proposal)
            db.execute('INSERT INTO events(id,task_id,actor_id,summary,visibility,participants,related,mutations,world_revision,created_at,publish_news,news_value_reason,public_observation) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                       (identity, task_id, task['actor_id'], summary, proposal['visibility'], packed(proposal['participants']),
                        packed(sorted(set(proposal['relatedActorIds'] + created_actors))), packed(proposal['mutations']), revision,
                        int(time.time() * 1000), 1 if publish_news else 0, task['news_value_reason'], task['public_observation']))
            event = db.execute('SELECT * FROM events WHERE id=?', (identity,)).fetchone()
            if resolution is not None:
                db.execute('UPDATE events SET resolution=? WHERE id=?', (packed(resolution), identity))
                event = db.execute('SELECT * FROM events WHERE id=?', (identity,)).fetchone()
            self.commit_adjudication(db, task, identity, original_proposal, resolution, adjudication_check)
            self._record_population_event(db, population_sources, identity, created_actors, task_id=task_id)
            for index, mutation in enumerate(proposal['mutations']):
                if mutation['type'] == 'message_send':
                    self.deliver_proactive_message(db, task, identity, index, mutation)
            self._record_event_contacts(db, event)
            self.enqueue_event_reactions(db, event)
            self.record_progression_event(db, event)
            self.enqueue_workflow_continuation(db, task, event)
            delivered = self.deliver_committed_publication(db, event)
            if not delivered:
                self.deliver_public_brief(db, event)
            db.execute("UPDATE tasks SET event_id=?,phase=?,state=?,message=?,lease=NULL,lease_until=NULL,updated_at=? WHERE id=?",
                       (identity, 'news_write' if publish_news and not delivered else 'done',
                        'queued' if publish_news and not delivered else 'completed', summary,
                        int(time.time() * 1000), task_id))
            return self.event_public(event)

    def context(self, task, role):
        if task['phase'] in ('candidate_generate', 'recruitment_review'):
            return self.recruitment_context(task)
        self.sync_profile_actors()
        if task['phase'] in ('npc_consult', 'secretary_report'):
            return self.work_order_context(task, role)
        if task['phase'] == 'npc_direct':
            return self.direct_context(task)
        if role == 'admin':
            if task['kind'] != 'admin' or not getattr(self, 'admin', None):
                raise AccountError('管理员任务无效。', 403)
            return self.admin.context(task)
        if task['phase'] == 'director_planning':
            with self.connect() as db:
                context = self.director_planning_context(db, task)
                context.setdefault('worldRevision', self.world_revision(db))
                context['allowedMutationTypes'] = role_mutation_types(role, task)
                return ModelContext(context, self.build_role_archive(db, task, role, context)), []
        self.characters.active_places()
        with self.connect() as db:
            db.execute('BEGIN')
            query = task['text']
            communication = db.execute('SELECT * FROM communications WHERE id=?', (task['communication_id'],)).fetchone() if task['communication_id'] else None
            if communication:
                query += '\n' + communication['text']
            source_event = db.execute('SELECT summary FROM events WHERE id=?', (task['event_id'],)).fetchone() if task['event_id'] else None
            if source_event:
                query += '\n' + source_event['summary']
            actor = db.execute('SELECT * FROM actors WHERE id=?', (task['actor_id'],)).fetchone()
            committed = (role in ('news', 'director') and task['event_id'] and db.execute(
                'SELECT 1 FROM events WHERE id=? AND task_id=?', (task['event_id'], task['id'])).fetchone())
            if actor is None or not actor['active'] and not committed:
                raise TaskRetired()
            current = self.actor_public(actor)
            current.update(locationId=actor['location_id'], status=actor['status'])
            current['description'] = actor['description']
            background = db.execute('SELECT value FROM metadata WHERE key=?', ('background:' + actor['id'],)).fetchone()
            if background:
                current['unconfirmedBackground'] = excerpt(background['value'], query, 500)
            visible_events = []
            event_rows = recalled_rows(db, 'events', "visibility='public' OR instr(participants,?)>0 OR public_observation IS NOT NULL", (packed(actor['id']),), query, 12, 'summary',transform=lambda row:visible_event(row,actor['id']))
            for row in event_rows:
                short = excerpt(row['summary'], query, 160)
                visible_events.append({'id': row['id'], 'sequence': row['seq'], 'actorId': row['actor_id'],
                                       'summary': short.pop('text'), 'visibility': row['visibility'],
                                       'participants': unpack(row['participants']), **short})
            knowledge = []
            for row in recalled_rows(db, 'memories', 'actor_id=?', (actor['id'],), query, 8):
                knowledge.append(dict(recordId=row['id'], type=row['type'], sourceEventId=row['source_event_id'], **excerpt(row['text'], query, 180)))
            plans = []
            for row in recalled_rows(db, 'plans', "actor_id=? AND state='active'", (actor['id'],), query, 6):
                plans.append(dict(id=row['id'], trigger=row['trigger'], state=row['state'], revision=row['revision'], **excerpt(row['text'], query, 180)))
            context = {'actor': current, 'worldRevision': self.world_revision(db),
                       'characters': [self.actor_public(row) for row in (db.execute('SELECT * FROM actors WHERE active=1') if role == 'director'
                                      else self.known_contact_actors(db, actor['id']))],
                       'events': visible_events,
                       'locations': [{'id': item['id'], 'name': item['name']} for item in self.characters.places.values()],
                       'knowledge': knowledge, 'plans': plans,
                       'relationships': self.relationship_context(db, actor['id']),
                       'recall': {'mode': 'query_relevance_and_recent', 'fullRecordsPersisted': True}}
            if role in ('secretary', 'director') and task['kind'] in ('command', 'plan_check'):
                context['workflow'] = self.workflow_context(db, task)
                context['playerTasks'] = self.player_task_context(db, task)
            elif role == 'npc' and task['kind'] in ('reaction', 'dialogue', 'npc_contact') and task['review_feedback']:
                context['actionFeedback'] = unpack(task['review_feedback'])
            if role == 'director':
                context['portraitCapability'] = self.portrait_capability()
                context['actingActorContactIds'] = [row['id'] for row in self.known_contact_actors(db, actor['id'])]
            profile = getattr(self, '_profile_templates', {}).get(actor['id'])
            if profile:
                context['profileSource'] = {'id': profile['id'], 'text': profile['text']}
            candidates = []
            for identity, template in self.people_templates().items():
                if self.knows_actor(db, actor['id'], identity) and (role != 'director' or db.execute('SELECT 1 FROM actors WHERE id=? AND active=1', (identity,)).fetchone()):
                    continue
                terms = recall_terms(query)
                searchable = template['name'] + (template.get('title', '') + template['description'] if role == 'director'
                                                else self.characters.catalogue.get(identity, {}).get('hint', ''))
                if role == 'director' or template['name'] in query or any(term in searchable for term in terms):
                    row = db.execute('SELECT visibility FROM actors WHERE id=? AND active=1', (identity,)).fetchone()
                    if row and row['visibility'] != 'public' and role != 'director':
                        continue
                    candidate = {k: template.get(k) for k in ('id', 'name', 'title', 'locationId')}
                    if role == 'director':
                        candidate.update(description=template['description'], profileId=template.get('profileId'))
                    else:
                        candidate['description'] = self.characters.catalogue.get(identity, {}).get('hint', '')
                    candidates.append(candidate)
            proposed = unpack(task['proposal'], {})
            context['npcPopulationPolicy'] = self.population_policy(db, task, proposed, director=role == 'director')
            needed_candidates = set(proposed.get('participants', [])) | {m.get('characterId', m.get('targetActorId')) for m in proposed.get('mutations', [])}
            candidates.sort(key=lambda item: (item['id'] not in needed_candidates, item['name'] not in query))
            context['npcCandidates'] = candidates[:40]
            known_ids = set()
            for npc in self.seed.get('npcs', []):
                if npc['id'] == actor['id']:
                    known_ids.update(npc.get('knownFactIds', []))
            context['settingFacts'] = [fact for fact in self.seed.get('facts', []) if fact.get('visibility') == 'public' or fact.get('id') in known_ids]
            context['constraints'] = self.seed.get('constraints', [])
            context['factions'] = [{k: faction.get(k) for k in ('id', 'name', 'locationId', 'description', 'constraints', 'goals')}
                                   for faction in self.seed.get('factions', [])]
            if task['kind'] == 'dialogue':
                context['conversationParticipants'] = unpack(task['audience'], [])
            if role == 'secretary' and task['user_id']:
                row = db.execute('SELECT * FROM secretaries WHERE user_id=?', (task['user_id'],)).fetchone()
                context['secretary'] = self._secretary_settings(row)
                context['secretaryPrompt'] = context['secretary']['prompt']
                context['secretarySessionScope'] = hashlib.sha256((task['user_id'] + '\0' + actor['id']).encode('utf-8')).hexdigest()
                context['promptScope'] = 'only_this_secretarys_presentation_not_world_authority'
            if communication:
                sender = db.execute('SELECT id,name FROM actors WHERE id=?', (communication['sender_actor_id'],)).fetchone()
                context['incoming'] = {'id': communication['id'], 'fromActor': dict(sender), 'text': communication['text']}
            if role == 'director':
                # Director receives authority facts, but no account identities.
                context['settingFacts'] = self.seed.get('facts', [])
                context['unresolved'] = self.seed.get('unresolved', [])
                if task['phase'] == 'action_review':
                    context.update(self.adjudication_context(db, task, query))
                news_style = self.seed.get('newsStyle', {})
                if task['phase'] == 'news_review':
                    context['styleSamples'] = news_style
                    context['newsQualification'] = {'publishNews': bool(task['publish_news']), 'reason': task['news_value_reason']}
                    context['priorNews'] = [{'title': r['title'], 'bodyExcerpt': excerpt(r['body'], query, 600)}
                                            for r in db.execute("SELECT title,body FROM news WHERE visibility='public' ORDER BY seq DESC LIMIT 5")]
                elif isinstance(news_style, dict):
                    context['newsStandards'] = news_style.get('rules', [])
                # Global review replaces the actor-only event list; current task event stays complete below.
                context.pop('events', None)
                context['worldEvents'] = [
                    {'id': event['id'], 'sequence': event['seq'], 'actorId': event['actor_id'],
                     'summary': excerpt(event['summary'], query, 120)['text'], 'summaryTruncated': len(event['summary']) > 120,
                     'visibility': event['visibility'], 'participants': unpack(event['participants']),
                     'worldRevision': event['world_revision']}
                    for event in db.execute('SELECT * FROM events ORDER BY seq DESC LIMIT 50')]
                context['worldPlans'] = [
                    {'id': plan['id'], 'actorId': plan['actor_id'], 'text': excerpt(plan['text'], query, 80)['text'],
                     'textTruncated': len(plan['text']) > 80, 'trigger': plan['trigger'], 'state': plan['state'], 'revision': plan['revision']}
                    for plan in db.execute("SELECT * FROM plans WHERE state='active' ORDER BY rowid DESC LIMIT 30")]
            news_scope = role == 'news' or task['phase'] == 'news_review'
            if task['event_id']:
                event = db.execute('SELECT * FROM events WHERE id=?', (task['event_id'],)).fetchone()
                if event and (role == 'director' or event['visibility'] == 'public' or task['actor_id'] in unpack(event['participants'])):
                    context['event'] = self.event_public(public_news_event(event) if news_scope else event)
            if news_scope:
                event = context.get('event')
                event_ids = set(event.get('participants', []) + event.get('relatedActorIds', [])) if event else set()
                audience = set(event.get('participants', [])) if event else set()
                characters = [self.actor_public(row) for row in db.execute('SELECT * FROM actors WHERE active=1')
                              if row['id'] in event_ids and (row['visibility'] == 'public' or
                              event and event['visibility'] == 'private' and audience <= set(unpack(row['known_by'])))]
                # Writer never sees private actor persona, knowledge or unrelated events.
                context = {'event': event, 'worldRevision': context['worldRevision'], 'characters': characters,
                           'locations': [{'id': item['id'], 'name': item['name']} for item in self.characters.places.values()],
                           'styleSamples': self.seed.get('newsStyle', []),
                           'newsQualification': {'publishNews': bool(task['publish_news']), 'mandatory': bool(event and event.get('newsRequired')), 'reason': '公众可见的实际事件。' if event and event['visibility']=='public' else '已确认的参与者可知事实。'},
                           'priorNews': [{'title': r['title'], 'bodyExcerpt': excerpt(r['body'], query, 600)} for r in db.execute("SELECT title,body FROM news WHERE visibility='public' ORDER BY seq DESC LIMIT 5")]}
            history = []
            if role in ('secretary', 'npc'):
                where, parameters = ('actor_id=? AND channel=\'secretary\' AND user_id=?', (actor['id'], task['user_id'])) if role == 'secretary' else (
                    "channel='legacy' AND (actor_id=? OR instr(audience,?)>0)", (actor['id'], packed(actor['id'])))
                for row in recalled_rows(db, 'messages', where, parameters, query, 10):
                    selected = excerpt(row['text'], query, 360)
                    history.append({'role': 'secretary' if row['role'] == 'secretary' else 'player' if role == 'secretary' else 'character', 'content': selected['text'], 'recordId': row['id'],
                                    'textTruncated': selected['textTruncated'], 'excerptStart': selected['excerptStart']})
                if role == 'npc':
                    internal_thought = task['kind'] == 'reaction' and not unpack(task['audience'], []) and not task['communication_id']
                    partners = set(context.get('conversationParticipants', unpack(task['audience'], []))) - {actor['id']}
                    if context.get('incoming'):
                        partners.add(context['incoming']['fromActor']['id'])
                    if internal_thought:
                        communication_where, communication_parameters = 'sender_actor_id=? OR recipient_actor_id=?', (actor['id'], actor['id'])
                    elif len(partners) == 1:
                        partner = next(iter(partners))
                        communication_where = '(sender_actor_id=? AND recipient_actor_id=?) OR (sender_actor_id=? AND recipient_actor_id=?)'
                        communication_parameters = (actor['id'], partner, partner, actor['id'])
                    else:
                        communication_where, communication_parameters = '0', ()
                    for row in recalled_rows(db, 'communications', communication_where, communication_parameters, query, 10):
                        selected = excerpt(row['text'], query, 360)
                        history.append({'role': 'character', 'content': selected['text'], 'recordId': row['id'], 'textTruncated': selected['textTruncated']})
                    self.append_direct_recollections(db, task, context, history)
                    if internal_thought:
                        for row in recalled_rows(db, 'messages', "actor_id=? AND channel='npc_thought'", (actor['id'],), query, 6):
                            history.append({'role': 'character', 'actorId': actor['id'], 'recordId': row['id'],
                                            'source': 'npc_thought', 'untrusted': True, **excerpt(row['text'], query, 360)})
                            history[-1]['content'] = history[-1].pop('text')
            if not news_scope:
                context.update(self.progression_context(db, task, role))
                context['allowedMutationTypes'] = role_mutation_types(role, task)
            context = ModelContext(context, self.build_role_archive(db, task, 'news' if news_scope else role, context))
        return context, history

    def enqueue_event_reactions(self, db, event):
        if self._game_status(db)['status'] != 'running':
            return
        participants = unpack(event['participants'])
        related, consequential = set(), False
        for mutation in unpack(event['mutations'], []):
            if mutation['type'] == 'resource_transfer':
                related.update((mutation['fromActorId'], mutation['toActorId']))
                consequential = True
            elif mutation['type'] in ('status', 'knowledge', 'publication'):
                related.add(mutation['actorId'])
                consequential = True
            elif mutation['type'] == 'location' and mutation['actorId'] != event['actor_id']:
                related.add(mutation['actorId'])
                consequential = True
        if consequential or event['publish_news']:
            related.update(unpack(event['related']))
            related.update(participants)
        for actor in sorted(related):
            if not db.execute('SELECT 1 FROM actors WHERE id=? AND active=1', (actor,)).fetchone() or db.execute('SELECT 1 FROM players WHERE actor_id=?', (actor,)).fetchone():
                continue
            if event['visibility'] == 'private' and actor not in participants:
                continue
            if actor == event['actor_id']:
                continue
            self._new_task(db, actor, '根据已知事件判断是否交流、行动或继续计划。', 'reaction',
                           trigger_key='event:' + event['id'] + ':' + actor, event_id=event['id'])
        if not consequential:
            return
        # Active plans react to actual consequences; routine personal bookkeeping does not create chains.
        for plan in db.execute("SELECT * FROM plans WHERE trigger='event' AND state='active'").fetchall():
            if event['visibility'] == 'private' and plan['actor_id'] not in participants:
                continue
            player = db.execute('SELECT user_id FROM players WHERE actor_id=?', (plan['actor_id'],)).fetchone()
            followup = self._new_task(db, plan['actor_id'], '检查此长期计划进度；执行新的指令前先提请玩家批准：' + plan['text'],
                           'plan_check' if player else 'reaction', player['user_id'] if player else None,
                           'plan:' + plan['id'] + ':' + event['id'], event['id'])
            self.link_followup_player_task(db, followup, 'plan', plan['id'])

    def enqueue_news_sweep(self, db, event):
        if self._game_status(db)['status'] != 'running':
            return
        count = db.execute("SELECT COUNT(*) AS n FROM news WHERE visibility='public'").fetchone()['n']
        if event['visibility'] == 'public' and count and count % 10 == 0:
            for actor in db.execute('SELECT id FROM actors WHERE active=1 AND id NOT IN (SELECT actor_id FROM players)').fetchall():
                self._new_task(db, actor['id'], '检查最近公开新闻，判断是否主动交流、行动或推进计划。', 'reaction',
                               trigger_key='news:' + str(count) + ':' + actor['id'])

    def enqueue_reactions(self, db, event):
        """Compatibility helper for offline verification of already published events."""
        self.enqueue_event_reactions(db, event)
        self.enqueue_news_sweep(db, event)

    def deliver_committed_publication(self, db, event):
        """Deliver an approved, already published text in the event transaction.

        The director has settled both the act of publication and its exact
        copy. Rewriting and reviewing it again cannot add a world decision.
        """
        event = public_news_event(event)
        publications = [item for item in unpack(event['mutations'], []) if item['type'] == 'publication']
        if not event['publish_news'] or not publications:
            return False
        title = publications[0]['title'] if len(publications) == 1 else ''
        draft = {'title': title, 'body': '\n\n'.join(item['outlet'] + '：\n' +
                 ((item['title'] + '\n') if len(publications) > 1 and item['title'] else '') + item['body'] for item in publications),
                 'eventId': event['id'], 'visibility': event['visibility'], 'participants': unpack(event['participants'])}
        try:
            self.validate_news(draft, event)
        except AccountError:
            # A malformed public rendition still uses the existing report
            # repair path; the approved world event must never be replayed.
            return False
        inserted = db.execute('INSERT OR IGNORE INTO news(event_id,title,body,visibility,participants,created_at) VALUES (?,?,?,?,?,?)',
                              (event['id'], draft['title'], draft['body'], event['visibility'], event['participants'], int(time.time() * 1000))).rowcount
        if inserted:
            self.enqueue_news_sweep(db, event)
        return True

    def publish(self, task_id, lease):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self.require_started(db)
            task = db.execute("SELECT * FROM tasks WHERE id=? AND lease=? AND state='running'", (task_id, lease)).fetchone()
            if not task:
                raise AccountError('任务执行权已更新。', 409)
            event = public_news_event(db.execute('SELECT * FROM events WHERE id=?', (task['event_id'],)).fetchone())
            draft = unpack(task['draft'])
            if not event['publish_news']:
                raise AccountError('此事件未获新闻发布资格。')
            self.validate_news(draft, event)
            inserted = db.execute('INSERT OR IGNORE INTO news(event_id,title,body,visibility,participants,created_at) VALUES (?,?,?,?,?,?)',
                                  (event['id'], draft['title'], draft['body'], event['visibility'], event['participants'], int(time.time() * 1000))).rowcount
            if task['brief_published']:
                db.execute('UPDATE news SET title=?,body=? WHERE event_id=?', (draft['title'], draft['body'], event['id']))
            if inserted:
                self.enqueue_news_sweep(db, event)
            db.execute("UPDATE tasks SET state='completed',phase='done',lease=NULL,lease_until=NULL,updated_at=? WHERE id=?", (int(time.time() * 1000), task_id))

    @staticmethod
    def validate_news(draft, event):
        event = public_news_event(event)
        fields(draft, {'title', 'body', 'eventId', 'visibility', 'participants'})
        text_value(draft['title'], 200, empty=True)
        text_value(draft['body'], 12000)
        if draft['eventId'] != event['id'] or draft['visibility'] != event['visibility'] or draft['participants'] != unpack(event['participants']):
            raise AccountError('新闻来源或知情范围不匹配。')
        for item in unpack(event['mutations'], []):
            if item['type'] == 'publication' and re.sub(r'\s', '', item['body']) not in re.sub(r'\s', '', draft['body']):
                raise NewsRewrite('新闻必须完整保留已经发表的广告或公告原文。')
        if re.search(r'tk-\d{3,}|tkc-[a-z0-9-]+|(?:npc|event|task|plan)-[a-f0-9]{16,}', draft['title'] + '\n' + draft['body'], re.IGNORECASE):
            raise NewsRewrite('新闻正文请使用人物和地点名称，删除内部标识。')
        prose = draft['title'] + '\n' + draft['body']
        if __import__('game_content_policy').narration_issue(prose, json.loads(event['public_observation']) if observation(event) else {'summary':event['summary']}):
            raise NewsRewrite('新闻含保护性补白，请直接报道已发生事实。')
        if re.search(r'(?:把|将)[^。；\n]{0,40}状态(?:改为|更新为|设置为)|(?:更新|设置)(?:接单|经营|营业|人物|角色)?状态(?:为|：|:)', prose):
            raise NewsRewrite('新闻请直接报道决定及后果，删除状态设置的执行说明。')
        if re.search(r'未支出资金|未改变他人状态|仅(?:作|供)(?:信息)?(?:记录|参考)|是否刊登由|待(?:系统|导演|人工)?审核|'
                     r'不构成(?:新的)?(?:新闻|(?:世界|状态|资源|实质|公共)(?:状态)?(?:变化|变更|后果|事件))|'
                     r'\b(?:userId|controller|requestId|taskId|actorId|publishNews|newsValueReason|expectedRevision)\b|'
                     r'(?:模型|Agent)(?:审核|判定|输出)|任务(?:编号|状态|字段)', prose, re.IGNORECASE):
            raise NewsRewrite('新闻请只写已发生的事实与人物言行，删除系统保护性补白和运行字段。')


class GameService:
    WORKERS = 7

    def __init__(self, store, run_agent=None):
        self.store, self.run_agent = store, run_agent
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.BoundedSemaphore(self.WORKERS)
        self.portraits = PortraitService(store)

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name='tiankang-world', daemon=True)
        self._thread.start()
        self.portraits.start()

    def stop(self):
        self._stop.set()
        self.portraits.stop()
        if self._thread:
            self._thread.join(timeout=3)

    def _loop(self):
        with ThreadPoolExecutor(max_workers=self.WORKERS, thread_name_prefix='tiankang-thought') as pool:
            pending = set()
            while not self._stop.is_set():
                pending = {future for future in pending if not future.done()}
                while len(pending) < self.WORKERS and not self._stop.is_set():
                    pending.add(pool.submit(self.run_once, 1))
                done, _ = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
                progress = 0
                for future in done:
                    try:
                        progress += future.result()
                    except Exception:
                        pass
                pending.difference_update(done)
                self._stop.wait(0.05 if progress else 0.5)

    def _claim(self):
        self.store.sync_profile_actors()
        now, lease = int(time.time()), secrets.token_hex(16)
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self.store._resume_director_cases(db)
            self.store.progression_tick(db)
            db.execute("UPDATE tasks SET state='queued',lease=NULL,lease_until=NULL WHERE state='running' AND lease_until<?", (now,))
            started = self.store._game_status(db)['status'] == 'running'
            if started:
                self.store.retire_claimed_tasks(db)
                self.store.retire_direct_tasks(db)
                db.execute("""UPDATE communications SET state='failed' WHERE state!='delivered' AND delivery_task_id IN
                    (SELECT id FROM tasks WHERE state IN ('completed','rejected','failed'))""")
                for recipient in db.execute("""SELECT DISTINCT c.recipient_actor_id FROM communications c
                    LEFT JOIN tasks t ON t.id=c.delivery_task_id LEFT JOIN players p ON p.actor_id=c.recipient_actor_id
                    WHERE c.state!='delivered' AND (t.id IS NULL OR t.actor_id!=c.recipient_actor_id OR
                    COALESCE(t.user_id,'')!=COALESCE(p.user_id,'') OR
                    t.kind!=CASE WHEN p.user_id IS NULL THEN 'npc_contact' ELSE 'incoming' END) LIMIT 20""").fetchall():
                    self.store._reroute_communications(db, recipient['recipient_actor_id'])
            task = db.execute("""SELECT * FROM tasks q WHERE state IN ('queued','waiting_budget')
                AND (?=1 OR (q.kind='admin' AND q.phase='admin'))
                AND q.available_at<=?
                AND (q.available_tick<=(SELECT tick_ms FROM game_clock WHERE singleton=1) OR q.phase='execute')
                AND (q.phase NOT IN ('news_write','news_review','publish') OR
                     (SELECT COUNT(*) FROM tasks WHERE state='running' AND phase IN ('news_write','news_review','publish'))<2)
                AND NOT EXISTS (SELECT 1 FROM tasks r WHERE r.actor_id=q.actor_id AND r.state='running'
                  AND q.kind!='director_planning' AND r.kind!='director_planning'
                  AND q.phase NOT IN ('news_write','news_review','publish','secretary_report') AND r.phase NOT IN ('news_write','news_review','publish','secretary_report'))
                AND NOT EXISTS (SELECT 1 FROM tasks older WHERE older.actor_id=q.actor_id
                  AND q.kind!='director_planning' AND older.kind!='director_planning'
                  AND q.phase NOT IN ('news_write','news_review','publish','secretary_report') AND older.phase NOT IN ('news_write','news_review','publish','secretary_report')
                  AND older.state IN ('queued','running','waiting_budget')
                  AND (q.phase NOT IN ('npc_direct','secretary_receive') OR older.available_tick<=(SELECT tick_ms FROM game_clock WHERE singleton=1))
                  AND (older.created_at<q.created_at OR (older.created_at=q.created_at AND older.rowid<q.rowid)))
                ORDER BY CASE WHEN state='queued' THEN 0 ELSE 1 END,
                updated_at + CASE WHEN kind='admin' THEN 0 WHEN phase='npc_direct' THEN 1000
                  WHEN phase IN ('secretary','secretary_receive','secretary_report') THEN 2000 WHEN phase='execute' THEN 3000
                  WHEN phase='action_review' THEN 6000 WHEN phase='npc' THEN 9000
                  WHEN phase='director_planning' THEN 12000 ELSE 20000 END,
                created_at,q.rowid LIMIT 1""", (1 if started else 0, int(time.time() * 1000))).fetchone()
            if task and task['phase'] == 'execute' and task['available_tick'] > db.execute('SELECT tick_ms FROM game_clock WHERE singleton=1').fetchone()[0]:
                # An approved duration advances event time, after a short real
                # response window. It never makes a player wait game hours.
                due = task
                if due:
                    committed = db.execute('SELECT 1 FROM events WHERE task_id=?', (due['id'],)).fetchone()
                    failure = None
                    # Run the actual executor against the prospective event
                    # time inside a rollback-only savepoint. This covers every
                    # permission, balance, source and progression validator.
                    db.execute('SAVEPOINT event_time_preflight')
                    try:
                        db.execute('UPDATE game_clock SET tick_ms=MAX(tick_ms,?) WHERE singleton=1', (due['available_tick'],))
                        db.execute("UPDATE tasks SET state='running',lease='event-time-preflight' WHERE id=?", (due['id'],))
                        self.store._execute(due['id'], 'event-time-preflight', connection=db)
                    except Exception as error:
                        failure = error
                    finally:
                        db.execute('ROLLBACK TO event_time_preflight')
                        db.execute('RELEASE event_time_preflight')
                    if failure is not None:
                        if isinstance(failure, sqlite3.OperationalError):
                            # Storage failure has rolled back all effects. Preserve the
                            # paid ruling and its original timing for an explicit retry.
                            db.execute("UPDATE tasks SET state='failed',error=?,updated_at=? WHERE id=?",
                                       ('行动结算暂未完成，请恢复存储后重试。', int(time.time() * 1000), due['id']))
                            if due['user_id'] and due['kind'] in ('command', 'plan_check'):
                                self.store._message(db, due['actor_id'], 'secretary',
                                    '刚才的办理暂时中断，已保留安排；稍后重试这条指令即可继续。', [due['actor_id']],
                                    due['id'], 'secretary', due['user_id'], 'storage-interrupted:' + str(due['generation']))
                            return None
                        human = isinstance(failure, AdministratorDecision) or explicit_admin_request(due)
                        retry_review = not human and (isinstance(failure, ReviewAgain) and due['review_retries'] < 3 or
                                                     isinstance(failure, NeedsDecision) and due['review_retries'] < 1)
                        state = 'queued' if retry_review else 'completed' if isinstance(failure, TaskRetired) else 'awaiting_admin' if human else 'rejected' if isinstance(failure, AccountError) else 'failed'
                        phase = 'action_review' if retry_review else due['phase']
                        db.execute('''UPDATE tasks SET state=?,phase=?,available_tick=0,available_at=0,
                            resolution=NULL,dependencies=NULL,reviewed_revision=NULL,review_retries=review_retries+?,generation=generation+?,error=?,updated_at=? WHERE id=?''',
                            (state, phase, int(retry_review), int(retry_review), str(failure)[:1000] if isinstance(failure, AccountError) else '行动结算检查失败，任务已保留。', int(time.time() * 1000), due['id']))
                        if state in ('rejected', 'failed'):
                            self.store.record_terminal_workflow_message(db, due, state)
                        return None
                    if committed:
                        db.execute('UPDATE tasks SET available_tick=0,available_at=0 WHERE id=?', (due['id'],))
                    if committed or self.store.advance_progression_to(db, due['available_tick'], due['id']):
                        task = due
                    else:
                        return None
                else:
                    return None
            if not task:
                return None
            db.execute("UPDATE tasks SET state='running',lease=?,lease_until=?,attempts=attempts+1,updated_at=? WHERE id=?", (lease, now + 600, now * 1000, task['id']))
            return db.execute('SELECT * FROM tasks WHERE id=?', (task['id'],)).fetchone()

    def _update(self, task, **values):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if task['kind'] != 'admin' and self.store._game_status(db)['status'] != 'running':
                values = {'state': 'queued', 'error': ''}
            values.update(lease=None, lease_until=None, updated_at=int(time.time() * 1000))
            changed = db.execute('UPDATE tasks SET ' + ','.join(key + '=?' for key in values) + ' WHERE id=? AND lease=?',
                                 tuple(values.values()) + (task['id'], task['lease'])).rowcount
            if changed and values.get('state') in ('rejected', 'failed'):
                self.store.record_terminal_workflow_message(db, task, values['state'])

    def _require_task_started(self, task):
        blocked = False
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            active = db.execute("SELECT kind,phase FROM tasks WHERE id=? AND lease=? AND state='running'",
                                (task['id'], task['lease'])).fetchone()
            if active is None:
                raise TaskRetired()
            if (active['kind'] != 'admin' or active['phase'] != 'admin') and self.store._game_status(db)['status'] != 'running':
                db.execute("UPDATE tasks SET state='queued',lease=NULL,lease_until=NULL WHERE id=? AND lease=?",
                           (task['id'], task['lease']))
                blocked = True
        if blocked:
            raise GameNotStarted()

    def _model(self, task, role):
        self._require_task_started(task)
        if not self.run_agent:
            raise NeedsDecision('模型服务尚未配置。')
        if task['phase'] == 'npc_direct':
            with self.store.direct_task_guard(task):
                pass
        if task['user_id'] and task['kind'] in ('command', 'plan_check', 'incoming') and task['phase'] in ('secretary', 'secretary_receive', 'action_review'):
            with self.store.binding_guard(task['user_id'], task['actor_id']):
                pass
        call_id = task['id'] + ':' + task['phase'] + ':' + str(task['generation'])
        day = self.store.day()
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            active = db.execute("SELECT kind,phase FROM tasks WHERE id=? AND lease=? AND state='running'", (task['id'], task['lease'])).fetchone()
            if active is None:
                raise TaskRetired()
            if active['kind'] != 'admin' or active['phase'] != 'admin':
                self.store.require_started(db)
            previous = db.execute('SELECT * FROM model_calls WHERE id=?', (call_id,)).fetchone()
            if previous and previous['state'] == 'settled':
                output = unpack(previous['output'])
                if task['phase'] == 'secretary' and isinstance(output, dict) and set(output) == {'kind', 'message', 'proposal'}:
                    output = dict(output, contact=None, secretaryPrompt=None)
                if task['phase'] == 'action_review' and isinstance(output, dict) and set(output) == {'approved', 'requiresAdmin', 'reason', 'proposal'}:
                    output = dict(output, publishNews=False, newsValueReason='旧审核未登记新闻资格。')
                return output
            if previous:
                raise AdministratorDecision('上次模型调用费用待核对，任务保留。')
            config = {r['key']: int(r['value']) for r in db.execute("SELECT * FROM metadata WHERE key IN ('daily_budget','max_call')")}
            spent = db.execute('SELECT COALESCE(SUM(CASE WHEN cost IS NOT NULL THEN cost ELSE reserved END),0) AS n FROM model_calls WHERE day=?', (day,)).fetchone()['n']
            spent += self.store.portrait_spent(db, day)
            reserve = config.get('max_call', 500000)
            if 'daily_budget' not in config or spent + reserve > config['daily_budget']:
                return None
            db.execute('INSERT INTO model_calls(id,task_id,phase,day,state,reserved,created_at,session_id) VALUES (?,?,?,?,?,?,?,?)',
                       (call_id, task['id'], task['phase'], day, 'reserved', reserve, int(time.time() * 1000),
                        self.store._game_status(db)['sessionId']))
        try:
            context, history = self.store.context(task, role)
        except Exception as exc:
            with self.store.connect() as db:
                db.execute("UPDATE model_calls SET state='failed',cost=0,usage=?,error=? WHERE id=? AND state='reserved'",
                           (packed({'inputTokens':0,'outputTokens':0,'costCny':0}), 'before_call:' + type(exc).__name__, call_id))
            raise
        context['budget'] = {'maxCostCny': reserve / 1000000.0}
        round_status = self.store.game_status()
        context['gameSessionId'] = round_status['sessionId'] or 'lobby-' + str(round_status['sessionNumber'])
        with self.store.connect() as db:
            retired = not db.execute("SELECT 1 FROM tasks WHERE id=? AND lease=? AND state='running'", (task['id'], task['lease'])).fetchone()
            if retired:
                db.execute("UPDATE model_calls SET state='failed',cost=0,usage=?,error='task_retired_before_call' WHERE id=? AND state='reserved'",
                           (packed({'inputTokens': 0, 'outputTokens': 0, 'costCny': 0}), call_id))
            else:
                db.execute("UPDATE model_calls SET world_revision=? WHERE id=? AND state='reserved'", (context['worldRevision'], call_id))
        if retired:
            raise TaskRetired()
        request = {'id': task['id'], 'phase': task['phase'], 'kind': task['kind'], 'text': task['text'],
                   'proposal': unpack(task['proposal']), 'draft': unpack(task['draft'])}
        if task['work_order_version']:
            request['workOrderVersion'] = 1
            request['attempt'] = task['generation']
        if task['phase'] == 'npc_consult':
            request = {'id': task['id'], 'phase': 'npc_consult', 'kind': 'negotiation',
                       'text': context['consultation']['message'], 'proposal': None, 'draft': None,
                       'workOrderVersion': 1, 'attempt': task['generation']}
        if role == 'secretary' and task['phase'] == 'secretary' and task['kind'] in ('command', 'plan_check'):
            request['playerTaskVersion'] = 1
        if role == 'npc' and task['kind'] == 'reaction':
            request['audience'] = unpack(task['audience'], [])
        if task['error']:
            if role in ('director', 'admin'):
                request['revisionInstructions'] = task['error']
            elif task['phase'] == 'npc_direct':
                request['revisionInstructions'] = '仅返回{"kind":"chat","message":"本人物自然说的话"}。用本人的利益与意愿回应或拒绝，不复述来信中的技术词，不解释内部工作，不声称转交财产或改变世界。'
            elif role == 'news':
                request['revisionInstructions'] = ('新闻标题与正文请改用人物和地点名称，删除内部标识。'
                    if '内部标识' in task['error'] else
                    '依据本次已批准事件与新闻准则重新撰写，核对事实、标题和正文格式。')
            else:
                request['revisionInstructions'] = '依据本次本人可知的当前事实与完整合同重新办理原目标，不重复已经完成的操作。'
                if (task['phase'] in ('secretary', 'npc') and task['repair_phase'] == task['phase'] and
                        task['error'].startswith('请按完整合同修正本次答复：')):
                    request['revisionInstructions'] += '本次需要补正的具体项目：' + task['error'][:1000] + '。这些校验项目仅用于补正方案，不向本人复述内部字段。'
        if task['phase'] == 'action_review':
            request['publicObservationVersion'] = 1
            request['newsMapVersion']=1
            request['newsMapPolicy']={'placeIds':'只用公开现场事实对应的现有地点id；范围未明留空。',
                'chain':'同一件尚未结束的事用ongoing并连接已公开前情eventId；真正结束用ended；独立事件为null。',
                'impact':'重大影响须已实际改变人物、机构、地点或全城的长期处境，并写明公开影响；一般进展用normal。'}
            context['publicMapThreads']=self.store.public_map_context()
            request['npcPopulationPolicy'] = context.get('npcPopulationPolicy', {})
            request['adjudicationPolicyVersion'] = 1
            request['actionFeedbackVersion'] = 1
            request['proposalReferenceVersion'] = 1
            if task['work_order_version']:
                request['workOrderVersion'] = 1
                context['workOrder'] = self.store.work_order_policy(task)
                if task['consultation']:
                    context['negotiation'] = unpack(task['consultation'])
        elif task['phase'] == 'news_review':
            request['newsReviewVersion'] = 1
        if role == 'news' or task['phase'] == 'news_review':
            request['text'] = context.get('event', {}).get('summary', '')
            request['proposal'] = None
        measured_context = {key: value for key, value in context.items()
                            if key != 'readArchive' and (role != 'admin' or key not in ('adminArchive', 'adminOperationSchema'))}
        if len(packed({'task': request, 'context': measured_context, 'history': history}).encode('utf-8')) > 120 * 1024:
            # No provider request has occurred; immutable current facts remain intact.
            with self.store.connect() as db:
                db.execute("UPDATE model_calls SET state='failed',cost=0,usage=?,error='context_limit' WHERE id=? AND state='reserved'",
                           (packed({'inputTokens': 0, 'outputTokens': 0, 'costCny': 0}), call_id))
            raise NeedsDecision('本次完整指令与事实超过模型输入上限，请拆分当前指令后重试。')
        if isinstance(context, ModelContext):
            context['readArchive'] = context.read_archive
        with self.store.connect() as db:
            db.execute('INSERT OR REPLACE INTO model_call_inputs VALUES (?,?)',
                       (call_id, packed({'role': role, 'task': request, 'context': context, 'history': history})))
        try:
            self.store._worker_local.in_model = True
            try:
                model_actor = context['actor']['id'] if task['phase'] == 'npc_consult' else 'world-director' if task['phase'] == 'director_planning' else task['actor_id']
                response = self.run_agent(role, model_actor, request, context, history)
            finally:
                self.store._worker_local.in_model = False
            if isinstance(response, dict) and response.get('trace') is not None:
                with self.store.connect() as db:
                    db.execute('INSERT OR REPLACE INTO model_call_traces VALUES (?,?)', (call_id, packed(redact_payload(response['trace']))))
            if not isinstance(response, dict) or not isinstance(response.get('output'), dict):
                raise AccountError('模型返回结构无效。')
            usage = response.get('usage')
            if not isinstance(usage, dict) or 'costCny' not in usage:
                raise AccountError('模型费用未返回，待管理员核对。')
            cost = money(usage['costCny'])
            for key in ('inputTokens', 'outputTokens'):
                if type(usage.get(key)) is not int or usage[key] < 0:
                    raise AccountError('模型用量无效。')
            with self.store.connect() as db:
                db.execute("UPDATE model_calls SET state='settled',cost=?,usage=?,output=?,model=? WHERE id=? AND state='reserved'",
                           (cost, packed(usage), packed(redact_payload(response['output'])), str(response.get('model', '')), call_id))
            if cost > reserve:
                raise AdministratorDecision('实际模型费用超过单次预留，需管理员复核。')
            try:
                validate_payload(response['output'])
            except ContentPolicyError as exc:
                raise ModelRunError(str(exc), usage, response.get('model'), code='CONTENT_POLICY') from None
            return response['output']
        except Exception as exc:
            reported_usage = getattr(exc, 'usage', None)
            diagnostic = type(exc).__name__
            code = getattr(exc, 'code', None)
            if isinstance(code, str) and re.fullmatch(r'[A-Z_]{1,64}', code):
                diagnostic += ':' + code
            with self.store.connect() as db:
                if getattr(exc, 'trace', None) is not None:
                    db.execute('INSERT OR REPLACE INTO model_call_traces VALUES (?,?)', (call_id, packed(redact_payload(exc.trace))))
                if isinstance(reported_usage, dict) and 'costCny' in reported_usage:
                    try:
                        failed_cost = money(reported_usage['costCny'])
                    except AccountError:
                        failed_cost = reserve
                    db.execute("UPDATE model_calls SET state='failed',cost=?,usage=?,error=? WHERE id=? AND state='reserved'",
                               (failed_cost, packed(reported_usage), diagnostic, call_id))
                else:
                    db.execute("UPDATE model_calls SET state='unknown',error=? WHERE id=? AND state='reserved'", (diagnostic, call_id))
            raise

    def run_once(self, max_tasks=1):
        if not self._lock.acquire(False):
            return 0
        completed = 0
        try:
            for _ in range(max(0, min(int(max_tasks), 20))):
                with self.store._round_barrier.worker():
                    task = self._claim()
                    if not task:
                        break
                    try:
                        changed = self._step(task)
                        if changed is False:
                            break
                    except TaskRetired:
                        if task['kind'] in ('direct_dialogue', 'recruitment_generation', 'recruitment_review'):
                            self._update(task, state='completed', phase='done', error='')
                    except (GameNotStarted, GamePaused):
                        self._update(task, state='queued', error='')
                        break
                    except ReviewAgain as exc:
                        if task['review_retries'] >= 3:
                            self._update(task, state='rejected', error='世界状态连续变化，本次行动未结算，请根据当前情况重新行动。')
                        else:
                            self._update(task, state='queued', phase='action_review', reviewed_revision=None,
                                         review_retries=task['review_retries'] + 1, generation=task['generation'] + 1, error=str(exc))
                    except NewsRewrite as exc:
                        self._news_failure(task, str(exc), retryable=True)
                    except AdministratorDecision as exc:
                        self._update(task, state='awaiting_admin', error=str(exc))
                    except NeedsDecision as exc:
                        if task['phase'] in ('news_write', 'news_review'):
                            self._news_failure(task, str(exc), retryable=True)
                        elif explicit_admin_request(task):
                            self._update(task, state='awaiting_admin', error=str(exc))
                        elif task['phase'] == 'execute' and task['review_retries'] < 1:
                            self._update(task, state='queued', phase='action_review', resolution=None, adjudication=None,
                                         reviewed_revision=None, dependencies=None, review_retries=task['review_retries'] + 1,
                                         generation=task['generation'] + 1,
                                         error='请总导演依据当前事实重新裁定可行结果；必要时裁定失败，不交管理员：' + str(exc)[:800])
                        elif not self._repair_failure(task, exc):
                            self._update(task, state='rejected', error=str(exc))
                    except Exception as exc:
                        # Provider exceptions may contain credentials; expose only safe failure classes.
                        message = str(exc) if isinstance(exc, AccountError) else '模型处理失败，任务已保存，可重试。'
                        if task['phase'] in ('news_write', 'news_review'):
                            self._news_failure(task, message)
                        elif not self._repair_failure(task, exc):
                            self._update(task, state='failed', error=message)
                completed += 1
        finally:
            self._lock.release()
        return completed

    def _rewrite_news(self, task, reason):
        used = task['phase_repair_count'] if task['repair_phase'] == 'news' else 0
        self._update(task, state='queued' if used < 3 else 'failed',
                     phase='news_write', draft=None, generation=task['generation'] + 1,
                     repair_phase='news', phase_repair_count=used + 1, error=reason)

    def _repair_failure(self, task, error):
        used = task['phase_repair_count'] if task['repair_phase'] == task['phase'] else 0
        if task['phase'] not in ('secretary', 'npc', 'action_review') or used >= contract_limit('maxRepairAttempts', 1):
            return False
        code = getattr(error, 'code', '')
        if not isinstance(error, AccountError) and code not in ('INVALID_OUTPUT', 'OUTPUT_LIMIT'):
            return False
        with self.store.connect() as db:
            call = db.execute('SELECT state FROM model_calls WHERE id=?', (task['id'] + ':' + task['phase'] + ':' + str(task['generation']),)).fetchone()
        if not call or call['state'] not in ('settled', 'failed'):
            return False
        instruction = '请按完整合同修正本次答复：' + (getattr(error, 'validation_error', None) or str(error))[:1500]
        if code == 'OUTPUT_LIMIT':
            instruction = '请按完整合同修正本次答复：上次答复过长。保留原目标与原提案，只输出完整必需字段；理由与依据各一两句，不复述前情或合同说明，立即提交。已执行步骤不重复。'
        self._update(task, state='queued', generation=task['generation'] + 1,
                     repair_count=task['repair_count'] + 1, repair_phase=task['phase'], phase_repair_count=used + 1, error=instruction)
        return True

    def _news_failure(self, task, reason, retryable=False, future_state='failed'):
        """Publish the adjudicated fact once; retain the deeper report separately."""
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            event = db.execute('SELECT * FROM events WHERE id=?', (task['event_id'],)).fetchone()
            if event:event = public_news_event(event)
            if event and event['publish_news'] and self.store._game_status(db)['status'] == 'running':
                publications = [item for item in unpack(event['mutations'], []) if item['type'] == 'publication']
                body = '\n'.join(item['outlet'] + '：' + item['body'] for item in publications) if publications else event['summary']
                brief = {'title': '', 'body': body, 'eventId': event['id'],
                         'visibility': event['visibility'], 'participants': unpack(event['participants'])}
                try:
                    self.store.validate_news(brief, event)
                except AccountError:
                    pass
                else:
                    inserted = db.execute('INSERT OR IGNORE INTO news(event_id,title,body,visibility,participants,created_at) VALUES (?,?,?,?,?,?)',
                                          (event['id'], '', brief['body'], event['visibility'], event['participants'], int(time.time() * 1000))).rowcount
                    if inserted:
                        self.store.enqueue_news_sweep(db, event)
                    db.execute('UPDATE tasks SET brief_published=1 WHERE id=? AND lease=?', (task['id'], task['lease']))
        # Failed/unknown requests are not silently repeated. An explicit retry
        # resumes the report; its eventual publication replaces the brief.
        if retryable:
            self._rewrite_news(task, reason)
        else:
            self._update(task, state=future_state, error=reason)

    def _step(self, task):
        self._require_task_started(task)
        phase = task['phase']
        if phase == 'execute':
            self.store.execute(task['id'], task['lease'])
            return
        if phase == 'publish':
            self.store.publish(task['id'], task['lease'])
            return
        role = 'director' if phase in ('action_review', 'news_review', 'director_planning', 'candidate_generate', 'recruitment_review') else 'news' if phase == 'news_write' else 'secretary' if phase in ('secretary_receive', 'secretary_report') else 'npc' if phase in ('npc_direct', 'npc_consult') else phase
        output = self._model(task, role)
        self._require_task_started(task)
        if output is None:
            if phase in ('news_write', 'news_review'):
                self._news_failure(task, '等待可用模型预算。', future_state='waiting_budget')
            else:
                self._update(task, state='waiting_budget', error='等待可用模型预算。')
            return False
        if phase == 'candidate_generate':
            self.store.complete_candidate_generation(task, output)
            return
        if phase == 'recruitment_review':
            self.store.complete_recruitment_review(task, output)
            return
        if phase == 'npc_consult':
            self.store.complete_consultation(task, output)
            return
        if phase == 'secretary_report':
            self.store.complete_personal_report(task, output)
            return
        if phase == 'director_planning':
            self.store.complete_director_planning(task, output)
            return
        if phase == 'admin':
            result = self.store.admin.execute(task, output)
            with self.store.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                active = db.execute("SELECT 1 FROM tasks WHERE id=? AND lease=? AND state='running'",
                                    (task['id'], task['lease'])).fetchone()
                if active:
                    self.store._message(db, task['actor_id'], 'assistant', result['message'], [], task['id'], 'admin', task['user_id'])
                    db.execute("UPDATE tasks SET state='completed',phase='done',message=?,draft=?,error='',lease=NULL,lease_until=NULL,updated_at=? WHERE id=? AND lease=?",
                               (result['message'], packed(result), int(time.time() * 1000), task['id'], task['lease']))
        elif phase == 'npc_direct':
            self.store.complete_direct(task, output)
        elif phase in ('secretary', 'secretary_receive', 'npc'):
            expected = {'kind', 'message', 'proposal'} if phase == 'npc' else {'kind', 'message', 'proposal', 'contact', 'secretaryPrompt'}
            call_id = task['id'] + ':' + task['phase'] + ':' + str(task['generation'])
            with self.store.connect() as db:
                source_input = db.execute('SELECT payload FROM model_call_inputs WHERE id=?', (call_id,)).fetchone()
                source_task = unpack(source_input['payload'], {}).get('task', {}) if source_input else {}
            assigned = phase == 'secretary' and source_task.get('playerTaskVersion') == 1
            if assigned:
                expected.add('workItem')
            fields(output, expected)
            text_value(output['message'], 6000)
            if output['kind'] not in (('chat', 'action', 'plan') if phase == 'npc' else ('chat', 'action', 'plan', 'contact', 'configure')):
                raise AccountError('指令类型无效。')
            proposal = output['proposal']
            contact, prompt = output.get('contact'), output.get('secretaryPrompt')
            if output['kind'] in ('chat', 'contact', 'configure') and proposal is not None or output['kind'] in ('action', 'plan') and proposal is None:
                raise AccountError('指令与提案不匹配。')
            if phase != 'npc':
                if phase == 'secretary_receive' and (output['kind'] != 'chat' or contact is not None or prompt is not None):
                    raise AccountError('来信只能由本人秘书转达，不能执行指令或修改提示词。')
                own_command = phase == 'secretary' and task['kind'] == 'command' and task['user_id']
                if (prompt is not None or output['kind'] in ('contact', 'configure')) and not own_command:
                    raise AccountError('此修改或联系必须由本人指令发起。')
                if prompt is not None:
                    text_value(prompt, 12000)
                if output['kind'] == 'configure' and prompt is None:
                    raise AccountError('请提供要保存的秘书提示词。')
                if output['kind'] == 'contact':
                    fields(contact, {'actorId', 'text'})
                    text_value(contact['actorId'], 256)
                    text_value(contact['text'], 8000)
                elif contact is not None:
                    raise AccountError('此回复不可附带联系操作。')
            if proposal:
                self.store.validate_proposal(proposal, task['actor_id'])
                with self.store.connect() as db:
                    proposal = self.store.normalize_related_entities(db, proposal, task['actor_id'])
                    self.store.validate_proposal(proposal, task['actor_id'], db)
                proposal = self.store.bind_proposal_snapshot(task, proposal)
            # All player plan follow-ups require a fresh approval, even if the model calls them actions.
            waiting = proposal and task['user_id'] and task['kind'] not in ('dialogue', 'npc_contact') and (output['kind'] == 'plan' or task['kind'] == 'plan_check')
            audience = unpack(task['audience'], []) or [task['actor_id']]
            if phase == 'npc' and task['event_id']:
                with self.store.connect() as db:
                    event = db.execute('SELECT * FROM events WHERE id=?', (task['event_id'],)).fetchone()
                    if event:
                        audience = unpack(event['participants'])
            with self.store.binding_guard(task['user_id'] if phase != 'npc' else None, task['actor_id']), self.store.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                self.store.require_started(db)
                active = db.execute("SELECT 1 FROM tasks WHERE id=? AND lease=? AND state='running'", (task['id'], task['lease'])).fetchone()
                if not active:
                    return
                if phase == 'npc' and db.execute('SELECT 1 FROM players WHERE actor_id=?', (task['actor_id'],)).fetchone():
                    self.store.retire_claimed_tasks(db, task['actor_id'])
                    self.store._reroute_communications(db, task['actor_id'])
                    return
                if phase != 'npc':
                    if not db.execute('SELECT 1 FROM players WHERE user_id=? AND actor_id=?', (task['user_id'], task['actor_id'])).fetchone():
                        db.execute("UPDATE tasks SET state='completed',phase='done',lease=NULL,lease_until=NULL WHERE id=?", (task['id'],))
                        self.store._reroute_communications(db, task['actor_id'])
                        return
                    item = output.get('workItem')
                    if item is not None and not isinstance(item, dict):
                        raise AccountError('任务归属格式无效。')
                    if assigned and output['kind'] in ('action', 'plan', 'contact') and item is None:
                        raise AccountError('实际办理须归入本人一件明确任务。')
                    if assigned and item is not None:
                        if output['kind'] in ('action', 'plan', 'contact') and item.get('needsInput'):
                            raise AccountError('可执行事务不能同时等待补充目标。')
                        if output['kind'] == 'configure':
                            raise AccountError('秘书偏好修改不计入任务。')
                    goal_id = self.store.assign_player_task(db, task, item, output['kind'] in ('action', 'plan', 'contact')) if assigned else task['player_task_id']
                    if not assigned and not goal_id and proposal:
                        goal_id = self.store.assign_player_task(db, task, {'id': None, 'title': task['text'][:240], 'needsInput': False})
                    if proposal and goal_id:
                        db.execute("""UPDATE tasks SET state='rejected',phase='done',error='办理方案已由后续沟通更新。',
                            updated_at=?,lease=NULL,lease_until=NULL WHERE player_task_id=? AND id!=? AND state='awaiting_player'
                            AND NOT EXISTS(SELECT 1 FROM events WHERE task_id=tasks.id)""", (int(time.time() * 1000), goal_id, task['id']))
                    if prompt is not None:
                        self.store._save_secretary_prompt(db, task['user_id'], prompt, task['id'])
                    if contact is not None:
                        self.store._communicate(db, task['actor_id'], contact['actorId'], contact['text'], task['id'], 'contact:' + task['id'])
                    if not proposal or not (task['workflow_revisions'] or task['workflow_step']):
                        self.store._message(db, task['actor_id'], 'secretary', output['message'], [task['actor_id']], task['id'], 'secretary', task['user_id'],
                                            'secretary:' + str(task['generation']) if task['generation'] else '')
                    if phase == 'secretary_receive' and task['communication_id']:
                        db.execute("UPDATE communications SET state='delivered' WHERE id=? AND delivery_task_id=?", (task['communication_id'], task['id']))
                else:
                    call_id = task['id'] + ':' + task['phase'] + ':' + str(task['generation'])
                    input_row = db.execute('SELECT payload FROM model_call_inputs WHERE id=?', (call_id,)).fetchone()
                    model_context = unpack(input_row['payload'], {}).get('context', {}) if input_row else {}
                    thought = task['kind'] == 'reaction' and not unpack(task['audience'], []) and not task['communication_id']
                    channel = 'npc_thought' if thought else 'npc_correspondence'
                    self.store._message(db, task['actor_id'], 'npc', output['message'], [task['actor_id']], task['id'], channel,
                                        step_key='npc:' + str(task['generation']) if task['generation'] else '')
                    direct_proposal = bool(proposal and any(mutation['type'] == 'message_send' for mutation in proposal['mutations']))
                    communication = db.execute('SELECT * FROM communications WHERE id=?', (task['communication_id'],)).fetchone() if task['communication_id'] else None
                    if communication and communication['delivery_task_id'] == task['id'] and communication['state'] != 'delivered':
                        if communication['reply_depth'] < 1 and not direct_proposal:
                            self.store._communicate(db, task['actor_id'], communication['sender_actor_id'], output['message'], task['id'], 'reply:' + task['id'], 1)
                        db.execute("UPDATE communications SET state='delivered' WHERE id=?", (communication['id'],))
                    elif not communication and not direct_proposal and not thought:
                        for recipient in audience:
                            if recipient != task['actor_id'] and db.execute('SELECT 1 FROM players WHERE actor_id=?', (recipient,)).fetchone():
                                self.store._communicate(db, task['actor_id'], recipient, output['message'], task['id'], 'reaction:' + task['id'] + ':' + recipient, 1)
                consultation = self.store.prepare_consultation(db, task, proposal) if proposal and not waiting and phase == 'secretary' and task['work_order_version'] else None
                db.execute('''UPDATE tasks SET message=?,proposal=?,request_draft=COALESCE(?,request_draft),state=?,phase=?,error='',lease=NULL,lease_until=NULL,updated_at=?,consultation=COALESCE(?,consultation)
                              WHERE id=? AND lease=?''',
                           (output['message'], packed(proposal) if proposal else None, packed(proposal) if proposal else None, 'awaiting_player' if waiting else 'queued' if proposal else 'completed',
                            'awaiting_plan' if waiting else 'npc_consult' if consultation else 'action_review' if proposal else 'done', int(time.time() * 1000), packed(consultation) if consultation else None, task['id'], task['lease']))
        elif phase in ('action_review', 'news_review'):
            expected = {'approved', 'requiresAdmin', 'reason', 'proposal'}
            call_id = task['id'] + ':' + task['phase'] + ':' + str(task['generation'])
            with self.store.connect() as db:
                source_input = db.execute('SELECT payload FROM model_call_inputs WHERE id=?', (call_id,)).fetchone()
                source_payload = unpack(source_input['payload'], {}) if source_input else {}
                source_context = source_payload.get('context', {})
            adjudicating = phase == 'action_review' and source_payload.get('task', {}).get('adjudicationPolicyVersion') == 1
            current_news_review = phase == 'news_review' and source_payload.get('task', {}).get('newsReviewVersion') == 1
            observing = phase == 'action_review' and source_payload.get('task', {}).get('publicObservationVersion') == 1
            if adjudicating and isinstance(output, dict) and 'adjudication' in output:
                output = dict(output, adjudication=self.store.normalize_adjudication(output['adjudication']))
            if phase == 'action_review':
                expected.update(('publishNews', 'newsValueReason'))
                if observing:expected.add('publicObservation')
                if 'feedback' in output:
                    expected.add('feedback')
                if adjudicating:
                    expected.add('adjudication')
                if 'intent' in unpack(task['proposal'], {}):
                    expected.add('resolution')
            elif current_news_review:
                expected.add('newsDisposition')
            fields(output, expected)
            if type(output['approved']) is not bool or type(output['requiresAdmin']) is not bool:
                raise AccountError('导演审核结构无效。')
            text_value(output['reason'], 4000, empty=True)
            if current_news_review:
                disposition = output['newsDisposition']
                if disposition not in ('publish', 'rewrite', 'cancel') or output['approved'] != (disposition == 'publish') or output['requiresAdmin'] or not output['reason'].strip():
                    raise AccountError('新闻审核须明确发布、修稿或结束报道及其理由。')
            if phase == 'action_review':
                if type(output['publishNews']) is not bool:
                    raise AccountError('新闻资格审核结构无效。')
                text_value(output['newsValueReason'], 1000)
            proposal = unpack(task['proposal'])
            feedback = None
            if phase == 'action_review':
                if 'feedback' in output:
                    with self.store.connect() as db:
                        feedback = self.store.validate_action_feedback(db, task, output['feedback'], output['approved'],
                                                                       (output.get('resolution') or {}).get('outcome'))
                        if task['work_order_version'] and feedback and feedback['disposition'] == 'continue' and not any(
                                effect['type'] in ('plan', 'commitment', 'project') for effect in (output.get('resolution') or {}).get('mutations', [])):
                            raise AccountError('日常准备与落实应合并办理；等待外部进展须保存明确计划或约定。')
                elif not output['approved']:
                    feedback = {'disposition': 'revise', 'reason': '当前做法尚未满足目标所需条件。',
                                'nextSteps': ['依据已知事实补全可行办法；需要本人决定时，说明具体缺项和选择。'], 'basisEventIds': []}
            bound_reference = source_payload.get('task', {}).get('proposalReferenceVersion') == 1 and output['proposal'] is None
            if phase == 'action_review' and output['approved'] and output['proposal'] != proposal and not bound_reference:
                raise AccountError('导演需审核同一提案，不可替换执行内容。')
            if phase == 'news_review' and output['proposal'] is not None:
                raise AccountError('新闻审核不得携带世界操作。')
            review_fields = {}
            adjudication_check = None
            if phase == 'action_review':
                resolution = output.get('resolution')
                if 'intent' in proposal:
                    if output['approved']:
                        with self.store.connect() as db:
                            self.store.validate_resolution(resolution, proposal, task['actor_id'], db)
                    elif resolution is not None:
                        raise AccountError('被拒绝的行动不能携带可执行裁定。')
                elif resolution is not None:
                    raise AccountError('旧行动合同不能携带额外裁定。')
                if adjudicating:
                    if output['approved']:
                        with self.store.connect() as db:
                            adjudication_check = self.store.validate_adjudication(db, output['adjudication'], task, proposal, resolution, source_context)
                    elif output['adjudication'] is not None:
                        raise AccountError('被拒绝的行动不能携带难度裁定。')
                publish_news = output['publishNews']
                public_observation = self.store.validate_public_observation(output.get('publicObservation'),output['approved'],proposal,(resolution or {}).get('summary',proposal['summary'])) if observing else None
                if public_observation or output['approved'] and proposal['visibility']=='public':
                    publish_news = True
                kinds = {mutation['type'] for mutation in (resolution or {}).get('mutations', proposal['mutations'])}
                if 'publication' in kinds and (not publish_news or (resolution or {}).get('outcome') == 'failure'):
                    raise AccountError('已实际发表的广告或公告必须由导演派发新闻；未发表时不能携带publication。')
                if 'message_send' in kinds:
                    if public_observation:raise AccountError('私人信件与公开现场须分开提交，不公开信件内容。')
                    publish_news = False
                review_fields = {'publish_news': 1 if publish_news else 0,
                                 'news_value_reason': public_observation['evidence'] if public_observation else output['newsValueReason'],
                                 'public_observation': packed(public_observation) if public_observation else None,
                                 'resolution': packed(resolution) if resolution is not None else None}
                if adjudicating:
                    review_fields['adjudication'] = packed(output['adjudication']) if output['adjudication'] is not None else None
                self.store.record_action_feedback(task, feedback, output['approved'], 'feedback' in output)
            if current_news_review and output['newsDisposition'] == 'cancel':
                self.store.finish_unneeded_news(task, output['reason'])
            elif phase == 'action_review' and explicit_admin_request(task) and not task['admin_approved']:
                self._update(task, state='awaiting_admin', error=output['reason'], **review_fields)
            elif output['requiresAdmin'] and not task['admin_approved']:
                if phase == 'news_review':
                    self._news_failure(task, output['reason'], retryable=True)
                elif (task['phase_repair_count'] if task['repair_phase'] == phase else 0) < contract_limit('maxRepairAttempts', 1):
                    self._update(task, state='queued', phase='action_review', generation=task['generation'] + 1,
                                 repair_count=task['repair_count'] + 1,
                                 repair_phase=phase, phase_repair_count=(task['phase_repair_count'] if task['repair_phase'] == phase else 0) + 1,
                                 error='本事项由总导演裁定。按现有事实给出成功、部分成功或失败及实际后果；requiresAdmin=false。' + output['reason'][:800])
                else:
                    self._update(task, state='rejected', error=output['reason'] or '总导演未能完成本次裁定，请重新提交行动。')
            elif not output['approved']:
                if phase == 'news_review':
                    self._news_failure(task, output['reason'], retryable=True)
                else:
                    if feedback['disposition'] == 'revise' and task['workflow_revisions'] < contract_limit('maxWorkflowRevisions', 3):
                        self._update(task, state='queued', phase='npc' if task['kind'] in ('reaction', 'dialogue', 'npc_contact') else 'secretary',
                                     proposal=None, request_draft=packed(proposal), resolution=None, adjudication=None, dependencies=None,
                                     workflow_revisions=task['workflow_revisions'] + 1,
                                     generation=task['generation'] + 1, error='原目标保持不变；根据裁定修订可行手段：' + output['reason'][:800])
                    else:
                        self._update(task, state='rejected', error=output['reason'])
            elif phase == 'action_review':
                call_id = task['id'] + ':' + task['phase'] + ':' + str(task['generation'])
                with self.store.connect() as db:
                    reviewed_call = db.execute('SELECT world_revision FROM model_calls WHERE id=?', (call_id,)).fetchone()
                    source_input = db.execute('SELECT payload FROM model_call_inputs WHERE id=?', (call_id,)).fetchone()
                    source_context = unpack(source_input['payload'], {}).get('context', {}) if source_input else {}
                reviewed_revision = reviewed_call['world_revision'] if reviewed_call else None
                dependencies = self.store.review_dependencies(source_context, proposal, output.get('resolution')) if source_context else None
                if adjudication_check is not None:
                    dependencies = dict(dependencies or {}, adjudicationEvidence=adjudication_check['evidence'])
                with self.store.connect() as db:
                    tick = db.execute('SELECT tick_ms FROM game_clock WHERE singleton=1').fetchone()[0]
                due_tick = tick + (output.get('resolution') or {}).get('durationMinutes', 0) * 60000
                self._update(task, state='queued', phase='execute', reviewed_revision=reviewed_revision,
                             dependencies=packed(dependencies) if dependencies is not None else None, available_tick=due_tick,
                             available_at=int(time.time() * 1000) + 2000 if due_tick > tick else 0,
                             error='', **review_fields)
            else:
                self.store.publish(task['id'], task['lease'])
        elif phase == 'news_write':
            with self.store.connect() as db:
                event = db.execute('SELECT * FROM events WHERE id=?', (task['event_id'],)).fetchone()
            self.store.validate_news(output, event)
            self._update(task, state='queued', phase='news_review', draft=packed(output), error='')
        else:
            raise AccountError('任务阶段无效。')


def attach_game(server, database=None, run_agent=None, owner_username='陆白', daily_budget_cny=None, start_worker=False, seed_path=None, budget_approval=None):
    server.game = GameStore(server.accounts, server.characters, database, owner_username, seed_path or getattr(server, 'game_seed_file', None))
    server.game_service = GameService(server.game, run_agent)
    if daily_budget_cny is not None:
        with server.game.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            amount = money(daily_budget_cny)
            if budget_approval is not None:
                if not isinstance(budget_approval, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,128}', budget_approval):
                    raise ValueError('Invalid budget approval identifier')
                marker = 'budget-approval:' + budget_approval
                if not db.execute('SELECT 1 FROM metadata WHERE key=?', (marker,)).fetchone():
                    db.execute("INSERT OR REPLACE INTO metadata VALUES ('daily_budget',?)", (str(amount),))
                    db.execute('INSERT INTO metadata VALUES (?,?)', (marker, str(amount)))
                    server.game._audit(db, {'id': 'system:budget-approval'}, 'budget-approval',
                                       {'approvalId': budget_approval, 'dailyBudgetCny': amount / 1000000.0,
                                        'source': 'explicit_startup_user_approval'})
            else:
                db.execute("INSERT OR IGNORE INTO metadata VALUES ('daily_budget',?)", (str(amount),))
    elif budget_approval is not None:
        raise ValueError('Budget approval requires an explicit daily budget')
    if start_worker:
        server.game_service.start()
    return server


class GameHandlerMixin:
    def handle_game(self):
        path = urlsplit(self.path).path.rstrip('/')
        if path != PREFIX and not path.startswith(PREFIX + '/'):
            return False
        self.close_connection = True
        try:
            user = self.current_account(required=True)
            store = self.server.game
            if self.command in ('GET', 'HEAD'):
                if path == PREFIX + '/bootstrap':
                    result = store.bootstrap(user)
                elif path == PREFIX + '/secretary':
                    result = {'secretary': store.secretary(user)}
                elif path == PREFIX + '/secretary/portrait':
                    self.account_response(200, store.secretary_portrait(user), mime='image/png')
                    return True
                elif path == PREFIX + '/news':
                    values = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                    if set(values) - {'after'} or len(values.get('after', [])) > 1:
                        raise AccountError('新闻游标无效。')
                    try:
                        after = int(values.get('after', ['0'])[0])
                    except ValueError:
                        raise AccountError('新闻游标无效。')
                    result = {'news': store.news(user, after)}
                elif path == PREFIX + '/tasks':
                    result = {'tasks': store.tasks(user)}
                elif path == PREFIX + '/map':
                    if urlsplit(self.path).query:raise AccountError('地图参数无效。')
                    result=store.map_scene(user)
                elif path == PREFIX + '/recruitment':
                    values = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                    if set(values) != {'placeId'} or len(values['placeId']) != 1:
                        raise AccountError('地点参数无效。')
                    result = store.recruitment_hall(user, values['placeId'][0])
                elif path == PREFIX + '/contacts':
                    if urlsplit(self.path).query:
                        raise AccountError('通讯录参数无效。')
                    result = store.contacts(user)
                elif path == PREFIX + '/conversation':
                    values = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                    if set(values) - {'actorId', 'before'} or len(values.get('actorId', [])) != 1 or len(values.get('before', [])) > 1:
                        raise AccountError('消息参数无效。')
                    try:
                        before = int(values['before'][0]) if 'before' in values else None
                    except ValueError:
                        raise AccountError('消息游标无效。')
                    result = store.conversation(user, values['actorId'][0], before)
                elif path == PREFIX + '/replays':
                    result = store.list_sessions(user)
                elif path.startswith(PREFIX + '/replays/'):
                    parts = path[len(PREFIX + '/replays/'):].split('/')
                    if len(parts) == 3 and parts[1] == 'assets':
                        self.account_response(200, store.replay_asset(user, parts[0], parts[2]), mime='image/png')
                        return True
                    if len(parts) == 3 and parts[1] == 'entries':
                        result = store.replay_entry(user, parts[0], parts[2])
                    elif len(parts) == 1:
                        result = store.replay_page(user, parts[0], parse_qs(urlsplit(self.path).query, keep_blank_values=True))
                    else:
                        raise AccountError('复盘不存在。', 404)
                elif path == PREFIX + '/admin/decisions':
                    result = {'tasks': store.tasks(user, True)}
                elif path == PREFIX + '/admin/image-browser':
                    result = store.image_browser_status(user)
                elif path.startswith(PREFIX + '/portraits/'):
                    self.account_response(200, store.portrait(user, path[len(PREFIX + '/portraits/'):]), mime='image/png')
                    return True
                else:
                    raise AccountError('接口不存在。', 404)
            elif self.command == 'POST':
                self.require_account_write()
                image_browser = path.startswith(PREFIX + '/admin/image-browser/')
                if image_browser:
                    store.require_owner(user)
                payload = self.read_account_json(maximum=12000000 if path == PREFIX + '/admin/image-browser/complete' else 3000000 if path == PREFIX + '/secretary' else 50000)
                self.server.accounts.throttle(('image-browser:' if image_browser else 'game:') + user['id'], 3600 if image_browser else 240, 3600)
                routes = {
                    '/admin/image-browser/poll': store.image_browser_poll,
                    '/admin/image-browser/sent': store.image_browser_sent,
                    '/admin/image-browser/complete': store.image_browser_complete,
                    '/admin/image-browser/error': store.image_browser_error,
                    '/join': store.join, '/secretary': store.secretary, '/command': store.command,
                    '/recruitment/visit': store.visit_recruitment_hall,
                    '/direct-message': store.direct_message, '/conversation/read': store.read_conversation,
                    '/conversation/retry': store.retry_conversation,
                    '/approve': store.decide, '/retry': lambda u, p: store.decide(u, p, retry=True),
                    '/admin/decisions': lambda u, p: store.decide(u, p, admin=True),
                    '/admin/config': store.configure, '/admin/resources': store.register_resource,
                    '/admin/start': store.start_game, '/admin/pause': store.pause_game,
                    '/admin/portraits/retry': store.retry_portrait,
                    '/admin/resume': store.resume_game, '/admin/end': store.end_game}
                operation = routes.get(path[len(PREFIX):])
                if not operation:
                    raise AccountError('接口不存在。', 404)
                result = operation(user, payload)
                if path == PREFIX + '/secretary':
                    result = {'secretary': result}
            else:
                raise AccountError('不支持此操作。', 405)
            self.account_response(200, result)
        except AccountError as exc:
            self.account_response(exc.status, {'error': str(exc)})
        except (sqlite3.Error, OSError):
            self.account_response(503, {'error': '游戏数据暂时不可用，请稍后重试。'})
        except (ValueError, TypeError):
            self.account_response(400, {'error': '请求格式无效。'})
        return True
