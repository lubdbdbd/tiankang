"""Cross-person difficulty precedents, grounded variation and atomic settlement."""
import copy
import json
import time
import unittest
from pathlib import Path

import test_game as fixture
from game import AccountError, GameStore, NeedsDecision, ReviewAgain, packed


class GameDifficultyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.GameTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        fixture.GameTests.tearDownClass.__func__(cls)

    setUp = fixture.GameTests.setUp
    tearDown = fixture.GameTests.tearDown
    model = fixture.GameTests.model
    command = fixture.GameTests.command
    task = fixture.GameTests.task
    budget = fixture.GameTests.budget

    def resource(self, identity, amount=100):
        # Historical wallets remain readable archives after the numeric economy retires.
        with self.store.connect() as db:
            db.execute('INSERT INTO resources VALUES (?,?,?,?,?)', (identity, '元', amount * 1000000, 0, 'legacy-fixture'))

    def prepare(self, actor='tkc-a', amount=0, minutes=30, references=None, adjustments=None):
        user = self.a if actor == 'tkc-a' else self.b
        task = self.store.command(user, {'text': '核对十张收据', 'requestId': 'difficulty-' + str(time.time_ns())})['task']
        with self.store.connect() as db:
            revision = db.execute('SELECT revision FROM actors WHERE id=?', (actor,)).fetchone()[0]
            resource = db.execute('SELECT revision FROM resources WHERE actor_id=? AND resource=\'元\'', (actor,)).fetchone()
            proposal = {'summary': '核对十张收据', 'visibility': 'private', 'participants': [actor], 'relatedActorIds': [],
                'expectedRevision': self.store.world_revision(db), 'requiresAdmin': False,
                'intent': {'goal': '核对十张收据', 'method': '逐项核对', 'targetIds': [actor], 'constraints': []}, 'mutations': []}
            resolution = {'outcome': 'success', 'summary': '核对完成。', 'durationMinutes': minutes,
                'costs': [{'actorId': actor, 'resource': '元', 'amount': amount, 'expectedRevision': resource[0]}] if amount else [],
                'basisEventIds': [], 'mutations': [{'type': 'status', 'actorId': actor, 'status': '核对完成', 'expectedRevision': revision}]}
            assessment = {'taskType': 'administration', 'difficulty': 'standard', 'burden': 'moderate',
                'costKinds': ['time', 'money'] if amount else ['time', 'effort'], 'rationale': '同样的收据和工作条件，承担相近负担。',
                'basisEventIds': [], 'referenceIds': references or [], 'adjustments': adjustments or []}
            db.execute("UPDATE tasks SET state='running',phase='execute',lease='difficulty-test',proposal=?,resolution=?,adjudication=? WHERE id=?",
                       (packed(proposal), packed(resolution), packed(assessment), task['id']))
        return task['id'], proposal, resolution, assessment

    def execute(self, item):
        return self.store.execute(item[0], 'difficulty-test')

    def latest(self):
        with self.store.connect() as db:
            return self.store.adjudication_records(db)[-1]

    def test_same_work_across_people_uses_realised_cost_precedent(self):
        self.resource('tkc-a'); self.resource('tkc-b')
        first = self.prepare(amount=2)
        self.execute(first)
        reference = self.latest()
        second = self.prepare('tkc-b', amount=2, references=[reference['id']])
        self.execute(second)
        with self.store.connect() as db:
            rows = self.store.adjudication_records(db)
            self.assertEqual(len(rows), 2)
            self.assertNotEqual(rows[0]['actorId'], rows[1]['actorId'])
            self.assertEqual(rows[0]['actualCost']['durationMinutes'], rows[1]['actualCost']['durationMinutes'])
            self.assertEqual(rows[0]['actualCost']['costs'][0]['amount'], rows[1]['actualCost']['costs'][0]['amount'])
            self.assertEqual(db.execute('SELECT COUNT(*) FROM events').fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT balance FROM resources WHERE actor_id='tkc-b'").fetchone()[0], 100000000)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM game_change_journal WHERE source_table='game_adjudications'").fetchone()[0], 2)

    def test_legacy_amounts_and_duration_differences_are_audit_only(self):
        self.resource('tkc-a'); self.resource('tkc-b', 1000000001)
        self.execute(self.prepare(amount=1))
        reference = self.latest()
        for amount, minutes in ((1000000000, 35), (0, 40)):
            with self.subTest(amount=amount, minutes=minutes):
                item = self.prepare('tkc-b', amount=amount, minutes=minutes, references=[reference['id']])
                item[3]['costKinds'] = ['time', 'money']
                with self.store.connect() as db:
                    db.execute('UPDATE tasks SET adjudication=? WHERE id=?', (packed(item[3]), item[0]))
                self.execute(item)
                reference = self.latest()
                self.assertEqual(reference['actualCost']['durationMinutes'], minutes)
        with self.store.connect() as db:
            records = self.store.adjudication_records(db)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM events').fetchone()[0], 3)
            self.assertEqual(len(records), 3)
            self.assertEqual(records[1]['actualCost']['costs'][0]['amount'], 1000000000)
            self.assertEqual(records[2]['actualCost']['costs'], [])
            self.assertEqual(db.execute("SELECT balance FROM resources WHERE actor_id='tkc-b'").fetchone()[0], 1000000001000000)

    def test_qualitative_burden_or_cost_composition_change_still_requires_facts(self):
        self.execute(self.prepare())
        reference = self.latest()
        for field, value in (('burden', 'heavy'), ('costKinds', ['time', 'resources'])):
            with self.subTest(field=field):
                item = self.prepare('tkc-b', references=[reference['id']])
                item[3][field] = value
                with self.store.connect() as db:
                    db.execute('UPDATE tasks SET adjudication=? WHERE id=?', (packed(item[3]), item[0]))
                with self.assertRaisesRegex(NeedsDecision, '事实依据'):
                    self.execute(item)
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM events').fetchone()[0], 1)

    def test_grounded_method_difference_is_allowed_without_a_fixed_price_scale(self):
        self.resource('tkc-a'); self.resource('tkc-b')
        self.execute(self.prepare(amount=2))
        with self.store.connect() as db:
            db.execute("UPDATE actors SET description='人物乙拥有已定档的收据分类设备，可缩短核对时间。',revision=revision+1 WHERE id='tkc-b'")
        item = self.prepare('tkc-b', amount=1, minutes=15, references=[self.latest()['id']],
            adjustments=[{'kind': 'ability', 'reason': '已定档分类设备缩短核对过程，减少工作消耗。', 'evidenceIds': ['actor:tkc-b']}])
        item[3].update(burden='light', costKinds=['time', 'resources'])
        with self.store.connect() as db:
            db.execute('UPDATE tasks SET adjudication=? WHERE id=?', (packed(item[3]), item[0]))
        self.execute(item)
        self.assertEqual(self.latest()['actualCost']['durationMinutes'], 15)
        self.assertEqual(self.latest()['burden'], 'light')

    def test_missing_or_invented_global_precedent_cannot_bypass_comparison(self):
        self.execute(self.prepare())
        item = self.prepare('tkc-b')
        with self.assertRaisesRegex(ReviewAgain, '最新全局'):
            self.execute(item)
        item[3]['referenceIds'] = ['invented-reference']
        with self.store.connect() as db, self.assertRaisesRegex(NeedsDecision, '无效先例'):
            self.store.validate_adjudication(db, item[3], self.task(item[0]), item[1], item[2])

    def test_invented_adjustment_cannot_create_world_effects(self):
        self.execute(self.prepare())
        item = self.prepare('tkc-b', minutes=15, references=[self.latest()['id']],
            adjustments=[{'kind': 'ability', 'reason': '具有资料中没有的能力。', 'evidenceIds': ['actor:invented']}])
        with self.assertRaisesRegex(NeedsDecision, '事实依据'):
            self.execute(item)
        self.assertEqual(self.latest()['actorId'], 'tkc-a')

    def test_qualitative_resource_burden_needs_no_numeric_budget_or_ledger(self):
        item = self.prepare()
        item[3]['costKinds'] = ['time', 'resources']
        item[3]['rationale'] = '整理收据需要普通办公耗材，按常规负担裁定。'
        with self.store.connect() as db:
            db.execute('UPDATE tasks SET adjudication=? WHERE id=?', (packed(item[3]), item[0]))
        self.execute(item)
        self.assertEqual(self.latest()['costKinds'], ['time', 'resources'])

    def test_immediate_status_change_accepts_qualitative_time_without_numeric_duration(self):
        item = self.prepare(minutes=0)
        proposal = dict(item[1]); proposal.pop('intent')
        with self.store.connect() as db:
            db.execute('UPDATE tasks SET proposal=?,resolution=NULL WHERE id=?', (packed(dict(proposal, mutations=item[2]['mutations'])), item[0]))
        self.execute(item)
        self.assertEqual(self.latest()['costKinds'], ['time', 'effort'])
        self.assertEqual(self.latest()['actualCost']['durationMinutes'], 0)

    def test_receipts_do_not_count_as_the_actors_expense(self):
        transfer = lambda payer, payee, amount: {'type': 'resource_transfer', 'fromActorId': payer, 'toActorId': payee, 'resource': '元', 'amount': amount, 'expectedFromRevision': 0, 'expectedToRevision': 0}
        first = self.store.actual_action_cost({'mutations': [transfer('a', 'b', 20), transfer('b', 'a', 5)]}, None, 'a')
        second = self.store.actual_action_cost({'mutations': [transfer('a', 'b', 5), transfer('b', 'a', 20)]}, None, 'a')
        self.assertEqual(first['transfers'][0]['amount'], 20)
        self.assertEqual(second['transfers'][0]['amount'], 5)
        self.assertEqual(first['receipts'][0]['amount'], 5)
        income = self.store.actual_action_cost({'mutations': [transfer('b', 'a', 20)]}, None, 'a')
        self.assertEqual(income['transfers'], [])

    def test_reviewed_evidence_change_requires_new_director_ruling_before_effects(self):
        item = self.prepare(adjustments=[{'kind': 'method', 'reason': '依据当前协助人员状态办理。', 'evidenceIds': ['actor:tkc-npc']}])
        with self.store.connect() as db:
            check = self.store.validate_adjudication(db, item[3], self.task(item[0]), item[1], item[2])
            db.execute('UPDATE tasks SET dependencies=? WHERE id=?', (packed({'adjudicationEvidence': check['evidence']}), item[0]))
            db.execute("UPDATE actors SET description='协助人员已改为独自出城',revision=revision+1 WHERE id='tkc-npc'")
        with self.assertRaisesRegex(ReviewAgain, '依据已变化'):
            self.execute(item)
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM events').fetchone()[0], 0)

    def test_current_intent_can_ground_scope_changes_without_inventing_abilities(self):
        self.execute(self.prepare())
        item = self.prepare('tkc-b', minutes=60, references=[self.latest()['id']])
        adjustment = {'kind': 'scope', 'reason': '本次范围由十张增加至二十张收据。', 'evidenceIds': ['task:' + item[0]]}
        item[3]['adjustments'] = [adjustment]
        with self.store.connect() as db:
            db.execute('UPDATE tasks SET text=?,adjudication=? WHERE id=?', ('核对二十张收据', packed(item[3]), item[0]))
        self.execute(item)
        another = self.prepare('tkc-b', minutes=15, references=[self.latest()['id']])
        another[3]['adjustments'] = [{'kind': 'ability', 'reason': '本人自称有超常能力。', 'evidenceIds': ['task:' + another[0]]}]
        with self.store.connect() as db, self.assertRaisesRegex(NeedsDecision, '不能创造能力'):
            self.store.validate_adjudication(db, another[3], self.task(another[0]), another[1], another[2])

    def test_newly_committed_comparable_ruling_invalidates_concurrent_old_review(self):
        first, second = self.prepare(), self.prepare('tkc-b', minutes=35)
        self.execute(first)
        reference = self.latest()['id']
        with self.assertRaisesRegex(ReviewAgain, '最新全局'):
            self.execute(second)
        with self.store.connect() as db:
            db.execute('UPDATE tasks SET dependencies=? WHERE id=?', (packed({'adjudicationEvidence': {}}), second[0]))
        self.execute(second)
        self.assertEqual(self.latest()['comparisonReferenceId'], reference)
        self.assertEqual(self.latest()['actualCost']['durationMinutes'], 35)

    def difficulty_snapshot(self, item):
        context, _ = self.store.context(dict(self.task(item[0]), phase='action_review'), 'director')
        return dict(context, readArchive=context.read_archive)

    def test_equivalent_precedent_committed_during_model_call_uses_snapshot_without_re_review(self):
        first, second = self.prepare(), self.prepare('tkc-b', minutes=35)
        snapshot = self.difficulty_snapshot(second)
        self.assertFalse(snapshot['readArchive']['adjudications'])
        self.execute(first)
        reference = self.latest()['id']
        second[3]['costKinds'].reverse()
        with self.store.connect() as db:
            check = self.store.validate_adjudication(db, second[3], self.task(second[0]), second[1], second[2], snapshot)
            self.assertEqual(check['latestReferenceId'], reference)
            db.execute('UPDATE tasks SET dependencies=?,adjudication=? WHERE id=?',
                       (packed({'adjudicationEvidence': check['evidence']}), packed(second[3]), second[0]))
        self.execute(second)
        self.assertEqual(self.latest()['comparisonReferenceId'], reference)
        self.assertEqual(self.task(second[0])['state'], 'completed')
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM game_adjudications').fetchone()[0], 2)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM model_calls').fetchone()[0], 0)

    def test_equivalent_concurrent_precedent_does_not_excuse_omitting_an_already_visible_precedent(self):
        self.execute(self.prepare())
        earlier = self.latest()['id']
        second = self.prepare('tkc-b')
        snapshot = self.difficulty_snapshot(second)
        with self.store.connect() as db, self.assertRaisesRegex(ReviewAgain, '最新全局'):
            self.store.validate_adjudication(db, second[3], self.task(second[0]), second[1], second[2], snapshot)
        self.execute(self.prepare(references=[earlier]))
        with self.store.connect() as db, self.assertRaisesRegex(ReviewAgain, '最新全局'):
            self.store.validate_adjudication(db, second[3], self.task(second[0]), second[1], second[2], snapshot)
        second[3]['referenceIds'] = [earlier]
        with self.store.connect() as db:
            self.assertEqual(self.store.validate_adjudication(db, second[3], self.task(second[0]), second[1], second[2], snapshot)['latestReferenceId'], self.latest()['id'])

    def test_concurrent_time_and_effort_wording_does_not_repeat_a_paid_review(self):
        first, second = self.prepare(), self.prepare('tkc-b', minutes=35)
        snapshot = self.difficulty_snapshot(second)
        self.execute(first)
        reference = self.latest()['id']
        for kinds in (['time'], ['effort'], ['time', 'effort']):
            changed = copy.deepcopy(second[3]); changed['costKinds'] = kinds
            with self.subTest(kinds=kinds), self.store.connect() as db:
                check = self.store.validate_adjudication(db, changed, self.task(second[0]), second[1], second[2], snapshot)
                self.assertEqual(check['latestReferenceId'], reference)
        second[3]['costKinds'] = ['time']
        with self.store.connect() as db:
            db.execute('UPDATE tasks SET dependencies=?,adjudication=? WHERE id=?',
                       (packed({'adjudicationEvidence': {}}), packed(second[3]), second[0]))
        self.execute(second)
        self.assertEqual(self.latest()['costKinds'], ['time'])
        self.assertEqual(self.latest()['comparisonReferenceId'], reference)
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM model_calls').fetchone()[0], 0)

    def test_concurrent_precedent_with_real_cost_difference_or_unproven_snapshot_requires_review(self):
        first, second = self.prepare(), self.prepare('tkc-b')
        snapshot = self.difficulty_snapshot(second)
        self.execute(first)
        for field, value in (('burden', 'heavy'), ('costKinds', ['time', 'resources'])):
            changed = copy.deepcopy(second[3]); changed[field] = value
            with self.subTest(field=field), self.store.connect() as db, self.assertRaisesRegex(ReviewAgain, '最新全局'):
                self.store.validate_adjudication(db, changed, self.task(second[0]), second[1], second[2], snapshot)
        incomplete = copy.deepcopy(snapshot); del incomplete['readArchive']['adjudications']
        with self.store.connect() as db, self.assertRaisesRegex(ReviewAgain, '最新全局'):
            self.store.validate_adjudication(db, second[3], self.task(second[0]), second[1], second[2], incomplete)

    def test_restart_keeps_precedents_director_private_and_old_resolutions_compatible(self):
        self.execute(self.prepare())
        reopened = GameStore(self.accounts, self.characters, self.path, seed_path=Path(self.temp.name) / 'none.json')
        next_item = self.prepare('tkc-b', references=[self.latest()['id']])
        review_task = dict(self.task(next_item[0]), phase='action_review')
        director, _ = reopened.context(review_task, 'director')
        secretary, _ = reopened.context(review_task, 'secretary')
        self.assertEqual(director['adjudicationReferences'][0]['actorId'], 'tkc-a')
        self.assertIn('adjudications', director.read_archive)
        self.assertNotIn('adjudications', secretary.read_archive)
        self.assertNotIn('adjudicationEvidence', secretary)
        with self.store.connect() as db:
            db.execute('UPDATE tasks SET adjudication=NULL WHERE id=?', (next_item[0],))
        self.execute(next_item)
        self.assertEqual(self.latest()['actorId'], 'tkc-a')

    def test_copied_readonly_metadata_is_discarded_without_inventing_core_fields(self):
        self.budget()
        original = self.model
        def copied_metadata(role, actor, request, context, history):
            result = original(role, actor, request, context, history)
            if role == 'director' and request['phase'] == 'action_review':
                result['output']['adjudication'].update(id='forged-id', actualCost={'durationMinutes': 999999},
                    comparisonReferenceId='forged-reference', authority='forged-authority')
            return result
        self.service.run_agent = copied_metadata
        task = self.command()
        for _ in range(8):
            self.service.run_once()
        self.assertEqual(self.task(task['id'])['state'], 'completed')
        self.assertEqual(self.task(task['id'])['repair_count'], 0)
        assessment = json.loads(self.task(task['id'])['adjudication'])
        self.assertNotIn('actualCost', assessment)
        self.assertEqual(self.latest()['actualCost']['durationMinutes'], 0)
        with self.store.connect() as db:
            raw = json.loads(db.execute("SELECT output FROM model_calls WHERE task_id=? AND phase='action_review'", (task['id'],)).fetchone()[0])
            self.assertEqual(raw['adjudication']['actualCost']['durationMinutes'], 999999)
        with self.store.connect() as db, self.assertRaisesRegex(AccountError, '结构化|字段'):
            self.store.validate_adjudication(db, dict(assessment, price=10), self.task(task['id']), json.loads(self.task(task['id'])['proposal']), None)

    def test_director_secret_rejection_is_not_sent_back_to_secretary_model(self):
        self.budget()
        original = self.model
        secretary_inputs = []
        def rejected_private(role, actor, request, context, history):
            result = original(role, actor, request, context, history)
            if role == 'secretary':
                secretary_inputs.append(copy.deepcopy({'task': request, 'context': context, 'history': history}))
                if len(secretary_inputs) == 1:
                    result['output']['proposal']['intent'] = {'goal': '查阅公开资料', 'method': '阅读', 'targetIds': [actor], 'constraints': []}
                else:
                    result['output'].update(kind='chat', proposal=None)
            elif role == 'director':
                result['output'].update(publicObservation=None, approved=False, proposal=None, requiresAdmin=False,
                    reason='第三人私密计划 BLACK-LETTER', publishNews=False, resolution=None, adjudication=None)
            return result
        self.service.run_agent = rejected_private
        task = self.command()
        self.service.run_once(); self.service.run_once()
        self.assertIn('BLACK-LETTER', self.task(task['id'])['error'])
        self.service.run_once()
        self.assertEqual(len(secretary_inputs), 2)
        self.assertNotIn('BLACK-LETTER', packed(secretary_inputs[1]))
        with self.store.connect() as db:
            raw = db.execute("SELECT output FROM model_calls WHERE task_id=? AND phase='action_review'", (task['id'],)).fetchone()[0]
            self.assertIn('BLACK-LETTER', raw)


if __name__ == '__main__':
    unittest.main()
