"""Source-backed projects, private considerations and a durable game clock.

This module schedules decisions. It never completes a project, grants authority,
transfers resources or speaks for another character merely because time passed.
"""
import hashlib
import json
import time

from auth import AccountError


TABLES = ('game_projects', 'game_commitments', 'game_institutions',
          'game_director_agenda', 'game_director_followup_audit', 'game_wakeups', 'game_progression_ops', 'game_task_sessions', 'game_clock_advances')
REVIEW_INTERVAL = 15 * 60 * 1000
REVIEW_WALL_COOLDOWN = 60 * 1000
PRIVATE_DELAY = 60 * 1000
PRIVATE_WALL_DELAY = 10 * 1000
MAX_TICK = 10 ** 12


def pack(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def load(value, default=None):
    return json.loads(value) if value else default


def get(value, key, default=None):
    return value[key] if key in value.keys() else default


def fail(message, status=400):
    raise AccountError(message, status)


def text(value, limit=4000, empty=False):
    if not isinstance(value, str) or '\0' in value or len(value) > limit or (not empty and not value.strip()):
        fail('事务文字字段无效。')


def integer(value, maximum=MAX_TICK):
    if type(value) is not int or not 0 <= value <= maximum:
        fail('事务数值字段无效。')


def identifiers(value, limit=12):
    if not isinstance(value, list) or len(value) > limit or any(not isinstance(v, str) or not v.strip() or '\0' in v or len(v) > 256 for v in value) or len(set(value)) != len(value):
        fail('事务人物或依赖范围无效。')


def amount_units(value):
    from game import money
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        fail('事务资源数值无效。')
    return money(value)


class GameProgressionMixin:
    @staticmethod
    def init_progression(db):
        db.executescript('''
            CREATE TABLE IF NOT EXISTS game_clock (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), session_id TEXT NOT NULL,
                tick_ms INTEGER NOT NULL DEFAULT 0, last_wall_ms INTEGER NOT NULL,
                next_review_tick INTEGER NOT NULL DEFAULT 900000, last_review_seq INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS game_projects (
                id TEXT PRIMARY KEY, session_id TEXT NOT NULL, actor_id TEXT NOT NULL REFERENCES actors(id),
                title TEXT NOT NULL, goal TEXT NOT NULL, stage TEXT NOT NULL,
                dependencies TEXT NOT NULL DEFAULT '[]', next_check_tick INTEGER,
                conditions TEXT NOT NULL DEFAULT '[]', authority TEXT NOT NULL DEFAULT '',
                visibility TEXT NOT NULL DEFAULT 'private', participants TEXT NOT NULL DEFAULT '[]',
                source_event_id TEXT, state TEXT NOT NULL DEFAULT 'active', revision INTEGER NOT NULL DEFAULT 0,
                source_task_id TEXT NOT NULL, initial_check INTEGER NOT NULL DEFAULT 1, updated_tick INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS game_commitments (
                id TEXT PRIMARY KEY, session_id TEXT NOT NULL, actor_id TEXT NOT NULL REFERENCES actors(id),
                title TEXT NOT NULL, text TEXT NOT NULL, counterparties TEXT NOT NULL DEFAULT '[]',
                next_check_tick INTEGER, conditions TEXT NOT NULL DEFAULT '[]', authority TEXT NOT NULL DEFAULT '',
                source_event_id TEXT, source_message_id INTEGER, state TEXT NOT NULL DEFAULT 'active',
                revision INTEGER NOT NULL DEFAULT 0, source_task_id TEXT NOT NULL,
                initial_check INTEGER NOT NULL DEFAULT 1, updated_tick INTEGER NOT NULL DEFAULT 0,
                UNIQUE(session_id,actor_id,source_message_id));
            CREATE TABLE IF NOT EXISTS game_institutions (
                id TEXT PRIMARY KEY, session_id TEXT NOT NULL, actor_id TEXT NOT NULL REFERENCES actors(id),
                name TEXT NOT NULL, authority TEXT NOT NULL, member_count INTEGER NOT NULL,
                resource_claims TEXT NOT NULL DEFAULT '[]', representatives TEXT NOT NULL DEFAULT '[]',
                source_event_id TEXT, visibility TEXT NOT NULL DEFAULT 'public', state TEXT NOT NULL DEFAULT 'active',
                revision INTEGER NOT NULL DEFAULT 0, source_task_id TEXT NOT NULL, updated_tick INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS game_director_agenda (
                id TEXT PRIMARY KEY, session_id TEXT NOT NULL, summary TEXT NOT NULL,
                source_event_ids TEXT NOT NULL, actor_ids TEXT NOT NULL, state TEXT NOT NULL,
                next_check_tick INTEGER, revision INTEGER NOT NULL DEFAULT 0, source_task_id TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS game_director_followup_audit (
                id TEXT PRIMARY KEY, session_id TEXT NOT NULL, source_task_id TEXT NOT NULL,
                actor_id TEXT NOT NULL, reason TEXT NOT NULL, source_event_ids TEXT NOT NULL,
                project_id TEXT, wakeup_id TEXT NOT NULL, created_tick INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS game_wakeups (
                id TEXT PRIMARY KEY, session_id TEXT NOT NULL, actor_id TEXT NOT NULL,
                source_kind TEXT NOT NULL, source_id TEXT NOT NULL, reason TEXT NOT NULL,
                event_id TEXT, task_id TEXT, state TEXT NOT NULL DEFAULT 'pending', created_tick INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS game_wakeups_pending ON game_wakeups(session_id,state,created_tick,id);
            CREATE TABLE IF NOT EXISTS game_progression_ops (
                task_id TEXT NOT NULL, mutation_index INTEGER NOT NULL, digest TEXT NOT NULL,
                result_id TEXT, session_id TEXT NOT NULL, PRIMARY KEY(task_id,mutation_index));
            CREATE TABLE IF NOT EXISTS game_task_sessions (task_id TEXT PRIMARY KEY, session_id TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS game_clock_advances (
                id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, source_task_id TEXT NOT NULL,
                from_tick INTEGER NOT NULL, target_tick INTEGER NOT NULL, created_at INTEGER NOT NULL,
                UNIQUE(session_id,source_task_id,target_tick));
        ''')
        columns = {row['name'] for row in db.execute('PRAGMA table_info(game_clock)')}
        for name in ('next_review_wall_ms', 'last_review_wall_ms', 'pending_review_seq'):
            if name not in columns:
                db.execute('ALTER TABLE game_clock ADD COLUMN ' + name + ' INTEGER NOT NULL DEFAULT 0')
        commitment_columns = {row['name'] for row in db.execute('PRAGMA table_info(game_commitments)')}
        if 'not_before_wall_ms' not in commitment_columns:
            db.execute('ALTER TABLE game_commitments ADD COLUMN not_before_wall_ms INTEGER NOT NULL DEFAULT 0')
        now = int(time.time() * 1000)
        db.execute("INSERT OR IGNORE INTO game_clock(singleton,session_id,last_wall_ms) VALUES (1,'prelude',?)", (now,))
        # Process downtime is not playing time. Each new store starts a new wall anchor.
        db.execute('UPDATE game_clock SET last_wall_ms=? WHERE singleton=1', (now,))

    _init_progression = init_progression

    @staticmethod
    def progression_anchor(db, now_ms=None):
        db.execute('UPDATE game_clock SET last_wall_ms=? WHERE singleton=1', (int(time.time() * 1000) if now_ms is None else now_ms,))

    def _progression_session(self, db):
        return self._game_status(db).get('sessionId') or 'prelude'

    def _progression_clock(self, db):
        row = db.execute('SELECT * FROM game_clock WHERE singleton=1').fetchone()
        return {'tick': row['tick_ms'], 'unit': 'millisecond', 'sessionId': row['session_id'],
                'running': self._game_status(db)['status'] == 'running'}

    def migrate_progression_session(self, db):
        """Attach a newly installed scheduler to the already open round once.

        Called after journal installation so upgrade work is part of that round's
        audit. A service restart of an existing clock never repeats opening work.
        """
        state = self._game_status(db)
        if not state['started'] or not state.get('sessionId'):
            return False
        clock = db.execute('SELECT session_id FROM game_clock WHERE singleton=1').fetchone()
        if clock['session_id'] == state['sessionId']:
            return False
        if clock['session_id'] != 'prelude':
            fail('游戏时钟与当前场次不一致，请恢复对应的游戏存档。', 503)
        self.start_progression(db, state['sessionId'])
        return True

    def start_progression(self, db, session_id):
        now = int(time.time() * 1000)
        db.execute('UPDATE game_clock SET session_id=?,tick_ms=0,last_wall_ms=?,next_review_tick=?,last_review_seq=0 WHERE singleton=1',
                   (session_id, now, REVIEW_INTERVAL))
        db.execute('UPDATE game_clock SET next_review_wall_ms=?,last_review_wall_ms=0,pending_review_seq=0 WHERE singleton=1', (now + REVIEW_INTERVAL,))
        for table in ('game_projects', 'game_commitments', 'game_institutions'):
            db.execute('UPDATE ' + table + " SET session_id=? WHERE session_id='prelude'", (session_id,))
        for table in ('game_projects', 'game_commitments'):
            db.execute('UPDATE ' + table + " SET initial_check=1 WHERE session_id=? AND state='active'", (session_id,))
        for plan in db.execute("SELECT * FROM plans WHERE state='active'").fetchall():
            self._schedule_progression(db, 'legacy-start:' + session_id + ':' + plan['id'], plan['actor_id'],
                                       'plan', plan['id'], '游戏开始，复核既有计划：' + plan['text'])
        self._scan_progression(db)

    def reset_progression(self, db, baseline):
        for table in TABLES:
            db.execute('DELETE FROM ' + table)
        for table in ('game_projects', 'game_commitments', 'game_institutions'):
            for item in baseline.get('game', {}).get(table, []):
                item = dict(item, session_id='prelude')
                if table != 'game_institutions':
                    item['initial_check'] = 1
                columns = list(item)
                db.execute('INSERT INTO ' + table + '(' + ','.join(columns) + ') VALUES (' + ','.join('?' for _ in columns) + ')', tuple(item[k] for k in columns))
        db.execute("UPDATE game_clock SET session_id='prelude',tick_ms=0,last_wall_ms=?,next_review_tick=?,last_review_seq=0 WHERE singleton=1",
                   (int(time.time() * 1000), REVIEW_INTERVAL))
        db.execute('UPDATE game_clock SET next_review_wall_ms=0,last_review_wall_ms=0,pending_review_seq=0 WHERE singleton=1')

    def progression_tick(self, db, now_ms=None, max_triggers=4):
        now = int(time.time() * 1000) if now_ms is None else now_ms
        state = self._game_status(db)
        clock = db.execute('SELECT * FROM game_clock WHERE singleton=1').fetchone()
        if state['status'] != 'running' or clock['session_id'] != state.get('sessionId'):
            self.progression_anchor(db, now)
            return 0
        elapsed = max(0, now - clock['last_wall_ms'])
        db.execute('UPDATE game_clock SET tick_ms=tick_ms+?,last_wall_ms=? WHERE singleton=1', (elapsed, now))
        self._scan_progression(db)
        current = db.execute('SELECT * FROM game_clock WHERE singleton=1').fetchone()
        if (now >= current['next_review_wall_ms'] and current['tick_ms'] >= current['next_review_tick']) or current['pending_review_seq'] > current['last_review_seq']:
            self._schedule_director_review(db, now_ms=now)
            db.execute('UPDATE game_clock SET next_review_tick=? WHERE singleton=1', (current['tick_ms'] + REVIEW_INTERVAL,))
        return self._dispatch_progression(db, max_triggers)

    def advance_progression_to(self, db, target_tick, source_task_id):
        """Advance only an already reviewed action, never an arbitrary future timer."""
        integer(target_tick)
        if self._game_status(db)['status'] != 'running':
            return False
        task = db.execute('SELECT * FROM tasks WHERE id=?', (source_task_id,)).fetchone()
        if not task or task['phase'] != 'execute' or task['state'] not in ('queued', 'running') or get(task, 'available_tick', 0) != target_tick:
            fail('游戏时间推进缺少已审核行动。', 403)
        if get(task, 'reviewed_revision') is None and not get(task, 'admin_approved', False):
            fail('游戏时间推进缺少导演审核。', 403)
        dependencies = load(get(task, 'dependencies'))
        if dependencies is not None:
            try:
                self.verify_dependencies(db, dependencies)
            except AccountError:
                # The service requeues stale actions for review. This lower-level
                # guard also protects direct callers from advancing stale time.
                return False
        elif get(task, 'reviewed_revision') != self.world_revision(db) and not get(task, 'admin_approved', False):
            return False
        if not db.execute('SELECT 1 FROM actors WHERE id=? AND active=1', (task['actor_id'],)).fetchone():
            return False
        if task['kind'] in ('command', 'plan_check') and get(task, 'user_id') and not db.execute('SELECT 1 FROM players WHERE user_id=? AND actor_id=?', (task['user_id'], task['actor_id'])).fetchone():
            return False
        if get(task, 'available_at', 0) > int(time.time() * 1000):
            return False
        session = self._progression_session(db)
        bound = db.execute('SELECT session_id FROM game_task_sessions WHERE task_id=?', (source_task_id,)).fetchone()
        if bound and bound['session_id'] != session:
            fail('游戏时间推进来源不属于当前场次。', 403)
        db.execute('INSERT OR IGNORE INTO game_task_sessions VALUES (?,?)', (source_task_id, session))
        tick = self._progression_clock(db)['tick']
        if target_tick <= tick:
            return False
        old = db.execute('SELECT 1 FROM game_clock_advances WHERE session_id=? AND source_task_id=? AND target_tick=?', (session, source_task_id, target_tick)).fetchone()
        if old:
            return False
        now = int(time.time() * 1000)
        db.execute('INSERT INTO game_clock_advances(session_id,source_task_id,from_tick,target_tick,created_at) VALUES (?,?,?,?,?)', (session, source_task_id, tick, target_tick, now))
        db.execute('UPDATE game_clock SET tick_ms=?,last_wall_ms=? WHERE singleton=1', (target_tick, now))
        self._scan_progression(db)
        self._dispatch_progression(db, 4)
        return True

    def progress_runtime(self, max_triggers=4, elapsed_ms=None):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            anchor = db.execute('SELECT last_wall_ms FROM game_clock WHERE singleton=1').fetchone()[0]
            return self.progression_tick(db, None if elapsed_ms is None else anchor + max(0, elapsed_ms), max_triggers)

    def validate_progression_mutation(self, db, task, mutation):
        if not isinstance(mutation, dict) or mutation.get('type') not in ('project', 'commitment', 'institution', 'plan_update'):
            return False
        kind = mutation['type']
        if kind == 'plan_update':
            required = {'type', 'planId', 'actorId', 'state', 'expectedRevision'}
            if not required <= mutation.keys() or set(mutation) - required - {'text'}:
                fail('计划更新字段无效。')
            if mutation['state'] not in ('active', 'completed', 'cancelled'):
                fail('计划状态无效。')
            text(mutation['planId'], 160)
            if 'text' in mutation:
                text(mutation['text'])
        else:
            create = {
                'project': {'title', 'goal', 'stage', 'dependencies', 'nextCheckTick', 'conditions', 'authority'},
                'commitment': {'title', 'text', 'counterpartyActorIds'},
                'institution': {'name', 'authority', 'memberCount', 'resourceClaims', 'representativeActorIds'}}[kind]
            optional = {
                'project': {'title', 'goal', 'stage', 'dependencies', 'nextCheckTick', 'conditions', 'authority', 'sourceEventId', 'visibility', 'participantActorIds'},
                'commitment': {'title', 'text', 'counterpartyActorIds', 'nextCheckTick', 'conditions', 'authority', 'sourceEventId', 'sourceMessageId'},
                'institution': {'name', 'authority', 'memberCount', 'resourceClaims', 'representativeActorIds', 'sourceEventId', 'visibility'}}[kind]
            required = {'type', 'op', 'actorId'}
            if not required <= mutation.keys() or set(mutation) - required - optional - {'id', 'expectedRevision', 'reason'}:
                fail('事务操作字段无效。')
            if mutation['op'] not in ('create', 'update', 'complete', 'cancel'):
                fail('事务操作无效。')
            if mutation['op'] == 'create':
                if not create <= mutation.keys() or 'id' in mutation or 'expectedRevision' in mutation:
                    fail('新增事务字段无效。')
            else:
                if not {'id', 'expectedRevision'} <= mutation.keys():
                    fail('事务更新缺少版本。')
                text(mutation['id'], 160)
                if mutation['op'] in ('complete', 'cancel') and set(mutation) - required - {'id', 'expectedRevision', 'reason'}:
                    fail('关闭事务不能同时改写内容。')
            for key, limit in (('title', 200), ('name', 200), ('goal', 4000), ('stage', 500), ('text', 4000), ('authority', 2000), ('reason', 1000), ('sourceEventId', 256)):
                if key in mutation:
                    text(mutation[key], limit, key in ('stage', 'authority'))
            for key, maximum in (('dependencies', 12), ('participantActorIds', 12), ('counterpartyActorIds', 3), ('representativeActorIds', 8)):
                if key in mutation:
                    identifiers(mutation[key], maximum)
            if 'nextCheckTick' in mutation and mutation['nextCheckTick'] is not None:
                integer(mutation['nextCheckTick'])
            if 'sourceMessageId' in mutation:
                value = mutation['sourceMessageId']
                if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 18:
                    value = int(value)
                integer(value, 2 ** 63 - 1)
            if 'visibility' in mutation and mutation['visibility'] not in ('public', 'private'):
                fail('事务可见范围无效。')
            if 'memberCount' in mutation:
                integer(mutation['memberCount'], 10 ** 9)
            if 'resourceClaims' in mutation:
                claims = mutation['resourceClaims']
                if not isinstance(claims, list) or len(claims) > 30:
                    fail('机构资源引用数量无效。')
                keys = set()
                for claim in claims:
                    if not isinstance(claim, dict) or set(claim) != {'actorId', 'resource', 'amount'}:
                        fail('机构资源引用字段无效。')
                    text(claim['actorId'], 160)
                    text(claim['resource'], 160)
                    amount_units(claim['amount'])
                    key = (claim['actorId'], claim['resource'])
                    if key in keys:
                        fail('机构资源引用重复。')
                    keys.add(key)
            if 'conditions' in mutation:
                self._validate_progression_conditions(mutation['conditions'])
        text(mutation['actorId'], 160)
        if 'expectedRevision' in mutation:
            integer(mutation['expectedRevision'])
        if db is None:
            return True
        self._validate_progression_authority(db, task, mutation)
        return True

    @staticmethod
    def _validate_progression_conditions(conditions):
        if not isinstance(conditions, list) or len(conditions) > 8:
            fail('事务检查条件数量无效。')
        schemas = {'event_actor': {'kind', 'actorId'}, 'event_place': {'kind', 'placeId'},
                   'event_keyword': {'kind', 'query'}, 'resource_at_least': {'kind', 'actorId', 'resource', 'amount'},
                   'project_state': {'kind', 'projectId', 'state'}}
        for condition in conditions:
            if not isinstance(condition, dict) or condition.get('kind') not in schemas or set(condition) != schemas[condition['kind']]:
                fail('事务检查条件字段无效。')
            for key, value in condition.items():
                if key == 'amount':
                    amount_units(value)
                else:
                    text(value, 300 if key == 'query' else 256)
            if condition['kind'] == 'project_state' and condition['state'] not in ('active', 'completed', 'cancelled'):
                fail('事务依赖状态无效。')

    def _validate_progression_authority(self, db, task, mutation):
        from game import NeedsDecision
        actor = mutation['actorId']
        admin = bool(get(task, 'admin_approved', False))
        if not db.execute('SELECT 1 FROM actors WHERE id=? AND active=1', (actor,)).fetchone():
            raise NeedsDecision('事务人物尚未登场。')
        if actor != task['actor_id'] and not admin:
            raise NeedsDecision('只能维护本人事务。')
        session = self._progression_session(db)
        if mutation['type'] == 'plan_update':
            row = db.execute('SELECT * FROM plans WHERE id=?', (mutation['planId'],)).fetchone()
        elif mutation['op'] != 'create':
            row = db.execute('SELECT * FROM game_' + mutation['type'] + 's WHERE id=? AND session_id=?', (mutation['id'], session)).fetchone()
        else:
            row = None
        if mutation['type'] == 'plan_update' or mutation.get('op') != 'create':
            if not row or row['actor_id'] != actor:
                raise NeedsDecision('事务不存在或不属于本人。')
            if row['revision'] != mutation['expectedRevision']:
                raise NeedsDecision('事务版本已更新，请重新核对。', 409)
            if row['state'] in ('completed', 'cancelled') and (mutation.get('op') == 'update' or mutation.get('state') == 'active'):
                raise NeedsDecision('已关闭事务不能自动重新启动。')
        source = mutation.get('sourceEventId')
        if mutation['type'] == 'institution' and not source and row is not None:
            source = row['source_event_id']
        if mutation['type'] == 'institution' and not admin and not source:
            raise NeedsDecision('机构职权与代表须引用已经发生的授权或成立事件。')
        if source and not self.event_known(db, source, actor):
            raise NeedsDecision('事务来源不在本人物知情范围内。')
        if 'sourceMessageId' in mutation:
            message = db.execute('SELECT * FROM direct_messages WHERE id=?', (mutation['sourceMessageId'],)).fetchone()
            if not message or actor not in (message['sender_actor_id'], message['recipient_actor_id']):
                raise NeedsDecision('私人事项只能引用本人参与的通信。')
        for key in ('participantActorIds', 'counterpartyActorIds', 'representativeActorIds'):
            for other in mutation.get(key, []):
                if not db.execute('SELECT 1 FROM actors WHERE id=? AND active=1', (other,)).fetchone() or (other != actor and not admin and not self.knows_actor(db, actor, other)):
                    raise NeedsDecision('事务涉及尚无接触依据的人物。')
        if mutation.get('participantActorIds') and not admin:
            participants = set(load(self.event_known(db, source, actor)['participants'], [])) if source else {actor}
            if not set(mutation['participantActorIds']) <= participants:
                raise NeedsDecision('共同事项需要各参与人实际知情的来源。')
        for dependency in mutation.get('dependencies', []):
            row = db.execute('SELECT * FROM game_projects WHERE id=? AND session_id=?', (dependency, session)).fetchone()
            if not row or not self._progression_visible(row, actor):
                raise NeedsDecision('项目依赖不存在或不在本人知情范围。')
            if dependency == mutation.get('id') or self._project_depends_on(db, dependency, mutation.get('id')):
                fail('项目依赖不能形成循环。')
        for condition in mutation.get('conditions', []):
            if condition['kind'] == 'event_actor' and condition['actorId'] != actor and not admin and not self.knows_actor(db, actor, condition['actorId']):
                raise NeedsDecision('事件关注人物尚不相识。')
            if condition['kind'] == 'event_place' and condition['placeId'] not in self.characters.places:
                fail('事件关注地点不存在。')
            if condition['kind'] == 'project_state':
                row = db.execute('SELECT * FROM game_projects WHERE id=? AND session_id=?', (condition['projectId'], session)).fetchone()
                if not row or not self._progression_visible(row, actor):
                    raise NeedsDecision('检查条件的项目不可知。')

    @staticmethod
    def _progression_visible(row, actor):
        return row['actor_id'] == actor or get(row, 'visibility') == 'public' or actor in load(get(row, 'participants'), [])

    def _project_depends_on(self, db, identity, target, visited=None):
        if target is None:
            return False
        visited = set() if visited is None else visited
        if identity in visited:
            return False
        visited.add(identity)
        row = db.execute('SELECT dependencies FROM game_projects WHERE id=?', (identity,)).fetchone()
        return bool(row and any(item == target or self._project_depends_on(db, item, target, visited) for item in load(row['dependencies'], [])))

    def execute_progression_mutation(self, db, task, mutation, event_id=None, index=0):
        if not isinstance(mutation, dict) or mutation.get('type') not in ('project', 'commitment', 'institution', 'plan_update'):
            return False
        session = self._progression_session(db)
        digest = hashlib.sha256(pack(mutation).encode()).hexdigest()
        old = db.execute('SELECT * FROM game_progression_ops WHERE task_id=? AND mutation_index=?', (task['id'], index)).fetchone()
        if old:
            if old['digest'] != digest or old['session_id'] != session:
                fail('同一事务执行标识不能对应不同内容。', 409)
            return True
        self.validate_progression_mutation(db, task, mutation)
        kind, actor = mutation['type'], mutation['actorId']
        tick = db.execute('SELECT tick_ms FROM game_clock WHERE singleton=1').fetchone()[0]
        if kind == 'plan_update':
            identity = mutation['planId']
            db.execute('UPDATE plans SET state=?,text=COALESCE(?,text),revision=revision+1 WHERE id=?', (mutation['state'], mutation.get('text'), identity))
            if mutation['state'] != 'active':
                db.execute("""UPDATE tasks SET state='rejected',phase='done',error='对应事项已关闭。',lease=NULL,lease_until=NULL,generation=generation+1
                    WHERE id!=? AND state IN ('queued','running','waiting_budget','awaiting_player','awaiting_admin') AND
                    (trigger_key LIKE ? OR id IN (SELECT task_id FROM game_wakeups WHERE source_id=? AND session_id=?))""",
                           (task['id'], 'plan:' + identity + ':%', identity, session))
                db.execute("UPDATE game_wakeups SET state='cancelled' WHERE source_id=? AND session_id=?", (identity, session))
        else:
            identity = mutation.get('id') or kind + '-' + hashlib.sha256((task['id'] + ':' + str(index)).encode()).hexdigest()[:32]
            table = 'game_' + kind + 's'
            if mutation['op'] == 'create':
                if kind == 'project':
                    db.execute('''INSERT INTO game_projects(id,session_id,actor_id,title,goal,stage,dependencies,next_check_tick,conditions,authority,visibility,participants,source_event_id,source_task_id,updated_tick)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''', (identity, session, actor, mutation['title'], mutation['goal'], mutation['stage'], pack(mutation['dependencies']), mutation['nextCheckTick'], pack(mutation['conditions']), mutation['authority'], mutation.get('visibility', 'private'), pack(list(dict.fromkeys([actor] + mutation.get('participantActorIds', [])))), mutation.get('sourceEventId', event_id), task['id'], tick))
                elif kind == 'commitment':
                    db.execute('''INSERT INTO game_commitments(id,session_id,actor_id,title,text,counterparties,next_check_tick,conditions,authority,source_event_id,source_message_id,source_task_id,updated_tick)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)''', (identity, session, actor, mutation['title'], mutation['text'], pack(mutation['counterpartyActorIds']), mutation.get('nextCheckTick'), pack(mutation.get('conditions', [])), mutation.get('authority', ''), mutation.get('sourceEventId', event_id), mutation.get('sourceMessageId'), task['id'], tick))
                else:
                    db.execute('''INSERT INTO game_institutions(id,session_id,actor_id,name,authority,member_count,resource_claims,representatives,source_event_id,visibility,source_task_id,updated_tick)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)''', (identity, session, actor, mutation['name'], mutation['authority'], mutation['memberCount'], pack(mutation['resourceClaims']), pack(mutation['representativeActorIds']), mutation.get('sourceEventId', event_id), mutation.get('visibility', 'public'), task['id'], tick))
            elif mutation['op'] in ('complete', 'cancel'):
                db.execute('UPDATE ' + table + ' SET state=?,revision=revision+1,updated_tick=? WHERE id=?', ('completed' if mutation['op'] == 'complete' else 'cancelled', tick, identity))
                db.execute("""UPDATE tasks SET state='rejected',phase='done',error='对应事项已关闭。',lease=NULL,lease_until=NULL,generation=generation+1
                    WHERE id!=? AND state IN ('queued','running','waiting_budget','awaiting_player','awaiting_admin') AND id IN
                    (SELECT task_id FROM game_wakeups WHERE session_id=? AND source_id=? AND state='queued')""", (task['id'], session, identity))
                db.execute("UPDATE game_wakeups SET state='cancelled' WHERE session_id=? AND source_id=? AND state IN ('pending','queued')", (session, identity))
            else:
                mapping = {'title': 'title', 'goal': 'goal', 'stage': 'stage', 'dependencies': 'dependencies', 'nextCheckTick': 'next_check_tick', 'conditions': 'conditions', 'authority': 'authority', 'sourceEventId': 'source_event_id', 'visibility': 'visibility', 'participantActorIds': 'participants', 'text': 'text', 'counterpartyActorIds': 'counterparties', 'sourceMessageId': 'source_message_id', 'name': 'name', 'memberCount': 'member_count', 'resourceClaims': 'resource_claims', 'representativeActorIds': 'representatives'}
                json_keys = {'dependencies', 'conditions', 'participantActorIds', 'counterpartyActorIds', 'resourceClaims', 'representativeActorIds'}
                assignments, values = [], []
                for key, column in mapping.items():
                    if key in mutation:
                        assignments.append(column + '=?')
                        values.append(pack(mutation[key]) if key in json_keys else mutation[key])
                if not assignments:
                    fail('事务更新没有内容。')
                db.execute('UPDATE ' + table + ' SET ' + ','.join(assignments) + ',revision=revision+1,updated_tick=? WHERE id=?', (*values, tick, identity))
        if kind in ('project', 'commitment') and mutation.get('op') == 'create':
            # Starting a round performs an initial review. Creating a new intention
            # during play waits for its actual condition or requested check time.
            db.execute('UPDATE game_' + kind + 's SET initial_check=0 WHERE id=?', (identity,))
        db.execute('INSERT INTO game_progression_ops VALUES (?,?,?,?,?)', (task['id'], index, digest, identity, session))
        return True

    def register_private_consideration(self, db, actor_id, source_message_id, counterpart_id, text_value):
        """Recall a conversation once, then decide later; a message is not authority."""
        if self._game_status(db)['status'] != 'running':
            return None
        message = db.execute('SELECT * FROM direct_messages WHERE id=?', (source_message_id,)).fetchone()
        if not message or {actor_id, counterpart_id} != {message['sender_actor_id'], message['recipient_actor_id']}:
            fail('待考虑事项的通信来源无效。', 403)
        # A follow-up's own conversational effect must not create a fresh timer.
        source_task = db.execute('SELECT trigger_key FROM tasks WHERE id=?', (message['source_task_id'],)).fetchone() if message['source_task_id'] else None
        if source_task and (source_task['trigger_key'] or '').startswith('progression:'):
            return None
        session = self._progression_session(db)
        identity = 'consideration-' + hashlib.sha256((session + ':' + actor_id + ':' + str(source_message_id)).encode()).hexdigest()[:32]
        tick = db.execute('SELECT tick_ms FROM game_clock WHERE singleton=1').fetchone()[0]
        text(text_value, 4000)
        db.execute('''INSERT OR IGNORE INTO game_commitments(id,session_id,actor_id,title,text,counterparties,next_check_tick,source_message_id,source_task_id,initial_check,updated_tick,not_before_wall_ms)
            VALUES (?,?,?,?,?,?,?,?,?,0,?,?)''', (identity, session, actor_id, '待考虑的交谈', text_value, pack([counterpart_id]), tick + PRIVATE_DELAY, source_message_id, message['delivery_task_id'] or message['source_task_id'] or 'message:' + str(source_message_id), tick, int(time.time() * 1000) + PRIVATE_WALL_DELAY))
        return db.execute('SELECT id FROM game_commitments WHERE session_id=? AND actor_id=? AND source_message_id=?', (session, actor_id, source_message_id)).fetchone()['id']

    def institution_representatives(self, db, actor_id, director=False):
        """Reuse only already active, reachable people; looking never awakens them."""
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='game_institutions'").fetchone():
            return []
        result = []
        for row in db.execute("SELECT * FROM game_institutions WHERE session_id=? AND state='active' ORDER BY id", (self._progression_session(db),)):
            if not director and row['visibility'] != 'public' and row['actor_id'] != actor_id and actor_id not in load(row['representatives'], []):
                continue
            for identity in load(row['representatives'], []):
                actor = db.execute('SELECT * FROM actors WHERE id=? AND active=1', (identity,)).fetchone()
                if not actor or not director and identity != actor_id and not self.knows_actor(db, actor_id, identity):
                    continue
                result.append({'actorId': identity, 'name': actor['name'], 'locationId': actor['location_id'],
                               'institutionId': row['id'], 'institutionName': row['name'], 'authority': row['authority'],
                               'memberCount': row['member_count']})
        return result

    def _schedule_progression(self, db, key, actor_id, kind, identity, reason, event_id=None):
        session = self._progression_session(db)
        tick = db.execute('SELECT tick_ms FROM game_clock WHERE singleton=1').fetchone()[0]
        db.execute('INSERT OR IGNORE INTO game_wakeups(id,session_id,actor_id,source_kind,source_id,reason,event_id,created_tick) VALUES (?,?,?,?,?,?,?,?)',
                   (key, session, actor_id, kind, identity, reason[:4000], event_id, tick))

    def _dependencies_ready(self, db, row):
        return all(db.execute("SELECT 1 FROM game_projects WHERE id=? AND session_id=? AND state='completed'", (item, row['session_id'])).fetchone() for item in load(get(row, 'dependencies'), []))

    def _condition_matches(self, db, actor_id, condition, event=None):
        kind = condition['kind']
        if kind == 'resource_at_least':
            # Legacy numerical triggers no longer impose a threshold. Wake the
            # owner for factual assessment without completing the project.
            return True
        if kind == 'project_state':
            row = db.execute('SELECT * FROM game_projects WHERE id=? AND session_id=?', (condition['projectId'], self._progression_session(db))).fetchone()
            return bool(row and self._progression_visible(row, actor_id) and row['state'] == condition['state'])
        if not event or not self.event_known(db, event['id'], actor_id):
            return False
        if kind == 'event_actor':
            return condition['actorId'] in set(load(event['participants'], []) + load(event['related'], []) + [event['actor_id']])
        if kind == 'event_keyword':
            return condition['query'].casefold() in event['summary'].casefold()
        if kind == 'event_place':
            return any(item.get('locationId') == condition['placeId'] for item in load(event['mutations'], []))
        return False

    def _scan_progression(self, db, event=None):
        if self._game_status(db)['status'] != 'running':
            return
        session, tick = self._progression_session(db), self._progression_clock(db)['tick']
        parent_source = None
        if event:
            parent_source = db.execute('SELECT source_id FROM game_wakeups WHERE task_id=?', (event['task_id'],)).fetchone()
        for kind in ('project', 'commitment'):
            for row in db.execute('SELECT * FROM game_' + kind + "s WHERE session_id=? AND state='active' ORDER BY updated_tick,id", (session,)).fetchall():
                if kind == 'commitment' and row['not_before_wall_ms'] > int(time.time() * 1000):
                    continue
                if not self._dependencies_ready(db, row):
                    continue
                initial = row['initial_check']
                due = row['next_check_tick'] is not None and row['next_check_tick'] <= tick
                conditions = load(row['conditions'], [])
                matched = [index for index, condition in enumerate(conditions) if self._condition_matches(db, row['actor_id'], condition, event)]
                if parent_source and parent_source['source_id'] == row['id']:
                    # A review cannot immediately schedule the same review again.
                    matched = []
                if not (initial or due or matched):
                    continue
                # Non-event conditions fire once per revision; event conditions once per event.
                event_condition = any(conditions[index]['kind'].startswith('event_') for index in matched)
                suffix = ('event:' + event['id']) if event and event_condition else 'revision:' + str(row['revision'])
                self._schedule_progression(db, 'item:' + session + ':' + row['id'] + ':' + suffix, row['actor_id'], kind, row['id'],
                                           ('核对项目进度：' if kind == 'project' else '考虑尚未处理的约定：') + row['title'], event['id'] if event and matched else None)
                if initial or due:
                    db.execute('UPDATE game_' + kind + 's SET initial_check=0,next_check_tick=CASE WHEN next_check_tick<=? THEN NULL ELSE next_check_tick END WHERE id=?', (tick, row['id']))

    def _dispatch_progression(self, db, max_triggers=4):
        if self._game_status(db)['status'] != 'running':
            return 0
        maximum = min(4, max(0, max_triggers))
        session, count = self._progression_session(db), 0
        for row in db.execute("SELECT * FROM game_wakeups WHERE session_id=? AND state='pending' ORDER BY created_tick,id LIMIT 100", (session,)).fetchall():
            if count >= maximum:
                break
            actor = db.execute('SELECT * FROM actors WHERE id=? AND active=1', (row['actor_id'],)).fetchone()
            if not actor or row['event_id'] and not self.event_known(db, row['event_id'], row['actor_id']):
                db.execute("UPDATE game_wakeups SET state='cancelled' WHERE id=?", (row['id'],))
                continue
            player = db.execute('SELECT user_id FROM players WHERE actor_id=?', (row['actor_id'],)).fetchone()
            if db.execute("SELECT 1 FROM tasks WHERE actor_id=? AND trigger_key LIKE 'progression:%' AND state IN ('queued','running','waiting_budget','awaiting_player','awaiting_admin')", (row['actor_id'],)).fetchone():
                continue
            task = self._new_task(db, row['actor_id'], row['reason'] + '。结合当前事实决定是否继续；意图与交谈不等于已经执行。',
                                  'plan_check' if player else 'reaction', player['user_id'] if player else None,
                                  'progression:' + row['id'], row['event_id'])
            self.link_followup_player_task(db, task, row['source_kind'], row['source_id'])
            db.execute('INSERT OR IGNORE INTO game_task_sessions VALUES (?,?)', (task['id'], session))
            db.execute("UPDATE game_wakeups SET state='queued',task_id=? WHERE id=?", (task['id'], row['id']))
            count += 1
        return count

    def record_progression_event(self, db, event, max_triggers=4):
        if self._game_status(db)['status'] != 'running':
            return 0
        mutations = load(event['mutations'], [])
        # Internal notes, routine movement and messages are not fresh consequences.
        material = any(item['type'] in ('resource_transfer', 'status', 'institution', 'npc_create', 'npc_awaken', 'publication') for item in mutations)
        self._scan_progression(db, event if material else None)
        major = any(item['type'] in ('resource_transfer', 'institution') or item['type'] == 'status' and item.get('actorId') != event['actor_id'] for item in mutations)
        if major and event['visibility'] == 'public' and get(event, 'publish_news', False):
            self._schedule_director_review(db, event)
        return self._dispatch_progression(db, max_triggers)

    def _schedule_director_review(self, db, event=None, now_ms=None):
        session = self._progression_session(db)
        now = int(time.time() * 1000) if now_ms is None else now_ms
        if event:
            db.execute('UPDATE game_clock SET pending_review_seq=MAX(pending_review_seq,?) WHERE singleton=1', (event['seq'],))
        if db.execute("SELECT 1 FROM tasks t JOIN game_task_sessions s ON t.id=s.task_id WHERE s.session_id=? AND t.kind='director_planning' AND t.state IN ('queued','running','waiting_budget')", (session,)).fetchone():
            return
        clock = db.execute('SELECT * FROM game_clock WHERE singleton=1').fetchone()
        if now < clock['last_review_wall_ms'] + REVIEW_WALL_COOLDOWN:
            return
        latest = db.execute('SELECT * FROM events ORDER BY seq DESC LIMIT 1').fetchone()
        if not latest or latest['seq'] <= clock['last_review_seq'] and not db.execute("SELECT 1 FROM game_director_agenda WHERE session_id=? AND state='open' AND next_check_tick<=?", (session, clock['tick_ms'])).fetchone():
            return
        container = db.execute('SELECT id FROM actors WHERE active=1 ORDER BY id LIMIT 1').fetchone()
        if not container:
            return
        key = 'director-planning:' + session + ':' + (event['id'] if event else 'tick:' + str(clock['tick_ms'] // REVIEW_INTERVAL))
        task = self._new_task(db, container['id'], '复查既有事件与长期事项，指出有来源且尚未处理的后续；保持人物原有目标。', 'director_planning', trigger_key=key)
        db.execute("UPDATE tasks SET phase='director_planning' WHERE id=?", (task['id'],))
        db.execute('INSERT OR IGNORE INTO game_task_sessions VALUES (?,?)', (task['id'], session))

    def _project_record(self, db, row, full=True):
        result = {'id': row['id'], 'actorId': row['actor_id'], 'title': row['title'], 'goal': row['goal'],
                  'stage': row['stage'], 'state': row['state'], 'revision': row['revision'],
                  'dependencies': load(row['dependencies'], []), 'sourceEventId': row['source_event_id'],
                  'participantActorIds': load(row['participants'], []), 'visibility': row['visibility']}
        if full:
            result.update(nextCheckTick=row['next_check_tick'], conditions=load(row['conditions'], []), authority=row['authority'])
        return result

    def progression_archive(self, db, task, role):
        actor, director = task['actor_id'], role in ('director', 'admin')
        session = self._progression_session(db)
        projects = [self._project_record(db, row, director or row['actor_id'] == actor) for row in db.execute('SELECT * FROM game_projects WHERE session_id=?', (session,)) if director or self._progression_visible(row, actor)]
        affairs = []
        # Direct outward dialogue never receives private task notes, including its own.
        direct = get(task, 'kind') in ('direct_dialogue', 'dialogue', 'npc_contact') or bool(get(task, 'audience', '[]') not in ('[]', None))
        for row in db.execute('SELECT * FROM game_commitments WHERE session_id=?', (session,)):
            if (director or row['actor_id'] == actor) and not (direct and not director):
                affairs.append({'id': row['id'], 'actorId': row['actor_id'], 'title': row['title'], 'text': row['text'],
                                'counterpartyActorIds': load(row['counterparties'], []), 'state': row['state'], 'revision': row['revision'],
                                'nextCheckTick': row['next_check_tick'], 'conditions': load(row['conditions'], []),
                                'authority': row['authority'], 'sourceEventId': row['source_event_id'], 'sourceMessageId': row['source_message_id'],
                                'sourceKind': 'untrusted_character_statement' if row['source_message_id'] is not None else 'own_intention'})
        institutions = []
        for row in db.execute('SELECT * FROM game_institutions WHERE session_id=?', (session,)):
            if not director and row['actor_id'] != actor and row['visibility'] != 'public' and actor not in load(row['representatives'], []):
                continue
            institutions.append({'id': row['id'], 'actorId': row['actor_id'], 'name': row['name'], 'authority': row['authority'],
                                 'memberCount': row['member_count'], 'resourceClaims': [], 'representativeActorIds': load(row['representatives'], []),
                                 'state': row['state'], 'revision': row['revision'], 'sourceEventId': row['source_event_id']})
        story = [{'id': row['id'], 'summary': row['summary'], 'sourceEventIds': load(row['source_event_ids'], []),
                  'actorIds': load(row['actor_ids'], []), 'status': row['state'], 'nextCheckTick': row['next_check_tick'],
                  'revision': row['revision']} for row in db.execute('SELECT * FROM game_director_agenda WHERE session_id=?', (session,))] if director else []
        return {'projects': projects, 'affairs': affairs, 'story': story, 'institutions': institutions}

    def progression_context(self, db, task, role):
        archive = self.progression_archive(db, task, role)
        # The complete records remain queryable through the role archive; initial
        # context carries a bounded working set with explicit counts.
        active_first = lambda items: sorted(items, key=lambda item: (item.get('state', item.get('status')) not in ('active', 'open'), item.get('id', '')))
        return {'logicalClock': self._progression_clock(db), 'projects': active_first(archive['projects'])[:12],
                'privateConsiderations': active_first(archive['affairs'])[:12], 'institutions': active_first(archive['institutions'])[:12],
                'progressionSummary': {key: {'total': len(items), 'inContext': min(len(items), 8 if key == 'story' else 12)} for key, items in archive.items()},
                **({'directorAgenda': active_first(archive['story'])[:8]} if role in ('director', 'admin') else {})}

    def director_planning_context(self, db, task=None):
        task = task or {'actor_id': '', 'kind': 'director_planning'}
        result = self.progression_context(db, task, 'director')
        events = []
        for row in db.execute('SELECT * FROM events ORDER BY seq DESC LIMIT 12'):
            value = self.event_public(row)
            if len(value['summary']) > 1200:
                value.update(summary=value['summary'][:1200], summaryTruncated=True)
            events.append(value)
        result.update(worldRevision=self.world_revision(db), planning=True,
                      events=events,
                      planningLimits={'maxAgenda': 8, 'maxFollowups': 4, 'sourcesRequired': True, 'noWorldMutations': True})
        return result

    def complete_director_planning(self, task, output):
        if not isinstance(output, dict) or set(output) != {'agenda', 'followups', 'nextReviewTick'}:
            fail('导演规划结果字段无效。')
        if not isinstance(output['agenda'], list) or len(output['agenda']) > 8 or not isinstance(output['followups'], list) or len(output['followups']) > 4:
            fail('导演规划数量无效。')
        if output['nextReviewTick'] is not None:
            integer(output['nextReviewTick'])
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self.require_started(db)
            current = db.execute('SELECT * FROM tasks WHERE id=?', (task['id'],)).fetchone()
            session = self._progression_session(db)
            bound = db.execute('SELECT session_id FROM game_task_sessions WHERE task_id=?', (task['id'],)).fetchone()
            if not current or not bound or bound['session_id'] != session or current['kind'] != 'director_planning' or current['state'] != 'running' or current['lease'] != task['lease']:
                fail('导演规划执行权已更新。', 409)
            tick = self._progression_clock(db)['tick']
            validated_agenda, validated_followups = [], []
            for index, item in enumerate(output['agenda']):
                required, optional = {'summary', 'sourceEventIds', 'actorIds', 'status'}, {'id', 'nextCheckTick'}
                if not isinstance(item, dict) or not required <= item.keys() or set(item) - required - optional or item['status'] not in ('open', 'closed'):
                    fail('导演议题字段无效。')
                text(item['summary'])
                identifiers(item['actorIds'], 8)
                self._validate_planning_sources(db, item['sourceEventIds'])
                for actor in item['actorIds']:
                    if not db.execute('SELECT 1 FROM actors WHERE id=? AND active=1', (actor,)).fetchone():
                        fail('导演议题涉及尚未登场的人物。')
                if item.get('nextCheckTick') is not None:
                    integer(item['nextCheckTick'])
                    if item['nextCheckTick'] <= tick:
                        fail('导演下次检查时间必须晚于当前时间。')
                identity = item.get('id') or 'agenda-' + hashlib.sha256((session + ':' + pack(sorted(item['sourceEventIds'])) + ':' + pack(sorted(item['actorIds']))).encode()).hexdigest()[:32]
                text(identity, 160)
                old = db.execute('SELECT * FROM game_director_agenda WHERE id=?', (identity,)).fetchone()
                if old and old['session_id'] != session:
                    fail('导演议题不属于当前场次。')
                validated_agenda.append((identity, item))
            for item in output['followups']:
                required, optional = {'actorId', 'reason', 'sourceEventIds'}, {'projectId'}
                if not isinstance(item, dict) or not required <= item.keys() or set(item) - required - optional:
                    fail('导演后续任务字段无效。')
                text(item['actorId'], 160)
                text(item['reason'], 2000)
                self._validate_planning_sources(db, item['sourceEventIds'], item['actorId'])
                if not db.execute('SELECT 1 FROM actors WHERE id=? AND active=1', (item['actorId'],)).fetchone():
                    fail('导演后续人物尚未登场。')
                if 'projectId' in item:
                    row = db.execute("SELECT * FROM game_projects WHERE id=? AND session_id=? AND state='active'", (item['projectId'], session)).fetchone()
                    if not row or row['actor_id'] != item['actorId']:
                        fail('导演后续项目不属于该人物。')
                validated_followups.append(item)
            for identity, item in validated_agenda:
                db.execute('''INSERT INTO game_director_agenda(id,session_id,summary,source_event_ids,actor_ids,state,next_check_tick,source_task_id)
                    VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET summary=excluded.summary,source_event_ids=excluded.source_event_ids,
                    actor_ids=excluded.actor_ids,state=excluded.state,next_check_tick=excluded.next_check_tick,revision=game_director_agenda.revision+1,source_task_id=excluded.source_task_id''',
                           (identity, session, item['summary'], pack(item['sourceEventIds']), pack(item['actorIds']), item['status'], item.get('nextCheckTick'), task['id']))
            for item in validated_followups:
                key = 'director-followup:' + session + ':' + hashlib.sha256(pack([item['actorId'], sorted(item['sourceEventIds']), item.get('projectId')]).encode()).hexdigest()
                audit_id = hashlib.sha256((task['id'] + ':' + key).encode()).hexdigest()
                db.execute('''INSERT OR IGNORE INTO game_director_followup_audit
                    (id,session_id,source_task_id,actor_id,reason,source_event_ids,project_id,wakeup_id,created_tick)
                    VALUES (?,?,?,?,?,?,?,?,?)''', (audit_id, session, task['id'], item['actorId'], item['reason'], pack(item['sourceEventIds']), item.get('projectId'), key, tick))
                # A global director knows secrets. Its free-form rationale is an
                # audit record, never a declassification channel to the actor.
                sources = []
                for identity in item['sourceEventIds']:
                    event = self.event_known(db, identity, item['actorId'])
                    sources.append({'id': identity, 'summary': event['summary'][:200], 'summaryTruncated': len(event['summary']) > 200})
                safe = {'knownEvents': sources}
                if item.get('projectId'):
                    project = db.execute('SELECT * FROM game_projects WHERE id=? AND session_id=? AND actor_id=?', (item['projectId'], session, item['actorId'])).fetchone()
                    safe['ownProject'] = {'id': project['id'], 'title': project['title'], 'stage': project['stage'], 'goal': project['goal'][:300]}
                actor_text = '结合本人已知事件与既有目标考虑后续，自行决定是否采取行动；完整来源可按编号查阅：' + pack(safe)
                self._schedule_progression(db, key, item['actorId'], 'director', item.get('projectId', ''), actor_text, item['sourceEventIds'][0])
            latest = db.execute('SELECT COALESCE(MAX(seq),0) FROM events').fetchone()[0]
            next_tick = output['nextReviewTick']
            if next_tick is not None and next_tick <= tick:
                fail('导演复查时间必须晚于当前时间。')
            db.execute('UPDATE game_clock SET next_review_tick=?,last_review_seq=? WHERE singleton=1', (max(tick + 60000, next_tick or tick + REVIEW_INTERVAL), latest))
            now = int(time.time() * 1000)
            db.execute('UPDATE game_clock SET last_review_wall_ms=?,next_review_wall_ms=?,pending_review_seq=0 WHERE singleton=1', (now, now + REVIEW_WALL_COOLDOWN))
            db.execute("UPDATE tasks SET state='completed',phase='done',message='已复查世界事项。',lease=NULL,lease_until=NULL,updated_at=? WHERE id=?", (int(time.time() * 1000), task['id']))
            queued = self._dispatch_progression(db, 4)
            return {'agendaCount': len(validated_agenda), 'followupCount': len(validated_followups), 'queued': queued}

    def _validate_planning_sources(self, db, sources, actor_id=None):
        identifiers(sources, 6)
        if not sources:
            fail('导演规划缺少真实来源事件。')
        for identity in sources:
            if actor_id:
                known = self.event_known(db, identity, actor_id)
            else:
                known = db.execute('SELECT * FROM events WHERE id=?', (identity,)).fetchone()
            if not known:
                fail('导演规划引用了不存在或人物无权知道的事件。', 403)
