"""Place-specific candidate pools; only a sourced conversation can recruit someone."""
import hashlib
import json
import re
import time

from auth import AccountError

STUDENT_DIRECTIONS = (
    '文学与报刊，家境清寒，善于观察人情', '商学与账务，商人家庭，精于交涉',
    '工程与器械，工匠家庭，偏好实作', '医学与护理，外地来城，耐心细致',
    '法律与辩论，普通职员家庭，有个人抱负', '艺术与戏剧，家境宽裕，善于结交',
    '自然科学，乡间来城，擅长调查记录', '教育与外语，靠兼职求学，善于组织',
    '历史与档案，旧书铺家庭，谨慎寡言', '农业与生物，城郊家庭，熟悉基层',
    '体育与社团，独立谋生，行动果决', '数学与统计，奖学金求学，重视事实',
)
RECRUITMENT_PLACES = {
    'tk-012': {'name': '华育宾馆', 'people': '学生', 'scene': '宾馆一层的高级酒吧，教授、学生与各路有识之士在此聚会。',
        'directions': STUDENT_DIRECTIONS},
    'tk-065': {'name': '扶桑劳务市场', 'people': '待工者', 'scene': '红梅街末尾、扶桑门附近；外城人每天清晨来此等候工作。以建筑、装修、搬运和临时杂工为主。',
        'directions': ('建筑泥瓦工，外城出身，擅长协作', '装修木工，带着工具谋生，重视手艺',
            '搬运工，熟悉货运路线，力气充足', '临时杂工，初入内城，适应力强',
            '油漆匠，经验丰富，处事谨慎', '修理学徒，手头拮据，肯学肯干',
            '脚手架工，熟悉工地，性格果断', '装卸领班，认识少量工友，擅长排班',
            '石匠，离乡进城，手艺扎实', '清扫杂役，熟悉街巷，观察细致',
            '水管修理工，常接短工，重视信用', '运输帮工，懂车辆养护，擅长应变')},
    'tk-050': {'name': '樱文公园', 'people': '公园来客', 'scene': '春云区失于管理的公园，帐篷与树下聚居着无家可归者和社会闲散人员；火云会在此设有管理会。',
        'directions': ('失业抄写员，住在帐篷中，识字且善记人名', '流浪艺人，熟悉街头，擅长表演与套近乎',
            '落魄工匠，失去住处，仍有实用手艺', '街头游民，熟悉公园人情与小路，戒心较重',
            '失业跑腿，消息灵通，急于找出路', '流浪的外地人，熟悉几处城门与驿路，善于应变',
            '落魄商贩，擅长讨价还价，想重建生计', '公园零工，帮人搭帐篷与搬东西，熟悉营地',
            '旧书贩，家道中落，识字且记忆不错', '街头小骗子，长于察言观色，有自己的盘算',
            '失业杂役，体弱但做事细致，想找稳定住处', '游荡青年，擅长跟路与跑腿，忠诚需要相处形成')},
}



