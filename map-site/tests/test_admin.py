import copy
from http.cookiejar import CookieJar
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener

SITE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SITE))
from admin import AdminHandlerMixin, AdminStore, OPERATION_SCHEMA
from auth import AccountError, AccountHandlerMixin, AccountStore, attach_accounts
from characters import CharacterStore
from game import GameService, GameStore, TaskRetired, packed
from world import WorldStore


class AdminTests(unittest.TestCase):
    def test_usage_reads_round_receipts_after_story_tasks_are_deleted(self):
        self.game.start_game(self.owner,{'requestId':'cost-summary-start-round'})
        sid=self.game.game_status()['sessionId'];day=self.game.day()
        with self.game.connect() as db:
            for identity,state,cost,reserved in [('paid','settled',12345,50000),('failed-paid','failed',1000,50000),('unknown','unknown',None,50000),('estimate','estimated',20000,50000)]:
                db.execute("INSERT INTO model_calls(id,task_id,phase,day,state,reserved,cost,created_at,session_id) VALUES (?,?,'secretary',?,?,?,?,1,?)",(identity,'removed-'+identity,day,state,reserved,cost,sid))
            db.execute("INSERT INTO npc_portrait_calls(id,job_id,day,state,reserved,cost,created_at,session_id) VALUES ('photo','old-job',?,'settled',600000,600000,1,?)",(day,sid))
        summary=self.admin.bootstrap(self.owner)['usage']
        self.assertAlmostEqual(summary['daily']['settledCny'],.613345)
        self.assertAlmostEqual(summary['daily']['pendingCny'],.07)
        self.assertEqual(summary['daily']['pendingCount'],2)
        self.assertAlmostEqual(summary['session']['portrait']['settledCny'],.6)
        self.assertEqual(summary['session']['text']['calls'],4)
        self.assertAlmostEqual(summary['daily']['remainingCny'],200-.613345-.07)
        with self.assertRaises(AccountError):self.admin.bootstrap(self.other)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.accounts = AccountStore(self.base / 'accounts.sqlite3')
        self.owner = self.accounts.register({'username': '陆白', 'password': 'admin-test-password-A'}, 'owner')[0]
        self.other = self.accounts.register({'username': '玩家甲', 'password': 'admin-test-password-B'}, 'other')[0]
        self.catalogue = self.base / 'characters.json'
        self.catalogue.write_text(json.dumps({'schemaVersion': 1, 'characters': [{'id': 'tkc-a', 'name': '人物甲', 'hint': '设定甲', 'group': '优先写作', 'placeIds': ['tk-001']}]}), encoding='utf-8')
        data = self.base / 'data'
        data.mkdir()
        self.places = data / 'buildings.json'
        self.places.write_text(json.dumps({'schemaVersion': 1, 'buildings': [{'id': 'tk-001', 'name': '甲地', 'text': '原地点文本', 'kind': 'building', 'section': '区', 'status': 'visible', 'position': {'x': 30, 'y': 40}, 'bounds': [20, 30, 40, 50]}]}), encoding='utf-8')
        (data / 'map.json').write_text(json.dumps({'schemaVersion': 1, 'title': '全图', 'width': 100, 'height': 100, 'backgroundColor': '#ebebeb'}), encoding='utf-8')
        self.characters = CharacterStore(self.accounts, self.catalogue, self.places)
        self.profile = self.characters.save(self.other, {'characterId': 'tkc-a', 'title': '甲档案', 'text': '第一版甲档案', 'requestId': 'fixture-profile-admin'})
        self.game = GameStore(self.accounts, self.characters, self.base / 'game.sqlite3', seed_path=self.base / 'none.json')
        self.game.sync_profile_actors()
        with self.game.connect() as db:
            self.game._awaken_person(db, 'tkc-a', {'kind': 'fixture', 'id': 'admin-world-person'}, '管理员测试的既有人物')
        self.world = WorldStore(self.game, self.base)
        self.characters.places_provider = self.world.catalogue
        self.admin = AdminStore(self.game, self.world)
        self.game.admin = self.admin
        self.game.configure(self.owner, {'dailyBudgetCny': 200, 'maxCallCny': .5, 'requestId': 'fixture-admin-budget'})
        self.counter = 0

    def tearDown(self):
        self.temp.cleanup()

    def task(self, text='编辑游戏', revision=None):
        self.counter += 1
        result = self.admin.command(self.owner, {'text': text, 'requestId': 'fixture-admin-command-' + str(self.counter)})
        with self.game.connect() as db:
            db.execute("UPDATE tasks SET state='running',lease='lease-test',lease_until=? WHERE id=?", (int(time.time()) + 600, result['task']['id']))
            row = db.execute('SELECT * FROM tasks WHERE id=?', (result['task']['id'],)).fetchone()
            call_id = row['id'] + ':admin:0'
            db.execute("INSERT INTO model_calls(id,task_id,phase,day,state,reserved,cost,created_at) VALUES (?,?,'admin',?,'settled',500000,1000,?)", (call_id, row['id'], self.game.day(), int(time.time() * 1000)))
            db.execute('INSERT INTO model_call_inputs VALUES (?,?)', (call_id, packed({'context': {'contentRevision': self.world.read()['revision'] if revision is None else revision}})))
            return dict(row)

    def execute(self, operations, task=None):
        return self.admin.execute(task or self.task(), {'message': '处理结果。', 'operations': operations})

    def test_admin_identity_uses_actual_account_not_forged_username(self):
        for user in [self.other, dict(self.other, username='陆白'), {'id': 'not-real', 'username': '陆白'}, None]:
            with self.assertRaises(AccountError) as error:
                self.admin.command(user, {'text': '删除', 'requestId': 'forged-admin-command'})
            self.assertEqual(error.exception.status, 403)
        self.assertTrue(self.admin.bootstrap(self.owner)['isAdmin'])

    def test_admin_command_default_actor_is_inactive_private_and_idempotent(self):
        payload = {'text': '查看档案', 'requestId': 'repeat-admin-command'}
        first = self.admin.command(self.owner, payload)
        self.assertEqual(first, self.admin.command(self.owner, payload))
        with self.game.connect() as db:
            actor = db.execute('SELECT * FROM actors WHERE id=?', (first['task']['actorId'],)).fetchone()
            self.assertEqual((actor['active'], actor['visibility']), (0, 'admin'))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM messages WHERE channel='admin'").fetchone()[0], 1)
        self.assertFalse(any(item['id'] == actor['id'] for item in self.game.bootstrap(self.other)['characters']))
        with self.assertRaises(AccountError):
            self.admin.command(self.owner, dict(payload, text='另一命令'))

    def test_runtime_people_include_awakened_and_created_private_npcs_without_author_profiles(self):
        with self.game.connect() as db:
            db.execute("INSERT INTO actors(id,name,description,active,visibility,location_id,status,observed_status) VALUES ('npc-school','百合女校校长','主持学校事务',1,'private','tk-001','正在会客','公开旧状态')")
            db.execute("INSERT INTO metadata VALUES ('npc-source:npc-school',?)", (packed({'kind': 'player_request', 'id': 'request-school'}),))
            db.execute("INSERT INTO actors(id,character_id,name,active) VALUES ('candidate-only','candidate-only','尚未唤起的候选',0)")
            db.execute("INSERT INTO actors(id,name,active,visibility) VALUES ('admin-hidden','管理员助理',0,'admin')")
            task = self.game._new_task(db, 'tkc-a', '拜访百合女校校长', kind='player', user_id=self.other['id'])
            db.execute("UPDATE metadata SET value=? WHERE key='npc-source:npc-school'", (packed({'kind': 'player_request', 'id': task['id']}),))
            before = [tuple(row) for row in db.execute('SELECT * FROM actors ORDER BY id')]
        result = self.admin.actors(self.owner)
        self.assertEqual({row['id'] for row in result['actors']}, {'tkc-a', 'npc-school'})
        detail = self.admin.actor(self.owner, 'npc-school')['actor']
        self.assertEqual((detail['locationId'], detail['locationName'], detail['status']), ('tk-001', '甲地', '正在会客'))
        self.assertEqual((detail['kind'], detail['visibility'], detail['origin']['text']), ('npc', 'private', '拜访百合女校校长'))
        self.assertEqual(self.admin.bootstrap(self.owner)['stats']['actors'], 2)
        with self.game.connect() as db:
            self.assertEqual(before, [tuple(row) for row in db.execute('SELECT * FROM actors ORDER BY id')])
        self.assertEqual(self.admin.actors(self.owner, {'q': '女校', 'kind': 'npc', 'active': 'true'})['actors'][0]['id'], 'npc-school')
        self.assertFalse(self.admin.actors(self.owner, {'kind': 'player'})['actors'])
        with self.assertRaises(AccountError) as error:
            self.admin.actor(self.owner, 'candidate-only')
        self.assertEqual(error.exception.status, 404)

    def test_runtime_people_refresh_after_awakening_and_preserve_disabled_identity(self):
        with self.game.connect() as db:
            db.execute("UPDATE actors SET active=0 WHERE id='tkc-a'")
        actor = self.admin.actor(self.owner, 'tkc-a')['actor']
        self.assertFalse(actor['active'])
        self.assertEqual(actor['origin']['reason'], '管理员测试的既有人物')
        self.assertEqual(len(self.admin.actors(self.owner, {'active': 'false'})['actors']), 1)
        with self.game.connect() as db:
            self.game._awaken_person(db, 'tkc-a', {'kind': 'fixture', 'id': 'again'}, '再次登场')
            db.execute('INSERT INTO players(user_id,actor_id) VALUES (?,?)', (self.other['id'], 'tkc-a'))
        result = self.admin.actors(self.owner, {'kind': 'player', 'active': 'true'})['actors']
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['player']['name'], '玩家甲')
        self.assertTrue(self.admin.actor(self.owner, 'tkc-a')['actor']['active'])

    def test_runtime_people_require_real_admin_and_reject_invalid_filters(self):
        for user in (None, self.other, dict(self.other, username='陆白')):
            for method, argument in ((self.admin.actors, {}), (self.admin.actor, 'tkc-a')):
                with self.assertRaises(AccountError) as error:
                    method(user, argument)
                self.assertEqual(error.exception.status, 403)
        for query in ({'active': 'maybe'}, {'kind': 'all'}, {'q': 5}, {'sql': 'SELECT'}, {'q': 'a' * 201}):
            with self.assertRaises(AccountError):
                self.admin.actors(self.owner, query)
        for identity in ('missing', 'admin-hidden'):
            with self.assertRaises(AccountError) as error:
                self.admin.actor(self.owner, identity)
            self.assertEqual(error.exception.status, 404)

    def test_admin_context_all_archives_scope_schema_and_content_revision_are_separate(self):
        task = self.task()
        context, history = self.admin.context(task)
        self.assertEqual(len(context['adminSessionScope']), 64)
        self.assertEqual(set(context['adminOperationTypes']), set(OPERATION_SCHEMA))
        self.assertEqual(context['contentRevision'], 0)
        self.assertEqual(context['adminArchive']['characters'][0]['profiles'][0]['id'], self.profile['id'])
        self.assertIn('rect', context['adminOperationSchema']['place_delete']['optional'])
        self.assertIn('map_draw', context['adminOperationSchema'])
        self.assertFalse(history)
        measured = {key: value for key, value in context.items() if key not in ('adminArchive', 'adminOperationSchema')}
        self.assertLess(len(packed(measured).encode()), 120 * 1024)
        self.assertNotIn('input', context['adminArchive']['runs'][0])
        with self.assertRaises(AccountError):
            self.admin.context(dict(task, user_id=self.other['id']))

    def test_admin_can_edit_review_delete_any_authors_profile_and_create_character(self):
        edited = self.execute([{'type': 'profile_edit', 'id': self.profile['id'], 'revision': 1, 'title': '新标题', 'text': '完整新版甲档案'}])['results'][0]['result']
        self.assertEqual((edited['title'], edited['text'], edited['revision']), ('新标题', '完整新版甲档案', 2))
        self.assertEqual(edited['review']['status'], 'pending')
        reviewed = self.execute([{'type': 'profile_review', 'id': self.profile['id'], 'revision': 2, 'approved': True, 'reason': '采用此档'}])['results'][0]['result']
        self.assertTrue(reviewed['review']['effective'])
        created = self.execute([{'type': 'character_create', 'name': '人物乙', 'title': '乙档案', 'text': '管理员新写人物乙'}])['results'][0]['result']
        self.assertTrue(created['characterId'].startswith('custom-'))
        result = self.execute([{'type': 'profile_delete', 'id': self.profile['id'], 'revision': 2}])
        self.assertTrue(result['results'][0]['result']['deleted'])
        self.assertEqual(self.characters.admin_profiles(self.owner)['characters'][0]['profileCount'], 0)

    def test_world_edits_one_atomic_batch_and_idempotent_recovery_with_exact_version(self):
        task = self.task()
        operations = [{'type': 'place_delete', 'id': 'tk-001', 'eraseMap': True, 'rect': [10, 10, 30, 30], 'color': '#fff'}, {'type': 'budget_set', 'dailyBudgetCny': 199, 'maxCallCny': .5}, {'type': 'map_draw', 'object': {'id': 'label', 'kind': 'text', 'x': 20, 'y': 20, 'text': '新字', 'color': '#123'}}]
        first = self.execute(operations, task)
        second = self.execute(operations, task)
        self.assertEqual(first, second)
        self.assertEqual(self.world.read()['revision'], 1)
        self.assertEqual(self.world.read()['places'][0]['status'], 'deleted')
        self.assertEqual(len(self.world.read()['edits']), 2)
        with self.game.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM world_audit WHERE revision=1').fetchone()[0], 2)
        self.assertEqual(self.game.config()['dailyBudgetCny'], 199)
        with self.assertRaises(AccountError):
            self.execute([{'type': 'map_clear'}], task)

    def test_stale_world_or_profile_does_not_overwrite_newer_content(self):
        task = self.task()
        self.world.update(self.owner, [{'type': 'place_edit', 'id': 'tk-001', 'patch': {'text': '其他人新写'}}], 0, 'concurrent-world-update')
        with self.assertRaises(AccountError) as error:
            self.execute([{'type': 'place_delete', 'id': 'tk-001'}], task)
        self.assertEqual(error.exception.status, 409)
        self.assertEqual(self.world.read()['places'][0]['text'], '其他人新写')
        self.assertEqual(self.world.read()['places'][0]['status'], 'visible')
        with self.assertRaises(AccountError):
            self.execute([{'type': 'profile_review', 'id': self.profile['id'], 'revision': 99, 'approved': True}])

    def test_atomic_world_batch_rejects_all_if_any_drawing_invalid(self):
        with self.assertRaises(AccountError):
            self.execute([{'type': 'place_delete', 'id': 'tk-001'}, {'type': 'map_draw', 'object': {'kind': 'text', 'x': 900, 'y': 10, 'text': '无效'}}])
        self.assertEqual(self.world.read()['revision'], 0)
        self.assertEqual(self.world.read()['places'][0]['status'], 'visible')

    def test_execution_refuses_cancelled_or_wrong_lease_and_unknown_schema(self):
        task = self.task()
        with self.assertRaises(TaskRetired):
            self.execute([{'type': 'map_clear'}], dict(task, lease='wrong-lease'))
        for operation in [{'type': 'shell', 'command': 'whoami'}, {'type': 'map_clear', 'unexpected': 1}, {'type': 'profile_delete', 'id': self.profile['id']}]:
            with self.assertRaises(AccountError):
                self.execute([operation], task)
        with self.game.connect() as db:
            db.execute("UPDATE tasks SET state='rejected',lease=NULL WHERE id=?", (task['id'],))
        with self.assertRaises(TaskRetired):
            self.execute([{'type': 'map_clear'}], task)

    def test_actor_model_expenses_and_cancellation_have_durable_exact_edits(self):
        target = self.task('待取消任务')
        result = self.execute([{'type': 'actor_edit', 'id': 'tkc-a', 'revision': 0, 'patch': {'name': '新称呼', 'status': '暂停', 'description': '新资料', 'locationId': 'tk-001', 'active': True}}, {'type': 'budget_set', 'dailyBudgetCny': 200, 'maxCallCny': .4}, {'type': 'task_cancel', 'id': target['id'], 'reason': '停止本次任务'}])
        self.assertEqual(len(result['results']), 3)
        with self.game.connect() as db:
            self.assertEqual(db.execute('SELECT name FROM actors WHERE id=?', ('tkc-a',)).fetchone()[0], '新称呼')
            target = db.execute('SELECT * FROM tasks WHERE id=?', (target['id'],)).fetchone()
            self.assertEqual((target['state'], target['lease']), ('rejected', None))
        self.assertEqual(self.game.config()['maxCallCny'], .4)

    def test_partial_nonworld_result_is_explicit_and_recovery_does_not_repeat_first_group(self):
        task = self.task()
        operations = [{'type': 'profile_edit', 'id': self.profile['id'], 'revision': 1, 'text': '已保存修改'}, {'type': 'profile_review', 'id': self.profile['id'], 'revision': 99, 'approved': True}]
        for _ in range(2):
            with self.assertRaisesRegex(AccountError, '前1组操作已保存'):
                self.execute(operations, task)
        current = self.characters.admin_profiles(self.owner)['profiles'][0]
        self.assertEqual((current['text'], current['revision']), ('已保存修改', 2))

    def test_real_game_service_admin_chain_persists_input_log_and_only_admin_channel(self):
        seen = []
        def model(role, actor, task, context, history):
            seen.append((role, actor, copy.deepcopy(context)))
            return {'output': {'message': '已提交删除甲地的操作。', 'operations': [{'type': 'place_delete', 'id': 'tk-001'}]}, 'usage': {'costCny': .001, 'inputTokens': 10, 'outputTokens': 10}, 'model': 'fixture'}
        result = self.admin.command(self.owner, {'text': '删除甲地', 'requestId': 'service-admin-command'})
        service = GameService(self.game, model)
        self.assertEqual(service.run_once(1), 1)
        self.assertEqual(seen[0][0], 'admin')
        self.assertEqual(self.world.read()['places'][0]['status'], 'deleted')
        tasks = self.admin.tasks(self.owner)
        self.assertEqual(tasks['tasks'][0]['state'], 'completed')
        self.assertEqual([row['role'] for row in tasks['messages']], ['user', 'assistant'])
        runs = self.admin.runs(self.owner)['runs']
        self.assertEqual(runs[0]['role'], 'admin')
        record = self.admin.run(self.owner, runs[0]['id'])
        self.assertEqual(record['input']['context']['contentRevision'], 0)
        self.assertEqual(record['task']['id'], result['task']['id'])
        self.assertEqual(record['execution'][0]['state'], 'completed')
        self.assertFalse(self.game.tasks(self.other))

    def test_run_queries_filter_and_paginate_without_losing_same_timestamp(self):
        task = self.task()
        with self.game.connect() as db:
            for index in range(105):
                db.execute("INSERT INTO model_calls(id,task_id,phase,day,state,reserved,cost,created_at) VALUES (?,?,?,?,'settled',100,10,1)", ('call-' + str(index), task['id'], 'news_write' if index % 2 else 'secretary_receive', self.game.day()))
        first = self.admin.runs(self.owner)
        self.assertEqual(len(first['runs']), 100)
        second = self.admin.runs(self.owner, {'before': first['nextCursor']})
        self.assertEqual(len(second['runs']), 6)
        self.assertFalse({row['id'] for row in first['runs']} & {row['id'] for row in second['runs']})
        self.assertTrue(all(row['role'] == 'news' for row in self.admin.runs(self.owner, {'role': 'news'})['runs']))
        self.assertEqual(len(self.admin.runs(self.owner, {'q': 'call-104'})['runs']), 1)
        for filters in [{'before': 'not-a-number'}, {'sql': 'SELECT 1'}]:
            with self.assertRaises(AccountError):
                self.admin.runs(self.owner, filters)

    def test_director_decisions_retry_news_edit_delete_and_world_restore(self):
        self.game.start_game(self.owner, {'requestId': 'fixture-start-director-decision'})
        decision = self.task('待裁定')
        retry = self.task('失败指令')
        event_task = self.task('已发生事件')
        with self.game.connect() as db:
            db.execute("UPDATE tasks SET state='awaiting_admin',lease=NULL WHERE id=?", (decision['id'],))
            db.execute("UPDATE tasks SET state='failed',lease=NULL WHERE id=?", (retry['id'],))
            db.execute('INSERT INTO events(id,task_id,actor_id,summary,visibility,participants,related,mutations,world_revision,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)', ('event-fixture', event_task['id'], 'tkc-a', '营业状态改变', 'public', '[]', '[]', '[]', 1, 1))
            db.execute('INSERT INTO news(event_id,title,body,visibility,participants,created_at) VALUES (?,?,?,?,?,?)', ('event-fixture', '', '原新闻', 'public', '[]', 1))
        results = self.execute([{'type': 'task_decide', 'id': decision['id'], 'approved': False, 'reason': '不采用'}, {'type': 'task_retry', 'id': retry['id'], 'reason': '重新处理'}, {'type': 'news_edit', 'id': 'event-fixture', 'revision': 0, 'patch': {'title': '', 'body': '改后的新闻'}}])['results']
        self.assertEqual(results[0]['result']['task']['state'], 'rejected')
        self.assertEqual(results[1]['result']['task']['state'], 'queued')
        self.assertEqual(results[2]['result']['body'], '改后的新闻')
        self.assertTrue(self.execute([{'type': 'news_delete', 'id': 'event-fixture', 'revision': 1}])['results'][0]['result']['deleted'])
        self.execute([{'type': 'place_delete', 'id': 'tk-001'}])
        restored = self.execute([{'type': 'restore_snapshot', 'revision': 0}])
        self.assertEqual(restored['results'][0]['result']['revision'], 2)
        self.assertEqual(self.world.read()['places'][0]['status'], 'visible')
        self.assertEqual(self.world.read()['revision'], 2)

    def test_dialogue_archive_preserves_full_player_replies_admin_identity_and_legacy(self):
        content = '原始长指令\n' + '正文' * 9000 + '<img src=x onerror=alert(1)>'
        with self.game.connect() as db:
            task = self.game._new_task(db, 'tkc-a', content, 'command', self.other['id'])
            self.game._message(db, 'tkc-a', 'player', content, [], task['id'], 'secretary', self.other['id'])
            self.game._message(db, 'tkc-a', 'secretary', '已收到，按档案处理。', [], task['id'], 'secretary', self.other['id'])
            legacy = self.game._new_task(db, 'tkc-a', '旧版完整指令', 'command', self.other['id'])
            self.game._message(db, 'tkc-a', 'player', '旧版完整指令', [], legacy['id'], 'legacy')
            self.game._message(db, 'tkc-a', 'secretary', '旧版完整回应', [], legacy['id'], 'legacy')
        admin_task = self.admin.command(self.owner, {'text': '管理员原始指令', 'requestId': 'admin-dialogue-command'})['task']
        with self.game.connect() as db:
            self.game._message(db, admin_task['actorId'], 'assistant', '管理员指令已完成。', [], admin_task['id'], 'admin', self.owner['id'])
        listing = self.admin.dialogues(self.owner)['dialogues']
        self.assertEqual(len(listing), 2)
        thread = next(row for row in listing if '玩家甲' in row['title'])
        detail = self.admin.dialogue(self.owner, thread['id'])
        self.assertEqual([row['text'] for row in detail['messages']], [content, '已收到，按档案处理。', '旧版完整指令', '旧版完整回应'])
        self.assertEqual(detail['messages'][1]['replyTo'], detail['messages'][0]['id'])
        self.assertEqual(detail['messages'][0]['sender']['type'], 'player')
        self.assertEqual(detail['messages'][0]['recipient']['type'], 'agent')
        self.assertEqual(len(self.admin.dialogues(self.owner, {'q': '旧版完整回应'})['dialogues']), 1)
        self.assertEqual(len(self.admin.dialogues(self.owner, {'q': '玩家甲'})['dialogues']), 1)
        admin_thread = self.admin.dialogue(self.owner, next(row for row in listing if '陆白' in row['title'])['id'])
        self.assertEqual([row['text'] for row in admin_thread['messages']], ['管理员原始指令', '管理员指令已完成。'])
        self.assertEqual(admin_thread['messages'][1]['sender']['name'], '管理员 Agent')
        for user in [None, self.other, dict(self.other, username='陆白'), {'id': 'forged', 'username': '陆白'}]:
            for action in (lambda: self.admin.dialogues(user), lambda: self.admin.dialogue(user, thread['id'])):
                with self.assertRaises(AccountError) as error:
                    action()
                self.assertEqual(error.exception.status, 403)

    def test_direct_and_agent_communications_keep_sender_recipient_full_content_and_reply_links(self):
        with self.game.connect() as db:
            db.execute("INSERT INTO actors(id,name,description,visibility) VALUES ('tkc-b','人物乙','','public')")
            db.execute("INSERT INTO actors(id,name,description,visibility) VALUES ('tkc-player','玩家人物','','public')")
            task = self.game._new_task(db, 'tkc-a', '对话', 'direct_dialogue', self.other['id'])
            first = db.execute('INSERT INTO direct_messages(sender_actor_id,recipient_actor_id,sender_user_id,text,created_at,delivery_task_id) VALUES (?,?,?,?,?,?)', ('tkc-player', 'tkc-a', self.other['id'], '玩家原话', 1, task['id'])).lastrowid
            db.execute('INSERT INTO direct_messages(sender_actor_id,recipient_actor_id,text,created_at,response_to) VALUES (?,?,?,?,?)', ('tkc-a', 'tkc-player', '人物真实回应', 2, first))
            db.execute('INSERT INTO direct_messages(sender_actor_id,recipient_actor_id,text,created_at,source_task_id) VALUES (?,?,?,?,?)', ('tkc-a', 'tkc-b', 'Agent主动原话', 3, task['id']))
            db.execute('''INSERT INTO communications(id,sender_actor_id,recipient_actor_id,text,dedupe_key,source_task_id,delivery_task_id,state,created_at) VALUES ('c1','tkc-a','tkc-b','Agent完整要求','c1',?,'delivery','delivered',4)''', (task['id'],))
            db.execute('''INSERT INTO communications(id,sender_actor_id,recipient_actor_id,text,dedupe_key,source_task_id,delivery_task_id,state,created_at) VALUES ('c2','tkc-b','tkc-a','Agent完整回应','c2','delivery','reply','delivered',5)''')
        player = self.admin.dialogues(self.owner)['dialogues']
        detail = self.admin.dialogue(self.owner, player[0]['id'])
        self.assertEqual([row['text'] for row in detail['messages']], ['玩家原话', '人物真实回应'])
        self.assertEqual(detail['messages'][1]['replyTo'], 'direct:' + str(first))
        agents = self.admin.dialogues(self.owner, {'kind': 'agents'})['dialogues']
        self.assertEqual(len(agents), 2)
        communication = self.admin.dialogue(self.owner, next(row for row in agents if row['messageCount'] == 2)['id'])
        self.assertEqual([row['text'] for row in communication['messages']], ['Agent完整要求', 'Agent完整回应'])
        self.assertEqual(communication['messages'][1]['replyTo'], 'communication:c1')
        self.assertEqual([row['sender']['name'] for row in communication['messages']], ['人物甲', '人物乙'])

    def test_agent_handoffs_preserve_proposal_verdict_draft_and_unanswered_failure(self):
        with self.game.connect() as db:
            task = self.game._new_task(db, 'tkc-a', '原始任务', 'command', self.other['id'])
            proposal = {'summary': '调查原始账目', 'mutations': [{'type': 'status', 'value': '调查'}]}
            draft = {'title': '原新闻标题', 'body': '完整新闻正文'}
            entries = [('s', 'secretary', {'message': '收到'}, {}),
                       ('a', 'action_review', {'approved': True, 'reason': '总导演真实裁决', 'proposal': proposal}, {'task': {'proposal': proposal}}),
                       ('n', 'news_write', draft, {'context': {'event': {'summary': '已经发生的原事件'}}}),
                       ('r', 'news_review', {'approved': True, 'reason': '新闻裁决'}, {'task': {'draft': draft}}),
                       ('f', 'action_review', None, {'task': {'proposal': {'summary': '失败调用原始提案'}}})]
            for index, (identity, phase, output, payload) in enumerate(entries):
                db.execute('INSERT INTO model_calls(id,task_id,phase,day,state,reserved,cost,output,error,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)',
                           (identity, task['id'], phase, self.game.day(), 'failed' if output is None else 'settled', 1, 0, packed(output) if output is not None else None, 'fixture_failure' if output is None else '', index + 1))
                db.execute('INSERT INTO model_call_inputs VALUES (?,?)', (identity, packed(payload)))
        thread = self.admin.dialogues(self.owner, {'kind': 'agents'})['dialogues'][0]
        detail = self.admin.dialogue(self.owner, thread['id'])
        self.assertEqual(len(detail['messages']), 7)
        self.assertEqual(detail['messages'][0]['data'], proposal)
        self.assertEqual(detail['messages'][0]['sender']['name'], '人物甲的秘书 Agent')
        self.assertEqual(detail['messages'][1]['text'], '总导演真实裁决')
        self.assertEqual(detail['messages'][2]['recipient']['name'], '新闻 Agent')
        self.assertEqual(detail['messages'][4]['data'], draft)
        self.assertEqual(detail['messages'][-1]['data']['summary'], '失败调用原始提案')
        self.assertFalse(any(row.get('replyTo') == 'call-input:f' for row in detail['messages']))
        self.assertEqual(len(detail['runs']), 5)
        self.assertEqual(self.admin.run(self.owner, 'a')['input']['task']['proposal'], proposal)
        self.assertEqual(len(self.admin.dialogues(self.owner, {'kind': 'agents', 'q': '总导演真实裁决'})['dialogues']), 1)

    def test_player_direct_threads_keep_historical_claimants_of_same_actor_separate(self):
        with self.game.connect() as db:
            db.execute("INSERT INTO actors(id,name,description,visibility) VALUES ('tkc-shared','共同角色','','public')")
            for index, user in enumerate((self.other, self.owner)):
                task = self.game._new_task(db, 'tkc-a', '对话', 'direct_dialogue', user['id'])
                original = db.execute('INSERT INTO direct_messages(sender_actor_id,recipient_actor_id,sender_user_id,text,created_at,delivery_task_id) VALUES (?,?,?,?,?,?)',
                                      ('tkc-shared', 'tkc-a', user['id'], user['username'] + '的原话', index * 2 + 1, task['id'])).lastrowid
                db.execute('INSERT INTO direct_messages(sender_actor_id,recipient_actor_id,text,created_at,response_to) VALUES (?,?,?,?,?)',
                           ('tkc-a', 'tkc-shared', user['username'] + '收到的回应', index * 2 + 2, original))
        threads = self.admin.dialogues(self.owner)['dialogues']
        self.assertEqual(len(threads), 2)
        seen_users = set()
        for thread in threads:
            detail = self.admin.dialogue(self.owner, thread['id'])
            self.assertEqual(len(detail['messages']), 2)
            player = detail['messages'][0]['sender']
            self.assertEqual(player['actorId'], 'tkc-shared')
            seen_users.add(player['userId'])
            self.assertEqual(detail['messages'][1]['recipient']['id'], player['id'])
            self.assertIn(player['userId'], player['id'])
            self.assertEqual(detail['messages'][1]['replyTo'], detail['messages'][0]['id'])
        self.assertEqual(seen_users, {self.owner['id'], self.other['id']})

    def test_dialogue_pagination_never_drops_same_timestamp_or_truncates_long_threads(self):
        with self.game.connect() as db:
            for index in range(105):
                actor_id = 'fixture-actor-' + str(index)
                db.execute('INSERT INTO actors(id,name,description) VALUES (?,?,?)', (actor_id, '人物' + str(index), ''))
                task = self.game._new_task(db, actor_id, '完整问题', 'command', self.other['id'])
                self.game._message(db, actor_id, 'player', '完整问题', [], task['id'], 'secretary', self.other['id'])
            db.execute('UPDATE messages SET created_at=10')
            for index in range(120):
                task = self.game._new_task(db, 'fixture-actor-0', '更多消息', 'command', self.other['id'])
                self.game._message(db, 'fixture-actor-0', 'player', '原始消息' + str(index), [], task['id'], 'secretary', self.other['id'])
        seen, filters = [], {}
        while True:
            page = self.admin.dialogues(self.owner, filters)
            seen.extend(row['id'] for row in page['dialogues'])
            if not page['nextCursor']:
                break
            filters['before'] = page['nextCursor']
        self.assertEqual((len(seen), len(set(seen))), (105, 105))
        thread = self.admin.dialogues(self.owner, {'q': '原始消息119'})['dialogues'][0]
        messages = self.admin.dialogue(self.owner, thread['id'])['messages']
        self.assertEqual(len(messages), 121)
        self.assertEqual(messages[-1]['text'], '原始消息119')
        self.assertEqual([row['createdAt'] for row in messages], sorted(row['createdAt'] for row in messages))
        for filters in ({'kind': 'invalid'}, {'before': 'bad'}, {'sql': 'SELECT'}, {'q': 1}):
            with self.assertRaises(AccountError):
                self.admin.dialogues(self.owner, filters)
        with self.assertRaises(AccountError) as error:
            self.admin.dialogue(self.owner, 'missing')
        self.assertEqual(error.exception.status, 404)

    def test_admin_agent_has_no_numeric_world_resource_operation_or_archive(self):
        self.assertNotIn('resource_set', OPERATION_SCHEMA)
        context, _ = self.admin.context(self.task())
        self.assertNotIn('resources', context['adminArchive'])
        with self.assertRaises(AccountError):
            self.execute([{'type': 'resource_set', 'actorId': 'tkc-a', 'resource': '现金', 'balance': 1, 'reason': '登记'}])

    def test_crash_after_atomic_world_commit_recovers_via_persistent_request_id(self):
        task = self.task()
        original = self.world.update
        def interrupted(*args, **kwargs):
            original(*args, **kwargs)
            raise RuntimeError('simulated interruption after commit')
        self.world.update = interrupted
        operations = [{'type': 'place_delete', 'id': 'tk-001'}]
        with self.assertRaises(RuntimeError):
            self.execute(operations, task)
        self.world.update = original
        self.execute(operations, task)
        self.assertEqual(self.world.read()['revision'], 1)
        with self.game.connect() as db:
            self.assertEqual(db.execute('SELECT state FROM admin_operation_journal WHERE task_id=?', (task['id'],)).fetchone()[0], 'completed')

    def test_completed_operations_use_engine_receipt_not_model_pending_or_boundary_prose(self):
        task = self.task()
        result = self.admin.execute(task, {'message': '已提交地点 tk-001 的description修改，不动其他字段；操作待引擎验证执行。', 'operations': [{'type': 'place_edit', 'id': 'tk-001', 'patch': {'text': '管理员新正文'}}, {'type': 'map_draw', 'object': {'kind': 'text', 'x': 15, 'y': 15, 'text': '甲'}}, {'type': 'map_draw', 'object': {'kind': 'text', 'x': 30, 'y': 15, 'text': '乙'}}]})
        self.assertEqual(result['message'], '已修改甲地的地点正文；已更新地图。')
        self.assertEqual(len(result['results']), 3)
        deleted = self.execute([{'type': 'place_delete', 'id': 'tk-001', 'eraseMap': True}])
        self.assertEqual(deleted['message'], '已删除甲地及底图图形和印字。')
        self.execute([{'type': 'place_restore', 'id': 'tk-001'}])
        self.assertEqual(self.execute([{'type': 'place_delete', 'id': 'tk-001', 'eraseMap': False}])['message'], '已删除甲地。')
        chat = self.admin.execute(self.task('只问问题'), {'message': '有一份档案等待审核。', 'operations': []})
        self.assertEqual(chat['message'], '有一份档案等待审核。')


