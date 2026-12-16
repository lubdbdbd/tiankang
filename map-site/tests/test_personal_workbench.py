"""Personal secretary persistence, bounded delegated work and round news."""
import base64
import copy
import struct
import unittest
import zlib

import test_game as fixture
from game import AccountError, packed


def photo():
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff)
    raw = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 6, 0, 0, 0))
    return 'data:image/png;base64,' + base64.b64encode(raw + chunk(b'IDAT', zlib.compress(b'\x00\x22\x44\x66\xff')) + chunk(b'IEND', b'')).decode()


class PersonalWorkbenchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.GameTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        fixture.GameTests.tearDownClass.__func__(cls)

    setUp = fixture.GameTests.setUp
    tearDown = fixture.GameTests.tearDown
    budget = fixture.GameTests.budget
    command = fixture.GameTests.command
    task = fixture.GameTests.task
    drain = fixture.GameTests.drain
    count = fixture.GameTests.count
    model = fixture.GameTests.model

    def save(self, who=None, prompt='你叫小兰，说话爽快，称呼我先生。', image=None, request='personal-profile-save'):
        who = who or self.a
        revision = self.store.secretary(who)['revision']
        return self.store.secretary(who, dict(prompt=prompt, photo=image, revision=revision, requestId=request))

    def test_private_profile_is_persistent_and_idempotent(self):
        before = self.store.secretary(self.a)
        self.assertFalse(before['configured'])
        profile = self.save(image=photo())
        self.assertTrue(profile['configured'])
        self.assertEqual(profile['confirmedSessionId'], self.store.game_status()['sessionId'])
        payload = dict(prompt=profile['prompt'], photo=photo(), revision=0, requestId='personal-profile-save')
        self.assertEqual(self.store.secretary(self.a, payload), profile)
        self.assertEqual(self.store.secretary(self.a)['revision'], 1)
        self.assertFalse(self.store.secretary(self.b)['configured'])
        self.assertNotIn('小兰', packed(self.store.bootstrap(self.b)))
        with self.assertRaises(AccountError) as failure:
            self.store.secretary_portrait(self.b)
        self.assertEqual(failure.exception.status, 404)
        self.assertTrue(self.store.secretary_portrait(self.a).startswith(b'\x89PNG'))
        with self.store.connect() as db:
            settings = db.execute('SELECT settings FROM secretaries WHERE user_id=?', (self.a['id'],)).fetchone()[0]
            self.assertNotIn('base64', settings)
            self.assertLess(len(settings), 1000)

    def test_stale_profile_and_foreign_fields_do_not_overwrite(self):
        profile = self.save()
        for change in ({'revision': 0}, {'userId': self.b['id']}):
            payload = dict(prompt='不要覆盖我', photo=None, revision=1, requestId='stale-profile-write')
            payload.update(change)
            with self.assertRaises(AccountError):
                self.store.secretary(self.a, payload)
            self.assertEqual(self.store.secretary(self.a), profile)

    def test_photo_kept_by_chat_preferences_and_removed_on_request(self):
        profile = self.save(image=photo())
        original = self.store.secretary_portrait(self.a)
        with self.store.connect() as db:
            self.store._save_secretary_prompt(db, self.a['id'], '以后更简短，仍然叫小兰。', 'personal-chat-update')
        self.assertEqual(self.store.secretary_portrait(self.a), original)
        self.assertIn('小兰', self.store.secretary(self.a)['prompt'])
        self.save(prompt='我还是小兰。', image='keep', request='profile-keep-photo')
        self.assertEqual(self.store.secretary_portrait(self.a), original)
        self.save(image=None, request='profile-delete-photo')
        with self.assertRaises(AccountError):
            self.store.secretary_portrait(self.a)

    def test_secretary_survives_end_and_next_round_requires_confirmation(self):
        profile = self.save(image=photo())
        self.store.end_game(self.owner, {'requestId': 'personal-round-end'})
        self.assertEqual(self.store.secretary(self.a), profile)
        self.assertTrue(self.store.secretary_portrait(self.a))
        game = self.store.start_game(self.owner, {'requestId': 'personal-next-round'})
        self.assertNotEqual(profile['confirmedSessionId'], game['sessionId'])
        updated = self.save(prompt=profile['prompt'], image='keep', request='profile-next-round-confirm')
        self.assertEqual(updated['confirmedSessionId'], game['sessionId'])
        self.store.end_game(self.owner, {'requestId': 'personal-next-round-end'})

    def test_round_numbers_do_not_use_autoincrement_or_change_with_cursor(self):
        self.budget()
        first = self.command('第一条新闻', request='round-news-one')
        self.drain()
        prior = self.store.news(self.a)[0]['id']
        self.store.end_game(self.owner, {'requestId': 'news-round-end'})
        self.store.start_game(self.owner, {'requestId': 'news-next-round'})
        self.store.join(self.a, {'characterId': 'tkc-a', 'requestId': 'news-round-rejoin-aaaaaaaa'})
        self.command('另一局第一条', request='round-news-two')
        self.drain()
        news = self.store.news(self.a)
        self.assertGreater(news[0]['id'], prior)
        self.assertEqual(news[0]['number'], 1)
        self.command('另一局第二条', request='round-news-three')
        self.drain()
        after = self.store.news(self.a, news[0]['id'])
        self.assertEqual([item['number'] for item in after], [2])
        self.assertEqual([item['number'] for item in self.store.news(self.a)], [1, 2])

    def delegated_model(self, fail_report=False, refuse=False):
        base = self.model
        calls = []
        def run(role, actor, task, context, history):
            calls.append((task['phase'], copy.deepcopy(context)))
            if task['phase'] == 'npc_consult':
                self.assertEqual(actor, 'tkc-npc')
                self.assertNotIn('secretaryPrompt', context)
                self.assertNotIn('readArchive', context)
                output = {'stance': 'accept', 'message': '好，我来协助宣传。', 'terms': [], 'reason': ''}
                return {'output': output, 'usage': {'inputTokens': 10, 'outputTokens': 10, 'costCny': 0.01}, 'model': 'test'}
            if task['phase'] == 'secretary_report':
                self.assertIn('小兰', context['secretaryPrompt'])
                self.assertNotIn('readArchive', context)
                if fail_report:
                    raise RuntimeError('report unavailable')
                text = '先生，这次对方没有答应，得换个办法。' if context['result'].get('state') else '先生，谈妥了！记者已经答应协助宣传，我把通常准备也一并办好了。'
                return {'output': {'message': text}, 'usage': {'inputTokens': 10, 'outputTokens': 10, 'costCny': 0.01}, 'model': 'test'}
            response = base(role, actor, task, context, history)
            if task['phase'] == 'secretary':
                response['output']['proposal']['visibility']='private'
                response['output']['proposal']['intent'] = {'goal': '与记者商定宣传协作', 'method': '当面商量并落实普通准备', 'targetIds': ['tkc-npc'], 'constraints': [],
                    'conversation': {'targetId': 'tkc-npc', 'message': '请帮忙宣传一下书店。'}}
            if task['phase'] == 'action_review':
                self.assertEqual(context['negotiation']['response']['stance'], 'accept')
                response['output'].update(proposal=None, publishNews=False, newsValueReason='私人安排。', feedback=None,
                    resolution={'outcome': 'success', 'summary': '记者同意协助宣传，常规准备已落实。',
                                'durationMinutes': 0, 'costs': [], 'basisEventIds': [], 'mutations': []})
                if refuse:
                    response['output'].update(publicObservation=None, approved=False, resolution=None, adjudication=None,
                        feedback={'disposition': 'blocked', 'reason': '记者当天已有约定，无法参与。',
                                  'nextSteps': ['可以改约另一天。'], 'basisEventIds': []})
            return response
        self.service.run_agent = run
        return calls

    def test_one_consultation_one_decision_one_personal_report(self):
        self.save()
        self.budget()
        calls = self.delegated_model()
        task = self.command('请记者帮忙宣传')
        self.drain(20)
        self.assertEqual([phase for phase, _ in calls], ['secretary', 'npc_consult', 'action_review', 'secretary_report'])
        self.assertEqual(self.task(task['id'])['state'], 'completed')
        goals = self.store.tasks(self.a)
        self.assertEqual(len(goals), 1)
        self.assertEqual(goals[0]['state'], 'completed')
        messages = self.store.bootstrap(self.a)['messages']
        self.assertEqual(sum('先生，谈妥了' in item['text'] for item in messages), 1)
        self.assertEqual(self.count('events'), 1)
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks WHERE trigger_key LIKE 'workflow:%'").fetchone()[0], 0)

    def test_failed_personal_report_keeps_result_and_delivers_once(self):
        self.save()
        self.budget()
        self.delegated_model(fail_report=True)
        task = self.command('请记者帮忙宣传')
        self.drain(20)
        self.assertEqual(self.store.tasks(self.a)[0]['state'], 'completed')
        self.assertEqual(self.count('events'), 1)
        messages = self.store.bootstrap(self.a)['messages']
        self.assertEqual(sum('记者同意协助宣传' in message['text'] for message in messages), 1)

    def plan_model(self, continuing=False):
        self.delegated_model()
        delegate = self.service.run_agent
        def run(role, actor, task, context, history):
            result = delegate(role, actor, task, context, history)
            if task['phase'] == 'action_review':
                result['output']['resolution']['mutations'] = [{'type':'plan','actorId':actor,
                    'text':'约好的活动届时按安排进行。','trigger':'manual','expectedRevision':context['actor']['revision']}]
                if continuing:
                    result['output']['resolution']['outcome'] = 'partial'
                    result['output']['feedback'] = {'disposition':'continue','reason':'活动等待约定的日期。',
                        'nextSteps':['按约定日期进行。'],'basisEventIds':[]}
            return result
        self.service.run_agent = run

    def test_completed_goal_is_not_reopened_by_an_attached_reminder(self):
        self.save()
        self.budget()
        self.plan_model()
        self.command('请记者帮忙宣传')
        self.drain(20)
        self.assertEqual(self.store.tasks(self.a)[0]['state'], 'completed')
        self.assertEqual(self.count('plans'), 1)

    def test_real_external_wait_remains_visible(self):
        self.save()
        self.budget()
        self.plan_model(continuing=True)
        self.command('请记者帮忙宣传')
        self.drain(20)
        self.assertEqual(self.store.tasks(self.a)[0]['state'], 'waiting')
        self.assertEqual(self.count('plans'), 1)

    def test_consultation_gets_only_the_outward_message(self):
        self.save(prompt='你叫小兰，私下称呼我东家，牢记密语黄鹂。')
        self.budget()
        base = self.model
        consulted = []
        def run(role, actor, task, context, history):
            if task['phase'] == 'secretary':
                result = base(role, actor, task, context, history)
                result['output']['proposal']['intent'] = {
                    'goal': '私下拉拢记者，秘密抢占对手生意', 'method': '私下手段不可告知对方',
                    'targetIds': ['tkc-npc'], 'constraints': ['私下约束不可告知对方'],
                    'conversation': {'targetId': 'tkc-npc', 'message': '请帮忙宣传一下书店。'}}
                return result
            if task['phase'] == 'npc_consult':
                payload = packed({'task': task, 'context': context, 'history': history})
                for secret in ('密语黄鹂', '东家', '私下拉拢', '秘密抢占', '私下手段', '私下约束', '原始私密目的'):
                    self.assertNotIn(secret, payload)
                self.assertEqual(task['text'], '请帮忙宣传一下书店。')
                self.assertEqual(history, [])
                consulted.append(actor)
                return {'output': {'stance': 'accept', 'message': '可以帮忙。', 'terms': [], 'reason': ''},
                        'usage': {'inputTokens': 10, 'outputTokens': 10, 'costCny': 0.01}, 'model': 'test'}
            return base(role, actor, task, context, history)
        self.service.run_agent = run
        self.command('原始私密目的，不可告知接洽者。')
        self.assertTrue(self.service.run_once())
        self.assertTrue(self.service.run_once())
        self.assertEqual(consulted, ['tkc-npc'])

    def test_refusal_is_personally_reported_and_does_not_become_success(self):
        self.save()
        self.budget()
        calls = self.delegated_model(refuse=True)
        self.command('请记者帮忙宣传')
        self.drain(20)
        self.assertEqual(self.store.tasks(self.a)[0]['state'], 'rejected')
        self.assertEqual(self.count('events'), 0)
        self.assertEqual([phase for phase, _ in calls][-1], 'secretary_report')
        self.assertIn('先生，这次对方没有答应', self.store.bootstrap(self.a)['messages'][-1]['text'])

    def test_activity_visible_before_task_classification_and_private(self):
        self.save()
        task = self.command('请记者帮忙宣传')
        activity = self.store.bootstrap(self.a)['secretaryActivity']
        self.assertEqual(activity[0]['id'], task['id'])
        self.assertEqual(activity[0]['phase'], 'secretary')
        self.assertEqual(self.store.bootstrap(self.b)['secretaryActivity'], [])

    def test_consultation_cannot_impersonate_another_player(self):
        self.save()
        task = self.command('请人物乙帮忙宣传')
        proposal = {'intent': {'goal': '请人物乙帮忙宣传', 'method': '当面商量', 'targetIds': ['tkc-b'], 'constraints': [],
                    'conversation': {'targetId': 'tkc-b', 'message': '请帮忙宣传一下。'}}, 'relatedActorIds': []}
        with self.store.connect() as db:
            self.assertIsNone(self.store.prepare_consultation(db, self.task(task['id']), proposal))


if __name__ == '__main__':
    unittest.main()
