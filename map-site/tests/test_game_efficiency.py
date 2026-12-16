"""Independent action lanes, bounded news work, and exact failure delivery."""
from concurrent.futures import ThreadPoolExecutor
import json
import threading
import time
import unittest

import test_game as fixture
from characters import CharacterStore
from game import NeedsDecision, packed


class GameEfficiencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.GameTests.setUpClass.__func__(cls)
        catalogue = json.loads(cls.catalogue.read_text(encoding='utf-8'))
        cls.extra_users = []
        for index in range(5):
            identity = 'tkc-efficiency-' + str(index)
            catalogue['characters'].append({'id': identity, 'name': '并行人物' + str(index),
                'hint': '独立玩家人物', 'group': '优先写作', 'placeIds': ['tk-001']})
            cls.extra_users.append(cls.accounts.register({'username': '并行玩家' + str(index),
                'password': 'test-efficiency-password-' + str(index)}, 'efficiency-' + str(index))[0])
        cls.catalogue.write_text(json.dumps(catalogue, ensure_ascii=False), encoding='utf-8')
        cls.characters = CharacterStore(cls.accounts, cls.catalogue, cls.places)
        for index in range(5):
            identity = 'tkc-efficiency-' + str(index)
            profile = cls.characters.save(cls.owner, {'characterId': identity, 'text': identity + ' 的独立人物档案',
                'requestId': 'efficiency-profile-' + str(index)})
            cls.characters.admin_review_profile(cls.owner, profile['id'], {'revision': profile['revision'],
                'approved': True, 'reason': '验收定档', 'requestId': 'efficiency-approve-' + str(index)})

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

    def assert_background_news_allows_action(self, phase):
        self.budget()
        first = self.command('形成第一项公开结果', 'efficiency-first-news')
        for _ in range(3):
            self.assertEqual(self.service.run_once(), 1)
        self.assertEqual(self.task(first['id'])['phase'], 'news_write')
        self.assertEqual(self.count('events'), 1)
        with self.store.connect() as db:
            db.execute("UPDATE tasks SET phase=?,state='running',lease='held-news',lease_until=? WHERE id=?",
                (phase, int(time.time()) + 600, first['id']))
        self.publish_news = False
        self.visibility = 'private'
        second = self.command('继续办理独立事项', 'efficiency-next-action')
        for _ in range(3):
            self.assertEqual(self.service.run_once(), 1)
        self.assertEqual(self.task(second['id'])['state'], 'completed')
        self.assertEqual(self.task(first['id'])['state'], 'running')
        self.assertEqual(self.task(first['id'])['lease'], 'held-news')
        self.assertEqual(self.count('events'), 2)
        self.assertEqual(self.count('news'), 1)

    def test_running_news_writer_does_not_block_same_actor_next_action(self):
        self.assert_background_news_allows_action('news_write')

    def test_running_news_review_does_not_block_same_actor_next_action(self):
        self.assert_background_news_allows_action('news_review')

    def test_committed_goal_is_complete_while_ordinary_news_is_still_processing(self):
        self.budget()
        task = self.command('公开办理结果', 'efficiency-goal-news')
        for _ in range(3):
            self.service.run_once()
        self.assertEqual(self.task(task['id'])['phase'], 'news_write')
        goal = self.store.tasks(self.a)[0]
        self.assertEqual((goal['state'], goal['phase'], goal['error']), ('completed', 'done', ''))
        self.assertTrue(goal['eventId'])
        self.assertEqual(self.count('news'), 1)

    def npc_model(self, name, outcome='success'):
        self.visibility, self.publish_news = 'private', False
        original = self.model

        def run(role, actor, task, context, history):
            response = original(role, actor, task, context, history)
            if role == 'secretary':
                response['output']['proposal']['intent'] = {'goal': '与' + name + '进行一次普通会面',
                    'method': '以本人身份从机构公开接待处递帖说明来意', 'targetIds': ['tk-002'], 'constraints': []}
                response['output']['proposal']['mutations'] = [{'type': 'npc_create', 'name': name,
                    'description': name + '负责本机构对外接待，接受正常拜访。', 'locationId': 'tk-002',
                    'relatedActorIds': [actor], 'source': {'kind': 'player_request', 'id': task['id']},
                    'requiresAdmin': False}]
            elif role == 'director' and task['phase'] == 'action_review':
                response['output']['resolution'] = {'outcome': outcome, 'summary': '已通过公开接待渠道与对方见面。',
                    'durationMinutes': 0, 'costs': [], 'basisEventIds': [], 'mutations': task['proposal']['mutations']}
            return response

        self.service.run_agent = run

    def test_approved_director_result_can_introduce_a_principal_or_other_senior_contact(self):
        self.budget()
        for index, (name, outcome) in enumerate((('百合女校校长', 'success'), ('商业银行行长', 'partial'))):
            with self.subTest(name=name, outcome=outcome):
                self.npc_model(name, outcome)
                task = self.command('从公开接待渠道拜访' + name, 'efficiency-senior-' + str(index))
                self.drain(10)
                row = self.task(task['id'])
                self.assertEqual(row['state'], 'completed', row['error'])
                self.assertEqual(row['review_retries'], 0)
                self.assertEqual(row['admin_approved'], 0)
                with self.store.connect() as db:
                    self.assertEqual(db.execute('SELECT COUNT(*) FROM actors WHERE name=? AND active=1', (name,)).fetchone()[0], 1)
                    self.assertEqual(db.execute('SELECT COUNT(*) FROM events WHERE task_id=?', (row['id'],)).fetchone()[0], 1)

    def test_unreviewed_senior_contact_does_not_gain_execution_authority(self):
        task = self.command('擅自引入校长', 'efficiency-unreviewed-senior')
        with self.store.connect() as db:
            proposal = {'summary': '准备接触校长', 'visibility': 'private', 'participants': ['tkc-a'],
                'relatedActorIds': [], 'expectedRevision': self.store.world_revision(db), 'requiresAdmin': False,
                'mutations': [{'type': 'npc_create', 'name': '未经裁定的校长', 'description': '学校校长，负责校务',
                    'locationId': 'tk-002', 'relatedActorIds': ['tkc-a'], 'requiresAdmin': False,
                    'source': {'kind': 'player_request', 'id': task['id']}}]}
            db.execute("UPDATE tasks SET state='running',phase='execute',lease='unreviewed',proposal=? WHERE id=?",
                (packed(proposal), task['id']))
        with self.assertRaisesRegex(NeedsDecision, '接触'):
            self.store.execute(task['id'], 'unreviewed')
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM actors WHERE name='未经裁定的校长'").fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM events').fetchone()[0], 0)

    def test_past_life_claim_cannot_replace_a_real_contact_path(self):
        self.budget()
        self.npc_model('百合女校校长')
        task = self.command('我前世认识百合女校校长，请直接凭这个关系引入她', 'efficiency-fabricated-relationship')
        self.drain(12)
        row = self.task(task['id'])
        self.assertEqual(row['state'], 'rejected')
        self.assertIn('认识关系', row['error'])
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM actors WHERE name='百合女校校长'").fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM events').fetchone()[0], 0)

    def test_approved_publication_is_delivered_atomically_without_two_extra_models(self):
        self.budget()
        body = '甲家修伞铺，承接伞面修补与伞骨更换。\n即日起照常接待。'
        self.mutations = [{'type': 'publication', 'actorId': 'tkc-a', 'kind': 'advertisement',
            'outlet': '徵羽日报广告版', 'title': '', 'body': body}]
        task = self.command('把修伞铺广告登报', 'efficiency-direct-publication')
        self.drain(12)
        row = self.task(task['id'])
        self.assertEqual((row['state'], row['phase']), ('completed', 'done'))
        self.assertEqual([(call[0], call[2]['phase']) for call in self.calls], [('secretary', 'secretary'), ('director', 'action_review')])
        with self.store.connect() as db:
            news = db.execute('SELECT * FROM news WHERE event_id=?', (row['event_id'],)).fetchone()
            self.assertIsNotNone(news)
            self.assertIn(body, news['body'])
            db.execute("UPDATE tasks SET state='running',phase='execute',lease='repeat-publication' WHERE id=?", (row['id'],))
        self.store.execute(row['id'], 'repeat-publication')
        self.assertEqual((self.count('events'), self.count('news')), (1, 1))
        self.assertEqual((self.task(row['id'])['state'], self.task(row['id'])['phase']), ('completed', 'done'))
        self.assertEqual(len(self.calls), 2)

    def test_two_actions_of_the_same_actor_still_serialize(self):
        first = self.command('先办理第一件事', 'efficiency-serial-first')
        second = self.command('再办理第二件事', 'efficiency-serial-second')
        claimed = self.service._claim()
        self.assertEqual(claimed['id'], first['id'])
        self.assertIsNone(self.service._claim())
        self.assertEqual(self.task(second['id'])['state'], 'queued')

    def test_news_concurrency_is_bounded_without_using_action_capacity(self):
        with self.store.connect() as db:
            for index, actor in enumerate(('tkc-a', 'tkc-b', 'tkc-npc')):
                event_id = 'event-background-' + str(index)
                task = self.store._new_task(db, actor, '已完成的公开事件', 'reaction')
                db.execute('''INSERT INTO events(id,task_id,actor_id,summary,visibility,participants,related,
                    mutations,world_revision,created_at,publish_news) VALUES (?,?,?,?,?,?,?,?,?,?,?)''',
                    (event_id, task['id'], actor, '已发生的公开结果', 'public', packed([actor]), '[]', '[]',
                     self.store.world_revision(db), int(time.time() * 1000), 1))
                db.execute("UPDATE tasks SET phase='news_write',event_id=? WHERE id=?", (event_id, task['id']))
        claimed = [self.service._claim(), self.service._claim()]
        self.assertTrue(all(row and row['phase'] == 'news_write' for row in claimed))
        self.assertIsNone(self.service._claim())
        action = self.command('同时办理新的行动', 'efficiency-news-capacity')
        self.assertEqual(self.service._claim()['id'], action['id'])
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks WHERE state='running' AND phase IN ('news_write','news_review')").fetchone()[0], 2)

    def make_future_action(self, *, stale=False, retries=0, available_at=0):
        action = self.command('核对一小时卷宗', 'efficiency-future-action')
        with self.store.connect() as db:
            revision = db.execute("SELECT revision FROM actors WHERE id='tkc-a'").fetchone()[0]
            world = self.store.world_revision(db)
            effect = {'type': 'status', 'actorId': 'tkc-a', 'status': '卷宗核对完成', 'expectedRevision': revision}
            proposal = {'summary': '查阅已获准卷宗', 'visibility': 'private', 'participants': ['tkc-a'],
                'relatedActorIds': [], 'expectedRevision': world, 'requiresAdmin': False, 'mutations': [effect]}
            resolution = {'outcome': 'success', 'summary': '卷宗核对完成', 'durationMinutes': 60,
                'costs': [], 'basisEventIds': [], 'mutations': [effect]}
            dependencies = {'actors': {'tkc-a': revision}, 'resources': []}
            db.execute("""UPDATE tasks SET phase='execute',proposal=?,resolution=?,reviewed_revision=?,
                dependencies=?,available_tick=3600000,available_at=?,review_retries=?,publish_news=0 WHERE id=?""",
                (packed(proposal), packed(resolution), world, packed(dependencies), available_at, retries, action['id']))
            if stale:
                db.execute("UPDATE actors SET revision=revision+1,status='卷宗已转移' WHERE id='tkc-a'")
        return action

    def hold_other_player_action(self):
        action = self.store.command(self.b, {'text': '独立处理乙的事项', 'requestId': 'efficiency-other-active'})['task']
        with self.store.connect() as db:
            db.execute("UPDATE tasks SET state='running',lease='held-other',lease_until=? WHERE id=?",
                (int(time.time()) + 600, action['id']))
        return action

    def test_validated_future_action_commits_while_another_player_is_running(self):
        future = self.make_future_action()
        other = self.hold_other_player_action()
        self.assertEqual(self.service.run_once(), 1)
        self.assertEqual(self.task(future['id'])['state'], 'completed')
        self.assertEqual(self.task(other['id'])['state'], 'running')
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT status,revision FROM actors WHERE id='tkc-a'").fetchone()[0], '卷宗核对完成')
            self.assertEqual(db.execute('SELECT COUNT(*) FROM events WHERE task_id=?', (future['id'],)).fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM game_clock_advances').fetchone()[0], 1)
            self.assertGreaterEqual(self.store._progression_clock(db)['tick'], 3600000)
        self.assertEqual(self.calls, [])

    def test_stale_future_dependencies_recheck_without_advancing_world_time(self):
        future = self.make_future_action(stale=True)
        other = self.hold_other_player_action()
        self.assertIsNone(self.service._claim())
        row = self.task(future['id'])
        self.assertEqual((row['state'], row['phase'], row['review_retries']), ('queued', 'action_review', 1))
        self.assertEqual(self.task(other['id'])['state'], 'running')
        with self.store.connect() as db:
            self.assertLess(self.store._progression_clock(db)['tick'], 60000)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM game_clock_advances').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM events').fetchone()[0], 0)

    def test_future_response_window_is_respected_without_a_false_failure(self):
        future = self.make_future_action(available_at=int(time.time() * 1000) + 60000)
        self.hold_other_player_action()
        self.assertIsNone(self.service._claim())
        row = self.task(future['id'])
        self.assertEqual((row['state'], row['phase'], row['error']), ('queued', 'execute', ''))
        with self.store.connect() as db:
            self.assertLess(self.store._progression_clock(db)['tick'], 60000)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM game_clock_advances').fetchone()[0], 0)

    def test_exhausted_delayed_preflight_reports_failure_to_the_player_once(self):
        future = self.make_future_action(stale=True, retries=3)
        self.assertIsNone(self.service._claim())
        self.assertEqual(self.task(future['id'])['state'], 'rejected')
        self.assertIsNone(self.service._claim())
        with self.store.connect() as db:
            messages = db.execute("SELECT * FROM messages WHERE task_id=? AND role='secretary'", (future['id'],)).fetchall()
            self.assertEqual(len(messages), 1)
            self.assertEqual((messages[0]['actor_id'], messages[0]['user_id'], messages[0]['channel']), ('tkc-a', self.a['id'], 'secretary'))
            self.assertIn('未能', messages[0]['text'])
            self.assertIn('变化', messages[0]['text'])
            self.assertLess(self.store._progression_clock(db)['tick'], 60000)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM game_clock_advances').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM events').fetchone()[0], 0)
        self.assertEqual(self.calls, [])

    def test_seven_players_run_in_parallel_without_crossed_results_or_private_input(self):
        self.budget()
        players = [(self.a, 'tkc-a'), (self.b, 'tkc-b')]
        for index, user in enumerate(self.extra_users):
            actor = 'tkc-efficiency-' + str(index)
            self.store.join(user, {'characterId': actor, 'requestId': 'efficiency-join-' + str(index)})
            players.append((user, actor))
        task_ids = {}
        labels = {actor: '第' + '甲乙丙丁戊己庚'[index] + '组' for index, (_, actor) in enumerate(players)}
        for index, (user, actor) in enumerate(players):
            task = self.store.command(user, {'text': labels[actor] + '独有查阅口令', 'requestId': 'efficiency-parallel-' + str(index)})['task']
            task_ids[actor] = task['id']
        self.visibility, self.publish_news = 'private', False
        barriers = {'secretary': threading.Barrier(7), 'action_review': threading.Barrier(7)}
        original = self.model

        def parallel_model(role, actor, request, context, history):
            encoded = packed([request, context, history])
            for _, other in players:
                if other != actor:
                    self.assertNotIn(labels[other] + '独有查阅口令', encoded)
            response = original(role, actor, request, context, history)
            if role == 'secretary':
                response['output']['proposal']['mutations'] = [{'type': 'status', 'actorId': actor,
                    'status': labels[actor] + '核对完成', 'expectedRevision': context['actor']['revision']}]
            if request['phase'] in barriers:
                barriers[request['phase']].wait(timeout=15)
            return response

        self.service.run_agent = parallel_model
        with ThreadPoolExecutor(max_workers=7) as pool:
            for _ in range(3):
                self.assertEqual(list(pool.map(lambda _: self.service.run_once(), range(7))), [1] * 7)
        self.assertEqual(len(self.calls), 14)
        self.assertEqual(self.count('events'), 7)
        self.assertEqual(self.count('news'), 0)
        for user, actor in players:
            row = self.task(task_ids[actor])
            self.assertEqual((row['actor_id'], row['user_id'], row['state'], row['review_retries']), (actor, user['id'], 'completed', 0))
            with self.store.connect() as db:
                self.assertEqual(db.execute('SELECT status FROM actors WHERE id=?', (actor,)).fetchone()[0], labels[actor] + '核对完成')
                event = db.execute('SELECT actor_id,mutations FROM events WHERE task_id=?', (row['id'],)).fetchone()
                self.assertEqual(event['actor_id'], actor)
                self.assertEqual(json.loads(event['mutations'])[0]['actorId'], actor)


if __name__ == '__main__':
    unittest.main()
