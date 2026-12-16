"""Authenticated administrator workspace and persistent game edit executor."""

import hashlib
import json
import re
import sqlite3
import threading
import time
from urllib.parse import parse_qs, unquote, urlsplit

from auth import AccountError
from game import TaskRetired, fields, integer, packed, text_value, unpack


WORLD_TYPES = {'place_edit', 'place_delete', 'place_restore', 'map_draw', 'map_remove', 'map_clear', 'map_settings', 'restore_snapshot'}
# An author profile is a candidate. Only a live actor or an actor with a retained
# runtime identity belongs in the administrator's current-game people workspace.
RUNTIME_ACTOR_WHERE = """a.visibility!='admin' AND (a.active=1 OR p.user_id IS NOT NULL OR EXISTS (
    SELECT 1 FROM metadata m WHERE m.key IN ('awakened:'||a.id,'npc-source:'||a.id,'actor-disabled:'||a.id)))"""
OPERATION_SCHEMA = {
    'profile_edit': {'required': {'id': '档案ID', 'revision': '当前档案整数版本'}, 'optional': {'title': '档案标题', 'text': '完整档案正文', 'photo': 'PNG data URL或null', 'placeIds': '关联地点ID数组'}},
    'profile_review': {'required': {'id': '档案ID', 'revision': '当前档案整数版本', 'approved': 'boolean，true审核并定档'}, 'optional': {'reason': '审核意见'}},
    'profile_delete': {'required': {'id': '档案ID', 'revision': '当前档案整数版本'}, 'optional': {}},
    'character_create': {'required': {'name': '新角色名称', 'text': '完整档案正文'}, 'optional': {'title': '档案标题', 'photo': 'PNG data URL或null', 'placeIds': '关联地点ID数组'}},
    'place_edit': {'required': {'id': '地点ID', 'patch': '需要修改的地点字段对象'}, 'optional': {}},
    'place_delete': {'required': {'id': '地点ID'}, 'optional': {'eraseMap': 'true同时擦除底图，默认true'}},
    'place_restore': {'required': {'id': '地点ID'}, 'optional': {}},
    'map_draw': {'required': {'object': '地图绘制对象，按mapDrawingSchema'}, 'optional': {}},
    'map_remove': {'required': {'id': '地图绘制对象ID'}, 'optional': {}},
    'map_clear': {'required': {}, 'optional': {}},
    'map_settings': {'required': {'patch': '地图manifest变更对象'}, 'optional': {}},
    'actor_edit': {'required': {'id': '人物ID', 'revision': '当前人物整数版本', 'patch': '可改name/description/locationId/status/active/visibility/knownBy'}, 'optional': {}},
    'budget_set': {'required': {'dailyBudgetCny': '模型 API 每日人民币费用上限', 'maxCallCny': '模型 API 单次人民币费用上限'}, 'optional': {}},
    'task_decide': {'required': {'id': '待管理员裁定任务ID', 'approved': 'boolean', 'reason': '裁定理由'}, 'optional': {}},
    'task_retry': {'required': {'id': '失败任务ID', 'reason': '重试理由'}, 'optional': {}},
    'task_cancel': {'required': {'id': '未完成任务ID', 'reason': '取消理由'}, 'optional': {}},
    'news_edit': {'required': {'id': '新闻event_id', 'revision': '当前新闻整数版本，初始0', 'patch': '可改title/body/visibility/participants'}, 'optional': {}},
    'news_delete': {'required': {'id': '新闻event_id', 'revision': '当前新闻整数版本，初始0'}, 'optional': {}},
    'restore_snapshot': {'required': {'revision': '需恢复的历史地图整数版本'}, 'optional': {}},
}


def public_role(phase):
    return {'secretary_receive': 'secretary', 'action_review': 'director', 'news_review': 'director',
            'director_planning': 'director', 'planning': 'director', 'news_write': 'news'}.get(phase, phase)


def scrub(value):
    """Exclude runtime credentials from inspectable logs without censoring prose."""
    if isinstance(value, dict):
        return {key: scrub(item) for key, item in value.items() if key.casefold().replace('_', '') not in {'apikey', 'password', 'token', 'secretfile', 'authorization', 'cookie'}}
    if isinstance(value, list):
        return [scrub(item) for item in value]
    return value


