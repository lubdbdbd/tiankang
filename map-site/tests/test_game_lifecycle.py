"""The administrator opens the shared world exactly once; preparation stays usable."""
from concurrent.futures import ThreadPoolExecutor
import copy
import json
from pathlib import Path
import secrets
import sys
import tempfile
import unittest

SITE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SITE))
from admin import AdminStore
from auth import AccountError, AccountStore
from characters import CharacterStore
from game import GameNotStarted, GameService, GameStore, packed
from world import WorldStore


class GameLifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shared = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.shared.cleanup)
        cls.base = Path(cls.shared.name)
        cls.accounts = AccountStore(cls.base / 'accounts.sqlite3')
        cls.admin = cls.accounts.register({'username': '陆白', 'password': 'lifecycle-admin-password'}, 'admin')[0]
        cls.player = cls.accounts.register({'username': '开局玩家', 'password': 'lifecycle-player-password'}, 'player')[0]
        cls.catalogue = cls.base / 'characters.json'
        cls.catalogue.write_text(json.dumps({'schemaVersion': 1, 'characters': [
            {'id': 'tkc-a', 'name': '人物甲', 'hint': '原设定', 'group': '当代', 'placeIds': ['tk-001']},
            {'id': 'tkc-b', 'name': '人物乙', 'hint': '原设定乙', 'group': '当代', 'placeIds': ['tk-001']}]}), encoding='utf-8')
        data = cls.base / 'data'
        data.mkdir()
        cls.places = data / 'buildings.json'
        cls.places.write_text(json.dumps({'schemaVersion': 1, 'buildings': [
            {'id': 'tk-001', 'name': '甲地', 'text': '地点原文', 'status': 'visible'}]}), encoding='utf-8')
        (data / 'map.json').write_text(json.dumps({'schemaVersion': 1, 'width': 100, 'height': 100}), encoding='utf-8')
        cls.characters = CharacterStore(cls.accounts, cls.catalogue, cls.places)
        for identity in ('tkc-a', 'tkc-b'):
            profile = cls.characters.save(cls.admin, {'characterId': identity, 'text': '经过审定的人物档案', 'requestId': 'fixture-lifecycle-' + identity})
            cls.characters.admin_review_profile(cls.admin, profile['id'], {'revision': profile['revision'], 'approved': True,
                'reason': '定档', 'requestId': 'fixture-lifecycle-review-' + identity})

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'game.sqlite3'
        self.game = self.reopen()
        self.game.sync_profile_actors()
        with self.game.connect() as db:
            for identity in ('tkc-a', 'tkc-b'):
                self.game._awaken_person(db, identity, {'kind': 'fixture', 'id': 'lifecycle-existing-person'}, '开局门控测试的既有人物')
            self.game._acquaint(db, 'tkc-a', 'tkc-b', 'fixture', 'lifecycle-contact', '已核定的认识关系')
        self.calls = []
        self.service = GameService(self.game, self.model)
        self.addCleanup(self.service.stop)
        self.game.configure(self.admin, {'dailyBudgetCny': 200, 'maxCallCny': .5, 'requestId': 'fixture-lifecycle-budget'})

    def reopen(self):
        return GameStore(self.accounts, self.characters, self.path, seed_path=self.base / 'no-seed.json')

    def model(self, role, actor, task, context, history):
        self.calls.append((role, copy.deepcopy(task)))
        if role == 'admin':
            output = {'message': '已读取。', 'operations': []}
        elif role in ('secretary', 'npc'):
            output = {'kind': 'chat', 'message': '收到。', 'proposal': None}
            if role == 'secretary':
                output.update(contact=None, secretaryPrompt=None)
                if task.get('playerTaskVersion') == 1:
                    output['workItem'] = None
        else:
            raise AssertionError('Unexpected role: ' + role)
        return {'output': output, 'usage': {'inputTokens': 10, 'outputTokens': 10, 'costCny': .001}, 'model': 'fixture'}

    def start(self, request='fixture-game-start'):
        return self.game.start_game(self.admin, {'requestId': request})

    def task(self, kind='reaction', phase=None, running=False):
        with self.game.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self.game._new_task(db, 'tkc-b', '保留的普通任务', kind, self.player['id'] if kind in ('command', 'incoming', 'plan_check') else None)
            if phase or running:
                db.execute('UPDATE tasks SET phase=?,state=?,lease=?,lease_until=? WHERE id=?',
                           (phase or row['phase'], 'running' if running else 'queued', 'old-lease' if running else None,
                            9999999999 if running else None, row['id']))
            return db.execute('SELECT * FROM tasks WHERE id=?', (row['id'],)).fetchone()

    def counts(self):
        with self.game.connect() as db:
            return {table: db.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0]
                    for table in ('players', 'tasks', 'events', 'news', 'model_calls', 'communications')}

    def test_new_world_and_bootstrap_are_closed_without_exposing_admin_identity(self):
        status = self.game.game_status()
        self.assertFalse(status['started'])
        self.assertIsNone(status['startedAt'])
        self.assertEqual(status['status'], 'not_started')
        bootstrap = self.game.bootstrap(self.player)
        self.assertEqual(bootstrap['game'], self.game.game_status())
        self.assertNotIn('startedBy', packed(bootstrap))
        self.assertFalse(bootstrap['isAdmin'])
        self.assertEqual(self.calls, [])

    def test_start_requires_real_administrator_even_if_old_owner_pin_is_forged(self):
        users = [None, self.player, dict(self.player, username='陆白'), {'id': 'missing', 'username': '陆白'}, {}]
        for user in users:
            with self.subTest(user=user), self.assertRaises(AccountError) as error:
                self.game.start_game(user, {'requestId': 'forged-game-start'})
            self.assertEqual(error.exception.status, 403)
        with self.game.connect() as db:
            db.execute("INSERT OR REPLACE INTO metadata VALUES ('owner_user_id',?)", (self.player['id'],))
        self.assertFalse(self.game.is_owner(dict(self.player, username='陆白')))
        self.assertFalse(self.game.game_status()['started'])

    def test_concurrent_start_increments_world_and_audits_exactly_once(self):
        with self.game.connect() as db:
            revision = self.game.world_revision(db)
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda index: self.start('concurrent-start-' + str(index)), range(8)))
        self.assertTrue(all(result == results[0] for result in results))
        self.assertTrue(results[0]['started'])
        self.assertIs(type(results[0]['startedAt']), int)
        with self.game.connect() as db:
            self.assertEqual(self.game.world_revision(db), revision + 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM admin_audit WHERE action='game-start'").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM requests WHERE action='game-start'").fetchone()[0], 8)

    def test_replay_new_request_and_restart_preserve_original_start(self):
        status = self.start()
        self.assertEqual(self.start(), status)
        self.assertEqual(self.start('another-game-start'), status)
        again = self.reopen()
        self.assertEqual(again.game_status(), status)
        self.assertNotIn('startedBy', status)
        with self.assertRaises(AccountError):
            again.start_game(self.admin, {'requestId': 'another-game-start', 'started': False})

    def test_upgrade_of_existing_world_defaults_closed_and_revokes_old_lease(self):
        task = self.task(phase='execute', running=True)
        with self.game.connect() as db:
            db.execute("DELETE FROM metadata WHERE key='game_lifecycle'")
            db.execute("INSERT INTO events(id,task_id,actor_id,summary,visibility,participants,related,mutations,world_revision,created_at) VALUES ('old-event','old-task','tkc-a','旧事件','public','[]','[]','[]',5,1)")
        again = self.reopen()
        self.assertFalse(again.game_status()['started'])
        with again.connect() as db:
            row = db.execute('SELECT * FROM tasks WHERE id=?', (task['id'],)).fetchone()
            self.assertEqual((row['state'], row['phase'], row['lease']), ('queued', 'execute', None))
            self.assertEqual(db.execute('SELECT COUNT(*) FROM events').fetchone()[0], 1)

    def test_join_commands_and_player_approvals_are_blocked_until_start(self):
        task = self.task('command')
        with self.game.connect() as db:
            db.execute("UPDATE tasks SET state='awaiting_player' WHERE id=?", (task['id'],))
        actions = [lambda: self.game.join(self.player, {'characterId': 'tkc-a', 'requestId': 'closed-world-join'}),
                   lambda: self.game.command(self.player, {'text': '开始行动', 'requestId': 'closed-world-command'}),
                   lambda: self.game.decide(self.player, {'taskId': task['id'], 'approved': True, 'requestId': 'closed-world-approve'}),
                   lambda: self.game.decide(self.player, {'taskId': task['id'], 'requestId': 'closed-world-retry'}, retry=True)]
        before = self.counts()
        for action in actions:
            with self.assertRaises(GameNotStarted):
                action()
        self.assertEqual(self.counts(), before)

    def test_closed_worker_preserves_all_gameplay_queues_without_paid_calls(self):
        tasks = [self.task(kind) for kind in ('command', 'incoming', 'reaction', 'npc_contact', 'dialogue', 'plan_check')]
        self.assertIsNone(self.service._claim())
        self.assertEqual(self.service.run_once(20), 0)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.game.config()['spentCny'], 0)
        with self.game.connect() as db:
            for task in tasks:
                row = db.execute('SELECT * FROM tasks WHERE id=?', (task['id'],)).fetchone()
                self.assertEqual((row['state'], row['attempts']), ('queued', 0))

    def test_direct_worker_and_forged_admin_role_cannot_bypass_opening(self):
        for phase in ('npc', 'secretary', 'execute', 'publish', 'news_write', 'news_review', 'action_review'):
            with self.subTest(phase=phase):
                task = self.task(phase=phase, running=True)
                with self.assertRaises(GameNotStarted):
                    self.service._step(task)
                with self.game.connect() as db:
                    row = db.execute('SELECT * FROM tasks WHERE id=?', (task['id'],)).fetchone()
                    self.assertEqual((row['state'], row['lease']), ('queued', None))
        task = dict(self.task(running=True), kind='admin', phase='admin')
        with self.assertRaises(GameNotStarted):
            self.service._model(task, 'admin')
        self.assertEqual(self.calls, [])
        self.assertEqual(self.counts()['model_calls'], 0)

    def test_direct_commit_publish_and_communications_do_not_run_before_start(self):
        task = self.task(phase='execute', running=True)
        with self.assertRaises(GameNotStarted):
            self.game.execute(task['id'], task['lease'])
        with self.assertRaises(GameNotStarted):
            self.game.publish(task['id'], task['lease'])
        with self.game.connect() as db:
            with self.assertRaises(GameNotStarted):
                self.game._communicate(db, 'tkc-a', 'tkc-b', '信件', 'old-task', 'closed-letter')
            self.game.enqueue_event_reactions(db, {'participants': 'invalid-unused'})
            self.game.enqueue_news_sweep(db, {'visibility': 'invalid-unused'})
        self.assertEqual((self.counts()['events'], self.counts()['news'], self.counts()['communications']), (0, 0, 0))

    def test_admin_decision_on_gameplay_waits_for_start(self):
        task = self.task()
        with self.game.connect() as db:
            db.execute("UPDATE tasks SET state='awaiting_admin' WHERE id=?", (task['id'],))
        with self.assertRaises(GameNotStarted):
            self.game.decide(self.admin, {'taskId': task['id'], 'approved': False, 'reason': '暂不执行', 'requestId': 'closed-director-decision'}, admin=True)
        with self.game.connect() as db:
            self.assertEqual(db.execute('SELECT state FROM tasks WHERE id=?', (task['id'],)).fetchone()['state'], 'awaiting_admin')

    def test_admin_agent_preparation_runs_while_gameplay_remains_queued(self):
        self.task()
        world = WorldStore(self.game, self.base)
        self.game.admin = admin = AdminStore(self.game, world)
        command = admin.command(self.admin, {'text': '查看地点', 'requestId': 'prestart-admin-command'})
        self.assertEqual(self.service.run_once(1), 1)
        self.assertEqual([call[0] for call in self.calls], ['admin'])
        self.assertFalse(self.game.game_status()['started'])
        self.assertEqual(admin.tasks(self.admin)['tasks'][0]['id'], command['task']['id'])
        self.assertEqual(admin.tasks(self.admin)['tasks'][0]['state'], 'completed')
        self.assertIsNone(self.service._claim())

    def test_start_unlocks_claim_commands_and_existing_npc_work(self):
        task = self.task()
        self.assertIsNone(self.service._claim())
        self.start()
        self.game.join(self.player, {'characterId': 'tkc-a', 'requestId': 'opened-world-join'})
        self.assertEqual(self.game.player(self.player)['id'], 'tkc-a')
        command = self.game.command(self.player, {'text': '你好', 'requestId': 'opened-world-command'})
        self.assertGreater(self.service.run_once(4), 0)
        with self.game.connect() as db:
            for identity in (task['id'], command['task']['id']):
                self.assertEqual(db.execute('SELECT state FROM tasks WHERE id=?', (identity,)).fetchone()['state'], 'completed')
        self.assertEqual({role for role, _ in self.calls}, {'npc', 'secretary'})
        self.assertNotIn('user_id', packed(self.game.bootstrap(self.player)['characters']))


if __name__ == '__main__':
    unittest.main()
