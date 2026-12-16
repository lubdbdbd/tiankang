"""Regression cases from an independent review of action/report separation."""
import copy
import json
import time
import unittest

import test_game as fixture
from game import AccountError, packed


class EfficiencyReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.GameTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        fixture.GameTests.tearDownClass.__func__(cls)

    setUp = fixture.GameTests.setUp
    tearDown = fixture.GameTests.tearDown
    model = fixture.GameTests.model
    budget = fixture.GameTests.budget
    command = fixture.GameTests.command
    task = fixture.GameTests.task
    drain = fixture.GameTests.drain

    def test_approved_null_proposal_reuses_only_the_engine_bound_current_task(self):
        self.budget()
        self.visibility, self.publish_news = 'private', False
        self.mutations = [{'type': 'status', 'actorId': 'tkc-a', 'status': '本人的资料核对完成', 'expectedRevision': 0}]
        original = self.model
        def bound_model(role, actor, request, context, history):
            response = original(role, actor, request, context, history)
            if request['phase'] == 'action_review':
                self.assertEqual(request['proposalReferenceVersion'], 1)
                self.assertEqual(request['proposal']['mutations'], self.mutations)
                response['output']['proposal'] = None
            return response
        self.service.run_agent = bound_model
        task = self.command('核对自己的资料', 'reference-current-task')
        self.drain()
        self.assertEqual(self.task(task['id'])['state'], 'completed')
        self.assertEqual(self.task(task['id'])['repair_count'], 0)
        with self.store.connect() as db:
            event = db.execute('SELECT * FROM events WHERE task_id=?', (task['id'],)).fetchone()
            self.assertEqual(json.loads(event['mutations']), self.mutations)
            self.assertEqual(db.execute("SELECT status FROM actors WHERE id='tkc-a'").fetchone()[0], '本人的资料核对完成')
            self.assertNotEqual(db.execute("SELECT status FROM actors WHERE id='tkc-b'").fetchone()[0], '本人的资料核对完成')
            source = json.loads(db.execute("SELECT payload FROM model_call_inputs WHERE id=?", (task['id'] + ':action_review:0',)).fetchone()[0])
            self.assertEqual(source['task']['proposalReferenceVersion'], 1)

    def test_nonnull_foreign_proposal_cannot_replace_the_current_task(self):
        self.budget()
        self.publish_news = False
        self.visibility = 'private'
        original = self.model
        foreign = {'summary': '乙独立完成资料整理', 'visibility': 'private', 'participants': ['tkc-b'],
                   'relatedActorIds': [], 'expectedRevision': 0, 'requiresAdmin': False,
                   'mutations': [{'type': 'status', 'actorId': 'tkc-b', 'status': '冒用其他任务的后果', 'expectedRevision': 0}]}
        task = self.command('查阅本人的资料', 'reference-swap-target')
        self.service.run_once()
        with self.store.connect() as db:
            other = self.store._new_task(db, 'tkc-b', '乙整理资料', user_id=self.b['id'])
            db.execute("UPDATE tasks SET proposal=?,state='awaiting_player',phase='awaiting_plan' WHERE id=?", (packed(foreign), other['id']))
        def swapped_model(role, actor, request, context, history):
            response = original(role, actor, request, context, history)
            if request['phase'] == 'action_review':
                self.assertEqual(request['proposalReferenceVersion'], 1)
                response['output']['proposal'] = copy.deepcopy(foreign)
            return response
        self.service.run_agent = swapped_model
        claimed = self.service._claim()
        self.assertEqual(claimed['id'], task['id'])
        with self.assertRaisesRegex(AccountError, '不可替换'):
            self.service._step(claimed)
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM events').fetchone()[0], 0)
            self.assertNotEqual(db.execute("SELECT status FROM actors WHERE id='tkc-b'").fetchone()[0], '冒用其他任务的后果')
            self.assertNotEqual(json.loads(self.task(task['id'])['proposal']), foreign)

    def test_legacy_review_without_bound_reference_version_cannot_approve_null(self):
        self.budget()
        task = self.command('查阅资料', 'reference-legacy-null')
        self.service.run_once()
        claimed = self.service._claim()
        self.service._model = lambda *_: {'approved': True, 'requiresAdmin': False, 'reason': '通过。',
                                          'proposal': None, 'publishNews': False, 'newsValueReason': '个人日常。'}
        with self.assertRaisesRegex(AccountError, '不可替换'):
            self.service._step(claimed)
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM events WHERE task_id=?', (task['id'],)).fetchone()[0], 0)

    def test_failed_followup_does_not_claim_its_trigger_event_as_its_completed_action(self):
        with self.store.connect() as db:
            cause = self.store._new_task(db, 'tkc-b', '乙发布一条公开消息', 'reaction')
            db.execute("UPDATE tasks SET state='completed',phase='done' WHERE id=?", (cause['id'],))
            db.execute('''INSERT INTO events(id,task_id,actor_id,summary,visibility,participants,related,
                mutations,world_revision,created_at,publish_news) VALUES (?,?,?,?,?,?,?,?,?,?,?)''',
                ('other-public-event', cause['id'], 'tkc-b', '乙开始接受业务咨询。', 'public', packed(['tkc-b']),
                 '[]', '[]', self.store.world_revision(db), int(time.time() * 1000), 0))
            followup = self.store._new_task(db, 'tkc-a', '根据这条消息考虑后续拜访', 'plan_check', self.a['id'],
                                           'review-trigger-case', 'other-public-event')
            db.execute("UPDATE tasks SET state='running',lease='failure-test' WHERE id=?", (followup['id'],))
            task = db.execute('SELECT * FROM tasks WHERE id=?', (followup['id'],)).fetchone()
        self.service._update(task, state='failed', error='模型处理失败，任务已保存，可重试。')
        with self.store.connect() as db:
            messages = db.execute("SELECT * FROM messages WHERE task_id=? AND role='secretary'", (task['id'],)).fetchall()
            self.assertEqual(len(messages), 1)
            self.assertEqual(messages[0]['user_id'], self.a['id'])
            self.assertNotIn('已完成的办理结果已保存', messages[0]['text'])
            self.assertIn('未完成', messages[0]['text'])
            self.assertEqual(db.execute('SELECT COUNT(*) FROM events WHERE task_id=?', (task['id'],)).fetchone()[0], 0)


if __name__ == '__main__':
    unittest.main()