class Handler(AdminHandlerMixin, AccountHandlerMixin, BaseHTTPRequestHandler):
    def do_GET(self):
        if not self.handle_admin() and not self.handle_account():
            self.send_error(404)
    def do_POST(self):
        self.do_GET()
    def log_message(self, *_):
        pass


class AdminHTTPTests(unittest.TestCase):
    setUp = AdminTests.setUp
    tearDown = AdminTests.tearDown
    def test_http_auth_admin_gate_csrf_world_read_and_profile_review(self):
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        attach_accounts(server, self.accounts.path)
        server.accounts, server.admin, server.world = self.accounts, self.admin, self.world
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = 'http://127.0.0.1:' + str(server.server_port)
        def browser(username):
            opener = build_opener(HTTPCookieProcessor(CookieJar()))
            password = 'admin-test-password-A' if username == '陆白' else 'admin-test-password-B'
            request = Request(base + '/api/account/login', data=json.dumps({'username': username, 'password': password}).encode(), headers={'Origin': base, 'X-Tiankang-Request': '1', 'Content-Type': 'application/json'})
            opener.open(request).read()
            return opener
        try:
            with self.assertRaises(HTTPError) as error:
                build_opener().open(base + '/api/admin/bootstrap')
            self.assertEqual(error.exception.code, 401)
            other = browser('玩家甲')
            with self.assertRaises(HTTPError) as error:
                other.open(base + '/api/admin/bootstrap')
            self.assertEqual(error.exception.code, 403)
            self.assertEqual(json.load(other.open(base + '/api/world/map'))['revision'], 0)
            owner = browser('陆白')
            self.assertTrue(json.load(owner.open(base + '/api/admin/bootstrap'))['isAdmin'])
            self.assertEqual(json.load(owner.open(base + '/api/admin/actors'))['actors'][0]['id'], 'tkc-a')
            self.assertEqual(json.load(owner.open(base + '/api/admin/actors/tkc-a'))['actor']['origin']['reason'], '管理员测试的既有人物')
            for opener, status in ((build_opener(), 401), (other, 403)):
                for route in ('/api/admin/actors', '/api/admin/actors/tkc-a'):
                    with self.assertRaises(HTTPError) as error:
                        opener.open(base + route)
                    self.assertEqual(error.exception.code, status)
            payload = {'revision': 1, 'approved': True, 'reason': '采用', 'requestId': 'http-admin-profile-review'}
            with self.assertRaises(HTTPError) as error:
                owner.open(Request(base + '/api/admin/profiles/' + self.profile['id'] + '/review', data=json.dumps(payload).encode(), headers={'Content-Type': 'application/json'}))
            self.assertEqual(error.exception.code, 403)
            request = Request(base + '/api/admin/profiles/' + self.profile['id'] + '/review', data=json.dumps(payload).encode(), headers={'Content-Type': 'application/json', 'Origin': base, 'X-Tiankang-Request': '1'})
            self.assertTrue(json.load(owner.open(request))['profile']['review']['effective'])
            payload = {'expectedRevision': 0, 'requestId': 'http-place-edit-request', 'patch': {'text': 'HTTP修改'}}
            request = Request(base + '/api/admin/places/tk-001', data=json.dumps(payload).encode(), headers={'Content-Type': 'application/json', 'Origin': base, 'X-Tiankang-Request': '1'})
            self.assertEqual(json.load(owner.open(request))['revision'], 1)
            self.assertEqual(json.load(other.open(base + '/api/world/buildings'))['buildings'][0]['text'], 'HTTP修改')
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == '__main__':
    unittest.main()
