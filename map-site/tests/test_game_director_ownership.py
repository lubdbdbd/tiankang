"""Director ownership, human intervention and narrative resource regression."""
import unittest

import test_game as fixture
from game import AccountError, NeedsDecision, explicit_admin_request, packed


class DirectorOwnershipTests(unittest.TestCase):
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

    def test_secretary_referral_does_not_override_director_ruling(self):
        self.budget()
        self.requires_admin = True
        task = self.command()
        self.drain()
        self.assertEqual(self.task(task['id'])['state'], 'completed')
        self.assertEqual(self.count('events'), 1)
        self.assertEqual(self.store.tasks(self.owner, decisions=True), [])

    def test_director_must_resolve_ordinary_referral_with_bounded_repair(self):
        self.budget()
        original = self.model
        reviews = []
        def model(role, actor, request, context, history):
            result = original(role, actor, request, context, history)
            if role == 'director' and request['phase'] == 'action_review':
                reviews.append(request)
                if len(reviews) == 1:
                    result['output'].update(requiresAdmin=True, reason='缺少报价，请管理员决定。')
            return result
        self.service.run_agent = model
        task = self.command('委托熟人调查旧事')
        self.drain()
        self.assertEqual(self.task(task['id'])['state'], 'completed')
        self.assertEqual(len(reviews), 2)
        self.assertIn('总导演', reviews[1]['revisionInstructions'])
        self.assertEqual(self.count('events'), 1)

    def test_repeated_director_referral_rejects_without_human_queue(self):
        self.budget()
        original = self.model
        def model(role, actor, request, context, history):
            result = original(role, actor, request, context, history)
            if role == 'director' and request['phase'] == 'action_review':
                result['output'].update(requiresAdmin=True, reason='未完成裁定。')
            return result
        self.service.run_agent = model
        task = self.command()
        self.drain()
        self.assertEqual(self.task(task['id'])['state'], 'rejected')
        self.assertEqual(self.count('events'), 0)
        self.assertEqual(self.store.tasks(self.owner, decisions=True), [])

    def test_explicit_player_human_intervention_stays_in_admin_queue(self):
        self.budget()
        task = self.command('请管理员裁决是否修改本次世界规则')
        self.drain()
        self.assertEqual(self.task(task['id'])['state'], 'awaiting_admin')
        self.assertEqual(self.count('events'), 0)
        with self.store.connect() as db:
            self.store._resume_director_cases(db)
        self.assertEqual(self.task(task['id'])['state'], 'awaiting_admin')

    def test_negated_quoted_and_questioned_intervention_does_not_authorize(self):
        for content in ('不要请管理员决定', '无需交给管理员介入', '请不要请管理员裁决',
                        '他说：“请管理员裁决”。', '请你告诉我是否要请管理员裁决',
                        '是否需要请管理员裁决', '我没有要求请管理员裁决', '请问管理员是否介入',
                        '请管理员不要介入', '请管理员别裁决', '请管理员是否介入'):
            with self.subTest(content=content):
                self.assertFalse(explicit_admin_request({'user_id': self.a['id'], 'kind': 'command', 'text': content}))
        for content in ('请管理员裁决是否修改本次世界规则', '我希望请管理员介入本次世界规则修改', '现在交给管理员决定', '我要求管理员裁决'):
            with self.subTest(content=content):
                self.assertTrue(explicit_admin_request({'user_id': self.a['id'], 'kind': 'command', 'text': content}))
        self.assertFalse(explicit_admin_request({'user_id': None, 'kind': 'reaction', 'text': '请管理员裁决'}))

    def test_legacy_referral_migration_resumes_without_approval_and_is_idempotent(self):
        self.budget()
        task = self.command()
        self.service.run_once()
        with self.store.connect() as db:
            db.execute("UPDATE tasks SET state='awaiting_admin',phase='execute',error='余额待管理员登记' WHERE id=?", (task['id'],))
            self.store._resume_director_cases(db)
            first = dict(db.execute('SELECT * FROM tasks WHERE id=?', (task['id'],)).fetchone())
            self.store._resume_director_cases(db)
            second = dict(db.execute('SELECT * FROM tasks WHERE id=?', (task['id'],)).fetchone())
        self.assertEqual(first, second)
        self.assertEqual((first['state'], first['phase'], first['admin_approved']), ('queued', 'action_review', 0))
        self.drain()
        self.assertEqual(self.task(task['id'])['state'], 'completed')
        self.assertEqual(self.count('events'), 1)

    def test_legacy_unknown_real_model_charge_is_not_automatically_retried(self):
        self.budget()
        task = self.command()
        with self.store.connect() as db:
            db.execute("UPDATE tasks SET state='awaiting_admin' WHERE id=?", (task['id'],))
            db.execute("INSERT INTO model_calls(id,task_id,phase,day,state,reserved,created_at) VALUES (?,?,?,?,'unknown',200000,0)",
                       (task['id'] + ':secretary:0', task['id'], 'secretary', self.store.day()))
            self.store._resume_director_cases(db)
        self.assertEqual(self.task(task['id'])['state'], 'awaiting_admin')
        self.service.run_once()
        self.assertEqual(self.calls, [])

    def test_legacy_resource_records_neither_block_nor_debit(self):
        self.budget()
        task = self.command(request='legacy-transfer-case')
        with self.store.connect() as db:
            db.execute('INSERT INTO resources VALUES (?,?,?,?,?)', ('tkc-a', '元', 0, 7, '历史余额'))
            proposal = {'summary': '送出调查材料。', 'visibility': 'private', 'participants': ['tkc-a', 'tkc-npc'],
                        'relatedActorIds': [], 'expectedRevision': self.store.world_revision(db),
                        'mutations': [{'type': 'resource_transfer', 'fromActorId': 'tkc-a', 'toActorId': 'tkc-npc',
                                       'resource': '元', 'amount': 1000, 'expectedFromRevision': 0, 'expectedToRevision': 0}],
                        'requiresAdmin': False}
            db.execute("UPDATE tasks SET phase='execute',state='running',lease='legacy-narrative',proposal=?,publish_news=0 WHERE id=?", (packed(proposal), task['id']))
        self.store.execute(task['id'], 'legacy-narrative')
        with self.store.connect() as db:
            rows = [dict(row) for row in db.execute('SELECT * FROM resources')]
        self.assertEqual([(row['actor_id'], row['balance'], row['revision']) for row in rows], [('tkc-a', 0, 7)])
        self.assertEqual(self.task(task['id'])['state'], 'completed')
        self.assertEqual(self.store.player(self.a)['resources'], [])

    def test_resource_registration_disabled_and_live_context_has_no_wallet(self):
        with self.assertRaises(AccountError) as error:
            self.store.register_resource(self.owner, {'actorId': 'tkc-a', 'resource': '元', 'balance': 2,
                                                     'reason': '开局', 'requestId': 'obsolete-resource'})
        self.assertEqual(error.exception.status, 410)
        task = self.command()
        context, _ = self.store.context(self.task(task['id']), 'director')
        self.assertNotIn('resources', context['actor'])
        self.assertNotIn('resourceLedger', context)

    def test_legacy_resource_condition_wakes_once_without_numerical_gate(self):
        condition = {'kind': 'resource_at_least', 'actorId': 'tkc-npc', 'resource': '经费', 'amount': 1000000}
        with self.store.connect() as db:
            self.assertTrue(self.store._condition_matches(db, 'tkc-npc', condition))
            task = self.store._new_task(db, 'tkc-npc', '等待旧事项', 'reaction')
            mutation = {'type': 'project', 'op': 'create', 'actorId': 'tkc-npc', 'title': '核查旧档案',
                        'goal': '到档案馆查阅', 'stage': '等待', 'dependencies': [], 'nextCheckTick': None,
                        'conditions': [condition], 'authority': '已知档案访问权'}
            self.store.execute_progression_mutation(db, task, mutation)
            for _ in range(3):
                self.store._scan_progression(db)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM game_wakeups').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT state FROM game_projects').fetchone()[0], 'active')

    def test_rejected_communication_is_bounded_until_actual_control_changes(self):
        self.budget()
        source = self.command(request='rejected-communication-source')
        with self.store.connect() as db:
            db.execute("UPDATE tasks SET state='completed',phase='done' WHERE id=?", (source['id'],))
            identity = self.store._communicate(db, 'tkc-a', 'tkc-npc', '请办理此项事务。', source['id'], 'rejected-communication')
        attempted = []
        def cannot_handle(task):
            attempted.append(task['id'])
            raise NeedsDecision('此人物无权办理。')
        self.service._step = cannot_handle
        for _ in range(6):
            self.service.run_once()
        self.assertEqual(len(attempted), 1)
        with self.store.connect() as db:
            communication = db.execute('SELECT * FROM communications WHERE id=?', (identity,)).fetchone()
            delivery = db.execute('SELECT * FROM tasks WHERE id=?', (communication['delivery_task_id'],)).fetchone()
            self.assertEqual((communication['state'], delivery['state'], delivery['generation']), ('failed', 'rejected', 0))
        # A real new controller gets a fresh delivery with its own authority.
        self.store.join(self.owner, {'characterId': 'tkc-npc', 'requestId': 'rejected-communication-controller'})
        self.service._step = self.service.__class__._step.__get__(self.service)
        self.drain()
        with self.store.connect() as db:
            communication = db.execute('SELECT * FROM communications WHERE id=?', (identity,)).fetchone()
            delivery = db.execute('SELECT * FROM tasks WHERE id=?', (communication['delivery_task_id'],)).fetchone()
            self.assertNotEqual(delivery['id'], attempted[0])
            self.assertEqual((communication['state'], delivery['kind'], delivery['state']), ('delivered', 'incoming', 'completed'))
            self.assertEqual(delivery['user_id'], self.owner['id'])


if __name__ == '__main__':
    unittest.main()