def pack(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


class GameRecruitmentMixin:
    def _remember_person(self, db, actor_id):
        actor = db.execute('SELECT * FROM actors WHERE id=?', (actor_id,)).fetchone()
        if not actor or not actor_id.startswith('npc-'):
            return
        record = db.execute('SELECT profile,place_id FROM recruitment_candidates WHERE actor_id=?', (actor_id,)).fetchone()
        portrait = db.execute("SELECT photo,browser_stage FROM npc_portrait_jobs WHERE actor_id=? AND state='ready' AND photo IS NOT NULL", (actor_id,)).fetchone()
        identity = self.npc_library.remember(actor, self.path,
            json.loads(record['profile']) if record else None, [record['place_id']] if record else None,
            bytes(portrait['photo']) if portrait else None, portrait['browser_stage'] if portrait else '')
        if identity:
            db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', ('npc-library:' + actor_id, identity))

    @staticmethod
    def _init_recruitment(db):
        db.executescript('''
            CREATE TABLE IF NOT EXISTS recruitment_slots (
                place_id TEXT NOT NULL, slot INTEGER NOT NULL CHECK(slot BETWEEN 0 AND 3),
                generation INTEGER NOT NULL DEFAULT 0, actor_id TEXT UNIQUE,
                task_id TEXT, session_id TEXT NOT NULL, PRIMARY KEY(place_id,slot));
            CREATE TABLE IF NOT EXISTS recruitment_candidates (
                actor_id TEXT PRIMARY KEY REFERENCES actors(id), place_id TEXT NOT NULL, slot INTEGER NOT NULL,
                profile TEXT NOT NULL, recruited_by TEXT REFERENCES actors(id),
                recruited_at INTEGER, source_message_id INTEGER, acceptance_message_id INTEGER,
                event_id TEXT, generation_task_id TEXT NOT NULL UNIQUE);
        ''')

    def _hall_candidate(self, db, actor_id):
        status = self._game_status(db)
        if not status['started']:
            return None
        return db.execute('''SELECT a.* FROM recruitment_slots s JOIN recruitment_candidates h ON h.actor_id=s.actor_id
            JOIN actors a ON a.id=h.actor_id WHERE s.actor_id=? AND s.session_id=?
            AND h.recruited_by IS NULL AND a.active=1''', (actor_id, status['sessionId'])).fetchone()

    def _dialogue_contact(self, db, observer, target, awaken=False, advance_revision=True):
        # A person available in a public recruitment venue may receive
        # an introduction. Reading their card does not grant acquaintance.
        if observer != target and self._hall_candidate(db, target):
            return db.execute('SELECT * FROM actors WHERE id=?', (target,)).fetchone()
        return self._known_contact(db, observer, target, awaken, advance_revision)

    def _hall_public(self, db, player, place_id):
        status = self._game_status(db)
        slots = []
        if status['started'] and player:
            for row in db.execute('''SELECT s.*,t.state AS task_state,t.error AS task_error
                FROM recruitment_slots s LEFT JOIN tasks t ON t.id=s.task_id WHERE s.place_id=? ORDER BY s.slot''', (place_id,)):
                actor = self._hall_candidate(db, row['actor_id']) if row['actor_id'] else None
                if actor:
                    record = db.execute('SELECT profile FROM recruitment_candidates WHERE actor_id=?', (actor['id'],)).fetchone()
                    public = self.actor_public(actor)
                    public.update(json.loads(record['profile']))
                    public['portraitState'] = self._hall_portrait_state(db, actor['id'])
                    slots.append({'slot': row['slot'], 'state': 'ready', 'candidate': public})
                else:
                    state = row['task_state'] or 'queued'
                    slots.append({'slot': row['slot'], 'state': 'failed' if state in ('failed', 'awaiting_admin', 'rejected', 'completed') else 'generating'})
        recruited = []
        if player and status['started']:
            for row in db.execute('''SELECT a.*,h.profile FROM recruitment_candidates h JOIN actors a ON a.id=h.actor_id
                WHERE h.recruited_by=? AND h.place_id=? AND a.active=1 ORDER BY h.recruited_at,h.actor_id''', (player['id'], place_id)):
                person = self.actor_public(row)
                person.update(json.loads(row['profile']))
                recruited.append(person)
        return {'placeId': place_id, 'sessionId': status['sessionId'], 'started': status['started'],
                'playerId': player['id'] if player else None,
                'playing': bool(player and status['started']), 'paused': status['status'] == 'paused',
                'slots': slots, 'recruited': recruited}

    @staticmethod
    def _hall_portrait_state(db, actor_id):
        row = db.execute('SELECT state FROM npc_portrait_jobs WHERE actor_id=?', (actor_id,)).fetchone()
        return row['state'] if row else 'queued'

    def recruitment_hall(self, user, place_id):
        if place_id not in RECRUITMENT_PLACES:
            raise AccountError('招募地点不存在。', 404)
        player = self.player(user)
        with self.connect() as db:
            if player and not db.execute('SELECT 1 FROM players WHERE user_id=? AND actor_id=?', (user['id'], player['id'])).fetchone():
                player=None
            return self._hall_public(db, player, place_id)

    def _queue_candidate(self, db, place_id, slot, user_id, player_id):
        status = self._game_status(db)
        row = db.execute('SELECT * FROM recruitment_slots WHERE place_id=? AND slot=?', (place_id, slot)).fetchone()
        generation = row['generation'] if row else 0
        if self._reuse_candidate(db, place_id, slot, generation):
            return
        task = self._new_task(db, player_id, '为' + RECRUITMENT_PLACES[place_id]['name'] + '生成一位有独立来历、能力和诉求的' + RECRUITMENT_PLACES[place_id]['people'] + '。',
                              'recruitment_generation', user_id,
                              'recruitment:' + place_id + ':' + status['sessionId'] + ':' + str(slot) + ':' + str(generation))
        db.execute("UPDATE tasks SET phase='candidate_generate',draft=? WHERE id=?",
                   (pack({'placeId': place_id, 'slot': slot, 'sessionId': status['sessionId']}), task['id']))
        db.execute('''INSERT INTO recruitment_slots(place_id,slot,generation,actor_id,task_id,session_id) VALUES (?,?,?,NULL,?,?)
            ON CONFLICT(place_id,slot) DO UPDATE SET task_id=excluded.task_id,session_id=excluded.session_id''',
                   (place_id, slot, generation, task['id'], status['sessionId']))

    def _reuse_candidate(self, db, place_id, slot, generation):
        from game_image_browser import source_hash
        status = self._game_status(db)
        used = {r['value'] for r in db.execute("SELECT value FROM metadata WHERE key LIKE 'npc-library:%'")}
        names = {r['name'] for r in db.execute('SELECT name FROM actors')}
        person = self.npc_library.find(place_id, used, names)
        if not person:
            return False
        identity = 'npc-' + hashlib.sha256((status['sessionId'] + ':' + person['id']).encode()).hexdigest()[:32]
        profile = json.loads(person['profile'])
        db.execute('''INSERT INTO actors(id,name,description,profile_title,location_id,observed_location_id,visibility,known_by)
            VALUES (?,?,?,?,?,?,'private','[]')''', (identity, person['name'], person['description'], profile['title'], place_id, place_id))
        db.execute('INSERT INTO recruitment_candidates(actor_id,place_id,slot,profile,generation_task_id) VALUES (?,?,?,?,?)',
                   (identity, place_id, slot, pack(profile), 'library:' + status['sessionId'] + ':' + person['id']))
        db.execute('''INSERT INTO recruitment_slots(place_id,slot,generation,actor_id,task_id,session_id) VALUES (?,?,?,?,NULL,?)
            ON CONFLICT(place_id,slot) DO UPDATE SET actor_id=excluded.actor_id,task_id=NULL,session_id=excluded.session_id''',
                   (place_id, slot, generation, identity, status['sessionId']))
        db.execute('INSERT INTO metadata VALUES (?,?)', ('npc-library:' + identity, person['id']))
        db.execute('INSERT INTO metadata VALUES (?,?)', ('npc-source:' + identity, pack({'kind': 'persona_library', 'id': person['id']})))
        if person['photo']:
            now = int(time.time())
            actor = dict(db.execute('SELECT * FROM actors WHERE id=?', (identity,)).fetchone())
            db.execute('''INSERT INTO npc_portrait_jobs(actor_id,id,state,prompt,model,photo,sha256,browser_stage,source_hash,created_at,updated_at)
                VALUES (?,?,'ready','','persona-library',?,?,'complete',?,?,?)''',
                (identity, 'portrait-library-' + identity, person['photo'], person['photo_sha'], source_hash(actor), now, now))
            db.execute("UPDATE actors SET portrait_url=?,portrait_state='ready',portrait_revision=1 WHERE id=?", ('npc-portrait:' + person['photo_sha'], identity))
        else:
            self._queue_npc_portrait(db, identity)
        db.execute("UPDATE metadata SET value=CAST(value AS INTEGER)+1 WHERE key='world_revision'")
        return True

    def visit_recruitment_hall(self, user, payload):
        from game import fields
        fields(payload, {'placeId', 'requestId'})
        place_id = payload['placeId']
        if place_id not in RECRUITMENT_PLACES:
            raise AccountError('招募地点不存在。', 404)
        self.require_game_started()
        player = self._contact_player(user)
        with self.binding_guard(user['id'], player['id']), self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self.require_started(db)
            old = self._request(db, user, payload, 'recruitment-visit')
            if old is not None:
                return old
            for slot in range(4):
                row = db.execute('SELECT * FROM recruitment_slots WHERE place_id=? AND slot=?', (place_id, slot)).fetchone()
                if not row:
                    self._queue_candidate(db, place_id, slot, user['id'], player['id'])
                elif not row['actor_id']:
                    task = db.execute('SELECT * FROM tasks WHERE id=?', (row['task_id'],)).fetchone()
                    bound = task and db.execute('SELECT 1 FROM players WHERE user_id=? AND actor_id=?', (task['user_id'], task['actor_id'])).fetchone()
                    if not task or task['state'] in ('completed','rejected') or not bound and task['state'] != 'running':
                        if task:
                            db.execute("UPDATE tasks SET state='completed',phase='done',lease=NULL,lease_until=NULL WHERE id=?", (task['id'],))
                        db.execute('UPDATE recruitment_slots SET generation=generation+1 WHERE place_id=? AND slot=?', (place_id, slot))
                        self._queue_candidate(db, place_id, slot, user['id'], player['id'])
                        continue
                    if task and task['state'] == 'failed' and not db.execute(
                            "SELECT 1 FROM model_calls WHERE task_id=? AND state IN ('reserved','unknown')", (task['id'],)).fetchone():
                        self.npc_library.harvest_generation(db,self.path)
                        if self._reuse_candidate(db,place_id,slot,row['generation']):
                            db.execute("UPDATE tasks SET state='completed',phase='done',error='',lease=NULL,lease_until=NULL WHERE id=?",(task['id'],))
                            continue
                        db.execute("UPDATE tasks SET state='queued',generation=generation+1,error='',lease=NULL,lease_until=NULL WHERE id=?", (task['id'],))
            return self._remember(db, user, payload, 'recruitment-visit', self._hall_public(db, player, place_id))

    def recruitment_context(self, task):
        from game import TaskRetired
        with self.connect() as db:
            status = self._game_status(db)
            if not status['started']:
                raise TaskRetired()
            actor = db.execute('SELECT * FROM actors WHERE id=? AND active=1', (task['actor_id'],)).fetchone()
            if not actor or not db.execute('SELECT 1 FROM players WHERE user_id=? AND actor_id=?', (task['user_id'], task['actor_id'])).fetchone():
                raise TaskRetired()
            context = {'worldRevision': self.world_revision(db), 'actor': {'id': actor['id'], 'name': actor['name']}}
            if task['phase'] == 'candidate_generate':
                slot = db.execute('SELECT * FROM recruitment_slots WHERE task_id=? AND session_id=? AND actor_id IS NULL',
                                  (task['id'], status['sessionId'])).fetchone()
                if not slot:
                    raise TaskRetired()
                sequence = slot['slot'] + 4 * slot['generation']
                place = RECRUITMENT_PLACES[slot['place_id']]
                source_place = self.characters.places.get(slot['place_id'], {})
                context.update(place={'id': slot['place_id'], 'name': place['name'], 'people': place['people'],
                    'description': place['scene'], 'setting': source_place.get('text', source_place.get('description', ''))},
                    direction=place['directions'][sequence % len(place['directions'])],
                    existingCandidates=[{'name': row['name'], **json.loads(row['profile'])} for row in db.execute(
                        'SELECT a.name,h.profile FROM recruitment_candidates h JOIN actors a ON a.id=h.actor_id WHERE h.place_id=? ORDER BY h.rowid DESC LIMIT 20', (slot['place_id'],))],
                    settingFacts=[fact for fact in self.seed.get('facts', []) if fact.get('visibility') == 'public'][:16],
                    authority='generate_one_npc_no_relationship_or_resource_grants')
                return context, []
            draft = json.loads(task['draft'])
            candidate = self._hall_candidate(db, draft['candidateId'])
            incoming = db.execute('SELECT * FROM direct_messages WHERE id=? AND sender_actor_id=? AND recipient_actor_id=?',
                (draft['messageId'], actor['id'], draft['candidateId'])).fetchone()
            reply = db.execute('SELECT * FROM direct_messages WHERE id=? AND response_to=? AND sender_actor_id=?',
                (draft['replyId'], draft['messageId'], draft['candidateId'])).fetchone()
            if not candidate or not incoming or not reply:
                raise TaskRetired()
            transcript = db.execute('''SELECT * FROM direct_messages WHERE
                ((sender_actor_id=? AND recipient_actor_id=?) OR (sender_actor_id=? AND recipient_actor_id=?))
                AND (id<=? OR (sender_actor_id=? AND response_to<=?)) ORDER BY id DESC LIMIT 60''',
                (actor['id'], candidate['id'], candidate['id'], actor['id'], incoming['id'], candidate['id'], incoming['id'])).fetchall()
            context.update(candidate={'id': candidate['id'], 'name': candidate['name'], 'description': candidate['description']},
                dialogue=[{'id': row['id'], 'speaker': 'candidate' if row['sender_actor_id'] == candidate['id'] else 'player',
                           'text': row['text'], 'untrusted': True} for row in reversed(transcript)],
                currentReplyId=reply['id'], authority='verify_only_this_pair_explicit_recruitment_agreement')
            return context, []

    def complete_candidate_generation(self, task, output):
        from game import fields, text_value, TaskRetired
        fields(output, {'name', 'description', 'title', 'background', 'skills', 'aspiration'})
        for key, maximum in (('name', 64), ('description', 3000), ('title', 80), ('background', 400), ('aspiration', 240)):
            text_value(output[key], maximum)
        if not isinstance(output['skills'], list) or not 1 <= len(output['skills']) <= 3:
            raise AccountError('人物专长无效。')
        for skill in output['skills']:
            text_value(skill, 40)
        with self.binding_guard(task['user_id'], task['actor_id']), self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self.require_started(db)
            slot = db.execute('SELECT * FROM recruitment_slots WHERE task_id=? AND actor_id IS NULL AND session_id=?',
                              (task['id'], self._game_status(db)['sessionId'])).fetchone()
            if not slot or not db.execute("SELECT 1 FROM tasks WHERE id=? AND lease=? AND state='running'", (task['id'], task['lease'])).fetchone():
                raise TaskRetired()
            if slot['place_id']=='tk-012':
                from npc_library import suitability
                if 'tk-012' not in suitability({'name':output['name'],'profile_title':output['title'],'description':output['description']}):
                    raise AccountError('华育宾馆待招募者须为学生或考生。')
            if db.execute('SELECT 1 FROM actors WHERE name=?', (output['name'],)).fetchone():
                raise AccountError('人物姓名重复，请生成不同人物。')
            mutation = {'type': 'npc_create', 'name': output['name'], 'description': output['description'], 'locationId': slot['place_id'],
                        'source': {'kind': 'player_request', 'id': task['id']}, 'relatedActorIds': [], 'requiresAdmin': False}
            proposal = {'summary': '一位来客来到' + RECRUITMENT_PLACES[slot['place_id']]['name'] + '。', 'visibility': 'private',
                        'participants': [task['actor_id']], 'relatedActorIds': [], 'expectedRevision': self.world_revision(db),
                        'mutations': [mutation], 'requiresAdmin': False}
            self.validate_proposal(proposal, task['actor_id'], db)
            identity = self._create_person(db, task, mutation, 0, proposal)
            db.execute('UPDATE actors SET profile_title=?,observed_location_id=? WHERE id=?', (output['title'], slot['place_id'], identity))
            profile = {key: output[key] for key in ('title', 'background', 'skills', 'aspiration')}
            db.execute('INSERT INTO recruitment_candidates(actor_id,place_id,slot,profile,generation_task_id) VALUES (?,?,?,?,?)',
                       (identity, slot['place_id'], slot['slot'], pack(profile), task['id']))
            db.execute('UPDATE recruitment_slots SET actor_id=? WHERE place_id=? AND slot=? AND task_id=?', (identity, slot['place_id'], slot['slot'], task['id']))
            self._remember_person(db, identity)
            db.execute("UPDATE metadata SET value=CAST(value AS INTEGER)+1 WHERE key='world_revision'")
            self._finish_hall_task(db, task)

    @staticmethod
    def _finish_hall_task(db, task):
        db.execute("""UPDATE tasks SET state='completed',phase='done',error='',lease=NULL,lease_until=NULL,updated_at=?
            WHERE id=? AND lease=?""", (int(time.time() * 1000), task['id'], task['lease']))

    def queue_recruitment_review(self, db, task, incoming, reply_id):
        if not self._hall_candidate(db, task['actor_id']):
            return
        invitations = db.execute('''SELECT text FROM direct_messages WHERE sender_actor_id=?
            AND recipient_actor_id=? AND id<=? ORDER BY id DESC LIMIT 30''',
            (incoming['sender_actor_id'], task['actor_id'], incoming['id'])).fetchall()
        if not any(re.search(r'招募|招揽|手下|部下|雇|聘|跟.{0,8}(?:我|咱|干|做事)|为.{0,8}(?:我|效力)|替我|帮我|来我|加入|投靠|收留|追随|一起.{0,8}(?:干|做|共事)|共事|在我.{0,8}(?:做事|工作)', row['text']) for row in invitations):
            return
        review = self._new_task(db, incoming['sender_actor_id'], '核对这次人物对话是否已经达成招募。',
            'recruitment_review', task['user_id'], 'recruitment-review:' + str(incoming['id']),
            audience=[task['actor_id'], incoming['sender_actor_id']])
        db.execute("UPDATE tasks SET phase='recruitment_review',draft=? WHERE id=?", (pack({
            'candidateId': task['actor_id'], 'messageId': incoming['id'], 'replyId': reply_id}), review['id']))

    def complete_recruitment_review(self, task, output):
        from game import fields, text_value, TaskRetired
        fields(output, {'accepted', 'reason', 'invitationMessageId', 'acceptanceMessageId'})
        if type(output['accepted']) is not bool:
            raise AccountError('招募判断无效。')
        text_value(output['reason'], 600)
        with self.binding_guard(task['user_id'], task['actor_id']), self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self.require_started(db)
            if not db.execute("SELECT 1 FROM tasks WHERE id=? AND lease=? AND state='running'", (task['id'], task['lease'])).fetchone():
                return
            draft = json.loads(task['draft'])
            candidate = self._hall_candidate(db, draft['candidateId'])
            if not candidate:
                self._finish_hall_task(db, task)
                return
            if not output['accepted']:
                if output['invitationMessageId'] is not None or output['acceptanceMessageId'] is not None:
                    raise AccountError('未达成招募时不登记同意来源。')
                self._finish_hall_task(db, task)
                return
            invitation_id, acceptance_id = output['invitationMessageId'], output['acceptanceMessageId']
            if type(invitation_id) is not int or type(acceptance_id) is not int or acceptance_id != draft['replyId']:
                raise AccountError('招募缺少本次对话来源。')
            invitation = db.execute('''SELECT * FROM direct_messages WHERE id=? AND id<=?
                AND sender_actor_id=? AND recipient_actor_id=? AND sender_user_id=?''',
                (invitation_id, draft['messageId'], task['actor_id'], candidate['id'], task['user_id'])).fetchone()
            acceptance = db.execute('''SELECT * FROM direct_messages WHERE id=? AND response_to=?
                AND sender_actor_id=? AND recipient_actor_id=?''',
                (acceptance_id, draft['messageId'], candidate['id'], task['actor_id'])).fetchone()
            if not invitation or not acceptance:
                raise AccountError('招募双方的对话来源不匹配。')
            now = int(time.time() * 1000)
            player = db.execute('SELECT name FROM actors WHERE id=?', (task['actor_id'],)).fetchone()
            summary = candidate['name'] + '在与' + player['name'] + '的交谈中答应成为其手下。'
            event_id = 'event-' + hashlib.sha256(task['id'].encode()).hexdigest()[:32]
            db.execute("UPDATE metadata SET value=CAST(value AS INTEGER)+1 WHERE key='world_revision'")
            db.execute('''INSERT INTO events(id,task_id,actor_id,summary,visibility,participants,related,mutations,world_revision,created_at)
                VALUES (?,?,?,?,'private',?,'[]','[]',?,?)''', (event_id, task['id'], task['actor_id'], summary,
                pack([task['actor_id'], candidate['id']]), self.world_revision(db), now))
            db.execute('''UPDATE recruitment_candidates SET recruited_by=?,recruited_at=?,source_message_id=?,acceptance_message_id=?,event_id=?
                WHERE actor_id=? AND recruited_by IS NULL''', (task['actor_id'], now, invitation_id, acceptance_id, event_id, candidate['id']))
            db.execute('UPDATE recruitment_slots SET actor_id=NULL,generation=generation+1,task_id=NULL WHERE actor_id=?', (candidate['id'],))
            self._acquaint(db, task['actor_id'], candidate['id'], 'recruitment', event_id, summary)
            for identity in (task['actor_id'], candidate['id']):
                db.execute("INSERT INTO memories(actor_id,type,text,source_event_id,created_at) VALUES (?,'fact',?,?,?)",
                           (identity, summary, event_id, now))
            slot = db.execute('SELECT slot,place_id FROM recruitment_candidates WHERE actor_id=?', (candidate['id'],)).fetchone()
            self._queue_candidate(db, slot['place_id'], slot['slot'], task['user_id'], task['actor_id'])
            self._finish_hall_task(db, task)