class AdminStore:
    def __init__(self, game, world):
        self.game, self.world = game, world
        self.characters, self.accounts = game.characters, game.accounts
        self.lock = threading.RLock()
        with game.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS admin_operation_journal (
                    task_id TEXT NOT NULL, operation_index INTEGER NOT NULL, digest TEXT NOT NULL,
                    state TEXT NOT NULL, result TEXT, updated_at INTEGER NOT NULL,
                    PRIMARY KEY(task_id,operation_index));
                CREATE TABLE IF NOT EXISTS admin_news_versions (event_id TEXT PRIMARY KEY, revision INTEGER NOT NULL);
            ''')

    def require_admin(self, user):
        return self.characters.require_admin(user)

    def _user(self, user_id):
        with self.accounts.connect() as db:
            row = db.execute('SELECT id,username FROM users WHERE id=?', (user_id,)).fetchone()
        return self.require_admin(dict(row) if row else None)

    def bootstrap(self, user):
        self.require_admin(user)
        with self.game.connect() as db:
            stats = {name: db.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0] for name, table in [('tasks', 'player_tasks'), ('runs', 'model_calls'), ('news', 'news')]}
            stats['actors'] = db.execute('SELECT COUNT(*) FROM actors a LEFT JOIN players p ON p.actor_id=a.id WHERE ' + RUNTIME_ACTOR_WHERE).fetchone()[0]
            stats['decisions'] = db.execute("SELECT COUNT(*) FROM tasks WHERE state='awaiting_admin'").fetchone()[0]
        profiles = self.characters.admin_profiles(user)['profiles']
        stats.update(profiles=len(profiles), pendingProfiles=sum(p['review']['status'] == 'pending' for p in profiles))
        state = self.world.read()
        return {'isAdmin': True, 'revision': state['revision'], 'stats': stats, 'budget': self.game.config(),
                'game': self.game.game_status(), 'usage': self.usage_summary()}

    def usage_summary(self):
        """Read persistent receipts directly; round reset removes story tasks only."""
        def totals(parts):
            result = {'settledCny': 0, 'pendingCny': 0, 'pendingCount': 0}
            for label in ('text', 'portrait'):
                row=parts.get(label,{})
                result[label]={'settledCny':(row.get('settled') or 0)/1000000.0,
                    'pendingCny':(row.get('pending') or 0)/1000000.0,
                    'calls':row.get('calls',0),'pendingCount':row.get('pending_count') or 0}
                for key in ('settledCny','pendingCny','pendingCount'):result[key]+=result[label][key]
            result['settledCny']=sum((row.get('settled') or 0) for row in parts.values())/1000000.0
            result['pendingCny']=sum((row.get('pending') or 0) for row in parts.values())/1000000.0
            return result
        config=self.game.config();day=self.game.day()
        settled="state IN ('settled','failed') AND cost IS NOT NULL"
        columns=('SUM(CASE WHEN '+settled+' THEN cost ELSE 0 END) AS settled,'
                 'SUM(CASE WHEN '+settled+' THEN 0 ELSE COALESCE(cost,reserved) END) AS pending,'
                 'SUM(CASE WHEN '+settled+' THEN 0 ELSE 1 END) AS pending_count,COUNT(*) AS calls')
        with self.game.connect() as db:
            db.execute('BEGIN')
            daily_parts={};session_parts={}
            for label,table in (('text','model_calls'),('portrait','npc_portrait_calls')):
                daily_parts[label]=dict(db.execute('SELECT '+columns+' FROM '+table+' WHERE day=?',(day,)).fetchone())
                for row in db.execute('SELECT session_id,'+columns+' FROM '+table+' WHERE session_id IS NOT NULL GROUP BY session_id'):
                    session_parts.setdefault(row['session_id'],{})[label]=dict(row)
            daily=totals(daily_parts)
            daily.update(day=day, remainingCny=max(0, config['dailyBudgetCny'] - daily['settledCny'] - daily['pendingCny'])
                         if config['dailyBudgetCny'] is not None else None)
            rows=db.execute('SELECT id,number,ended_at FROM game_sessions ORDER BY number DESC').fetchall()
            sessions=[dict(totals(session_parts.get(row['id'],{})),id=row['id'],number=row['number'],ended=row['ended_at'] is not None) for row in rows]
        return {'daily': daily, 'session': sessions[0] if sessions else None, 'sessions': sessions}

    def _actor_record(self, row, places, users):
        actor = self.game.actor_public(row)
        actor.update(description=row['description'], locationId=row['location_id'],
                     locationName=places.get(row['location_id'], row['location_id'] or ''),
                     status=row['status'], active=bool(row['active']), visibility=row['visibility'],
                     kind='player' if row['user_id'] else 'npc',
                     player={'id': row['user_id'], 'name': users.get(row['user_id'], '')} if row['user_id'] else None)
        # The contact-photo endpoint intentionally serves active actors only.
        if not actor['active']:
            actor['portraitUrl'] = None
        return actor

    def _actor_labels(self):
        places = {row['id']: row['name'] for row in self.world.read()['places']}
        with self.accounts.connect() as db:
            users = {row['id']: row['username'] for row in db.execute('SELECT id,username FROM users')}
        return places, users

    def actors(self, user, filters=None):
        self.require_admin(user)
        filters = filters or {}
        if (set(filters) - {'q', 'kind', 'active'} or any(not isinstance(v, str) for v in filters.values())
                or filters.get('kind', '') not in ('', 'npc', 'player')
                or filters.get('active', '') not in ('', 'true', 'false') or len(filters.get('q', '')) > 200):
            raise AccountError('人物筛选无效。')
        places, users = self._actor_labels()
        with self.game.connect() as db:
            rows = db.execute('SELECT a.*,p.user_id FROM actors a LEFT JOIN players p ON p.actor_id=a.id WHERE '
                              + RUNTIME_ACTOR_WHERE + ' ORDER BY a.active DESC,a.name,a.id').fetchall()
            revision = self.game.world_revision(db)
        actors = [self._actor_record(row, places, users) for row in rows]
        query = filters.get('q', '').strip().casefold()
        actors = [row for row in actors if (not filters.get('kind') or row['kind'] == filters['kind'])
                  and (not filters.get('active') or row['active'] == (filters['active'] == 'true'))
                  and (not query or query in ' '.join((row['name'], row['title'], row['description'], row['locationName'],
                                                       (row['player'] or {}).get('name', ''))).casefold())]
        return {'actors': actors, 'revision': revision}

    def actor(self, user, identity):
        self.require_admin(user)
        places, users = self._actor_labels()
        with self.game.connect() as db:
            row = db.execute('SELECT a.*,p.user_id FROM actors a LEFT JOIN players p ON p.actor_id=a.id WHERE a.id=? AND '
                             + RUNTIME_ACTOR_WHERE, (identity,)).fetchone()
            if row is None:
                raise AccountError('人物不存在。', 404)
            actor = self._actor_record(row, places, users)
            evidence = db.execute('SELECT key,value FROM metadata WHERE key IN (?,?)', ('awakened:' + identity, 'npc-source:' + identity)).fetchall()
            origin = next((unpack(item['value'], {}) for item in evidence if item['key'].startswith('awakened:')), {})
            source = origin.get('source') or next((unpack(item['value'], {}) for item in evidence if item['key'].startswith('npc-source:')), None)
            source_text = ''
            if source and source.get('kind') == 'player_request':
                task = db.execute('SELECT text FROM tasks WHERE id=?', (source.get('id'),)).fetchone()
                source_text = task['text'] if task else ''
            elif source and source.get('kind') == 'event':
                event = db.execute('SELECT summary FROM events WHERE id=?', (source.get('id'),)).fetchone()
                source_text = event['summary'] if event else ''
            tasks = [self.game.task_public(item, True) for item in db.execute(
                'SELECT * FROM tasks WHERE actor_id=? ORDER BY created_at DESC,id DESC LIMIT 20', (identity,))]
            names = {item['id']: item['name'] for item in db.execute("SELECT id,name FROM actors WHERE visibility!='admin'")}
            actor.update(knownBy=[{'id': item, 'name': names.get(item, item)} for item in unpack(row['known_by'], [])],
                         origin={'source': source, 'reason': origin.get('reason', ''), 'text': source_text}, tasks=tasks)
        return {'actor': actor}

    def command(self, user, payload):
        administrator = self.require_admin(user)
        fields(payload, {'text', 'requestId'})
        content = text_value(payload['text'], 16000)
        actor_id = 'admin-' + hashlib.sha256(administrator['id'].encode()).hexdigest()[:32]
        with self.lock, self.game.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old = self.game._request(db, administrator, payload, 'admin-command')
            if old is not None:
                return old
            if db.execute("SELECT COUNT(*) FROM tasks WHERE user_id=? AND kind='admin' AND state IN ('queued','running','waiting_budget')", (administrator['id'],)).fetchone()[0] >= 10:
                raise AccountError('待处理指令较多，请等候。', 429)
            db.execute("INSERT OR IGNORE INTO actors(id,name,description,active,visibility) VALUES (?,'管理员助理','',0,'admin')", (actor_id,))
            task = self.game._new_task(db, actor_id, content, kind='admin', user_id=administrator['id'])
            db.execute("UPDATE tasks SET phase='admin' WHERE id=?", (task['id'],))
            task = db.execute('SELECT * FROM tasks WHERE id=?', (task['id'],)).fetchone()
            self.game._message(db, actor_id, 'user', content, [], task['id'], 'admin', administrator['id'])
            return self.game._remember(db, administrator, payload, 'admin-command', {'task': self.game.task_public(task, True)})

    def tasks(self, user):
        administrator = self.require_admin(user)
        with self.game.connect() as db:
            tasks = [self.game.task_public(row, True) for row in db.execute("SELECT * FROM tasks WHERE user_id=? AND kind='admin' ORDER BY created_at DESC,id DESC LIMIT 100", (administrator['id'],))]
            messages = [dict(row) for row in db.execute("SELECT id,role,text,created_at AS createdAt,task_id AS taskId FROM messages WHERE channel='admin' AND user_id=? ORDER BY id DESC LIMIT 200", (administrator['id'],))][::-1]
        return {'tasks': tasks, 'messages': messages}

    def runs(self, user, filters=None):
        self.require_admin(user)
        filters = filters or {}
        if set(filters) - {'role', 'state', 'q', 'before'} or any(not isinstance(value, str) for value in filters.values()):
            raise AccountError('运行记录筛选无效。')
        before = filters.get('before', '')
        if before and (not re.fullmatch(r'[0-9]{1,18}', before) or int(before) < 1):
            raise AccountError('运行记录游标无效。')
        with self.game.connect() as db:
            rows = db.execute('SELECT c.rowid AS cursor,c.*,t.actor_id,t.text AS task_text,t.kind AS task_kind,t.state AS task_state,a.name AS actor_name FROM model_calls c JOIN tasks t ON t.id=c.task_id LEFT JOIN actors a ON a.id=t.actor_id WHERE c.rowid<? ORDER BY c.rowid DESC', (int(before) if before else 2**63 - 1,)).fetchall()
        result = []
        for row in rows:
            item = self._run(row)
            if filters.get('role') and filters['role'] != item['role'] or filters.get('state') and filters['state'] != item['state']:
                continue
            if filters.get('q') and filters['q'].casefold() not in packed(item).casefold():
                continue
            result.append(item)
            if len(result) == 101:
                break
        page = result[:100]
        return {'runs': page, 'nextCursor': str(page[-1]['cursor']) if len(result) > 100 else None}

    @staticmethod
    def _run(row):
        item = dict(row)
        item.pop('call_input', None)
        item['role'] = public_role(item['phase'])
        item['usage'] = unpack(item.get('usage'))
        item['output'] = unpack(item.get('output'))
        item.update(taskId=item['task_id'], actorId=item.get('actor_id'), actorName=item.get('actor_name'), createdAt=item['created_at'], reservedCny=item['reserved'] / 1000000.0, costCny=item['cost'] / 1000000.0 if item['cost'] is not None else None)
        return scrub(item)

    def run(self, user, identity):
        self.require_admin(user)
        with self.game.connect() as db:
            row = db.execute('SELECT c.rowid AS cursor,c.*,t.actor_id,t.text AS task_text,t.kind AS task_kind,t.state AS task_state,a.name AS actor_name FROM model_calls c JOIN tasks t ON t.id=c.task_id LEFT JOIN actors a ON a.id=t.actor_id WHERE c.id=?', (identity,)).fetchone()
            if row is None:
                raise AccountError('运行记录不存在。', 404)
            task = db.execute('SELECT * FROM tasks WHERE id=?', (row['task_id'],)).fetchone()
            input_row = db.execute('SELECT payload FROM model_call_inputs WHERE id=?', (identity,)).fetchone()
            trace_row = db.execute('SELECT trace FROM model_call_traces WHERE id=?', (identity,)).fetchone()
        record = self._run(row)
        with self.game.connect() as db:
            execution = [dict(row, result=unpack(row['result'])) for row in db.execute('SELECT * FROM admin_operation_journal WHERE task_id=? ORDER BY operation_index', (task['id'],))]
        return {'run': record, 'input': scrub(unpack(input_row['payload'])) if input_row else None,
                'trace': scrub(unpack(trace_row['trace'])) if trace_row else None,
                'output': record['output'], 'task': self.game.task_public(task, True), 'usage': record['usage'], 'error': record.get('error') or '', 'execution': execution}

    def _dialogue_archive(self, include_runs=False):
        """Read original delivered messages and persisted Agent handoffs, never excerpts."""
        with self.accounts.connect() as db:
            users = {row['id']: row['username'] for row in db.execute('SELECT id,username FROM users')}
        with self.game.connect() as db:
            actors = {row['id']: row['name'] for row in db.execute('SELECT id,name FROM actors')}
            messages = db.execute("""SELECT m.*,COALESCE(m.user_id,t.user_id) AS owner_id FROM messages m
                LEFT JOIN tasks t ON t.id=m.task_id WHERE m.channel IN ('secretary','admin') OR
                (m.channel='legacy' AND t.user_id IS NOT NULL AND m.role IN ('player','secretary','user','assistant')) ORDER BY m.id""").fetchall()
            direct = db.execute('SELECT * FROM direct_messages ORDER BY id').fetchall()
            communications = db.execute('SELECT * FROM communications ORDER BY created_at,rowid').fetchall()
            calls = db.execute('''SELECT c.rowid AS cursor,c.*,t.actor_id,t.text AS task_text,t.kind AS task_kind,
                t.state AS task_state,a.name AS actor_name,i.payload AS call_input FROM model_calls c
                JOIN tasks t ON t.id=c.task_id LEFT JOIN actors a ON a.id=t.actor_id
                LEFT JOIN model_call_inputs i ON i.id=c.id ORDER BY c.rowid''').fetchall()
            bindings = {row['actor_id']: row['user_id'] for row in db.execute('SELECT actor_id,user_id FROM players')}
            binding_history = db.execute('SELECT * FROM binding_history ORDER BY created_at,seq').fetchall()
        groups = {}

        def person(identity, kind='agent', name=None):
            return {'id': identity, 'name': name or (users.get(identity, identity) if kind == 'player' else actors.get(identity, identity)), 'type': kind}

        def add(key, kind, sender, recipient, record, title=None):
            identity = hashlib.sha256(key.encode()).hexdigest()
            if identity not in groups:
                groups[identity] = {'id': identity, 'kind': kind, 'title': title or sender['name'] + ' ↔ ' + recipient['name'],
                                    'participants': [], 'messages': [], 'taskIds': set()}
            thread = groups[identity]
            for participant in (sender, recipient):
                if not any(item['id'] == participant['id'] for item in thread['participants']):
                    thread['participants'].append(participant)
            thread['messages'].append(dict(record, sender=sender, recipient=recipient))
            if record.get('taskId'):
                thread['taskIds'].add(record['taskId'])

        message_inputs = {}
        for row in messages:
            if not row['owner_id']:
                continue
            channel = 'admin' if row['channel'] == 'admin' else 'secretary'
            player = person(row['owner_id'], 'player')
            agent = person(row['actor_id'] + ':' + channel, name='管理员 Agent' if channel == 'admin' else actors.get(row['actor_id'], row['actor_id']) + '的秘书 Agent')
            sender, recipient = (player, agent) if row['role'] in ('player', 'user', 'admin') else (agent, player)
            is_input = sender['type'] == 'player'
            message_id = 'message:' + str(row['id'])
            add(channel + ':' + row['owner_id'] + ':' + row['actor_id'], 'player', sender, recipient,
                {'id': message_id, 'source': row['channel'], 'text': row['text'], 'createdAt': row['created_at'], 'taskId': row['task_id'],
                 'replyTo': message_inputs.get(row['task_id']) if not is_input else None})
            if is_input and row['task_id']:
                message_inputs[row['task_id']] = message_id

        direct_by_id = {row['id']: row for row in direct}
        binding_ranges, active_bindings = {}, {}
        for binding in binding_history:
            previous = active_bindings.pop(binding['user_id'], None)
            if previous:
                previous['end'] = binding['created_at']
            if binding['actor_id']:
                interval = {'userId': binding['user_id'], 'start': binding['created_at'], 'end': None}
                binding_ranges.setdefault(binding['actor_id'], []).append(interval)
                active_bindings[binding['user_id']] = interval

        def direct_user(identity, timestamp):
            for interval in reversed(binding_ranges.get(identity, [])):
                if interval['start'] <= timestamp and (interval['end'] is None or timestamp < interval['end']):
                    return interval['userId']
            return bindings.get(identity) if identity not in binding_ranges else None

        for row in direct:
            pair = tuple(sorted((row['sender_actor_id'], row['recipient_actor_id'])))
            parent = direct_by_id.get(row['response_to'])
            direct_users = {identity: direct_user(identity, row['created_at']) for identity in pair}
            if row['sender_user_id']:
                direct_users[row['sender_actor_id']] = row['sender_user_id']
            if parent and parent['sender_user_id']:
                direct_users[row['recipient_actor_id']] = parent['sender_user_id']
            # Player-to-player messages have no Agent recipient.
            if all(direct_users.values()):
                continue
            kind = 'player' if any(direct_users.values()) else 'agents'
            participants = []
            for identity in (row['sender_actor_id'], row['recipient_actor_id']):
                user_id = direct_users.get(identity)
                participant = person(user_id + ':' + identity if user_id else identity, 'player' if user_id else 'agent', actors.get(identity, identity) + ('（' + users.get(user_id, user_id) + '）' if user_id else ' Agent'))
                participant['actorId'] = identity
                if user_id:
                    participant['userId'] = user_id
                participants.append(participant)
            task_id = row['delivery_task_id'] or row['source_task_id'] or (parent['delivery_task_id'] if parent else None)
            owner_scope = ':' + ':'.join(sorted(identity for identity in direct_users.values() if identity)) if kind == 'player' else ''
            add('direct:' + kind + ':' + ':'.join(pair) + owner_scope, kind, *participants,
                {'id': 'direct:' + str(row['id']), 'source': 'direct', 'text': row['text'], 'createdAt': row['created_at'], 'taskId': task_id,
                 'replyTo': 'direct:' + str(row['response_to']) if row['response_to'] else None})

        communication_by_delivery = {}
        for row in communications:
            sender, recipient = person(row['sender_actor_id']), person(row['recipient_actor_id'])
            pair = sorted((sender['id'], recipient['id']))
            previous = communication_by_delivery.get((row['source_task_id'], row['recipient_actor_id'], row['sender_actor_id']))
            add('communication:' + ':'.join(pair), 'agents', sender, recipient,
                {'id': 'communication:' + row['id'], 'source': 'communication', 'text': row['text'], 'createdAt': row['created_at'],
                 'taskId': row['source_task_id'], 'deliveryTaskId': row['delivery_task_id'], 'replyTo': 'communication:' + previous['id'] if previous else None})
            groups[hashlib.sha256(('communication:' + ':'.join(pair)).encode()).hexdigest()]['taskIds'].add(row['delivery_task_id'])
            if row['delivery_task_id']:
                communication_by_delivery[(row['delivery_task_id'], row['sender_actor_id'], row['recipient_actor_id'])] = row

        prior_model_by_task, calls_by_task = {}, {}
        for row in calls:
            if include_runs:
                calls_by_task.setdefault(row['task_id'], []).append(self._run(row))
            payload = unpack(row['call_input'], {}) or {}
            request, context = payload.get('task', {}) or {}, payload.get('context', {}) or {}
            phase = row['phase']
            if phase in ('secretary', 'npc', 'faction'):
                prior_model_by_task[row['task_id']] = row
            if phase not in ('action_review', 'news_write', 'news_review'):
                continue
            if phase == 'action_review':
                previous_call = prior_model_by_task.get(row['task_id'])
                secretary = previous_call is not None and previous_call['phase'] == 'secretary'
                sender = person(row['actor_id'] + (':secretary' if secretary else ''), name=(row['actor_name'] or row['actor_id']) + ('的秘书 Agent' if secretary else ' Agent'))
                recipient = person('world-director', name='总导演 Agent')
                content = request.get('proposal')
            elif phase == 'news_write':
                sender, recipient = person('world-director', name='总导演 Agent'), person('world-news', name='新闻 Agent')
                content = context.get('event')
            else:
                sender, recipient = person('world-news', name='新闻 Agent'), person('world-director', name='总导演 Agent')
                content = request.get('draft')
            if content is None:
                continue
            key = 'handoff:' + row['task_id']
            record = {'id': 'call-input:' + row['id'], 'source': phase, 'text': '', 'data': scrub(content), 'createdAt': row['created_at'],
                      'taskId': row['task_id'], 'runId': row['id'], 'state': row['state'], 'error': row['error'] or ''}
            add(key, 'agents', sender, recipient, record, (row['actor_name'] or '人物') + ' · 行动与裁决')
            output = unpack(row['output'])
            if output is not None:
                body = output.get('message') or output.get('reason') or '' if isinstance(output, dict) else ''
                add(key, 'agents', recipient, sender, {'id': 'call-output:' + row['id'], 'source': phase, 'text': body, 'data': scrub(output),
                    'createdAt': row['created_at'], 'taskId': row['task_id'], 'runId': row['id'], 'replyTo': record['id']})

        for thread in groups.values():
            # Stable sort preserves input then reply when a call shares one timestamp.
            thread['messages'].sort(key=lambda item: item['createdAt'])
            thread.update(messageCount=len(thread['messages']), createdAt=thread['messages'][0]['createdAt'], updatedAt=thread['messages'][-1]['createdAt'])
            thread['runs'] = [run for task_id in thread['taskIds'] for run in calls_by_task.get(task_id, [])]
            thread['runs'].sort(key=lambda run: run['cursor'])
            del thread['taskIds']
        return groups

    @staticmethod
    def _dialogue_summary(thread):
        return {key: value for key, value in thread.items() if key not in ('messages', 'runs')}

    def dialogues(self, user, filters=None):
        self.require_admin(user)
        filters = filters or {}
        if set(filters) - {'kind', 'q', 'before'} or any(not isinstance(value, str) for value in filters.values()) or filters.get('kind', 'player') not in ('player', 'agents'):
            raise AccountError('对话筛选无效。')
        before = filters.get('before', '')
        if before and not re.fullmatch(r'[0-9]{1,18}:[a-f0-9]{64}', before):
            raise AccountError('对话游标无效。')
        cursor = (int(before.split(':')[0]), before.split(':')[1]) if before else None
        query = filters.get('q', '').casefold().strip()
        result = []
        for thread in sorted(self._dialogue_archive().values(), key=lambda item: (item['updatedAt'], item['id']), reverse=True):
            if thread['kind'] != filters.get('kind', 'player') or cursor and (thread['updatedAt'], thread['id']) >= cursor:
                continue
            if query and query not in packed(thread).casefold():
                continue
            result.append(self._dialogue_summary(thread))
            if len(result) > 50:
                break
        page = result[:50]
        return {'dialogues': page, 'nextCursor': str(page[-1]['updatedAt']) + ':' + page[-1]['id'] if len(result) > 50 else None}

    def dialogue(self, user, identity):
        self.require_admin(user)
        thread = self._dialogue_archive(include_runs=True).get(identity)
        if thread is None:
            raise AccountError('对话不存在。', 404)
        return {'dialogue': self._dialogue_summary(thread), 'messages': thread['messages'], 'runs': thread['runs']}

    def context(self, task):
        user = self._user(task['user_id'])
        if task['kind'] != 'admin' or task['actor_id'] != 'admin-' + hashlib.sha256(user['id'].encode()).hexdigest()[:32]:
            raise AccountError('管理员任务身份无效。', 403)
        world = self.world.read()
        profiles = self.characters.admin_profiles(user)
        with self.game.connect() as db:
            actors = [dict(row) for row in db.execute('SELECT a.*,p.user_id FROM actors a LEFT JOIN players p ON p.actor_id=a.id')]
            tasks = [self.game.task_public(row, True) for row in db.execute('SELECT * FROM tasks ORDER BY created_at DESC LIMIT 300')]
            news = [dict(row, id=row['event_id'], participants=unpack(row['participants'], [])) for row in db.execute('SELECT n.*,COALESCE(v.revision,0) AS revision FROM news n LEFT JOIN admin_news_versions v ON v.event_id=n.event_id ORDER BY n.seq DESC LIMIT 500')]
            history = [{'role': row['role'], 'content': row['text']} for row in db.execute("SELECT role,text FROM messages WHERE channel='admin' AND user_id=? AND task_id<>? ORDER BY id DESC LIMIT 30", (user['id'], task['id']))][::-1]
            progression = self.game.progression_archive(db, task, 'director') if hasattr(self.game, 'progression_archive') else {}
        archive = {'characters': profiles['characters'], 'places': world['places'], 'map': world['map'], 'mapEdits': world['edits'], 'actors': actors, 'decisions': [entry for entry in tasks if entry['state'] == 'awaiting_admin'], 'runs': self.runs(user)['runs'], 'config': self.game.config(), 'news': news, 'tasks': tasks, 'snapshots': self.world.history(), 'operationSchema': OPERATION_SCHEMA}
        archive.update(progression)
        schema = dict(OPERATION_SCHEMA)
        if hasattr(self.world, 'operation_schema'):
            schema.update(self.world.operation_schema())
        with self.game.connect() as db:
            game_revision = self.game.world_revision(db)
        context = {'adminSessionScope': hashlib.sha256(user['id'].encode()).hexdigest(), 'adminOperationTypes': list(OPERATION_SCHEMA), 'adminOperationSchema': schema, 'adminArchive': scrub(archive), 'worldRevision': game_revision, 'contentRevision': world['revision'], 'budget': {'maxCostCny': self.game.config()['maxCallCny']}}
        return context, history

    def _live_task(self, task):
        with self.game.connect() as db:
            row = db.execute("SELECT * FROM tasks WHERE id=? AND state='running' AND lease=?", (task['id'], task['lease'])).fetchone()
        if row is None:
            raise TaskRetired()
        return row

    def _validate_operation(self, operation):
        if not isinstance(operation, dict) or operation.get('type') not in OPERATION_SCHEMA:
            raise AccountError('管理员操作类型无效。')
        schema = self.world.operation_schema()[operation['type']] if operation['type'] in WORLD_TYPES else OPERATION_SCHEMA[operation['type']]
        allowed = {'type'} | set(schema['required']) | set(schema['optional'])
        if set(operation) - allowed or set(schema['required']) - set(operation):
            raise AccountError('管理员操作字段无效：' + operation['type'])
        for key in ('id', 'actorId'):
            if key in operation:
                text_value(operation[key], 256)
        if 'revision' in operation:
            integer(operation['revision'])

    def execute(self, task, output):
        user = self._user(task['user_id'])
        fields(output, {'message', 'operations'})
        message = text_value(output['message'], 16000, True)
        operations = output['operations']
        if not isinstance(operations, list) or len(operations) > 40:
            raise AccountError('管理员操作最多40项。')
        for operation in operations:
            self._validate_operation(operation)
        results = []
        with self.lock:
            self._live_task(task)
            labels = self._completion_labels(user) if operations else None
            world_operations = [item for item in operations if item['type'] in WORLD_TYPES]
            world_result = None
            index = 0
            while index < len(operations):
                self._live_task(task)
                operation = operations[index]
                if operation['type'] in WORLD_TYPES:
                    # One world batch is atomic and uses the same persistent key
                    # on recovery after a process interruption.
                    if world_result is None:
                        expected_revision = self._world_expected_revision(task)
                        world_result = self._journal(task, index, world_operations, lambda rid: self._world_batch(user, world_operations, expected_revision, rid))
                    results.append({'type': operation['type'], 'result': world_result})
                    index += 1
                else:
                    result = self._journal(task, index, operation, lambda rid: self._apply(user, task, operation, rid))
                    results.append({'type': operation['type'], 'result': result})
                    index += 1
        return {'message': self._completion_message(operations, labels) if operations else message, 'results': results}

    def _completion_labels(self, user):
        characters = self.characters.admin_profiles(user)['characters']
        profiles = {}
        for character in characters:
            for profile in character['profiles']:
                title = profile.get('title', '').strip()
                profiles[profile['id']] = character['name'] + ('「' + title + '」' if title and title != character['name'] else '')
        with self.game.connect() as db:
            actors = {row['id']: row['name'] for row in db.execute('SELECT id,name FROM actors')}
        return {'profiles': profiles, 'places': {place['id']: place['name'] for place in self.world.read()['places']}, 'actors': actors}

    @staticmethod
    def _completion_message(operations, labels):
        statements = []
        for operation in operations:
            kind, identity = operation['type'], operation.get('id')
            if kind.startswith('profile_'):
                name = labels['profiles'].get(identity, '所选角色')
                if kind == 'profile_review':
                    sentence = '已审核并定档' + name if operation['approved'] else '已退回' + name + '的档案'
                elif kind == 'profile_delete':
                    sentence = '已删除' + name + '的档案'
                else:
                    sentence = '已修改' + name + '的档案'
            elif kind == 'character_create':
                sentence = '已创建' + operation['name'] + '的角色档案'
            elif kind.startswith('place_'):
                name = labels['places'].get(identity, '所选地点')
                if kind == 'place_delete':
                    sentence = '已删除' + name + ('及底图图形和印字' if operation.get('eraseMap', True) else '')
                elif kind == 'place_restore':
                    sentence = '已恢复' + name
                elif set(operation['patch']) <= {'description', 'text', 'html'}:
                    sentence = '已修改' + name + '的地点正文'
                else:
                    sentence = '已更新' + name + '的地点资料'
            elif kind == 'actor_edit':
                sentence = '已更新' + operation['patch'].get('name', labels['actors'].get(identity, '所选人物')) + '的人物状态'
            elif kind == 'budget_set':
                sentence = '已将模型 API 每日费用上限设为' + str(operation['dailyBudgetCny']) + '元、单次费用上限设为' + str(operation['maxCallCny']) + '元'
            elif kind == 'task_decide':
                sentence = '已批准待决事项' if operation['approved'] else '已拒绝待决事项'
            elif kind == 'task_retry':
                sentence = '已重新安排失败任务'
            elif kind == 'task_cancel':
                sentence = '已取消任务'
            elif kind == 'news_edit':
                sentence = '已修改新闻'
            elif kind == 'news_delete':
                sentence = '已删除新闻'
            elif kind == 'restore_snapshot':
                sentence = '已恢复地图历史版本'
            elif kind == 'map_clear':
                sentence = '已清空地图绘制内容'
            elif kind == 'map_remove':
                sentence = '已移除地图绘制内容'
            else:
                sentence = '已更新地图'
            if sentence not in statements:
                statements.append(sentence)
        return '；'.join(statements) + '。'

    def _world_batch(self, user, operations, expected_revision, request_id):
        state = self.world.update(user, operations, expected_revision, request_id)
        return {'revision': state['revision'], 'operationCount': len(operations), 'placeIds': list(dict.fromkeys(item['id'] for item in operations if item['type'].startswith('place_'))), 'editsCount': len(state['edits'])}

    def _world_expected_revision(self, task):
        call_id = task['id'] + ':' + task['phase'] + ':' + str(task['generation'])
        with self.game.connect() as db:
            row = db.execute('SELECT payload FROM model_call_inputs WHERE id=?', (call_id,)).fetchone()
        payload = unpack(row['payload']) if row else None
        revision = payload.get('context', {}).get('contentRevision') if isinstance(payload, dict) else None
        if type(revision) is not int or revision < 0:
            raise AccountError('管理员编辑缺少地图快照版本，请重新提交指令。', 409)
        return revision

    def _journal(self, task, index, operation, apply):
        digest = hashlib.sha256(packed(operation).encode()).hexdigest()
        request_id = 'admin-' + hashlib.sha256((task['id'] + ':' + str(index)).encode()).hexdigest()
        with self.game.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT * FROM admin_operation_journal WHERE task_id=? AND operation_index=?', (task['id'], index)).fetchone()
            if old and old['digest'] != digest:
                raise AccountError('管理员任务操作内容已变化。', 409)
            if old and old['state'] == 'completed':
                return unpack(old['result'])
            db.execute("INSERT OR IGNORE INTO admin_operation_journal VALUES (?,?,?,'started',NULL,?)", (task['id'], index, digest, int(time.time() * 1000)))
        try:
            result = apply(request_id)
        except AccountError as error:
            with self.game.connect() as db:
                completed = db.execute("SELECT COUNT(*) FROM admin_operation_journal WHERE task_id=? AND state='completed'", (task['id'],)).fetchone()[0]
            if completed:
                raise AccountError('前' + str(completed) + '组操作已保存；本组未完成：' + str(error), error.status) from error
            raise
        with self.game.connect() as db:
            db.execute("UPDATE admin_operation_journal SET state='completed',result=?,updated_at=? WHERE task_id=? AND operation_index=? AND digest=?", (packed(result), int(time.time() * 1000), task['id'], index, digest))
            self.game._audit(db, {'id': task['user_id']}, 'admin-agent-operation', {'taskId': task['id'], 'index': index, 'operation': operation})
        return result

    def sync_profiles(self):
        method = getattr(self.game, 'sync_profile_actors', None)
        if callable(method):
            method()

    def _apply(self, user, task, operation, request_id):
        kind = operation['type']
        payload = {key: value for key, value in operation.items() if key not in ('type', 'id')}
        payload['requestId'] = request_id
        if kind == 'profile_edit':
            if 'text' not in payload:
                current = next((row for row in self.characters.admin_profiles(user)['profiles'] if row['id'] == operation['id']), None)
                if current is None:
                    raise AccountError('档案不存在。', 404)
                payload['text'] = current['text']
            result = self.characters.admin_save_profile(user, operation['id'], payload)
            self.sync_profiles()
            return result
        if kind == 'profile_review':
            result = self.characters.admin_review_profile(user, operation['id'], payload)
            self.sync_profiles()
            return result
        if kind == 'profile_delete':
            result = self.characters.admin_delete_profile(user, operation['id'], payload)
            self.sync_profiles()
            return result
        if kind == 'character_create':
            result = self.characters.save(user, payload)
            self.sync_profiles()
            return result
        if kind == 'budget_set':
            return self.game.configure(user, payload)
        if kind in ('task_decide', 'task_retry'):
            payload['taskId'] = operation['id']
            return self.game.decide(user, payload, admin=True, retry=kind == 'task_retry')
        if kind == 'actor_edit':
            return self._actor_edit(user, operation, request_id)
        if kind == 'task_cancel':
            return self._cancel(user, task, operation, request_id)
        if kind in ('news_edit', 'news_delete'):
            return self._news(user, operation, request_id)
        raise AccountError('管理员操作类型无效。')

    def _actor_edit(self, user, operation, request_id):
        patch = operation['patch']
        columns = {'name': 'name', 'description': 'description', 'locationId': 'location_id', 'status': 'status', 'active': 'active', 'visibility': 'visibility', 'knownBy': 'known_by'}
        if not isinstance(patch, dict) or not patch or set(patch) - set(columns):
            raise AccountError('人物变更字段无效。')
        values = {}
        for key, value in patch.items():
            if key == 'active':
                if type(value) is not bool:
                    raise AccountError('人物启用状态无效。')
                values[columns[key]] = int(value)
            elif key == 'knownBy':
                if not isinstance(value, list) or len(value) > 200 or any(not isinstance(item, str) for item in value):
                    raise AccountError('知情人物无效。')
                values[columns[key]] = packed(value)
            elif key == 'visibility':
                if value not in ('public', 'private'):
                    raise AccountError('人物可见范围无效。')
                values[columns[key]] = value
            elif key == 'locationId':
                if value is not None:
                    self.characters.validate_place(value)
                values[columns[key]] = value
            else:
                values[columns[key]] = text_value(value, 16000 if key == 'description' else 2000, key in ('description', 'status'))
        payload = dict(operation, requestId=request_id)
        with self.game.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old = self.game._request(db, user, payload, 'admin-actor')
            if old is not None:
                return old
            row = db.execute('SELECT * FROM actors WHERE id=?', (operation['id'],)).fetchone()
            if row is None or row['visibility'] == 'admin':
                raise AccountError('人物不存在。', 404)
            if row['revision'] != operation['revision']:
                raise AccountError('人物版本已更新。', 409)
            if values.get('visibility', row['visibility']) == 'public':
                if 'location_id' in values or values.get('visibility') == 'public':
                    values['observed_location_id'] = values.get('location_id', row['location_id'])
                if 'status' in values or values.get('visibility') == 'public':
                    values['observed_status'] = values.get('status', row['status'])
            values['revision'] = row['revision'] + 1
            if 'active' in patch:
                if patch['active']:
                    db.execute('DELETE FROM metadata WHERE key=?', ('actor-disabled:' + row['id'],))
                else:
                    db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', ('actor-disabled:' + row['id'], '1'))
            db.execute('UPDATE actors SET ' + ','.join(key + '=?' for key in values) + ' WHERE id=?', tuple(values.values()) + (row['id'],))
            db.execute("UPDATE metadata SET value=CAST(value AS INTEGER)+1 WHERE key='world_revision'")
            return self.game._remember(db, user, payload, 'admin-actor', {'actor': dict(db.execute('SELECT * FROM actors WHERE id=?', (row['id'],)).fetchone())})

    def _cancel(self, user, task, operation, request_id):
        if operation['id'] == task['id']:
            raise AccountError('当前管理员任务不能取消自身。')
        reason = text_value(operation['reason'], 2000)
        payload = dict(operation, requestId=request_id)
        with self.game.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old = self.game._request(db, user, payload, 'admin-cancel')
            if old is not None:
                return old
            row = db.execute('SELECT * FROM tasks WHERE id=?', (operation['id'],)).fetchone()
            if row is None:
                raise AccountError('任务不存在。', 404)
            if row['state'] in ('completed', 'rejected'):
                raise AccountError('任务已结束。', 409)
            db.execute("UPDATE tasks SET state='rejected',lease=NULL,lease_until=NULL,error=?,updated_at=? WHERE id=?", (reason, int(time.time() * 1000), row['id']))
            return self.game._remember(db, user, payload, 'admin-cancel', {'task': self.game.task_public(db.execute('SELECT * FROM tasks WHERE id=?', (row['id'],)).fetchone(), True)})

    def _news(self, user, operation, request_id):
        payload = dict(operation, requestId=request_id)
        patch = operation.get('patch', {})
        if operation['type'] == 'news_edit' and (not isinstance(patch, dict) or not patch or set(patch) - {'title', 'body', 'visibility', 'participants'}):
            raise AccountError('新闻变更字段无效。')
        values = {}
        for key, value in patch.items():
            if key in ('title', 'body'):
                values[key] = text_value(value, 300 if key == 'title' else 16000, key == 'title')
            elif key == 'visibility':
                if value not in ('public', 'private'):
                    raise AccountError('新闻可见范围无效。')
                values[key] = value
            elif key == 'participants':
                if not isinstance(value, list) or len(value) > 200 or any(not isinstance(item, str) or len(item) > 256 for item in value):
                    raise AccountError('新闻知情人物无效。')
                values[key] = packed(value)
        with self.game.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old = self.game._request(db, user, payload, operation['type'])
            if old is not None:
                return old
            row = db.execute('SELECT n.*,COALESCE(v.revision,0) AS revision FROM news n LEFT JOIN admin_news_versions v ON v.event_id=n.event_id WHERE n.event_id=?', (operation['id'],)).fetchone()
            if row is None:
                raise AccountError('新闻不存在。', 404)
            if row['revision'] != operation['revision']:
                raise AccountError('新闻版本已更新。', 409)
            if operation['type'] == 'news_delete':
                db.execute('DELETE FROM news WHERE event_id=?', (row['event_id'],))
                result = {'deleted': True, 'id': row['event_id']}
            else:
                db.execute('UPDATE news SET ' + ','.join(key + '=?' for key in values) + ' WHERE event_id=?', tuple(values.values()) + (row['event_id'],))
                result = dict(db.execute('SELECT * FROM news WHERE event_id=?', (row['event_id'],)).fetchone())
                result['revision'] = row['revision'] + 1
            db.execute('INSERT OR REPLACE INTO admin_news_versions VALUES (?,?)', (row['event_id'], row['revision'] + 1))
            return self.game._remember(db, user, payload, operation['type'], result)


class AdminHandlerMixin:
    def handle_admin(self):
        path = urlsplit(self.path).path.rstrip('/')
        if not path.startswith('/api/admin/') and not path.startswith('/api/world/'):
            return False
        self.close_connection = True
        try:
            user = self.current_account(required=True)
            store, world = self.server.admin, self.server.world
            is_world = path.startswith('/api/world/')
            if not is_world:
                store.require_admin(user)
            if self.command in ('GET', 'HEAD'):
                archive = re.fullmatch(r'/api/admin/game/sessions/([a-zA-Z0-9_-]{1,128})/log', path)
                if archive:
                    body = store.game.session_log_text(user, archive[1])
                    self.account_response(200, body, mime='text/plain; charset=utf-8', headers={'Content-Disposition': 'attachment; filename="tiankang-' + archive[1] + '.txt"'})
                    return True
                result = self._admin_get(store, world, user, path)
                if isinstance(result, bytes):
                    self.account_response(200, result, mime='image/png')
                    return True
            elif self.command == 'POST' and not is_world:
                self.require_account_write()
                self.server.accounts.throttle('admin:' + user['id'], 500, 3600)
                payload = self.read_account_json(maximum=(48 if path == '/api/admin/map/assets' else 12) * 1024 * 1024)
                if path in ('/api/admin/game/pause', '/api/admin/game/resume', '/api/admin/game/end'):
                    operation = {'pause': store.game.pause_game, 'resume': store.game.resume_game, 'end': store.game.end_game}[path.rsplit('/', 1)[-1]]
                    result = operation(user, payload)
                else:
                    with store.lock:
                        result = self._admin_post(store, world, user, path, payload)
            else:
                raise AccountError('不支持此操作。', 405)
            self.account_response(200, result)
        except AccountError as error:
            self.account_response(error.status, {'error': str(error)})
        except (sqlite3.Error, OSError):
            self.account_response(503, {'error': '管理员数据暂时不可用。'})
        except (ValueError, TypeError, KeyError):
            self.account_response(400, {'error': '请求格式无效。'})
        return True

    def _admin_get(self, store, world, user, path):
        query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        if any(len(values) != 1 for values in query.values()):
            raise AccountError('查询参数无效。')
        values = {key: items[0] for key, items in query.items()}
        if path == '/api/world/map':
            state = world.read()
            return dict(state['map'], edits=state['edits'], revision=state['revision'])
        if path == '/api/world/buildings':
            return world.catalogue()
        if path == '/api/world/state':
            return {'revision': world.read()['revision']}
        if path.startswith('/api/world/assets/'):
            return world.get_asset(path[len('/api/world/assets/'):])
        if path == '/api/admin/bootstrap':
            return store.bootstrap(user)
        if path == '/api/admin/actors':
            return store.actors(user, values)
        if path.startswith('/api/admin/actors/'):
            if values:
                raise AccountError('人物筛选无效。')
            return store.actor(user, unquote(path[len('/api/admin/actors/'):]))
        if path == '/api/admin/game/sessions':
            if values:
                raise AccountError('查询参数无效。')
            return store.game.list_sessions(user)
        if path == '/api/admin/profiles':
            if set(values) - {'q', 'query', 'status', 'characterId'}:
                raise AccountError('筛选条件无效。')
            if 'q' in values:
                values['query'] = values.pop('q')
            return store.characters.admin_profiles(user, values)
        if path == '/api/admin/places':
            state = world.read()
            return {key: state[key] for key in ('revision', 'places', 'map')}
        if path == '/api/admin/map':
            return world.read()
        if path == '/api/admin/map/history':
            return {'versions': world.history()}
        if path == '/api/admin/runs':
            return store.runs(user, values)
        if path.startswith('/api/admin/runs/'):
            return store.run(user, unquote(path[len('/api/admin/runs/'):]))
        if path == '/api/admin/dialogues':
            return store.dialogues(user, values)
        if path.startswith('/api/admin/dialogues/'):
            if values:
                raise AccountError('对话筛选无效。')
            return store.dialogue(user, unquote(path[len('/api/admin/dialogues/'):]))
        if path == '/api/admin/tasks':
            return store.tasks(user)
        if path == '/api/admin/decisions':
            return {'tasks': store.game.tasks(user, True)}
        raise AccountError('接口不存在。', 404)

    def _admin_post(self, store, world, user, path, payload):
        if path == '/api/admin/command':
            return store.command(user, payload)
        if path == '/api/admin/map/assets':
            fields(payload, {'dataUrl'})
            return world.upload_asset(user, payload['dataUrl'])
        if path == '/api/admin/map':
            if not isinstance(payload, dict) or set(payload) - {'operations', 'revision', 'expectedRevision', 'requestId'} or 'operations' not in payload or 'requestId' not in payload or ('revision' in payload) == ('expectedRevision' in payload):
                raise AccountError('地图请求格式无效。')
            return world.update(user, payload['operations'], payload.get('revision', payload.get('expectedRevision')), payload['requestId'])
        match = re.fullmatch(r'/api/admin/profiles/([a-f0-9]{32})(?:/(review|delete))?', path)
        if match:
            action = {'review': store.characters.admin_review_profile, 'delete': store.characters.admin_delete_profile}.get(match[2], store.characters.admin_save_profile)
            result = action(user, match[1], payload)
            store.sync_profiles()
            return {'profile': result}
        match = re.fullmatch(r'/api/admin/places/([A-Za-z0-9_-]+)(?:/(delete|restore))?', path)
        if match:
            allowed = {'revision', 'expectedRevision', 'requestId'} | ({'patch'} if not match[2] else {'eraseMap', 'rect', 'color'} if match[2] == 'delete' else set())
            if set(payload) - allowed or 'requestId' not in payload or ('revision' in payload) == ('expectedRevision' in payload) or not match[2] and 'patch' not in payload:
                raise AccountError('地点请求格式无效。')
            operation = {'type': 'place_' + (match[2] or 'edit'), 'id': match[1]}
            operation.update({key: value for key, value in payload.items() if key not in ('revision', 'expectedRevision', 'requestId')})
            return world.update(user, [operation], payload.get('revision', payload.get('expectedRevision')), payload['requestId'])
        raise AccountError('接口不存在。', 404)
