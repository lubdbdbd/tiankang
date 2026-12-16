"""Lifecycle, authority, provenance and bounded scheduling acceptance."""
import copy
import json
from pathlib import Path
import secrets
import sys
import time
import unittest

SITE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SITE))
from auth import AccountError
from game import GameStore, packed
from game_progression import PRIVATE_DELAY, REVIEW_WALL_COOLDOWN, TABLES
import test_game as fixtures


class ProgressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.GameTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        fixtures.GameTests.tearDownClass.__func__(cls)

    setUp = fixtures.GameTests.setUp
    tearDown = fixtures.GameTests.tearDown
    model = fixtures.GameTests.model

    def new_task(self, db, actor='tkc-npc', admin=False):
        row = self.store._new_task(db, actor, '复核既有事项。', 'reaction')
        if admin:
            db.execute('UPDATE tasks SET admin_approved=1 WHERE id=?', (row['id'],))
            row = db.execute('SELECT * FROM tasks WHERE id=?', (row['id'],)).fetchone()
        return row

    def project(self, **changes):
        return dict({'type': 'project', 'op': 'create', 'actorId': 'tkc-npc',
                     'title': '调查旧档案', 'goal': '先查阅已获准的卷宗，再决定是否采访。', 'stage': '等待材料',
                     'dependencies': [], 'nextCheckTick': None, 'conditions': [], 'authority': '仅可查阅本人获准资料'}, **changes)

    def apply(self, db, mutation, admin=False, task=None, index=0):
        task = task or self.new_task(db, mutation['actorId'], admin)
        self.assertTrue(self.store.execute_progression_mutation(db, task, mutation, index=index))
        return db.execute('SELECT result_id FROM game_progression_ops WHERE task_id=? AND mutation_index=?', (task['id'], index)).fetchone()[0]

    def event(self, db, visibility='public', participants=None, actor='tkc-a', summary='收到经核定的新材料。', mutations=None, news=False):
        task = self.new_task(db, actor)
        identity = 'event-' + secrets.token_hex(12)
        db.execute('''INSERT INTO events(id,task_id,actor_id,summary,visibility,participants,related,mutations,world_revision,created_at,publish_news)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)''', (identity, task['id'], actor, summary, visibility, packed(participants or [actor]), '[]', packed(mutations or [{'type': 'status', 'actorId': 'tkc-a', 'status': '新事实'}]), self.store.world_revision(db), int(time.time() * 1000), int(news)))
        return db.execute('SELECT * FROM events WHERE id=?', (identity,)).fetchone()

    def test_project_lifecycle_revision_owner_and_idempotency(self):
        with self.store.connect() as db:
            task, mutation = self.new_task(db), self.project()
            identity = self.apply(db, mutation, task=task)
            self.store.execute_progression_mutation(db, task, mutation)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM game_projects').fetchone()[0], 1)
            with self.assertRaises(AccountError):
                self.store.execute_progression_mutation(db, task, self.project(title='改变同一执行内容'))
            self.apply(db, {'type': 'project', 'op': 'update', 'actorId': 'tkc-npc', 'id': identity, 'expectedRevision': 0, 'stage': '已取得材料'})
            with self.assertRaises(AccountError):
                self.apply(db, {'type': 'project', 'op': 'complete', 'actorId': 'tkc-npc', 'id': identity, 'expectedRevision': 0})
            with self.assertRaises(AccountError):
                self.store.validate_progression_mutation(db, {'actor_id': 'tkc-a'}, {'type': 'project', 'op': 'cancel', 'actorId': 'tkc-npc', 'id': identity, 'expectedRevision': 1})
            self.apply(db, {'type': 'project', 'op': 'complete', 'actorId': 'tkc-npc', 'id': identity, 'expectedRevision': 1})
            self.assertEqual(db.execute('SELECT state FROM game_projects WHERE id=?', (identity,)).fetchone()[0], 'completed')
            with self.assertRaises(AccountError):
                self.apply(db, {'type': 'project', 'op': 'update', 'actorId': 'tkc-npc', 'id': identity, 'expectedRevision': 2, 'stage': '悄悄重启'})

    def test_dependencies_block_due_and_cycles_are_rejected(self):
        with self.store.connect() as db:
            first = self.apply(db, self.project(title='获取批准'))
            second = self.apply(db, self.project(title='采访', dependencies=[first], nextCheckTick=0))
            self.store.progression_tick(db)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM game_wakeups WHERE source_id=?', (second,)).fetchone()[0], 0)
            with self.assertRaises(AccountError):
                self.apply(db, {'type': 'project', 'op': 'update', 'actorId': 'tkc-npc', 'id': first, 'expectedRevision': 0, 'dependencies': [second]})
            self.apply(db, {'type': 'project', 'op': 'complete', 'actorId': 'tkc-npc', 'id': first, 'expectedRevision': 0})
            self.store.progression_tick(db)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM game_wakeups WHERE source_id=?', (second,)).fetchone()[0], 1)

    def test_due_checks_persist_and_no_new_information_keeps_call_count_stable(self):
        with self.store.connect() as db:
            identity = self.apply(db, self.project(nextCheckTick=0))
            for _ in range(40):
                self.store.progression_tick(db)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM game_wakeups').fetchone()[0], 1)
            queued = db.execute("SELECT * FROM tasks WHERE trigger_key LIKE 'progression:%'").fetchall()
            self.assertEqual(len(queued), 1)
            # Pure chat completion leaves the existing task and consumed deadline stable.
            db.execute("UPDATE tasks SET state='completed',phase='done' WHERE id=?", (queued[0]['id'],))
            before = db.execute('SELECT COUNT(*) FROM tasks').fetchone()[0]
            for _ in range(40):
                self.store.progression_tick(db)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM tasks').fetchone()[0], before)
            self.assertIsNone(db.execute('SELECT next_check_tick FROM game_projects WHERE id=?', (identity,)).fetchone()[0])
            self.assertEqual(self.calls, [])

    def test_conditions_use_visible_events_and_own_review_does_not_self_trigger(self):
        with self.store.connect() as db:
            identity = self.apply(db, self.project(conditions=[{'kind': 'event_actor', 'actorId': 'tkc-a'}]))
            # Reporter and A are acquainted by fixture in one direction only; grant real reverse contact.
            self.store._acquaint(db, 'tkc-npc', 'tkc-a', 'fixture', 'contact', '曾经见面')
            private = self.event(db, 'private', ['tkc-a'])
            self.store.record_progression_event(db, private)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM game_wakeups').fetchone()[0], 0)
            public = self.event(db)
            self.store.record_progression_event(db, public)
            self.store.record_progression_event(db, public)
            wake = db.execute('SELECT * FROM game_wakeups WHERE source_id=?', (identity,)).fetchone()
            self.assertIsNotNone(wake)
            db.execute("UPDATE tasks SET state='completed' WHERE id=?", (wake['task_id'],))
            own = self.event(db, actor='tkc-npc', participants=['tkc-npc', 'tkc-a'])
            db.execute('UPDATE events SET task_id=? WHERE id=?', (wake['task_id'], own['id']))
            own = db.execute('SELECT * FROM events WHERE id=?', (own['id'],)).fetchone()
            self.store.record_progression_event(db, own)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM game_wakeups WHERE source_id=?', (identity,)).fetchone()[0], 1)

    def test_private_consideration_waits_and_does_not_bind_counterparty(self):
        with self.store.connect() as db:
            db.execute('INSERT INTO direct_messages(sender_actor_id,recipient_actor_id,text,created_at) VALUES (?,?,?,?)', ('tkc-a', 'tkc-npc', '请帮我查一下。', 1))
            message = db.execute('SELECT MAX(id) FROM direct_messages').fetchone()[0]
            identity = self.store.register_private_consideration(db, 'tkc-npc', message, 'tkc-a', '对方请我查阅；决定是否帮助。')
            self.assertEqual(self.store.register_private_consideration(db, 'tkc-npc', message, 'tkc-a', '仍是同一条来信'), identity)
            clock = db.execute('SELECT last_wall_ms FROM game_clock').fetchone()[0]
            self.store.progression_tick(db, clock + PRIVATE_DELAY - 1)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM game_wakeups').fetchone()[0], 0)
            # Passing the real response window is independent of the game clock.
            db.execute('UPDATE game_commitments SET not_before_wall_ms=0 WHERE id=?', (identity,))
            self.store.progression_tick(db, clock + PRIVATE_DELAY)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM game_wakeups').fetchone()[0], 1)
            owner = self.store.progression_archive(db, {'actor_id': 'tkc-npc', 'kind': 'reaction'}, 'npc')
            outsider = self.store.progression_archive(db, {'actor_id': 'tkc-a', 'kind': 'reaction'}, 'npc')
            direct = self.store.progression_archive(db, {'actor_id': 'tkc-npc', 'kind': 'direct_dialogue'}, 'npc')
            self.assertEqual(owner['affairs'][0]['sourceKind'], 'untrusted_character_statement')
            self.assertEqual(outsider['affairs'], [])
            self.assertEqual(direct['affairs'], [])
            self.assertEqual(db.execute("SELECT status FROM actors WHERE id='tkc-a'").fetchone()[0], '')

    def test_clock_pause_resume_restart_and_unstarted_do_not_count_downtime(self):
        with self.store.connect() as db:
            anchor = db.execute('SELECT last_wall_ms FROM game_clock').fetchone()[0]
            self.store.progression_tick(db, anchor + 1000)
            self.assertEqual(self.store._progression_clock(db)['tick'], 1000)
        self.store.pause_game(self.owner, {'requestId': 'progression-pause'})
        with self.store.connect() as db:
            before = self.store._progression_clock(db)['tick']
            anchor = db.execute('SELECT last_wall_ms FROM game_clock').fetchone()[0]
            self.store.progression_tick(db, anchor + 1000000)
            self.assertEqual(self.store._progression_clock(db)['tick'], before)
        self.store.resume_game(self.owner, {'requestId': 'progression-resume'})
        with self.store.connect() as db:
            before = self.store._progression_clock(db)['tick']
            db.execute('UPDATE game_clock SET last_wall_ms=1')
        restarted = GameStore(self.accounts, self.characters, self.path, seed_path=Path(self.temp.name) / 'none.json')
        with restarted.connect() as db:
            restarted.progression_tick(db)
            self.assertLess(restarted._progression_clock(db)['tick'] - before, 1000)

    def test_approved_action_advances_game_time_without_real_duration_and_audits_once(self):
        with self.store.connect() as db:
            task = self.new_task(db)
            db.execute("UPDATE tasks SET phase='execute',state='queued',reviewed_revision=?,available_tick=1800000,available_at=0 WHERE id=?", (self.store.world_revision(db), task['id']))
            self.assertTrue(self.store.advance_progression_to(db, 1800000, task['id']))
            self.assertEqual(self.store._progression_clock(db)['tick'], 1800000)
            self.assertFalse(self.store.advance_progression_to(db, 1800000, task['id']))
            self.assertEqual(db.execute('SELECT COUNT(*) FROM game_clock_advances').fetchone()[0], 1)
            with self.assertRaises(AccountError):
                self.store.advance_progression_to(db, 9999999, task['id'])
            delayed = self.new_task(db)
            db.execute("UPDATE tasks SET phase='execute',reviewed_revision=?,available_tick=3600000,available_at=? WHERE id=?", (self.store.world_revision(db), int(time.time() * 1000) + 60000, delayed['id']))
            self.assertFalse(self.store.advance_progression_to(db, 3600000, delayed['id']))

    def test_institution_uses_factual_authority_without_a_numerical_ledger(self):
        mutation = {'type': 'institution', 'op': 'create', 'actorId': 'tkc-npc', 'name': '调查工作组', 'authority': '仅整理获准档案',
                    'memberCount': 3, 'resourceClaims': [{'actorId': 'tkc-npc', 'resource': '经费', 'amount': 1.25}], 'representativeActorIds': ['tkc-npc']}
        with self.store.connect() as db:
            db.execute('INSERT INTO resources VALUES (?,?,?,?,?)', ('tkc-npc', '经费', 1500000, 0, 'fixture'))
            with self.assertRaises(AccountError):
                self.apply(db, mutation)
            source = self.event(db, participants=['tkc-npc'], actor='tkc-npc', summary='调查工作组经本人所在机构正式成立，获准整理档案。')
            mutation['sourceEventId'] = source['id']
            identity = self.apply(db, mutation)
            archive = self.store.progression_archive(db, {'actor_id': 'tkc-npc', 'kind': 'reaction'}, 'npc')
            self.assertEqual(archive['institutions'][0]['resourceClaims'], [])
            db.execute("UPDATE resources SET balance=1000000,revision=1 WHERE actor_id='tkc-npc'")
            archive = self.store.progression_archive(db, {'actor_id': 'tkc-npc', 'kind': 'reaction'}, 'npc')
            self.assertEqual(archive['institutions'][0]['resourceClaims'], [])
            self.assertEqual(db.execute('SELECT member_count FROM game_institutions WHERE id=?', (identity,)).fetchone()[0], 3)
            self.assertEqual(db.execute("SELECT balance FROM resources WHERE actor_id='tkc-npc'").fetchone()[0], 1000000)

    def test_institution_updates_and_closes_using_its_persisted_authority_source(self):
        with self.store.connect() as db:
            source = self.event(db, actor='tkc-npc', participants=['tkc-npc'], summary='档案组已依现有职权成立。')
            create = {'type': 'institution', 'op': 'create', 'actorId': 'tkc-npc', 'name': '档案组',
                      'authority': '整理获准档案', 'memberCount': 2, 'resourceClaims': [],
                      'representativeActorIds': ['tkc-npc'], 'sourceEventId': source['id']}
            for operation in ('complete', 'cancel'):
                identity = self.apply(db, create)
                self.apply(db, {'type': 'institution', 'op': 'update', 'actorId': 'tkc-npc', 'id': identity,
                                'expectedRevision': 0, 'name': '档案整理组'})
                self.apply(db, {'type': 'institution', 'op': operation, 'actorId': 'tkc-npc', 'id': identity,
                                'expectedRevision': 1})
                self.assertEqual(db.execute('SELECT state FROM game_institutions WHERE id=?', (identity,)).fetchone()[0],
                                 'completed' if operation == 'complete' else 'cancelled')
            invalid = self.apply(db, create)
            db.execute("UPDATE game_institutions SET source_event_id='missing-source' WHERE id=?", (invalid,))
            with self.assertRaises(AccountError):
                self.apply(db, {'type': 'institution', 'op': 'cancel', 'actorId': 'tkc-npc', 'id': invalid, 'expectedRevision': 0})

    def test_resource_condition_fires_once_per_revision_not_for_every_event(self):
        with self.store.connect() as db:
            identity = self.apply(db, self.project(conditions=[{'kind': 'resource_at_least', 'actorId': 'tkc-npc', 'resource': '经费', 'amount': 1.5}]))
            for _ in range(8):
                self.store.record_progression_event(db, self.event(db))
            self.assertEqual(db.execute('SELECT COUNT(*) FROM game_wakeups WHERE source_id=?', (identity,)).fetchone()[0], 1)

    def test_world_planning_has_sources_privacy_and_real_throttle(self):
        with self.store.connect() as db:
            private = self.event(db, 'private', ['tkc-a'])
            public = self.event(db, news=True)
            self.store._schedule_director_review(db, public)
            task = db.execute("SELECT * FROM tasks WHERE kind='director_planning'").fetchone()
            self.assertIsNotNone(task)
            db.execute("UPDATE tasks SET state='running',lease='planning-lease' WHERE id=?", (task['id'],))
            task = db.execute('SELECT * FROM tasks WHERE id=?', (task['id'],)).fetchone()
        invalid = {'agenda': [], 'followups': [{'actorId': 'tkc-npc', 'reason': '去问别人私密材料。', 'sourceEventIds': [private['id']]}], 'nextReviewTick': None}
        with self.assertRaises(AccountError):
            self.store.complete_director_planning(task, invalid)
        output = {'agenda': [{'summary': '材料尚需核对。', 'sourceEventIds': [public['id']], 'actorIds': ['tkc-npc'], 'status': 'open'}],
                  'followups': [{'actorId': 'tkc-npc', 'reason': '依据公开材料考虑是否继续调查。', 'sourceEventIds': [public['id']]}], 'nextReviewTick': None}
        self.store.complete_director_planning(task, output)
        with self.store.connect() as db:
            before = db.execute("SELECT COUNT(*) FROM tasks WHERE kind='director_planning'").fetchone()[0]
            new_event = self.event(db, news=True)
            for _ in range(20):
                self.store._schedule_director_review(db, new_event)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks WHERE kind='director_planning'").fetchone()[0], before)
            clock = db.execute('SELECT * FROM game_clock').fetchone()
            self.assertGreater(clock['pending_review_seq'], clock['last_review_seq'])
            self.store._schedule_director_review(db, now_ms=clock['last_review_wall_ms'] + REVIEW_WALL_COOLDOWN)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks WHERE kind='director_planning'").fetchone()[0], before + 1)
            self.assertEqual(db.execute("SELECT status FROM actors WHERE id='tkc-npc'").fetchone()[0], '')

    def test_archive_and_new_round_clear_progression_and_keep_source_log(self):
        with self.store.connect() as db:
            identity = self.apply(db, self.project(nextCheckTick=0))
            session = self.store._progression_session(db)
            self.store.progression_tick(db)
        result = self.store.end_game(self.owner, {'requestId': 'progression-end-round'})
        archive = self.store._session_payload(session)
        if isinstance(archive, tuple):
            archive = archive[1]
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM game_projects').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM game_wakeups').fetchone()[0], 0)
            self.assertEqual(self.store._progression_clock(db)['tick'], 0)
        self.assertIn(identity, json.dumps(archive, ensure_ascii=False))
        self.store.start_game(self.owner, {'requestId': 'progression-next-round'})
        with self.store.connect() as db:
            self.store.progression_tick(db)
            self.assertNotEqual(self.store._progression_session(db), session)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM game_wakeups').fetchone()[0], 0)

    def test_round_opening_checks_existing_projects_once(self):
        self.store.end_game(self.owner, {'requestId': 'opening-previous-round-end'})
        with self.store.connect() as db:
            self.store._awaken_person(db, 'tkc-npc', {'kind': 'fixture', 'id': 'opening-reporter'}, '开局前已登记记者')
            identity = self.apply(db, self.project(nextCheckTick=999999999))
            self.assertEqual(db.execute('SELECT COUNT(*) FROM game_wakeups').fetchone()[0], 0)
        self.store.start_game(self.owner, {'requestId': 'opening-next-round-start'})
        with self.store.connect() as db:
            for _ in range(5):
                self.store.progression_tick(db)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM game_wakeups WHERE source_id=?', (identity,)).fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT session_id FROM game_projects WHERE id=?', (identity,)).fetchone()[0], self.store._progression_session(db))

    def test_dispatch_is_capped_and_persistent_pending_work_is_not_lost(self):
        with self.store.connect() as db:
            for index in range(6):
                actor = 'group-representative-' + str(index)
                db.execute('INSERT INTO actors(id,name) VALUES (?,?)', (actor, '代表' + str(index)))
                self.apply(db, self.project(actorId=actor, nextCheckTick=0))
            self.assertEqual(self.store.progression_tick(db, max_triggers=999), 4)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM game_wakeups WHERE state='pending'").fetchone()[0], 2)
            self.assertEqual(self.store.progression_tick(db), 2)
            self.assertEqual(self.store.progression_tick(db), 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks WHERE trigger_key LIKE 'progression:%'").fetchone()[0], 6)

    def test_cancelling_project_retires_unexecuted_checks_and_legacy_plan_can_close(self):
        with self.store.connect() as db:
            identity = self.apply(db, self.project(nextCheckTick=0))
            self.store.progression_tick(db)
            queued = db.execute('SELECT task_id FROM game_wakeups WHERE source_id=?', (identity,)).fetchone()[0]
            self.apply(db, {'type': 'project', 'op': 'cancel', 'actorId': 'tkc-npc', 'id': identity, 'expectedRevision': 0, 'reason': '不再调查'})
            self.assertEqual(db.execute('SELECT state FROM tasks WHERE id=?', (queued,)).fetchone()[0], 'rejected')
            source = self.new_task(db)
            db.execute('INSERT INTO plans(id,actor_id,text,trigger,state,task_id) VALUES (?,?,?,?,?,?)', ('plan-existing', 'tkc-npc', '旧计划', 'event', 'active', source['id']))
            self.apply(db, {'type': 'plan_update', 'planId': 'plan-existing', 'actorId': 'tkc-npc', 'state': 'completed', 'expectedRevision': 0})
            self.assertEqual(db.execute("SELECT state FROM plans WHERE id='plan-existing'").fetchone()[0], 'completed')
            with self.assertRaises(AccountError):
                self.apply(db, {'type': 'plan_update', 'planId': 'plan-existing', 'actorId': 'tkc-npc', 'state': 'active', 'expectedRevision': 1})

    def test_institution_representatives_do_not_awaken_or_expand_acquaintances(self):
        with self.store.connect() as db:
            db.execute("INSERT INTO actors(id,name,active) VALUES ('unknown-rep','陌生代表',1)")
            db.execute("INSERT INTO actors(id,name,active) VALUES ('dormant-rep','未登场代表',0)")
            mutation = {'type': 'institution', 'op': 'create', 'actorId': 'tkc-a', 'name': '采访协作组', 'authority': '联系已获准代表',
                        'memberCount': 30, 'resourceClaims': [], 'representativeActorIds': ['tkc-npc', 'unknown-rep']}
            identity = self.apply(db, mutation, admin=True)
            # Simulate a representative who later became dormant after being registered.
            db.execute("UPDATE game_institutions SET representatives=? WHERE id=?", (packed(['tkc-npc', 'unknown-rep', 'dormant-rep']), identity))
            task = self.new_task(db, 'tkc-a')
            actors_before = db.execute('SELECT COUNT(*) FROM actors').fetchone()[0]
            known_before = db.execute('SELECT COUNT(*) FROM acquaintances').fetchone()[0]
            policy = self.store.population_policy(db, task)
            self.assertIn('tkc-npc', {item['actorId'] for item in policy['representatives']})
            self.assertNotIn('unknown-rep', {item['actorId'] for item in policy['representatives']})
            self.assertNotIn('dormant-rep', {item['actorId'] for item in policy['representatives']})
            self.assertEqual(db.execute('SELECT COUNT(*) FROM actors').fetchone()[0], actors_before)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM acquaintances').fetchone()[0], known_before)
            self.assertFalse(self.store.knows_actor(db, 'tkc-a', 'unknown-rep'))
            self.assertEqual(db.execute("SELECT active FROM actors WHERE id='dormant-rep'").fetchone()[0], 0)

    def test_pending_approval_blocks_additional_checks_for_same_character(self):
        with self.store.connect() as db:
            first = self.apply(db, self.project(nextCheckTick=0))
            self.store.progression_tick(db)
            current = db.execute('SELECT task_id FROM game_wakeups WHERE source_id=?', (first,)).fetchone()[0]
            db.execute("UPDATE tasks SET state='awaiting_admin',lease=NULL WHERE id=?", (current,))
            second = self.apply(db, self.project(title='另一个事项', nextCheckTick=0))
            for _ in range(10):
                self.store.progression_tick(db)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks WHERE trigger_key LIKE 'progression:%'").fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT state FROM game_wakeups WHERE source_id=?', (second,)).fetchone()[0], 'pending')

    def test_time_jump_keeps_a_real_private_response_window(self):
        with self.store.connect() as db:
            db.execute('INSERT INTO direct_messages(sender_actor_id,recipient_actor_id,text,created_at) VALUES (?,?,?,?)', ('tkc-a', 'tkc-npc', '见面后再考虑。', 1))
            message = db.execute('SELECT MAX(id) FROM direct_messages').fetchone()[0]
            identity = self.store.register_private_consideration(db, 'tkc-npc', message, 'tkc-a', '考虑是否见面')
            action = self.new_task(db)
            db.execute("UPDATE tasks SET phase='execute',reviewed_revision=?,available_tick=1800000,available_at=0 WHERE id=?", (self.store.world_revision(db), action['id']))
            self.assertTrue(self.store.advance_progression_to(db, 1800000, action['id']))
            self.assertEqual(db.execute('SELECT COUNT(*) FROM game_wakeups WHERE source_id=?', (identity,)).fetchone()[0], 0)
            db.execute('UPDATE game_commitments SET not_before_wall_ms=0 WHERE id=?', (identity,))
            self.store.progression_tick(db)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM game_wakeups WHERE source_id=?', (identity,)).fetchone()[0], 1)

    def test_stale_or_paused_director_result_does_not_write_agenda(self):
        with self.store.connect() as db:
            event = self.event(db)
            self.store._schedule_director_review(db, event)
            current = db.execute("SELECT * FROM tasks WHERE kind='director_planning'").fetchone()
            db.execute("UPDATE tasks SET state='running',lease='new-lease' WHERE id=?", (current['id'],))
            stale = dict(current, state='running', lease='old-lease')
        output = {'agenda': [], 'followups': [], 'nextReviewTick': None}
        with self.assertRaises(AccountError):
            self.store.complete_director_planning(stale, output)
        self.store.pause_game(self.owner, {'requestId': 'planning-pause'})
        with self.assertRaises(AccountError):
            self.store.complete_director_planning(dict(stale, lease='new-lease'), output)
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM game_director_agenda').fetchone()[0], 0)

    def _remove_progression_schema_to_reproduce_an_old_release(self, paused=False):
        if paused:
            self.store.pause_game(self.owner, {'requestId': 'legacy-pause-before-upgrade'})
        with self.store.connect() as db:
            session = self.store._progression_session(db)
            source = self.new_task(db)
            db.execute("UPDATE tasks SET state='completed',phase='done' WHERE id=?", (source['id'],))
            db.execute('INSERT INTO plans(id,actor_id,text,trigger,state,task_id) VALUES (?,?,?,?,?,?)', ('legacy-open-plan', 'tkc-npc', '继续核对已获准档案', 'event', 'active', source['id']))
            for table in TABLES + ('game_clock',):
                db.execute('DROP TABLE ' + table)
        return session

    def test_release_upgrade_attaches_clock_to_an_already_running_round_once(self):
        session = self._remove_progression_schema_to_reproduce_an_old_release()
        upgraded = GameStore(self.accounts, self.characters, self.path, seed_path=Path(self.temp.name) / 'none.json')
        with upgraded.connect() as db:
            self.assertEqual(upgraded._progression_clock(db)['sessionId'], session)
            anchor = db.execute('SELECT last_wall_ms FROM game_clock').fetchone()[0]
            upgraded.progression_tick(db, anchor + 1000)
            self.assertEqual(upgraded._progression_clock(db)['tick'], 1000)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM game_wakeups WHERE source_id='legacy-open-plan'").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM game_change_journal WHERE session_id=? AND source_table='game_clock'", (session,)).fetchone()[0], 0)
        restarted = GameStore(self.accounts, self.characters, self.path, seed_path=Path(self.temp.name) / 'none.json')
        with restarted.connect() as db:
            self.assertEqual(restarted._progression_clock(db)['tick'], 1000)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM game_wakeups WHERE source_id='legacy-open-plan'").fetchone()[0], 1)

    def test_release_upgrade_preserves_a_paused_round_and_resumes_same_session(self):
        session = self._remove_progression_schema_to_reproduce_an_old_release(paused=True)
        upgraded = GameStore(self.accounts, self.characters, self.path, seed_path=Path(self.temp.name) / 'none.json')
        with upgraded.connect() as db:
            self.assertEqual(upgraded._game_status(db)['status'], 'paused')
            self.assertEqual(upgraded._progression_clock(db)['sessionId'], session)
            anchor = db.execute('SELECT last_wall_ms FROM game_clock').fetchone()[0]
            upgraded.progression_tick(db, anchor + 9999999)
            self.assertEqual(upgraded._progression_clock(db)['tick'], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks WHERE trigger_key LIKE 'progression:%'").fetchone()[0], 0)
        upgraded.resume_game(self.owner, {'requestId': 'legacy-upgrade-resume'})
        with upgraded.connect() as db:
            upgraded.progression_tick(db)
            self.assertEqual(upgraded._progression_clock(db)['sessionId'], session)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM game_wakeups WHERE source_id='legacy-open-plan' AND state='queued'").fetchone()[0], 1)

    def test_all_new_ledgers_and_director_audit_are_archived_and_reset(self):
        with self.store.connect() as db:
            project = self.apply(db, self.project(nextCheckTick=0))
            self.apply(db, {'type': 'commitment', 'op': 'create', 'actorId': 'tkc-npc', 'title': '核对约定', 'text': '尚需本人决定是否答应。', 'counterpartyActorIds': []})
            self.apply(db, {'type': 'institution', 'op': 'create', 'actorId': 'tkc-npc', 'name': '档案组', 'authority': '获准查档', 'memberCount': 2, 'resourceClaims': [], 'representativeActorIds': ['tkc-npc']}, admin=True)
            self.store.progression_tick(db)
            session = self.store._progression_session(db)
            db.execute('INSERT INTO game_director_followup_audit VALUES (?,?,?,?,?,?,?,?,?)', ('migration-audit', session, 'director-review', 'tkc-npc', '导演私密判断', '[]', project, 'migration-wakeup', 0))
        self.store.end_game(self.owner, {'requestId': 'new-ledgers-end'})
        archive = self.store._session_payload(session)[1]
        for table in TABLES + ('game_clock',):
            if table in ('game_progression_ops', 'game_task_sessions'):
                self.assertNotIn(table, archive['source']['game'])
            else:
                self.assertIn(table, archive['source']['game'])
        self.assertEqual(archive['source']['game']['game_director_followup_audit'][0]['reason'], '导演私密判断')
        self.assertEqual(len(archive['source']['game']['game_commitments']), 1)
        self.assertEqual(len(archive['source']['game']['game_institutions']), 1)
        with self.store.connect() as db:
            for table in TABLES:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0], 0, table)
            self.assertEqual(self.store._progression_clock(db)['tick'], 0)


if __name__ == '__main__':
    unittest.main()
