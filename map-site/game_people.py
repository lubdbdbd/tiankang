"""Candidate characters, source-backed awakening and personal acquaintances."""
import hashlib
import json
import re

from auth import AccountError


def packed(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


class GamePeopleMixin:
    @staticmethod
    def _collective_demand(value):
        """Recognize population demands without turning quantities into people."""
        value = value.translate(str.maketrans('０１２３４５６７８９', '0123456789'))
        people = r'(?:工人|劳工|技工|木工|杂工|工匠|帮工|雇工|搬运工|泥瓦匠|伙计|店员|职员|员工|学徒|保镖|护卫|士兵|军人|警察|警员|学生|居民|村民|农民|商人|客人|顾客|记者|医生|护士|教师|代表|志愿者|仆人|佣人|人手|人)'
        number = r'(?:[0-9]+|[一二两三四五六七八九十百千万亿]+)'
        counted = r'(' + number + r')\s*(?:余|多|来)?\s*'
        descriptions = r'(?:普通|熟练|当地|年轻|临时|正式|本地|外地|成年|建筑|有经验|的)*\s*'
        people_pattern = counted + r'(?:名|位|个)?\s*' + descriptions + people
        occupation_pattern = counted + r'(?:名|位|个)\s*' + r'[\u3400-\u9fff]{1,8}(?:师|匠|员|工|兵)'
        for match in list(re.finditer(people_pattern, value)) + list(re.finditer(occupation_pattern, value)):
            count = match.group(1)
            if (count.isdigit() and int(count) > 1) or (not count.isdigit() and count != '一'):
                return True
        # 名/位 explicitly count people, including occupations absent from the list.
        if re.search(r'(?:[2-9][0-9]*|1[0-9]+|[二两三四五六七八九十百千万亿][一二两三四五六七八九十百千万亿]*)\s*(?:余|多|来)?\s*(?:名|位)', value):
            return True
        if re.search(r'(?:一[大整]?[群批队帮众]|成[百千万]上[千万元]?|全体|大批|大量|许多|若干|数十|数百|数千)\s*(?:普通|熟练|当地|本地|外地|的)*' + people, value):
            return True
        return bool(re.search(r'\b(?:[2-9][0-9]*|1[0-9]+|hundreds?\s+of|thousands?\s+of|one\s+hundred|a\s+(?:group|crew|team)\s+of|many)\s+(?:skilled\s+|local\s+)?(?:workers?|laborers?|labourers?|employees?|soldiers?|guards?|people)\b', value, re.I))

    @staticmethod
    def _population_key(source):
        return 'npc-source:population:' + hashlib.sha256(packed(source).encode('utf-8')).hexdigest()

    def _population_roots(self, db, source, evidence):
        if source['kind'] == 'event':
            alias = db.execute('SELECT value FROM metadata WHERE key=?', ('npc-source:population-event:' + source['id'],)).fetchone()
            if alias:
                return json.loads(alias['value'])
        return [{'source': source, 'collective': self._collective_demand(evidence)}]

    def _population_sources(self, db, task, proposal=None):
        roots = {}
        def add(source, evidence):
            for root in self._population_roots(db, source, evidence):
                key = self._population_key(root['source'])
                old = roots.get(key, {})
                roots[key] = dict(root, collective=bool(root['collective'] or old.get('collective')))
        def inherit_task(identity):
            alias = db.execute('SELECT value FROM metadata WHERE key=?', ('npc-source:population-task:' + identity,)).fetchone()
            if alias:
                for root in json.loads(alias['value']):
                    roots[self._population_key(root['source'])] = root
        inherit_task(task['id'])
        trigger = task['trigger_key'] or ''
        if trigger.startswith('plan:'):
            plan = db.execute('SELECT task_id FROM plans WHERE id=?', (trigger.split(':', 2)[1],)).fetchone()
            if plan:
                inherit_task(plan['task_id'])
        if task['kind'] == 'reaction' and trigger.startswith('news:'):
            for plan in db.execute("SELECT task_id FROM plans WHERE actor_id=? AND state='active'", (task['actor_id'],)):
                inherit_task(plan['task_id'])
        # The current request remains authoritative even if a model substitutes
        # a profile/event source to disguise a collective recruitment request.
        if task['kind'] == 'command' and task['user_id'] and self._collective_demand(task['text']):
            add({'kind': 'player_request', 'id': task['id']}, task['text'])
        if task['communication_id']:
            alias = db.execute('SELECT value FROM metadata WHERE key=?',
                               ('npc-source:population-communication:' + task['communication_id'],)).fetchone()
            if alias:
                for root in json.loads(alias['value']):
                    roots[self._population_key(root['source'])] = root
        if task['event_id']:
            event = self.event_known(db, task['event_id'], task['actor_id'])
            if event and (self._collective_demand(event['summary']) or db.execute('SELECT 1 FROM metadata WHERE key=?',
                    ('npc-source:population-event:' + event['id'],)).fetchone()):
                add({'kind': 'event', 'id': event['id']}, event['summary'])
        for mutation in (proposal or {}).get('mutations', []):
            if mutation['type'] in ('npc_create', 'npc_awaken'):
                evidence = self._validate_people_source(db, task, mutation['source'])
                add(mutation['source'], evidence)
        return roots

    def population_policy(self, db, task, proposal=None, director=False):
        roots = self._population_sources(db, task, proposal)
        representatives = []
        collective = any(root['collective'] for root in roots.values())
        for key, root in roots.items():
            saved = db.execute('SELECT value FROM metadata WHERE key=?', (key,)).fetchone()
            if not saved:
                continue
            record = json.loads(saved['value'])
            collective = collective or record['collective']
            for identity in record['actorIds']:
                actor = db.execute('SELECT * FROM actors WHERE id=? AND active=1', (identity,)).fetchone()
                if actor and (director or self.knows_actor(db, task['actor_id'], identity)):
                    representatives.append({'actorId': identity, 'name': actor['name'], 'locationId': actor['location_id']})
        # A recorded institution may already have a suitable representative.
        # Source-specific matches stay first. This lookup neither introduces a
        # person nor gives the requesting character a new acquaintance.
        if hasattr(self, 'institution_representatives'):
            for representative in self.institution_representatives(db, task['actor_id'], director):
                if representative['actorId'] not in {item['actorId'] for item in representatives}:
                    representatives.append(representative)
        return {'maxIntroductions': 1 if collective else 2, 'collectiveRequest': collective,
                'representatives': list({item['actorId']: item for item in representatives}.values()),
                'quantityIsNotActorCount': True}

    def _validate_population_proposal(self, db, task, proposal):
        from game import NeedsDecision
        introductions = [(index, mutation) for index, mutation in enumerate(proposal['mutations'])
                         if mutation['type'] in ('npc_create', 'npc_awaken') or mutation['type'] == 'message_send'
                         and not db.execute('SELECT 1 FROM actors WHERE id=? AND active=1', (mutation['targetActorId'],)).fetchone()]
        roots = self._population_sources(db, task, proposal)
        if not introductions:
            return roots
        if len(introductions) > 2:
            raise NeedsDecision('同一行动创建、唤起与联系时登场合计最多两位人物。')
        collective = any(root['collective'] for root in roots.values())
        if collective and len(introductions) > 1:
            raise NeedsDecision('群体行动只引入一位代表；人数与招募结果记录在事件中。')
        identities = {mutation['targetActorId'] if mutation['type'] == 'message_send' else
                      mutation['characterId'] if mutation['type'] == 'npc_awaken' else
                      'npc-' + hashlib.sha256((task['id'] + ':' + str(index)).encode('utf-8')).hexdigest()[:32]
                      for index, mutation in introductions}
        self._check_population_identities(db, roots, identities, collective)
        return roots

    def _check_population_identities(self, db, roots, identities, collective=None):
        from game import NeedsDecision
        collective = any(root['collective'] for root in roots.values()) if collective is None else collective
        for key, root in roots.items():
            saved = db.execute('SELECT value FROM metadata WHERE key=?', (key,)).fetchone()
            record = json.loads(saved['value']) if saved else {'actorIds': [], 'collective': root['collective']}
            limit = 1 if collective or record['collective'] else 2
            if len(set(record['actorIds']) | identities) > limit:
                raise NeedsDecision('此来源已有代表，请复用已登记人物；群体人数不能逐人唤起。' if limit == 1
                                    else '同一来源最多引入两位人物，请复用已登记人物。')

    def _contact_population(self, db, task, identity):
        roots = self._population_sources(db, task)
        if not db.execute('SELECT 1 FROM actors WHERE id=? AND active=1', (identity,)).fetchone():
            self._check_population_identities(db, roots, {identity})
            self._record_population_event(db, roots, None, [identity], task_id=task['id'])
        else:
            self._record_population_event(db, roots, None, [], task_id=task['id'])
        return roots

    def _record_population_event(self, db, roots, event_id, identities, task_id=None):
        for key, root in roots.items():
            saved = db.execute('SELECT value FROM metadata WHERE key=?', (key,)).fetchone()
            record = json.loads(saved['value']) if saved else dict(root, actorIds=[])
            record['collective'] = bool(record['collective'] or root['collective'])
            record['actorIds'] = sorted(set(record['actorIds']) | set(identities))
            db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', (key, packed(record)))
        collective_roots = [root for root in roots.values() if root['collective']]
        if collective_roots and event_id:
            db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)',
                       ('npc-source:population-event:' + event_id, packed(collective_roots)))
        if collective_roots and task_id:
            db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)',
                       ('npc-source:population-task:' + task_id, packed(collective_roots)))

    def _approved_profile_current(self, identity, profile_id=None, revision=None, evidence=None):
        with self.accounts.connect() as accounts:
            row = accounts.execute('''SELECT p.id,p.revision,p.text FROM character_canonical_profiles c
                JOIN character_profiles p ON p.id=c.profile_id AND p.character_id=c.character_id AND p.revision=c.revision
                JOIN character_profile_reviews r ON r.profile_id=p.id AND r.revision=p.revision AND r.status='approved'
                JOIN users reviewer ON reviewer.id=r.reviewer_id AND reviewer.username_key='陆白'
                JOIN users finalizer ON finalizer.id=c.reviewer_id AND finalizer.username_key='陆白'
                WHERE c.character_id=?''', (identity,)).fetchone()
        return bool(row and (profile_id is None or row['id'] == profile_id and str(row['revision']) == str(revision))
                    and (evidence is None or evidence in row['text']))

    def _acquaintance_valid(self, row):
        if row['source_kind'] != 'profile':
            return True
        parts = row['source_id'].split(':')
        return len(parts) >= 3 and self._approved_profile_current(parts[0], parts[1], parts[2], row['evidence'])

    def _init_people(self, db):
        db.execute('''CREATE TABLE IF NOT EXISTS acquaintances (
            actor_id TEXT NOT NULL, target_actor_id TEXT NOT NULL,
            source_kind TEXT NOT NULL, source_id TEXT NOT NULL, evidence TEXT NOT NULL,
            PRIMARY KEY(actor_id,target_actor_id,source_kind,source_id))''')
        lifecycle = db.execute("SELECT value FROM metadata WHERE key='game_lifecycle'").fetchone()
        if lifecycle and not json.loads(lifecycle['value']).get('started'):
            self._retire_prelude_bindings(db)
            self._retire_unintroduced_candidates(db, prelude=True)
        if not db.execute("SELECT 1 FROM metadata WHERE key='people-rules-v1'").fetchone() or not db.execute("SELECT 1 FROM metadata WHERE key='people-rules-v2'").fetchone():
            self._retire_unintroduced_candidates(db)
            db.execute("INSERT OR IGNORE INTO metadata VALUES ('people-rules-v2','1')")
        db.execute("INSERT OR IGNORE INTO metadata VALUES ('people-rules-v1','1')")

    def _retire_prelude_bindings(self, db):
        """Claims belong to an active round, never to the prestart baseline."""
        players = [dict(row) for row in db.execute('SELECT * FROM players')]
        if not players:
            return 0
        secretaries = [dict(row) for row in db.execute('SELECT * FROM secretaries')]
        key = 'people-retired-prelude-bindings:' + hashlib.sha256(packed(players).encode('utf-8')).hexdigest()
        db.execute('INSERT OR IGNORE INTO metadata VALUES (?,?)', (key, packed({'players': players, 'secretaries': secretaries})))
        db.execute('DELETE FROM players')
        db.execute('DELETE FROM secretaries')
        db.execute("UPDATE metadata SET value=CAST(value AS INTEGER)+1 WHERE key='world_revision'")
        return len(players)

    def _retire_unintroduced_candidates(self, db, prelude=False):
        # Retain old rows and their history, but retire automatic catalogue inserts.
        changed = 0
        for actor in db.execute('SELECT * FROM actors WHERE character_id IS NOT NULL AND active=1').fetchall():
            actual = db.execute('''SELECT 1 FROM events WHERE actor_id=? OR instr(participants,?)>0 OR instr(related,?)>0 UNION ALL
                SELECT 1 FROM communications WHERE sender_actor_id=? OR recipient_actor_id=? UNION ALL
                SELECT 1 FROM metadata WHERE key=?''', (actor['id'], packed(actor['id']), packed(actor['id']), actor['id'], actor['id'], 'awakened:' + actor['id'])).fetchone()
            if not actual and not prelude:
                actual = db.execute('SELECT 1 FROM players WHERE actor_id=? UNION ALL SELECT 1 FROM resources WHERE actor_id=?', (actor['id'], actor['id'])).fetchone()
            if not actual and not (actor['revision'] or actor['status'] or actor['visibility'] != 'public' or json.loads(actor['known_by'])):
                db.execute('UPDATE actors SET active=0 WHERE id=?', (actor['id'],))
                changed += 1
                db.execute("""UPDATE tasks SET state='completed',phase='done',lease=NULL,lease_until=NULL
                    WHERE actor_id=? AND kind IN ('reaction','dialogue','npc_contact')
                    AND state NOT IN ('completed','rejected')
                    AND NOT EXISTS (SELECT 1 FROM events WHERE events.task_id=tasks.id)""", (actor['id'],))
        if changed:
            db.execute("UPDATE metadata SET value=CAST(value AS INTEGER)+1 WHERE key='world_revision'")
        return changed

    def knows_actor(self, db, observer, target):
        if not observer:
            return False
        row = db.execute('SELECT * FROM actors WHERE id=?', (target,)).fetchone()
        if row and not row['active']:
            paused = db.execute('SELECT 1 FROM metadata WHERE key=?', ('profile-paused:' + target,)).fetchone()
            disabled = db.execute('SELECT 1 FROM metadata WHERE key=?', ('actor-disabled:' + target,)).fetchone()
            if disabled or (row['revision'] or row['status'] or db.execute('SELECT 1 FROM metadata WHERE key=?', ('awakened:' + target,)).fetchone()) and not (paused and self._approved_profile_current(target)):
                return False
        if (not row or not row['active']) and target not in self.people_templates():
            return False
        return bool(row and row['active'] and (observer == target or observer in json.loads(row['known_by'])) or any(
            self._acquaintance_valid(edge) for edge in db.execute('SELECT * FROM acquaintances WHERE actor_id=? AND target_actor_id=?', (observer, target))))

    def known_contact_actor(self, db, observer, target, awaken=False, advance_revision=True):
        if not self.knows_actor(db, observer, target):
            raise AccountError('人物不存在或尚未认识。', 404)
        row = db.execute('SELECT * FROM actors WHERE id=? AND active=1', (target,)).fetchone()
        if row:
            return row
        template = self.people_templates().get(target)
        if not template:
            raise AccountError('人物不存在或尚未认识。', 404)
        if awaken:
            source = next((edge for edge in db.execute('SELECT * FROM acquaintances WHERE actor_id=? AND target_actor_id=?', (observer, target)) if self._acquaintance_valid(edge)), None)
            if not source:
                raise AccountError('认识关系缺少可核对的来源。', 404)
            self._awaken_person(db, target, {'kind': source['source_kind'], 'id': source['source_id']}, source['evidence'])
            if advance_revision:
                db.execute("UPDATE metadata SET value=CAST(value AS INTEGER)+1 WHERE key='world_revision'")
            return db.execute('SELECT * FROM actors WHERE id=?', (target,)).fetchone()
        profile = getattr(self, '_profile_templates', {}).get(target, {})
        portrait = '/api/characters/photos/' + profile['id'] + '?v=' + str(profile['revision']) if profile.get('has_photo') else None
        return {'id': target, 'character_id': target, 'name': template['name'], 'description': template['description'],
                'portrait_url': portrait, 'profile_title': template.get('title', ''), 'location_id': template.get('locationId'),
                'observed_location_id': None, 'status': '', 'observed_status': '', 'revision': 0,
                'active': 0, 'visibility': 'private', 'known_by': packed([observer])}

    def known_contact_actors(self, db, observer):
        identities = {row['id'] for row in db.execute('SELECT id FROM actors WHERE active=1')}
        identities.update(row['target_actor_id'] for row in db.execute('SELECT target_actor_id FROM acquaintances WHERE actor_id=?', (observer,)))
        return [self.known_contact_actor(db, observer, identity) for identity in sorted(identities) if self.knows_actor(db, observer, identity)]

    def relationship_context(self, db, observer):
        result = {}
        for row in db.execute('SELECT * FROM acquaintances WHERE actor_id=?', (observer,)):
            target = row['target_actor_id']
            if not self._acquaintance_valid(row) or not self.knows_actor(db, observer, target):
                continue
            relation = re.search(r'(?:多年的?|长期的?|多年老|老)?(?:好友|朋友|同事|兄妹|兄弟|姐妹|同学|师生|师父|徒弟|上司|下属|哥哥|姐姐|弟弟|妹妹|父亲|母亲|丈夫|妻子)', row['evidence']) if row['source_kind'] == 'profile' else None
            label = relation.group(0) if relation else {'profile': '背景相识', 'event': '实际接触', 'communication': '已通信', 'introduction': '已有引荐'}.get(row['source_kind'], '已核定认识')
            result.setdefault(target, set()).add(label)
        for row in db.execute('SELECT actor_id,recruited_by FROM recruitment_candidates WHERE recruited_by=? OR actor_id=?', (observer, observer)):
            if row['recruited_by']:
                target = row['actor_id'] if row['recruited_by'] == observer else row['recruited_by']
                result.setdefault(target, set()).add('下属' if row['recruited_by'] == observer else '上司')
        return [{'targetActorId': target, 'relationships': sorted(labels)} for target, labels in sorted(result.items())]

    @staticmethod
    def _acquaint(db, first, second, kind, identity, evidence):
        if first == second:
            return
        for observer, target in ((first, second), (second, first)):
            db.execute('INSERT OR IGNORE INTO acquaintances VALUES (?,?,?,?,?)',
                       (observer, target, kind, identity, evidence))

    def people_templates(self):
        seed = {item['id']: dict(item) for item in self.seed.get('npcs', [])}
        result = {}
        historical = set(self.seed.get('historicalCharacterIds', []))
        for identity in self.characters.order:
            item = self.characters.catalogue[identity]
            if identity in historical or item.get('group') == '历史与传说':
                continue
            places = item.get('placeIds') or []
            result[identity] = dict(id=identity, name=item['name'], description=item.get('hint', ''),
                                    locationId=places[0] if places else None, **{'characterId': identity})
            result[identity].update(seed.get(identity, {}))
        for identity, profile in getattr(self, '_profile_templates', {}).items():
            original = result.get(identity, {})
            result[identity] = dict(original, id=identity, characterId=identity, name=profile['name'],
                                    description=profile['text'], title=profile['title'],
                                    profileId=profile['id'], profileRevision=profile['revision'],
                                    locationId=original.get('locationId') or profile.get('locationId'))
        return result

    def _awaken_person(self, db, identity, source, reason):
        if db.execute('SELECT 1 FROM metadata WHERE key=?', ('actor-disabled:' + identity,)).fetchone():
            raise AccountError('人物已由管理员停用。', 409)
        template = self.people_templates().get(identity)
        if not template:
            raise AccountError('人物候选不存在或属于历史人物。')
        row = db.execute('SELECT * FROM actors WHERE id=?', (identity,)).fetchone()
        if row and row['active']:
            self._queue_npc_portrait(db, identity)
            return identity
        portrait = ('/api/characters/photos/' + template['profileId'] + '?v=' + str(template['profileRevision'])
                    if template.get('profileId') and getattr(self, '_profile_templates', {}).get(identity, {}).get('has_photo') else None)
        portrait = self._saved_portrait(db, identity, portrait)
        if row:
            db.execute('UPDATE actors SET active=1,name=?,description=?,portrait_url=?,location_id=?,observed_location_id=? WHERE id=?',
                       (template['name'], template['description'], portrait, template.get('locationId'), template.get('locationId'), identity))
        else:
            db.execute('INSERT INTO actors(id,character_id,name,description,portrait_url,location_id,observed_location_id) VALUES (?,?,?,?,?,?,?)',
                       (identity, identity, template['name'], template['description'], portrait, template.get('locationId'), template.get('locationId')))
        db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)',
                   ('awakened:' + identity, packed({'source': source, 'reason': reason})))
        db.execute('DELETE FROM metadata WHERE key=?', ('profile-paused:' + identity,))
        if template.get('profileId'):
            db.execute('UPDATE actors SET profile_title=? WHERE id=?', (template.get('title', ''), identity))
            db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', ('canonical-profile:' + identity,
                       packed({'profileId': template['profileId'], 'profileRevision': template['profileRevision'], 'title': template.get('title', '')})))
        self._queue_npc_portrait(db, identity)
        self._remember_person(db, identity)
        return identity

    def _sync_profile_relations(self, db, approved):
        templates = self.people_templates()
        candidate_version = hashlib.sha256(packed([(key, value['name'], value.get('title', '')) for key, value in sorted(templates.items())]).encode('utf-8')).hexdigest()[:16]
        changed = 0
        for row in db.execute("SELECT key,value FROM metadata WHERE key LIKE 'profile-relations:%'").fetchall():
            actor_id = row['key'].split(':', 1)[1]
            if actor_id not in approved:
                changed += db.execute("DELETE FROM acquaintances WHERE source_kind='profile' AND source_id LIKE ?", (actor_id + ':%',)).rowcount
                db.execute('DELETE FROM metadata WHERE key=?', (row['key'],))
        for actor in db.execute('SELECT * FROM actors WHERE active=1 AND character_id IS NOT NULL').fetchall():
            profile = approved.get(actor['character_id'])
            if not profile:
                continue
            key = 'profile-relations:' + actor['id']
            token = profile['id'] + ':' + str(profile['revision']) + ':' + candidate_version
            old = db.execute('SELECT value FROM metadata WHERE key=?', (key,)).fetchone()
            if old and old['value'] == token:
                continue
            db.execute("DELETE FROM acquaintances WHERE source_kind='profile' AND source_id LIKE ?", (actor['id'] + ':%',))
            own_names = {name for name in (actor['name'], profile.get('title', '')) if len(name) >= 2}
            subject = r'(?:我|本人|' + '|'.join(re.escape(name) for name in sorted(own_names)) + ')'
            for sentence in re.split(r'[。！？\n]', profile['text']):
                if not re.search(subject, sentence):
                    continue
                if re.search(r'前世|来生|不认识|不相识|从未|未曾|希望|想要|听说|据说|传闻|假如|如果|梦想|声称|自称|引述|[“”「」]|'
                             r'(?:小说|故事|剧本|童话|戏文)(?:里|中|角色|人物)|虚构|梦中|梦见|梦境|幻想|假装|撒谎|谎称|吹嘘|编造|以为|误认|冒充|(?:说|写道)[，,：:]', sentence):
                    continue
                if not re.search(r'认识|相识|好友|朋友|同事|兄|妹|姐|弟|父|母|丈夫|妻子|同学|师生|师父|徒弟|上司|下属', sentence):
                    continue
                for target, template in templates.items():
                    names = [template['name'], template.get('title', '')]
                    relation = r'(?:多年的?|长期的?|多年老|老)?(?:好友|朋友|同事|兄妹|兄弟|姐妹|同学|师生|师父|徒弟|上司|下属|哥哥|姐姐|弟弟|妹妹|父亲|母亲|丈夫|妻子)'
                    explicit = False
                    evidence = ''
                    for name in names:
                        if len(name) < 2:
                            continue
                        obj = re.escape(name)
                        boundary = r'(?=$|[，,；;、])'
                        start = r'(?:^|[，,；;])\s*'
                        patterns = [start + subject + r'(?:早已|早就|本来|一直)?(?:认识|相识于?)' + obj + boundary,
                                    start + subject + r'(?:和|与)' + obj + r'(?:是|为)' + relation + boundary,
                                    start + obj + r'是(?:我|本人)的' + relation + boundary,
                                    start + subject + r'的' + relation + r'(?:是|叫)' + obj + boundary,
                                    start + subject + r'(?:是|为)' + obj + r'的' + relation + boundary,
                                    start + obj + r'(?:是|为)' + subject + r'的' + relation + boundary]
                        for pattern in patterns:
                            matched = re.search(pattern, sentence)
                            if matched:
                                explicit, evidence = True, matched.group(0).lstrip('，,；; \t')
                    if target == actor['id'] or not explicit:
                        continue
                    self._acquaint(db, actor['id'], target, 'profile', actor['id'] + ':' + token, evidence)
                    changed += 1
            db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', (key, token))
        return changed

    def _validate_people_source(self, db, task, source):
        from game import NeedsDecision
        if source['kind'] == 'player_request':
            if (source['id'] == task['id'] and task['user_id'] and task['kind'] == 'recruitment_generation'
                    and task['phase'] == 'candidate_generate' and db.execute(
                        'SELECT 1 FROM recruitment_slots WHERE task_id=? AND actor_id IS NULL AND session_id=?',
                        (task['id'], self._game_status(db)['sessionId'])).fetchone()):
                return task['text']
            if source['id'] != task['id'] or not task['user_id'] or task['kind'] not in ('command', 'plan_check') or not task['text'].strip():
                raise NeedsDecision('人物引入需要本人的本次委托或可知来源。')
            # The director checks whether a person serves this authorized goal.
            # A delegated service need does not depend on a particular verb.
            return task['text']
        if source['kind'] == 'profile':
            profile = getattr(self, '_profile_templates', {}).get(task['actor_id'])
            if not profile or source['id'] != profile['id']:
                raise NeedsDecision('人物背景来源尚未定档。')
            return profile['text']
        event = self.event_known(db, source['id'], task['actor_id']) if source['kind'] == 'event' else None
        if not event:
            raise NeedsDecision('人物唤起缺少可知的来源事件。')
        return event['summary']

    def _create_person(self, db, task, mutation, index, proposal):
        """The same sourced NPC creation and portrait queue for every entry point."""
        from game import NeedsDecision
        historical_names = {v['name'] for v in self.characters.catalogue.values() if v.get('group') == '历史与传说'}
        if mutation['name'] in historical_names:
            raise NeedsDecision('历史人物不能作为新当代人物自动创建。')
        if mutation['locationId'] not in self.characters.places:
            raise NeedsDecision('新人物地点待核对。')
        source = mutation['source']
        evidence = self._validate_people_source(db, task, source)
        self._check_people_access(db, task, mutation['name'], mutation['description'], mutation['locationId'], evidence)
        if re.search('超能力|无限|复活|不死|无敌|飞檐走壁|魔法', mutation['description']) and not task['admin_approved']:
            raise NeedsDecision('新人物能力超出既有世界规则，请按设定重新裁定。')
        for related_id in mutation['relatedActorIds']:
            if related_id != task['actor_id'] and not self.knows_actor(db, task['actor_id'], related_id):
                raise NeedsDecision('新人物关联对象尚未登记。')
        identity = 'npc-' + hashlib.sha256((task['id'] + ':' + str(index)).encode('utf-8')).hexdigest()[:32]
        db.execute('INSERT OR IGNORE INTO actors(id,name,description,location_id,observed_location_id,visibility,known_by) VALUES (?,?,?,?,?,?,?)',
                   (identity, mutation['name'], mutation['description'], mutation['locationId'],
                    mutation['locationId'] if proposal['visibility'] == 'public' else None,
                    proposal['visibility'], packed(mutation['relatedActorIds'])))
        db.execute('INSERT OR IGNORE INTO metadata VALUES (?,?)', ('npc-source:' + identity, packed(source)))
        self._queue_npc_portrait(db, identity)
        self._remember_person(db, identity)
        for related_id in mutation['relatedActorIds']:
            self._acquaint(db, identity, related_id, 'introduction', task['id'], proposal['summary'])
        return identity

    def _check_people_access(self, db, task, name, description, location, evidence):
        from game import NeedsDecision
        # Social access needs adjudication; an invented past relationship never supplies it.
        if re.search(r'前世|来生|穿越.*认识', evidence) and not task['admin_approved']:
            raise NeedsDecision('这段说法尚不能作为认识关系或引荐依据。')
        # Social status is evidence for the director, not a permanent access
        # ban. Only an engine-stored, approved action can authorize this path;
        # a message or a player-supplied relationship never supplies approval.
        ruling = db.execute("""SELECT resolution FROM tasks WHERE id=? AND actor_id=?
            AND state='running' AND phase='execute' AND reviewed_revision IS NOT NULL""",
                            (task['id'], task['actor_id'])).fetchone()
        approved_access = bool(ruling and ruling['resolution'] and
                               json.loads(ruling['resolution']).get('outcome') in ('success', 'partial'))
        if re.search(r'大小姐|市长|最高法官|总司令|董事长|校长|行长|院长|贵族|千金', name + description) and not task['admin_approved'] and not approved_access:
            raise NeedsDecision('接触此人物尚缺真实身份、引荐与实际可达依据；应先取得合适的接触路径。')

    @staticmethod
    def _confirmed_contact(db, event, first, second):
        summary = event['summary']
        uncertain = re.compile(r'前世|来生|声称|自称|据说|传闻|听说|假如|如果|希望|计划|打算|想要|将要|准备|拟于|预计|约定|明天|小说|虚构|梦中|梦见|幻想|假装|没有|未曾|尚未|从未|不认识|不相识|没见|未见|没能|未在场|未交换')
        people = {identity: db.execute('SELECT name,profile_title FROM actors WHERE id=? AND active=1', (identity,)).fetchone() for identity in (first, second)}
        if not all(people.values()):
            return False
        def aliases(person):
            return '(?:' + '|'.join(re.escape(name) for name in (person['name'], person['profile_title']) if name) + ')'
        patterns = [r'双方(?:当面)?(?:相识|结识|交谈|会面|见面|认识)'] if len(json.loads(event['participants'])) == 2 else []
        for observer, target in ((first, second), (second, first)):
            patterns.append(aliases(people[observer]) + r'(?:经[^。；]{0,30}(?:引荐|介绍)[，,]?|在[^，,。；]{0,20})?(?:与|和|同|向)' + aliases(people[target]) + r'[^。；]{0,30}?(?:交谈|会面|见面|相识|结识|认识|交换姓名)')
        for statement in re.split(r'[。；\n]', summary):
            for pattern in patterns:
                for match in re.finditer(pattern, statement):
                    # A later appointment cannot undo an already completed
                    # meeting. Qualifiers before that meeting still deny it.
                    if not uncertain.search(statement[:match.end()]):
                        return True
        return False

    def _record_event_contacts(self, db, event):
        participants = json.loads(event['participants'])
        for index, first in enumerate(participants):
            for second in participants[index + 1:]:
                if self._confirmed_contact(db, event, first, second):
                    self._acquaint(db, first, second, 'event', event['id'], event['summary'])

    def _execute_people_mutation(self, db, task, mutation):
        from game import NeedsDecision
        if mutation['type'] == 'npc_awaken':
            evidence = self._validate_people_source(db, task, mutation['source'])
            template = self.people_templates().get(mutation['characterId'])
            if not template:
                raise NeedsDecision('人物候选不存在或属于历史人物。')
            if mutation['source']['kind'] == 'profile' and not any(name and name in evidence for name in (template['name'], template.get('title'))):
                raise NeedsDecision('定档背景未提及此人物。')
            self._check_people_access(db, task, template['name'], template['description'], template.get('locationId'), evidence)
            return self._awaken_person(db, mutation['characterId'], mutation['source'], mutation['reason'])
        first, second = mutation['actorId'], mutation['targetActorId']
        event = self.event_known(db, mutation['sourceEventId'], task['actor_id'])
        if first == second or not event or not {first, second} <= set(json.loads(event['participants'])):
            raise NeedsDecision('认识关系需要双方实际参与的接触事件。')
        if task['actor_id'] not in (first, second) and not task['admin_approved']:
            raise NeedsDecision('不能替无关人物建立认识关系。')
        if not all(db.execute('SELECT 1 FROM actors WHERE id=? AND active=1', (identity,)).fetchone() for identity in (first, second)):
            raise NeedsDecision('认识对象尚未唤起。')
        if not self._confirmed_contact(db, event, first, second):
            raise NeedsDecision('来源事件未确认这两个人物之间的实际接触。')
        source_task = db.execute('SELECT admin_approved FROM tasks WHERE id=?', (event['task_id'],)).fetchone()
        people = {identity: db.execute('SELECT * FROM actors WHERE id=?', (identity,)).fetchone() for identity in (first, second)}
        for target in (first, second):
            if target == task['actor_id'] or self.knows_actor(db, task['actor_id'], target):
                continue
            person = people[target]
            self._check_people_access(db, dict(task, admin_approved=bool(task['admin_approved'] or source_task and source_task['admin_approved'])),
                                      person['name'], person['description'], person['location_id'], event['summary'])
        self._acquaint(db, first, second, 'event', event['id'], event['summary'])
        return None
