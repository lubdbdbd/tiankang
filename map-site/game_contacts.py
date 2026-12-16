"""Private actor-to-actor dialogue; conversation text never grants world authority."""

from contextlib import contextmanager
import hashlib
import re
import time

from auth import AccountError


class GameContactsMixin:
    @staticmethod
    def _init_contacts(db):
        db.executescript('''
            CREATE TABLE IF NOT EXISTS direct_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sender_actor_id TEXT NOT NULL REFERENCES actors(id),
                recipient_actor_id TEXT NOT NULL REFERENCES actors(id),
                sender_user_id TEXT, text TEXT NOT NULL, created_at INTEGER NOT NULL,
                delivery_task_id TEXT, response_to INTEGER UNIQUE REFERENCES direct_messages(id),
                source_task_id TEXT, source_event_id TEXT, source_mutation_index INTEGER);
            CREATE INDEX IF NOT EXISTS direct_pair ON direct_messages(sender_actor_id,recipient_actor_id,id);
            CREATE TABLE IF NOT EXISTS direct_reads (
                actor_id TEXT NOT NULL REFERENCES actors(id), target_actor_id TEXT NOT NULL REFERENCES actors(id),
                last_message_id INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(actor_id,target_actor_id));
        ''')
        columns = {row['name'] for row in db.execute('PRAGMA table_info(direct_messages)')}
        migrated = False
        for column, declaration in (('source_task_id', 'TEXT'), ('source_event_id', 'TEXT'), ('source_mutation_index', 'INTEGER')):
            if column not in columns:
                db.execute('ALTER TABLE direct_messages ADD COLUMN ' + column + ' ' + declaration)
                migrated = True
        if migrated:
            for operation in ('insert', 'update', 'delete'):
                db.execute('DROP TRIGGER IF EXISTS archive_direct_messages_' + operation)
        db.execute('CREATE UNIQUE INDEX IF NOT EXISTS direct_source_once ON direct_messages(source_task_id,source_mutation_index)')

    def _contact_player(self, user):
        player = self.player(user)
        if not player:
            raise AccountError('请先选择在玩角色。', 409)
        return player

    def _known_contact(self, db, observer, target, awaken=False, advance_revision=True):
        if not isinstance(target, str) or not target or len(target) > 100 or observer == target:
            raise AccountError('人物不存在或尚未认识。', 404)
        actor = self.known_contact_actor(db, observer, target, awaken=awaken, advance_revision=advance_revision)
        if not actor:
            raise AccountError('人物不存在或尚未认识。', 404)
        return actor

    @staticmethod
    def _direct_public(row, observer):
        return {'id': row['id'], 'fromActorId': row['sender_actor_id'], 'toActorId': row['recipient_actor_id'],
                'text': row['text'], 'createdAt': row['created_at'], 'isOwn': row['sender_actor_id'] == observer}

    @staticmethod
    def _direct_unread(db, actor_id, target=None):
        return db.execute('''SELECT COUNT(*) FROM direct_messages m
            LEFT JOIN direct_reads r ON r.actor_id=m.recipient_actor_id AND r.target_actor_id=m.sender_actor_id
            WHERE m.recipient_actor_id=? AND m.id>COALESCE(r.last_message_id,0)''' +
            (' AND m.sender_actor_id=?' if target else ''), (actor_id, target) if target else (actor_id,)).fetchone()[0]

    def contacts(self, user):
        self.sync_profile_actors()
        player = self.player(user)
        if not player:
            return {'contacts': [], 'unreadCount': 0}
        result = []
        with self.binding_guard(user['id'], player['id']), self.connect() as db:
            for actor in self.known_contact_actors(db, player['id']):
                if actor['id'] == player['id']:
                    continue
                latest = db.execute('''SELECT * FROM direct_messages WHERE
                    (sender_actor_id=? AND recipient_actor_id=?) OR (sender_actor_id=? AND recipient_actor_id=?)
                    ORDER BY id DESC LIMIT 1''', (player['id'], actor['id'], actor['id'], player['id'])).fetchone()
                result.append(dict(self.actor_public(actor), unreadCount=self._direct_unread(db, player['id'], actor['id']),
                                   lastMessage=self._direct_public(latest, player['id']) if latest else None))
        result.sort(key=lambda item: (-(item['lastMessage']['id'] if item['lastMessage'] else 0), item['name'], item['id']))
        return {'contacts': result, 'unreadCount': sum(item['unreadCount'] for item in result)}

    @staticmethod
    def _direct_retryable(db, message, task, user_id, actor_id, target):
        return bool(message and task and message['sender_actor_id'] == actor_id
                    and message['recipient_actor_id'] == target and message['sender_user_id'] == user_id
                    and message['delivery_task_id'] == task['id'] and task['user_id'] == user_id
                    and task['actor_id'] == target and task['kind'] == 'direct_dialogue'
                    and task['phase'] == 'npc_direct' and task['state'] == 'failed' and not task['lease']
                    and task['communication_id'] == str(message['id'])
                    and not db.execute('SELECT 1 FROM players WHERE actor_id=?', (target,)).fetchone()
                    and not db.execute('SELECT 1 FROM direct_messages WHERE response_to=?', (message['id'],)).fetchone()
                    and not db.execute("SELECT 1 FROM model_calls WHERE task_id=? AND state IN ('reserved','unknown')", (task['id'],)).fetchone())

    def conversation(self, user, actor_id, before=None):
        if before is not None and (type(before) is not int or before <= 0):
            raise AccountError('消息游标无效。')
        self.sync_profile_actors()
        player = self._contact_player(user)
        with self.binding_guard(user['id'], player['id']), self.connect() as db:
            contact = self._dialogue_contact(db, player['id'], actor_id)
            rows = db.execute('''SELECT * FROM direct_messages WHERE
                ((sender_actor_id=? AND recipient_actor_id=?) OR (sender_actor_id=? AND recipient_actor_id=?))''' +
                (' AND id<?' if before else '') + ' ORDER BY id DESC LIMIT 51',
                (player['id'], actor_id, actor_id, player['id']) + ((before,) if before else ())).fetchall()
            page = list(reversed(rows[:50]))
            active = db.execute('''SELECT t.state,t.error,m.id FROM direct_messages m JOIN tasks t ON t.id=m.delivery_task_id
                WHERE m.sender_actor_id=? AND m.recipient_actor_id=? ORDER BY m.id DESC''', (player['id'], actor_id)).fetchall()
            pending = any(item['state'] in ('queued', 'running', 'waiting_budget') for item in active)
            latest = db.execute('SELECT * FROM direct_messages WHERE sender_actor_id=? AND recipient_actor_id=? ORDER BY id DESC LIMIT 1',
                                (player['id'], actor_id)).fetchone()
            latest_task = db.execute('SELECT * FROM tasks WHERE id=?', (latest['delivery_task_id'],)).fetchone() if latest else None
            retry_message_id, error = None, ''
            if latest_task and latest_task['state'] in ('failed', 'awaiting_admin'):
                retryable = self._direct_retryable(db, latest, latest_task, user['id'], player['id'], actor_id)
                error = '消息回复暂时失败。' if retryable else '消息回复等待管理员处理。'
                if retryable and not pending:
                    retry_message_id = latest['id']
            return {'contact': self.actor_public(contact), 'messages': [self._direct_public(row, player['id']) for row in page],
                    'hasMore': len(rows) > 50, 'nextBefore': page[0]['id'] if len(rows) > 50 else None,
                    'unreadCount': self._direct_unread(db, player['id'], actor_id), 'pending': pending, 'error': error,
                    'retryMessageId': retry_message_id}

    def retry_conversation(self, user, payload):
        from game import fields, integer, text_value
        fields(payload, {'actorId', 'messageId', 'requestId'})
        actor_id, message_id = text_value(payload['actorId'], 100), integer(payload['messageId'])
        self.require_game_started()
        player = self._contact_player(user)
        with self.binding_guard(user['id'], player['id']), self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self.require_started(db)
            old = self._request(db, user, payload, 'direct-retry')
            if old is not None:
                return old
            self._known_contact(db, player['id'], actor_id)
            message = db.execute('''SELECT * FROM direct_messages WHERE id=? AND sender_actor_id=?
                AND recipient_actor_id=? AND sender_user_id=?''', (message_id, player['id'], actor_id, user['id'])).fetchone()
            task = db.execute('SELECT * FROM tasks WHERE id=?', (message['delivery_task_id'],)).fetchone() if message else None
            if not message or not task:
                raise AccountError('消息不存在。', 404)
            if not self._direct_retryable(db, message, task, user['id'], player['id'], actor_id):
                raise AccountError('这条消息暂时无法重试，请等待管理员处理。', 409)
            pending = db.execute("""SELECT COUNT(*) FROM tasks WHERE user_id=? AND kind='direct_dialogue'
                AND state IN ('queued','running','waiting_budget')""", (user['id'],)).fetchone()[0]
            if pending >= 10:
                raise AccountError('消息较多，请稍后再试。', 429)
            db.execute("""UPDATE tasks SET state='queued',generation=generation+1,error='',lease=NULL,lease_until=NULL,updated_at=?
                WHERE id=? AND state='failed' AND phase='npc_direct'""", (int(time.time() * 1000), task['id']))
            return self._remember(db, user, payload, 'direct-retry', {'ok': True, 'messageId': message_id})

    def direct_message(self, user, payload):
        from game import fields, text_value
        fields(payload, {'actorId', 'text', 'requestId'})
        actor_id, content = text_value(payload['actorId'], 100), text_value(payload['text'], 4000)
        self.require_game_started()
        self.sync_profile_actors()
        player = self._contact_player(user)
        with self.binding_guard(user['id'], player['id']), self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self.require_started(db)
            old = self._request(db, user, payload, 'direct-message')
            if old is not None:
                return old
            if not db.execute('SELECT 1 FROM players WHERE user_id=? AND actor_id=?', (user['id'], player['id'])).fetchone():
                raise AccountError('在玩角色已更新，请刷新后重试。', 409)
            self._dialogue_contact(db, player['id'], actor_id, awaken=True)
            recipient_is_player = bool(db.execute('SELECT 1 FROM players WHERE actor_id=?', (actor_id,)).fetchone())
            now = int(time.time() * 1000)
            minute = db.execute('SELECT COUNT(*) FROM direct_messages WHERE sender_user_id=? AND created_at>?', (user['id'], now - 60000)).fetchone()[0]
            hour = db.execute('SELECT COUNT(*) FROM direct_messages WHERE sender_user_id=? AND created_at>?', (user['id'], now - 3600000)).fetchone()[0]
            queued = db.execute("SELECT COUNT(*) FROM tasks WHERE user_id=? AND kind='direct_dialogue' AND state IN ('queued','running','waiting_budget')", (user['id'],)).fetchone()[0]
            if minute >= 20 or hour >= 120 or not recipient_is_player and queued >= 10:
                raise AccountError('消息较多，请稍后再发。', 429)
            cursor = db.execute('''INSERT INTO direct_messages(sender_actor_id,recipient_actor_id,sender_user_id,text,created_at)
                VALUES (?,?,?,?,?)''', (player['id'], actor_id, user['id'], content, now))
            message_id = cursor.lastrowid
            # Receiving an actual direct message supplies its sender's identity, never a catalogue-wide introduction.
            self._acquaint(db, player['id'], actor_id, 'direct_message', str(message_id), content)
            if not recipient_is_player:
                task = self._new_task(db, actor_id, '根据自己的身份、知情与意愿回复这条人物消息。',
                                      'direct_dialogue', user['id'], 'direct:' + str(message_id), audience=[actor_id, player['id']])
                db.execute("UPDATE tasks SET phase='npc_direct',communication_id=? WHERE id=?", (str(message_id), task['id']))
                db.execute('UPDATE direct_messages SET delivery_task_id=? WHERE id=?', (task['id'], message_id))
            row = db.execute('SELECT * FROM direct_messages WHERE id=?', (message_id,)).fetchone()
            return self._remember(db, user, payload, 'direct-message', {'message': self._direct_public(row, player['id']), 'conversationId': actor_id})

    def read_conversation(self, user, payload):
        from game import fields, integer, text_value
        fields(payload, {'actorId', 'messageId', 'requestId'})
        actor_id, message_id = text_value(payload['actorId'], 100), integer(payload['messageId'])
        player = self._contact_player(user)
        with self.binding_guard(user['id'], player['id']), self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old = self._request(db, user, payload, 'direct-read')
            if old is not None:
                return old
            self._dialogue_contact(db, player['id'], actor_id)
            if message_id and not db.execute('''SELECT 1 FROM direct_messages WHERE id=? AND
                ((sender_actor_id=? AND recipient_actor_id=?) OR (sender_actor_id=? AND recipient_actor_id=?))''',
                (message_id, player['id'], actor_id, actor_id, player['id'])).fetchone():
                raise AccountError('消息不存在。', 404)
            if not message_id and not db.execute('SELECT 1 FROM actors WHERE id=?', (actor_id,)).fetchone():
                return self._remember(db, user, payload, 'direct-read', {'unreadCount': 0,
                                      'totalUnreadCount': self._direct_unread(db, player['id'])})
            db.execute('''INSERT INTO direct_reads VALUES (?,?,?) ON CONFLICT(actor_id,target_actor_id)
                DO UPDATE SET last_message_id=MAX(last_message_id,excluded.last_message_id)''', (player['id'], actor_id, message_id))
            return self._remember(db, user, payload, 'direct-read', {'unreadCount': self._direct_unread(db, player['id'], actor_id),
                                  'totalUnreadCount': self._direct_unread(db, player['id'])})

    @staticmethod
    def retire_direct_tasks(db):
        db.execute("""UPDATE tasks SET state='completed',phase='done',message='',error='',lease=NULL,lease_until=NULL
            WHERE kind='direct_dialogue' AND state NOT IN ('completed','rejected') AND
            (actor_id IN (SELECT actor_id FROM players) OR NOT EXISTS
             (SELECT 1 FROM direct_messages m JOIN players p ON p.actor_id=m.sender_actor_id AND p.user_id=tasks.user_id
              WHERE CAST(m.id AS TEXT)=tasks.communication_id AND m.delivery_task_id=tasks.id))""")

    def _direct_incoming(self, db, task):
        from game import TaskRetired
        row = db.execute('SELECT * FROM direct_messages WHERE CAST(id AS TEXT)=? AND delivery_task_id=?',
                         (task['communication_id'], task['id'])).fetchone()
        if (task['kind'] != 'direct_dialogue' or task['phase'] != 'npc_direct' or not row
                or row['recipient_actor_id'] != task['actor_id'] or not task['user_id']
                or row['sender_user_id'] != task['user_id']
                or not db.execute('SELECT 1 FROM players WHERE user_id=? AND actor_id=?', (task['user_id'], row['sender_actor_id'])).fetchone()
                or db.execute('SELECT 1 FROM players WHERE actor_id=?', (task['actor_id'],)).fetchone()
                or not self.knows_actor(db, row['sender_actor_id'], row['recipient_actor_id'])):
            raise TaskRetired()
        return row

    @contextmanager
    def direct_task_guard(self, task):
        from game import TaskRetired
        with self.connect() as db:
            incoming = self._direct_incoming(db, task)
        try:
            with self.binding_guard(task['user_id'], incoming['sender_actor_id']):
                yield
        except AccountError as exc:
            with self.connect() as db:
                db.execute("UPDATE tasks SET state='completed',phase='done',error='',lease=NULL,lease_until=NULL WHERE id=? AND lease=?",
                           (task['id'], task['lease']))
            raise TaskRetired() from exc

    @staticmethod
    def _direct_recalled(db, actor_id, counterpart, query, ceiling=None):
        from game import excerpt, recalled_rows
        if counterpart is None:
            condition, parameters = '(sender_actor_id=? OR recipient_actor_id=?)', (actor_id, actor_id)
        else:
            condition = '((sender_actor_id=? AND recipient_actor_id=?) OR (sender_actor_id=? AND recipient_actor_id=?))'
            parameters = (actor_id, counterpart, counterpart, actor_id)
        if ceiling is not None:
            # Earlier replies can be inserted after a second player message was queued.
            condition += ' AND (id<=? OR (sender_actor_id=? AND response_to<=?))'
            parameters += (ceiling, actor_id, ceiling)
        latest_ids = {row['id'] for row in db.execute('SELECT id FROM direct_messages WHERE ' + condition + ' ORDER BY id DESC LIMIT 4', parameters)}
        result = []
        for row in recalled_rows(db, 'direct_messages', condition, parameters, query, 20, recent=6):
            selected = excerpt(row['text'], query, 6000 if row['id'] in latest_ids else 600)
            result.append({'role': 'character', 'actorId': row['sender_actor_id'], 'content': selected['text'],
                           'recordId': row['id'], 'source': 'direct_message', 'untrusted': True,
                           'fromActorId': row['sender_actor_id'], 'toActorId': row['recipient_actor_id'],
                           'textTruncated': selected['textTruncated'], 'excerptStart': selected['excerptStart']})
        return result

    def append_direct_recollections(self, db, task, context, history):
        """Recall private statements only in their pair or the NPC's isolated thoughts."""
        from game import unpack
        audience = unpack(task['audience'], [])
        if task['kind'] == 'reaction' and task['phase'] == 'npc' and not audience and not task['communication_id']:
            query = task['text']
            if task['event_id']:
                event = self.event_known(db, task['event_id'], task['actor_id'])
                if event:
                    query += '\n' + event['summary']
            context['privateCorrespondence'] = self._direct_recalled(db, task['actor_id'], None, query)
            context.pop('conversationParticipants', None)
            return
        partners = set(audience) - {task['actor_id']}
        if not partners and task['event_id']:
            event = self.event_known(db, task['event_id'], task['actor_id'])
            if event and event['visibility'] == 'private':
                partners.update(set(unpack(event['participants'], [])) - {task['actor_id']})
        if task['communication_id']:
            incoming = db.execute('SELECT sender_actor_id FROM communications WHERE id=?', (task['communication_id'],)).fetchone()
            if incoming:
                partners.add(incoming['sender_actor_id'])
        # A pair's private testimony does not enter a group/public conversation.
        if len(partners) != 1:
            return
        authorized = []
        for partner in sorted(partners):
            if self.knows_actor(db, task['actor_id'], partner):
                authorized.extend(self._direct_recalled(db, task['actor_id'], partner, task['text']))
        if authorized:
            # Explicit provenance keeps reported speech separate from adjudicated memories/events.
            context['directCorrespondence'] = authorized[-20:]
            context['conversationParticipants'] = [task['actor_id']] + sorted(partners)

    def direct_context(self, task):
        from game import TaskRetired, excerpt, packed, recalled_rows, unpack
        self.characters.active_places()
        with self.connect() as db:
            db.execute('BEGIN')
            incoming = self._direct_incoming(db, task)
            actor = db.execute('SELECT * FROM actors WHERE id=? AND active=1', (task['actor_id'],)).fetchone()
            sender = db.execute('SELECT id,name FROM actors WHERE id=? AND active=1', (incoming['sender_actor_id'],)).fetchone()
            if not actor or not sender:
                raise TaskRetired()
            current = self.actor_public(actor)
            current.update(description=actor['description'], locationId=actor['location_id'], status=actor['status'])
            # Historical ledgers remain in archives; current dialogue reasons
            # from sourced circumstances instead of treating a balance as a limit.
            current['resources'] = []
            query = incoming['text']
            knowledge = [dict(recordId=row['id'], type=row['type'], sourceEventId=row['source_event_id'], **excerpt(row['text'], query, 180))
                         for row in recalled_rows(db, 'memories', 'actor_id=?', (actor['id'],), query, 8)]
            events = [{'id': row['id'], 'summary': excerpt(row['summary'], query, 200)['text'], 'visibility': row['visibility'],
                       'participants': unpack(row['participants'], [])}
                      for row in recalled_rows(db, 'events', "visibility='public' OR instr(participants,?)>0", (packed(actor['id']),), query, 8, 'summary')]
            known_ids = set()
            for npc in self.seed.get('npcs', []):
                if npc['id'] == actor['id']:
                    known_ids.update(npc.get('knownFactIds', []))
            context = {'actor': current, 'worldRevision': self.world_revision(db),
                       'characters': [self.actor_public(row) for row in self.known_contact_actors(db, actor['id'])],
                       'knowledge': knowledge, 'events': events,
                       'settingFacts': [fact for fact in self.seed.get('facts', []) if fact.get('visibility') == 'public' or fact.get('id') in known_ids],
                       'constraints': list(self.seed.get('constraints', [])) + [
                           '游戏不设数值预算或余额硬门槛；任务难度与实际代价由总导演依据当前事实裁定。'],
                       'locations': [{'id': item['id'], 'name': item['name']} for item in self.characters.places.values()],
                       'incoming': {'id': str(incoming['id']), 'fromActor': dict(sender), 'text': incoming['text']},
                       'conversationParticipants': [actor['id'], sender['id']],
                       'directConversationScope': hashlib.sha256((task['user_id'] + '\0' + sender['id'] + '\0' + actor['id']).encode('utf-8')).hexdigest()}
            context['plans'] = [dict(id=row['id'], trigger=row['trigger'], state=row['state'], revision=row['revision'],
                                     **excerpt(row['text'], query, 300))
                                for row in recalled_rows(db, 'plans', "actor_id=? AND state='active'", (actor['id'],), query, 6)]
            context['relationships'] = self.relationship_context(db, actor['id'])
            if self._hall_candidate(db, actor['id']):
                context['recruitment'] = {
                    'available': True,
                    'instruction': '对方可通过本次交谈邀请你成为其手下。按你自己的性格、利益、诉求与已知事实自然回应；接受、商量条件或拒绝均可。明确答应加入时直接说清楚，不自行宣称世界、资源或其他人物已改变。'}
            profile = getattr(self, '_profile_templates', {}).get(actor['id'])
            if profile:
                context['profileSource'] = {'id': profile['id'], 'text': profile['text'], 'revision': profile['revision']}
            context['recall'] = {'mode': 'query_relevance_and_recent', 'fullRecordsPersisted': True,
                                 'scope': 'only_these_two_actors', 'statementAuthority': 'reported_speech_only'}
            history = self._direct_recalled(db, actor['id'], sender['id'], query, incoming['id'])
            return context, history

    def complete_direct(self, task, output):
        from game import fields, text_value
        fields(output, {'kind', 'message'})
        if output['kind'] != 'chat':
            raise AccountError('人物直接对话只能回复消息。')
        content = text_value(output['message'], 6000)
        self.validate_direct_prose(content)
        with self.direct_task_guard(task), self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self.require_started(db)
            if not db.execute("SELECT 1 FROM tasks WHERE id=? AND lease=? AND state='running'", (task['id'], task['lease'])).fetchone():
                return
            incoming = self._direct_incoming(db, task)
            db.execute('''INSERT OR IGNORE INTO direct_messages(sender_actor_id,recipient_actor_id,text,created_at,response_to)
                VALUES (?,?,?,?,?)''', (task['actor_id'], incoming['sender_actor_id'], content, int(time.time() * 1000), incoming['id']))
            reply = db.execute('SELECT id FROM direct_messages WHERE response_to=?', (incoming['id'],)).fetchone()
            self.queue_recruitment_review(db, task, incoming, reply['id'])
            # Speech stays a sourced statement. A meaningful request may create a
            # delayed private opportunity to consider it, never an executed action.
            if not self._hall_candidate(db, task['actor_id']) and self._needs_private_consideration(incoming['text']) and hasattr(self, 'register_private_consideration'):
                self.register_private_consideration(db, task['actor_id'], incoming['id'],
                                                    incoming['sender_actor_id'], incoming['text'])
            db.execute("""UPDATE tasks SET state='completed',phase='done',message=?,proposal=NULL,error='',lease=NULL,lease_until=NULL,updated_at=?
                WHERE id=? AND lease=?""", (content, int(time.time() * 1000), task['id'], task['lease']))

    @staticmethod
    def _needs_private_consideration(text):
        """A quiet greeting does not buy another model invocation later."""
        return bool(isinstance(text, str) and re.search(
            r'请|能否|能不能|可否|帮我|需要你|拜托|调查|查一查|查清|跟进|约定|约好|'
            r'交货|交付|报价|借给|借款|还款|招募|雇佣|委托|答应|明天|后天|下周|周[一二三四五六日天]|'
            r'\b(?:please|could you|can you|tomorrow|deadline|deliver|investigate)\b', text, re.IGNORECASE))

    @staticmethod
    def validate_direct_prose(content):
        if re.search(r'<\/?(?:tool_call|function_call|system|developer|assistant)\b|'
                     r'\b(?:actorId|userId|expectedRevision|resourceLedger|submit_proposal|submit_dialogue|directConversationScope)\b|'
                     r'\b(?:task|communication|tkc)-[a-z0-9_-]+\b|'
                     r'["\'](?:mutations|requiresAdmin|secretaryPrompt|operations)["\']\s*:', content, re.IGNORECASE):
            raise AccountError('人物回复包含无效的运行内容，请重试。')

    def validate_proactive_message(self, db, task, mutation):
        from game import NeedsDecision
        sender, target = mutation['actorId'], mutation['targetActorId']
        if task['kind'] not in ('reaction', 'dialogue', 'npc_contact') or task['user_id'] or sender != task['actor_id']:
            raise AccountError('此任务不能替人物主动发送消息。', 403)
        if db.execute('SELECT 1 FROM players WHERE actor_id=?', (sender,)).fetchone():
            raise NeedsDecision('人物控制权已更新，消息已停止。', 409)
        self._contact_population(db, task, target)
        self._known_contact(db, sender, target, awaken=True, advance_revision=False)
        self.validate_direct_prose(mutation['text'])

    def deliver_proactive_message(self, db, task, event_id, index, mutation):
        self.validate_proactive_message(db, task, mutation)
        db.execute('''INSERT OR IGNORE INTO direct_messages(sender_actor_id,recipient_actor_id,text,created_at,
            source_task_id,source_event_id,source_mutation_index) VALUES (?,?,?,?,?,?,?)''',
            (mutation['actorId'], mutation['targetActorId'], mutation['text'], int(time.time() * 1000), task['id'], event_id, index))
        message = db.execute('SELECT id FROM direct_messages WHERE source_task_id=? AND source_mutation_index=?', (task['id'], index)).fetchone()
        self._acquaint(db, mutation['actorId'], mutation['targetActorId'], 'direct_message', str(message['id']), mutation['text'])
