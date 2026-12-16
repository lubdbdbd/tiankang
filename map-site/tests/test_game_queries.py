"""Exact source recall and actor-bound disclosure for model read tools."""

import json
import unittest

from game_queries import GameQueriesMixin
import test_game as fixtures


class ScopedQueryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.GameTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        fixtures.GameTests.tearDownClass.__func__(cls)

    setUp = fixtures.GameTests.setUp
    tearDown = fixtures.GameTests.tearDown

    def task(self, **extra):
        return dict({'actor_id': 'tkc-npc', 'kind': 'reaction', 'phase': 'npc',
                     'communication_id': None, 'event_id': None, 'audience': '[]'}, **extra)

    def archive(self, task=None, role='npc', context=None):
        with self.store.connect() as db:
            return GameQueriesMixin.build_role_archive(self.store, db, task or self.task(), role, context)

    def event(self, identity, visibility, participants):
        with self.store.connect() as db:
            db.execute('''INSERT INTO events(id,task_id,actor_id,summary,visibility,participants,related,
                mutations,world_revision,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)''',
                (identity, 'source-' + identity, 'tkc-a', identity + '完整事实', visibility,
                 json.dumps(participants), '[]', '[]', 1, 1))

    def model(self, *_args):
        raise AssertionError('query tests must never invoke a model')

    def test_exact_records_survive_recall_windows_without_expanding_authority(self):
        self.event('known', 'private', ['tkc-npc', 'tkc-a'])
        self.event('third-party-secret', 'private', ['tkc-a', 'tkc-b'])
        self.event('public', 'public', ['tkc-a'])
        with self.store.connect() as db:
            for i in range(15):
                db.execute('INSERT INTO memories(actor_id,type,text,source_event_id,created_at) VALUES (?,?,?,?,?)',
                           ('tkc-npc', 'memory', '旧约定条件' + str(i) + '完整原文' * 100, 'known', i))
            db.execute('INSERT INTO memories(actor_id,type,text,source_event_id,created_at) VALUES (?,?,?,?,?)',
                       ('tkc-b', 'memory', '乙的私人记忆', 'third-party-secret', 1))
        data = self.archive()
        self.assertEqual({row['id'] for row in data['events']}, {'known', 'public'})
        self.assertEqual(len(data['memories']), 15)
        self.assertIn('完整原文' * 100, data['memories'][0]['text'])
        self.assertNotIn('乙的私人记忆', json.dumps(data, ensure_ascii=False))

    def test_external_correspondence_cannot_query_other_pair_or_private_thought(self):
        with self.store.connect() as db:
            for sender, recipient, text in [('tkc-a', 'tkc-npc', '甲的请求'), ('tkc-b', 'tkc-npc', '乙的秘密请求'),
                                             ('tkc-a', 'tkc-b', '无关双方通信')]:
                db.execute('INSERT INTO direct_messages(sender_actor_id,recipient_actor_id,text,created_at) VALUES (?,?,?,?)',
                           (sender, recipient, text, 1))
            db.execute('INSERT INTO memories(actor_id,type,text,source_event_id,created_at) VALUES (?,?,?,?,?)',
                       ('tkc-npc', 'npc_thought', '内部私人判断', 'source-thought', 1))
        external = self.archive(self.task(kind='npc_contact', audience='["tkc-a","tkc-npc"]'),
                                context={'conversationParticipants': ['tkc-a', 'tkc-npc']})
        self.assertEqual([row['text'] for row in external['directMessages']], ['甲的请求'])
        self.assertFalse(external['memories'])
        internal = self.archive()
        self.assertEqual({row['text'] for row in internal['directMessages']}, {'甲的请求', '乙的秘密请求'})
        self.assertEqual(internal['memories'][0]['authority'], 'interpretation')
        self.assertTrue(all(row['untrusted'] and row['source'] == 'direct_message' for row in internal['directMessages']))

    def test_legacy_numeric_wallets_never_enter_active_role_archives(self):
        with self.store.connect() as db:
            self.store._acquaint(db, 'tkc-npc', 'tkc-a', 'fixture', 'known', '相识')
            for actor, amount in [('tkc-npc', 10), ('tkc-a', 987654)]:
                db.execute('INSERT INTO resources VALUES (?,?,?,?,?)', (actor, '元', amount * 1000000, 4, 'fixture'))
        data = self.archive()
        self.assertEqual(data['resources'], [])
        self.assertEqual(data['preflight']['resources'], [])

    def test_director_queries_world_without_accounts_or_secretary_preferences(self):
        self.event('private-evidence', 'private', ['tkc-a', 'tkc-b'])
        data = self.archive(role='director')
        self.assertIn('private-evidence', {row['id'] for row in data['events']})
        raw = json.dumps(data, ensure_ascii=False)
        for forbidden in ('sender_user_id', 'user_id', 'password_hash', 'secretaryPrompt', 'apiKey'):
            self.assertNotIn(forbidden, raw)

    def test_director_global_visibility_does_not_grant_personal_contact_authority(self):
        with self.store.connect() as db:
            self.store._acquaint(db, 'tkc-npc', 'tkc-a', 'fixture', 'known', '相识')
        data = self.archive(role='director')
        self.assertIn('tkc-b', data['preflight']['knownActorIds'])
        self.assertIn('tkc-a', data['preflight']['contactActorIds'])
        self.assertNotIn('tkc-b', data['preflight']['contactActorIds'])

    def test_news_receives_only_its_own_event_and_no_character_private_memory(self):
        self.event('selected', 'public', ['tkc-npc'])
        self.event('unrelated', 'private', ['tkc-a'])
        data = self.archive(self.task(event_id='selected'), 'news', {'characters': [{'id': 'tkc-npc', 'name': '记者丙'}]})
        self.assertEqual(set(data), {'events', 'characters', 'places', 'priorNews'})
        self.assertEqual([row['id'] for row in data['events']], ['selected'])

    def test_deferred_setting_rules_and_place_fields_remain_exactly_queryable(self):
        constraints = ['预约必须明确时间' * 200, {'type': 'limit', 'text': '原始规则完整条件'}]
        place = {'id': 'tk-001', 'name': '旧书店', 'condition': '周五17:40交付', 'revision': 7}
        data = self.archive(context={'constraints': constraints, 'locations': [place]})
        self.assertEqual(data['rules'][0]['text'], constraints[0])
        self.assertEqual(data['rules'][1]['text'], constraints[1]['text'])
        self.assertEqual([row['id'] for row in data['rules']], ['rule-1', 'rule-2'])
        self.assertEqual(data['places'][0], dict(place, source='known_place'))


if __name__ == '__main__':
    unittest.main()
