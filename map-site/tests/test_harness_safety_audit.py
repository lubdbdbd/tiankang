"""Independent regressions for cross-role declassification and read snapshots."""
from pathlib import Path
import sys
import time
import unittest

SITE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SITE))
from auth import AccountError
from game import packed
import test_game as fixtures


class HarnessSafetyAuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.GameTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        fixtures.GameTests.tearDownClass.__func__(cls)

    setUp = fixtures.GameTests.setUp
    tearDown = fixtures.GameTests.tearDown
    model = fixtures.GameTests.model
    budget = fixtures.GameTests.budget

    def event(self, db, identity, summary, visibility='public', participants=None):
        source = self.store._new_task(db, 'tkc-a', summary, 'reaction')
        db.execute('''INSERT INTO events(id,task_id,actor_id,summary,visibility,participants,related,mutations,world_revision,created_at)
            VALUES (?,?,?,?,?,?,'[]','[]',?,?)''', (identity, source['id'], 'tkc-a', summary, visibility, packed(participants or ['tkc-a']), self.store.world_revision(db), int(time.time() * 1000)))
        return db.execute('SELECT * FROM events WHERE id=?', (identity,)).fetchone()

    def test_director_followup_cannot_declassify_reason_from_a_different_private_source(self):
        secret = '私密审计令牌-不可给记者'
        with self.store.connect() as db:
            self.event(db, 'audit-private', secret, 'private')
            public_one = self.event(db, 'audit-public-one', '公开事实：档案室今日开放。')
            public_two = self.event(db, 'audit-public-two', '公开事实：需携带采访证。')
            self.store._schedule_director_review(db, public_two)
            row = db.execute("SELECT * FROM tasks WHERE kind='director_planning'").fetchone()
            db.execute("UPDATE tasks SET state='running',lease='audit-planning' WHERE id=?", (row['id'],))
            task = db.execute('SELECT * FROM tasks WHERE id=?', (row['id'],)).fetchone()
        self.store.complete_director_planning(task, {
            'agenda': [], 'followups': [{'actorId': 'tkc-npc', 'reason': '根据导演看到的' + secret + '，去找负责人。',
                                        'sourceEventIds': [public_one['id'], public_two['id']]}], 'nextReviewTick': None})
        with self.store.connect() as db:
            actor_task = db.execute("SELECT * FROM tasks WHERE actor_id='tkc-npc' AND trigger_key LIKE 'progression:%'").fetchone()
            self.assertNotIn(secret, actor_task['text'])
            self.assertIn('档案室今日开放', actor_task['text'])
            self.assertIn('需携带采访证', actor_task['text'])
            context, history = self.store.context(actor_task, 'npc')
            self.assertNotIn(secret, packed({'context': context, 'history': history}))

    def test_archive_snapshot_stays_identical_when_world_changes_after_context_returned(self):
        self.budget()
        original = self.store.context
        observed = {}

        def context_then_concurrent_commit(task, role):
            value = original(task, role)
            with self.store.connect() as db:
                db.execute("UPDATE actors SET status='事后新状态',revision=revision+1 WHERE id='tkc-npc'")
                db.execute("UPDATE metadata SET value=CAST(value AS INTEGER)+1 WHERE key='world_revision'")
            return value

        def provider(role, actor, task, context, history):
            observed.update(context)
            return fixtures.GameTests.model(self, role, actor, task, context, history)

        self.store.context = context_then_concurrent_commit
        self.service.run_agent = provider
        with self.store.connect() as db:
            row = self.store._new_task(db, 'tkc-npc', '查询本人状态。', 'reaction')
            db.execute("UPDATE tasks SET state='running',lease='audit-model' WHERE id=?", (row['id'],))
            task = db.execute('SELECT * FROM tasks WHERE id=?', (row['id'],)).fetchone()
        self.service._model(task, 'npc')
        self.assertEqual(observed['worldRevision'], observed['readArchive']['preflight']['worldRevision'])
        own = next(item for item in observed['readArchive']['characters'] if item['id'] == 'tkc-npc')
        self.assertEqual(own['status'], observed['actor']['status'])
        self.assertNotEqual(own['status'], '事后新状态')

    def test_archive_failure_before_provider_releases_entire_reservation(self):
        self.budget()
        called = []

        def broken_archive(*args, **kwargs):
            raise AccountError('读取归档暂不可用。')

        self.store.build_role_archive = broken_archive
        self.service.run_agent = lambda *args: called.append(args)
        with self.store.connect() as db:
            row = self.store._new_task(db, 'tkc-npc', '查阅本人可见材料。', 'reaction')
            db.execute("UPDATE tasks SET state='running',lease='archive-unavailable' WHERE id=?", (row['id'],))
            task = db.execute('SELECT * FROM tasks WHERE id=?', (row['id'],)).fetchone()
        with self.assertRaises(AccountError):
            self.service._model(task, 'npc')
        self.assertEqual(called, [])
        with self.store.connect() as db:
            call = db.execute('SELECT * FROM model_calls WHERE task_id=?', (task['id'],)).fetchone()
            self.assertEqual(call['state'], 'failed')
            self.assertEqual(call['cost'], 0)

    def test_actor_fact_change_blocks_time_until_rechecked_but_legacy_balance_change_does_not(self):
        with self.store.connect() as db:
            db.execute('INSERT INTO resources VALUES (?,?,?,?,?)', ('tkc-npc', '调查费', 1000000, 0, 'before-review'))
            row = self.store._new_task(db, 'tkc-npc', '依据已知条件查阅一小时卷宗。', 'reaction')
            actor_revision = db.execute("SELECT revision FROM actors WHERE id='tkc-npc'").fetchone()[0]
            dependencies = {'actors': {'tkc-npc': actor_revision}, 'resources': [{'actorId': 'tkc-npc', 'resource': '调查费', 'revision': 0}]}
            db.execute("UPDATE tasks SET phase='execute',reviewed_revision=0,available_tick=3600000,available_at=0,dependencies=? WHERE id=?", (packed(dependencies), row['id']))
            db.execute("UPDATE resources SET revision=1,balance=0 WHERE actor_id='tkc-npc' AND resource='调查费'")
            db.execute("UPDATE actors SET status='档案室临时关闭',revision=revision+1 WHERE id='tkc-npc'")
            before = self.store._progression_clock(db)['tick']
            self.assertFalse(self.store.advance_progression_to(db, 3600000, row['id']))
            self.assertEqual(self.store._progression_clock(db)['tick'], before)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM game_clock_advances').fetchone()[0], 0)
            dependencies['actors']['tkc-npc'] = actor_revision + 1
            db.execute('UPDATE tasks SET dependencies=? WHERE id=?', (packed(dependencies), row['id']))
            self.assertTrue(self.store.advance_progression_to(db, 3600000, row['id']))
            self.assertEqual(self.store._progression_clock(db)['tick'], 3600000)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM game_clock_advances').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM events').fetchone()[0], 0)

    def test_scheduler_rechecks_stale_future_action_before_any_time_or_world_commit(self):
        with self.store.connect() as db:
            db.execute('INSERT INTO resources VALUES (?,?,?,?,?)', ('tkc-npc', '调查费', 1000000, 0, 'reviewed'))
            actor_revision = db.execute("SELECT revision FROM actors WHERE id='tkc-npc'").fetchone()[0]
            proposal = {'summary': '核对卷宗', 'visibility': 'private', 'participants': ['tkc-npc'], 'relatedActorIds': [],
                        'expectedRevision': self.store.world_revision(db), 'requiresAdmin': False,
                        'mutations': [{'type': 'status', 'actorId': 'tkc-npc', 'status': '查阅完成', 'expectedRevision': actor_revision}]}
            row = self.store._new_task(db, 'tkc-npc', '查阅卷宗', 'reaction')
            dependency = {'actors': {'tkc-npc': actor_revision}, 'resources': [{'actorId': 'tkc-npc', 'resource': '调查费', 'revision': 0}]}
            db.execute("UPDATE tasks SET phase='execute',proposal=?,reviewed_revision=?,dependencies=?,available_tick=3600000,available_at=0 WHERE id=?",
                       (packed(proposal), self.store.world_revision(db), packed(dependency), row['id']))
            db.execute("UPDATE resources SET revision=1,balance=0 WHERE actor_id='tkc-npc' AND resource='调查费'")
            db.execute("UPDATE actors SET status='卷宗已转移至外地',revision=revision+1 WHERE id='tkc-npc'")
        self.assertIsNone(self.service._claim())
        with self.store.connect() as db:
            self.assertLess(self.store._progression_clock(db)['tick'], 60000)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM events').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM game_clock_advances').fetchone()[0], 0)
            updated = db.execute('SELECT * FROM tasks WHERE id=?', (row['id'],)).fetchone()
            self.assertEqual(updated['state'], 'queued')
            self.assertEqual(updated['phase'], 'action_review')
            self.assertEqual(updated['available_tick'], 0)
        self.assertEqual(self.calls, [])

    def test_scheduler_preflight_has_no_world_effect_and_execution_commits_once_without_numeric_debits(self):
        with self.store.connect() as db:
            db.execute('INSERT INTO resources VALUES (?,?,?,?,?)', ('tkc-npc', '调查费', 10000000, 0, 'reviewed'))
            actor_revision = db.execute("SELECT revision FROM actors WHERE id='tkc-npc'").fetchone()[0]
            actor_status = db.execute("SELECT status FROM actors WHERE id='tkc-npc'").fetchone()[0]
            revision = self.store.world_revision(db)
            proposal = {'summary': '依据已知条件查阅卷宗', 'visibility': 'private', 'participants': ['tkc-npc'], 'relatedActorIds': [],
                        'expectedRevision': revision, 'requiresAdmin': False, 'mutations': [],
                        'intent': {'goal': '核对已获准卷宗', 'method': '使用已有查阅条件核对', 'targetIds': [], 'constraints': []}}
            resolution = {'outcome': 'success', 'summary': '核对卷宗完成', 'durationMinutes': 60,
                          'costs': [{'actorId': 'tkc-npc', 'resource': '调查费', 'amount': 1.25, 'expectedRevision': 0}],
                          'basisEventIds': [], 'mutations': [{'type': 'status', 'actorId': 'tkc-npc', 'status': '查阅完成', 'expectedRevision': actor_revision}]}
            row = self.store._new_task(db, 'tkc-npc', '查阅卷宗', 'reaction')
            dependency = {'actors': {'tkc-npc': actor_revision}, 'resources': [{'actorId': 'tkc-npc', 'resource': '调查费', 'revision': 0}]}
            db.execute("UPDATE tasks SET phase='execute',proposal=?,resolution=?,reviewed_revision=?,dependencies=?,available_tick=3600000,available_at=0 WHERE id=?",
                       (packed(proposal), packed(resolution), revision, packed(dependency), row['id']))
        claimed = self.service._claim()
        self.assertIsNotNone(claimed)
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT balance FROM resources WHERE actor_id='tkc-npc'").fetchone()[0], 10000000)
            self.assertEqual(tuple(db.execute("SELECT status,revision FROM actors WHERE id='tkc-npc'").fetchone()), (actor_status, actor_revision))
            self.assertEqual(db.execute('SELECT COUNT(*) FROM events').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM game_clock_advances').fetchone()[0], 1)
        self.store.execute(claimed['id'], claimed['lease'])
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT balance FROM resources WHERE actor_id='tkc-npc'").fetchone()[0], 10000000)
            self.assertEqual(tuple(db.execute("SELECT status,revision FROM actors WHERE id='tkc-npc'").fetchone()), ('查阅完成', actor_revision + 1))
            self.assertEqual(db.execute('SELECT COUNT(*) FROM events').fetchone()[0], 1)
            db.execute("UPDATE tasks SET state='running',phase='execute',lease='audit-replay' WHERE id=?", (claimed['id'],))
        self.store.execute(claimed['id'], 'audit-replay')
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT balance FROM resources WHERE actor_id='tkc-npc'").fetchone()[0], 10000000)
            self.assertEqual(tuple(db.execute("SELECT status,revision FROM actors WHERE id='tkc-npc'").fetchone()), ('查阅完成', actor_revision + 1))
            self.assertEqual(db.execute('SELECT COUNT(*) FROM events').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM game_clock_advances').fetchone()[0], 1)
        self.assertEqual(self.calls, [])


if __name__ == '__main__':
    unittest.main()
