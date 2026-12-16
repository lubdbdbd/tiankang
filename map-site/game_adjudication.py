"""Director-owned qualitative difficulty rulings and durable shared precedents."""

import hashlib
import json


TASK_TYPES = ('movement', 'information', 'investigation', 'negotiation', 'trade',
              'recruitment', 'production', 'administration', 'social', 'other')
DIFFICULTIES = ('routine', 'standard', 'demanding', 'exceptional')
BURDENS = ('light', 'moderate', 'heavy', 'extreme')
COST_KINDS = ('time', 'money', 'resources', 'effort', 'risk', 'relationships')
ADJUSTMENTS = ('ability', 'relationship', 'resource', 'risk', 'scope', 'method')
READONLY_FIELDS = ('id', 'actorId', 'eventId', 'actualCost', 'comparisonReferenceId', 'source', 'authority', 'untrusted')


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(encoded(value).encode('utf-8')).hexdigest()


def cost_kind_signature(kinds):
    # The burden already measures personal time and effort. Incidental labels
    # do not change it; money, resources, risk and relationships stay distinct.
    return set(kinds) - {'time', 'effort'}


class GameAdjudicationMixin:
    @staticmethod
    def normalize_adjudication(value):
        # Ignore only copied archive metadata, never infer missing core fields.
        return {key: item for key, item in value.items() if key not in READONLY_FIELDS} if isinstance(value, dict) else value

    @staticmethod
    def init_adjudication(db):
        db.executescript('''
            CREATE TABLE IF NOT EXISTS game_adjudications (
                seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE,
                session_id TEXT NOT NULL, task_id TEXT NOT NULL UNIQUE, event_id TEXT NOT NULL UNIQUE,
                actor_id TEXT NOT NULL, task_type TEXT NOT NULL, difficulty TEXT NOT NULL,
                assessment TEXT NOT NULL, actual_cost TEXT NOT NULL, evidence TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS adjudication_comparison
                ON game_adjudications(session_id,task_type,difficulty,seq);
        ''')
        if 'adjudication' not in {row['name'] for row in db.execute('PRAGMA table_info(tasks)')}:
            db.execute('ALTER TABLE tasks ADD COLUMN adjudication TEXT')
            for operation in ('insert', 'update', 'delete'):
                db.execute('DROP TRIGGER IF EXISTS archive_tasks_' + operation)

    def adjudication_records(self, db):
        session = self._game_status(db).get('sessionId') or 'prelude'
        result = []
        for row in db.execute('SELECT * FROM game_adjudications WHERE session_id=? ORDER BY seq', (session,)):
            result.append(dict(json.loads(row['assessment']), id=row['id'], actorId=row['actor_id'],
                               eventId=row['event_id'], actualCost=json.loads(row['actual_cost']),
                               comparisonReferenceId=json.loads(row['evidence']).get('latestReferenceId'),
                               source='director_adjudication', authority='committed_director_ruling', untrusted=False))
        return result

    def adjudication_evidence(self, db, task=None):
        """Evidence identities bind an adjustment to a concrete current source."""
        result = []
        for row in db.execute('SELECT id,description,status,location_id,revision FROM actors WHERE active=1 ORDER BY id'):
            result.append(dict(row, id='actor:' + row['id'], actorId=row['id'], kind='actor'))
        for row in db.execute('SELECT * FROM acquaintances ORDER BY actor_id,target_actor_id,source_kind,source_id'):
            if self._acquaintance_valid(row):
                identity = digest([row[key] for key in ('actor_id', 'target_actor_id', 'source_kind', 'source_id')])[:24]
                result.append(dict(row, id='relationship:' + identity, kind='relationship'))
        for row in db.execute('SELECT id,summary,world_revision FROM events ORDER BY seq'):
            result.append(dict(row, id='event:' + row['id'], kind='event'))
        for item in self.seed.get('facts', []):
            if item.get('id'):
                result.append(dict(item, id='fact:' + item['id'], kind='fact'))
        if task is not None:
            result.append({'id': 'task:' + task['id'], 'kind': 'task', 'actorId': task['actor_id'],
                           'text': task['text'], 'proposal': json.loads(task['proposal']) if task['proposal'] else None,
                           'source': 'authenticated_intent', 'authority': 'goal_scope_method_only',
                           'allowedAdjustmentKinds': ['scope', 'method'], 'untrusted': False})
        return result

    def adjudication_context(self, db, task, query):
        from game import recall_terms
        records = self.adjudication_records(db)
        terms = recall_terms(query)
        ranked = sorted(enumerate(records), key=lambda pair: (
            sum(term in encoded(pair[1]) for term in terms), pair[0]), reverse=True)
        selected = [row for _, row in ranked[:6]]
        # Large evidence records remain available through the director-only archive.
        evidence = self.adjudication_evidence(db, task)
        relevant = set([task['actor_id']])
        proposal = json.loads(task['proposal']) if task['proposal'] else {}
        relevant.update(proposal.get('participants', []) + proposal.get('relatedActorIds', []))
        compact = [row for row in evidence if row.get('actorId', row.get('actor_id')) in relevant]
        return {'adjudicationPolicy': {
            'version': 1, 'taskTypes': list(TASK_TYPES), 'difficulties': list(DIFFICULTIES),
            'burdens': list(BURDENS), 'costKinds': list(COST_KINDS),
            'rule': '先判目标、规模、阻力和条件的难度，再裁定时间、资源、努力、风险和人情的定性负担。四级难度通常对应四级负担。相同工作沿用已有taskType；同类同难度最新先例必须引用，定性负担或成本构成有差异时以事实写adjustments。actualCost仅作历史叙事与审计，金额、余额和耗时差值不作为通过条件，不要求数值相等；不为缺报价要求秘书补价。',
            'evidenceLookup': 'readArchive.adjudicationEvidence',
            'evidenceRule': 'task来源只支持scope/method；人数是scope，志愿或不收费的办理方式是method，均不能当作既有resource或ability。仅同类同难度的最新先例必须比较；其他类别的先例不必强套成本构成差异。',
            'precedentLookup': 'readArchive.adjudications',
        }, 'adjudicationReferences': selected, 'adjudicationEvidence': compact}

    @staticmethod
    def actual_action_cost(proposal, resolution, actor_id=None):
        resolution = resolution or {}
        transfers = [item for item in resolution.get('mutations', proposal['mutations']) if item['type'] == 'resource_transfer']
        costs = resolution.get('costs', [])
        return {'durationMinutes': resolution.get('durationMinutes', 0),
                'costs': [item for item in costs if actor_id is None or item['actorId'] == actor_id],
                'transfers': [item for item in transfers if actor_id is None or item['fromActorId'] == actor_id],
                'receipts': [item for item in transfers if actor_id is not None and item['toActorId'] == actor_id],
                'otherTransfers': [item for item in transfers if actor_id is not None and actor_id not in (item['fromActorId'], item['toActorId'])],
                'otherCosts': [item for item in costs if actor_id is not None and item['actorId'] != actor_id]}

    def validate_adjudication(self, db, value, task, proposal, resolution, snapshot=None):
        from game import fields, text_value, NeedsDecision
        fields(value, {'taskType', 'difficulty', 'burden', 'costKinds', 'rationale',
                       'basisEventIds', 'referenceIds', 'adjustments'})
        for key, values in (('taskType', TASK_TYPES), ('difficulty', DIFFICULTIES), ('burden', BURDENS)):
            if value[key] not in values:
                raise NeedsDecision('导演难度裁定分类无效。')
        text_value(value['rationale'], 2000)
        for key, maximum in (('costKinds', 6), ('basisEventIds', 12), ('referenceIds', 8)):
            items = value[key]
            if not isinstance(items, list) or len(items) > maximum or any(not isinstance(item, str) or not item or len(item) > 100 for item in items) or len(set(items)) != len(items):
                raise NeedsDecision('导演难度裁定来源无效。')
        if any(kind not in COST_KINDS for kind in value['costKinds']):
            raise NeedsDecision('导演成本构成无效。')
        if not isinstance(value['adjustments'], list) or len(value['adjustments']) > 8:
            raise NeedsDecision('导演难度调整无效。')
        available = {row['id']: row for row in self.adjudication_evidence(db, task)}
        authorized = {row['id']: row for row in (snapshot or {}).get('readArchive', {}).get('adjudicationEvidence', [])}
        if snapshot is not None:
            available = {key: row for key, row in available.items() if key in authorized}
        used = {}
        for adjustment in value['adjustments']:
            fields(adjustment, {'kind', 'reason', 'evidenceIds'})
            if adjustment['kind'] not in ADJUSTMENTS:
                raise NeedsDecision('导演难度调整类型无效。')
            text_value(adjustment['reason'], 1000)
            ids = adjustment['evidenceIds']
            if not isinstance(ids, list) or not 1 <= len(ids) <= 6 or any(not isinstance(identity, str) or identity not in available for identity in ids) or len(set(ids)) != len(ids):
                raise NeedsDecision('难度差异缺少可核对的事实依据。')
            for identity in ids:
                if available[identity]['kind'] == 'task' and adjustment['kind'] not in ('scope', 'method'):
                    raise NeedsDecision('当前意图只能证明任务规模或方法，不能创造能力与资源。')
                if snapshot is not None and digest(available[identity]) != digest(authorized[identity]):
                    from game import ReviewAgain
                    raise ReviewAgain('难度裁定依据已变化，请重新裁定。', 409)
                used[identity] = digest(available[identity])
        for identity in value['basisEventIds']:
            if not db.execute('SELECT 1 FROM events WHERE id=?', (identity,)).fetchone():
                raise NeedsDecision('导演难度裁定引用了不存在的事件。')
            if snapshot is not None and 'event:' + identity not in authorized:
                raise NeedsDecision('导演难度裁定引用了快照外的事件。')
        records = self.adjudication_records(db)
        by_id = {row['id']: row for row in records}
        if any(identity not in by_id for identity in value['referenceIds']):
            raise NeedsDecision('导演难度裁定引用了无效先例。')
        comparable = [row for row in records if row['taskType'] == value['taskType'] and row['difficulty'] == value['difficulty']]
        latest = comparable[-1] if comparable else None
        if latest and latest['id'] not in value['referenceIds']:
            dependencies = json.loads(task['dependencies']) if 'dependencies' in task.keys() and task['dependencies'] else {}
            equal_burden = latest['burden'] == value['burden'] and cost_kind_signature(latest['costKinds']) == cost_kind_signature(value['costKinds'])
            # A director cannot cite a ruling committed after its input snapshot.
            # Accept an equivalent new ruling without another paid review, while
            # still requiring the latest precedent that was actually available.
            if snapshot is not None:
                seen = snapshot.get('readArchive', {}).get('adjudications')
                concurrent = isinstance(seen, list) and not any(row['id'] == latest['id'] for row in seen)
                seen_comparable = [row for row in seen or [] if row['taskType'] == value['taskType'] and row['difficulty'] == value['difficulty']]
                compared_snapshot = not seen_comparable or seen_comparable[-1]['id'] in value['referenceIds']
                already_reviewed = concurrent and compared_snapshot
            else:
                # Execution follows the validated model result and its evidence.
                already_reviewed = 'adjudicationEvidence' in dependencies
            if not already_reviewed or not equal_burden:
                from game import ReviewAgain
                raise ReviewAgain('请比较同类同难度的最新全局裁定。', 409)
        different = BURDENS.index(value['burden']) != DIFFICULTIES.index(value['difficulty'])
        if latest:
            different = different or latest['burden'] != value['burden'] or cost_kind_signature(latest['costKinds']) != cost_kind_signature(value['costKinds'])
        if different and not value['adjustments']:
            raise NeedsDecision('相同难度的成本负担差异需要事实依据。')
        if value['difficulty'] != 'routine' and not value['costKinds']:
            raise NeedsDecision('此难度需要说明实际承担的成本。')
        return {'evidence': used, 'latestReferenceId': latest['id'] if latest else None}

    def commit_adjudication(self, db, task, event_id, original, resolution, evidence):
        if not task['adjudication']:
            return
        value = json.loads(task['adjudication'])
        session = self._game_status(db).get('sessionId') or 'prelude'
        db.execute('''INSERT INTO game_adjudications
            (id,session_id,task_id,event_id,actor_id,task_type,difficulty,assessment,actual_cost,evidence)
            VALUES (?,?,?,?,?,?,?,?,?,?)''',
            ('adjudication-' + task['id'], session, task['id'], event_id, task['actor_id'], value['taskType'],
             value['difficulty'], encoded(value), encoded(self.actual_action_cost(original, resolution, task['actor_id'])), encoded(evidence)))
