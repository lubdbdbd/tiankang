"""Transactional action contracts and bounded concurrent scheduling."""
import copy
import json
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor

import test_game as fixture
from game import AccountError, GameService, NeedsDecision, ReviewAgain, packed


class ActionMechanismTests(unittest.TestCase):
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
    count = fixture.GameTests.count

    def prepare(self, mutations, resolution=None, admin=False):
        task = self.command(request='action-' + str(time.time_ns()))
        with self.store.connect() as db:
            proposal = {'summary': '人物完成工作。', 'visibility': 'private', 'participants': ['tkc-a', 'tkc-b', 'tkc-npc'],
                        'relatedActorIds': [], 'expectedRevision': self.store.world_revision(db), 'mutations': mutations, 'requiresAdmin': False}
            if resolution:
                proposal['intent'] = {'goal': '完成工作', 'method': '按当前条件尝试', 'targetIds': ['tkc-a', 'tkc-b', 'tkc-npc'], 'constraints': []}
            db.execute("UPDATE tasks SET phase='execute',state='running',lease='action-test',proposal=?,resolution=?,admin_approved=? WHERE id=?",
                       (packed(proposal), packed(resolution) if resolution else None, int(admin), task['id']))
        return task['id']

    def actor_revision(self):
        with self.store.connect() as db:
            return db.execute("SELECT revision FROM actors WHERE id='tkc-a'").fetchone()[0]

    def resources(self, balance=10):
        with self.store.connect() as db:
            for actor, amount in [('tkc-a', balance), ('tkc-b', 0), ('tkc-npc', 0)]:
                db.execute('INSERT INTO resources VALUES (?,?,?,?,?)', (actor, '元', amount * 1000000, 0, '历史余额'))

    def transfer(self, target, amount):
        return {'type': 'resource_transfer', 'fromActorId': 'tkc-a', 'toActorId': target,
                'resource': '元', 'amount': amount, 'expectedFromRevision': 0, 'expectedToRevision': 0}

    def balances(self):
        with self.store.connect() as db:
            return {row['actor_id']: row['balance'] for row in db.execute("SELECT * FROM resources WHERE resource='元'")}

    def test_multi_field_actor_and_legacy_resource_event_commit_once(self):
        self.resources()
        revision = self.actor_revision()
        identity = self.prepare([{'type': 'location', 'actorId': 'tkc-a', 'locationId': 'tk-002', 'expectedRevision': revision},
            {'type': 'status', 'actorId': 'tkc-a', 'status': '工作后感到疲惫', 'expectedRevision': revision},
            {'type': 'plan', 'actorId': 'tkc-a', 'text': '稍后休息', 'trigger': 'manual', 'expectedRevision': revision},
            self.transfer('tkc-b', 3), self.transfer('tkc-npc', 4)])
        self.store.execute(identity, 'action-test')
        self.assertEqual(self.balances(), {'tkc-a': 10000000, 'tkc-b': 0, 'tkc-npc': 0})
        with self.store.connect() as db:
            row = db.execute("SELECT * FROM actors WHERE id='tkc-a'").fetchone()
            self.assertEqual((row['location_id'], row['status'], row['revision']), ('tk-002', '工作后感到疲惫', revision + 1))
            self.assertEqual(db.execute('SELECT COUNT(*) FROM events WHERE task_id=?', (identity,)).fetchone()[0], 1)

    def test_legacy_overdraw_does_not_block_narrative_effects(self):
        self.resources(5)
        revision = self.actor_revision()
        identity = self.prepare([self.transfer('tkc-b', 3), self.transfer('tkc-npc', 4),
            {'type': 'status', 'actorId': 'tkc-a', 'status': '已付款', 'expectedRevision': revision}])
        self.store.execute(identity, 'action-test')
        self.assertEqual(self.balances()['tkc-a'], 5000000)
        self.assertEqual(self.actor_revision(), revision + 1)
        self.assertEqual(self.count('events'), 1)

    def test_stale_actor_revision_rolls_back_all_narrative_effects(self):
        self.resources(0)
        revision = self.actor_revision()
        identity = self.prepare([self.transfer('tkc-npc', 1000),
            {'type': 'location', 'actorId': 'tkc-a', 'locationId': 'tk-002', 'expectedRevision': revision},
            {'type': 'status', 'actorId': 'tkc-a', 'status': '已完成交接', 'expectedRevision': revision + 1}])
        with self.assertRaises(ReviewAgain):
            self.store.execute(identity, 'action-test')
        self.assertEqual(self.actor_revision(), revision)
        self.assertEqual(self.count('events'), 0)
        self.assertEqual(self.balances()['tkc-a'], 0)

    def test_partial_resolution_executes_result_without_numerical_consumption(self):
        self.resources()
        revision = self.actor_revision()
        suggestion = [{'type': 'status', 'actorId': 'tkc-a', 'status': '调查全部完成', 'expectedRevision': revision}]
        resolution = {'outcome': 'partial', 'summary': '查到一份账目，尚缺交货记录。', 'durationMinutes': 30,
            'costs': [{'actorId': 'tkc-a', 'resource': '元', 'amount': 2, 'expectedRevision': 0}], 'basisEventIds': [],
            'mutations': [{'type': 'status', 'actorId': 'tkc-a', 'status': '已取得部分线索', 'expectedRevision': revision}]}
        identity = self.prepare(suggestion, resolution)
        self.store.execute(identity, 'action-test')
        self.assertEqual(self.balances()['tkc-a'], 10000000)
        task = self.store.task_public(self.task(identity))
        self.assertEqual(task['message'], resolution['summary'])
        self.assertEqual(task['resolution']['outcome'], 'partial')
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT status FROM actors WHERE id='tkc-a'").fetchone()[0], '已取得部分线索')

    def test_dsh_and_python_limits_match(self):
        revision = self.actor_revision()
        task = self.command()
        with self.store.connect() as db:
            proposal = {'summary': '测试合同', 'visibility': 'private', 'participants': ['tkc-a'], 'relatedActorIds': [],
                'expectedRevision': self.store.world_revision(db), 'mutations': [{'type': 'status', 'actorId': 'tkc-a', 'status': '长' * 160, 'expectedRevision': revision}], 'requiresAdmin': False}
        self.store.validate_proposal(proposal, 'tkc-a')
        proposal['mutations'][0]['status'] += '长'
        with self.assertRaises(AccountError):
            self.store.validate_proposal(proposal, 'tkc-a')

    def test_thirty_game_minutes_settle_by_event_time(self):
        self.budget()
        self.visibility = 'private'
        original = self.model
        def intended(role, actor, request, context, history):
            response = original(role, actor, request, context, history)
            if role == 'secretary':
                response['output']['proposal']['intent'] = {'goal': '前往乙地', 'method': '步行', 'targetIds': [actor], 'constraints': []}
            elif role == 'director' and request['phase'] == 'action_review':
                response['output'].update(publishNews=False, newsValueReason='个人移动。', resolution={
                    'outcome': 'success', 'summary': '人物走到了乙地。', 'durationMinutes': 30, 'costs': [], 'basisEventIds': [],
                    'mutations': [{'type': 'location', 'actorId': actor, 'locationId': 'tk-002', 'expectedRevision': context['actor']['revision']}]})
            return response
        self.service.run_agent = intended
        task = self.command()
        self.service.run_once(); self.service.run_once()
        self.assertEqual(self.task(task['id'])['phase'], 'execute')
        self.store.pause_game(self.owner, {'requestId': 'pause-timed-action'})
        self.assertEqual(self.service.run_once(), 0)
        self.assertEqual(self.task(task['id'])['state'], 'queued')
        self.assertEqual(self.count('events'), 0)
        self.store.resume_game(self.owner, {'requestId': 'resume-timed-action'})
        with self.store.connect() as db:
            # Bypass only the two-second real response window, not the game duration.
            db.execute('UPDATE tasks SET available_at=0 WHERE id=?', (task['id'],))
        began = time.monotonic()
        self.service.run_once()
        self.assertLess(time.monotonic() - began, 1)
        self.assertEqual(self.task(task['id'])['state'], 'completed')
        self.assertEqual(self.store.player(self.a)['locationId'], 'tk-002')
        with self.store.connect() as db:
            self.assertGreaterEqual(db.execute('SELECT tick_ms FROM game_clock WHERE singleton=1').fetchone()[0], 1800000)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM game_clock_advances WHERE source_task_id=?', (task['id'],)).fetchone()[0], 1)

    def test_unrelated_actor_change_does_not_repeat_director(self):
        self.budget()
        self.visibility, self.publish_news = 'private', False
        self.mutations = [{'type': 'location', 'actorId': 'tkc-a', 'locationId': 'tk-002', 'expectedRevision': self.actor_revision()}]
        task = self.command()
        self.service.run_once(); self.service.run_once()
        with self.store.connect() as db:
            db.execute("UPDATE actors SET revision=revision+1,status='忙于自己的事' WHERE id='tkc-b'")
            db.execute("UPDATE metadata SET value=CAST(value AS INTEGER)+1 WHERE key='world_revision'")
        self.service.run_once()
        self.assertEqual(self.task(task['id'])['state'], 'completed')
        self.assertEqual(self.task(task['id'])['review_retries'], 0)
        self.assertEqual(len([call for call in self.calls if call[0] == 'director']), 1)

    def test_proposal_snapshot_metadata_is_bound_without_changing_raw_output(self):
        self.budget()
        self.visibility, self.publish_news = 'private', False
        opening_actor_revision = self.actor_revision()
        self.mutations = [{'type': 'location', 'actorId': 'tkc-a', 'locationId': 'tk-002', 'expectedRevision': opening_actor_revision}]
        original = self.model
        def confused_world_revision(role, actor, request, context, history):
            response = original(role, actor, request, context, history)
            if role == 'secretary':
                response['output']['proposal']['expectedRevision'] = opening_actor_revision
            return response
        self.service.run_agent = confused_world_revision
        task = self.command()
        self.service.run_once()
        bound = json.loads(self.task(task['id'])['proposal'])
        with self.store.connect() as db:
            call = db.execute("SELECT * FROM model_calls WHERE task_id=? AND phase='secretary'", (task['id'],)).fetchone()
            raw = json.loads(call['output'])['proposal']
            self.assertEqual(bound['expectedRevision'], call['world_revision'])
            self.assertNotEqual(bound['expectedRevision'], raw['expectedRevision'])
            self.assertEqual(bound['mutations'], raw['mutations'])
            # Another actor changes after proposal admission and before review.
            db.execute("UPDATE actors SET status='另有安排',revision=revision+1 WHERE id='tkc-b'")
            db.execute("UPDATE metadata SET value=CAST(value AS INTEGER)+1 WHERE key='world_revision'")
        review_context, _ = self.store.context(self.task(task['id']), 'director')
        self.assertEqual(review_context.read_archive['preflight']['reviewProposal'], bound)
        secretary_context, _ = self.store.context(self.task(task['id']), 'secretary')
        self.assertNotIn('reviewProposal', secretary_context.read_archive['preflight'])
        self.service.run_once(); self.service.run_once()
        self.assertEqual(self.task(task['id'])['state'], 'completed')
        self.assertEqual(self.task(task['id'])['review_retries'], 0)
        reviewed = next(call for call in self.calls if call[0] == 'director')
        self.assertEqual(reviewed[2]['proposal'], bound)
        self.assertGreater(reviewed[3]['worldRevision'], bound['expectedRevision'])

    def test_known_contract_failure_has_one_bounded_repair(self):
        self.budget()
        original = self.model
        attempts = []
        def malformed_once(role, actor, request, context, history):
            response = original(role, actor, request, context, history)
            if role == 'secretary':
                attempts.append(request)
                if len(attempts) == 1:
                    response['output']['proposal'] = {'unexpected': True}
            return response
        self.service.run_agent = malformed_once
        task = self.command()
        self.drain()
        self.assertEqual(self.task(task['id'])['state'], 'completed')
        self.assertEqual(self.task(task['id'])['repair_count'], 1)
        self.assertEqual(len(attempts), 2)
        self.assertIn('revisionInstructions', attempts[1])
        self.assertEqual(self.count('events'), 1)

    def test_unknown_news_failure_publishes_fact_without_paid_retry(self):
        self.budget()
        original = self.model
        writes = []
        def unavailable_news(role, actor, request, context, history):
            if role == 'news':
                writes.append(request)
                raise RuntimeError('simulated unknown transport outcome')
            return original(role, actor, request, context, history)
        self.service.run_agent = unavailable_news
        task = self.command()
        self.drain()
        row = self.task(task['id'])
        self.assertEqual((row['state'], row['phase'], row['brief_published']), ('failed', 'news_write', 1))
        self.assertEqual(len(writes), 1)
        self.assertEqual(self.count('events'), 1)
        self.assertEqual(self.count('news'), 1)
        with self.store.connect() as db:
            call = db.execute("SELECT * FROM model_calls WHERE task_id=? AND phase='news_write'", (task['id'],)).fetchone()
            self.assertEqual(call['state'], 'unknown')
            self.assertIsNone(call['cost'])

    def test_independent_private_reply_does_not_wait_for_slow_news(self):
        self.budget()
        slow = self.command(request='slow-news-task')
        fast = self.store.command(self.b, {'text': '你好', 'requestId': 'independent-chat'})['task']
        entered, release, replied = threading.Event(), threading.Event(), threading.Event()
        with self.store.connect() as db:
            db.execute("UPDATE tasks SET phase='news_write',event_id='test-event',created_at=1,updated_at=1 WHERE id=?", (slow['id'],))
        original = self.service._step
        def step(task):
            if task['id'] == slow['id']:
                entered.set(); release.wait(5)
                self.service._update(task, state='completed', phase='done')
            else:
                replied.set(); self.service._update(task, state='completed', phase='done')
        self.service._step = step
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(self.service.run_once)
                self.assertTrue(entered.wait(2))
                second = pool.submit(self.service.run_once)
                self.assertTrue(replied.wait(2))
                release.set(); first.result(); second.result()
        finally:
            release.set(); self.service._step = original

    def test_same_actor_keeps_insertion_order_and_one_live_lease(self):
        first = self.command(request='ordered-first')
        second = self.command(request='ordered-second')
        with self.store.connect() as db:
            db.execute('UPDATE tasks SET created_at=1,updated_at=1 WHERE id IN (?,?)', (first['id'], second['id']))
        claimed = self.service._claim()
        self.assertEqual(claimed['id'], first['id'])
        self.assertIsNone(self.service._claim())
        self.service._update(claimed, state='completed', phase='done')
        self.assertEqual(self.service._claim()['id'], second['id'])


if __name__ == '__main__':
    unittest.main()
