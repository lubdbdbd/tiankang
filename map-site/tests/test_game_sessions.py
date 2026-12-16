"""Repeated games preserve complete archives and reset the opening world safely."""
from concurrent.futures import ThreadPoolExecutor
from http.cookiejar import CookieJar
import copy
import json
from pathlib import Path
import secrets
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener

SITE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SITE))
from admin import AdminStore
from auth import AccountError, AccountStore
from characters import CharacterStore
from game import GameService, GameStore, TaskRetired, packed
from test_characters import portrait
from world import WorldStore


class GameSessionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shared = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.shared.cleanup)
        cls.source = Path(cls.shared.name)
        accounts = AccountStore(cls.source / 'accounts.sqlite3')
        cls.owner = accounts.register({'username': '陆白', 'password': 'session-owner-private-password'}, 'owner')[0]
        cls.player = accounts.register({'username': '轮次玩家', 'password': 'session-player-private-password'}, 'player')[0]
        cls.observer = accounts.register({'username': '旁观玩家', 'password': 'session-observer-private-password'}, 'observer')[0]
        cls.catalogue = cls.source / 'characters.json'
        cls.catalogue.write_text(json.dumps({'schemaVersion': 1, 'characters': [
            {'id': 'tkc-a', 'name': '人物甲', 'hint': '甲人物原设定', 'group': '当代', 'placeIds': ['tk-001']},
            {'id': 'tkc-b', 'name': '人物乙', 'hint': '乙人物原设定', 'group': '当代', 'placeIds': ['tk-002']}]}), encoding='utf-8')
        (cls.source / 'data').mkdir()
        cls.places = cls.source / 'data' / 'buildings.json'
        cls.places.write_text(json.dumps({'schemaVersion': 1, 'buildings': [
            {'id': 'tk-001', 'name': '甲地', 'text': '甲地设定', 'status': 'visible'},
            {'id': 'tk-002', 'name': '乙地', 'text': '乙地设定', 'status': 'visible'}]}), encoding='utf-8')
        (cls.source / 'data' / 'map.json').write_text(json.dumps({'schemaVersion': 1, 'width': 100, 'height': 100}), encoding='utf-8')
        characters = CharacterStore(accounts, cls.catalogue, cls.places)
        cls.profiles = {}
        for identity in ('tkc-a', 'tkc-b'):
            profile = characters.save(cls.player, {'characterId': identity, 'title': '档案' + identity,
                'text': identity + '完整审定档案正文。', 'photo': portrait(), 'requestId': 'fixture-session-profile-' + identity})
            characters.admin_review_profile(cls.owner, profile['id'], {'revision': profile['revision'],
                'approved': True, 'reason': '审定', 'requestId': 'fixture-session-review-' + identity})
            cls.profiles[identity] = profile

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        shutil.copy2(self.source / 'accounts.sqlite3', self.root / 'accounts.sqlite3')
        shutil.copytree(self.source / 'data', self.root / 'data')
        self.accounts = AccountStore(self.root / 'accounts.sqlite3')
        self.characters = CharacterStore(self.accounts, self.catalogue, self.root / 'data' / 'buildings.json')
        self.game = self.reopen()
        self.world = WorldStore(self.game, self.root)
        self.game.admin = self.admin = AdminStore(self.game, self.world)
        self.characters.places_provider = self.world.catalogue
        self.game.configure(self.owner, {'dailyBudgetCny': 200, 'maxCallCny': .5, 'requestId': 'fixture-session-budget'})
        self.game.sync_profile_actors()
        with self.game.connect() as db:
            for identity in ('tkc-a', 'tkc-b'):
                self.game._awaken_person(db, identity, {'kind': 'fixture', 'id': 'session-opening-person'}, '本轮既有世界人物')
            self.game._acquaint(db, 'tkc-a', 'tkc-b', 'fixture', 'session-opening-contact', '本轮开始前已认识')
        self.calls = []
        self.service = GameService(self.game, self.model)
        self.addCleanup(self.service.stop)

    def reopen(self):
        return GameStore(self.accounts, self.characters, self.root / 'game.sqlite3', seed_path=self.root / 'none.json')

    def model(self, role, actor, request, context, history):
        self.calls.append((role, copy.deepcopy(request), copy.deepcopy(context), copy.deepcopy(history)))
        output = {'message': '管理员查看完成。', 'operations': []} if role == 'admin' else {
            'kind': 'chat', 'message': '秘书保留的完整回复。', 'proposal': None}
        if role == 'secretary':
            output.update(contact=None, secretaryPrompt=None)
            if request.get('playerTaskVersion') == 1:
                output['workItem'] = None
        return {'output': output, 'usage': {'inputTokens': 123, 'outputTokens': 45, 'costCny': .012345}, 'model': 'fixture-model',
            'trace': {'providerRequest': {'role': role}, 'providerResponse': {'text': '模型原始完整响应'}}}

    def start(self, request=None):
        return self.game.start_game(self.owner, {'requestId': request or secrets.token_hex(16)})

    def pause(self, request=None):
        return self.game.pause_game(self.owner, {'requestId': request or secrets.token_hex(16)})

    def resume(self, request=None):
        return self.game.resume_game(self.owner, {'requestId': request or secrets.token_hex(16)})

    def end(self, request=None):
        return self.game.end_game(self.owner, {'requestId': request or secrets.token_hex(16)})

    def join(self, request=None):
        return self.game.join(self.player, {'characterId': 'tkc-a', 'requestId': request or secrets.token_hex(16)})

    def command(self, text='完整保留玩家指令。', request=None):
        return self.game.command(self.player, {'text': text, 'requestId': request or secrets.token_hex(16)})['task']

    def rows(self, table, where='', values=()):
        with self.game.connect() as db:
            return [dict(row) for row in db.execute('SELECT * FROM ' + table + (' WHERE ' + where if where else ''), values)]

    def latest(self):
        return self.game.list_sessions(self.owner)['sessions'][0]

    def rich_session(self, marker='甲轮'):
        status = self.start()
        self.join()
        command = self.command(marker + '玩家与秘书讨论城市动向。')
        self.assertEqual(self.service.run_once(1), 1)
        now = int(time.time() * 1000)
        with self.game.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("UPDATE actors SET status=?,observed_status=?,location_id='tk-002',observed_location_id='tk-002',revision=revision+1 WHERE id='tkc-a'", (marker + '已出行', marker + '已出行'))
            db.execute("INSERT INTO events(id,task_id,actor_id,summary,visibility,participants,related,mutations,world_revision,created_at,publish_news,news_value_reason) VALUES (?,?,?,?,?,?,?,?,?,?,1,?)",
                ('event-' + marker, 'event-task-' + marker, 'tkc-a', marker + '人物甲公开访问乙地。', 'public', '["tkc-a","tkc-b"]', '[]', '[]', self.game.world_revision(db), now, '城市公共消息'))
            db.execute("INSERT INTO news(event_id,title,body,visibility,participants,created_at) VALUES (?,?,?,'public','[]',?)", ('event-' + marker, marker + '新闻标题', marker + '完整新闻正文。', now))
            db.execute("INSERT INTO events(id,task_id,actor_id,summary,visibility,participants,related,mutations,world_revision,created_at) VALUES (?,?,?,?,?,'[" + '"tkc-a"' + "]','[]','[]',?,?)",
                ('private-event-' + marker, 'private-task-' + marker, 'tkc-a', marker + '私密事件全文', 'private', self.game.world_revision(db), now))
            db.execute("INSERT INTO news(event_id,title,body,visibility,participants,created_at) VALUES (?,?,?,'private','[" + '"tkc-a"' + "]',?)", ('private-event-' + marker, marker + '私密新闻', marker + '私密正文', now))
            db.execute("INSERT INTO memories(actor_id,type,text,source_event_id,created_at) VALUES ('tkc-a','memory',?,?,?)", (marker + '人物全部记忆。', 'event-' + marker, now))
            db.execute("INSERT INTO plans(id,actor_id,text,trigger,state,task_id) VALUES (?,'tkc-a',?,'news','active',?)", ('plan-' + marker, marker + '长期计划', command['id']))
            db.execute("INSERT INTO resources VALUES ('tkc-a','现金',123456789,3,?)", (marker + '余额变动',))
            self.game._save_secretary_prompt(db, self.player['id'], marker + '秘书提示词', command['id'])
            communication = self.game._communicate(db, 'tkc-a', 'tkc-b', marker + '人物间完整来信。', command['id'], 'letter-' + marker)
            db.execute("UPDATE communications SET state='delivered' WHERE id=?", (communication,))
            self.game._message(db, 'tkc-b', 'npc', marker + '人物乙完整对话。', ['tkc-a', 'tkc-b'], 'dialogue-' + marker, 'npc')
        return status

    def test_lifecycle_status_survives_reopen_and_new_session_increments_number(self):
        initial = self.game.game_status()
        self.assertEqual(initial['status'], 'not_started')
        self.assertFalse(initial['started'])
        self.assertFalse(initial['paused'])
        first = self.start()
        self.assertEqual(first['status'], 'running')
        self.assertTrue(first['sessionId'])
        self.assertEqual(first['sessionNumber'], 1)
        paused = self.pause()
        self.assertEqual(paused['status'], 'paused')
        self.assertTrue(paused['started'])
        self.assertTrue(paused['paused'])
        self.assertEqual(self.reopen().game_status(), paused)
        resumed = self.resume()
        self.assertEqual(resumed['status'], 'running')
        self.assertEqual(resumed['startedAt'], first['startedAt'])
        self.assertEqual(resumed['sessionId'], first['sessionId'])
        self.end()
        self.assertEqual(self.game.game_status()['status'], 'not_started')
        second = self.start()
        self.assertEqual(second['sessionNumber'], 2)
        self.assertNotEqual(second['sessionId'], first['sessionId'])

    def test_controls_validate_real_owner_and_payload_in_lobby_and_active_game(self):
        for active in (False, True):
            if active:
                self.start()
            for operation in (self.game.pause_game, self.game.resume_game, self.game.end_game):
                for user in (None, self.player, dict(self.player, username='陆白'), {'id': 'missing', 'username': '陆白'}):
                    with self.subTest(active=active, operation=operation.__name__, user=user), self.assertRaises(AccountError) as error:
                        operation(user, {'requestId': 'forged-session-control'})
                    self.assertEqual(error.exception.status, 403)
                with self.subTest(operation=operation.__name__), self.assertRaises(AccountError):
                    operation(self.owner, {'requestId': 'invalid-extra-control', 'started': True})

    def test_lobby_pause_resume_end_do_not_create_empty_archive(self):
        for operation in (self.pause, self.resume, self.end):
            with self.subTest(operation=operation.__name__), self.assertRaises(AccountError) as error:
                operation()
            self.assertEqual(error.exception.status, 409)
        self.assertEqual(self.game.list_sessions(self.player)['sessions'], [])

    def test_pause_preserves_world_queues_and_blocks_player_writes_and_paid_gameplay(self):
        self.start()
        self.join()
        task = self.command()
        self.pause()
        before = {table: self.rows(table) for table in ('actors', 'players', 'tasks', 'messages', 'events', 'news', 'communications')}
        for action in (lambda: self.join(), lambda: self.command(),
                lambda: self.game.decide(self.player, {'taskId': task['id'], 'requestId': 'paused-retry-task'}, retry=True)):
            with self.subTest(action=action), self.assertRaises(AccountError) as error:
                action()
            self.assertEqual(error.exception.status, 409)
        self.assertIsNone(self.service._claim())
        self.assertEqual(self.service.run_once(10), 0)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.game.config()['spentCny'], 0)
        self.assertEqual({table: self.rows(table) for table in before}, before)
        self.resume()
        self.assertEqual(self.service.run_once(1), 1)
        self.assertEqual(self.rows('tasks', 'id=?', (task['id'],))[0]['state'], 'completed')

    def test_administrator_preparation_still_runs_during_pause(self):
        self.start()
        self.pause()
        command = self.admin.command(self.owner, {'text': '读取档案与地点', 'requestId': 'paused-admin-preparation'})
        self.assertEqual(self.service.run_once(1), 1)
        self.assertEqual([call[0] for call in self.calls], ['admin'])
        self.assertEqual(self.rows('tasks', 'id=?', (command['task']['id'],))[0]['state'], 'completed')
        self.assertEqual(self.game.game_status()['status'], 'paused')

    def test_control_idempotency_remains_bound_to_original_round(self):
        start = self.start('same-original-start')
        pause = self.pause('same-original-pause')
        self.assertEqual(self.pause('same-original-pause'), pause)
        resume = self.resume('same-original-resume')
        self.assertEqual(self.resume('same-original-resume'), resume)
        ended = self.end('same-original-end')
        self.assertEqual(self.end('same-original-end'), ended)
        second = self.start('new-second-session-start')
        for operation, request, expected in ((self.start, 'same-original-start', start), (self.pause, 'same-original-pause', pause),
                (self.resume, 'same-original-resume', resume), (self.end, 'same-original-end', ended)):
            with self.subTest(operation=operation.__name__):
                self.assertEqual(operation(request), expected)
                self.assertEqual(self.game.game_status(), second)
        self.assertEqual(len(self.game.list_sessions(self.player)['sessions']), 1)

    def test_concurrent_end_generates_one_archive_and_one_reset(self):
        status = self.rich_session()
        with ThreadPoolExecutor(max_workers=5) as pool:
            results = list(pool.map(lambda unused: self.end('concurrent-same-end-request'), range(5)))
        self.assertTrue(all(result == results[0] for result in results))
        sessions = self.game.list_sessions(self.owner)['sessions']
        self.assertEqual([session['id'] for session in sessions], [status['sessionId']])
        self.assertEqual(len(list(self.game.archive_dir.glob('*.json'))), 1)
        self.assertIsNone(self.game.player(self.player))

    def test_end_while_paused_restores_opening_world_and_preserves_legacy_wallet_history(self):
        with self.game.connect() as db:
            db.execute('INSERT INTO resources VALUES (?,?,?,?,?)', ('tkc-b', '现金', 500000000, 3, '开局前历史台账'))
        opening_actors = self.rows('actors')
        opening_resources = self.rows('resources')
        self.rich_session()
        saved_secretary = self.game.secretary(self.player)
        with self.game.connect() as db:
            db.execute("INSERT INTO actors(id,name,description) VALUES ('npc-session-only','本轮新增人物','只属于本轮')")
            db.execute("UPDATE resources SET balance=999 WHERE actor_id='tkc-b'")
        self.pause()
        self.end()
        self.assertEqual(self.rows('actors'), opening_actors)
        self.assertEqual(self.rows('resources'), opening_resources)
        archive = self.game.session_log(self.owner, self.latest()['id'])
        self.assertEqual(archive['initialState']['game']['resources'], opening_resources)
        archived_wallet = next(row for row in archive['source']['game']['resources'] if row['actor_id'] == 'tkc-b')
        self.assertEqual(archived_wallet['balance'], 999)
        self.assertEqual(archived_wallet['source'], '开局前历史台账')
        self.assertEqual(len(self.rows('secretaries')), 1)
        self.assertEqual(self.game.secretary(self.player), saved_secretary)
        for table in ('players', 'events', 'news', 'memories', 'plans', 'communications', 'binding_history', 'secretary_prompt_history'):
            with self.subTest(table=table):
                self.assertEqual(self.rows(table), [])
        self.assertEqual(self.rows('tasks', "kind!='admin'"), [])
        self.assertEqual(self.rows('messages', "channel!='admin'"), [])
        self.assertEqual(self.game.bootstrap(self.player)['messages'], [])
        self.assertEqual(self.game.bootstrap(self.player)['news'], [])
        self.assertFalse(self.game.game_status()['started'])

    def test_end_preserves_accounts_profiles_reviews_and_archives_admin_preparation(self):
        custom = self.characters.save(self.player, {'name': '自创人物', 'text': '自创人物完整档案。', 'requestId': 'fixture-custom-profile'})
        self.characters.admin_review_profile(self.owner, custom['id'], {'revision': custom['revision'], 'approved': True,
            'reason': '自创定档', 'requestId': 'fixture-custom-review'})
        self.game.sync_profile_actors()
        prepared = self.admin.command(self.owner, {'text': '开局前读取设定。', 'requestId': 'persistent-admin-prepare'})
        self.service.run_once(1)
        with self.accounts.connect() as db:
            before = {table: [dict(row) for row in db.execute('SELECT * FROM ' + table)] for table in (
                'users', 'characters', 'character_profiles', 'character_profile_history', 'character_profile_reviews', 'character_canonical_profiles')}
        self.rich_session()
        self.end()
        with self.accounts.connect() as db:
            after = {table: [dict(row) for row in db.execute('SELECT * FROM ' + table)] for table in before}
        self.assertEqual(after, before)
        self.assertTrue(self.characters.resolve_playable(self.player['id'], custom['characterId']))
        self.assertEqual(self.rows('tasks', 'id=?', (prepared['task']['id'],)), [])
        self.assertEqual(self.admin.tasks(self.owner), {'tasks': [], 'messages': []})
        self.assertIn('开局前读取设定', packed(self.game.session_log(self.owner, self.latest()['id'])))
        self.assertEqual(self.game.config()['dailyBudgetCny'], 200)

    def test_end_restores_opening_map_and_archives_only_final_map(self):
        prepared = self.world.update(self.owner, [{'type': 'place_edit', 'id': 'tk-001', 'patch': {'name': '开局准备地点'}}],
            self.world.read()['revision'], 'opening-map-preparation')
        self.start()
        self.world.update(self.owner, [{'type': 'place_edit', 'id': 'tk-001', 'patch': {'name': '本轮地点改动'}},
            {'type': 'map_settings', 'patch': {'title': '本轮地图标题'}}], self.world.read()['revision'], 'active-game-map-change')
        self.end()
        reset = self.world.read()
        self.assertEqual(reset['places'], prepared['places'])
        self.assertEqual(reset['map'], prepared['map'])
        self.assertGreater(reset['revision'], prepared['revision'])
        archive = packed(self.game.session_log(self.owner, self.latest()['id']))
        self.assertNotIn('开局准备地点', archive)
        self.assertIn('本轮地点改动', archive)
        self.assertIn('本轮地图标题', archive)

    def test_financial_ledger_is_retained_across_round_reset_and_second_session(self):
        self.rich_session('首轮')
        spent = self.game.config()['spentCny']
        self.assertAlmostEqual(spent, .012345)
        first_call = self.rows('model_calls')[0]['id']
        self.end()
        self.assertAlmostEqual(self.game.config()['spentCny'], spent)
        self.assertEqual(self.rows('model_calls')[0]['id'], first_call)
        self.rich_session('次轮')
        self.end()
        self.assertAlmostEqual(self.game.config()['spentCny'], spent * 2)
        self.assertEqual(len(self.rows('model_calls')), 2)
        sessions = self.game.list_sessions(self.owner)['sessions']
        for session in sessions:
            archive = packed(self.game.session_log(self.owner, session['id']))
            marker = '首轮' if session['number'] == 1 else '次轮'
            other = '次轮' if marker == '首轮' else '首轮'
            self.assertIn(marker + '新闻标题', archive)
            self.assertNotIn(other + '新闻标题', archive)
            self.assertEqual(session['counts']['modelCalls'], 1)

    def test_archive_contains_plain_news_dialogue_profiles_without_model_context_or_pixels(self):
        self.rich_session('内容')
        self.end()
        session = self.latest()
        log = self.game.session_log(self.owner, session['id'])
        archive = packed(log)
        for text in ('tkc-a完整审定档案正文', '档案tkc-a', '内容完整新闻正文', '内容私密正文',
                '内容人物全部记忆', '内容长期计划', '内容秘书提示词', '内容人物间完整来信',
                '内容人物乙完整对话', '秘书保留的完整回复', 'fixture-model', 'inputTokens',
                'outputTokens', 'binding_history', 'character_profile_history'):
            with self.subTest(text=text):
                self.assertIn(text, archive)
        for omitted in ('model_call_inputs', 'model_call_traces', 'systemPrompt', 'base64', 'iVBOR'):
            self.assertNotIn(omitted, archive)
        self.assertEqual(log['schemaVersion'], 2)
        for secret in ('session-owner-private-password', 'session-player-private-password', 'password_hash', 'token_hash'):
            with self.subTest(secret=secret):
                self.assertNotIn(secret, archive)
        files = list(self.game.archive_dir.glob('*.json'))
        self.assertEqual(len(files), 1)
        self.assertEqual(json.loads(files[0].read_text(encoding='utf-8')), log)
        self.assertGreater(session['counts']['characters'], 1)
        self.assertEqual(session['counts']['news'], 2)
        self.assertEqual(session['counts']['events'], 2)
        self.assertGreaterEqual(session['counts']['messages'], 3)
        replay = self.game.replay_session(self.player, session['id'])
        self.assertEqual(len(replay['agentRuns']), 1)
        run = replay['agentRuns'][0]
        self.assertEqual(run['role'], 'secretary')
        self.assertEqual(run['usage']['inputTokens'], 123)
        self.assertEqual(run['usage']['outputTokens'], 45)
        self.assertIsNone(run['trace'])
        self.assertIsNone(run['input'])
        self.assertIn('秘书保留的完整回复', packed(run['output']))

    def test_deleted_runtime_character_remains_visible_in_replay_with_recorded_state(self):
        self.start()
        with self.game.connect() as db:
            db.execute("INSERT INTO actors(id,name,description,status) VALUES ('npc-ephemeral','本轮短暂登场人物','出现后又离开的完整人物设定','已到场')")
            db.execute("UPDATE actors SET status='已离场' WHERE id='npc-ephemeral'")
            db.execute("DELETE FROM actors WHERE id='npc-ephemeral'")
        self.end()
        replay = self.game.replay_session(self.player, self.latest()['id'])
        actor = next(item for item in replay['characters'] if item['id'] == 'npc-ephemeral')
        self.assertEqual(actor['description'], '出现后又离开的完整人物设定')
        self.assertEqual(actor['status'], '已离场')
        self.assertNotIn('npc-ephemeral', packed(self.rows('actors')))

    def test_archives_are_immutable_after_profile_and_runtime_edits(self):
        self.rich_session('已结束')
        self.end()
        identity = self.latest()['id']
        before = packed(self.game.session_log(self.owner, identity))
        profile = self.profiles['tkc-a']
        self.characters.save(self.player, {'characterId': 'tkc-a', 'revision': profile['revision'],
            'text': '下一轮新的角色文字。', 'requestId': 'next-session-profile-edit'})
        self.game.sync_profile_actors()
        self.start()
        with self.game.connect() as db:
            db.execute("UPDATE actors SET status='第二轮新状态'")
        self.assertEqual(packed(self.game.session_log(self.owner, identity)), before)
        self.assertIn('已结束新闻标题', packed(self.game.replay_session(self.player, identity)))

    def test_profile_edits_and_deletions_during_game_remain_in_developer_archive(self):
        self.rich_session('档案变动')
        profile = self.profiles['tkc-a']
        revised = self.characters.save(self.player, {'characterId': 'tkc-a', 'revision': profile['revision'],
            'text': '本轮中途修订后又删除的人物正文。', 'requestId': 'session-deleted-profile-revision'})
        self.characters.delete_profile(self.player, revised['id'], {'revision': revised['revision'],
            'requestId': 'session-deleted-profile-remove'})
        self.end()
        archive = packed(self.game.session_log(self.owner, self.latest()['id']))
        self.assertIn('tkc-a完整审定档案正文', archive)
        self.assertIn('本轮中途修订后又删除的人物正文', archive)
        self.assertNotIn('模型原始完整响应', archive)
        replay = self.game.replay_session(self.player, self.latest()['id'])
        replay_profile = next(item for item in replay['profiles'] if item['id'] == profile['id'])
        self.assertIn('tkc-a完整审定档案正文', packed(replay_profile))
        self.assertIn('本轮中途修订后又删除的人物正文', packed(replay_profile))
        self.assertTrue(replay_profile['photoDataUrl'].startswith('/api/game/replays/'))
        character = next(item for item in replay['characters'] if item['id'] == 'tkc-a')
        self.assertTrue(any(item['id'] == profile['id'] for item in character['profiles']))
        with self.accounts.connect() as db:
            self.assertIsNone(db.execute('SELECT 1 FROM character_profiles WHERE id=?', (profile['id'],)).fetchone())

    def test_archive_and_replay_include_old_messages_beyond_active_chat_window(self):
        self.rich_session('长局')
        with self.game.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            for index in range(260):
                self.game._message(db, 'tkc-a', 'secretary', f'完整长局会话第{index:03d}条', ['tkc-a'],
                    f'long-session-chat-{index}', 'secretary', self.player['id'])
        self.end()
        identity = self.latest()['id']
        for artifact in (self.game.session_log(self.owner, identity), self.game.replay_session(self.player, identity)):
            text = packed(artifact)
            self.assertIn('完整长局会话第000条', text)
            self.assertIn('完整长局会话第259条', text)
            for index in range(260):
                self.assertIn(f'完整长局会话第{index:03d}条', text)

    def test_players_can_read_completed_replay_only_and_developer_file_requires_owner(self):
        status = self.rich_session('展示')
        self.assertEqual(self.game.list_sessions(self.observer)['sessions'], [])
        with self.assertRaises(AccountError) as error:
            self.game.replay_session(self.observer, status['sessionId'])
        self.assertEqual(error.exception.status, 404)
        self.end()
        replay = self.game.replay_session(self.observer, status['sessionId'])
        for key in ('session', 'characters', 'initialCharacters', 'news', 'events', 'messages', 'communications', 'timeline'):
            self.assertIn(key, replay)
        self.assertIn('展示完整新闻正文', packed(replay))
        self.assertIn('展示私密正文', packed(replay))
        self.assertIn('展示人物乙完整对话', packed(replay))
        self.assertTrue(replay['timeline'])
        for user in (self.player, self.observer, dict(self.player, username='陆白'), None):
            with self.subTest(user=user), self.assertRaises(AccountError) as error:
                self.game.session_log(user, status['sessionId'])
            self.assertEqual(error.exception.status, 403)
        for identity in ('missing-session', '../../accounts.sqlite3', ''):
            with self.subTest(identity=identity), self.assertRaises(AccountError):
                self.game.replay_session(self.player, identity)

    def test_archive_write_failure_keeps_live_game_intact_then_retry_completes(self):
        status = self.rich_session('落盘')
        before = {table: self.rows(table) for table in ('actors', 'players', 'tasks', 'messages', 'events', 'news', 'memories', 'resources')}
        with patch.object(self.game, '_write_session_file', side_effect=OSError('fixture-full-disk')):
            with self.assertRaises((OSError, AccountError)):
                self.end('retryable-file-end')
        self.assertEqual(self.game.game_status()['sessionId'], status['sessionId'])
        self.assertEqual(self.game.game_status()['status'], 'running')
        self.assertEqual({table: self.rows(table) for table in before}, before)
        self.assertEqual(self.game.list_sessions(self.owner)['sessions'], [])
        self.end('retryable-file-end')
        self.assertEqual(self.latest()['id'], status['sessionId'])
        self.assertFalse(self.game.game_status()['started'])

    def test_missing_export_file_can_be_reconstructed_from_durable_archive(self):
        self.rich_session('重建')
        self.end()
        identity = self.latest()['id']
        payload = self.game.session_log(self.owner, identity)
        archive_file = next(self.game.archive_dir.glob('*.json'))
        archive_file.unlink()
        reopened = self.reopen()
        self.assertEqual(reopened.session_log(self.owner, identity), payload)
        self.assertEqual(json.loads(archive_file.read_text(encoding='utf-8')), payload)

    def test_pause_during_model_settles_usage_and_discards_all_gameplay_side_effects(self):
        self.start()
        self.join()
        command = self.command()
        def pause_inflight(role, actor, request, context, history):
            self.pause()
            result = self.model(role, actor, request, context, history)
            result['output'].update(kind='contact', contact={'actorId': 'tkc-b', 'text': '暂停期间不可发出的信'}, secretaryPrompt='暂停期间不可保存',
                workItem={'id': None, 'title': '给人物乙传信', 'needsInput': False})
            return result
        self.service.run_agent = pause_inflight
        self.service.run_once(1)
        self.assertEqual(self.game.game_status()['status'], 'paused')
        self.assertAlmostEqual(self.game.config()['spentCny'], .012345)
        self.assertEqual(self.game.secretary(self.player)['revision'], 0)
        self.assertEqual(self.rows('communications'), [])
        self.assertEqual(self.rows('events'), [])
        self.assertEqual(self.rows('messages', "role='secretary'"), [])
        self.assertEqual(self.rows('player_tasks'), [])
        task = self.rows('tasks', 'id=?', (command['id'],))[0]
        self.assertEqual(task['state'], 'queued')
        self.service.run_agent = self.model
        self.resume()
        self.assertEqual(self.service.run_once(1), 1)
        self.assertEqual(len(self.rows('messages', "role='secretary'")), 1)

    def test_same_thread_end_inside_model_is_rejected_until_usage_is_known(self):
        self.start()
        self.join()
        self.command()
        errors = []
        def end_inflight(role, actor, request, context, history):
            try:
                self.end('same-thread-inflight-end')
            except AccountError as exc:
                errors.append(exc.status)
            return self.model(role, actor, request, context, history)
        self.service.run_agent = end_inflight
        self.service.run_once(1)
        self.assertEqual(errors, [409])
        self.assertTrue(self.game.game_status()['started'])
        self.end('same-thread-inflight-end')
        self.assertFalse(self.game.game_status()['started'])
        self.assertIn('秘书保留的完整回复', packed(self.game.session_log(self.owner, self.latest()['id'])))

    def test_end_waits_for_inflight_call_then_archives_usage_without_next_round_contamination(self):
        self.start()
        self.join()
        self.command()
        entered, release = threading.Event(), threading.Event()
        def blocking_model(role, actor, request, context, history):
            entered.set()
            if not release.wait(8):
                raise AssertionError('Fixture model was never released')
            return self.model(role, actor, request, context, history)
        self.service.run_agent = blocking_model
        with ThreadPoolExecutor(max_workers=2) as pool:
            worker = pool.submit(self.service.run_once, 1)
            self.assertTrue(entered.wait(5))
            ending = pool.submit(self.end, 'separate-thread-end')
            try:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and self.game.game_status()['status'] != 'ending':
                    time.sleep(.01)
                self.assertEqual(self.game.game_status()['status'], 'ending')
                self.assertFalse(ending.done())
                with self.assertRaises(AccountError):
                    self.start('start-before-end-complete')
            finally:
                release.set()
            worker.result(timeout=8)
            ending.result(timeout=8)
        log = packed(self.game.session_log(self.owner, self.latest()['id']))
        self.assertIn('fixture-model', log)
        self.assertIn('0.012345', log)
        self.assertEqual(self.rows('messages', "channel!='admin'"), [])
        self.assertEqual(self.rows('tasks', "kind!='admin'"), [])
        self.start()
        self.join()
        self.assertEqual(self.game.bootstrap(self.player)['messages'], [])
        self.assertIsNone(self.service._claim())

    def test_http_lifecycle_replay_download_permissions_and_origin_validation(self):
        from server import make_server
        server = make_server(self.root, 0, self.accounts.path, game_runner=self.model,
            game_database=self.root / 'http-disposable-game.sqlite3')
        server.game_service.stop()
        server.game, server.game_service = self.game, self.service
        server.characters, server.world, server.admin = self.characters, self.world, self.admin
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = 'http://127.0.0.1:' + str(server.server_port)
        clients = {name: build_opener(HTTPCookieProcessor(CookieJar())) for name in ('owner', 'player', 'guest')}

        def api(path, payload=None, user='owner', method=None, headers=None):
            request_headers = {'Content-Type': 'application/json', 'Origin': base, 'X-Tiankang-Request': '1'}
            request_headers.update(headers or {})
            request = Request(base + path, json.dumps(payload).encode('utf-8') if payload is not None else None,
                request_headers, method=method)
            try:
                response = clients[user].open(request, timeout=10)
            except HTTPError as error:
                response = error
            raw = response.read()
            value = json.loads(raw.decode('utf-8')) if raw and response.headers.get_content_type() == 'application/json' else raw
            return response.code, value, response.headers

        for user, username, password in (('owner', '陆白', 'session-owner-private-password'),
                ('player', '轮次玩家', 'session-player-private-password')):
            self.assertEqual(api('/api/account/login', {'username': username, 'password': password}, user)[0], 200)
        for path in ('/api/game/replays', '/api/admin/game/sessions'):
            self.assertEqual(api(path, user='guest')[0], 401)
        for action in ('pause', 'resume', 'end'):
            self.assertEqual(api('/api/admin/game/' + action, {'requestId': 'forged-http-' + action}, 'player')[0], 403)
        self.assertEqual(api('/api/admin/game/sessions', user='player')[0], 403)
        status = self.rich_session('接口')
        identity = status['sessionId']
        self.assertEqual(api('/api/game/replays/' + identity, user='player')[0], 404)
        self.assertEqual(api('/api/admin/game/pause', {'requestId': 'http-pause-origin'}, headers={'Origin': 'https://foreign.example'})[0], 403)
        self.assertEqual(api('/api/admin/game/pause', {'requestId': 'http-real-pause'})[1]['status'], 'paused')
        self.assertEqual(api('/api/game/command', {'text': '暂停不能行动', 'requestId': 'http-paused-command'}, 'player')[0], 409)
        self.assertEqual(api('/api/admin/game/resume', {'requestId': 'http-real-resume'})[1]['status'], 'running')
        code, ended, _ = api('/api/admin/game/end', {'requestId': 'http-real-end'})
        self.assertEqual(code, 200)
        self.assertEqual(api('/api/admin/game/end', {'requestId': 'http-real-end'})[1], ended)
        code, listed, _ = api('/api/game/replays', user='player')
        self.assertEqual(code, 200)
        self.assertEqual(listed['sessions'][0]['id'], identity)
        code, replay, headers = api('/api/game/replays/' + identity, user='player')
        self.assertEqual(code, 200)
        self.assertIn('接口完整新闻正文', packed(replay))
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertEqual(api('/api/game/replays/' + identity, user='player', method='HEAD')[:2], (200, b''))
        log_path = '/api/admin/game/sessions/' + identity + '/log'
        self.assertEqual(api(log_path, user='guest')[0], 401)
        self.assertEqual(api(log_path, user='player')[0], 403)
        code, log, headers = api(log_path)
        self.assertEqual(code, 200)
        self.assertIn('attachment;', headers['Content-Disposition'])
        self.assertIn(identity + '.txt', headers['Content-Disposition'])
        self.assertEqual(headers.get_content_type(), 'text/plain')
        self.assertIn('接口完整新闻正文', log.decode('utf-8'))
        self.assertEqual(api(log_path, method='HEAD')[:2], (200, b''))
        self.assertEqual(api('/api/admin/game/sessions?q=unexpected')[0], 400)
        self.assertEqual(api('/api/admin/game/pause', method='GET')[0], 404)
        for path in ('/.accounts/accounts.sqlite3', '/game-logs/' + identity + '.json', '/game_archive.py',
                '/.accounts/game-logs/' + identity + '.json'):
            with self.subTest(path=path):
                self.assertEqual(api(path)[0], 404)


if __name__ == '__main__':
    unittest.main()
