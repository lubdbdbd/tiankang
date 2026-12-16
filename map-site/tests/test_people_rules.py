"""NPC candidates, grounded acquaintance, and per-round contact authority."""
import json
from pathlib import Path
import secrets
import shutil
import sys
import tempfile
import time
import unittest

SITE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SITE))
from auth import AccountError, AccountStore
from characters import CharacterStore
from game import GameStore, packed
from admin import AdminStore
from test_characters import portrait


class PeopleRulesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shared = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.shared.cleanup)
        cls.source = Path(cls.shared.name)
        accounts = AccountStore(cls.source / 'accounts.sqlite3')
        cls.owner = accounts.register({'username': '陆白', 'password': 'people-owner-test-password'}, 'owner')[0]
        cls.player = accounts.register({'username': '人物机制玩家', 'password': 'people-player-test-password'}, 'player')[0]
        cls.other = accounts.register({'username': '人物机制旁观', 'password': 'people-other-test-password'}, 'other')[0]
        cls.catalogue = cls.source / 'characters.json'
        cls.catalogue.write_text(json.dumps({'schemaVersion': 1, 'characters': [
            {'id': 'tkc-a', 'name': '街头住民', 'hint': '外城居民', 'group': '当代', 'placeIds': ['tk-outer']},
            {'id': 'tkc-b', 'name': '卖报人', 'hint': '在外城卖报', 'group': '当代', 'placeIds': ['tk-outer']},
            {'id': 'tkc-npc', 'name': '修伞匠', 'hint': '外城普通手艺人', 'group': '当代', 'placeIds': ['tk-outer']},
            {'id': 'tkc-noble', 'name': '内城大小姐', 'hint': '内城高门宅邸的贵族大小姐', 'group': '当代', 'placeIds': ['tk-inner']},
            {'id': 'tkc-history', 'name': '旧朝皇帝', 'hint': '已故', 'group': '历史与传说', 'placeIds': []}]}), encoding='utf-8')
        cls.places = cls.source / 'buildings.json'
        cls.places.write_text(json.dumps({'schemaVersion': 1, 'buildings': [
            {'id': 'tk-outer', 'name': '外城街口', 'kind': 'building', 'status': 'visible'},
            {'id': 'tk-inner', 'name': '内城高门宅邸', 'kind': 'building', 'status': 'visible'}]}), encoding='utf-8')
        characters = CharacterStore(accounts, cls.catalogue, cls.places)
        cls.profiles = {}
        for identity, text in (
                ('tkc-a', '我是在外城街口讨生活的乞丐，无内城门路。'),
                ('tkc-b', '我是在外城街口卖报的普通居民。'),
                ('tkc-npc', '在外城街口修伞的普通手艺人，认真做工。'),
                ('tkc-noble', '出身内城贵族家庭的大小姐，居于内城高门宅邸。')):
            profile = characters.save(cls.owner, {'characterId': identity, 'text': text, 'requestId': secrets.token_hex(16)})
            characters.admin_review_profile(cls.owner, profile['id'], {'revision': profile['revision'], 'approved': True,
                'reason': '人物机制验收定档', 'requestId': secrets.token_hex(16)})
            cls.profiles[identity] = profile
        cls.seed = cls.source / 'seed.json'
        cls.seed.write_text(json.dumps({'npcs': [
            {'id': 'tkc-npc', 'characterId': 'tkc-npc', 'name': '修伞匠', 'description': '外城普通手艺人', 'locationId': 'tk-outer'},
            {'id': 'tkc-noble', 'characterId': 'tkc-noble', 'name': '内城大小姐', 'description': '内城高门宅邸的贵族大小姐', 'locationId': 'tk-inner'}],
            'historicalCharacterIds': ['tkc-history']}), encoding='utf-8')

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        shutil.copy2(self.source / 'accounts.sqlite3', self.root / 'accounts.sqlite3')
        self.accounts = AccountStore(self.root / 'accounts.sqlite3')
        self.characters = CharacterStore(self.accounts, self.catalogue, self.places)
        self.game = self.reopen()

    def reopen(self):
        return GameStore(self.accounts, self.characters, self.root / 'game.sqlite3', seed_path=self.seed)

    def rows(self, table):
        with self.game.connect() as db:
            return [dict(row) for row in db.execute('SELECT * FROM ' + table)]

    def start(self):
        self.game.start_game(self.owner, {'requestId': secrets.token_hex(16)})

    def join(self, user=None, identity='tkc-a'):
        return self.game.join(user or self.player, {'characterId': identity, 'requestId': secrets.token_hex(16)})

    def actor(self, identity, visibility='public', known_by=()):
        with self.game.connect() as db:
            db.execute('''INSERT OR REPLACE INTO actors
                (id,character_id,name,description,location_id,observed_location_id,visibility,known_by)
                VALUES (?,?,?,?,?,?,?,?)''', (identity, identity, self.characters.catalogue[identity]['name'],
                self.profiles[identity]['text'], 'tk-outer', 'tk-outer', visibility, packed(list(known_by))))
        self.game.sync_profile_actors()

    def command(self, text='在外城街口寻找一名普通修伞匠。', user=None):
        return self.game.command(user or self.player, {'text': text, 'requestId': secrets.token_hex(16)})['task']

    def task(self, identity):
        with self.game.connect() as db:
            return db.execute('SELECT * FROM tasks WHERE id=?', (identity,)).fetchone()

    def execute(self, mutations, task=None, participants=None, admin=False, summary='人物在街口完成了具体接触。'):
        task = task or self.command()
        with self.game.connect() as db:
            revision = self.game.world_revision(db)
            actor_id = db.execute('SELECT actor_id FROM tasks WHERE id=?', (task['id'],)).fetchone()['actor_id']
            proposal = {'summary': summary, 'visibility': 'private',
                        'participants': participants or [actor_id], 'relatedActorIds': [],
                        'expectedRevision': revision, 'mutations': mutations, 'requiresAdmin': False}
            db.execute("UPDATE tasks SET state='running',phase='execute',lease='people-test-lease',proposal=?,reviewed_revision=?,admin_approved=?,publish_news=0 WHERE id=?",
                       (packed(proposal), revision, int(admin), task['id']))
        return self.game.execute(task['id'], 'people-test-lease')

    def event(self, participants, summary='双方当面相识，交换姓名与可用联络方式。', visibility='private'):
        task = self.command('在街口进行真实介绍。')
        identity = 'event-' + secrets.token_hex(16)
        with self.game.connect() as db:
            actor_id = db.execute('SELECT actor_id FROM tasks WHERE id=?', (task['id'],)).fetchone()['actor_id']
            db.execute('''INSERT INTO events
                (id,task_id,actor_id,summary,visibility,participants,related,mutations,world_revision,created_at,publish_news)
                VALUES (?,?,?,?,?,?,?,?,?,?,0)''', (identity, task['id'], actor_id, summary, visibility,
                packed(participants), '[]', '[]', self.game.world_revision(db), int(time.time() * 1000)))
            db.execute("UPDATE tasks SET state='completed',phase='done',event_id=? WHERE id=?", (identity, task['id']))
        return identity

    def communicate(self, sender='tkc-a', recipient='tkc-npc', content='你好。', dedupe_key=None):
        with self.game.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            return self.game._communicate(db, sender, recipient, content, 'people-test-source', dedupe_key or 'people-' + secrets.token_hex(16))

    def approve_friend_background(self):
        current = self.profiles['tkc-a']
        updated = self.characters.admin_save_profile(self.owner, current['id'], {'revision': current['revision'],
            'text': '我是外城居民，我与修伞匠是多年朋友，平时在街口互相帮忙。', 'requestId': secrets.token_hex(16)})
        self.characters.admin_review_profile(self.owner, updated['id'], {'revision': updated['revision'], 'approved': True,
            'reason': '核定长期朋友背景', 'requestId': secrets.token_hex(16)})

    def awaken_known_custom_person(self):
        profile = self.characters.save(self.owner, {'name': '花店店员', 'text': '在外城花店工作的普通店员。',
            'title': '林棠', 'placeIds': ['tk-outer'], 'requestId': secrets.token_hex(16)})
        self.characters.admin_review_profile(self.owner, profile['id'], {'revision': profile['revision'], 'approved': True,
            'reason': '核定自创人物', 'requestId': secrets.token_hex(16)})
        current = self.profiles['tkc-a']
        friend = self.characters.admin_save_profile(self.owner, current['id'], {'revision': current['revision'],
            'text': '我与花店店员是多年朋友。', 'requestId': secrets.token_hex(16)})
        self.characters.admin_review_profile(self.owner, friend['id'], {'revision': friend['revision'], 'approved': True,
            'reason': '核定既有关系', 'requestId': secrets.token_hex(16)})
        self.start()
        self.join()
        self.communicate(recipient=profile['characterId'])
        return profile

    def approve_named_profile_pair(self, text):
        npc = self.profiles['tkc-npc']
        named = self.characters.admin_save_profile(self.owner, npc['id'], {'revision': npc['revision'],
            'text': npc['text'], 'title': '王梓珏', 'requestId': secrets.token_hex(16)})
        self.characters.admin_review_profile(self.owner, named['id'], {'revision': named['revision'], 'approved': True,
            'reason': '核定人物姓名', 'requestId': secrets.token_hex(16)})
        current = self.profiles['tkc-a']
        profile = self.characters.admin_save_profile(self.owner, current['id'], {'revision': current['revision'],
            'text': text, 'title': '张伟', 'requestId': secrets.token_hex(16)})
        self.characters.admin_review_profile(self.owner, profile['id'], {'revision': profile['revision'], 'approved': True,
            'reason': '核定第三人称人物档案', 'requestId': secrets.token_hex(16)})
        return profile

    def assert_named_third_person_contact_is_lazy(self, text, label):
        self.approve_named_profile_pair(text)
        self.start()
        self.join()
        with self.game.connect() as db:
            self.assertTrue(self.game.knows_actor(db, 'tkc-a', 'tkc-npc'))
            self.assertEqual(self.game.relationship_context(db, 'tkc-a'),
                             [{'targetActorId': 'tkc-npc', 'relationships': [label]}])
        self.assertEqual({row['id'] for row in self.rows('actors')}, {'tkc-a'})
        self.assertIn('tkc-npc', {row['id'] for row in self.game.bootstrap(self.player)['characters']})
        self.assertIn('tkc-npc', {row['id'] for row in self.game.contacts(self.player)['contacts']})
        conversation = self.game.conversation(self.player, 'tkc-npc')
        self.assertEqual(conversation['messages'], [])
        self.assertIsNone(conversation['contact']['locationId'])
        self.assertEqual({row['id'] for row in self.rows('actors')}, {'tkc-a'})
        self.assertEqual(self.rows('communications'), [])
        self.assertEqual(self.rows('direct_messages'), [])
        self.assertFalse(any(row['key'] == 'awakened:tkc-npc' for row in self.rows('metadata')))

    def acquaint(self):
        source = self.event(['tkc-a', 'tkc-npc'])
        self.execute([{'type': 'acquaintance', 'actorId': 'tkc-a', 'targetActorId': 'tkc-npc', 'sourceEventId': source}],
                     participants=['tkc-a', 'tkc-npc'])
        return source

    def test_catalogue_seed_and_approved_profiles_remain_candidates_until_needed(self):
        self.assertEqual(self.rows('actors'), [])
        self.assertEqual(self.game.sync_profile_actors(), 0)
        self.assertEqual(self.game.bootstrap(self.player)['characters'], [])
        self.start()
        self.assertEqual(self.rows('actors'), [])
        self.join()
        self.assertEqual([row['id'] for row in self.rows('actors')], ['tkc-a'])
        self.assertEqual(self.rows('actors')[0]['location_id'], 'tk-outer')
        self.assertEqual(self.game.sync_profile_actors(), 0)
        self.assertEqual([row['id'] for row in self.rows('actors')], ['tkc-a'])

    def test_approving_custom_archive_does_not_awaken_it(self):
        profile = self.characters.save(self.player, {'name': '自写候选店员', 'text': '尚未发生接触的普通店员。', 'requestId': secrets.token_hex(16)})
        self.characters.admin_review_profile(self.owner, profile['id'], {'revision': profile['revision'], 'approved': True,
            'reason': '定档', 'requestId': secrets.token_hex(16)})
        self.game.sync_profile_actors()
        self.assertEqual(self.rows('actors'), [])
        self.assertNotIn(profile['characterId'], packed(self.game.bootstrap(self.player)['characters']))

    def test_public_actor_is_not_a_contact_or_secretary_context_target_without_acquaintance(self):
        self.start()
        self.join()
        self.actor('tkc-npc')
        with self.assertRaises(AccountError):
            self.communicate()
        self.assertNotIn('tkc-npc', packed(self.game.bootstrap(self.player)['characters']))
        context, _ = self.game.context(self.task(self.command()['id']), 'secretary')
        self.assertNotIn('tkc-npc', packed(context['characters']))
        self.assertEqual(self.rows('communications'), [])

    def test_administrator_account_playing_character_has_no_extra_contact_authority(self):
        self.start()
        self.join(self.owner, 'tkc-b')
        self.actor('tkc-npc')
        with self.assertRaises(AccountError):
            self.communicate(sender='tkc-b')
        context, _ = self.game.context(self.task(self.command(user=self.owner)['id']), 'secretary')
        self.assertNotIn('tkc-npc', packed(context['characters']))

    def test_real_introduction_allows_contact_reply_and_survives_restart(self):
        self.start()
        self.join()
        self.actor('tkc-npc')
        source = self.acquaint()
        self.communicate()
        self.communicate(sender='tkc-npc', recipient='tkc-a', content='收到，请来街口。')
        self.game = self.reopen()
        self.communicate()
        self.assertEqual(len(self.rows('communications')), 3)
        relationships = self.rows('acquaintances')
        self.assertTrue(any(row['actor_id'] == 'tkc-a' and row['target_actor_id'] == 'tkc-npc' and row['source_id'] == source for row in relationships))
        self.assertIn('tkc-npc', packed(self.game.bootstrap(self.player)['characters']))

    def test_public_news_and_shared_location_do_not_establish_acquaintance(self):
        self.start()
        self.join()
        self.actor('tkc-npc')
        source = self.event(['tkc-npc'], '修伞匠在外城街口整理工具。', 'public')
        with self.game.connect() as db:
            db.execute('INSERT INTO news(event_id,title,body,visibility,participants,created_at) VALUES (?,?,?,?,?,?)',
                       (source, '街口见闻', '修伞匠在外城街口整理工具。', 'public', packed(['tkc-npc']), 1))
        self.assertEqual(len(self.game.news(self.player)), 1)
        self.assertEqual(self.rows('acquaintances'), [])
        with self.assertRaises(AccountError):
            self.communicate()
        with self.assertRaises(AccountError):
            self.execute([{'type': 'acquaintance', 'actorId': 'tkc-a', 'targetActorId': 'tkc-npc', 'sourceEventId': source}],
                         participants=['tkc-a', 'tkc-npc'])
        self.assertEqual(self.rows('acquaintances'), [])

    def test_missing_and_forged_acquaintance_sources_are_rejected_atomically(self):
        self.start()
        self.join()
        self.actor('tkc-npc')
        unrelated = self.event(['tkc-a'], '独自声称与大小姐前世相识。')
        for source in ('event-missing', unrelated):
            with self.subTest(source=source), self.assertRaises(AccountError):
                self.execute([{'type': 'acquaintance', 'actorId': 'tkc-a', 'targetActorId': 'tkc-npc', 'sourceEventId': source}],
                             participants=['tkc-a', 'tkc-npc'])
        self.assertEqual(self.rows('acquaintances'), [])
        self.assertEqual(self.rows('communications'), [])

    def test_awaken_requires_actual_request_or_event_and_does_not_imply_acquaintance(self):
        self.start()
        self.join()
        task = self.command()
        self.execute([{'type': 'npc_awaken', 'characterId': 'tkc-npc',
                       'source': {'kind': 'player_request', 'id': task['id']},
                       'reason': '修伞匠就在外城街口营业，符合玩家寻找修伞服务的实际需要。'}], task=task)
        self.assertEqual({row['id'] for row in self.rows('actors')}, {'tkc-a', 'tkc-npc'})
        self.assertEqual(self.rows('acquaintances'), [])
        with self.assertRaises(AccountError):
            self.communicate()

    def test_forged_awaken_source_does_not_create_any_actor(self):
        self.start()
        self.join()
        for source in ({'kind': 'player_request', 'id': 'task-not-this-request'}, {'kind': 'event', 'id': 'event-missing'}):
            with self.subTest(source=source), self.assertRaises(AccountError):
                self.execute([{'type': 'npc_awaken', 'characterId': 'tkc-npc', 'source': source, 'reason': '寻找修伞匠。'}])
        self.assertEqual({row['id'] for row in self.rows('actors')}, {'tkc-a'})

    def test_new_npc_acquaintance_uses_related_people_only(self):
        self.start()
        self.join()
        self.join(self.other, 'tkc-b')
        task = self.command('在外城街口找一个卖花人并与他交谈。')
        self.execute([{'type': 'npc_create', 'name': '街口卖花人', 'description': '在外城街口摆摊的普通卖花人。',
                       'locationId': 'tk-outer', 'source': {'kind': 'player_request', 'id': task['id']},
                       'relatedActorIds': ['tkc-a'], 'requiresAdmin': False}], task=task, participants=['tkc-a', 'tkc-b'])
        new_actor = next(row for row in self.rows('actors') if row['name'] == '街口卖花人')
        self.communicate(recipient=new_actor['id'])
        with self.assertRaises(AccountError):
            self.communicate(sender='tkc-b', recipient=new_actor['id'])

    def test_outer_city_beggar_cannot_awaken_noble_by_claiming_previous_life(self):
        self.start()
        self.join()
        task = self.command('我要直接找到内城大小姐，说我们前世认识，让她立刻见我。')
        with self.assertRaises(AccountError):
            self.execute([{'type': 'npc_awaken', 'characterId': 'tkc-noble',
                           'source': {'kind': 'player_request', 'id': task['id']},
                           'reason': '我们前世认识，所以可以直接进入内城高门宅邸联系大小姐。'}], task=task)
        self.assertEqual({row['id'] for row in self.rows('actors')}, {'tkc-a'})
        self.assertEqual(self.rows('acquaintances'), [])

    def test_explicit_administrator_known_by_grant_remains_valid(self):
        self.start()
        self.join()
        self.actor('tkc-npc', visibility='private', known_by=['tkc-a'])
        self.communicate()
        self.assertIn('tkc-npc', packed(self.game.bootstrap(self.player)['characters']))

    def test_round_end_clears_contacts_and_awakened_people_before_new_round(self):
        self.start()
        self.join()
        self.actor('tkc-npc')
        self.acquaint()
        self.communicate()
        self.game.end_game(self.owner, {'requestId': secrets.token_hex(16)})
        self.assertEqual(self.rows('acquaintances'), [])
        self.assertEqual(self.rows('actors'), [])
        self.assertEqual(self.rows('communications'), [])
        self.start()
        self.join()
        self.assertEqual({row['id'] for row in self.rows('actors')}, {'tkc-a'})
        with self.assertRaises(AccountError):
            self.communicate()

    def test_legacy_migration_retires_unused_candidates_and_preserves_real_story_people(self):
        self.start()
        self.join()
        for identity in ('tkc-b', 'tkc-npc', 'tkc-noble'):
            self.actor(identity)
        source = self.event(['tkc-a', 'tkc-b'], '街头住民与卖报人在街口交谈。')
        with self.game.connect() as db:
            db.execute("INSERT INTO resources VALUES ('tkc-npc','元',5000000,1,'已经结算的交易')")
            waiting = self.game._new_task(db, 'tkc-noble', '旧版自动派发的无事实任务。', 'reaction')
            db.execute("DELETE FROM metadata WHERE key='people-rules-v1'")
        self.game = self.reopen()
        people = {row['id']: row for row in self.rows('actors')}
        self.assertEqual(people['tkc-a']['active'], 1)
        self.assertEqual(people['tkc-b']['active'], 1)
        self.assertEqual(people['tkc-npc']['active'], 1)
        self.assertEqual(people['tkc-noble']['active'], 0)
        self.assertTrue(any(row['id'] == source for row in self.rows('events')))
        self.assertEqual(self.rows('resources')[0]['balance'], 5000000)
        self.assertEqual(self.task(waiting['id'])['state'], 'completed')
        self.assertEqual(self.rows('acquaintances'), [])
        self.game = self.reopen()
        self.assertEqual({row['id']: row['active'] for row in self.rows('actors')},
                         {'tkc-a': 1, 'tkc-b': 1, 'tkc-npc': 1, 'tkc-noble': 0})

    def test_claim_uses_explicit_reviewed_personal_relationship_as_initial_fact(self):
        self.approve_friend_background()
        self.start()
        self.assertEqual(self.rows('actors'), [])
        self.join()
        self.assertEqual({row['id'] for row in self.rows('actors')}, {'tkc-a'})
        known = next(row for row in self.game.bootstrap(self.player)['characters'] if row['id'] == 'tkc-npc')
        self.assertIsNone(known['locationId'])
        self.assertEqual({row['id'] for row in self.rows('actors')}, {'tkc-a'})
        self.communicate()
        self.assertEqual({row['id'] for row in self.rows('actors')}, {'tkc-a', 'tkc-npc'})
        self.assertTrue(any(row['source_kind'] == 'profile' for row in self.rows('acquaintances')))

    def test_known_candidate_helpers_and_portrait_do_not_awaken_the_person(self):
        profile = self.characters.save(self.owner, {'characterId': 'tkc-npc', 'revision': self.profiles['tkc-npc']['revision'],
            'text': self.profiles['tkc-npc']['text'], 'photo': portrait(), 'requestId': secrets.token_hex(16)})
        self.characters.admin_review_profile(self.owner, profile['id'], {'revision': profile['revision'], 'approved': True,
            'reason': '核定画像', 'requestId': secrets.token_hex(16)})
        self.approve_friend_background()
        self.start()
        self.join()
        with self.game.connect() as db:
            before_revision = self.game.world_revision(db)
            self.assertTrue(self.game.knows_actor(db, 'tkc-a', 'tkc-npc'))
            candidate = self.game.known_contact_actor(db, 'tkc-a', 'tkc-npc')
            self.assertEqual(candidate['active'], 0)
            self.assertIsNone(candidate['observed_location_id'])
            candidates = self.game.known_contact_actors(db, 'tkc-a')
            self.assertIn('tkc-npc', {row['id'] for row in candidates})
        self.assertTrue(self.game.portrait(self.player, 'tkc-npc').startswith(b'\x89PNG'))
        self.assertIn('tkc-npc', {row['id'] for row in self.game.bootstrap(self.player)['characters']})
        self.assertEqual({row['id'] for row in self.rows('actors')}, {'tkc-a'})
        self.assertFalse(any(row['key'] == 'awakened:tkc-npc' for row in self.rows('metadata')))
        self.assertEqual(self.rows('communications'), [])
        with self.game.connect() as db:
            self.assertEqual(self.game.world_revision(db), before_revision)

    def test_repeated_send_request_awakens_known_candidate_and_bumps_world_revision_once(self):
        self.approve_friend_background()
        self.start()
        self.join()
        with self.game.connect() as db:
            before_revision = self.game.world_revision(db)
        first = self.communicate(dedupe_key='people-contact-once')
        with self.game.connect() as db:
            after_revision = self.game.world_revision(db)
        self.assertEqual(after_revision, before_revision + 1)
        second = self.communicate(dedupe_key='people-contact-once')
        self.assertEqual(first, second)
        self.assertEqual({row['id'] for row in self.rows('actors')}, {'tkc-a', 'tkc-npc'})
        self.assertEqual(len(self.rows('communications')), 1)
        self.assertEqual(len(self.rows('tasks')), 1)
        self.assertEqual(sum(row['key'] == 'awakened:tkc-npc' for row in self.rows('metadata')), 1)
        with self.game.connect() as db:
            self.assertEqual(self.game.world_revision(db), after_revision)

    def test_relationship_context_contains_only_real_relationship_labels_and_excludes_adjacent_secrets(self):
        secret = '秘密暗号是赤绫青灯'
        current = self.profiles['tkc-a']
        updated = self.characters.admin_save_profile(self.owner, current['id'], {'revision': current['revision'],
            'text': '我与修伞匠是多年朋友，' + secret + '。', 'requestId': secrets.token_hex(16)})
        self.characters.admin_review_profile(self.owner, updated['id'], {'revision': updated['revision'], 'approved': True,
            'reason': '核定朋友关系与角色秘密', 'requestId': secrets.token_hex(16)})
        self.start()
        self.join()
        with self.game.connect() as db:
            before_revision = self.game.world_revision(db)
            relationships = self.game.relationship_context(db, 'tkc-a')
        expected = [{'targetActorId': 'tkc-npc', 'relationships': ['多年朋友']}]
        self.assertEqual(relationships, expected)
        context, _ = self.game.context(self.task(self.command('看看我与朋友的关系。')['id']), 'secretary')
        self.assertEqual(context['relationships'], expected)
        self.assertNotIn(secret, packed(context['relationships']))
        self.assertNotIn('赤绫青灯', packed(self.rows('acquaintances')))
        self.assertTrue(all(row['evidence'] == '我与修伞匠是多年朋友' for row in self.rows('acquaintances')))
        self.assertEqual({row['id'] for row in self.rows('actors')}, {'tkc-a'})
        with self.game.connect() as db:
            self.assertEqual(self.game.world_revision(db), before_revision)

    def test_pending_source_profile_invalidates_another_players_stale_relationship_before_first_message(self):
        current = self.profiles['tkc-a']
        approved = self.characters.admin_save_profile(self.owner, current['id'], {'revision': current['revision'],
            'text': '我与卖报人是多年朋友。', 'requestId': secrets.token_hex(16)})
        self.characters.admin_review_profile(self.owner, approved['id'], {'revision': approved['revision'], 'approved': True,
            'reason': '核定朋友关系', 'requestId': secrets.token_hex(16)})
        self.start()
        self.join()
        self.join(self.other, 'tkc-b')
        with self.game.connect() as db:
            self.assertTrue(self.game.knows_actor(db, 'tkc-b', 'tkc-a'))
        self.characters.admin_save_profile(self.owner, approved['id'], {'revision': approved['revision'],
            'text': '正在重新审核的不同背景。', 'requestId': secrets.token_hex(16)})
        self.assertTrue(any(row['source_kind'] == 'profile' for row in self.rows('acquaintances')))
        with self.game.connect() as db:
            self.assertFalse(self.game.knows_actor(db, 'tkc-b', 'tkc-a'))
            self.assertEqual(self.game.relationship_context(db, 'tkc-b'), [])
        with self.assertRaises(AccountError):
            self.communicate(sender='tkc-b', recipient='tkc-a')
        self.assertEqual(self.rows('communications'), [])
        self.assertFalse(any(row['source_kind'] == 'communication' for row in self.rows('acquaintances')))

    def test_paused_custom_person_stays_lazy_after_approval_and_resumes_current_profile_on_contact(self):
        profile = self.awaken_known_custom_person()
        identity = profile['characterId']
        pending = self.characters.save(self.owner, {'characterId': identity, 'revision': profile['revision'],
            'text': '重新定档后负责夜间花材配送的普通店员。', 'title': '林棠新档', 'requestId': secrets.token_hex(16)})
        self.game.sync_profile_actors()
        actor = next(row for row in self.rows('actors') if row['id'] == identity)
        self.assertEqual(actor['active'], 0)
        self.assertTrue(any(row['key'] == 'profile-paused:' + identity for row in self.rows('metadata')))
        with self.assertRaises(AccountError):
            self.communicate(recipient=identity)
        self.assertEqual(len(self.rows('communications')), 1)
        self.characters.admin_review_profile(self.owner, pending['id'], {'revision': pending['revision'], 'approved': True,
            'reason': '重新核定人物', 'requestId': secrets.token_hex(16)})
        self.game.sync_profile_actors()
        self.assertEqual(next(row for row in self.rows('actors') if row['id'] == identity)['active'], 0)
        with self.game.connect() as db:
            candidate = self.game.known_contact_actor(db, 'tkc-a', identity)
            self.assertEqual((candidate['active'], candidate['description'], candidate['profile_title']),
                             (0, pending['text'], pending['title']))
        self.communicate(recipient=identity)
        resumed = next(row for row in self.rows('actors') if row['id'] == identity)
        self.assertEqual((resumed['active'], resumed['description'], resumed['profile_title']),
                         (1, pending['text'], pending['title']))
        self.assertFalse(any(row['key'] == 'profile-paused:' + identity for row in self.rows('metadata')))
        self.assertEqual(len(self.rows('communications')), 2)

    def test_explicit_admin_disable_cannot_be_bypassed_by_reapproval_or_awaken_proposal(self):
        profile = self.awaken_known_custom_person()
        identity = profile['characterId']
        actor = next(row for row in self.rows('actors') if row['id'] == identity)
        admin = AdminStore(self.game, None)
        admin._actor_edit(self.owner, {'type': 'actor_edit', 'id': identity, 'revision': actor['revision'],
            'patch': {'active': False}}, secrets.token_hex(16))
        pending = self.characters.save(self.owner, {'characterId': identity, 'revision': profile['revision'],
            'text': '重新审核后的花店人物资料。', 'requestId': secrets.token_hex(16)})
        self.game.sync_profile_actors()
        self.characters.admin_review_profile(self.owner, pending['id'], {'revision': pending['revision'], 'approved': True,
            'reason': '仅审核背景资料', 'requestId': secrets.token_hex(16)})
        self.game.sync_profile_actors()
        with self.game.connect() as db:
            self.assertFalse(self.game.knows_actor(db, 'tkc-a', identity))
        with self.assertRaises(AccountError):
            self.communicate(recipient=identity)
        task = self.command('寻找花店店员，让他回来联系我。')
        with self.assertRaises(AccountError):
            self.execute([{'type': 'npc_awaken', 'characterId': identity,
                           'source': {'kind': 'player_request', 'id': task['id']}, 'reason': '重新找到花店店员。'}], task=task)
        with self.assertRaises(AccountError) as blocked_claim:
            self.join(self.other, identity)
        self.assertEqual(blocked_claim.exception.status, 409)
        self.assertIsNone(self.game.player(self.other))
        self.assertEqual(next(row for row in self.rows('actors') if row['id'] == identity)['active'], 0)
        self.assertTrue(any(row['key'] == 'actor-disabled:' + identity for row in self.rows('metadata')))
        self.assertEqual(len(self.rows('communications')), 1)
        current_actor = next(row for row in self.rows('actors') if row['id'] == identity)
        admin._actor_edit(self.owner, {'type': 'actor_edit', 'id': identity, 'revision': current_actor['revision'],
            'patch': {'active': True}}, secrets.token_hex(16))
        self.assertFalse(any(row['key'] == 'actor-disabled:' + identity for row in self.rows('metadata')))
        self.join(self.other, identity)
        self.assertEqual(self.game.player(self.other)['id'], identity)
        restored = next(row for row in self.rows('actors') if row['id'] == identity)
        self.assertEqual((restored['active'], restored['description']), (1, pending['text']))
        self.assertFalse(any(row['key'] == 'profile-paused:' + identity for row in self.rows('metadata')))

    def test_fiction_dreams_and_previous_life_in_reviewed_profiles_never_establish_real_acquaintance(self):
        current = self.profiles['tkc-a']
        cases = ('小说中我认识内城大小姐。', '我前世认识内城大小姐。', '故事里我与修伞匠是多年朋友。',
                 '梦中我认识修伞匠。', '我写道：我认识修伞匠。')
        for text in cases:
            with self.subTest(text=text):
                updated = self.characters.admin_save_profile(self.owner, current['id'], {'revision': current['revision'],
                    'text': text, 'requestId': secrets.token_hex(16)})
                self.characters.admin_review_profile(self.owner, updated['id'], {'revision': updated['revision'], 'approved': True,
                    'reason': '核定角色的文学创作与主观想法', 'requestId': secrets.token_hex(16)})
                if not self.game.game_status()['started']:
                    self.start()
                    self.join()
                self.game.sync_profile_actors()
                self.assertEqual({row['id'] for row in self.rows('actors')}, {'tkc-a'})
                self.assertEqual(self.rows('acquaintances'), [])
                current = updated

    def test_reviewed_third_person_old_friend_by_profile_names_remains_unawakened_on_get(self):
        self.assert_named_third_person_contact_is_lazy('张伟是王梓珏的老朋友。', '老朋友')

    def test_reviewed_reversed_third_person_coworker_by_profile_names_remains_unawakened_on_get(self):
        self.assert_named_third_person_contact_is_lazy('王梓珏是张伟的同事。', '同事')

    def test_third_person_fictional_and_previous_life_relationships_do_not_create_edges(self):
        texts = ('小说中张伟是王梓珏的老朋友。', '前世张伟是王梓珏的老朋友。',
                 '小说中王梓珏是张伟的同事。', '前世王梓珏是张伟的同事。')
        current = self.approve_named_profile_pair(texts[0])
        self.start()
        self.join()
        for index, text in enumerate(texts):
            with self.subTest(text=text):
                if index:
                    updated = self.characters.admin_save_profile(self.owner, current['id'], {'revision': current['revision'],
                        'text': text, 'title': '张伟', 'requestId': secrets.token_hex(16)})
                    self.characters.admin_review_profile(self.owner, updated['id'], {'revision': updated['revision'], 'approved': True,
                        'reason': '核定档案中的文学创作与主观描述', 'requestId': secrets.token_hex(16)})
                    current = updated
                self.game.sync_profile_actors()
                self.assertEqual(self.rows('acquaintances'), [])
                self.assertEqual(self.game.contacts(self.player)['contacts'], [])
                self.assertEqual({row['id'] for row in self.rows('actors')}, {'tkc-a'})

    def test_three_person_event_profile_names_establish_only_the_confirmed_pair(self):
        self.approve_named_profile_pair('在外城街口生活的普通居民。')
        self.start()
        self.join()
        self.actor('tkc-npc')
        self.actor('tkc-b')
        participants = ['tkc-a', 'tkc-npc', 'tkc-b']
        for summary in ('张伟明天将与王梓珏交谈，卖报人在场。', '张伟没有与王梓珏交谈，卖报人在场。'):
            with self.subTest(summary=summary):
                self.execute([], participants=participants, summary=summary)
                self.assertEqual(self.rows('acquaintances'), [])
        event = self.execute([], participants=participants, summary='张伟与王梓珏当面交谈，卖报人在旁整理报纸。')
        relationships = self.rows('acquaintances')
        self.assertEqual({(row['actor_id'], row['target_actor_id']) for row in relationships},
                         {('tkc-a', 'tkc-npc'), ('tkc-npc', 'tkc-a')})
        self.assertTrue(all(row['source_id'] == event['id'] for row in relationships))
        with self.game.connect() as db:
            self.assertFalse(self.game.knows_actor(db, 'tkc-a', 'tkc-b'))
            self.assertFalse(self.game.knows_actor(db, 'tkc-b', 'tkc-a'))
            self.assertFalse(self.game.knows_actor(db, 'tkc-b', 'tkc-npc'))

    def test_reviewed_hearsay_and_previous_life_text_do_not_create_personal_relationship(self):
        current = self.profiles['tkc-a']
        updated = self.characters.admin_save_profile(self.owner, current['id'], {'revision': current['revision'],
            'text': '我听说内城大小姐很有名。我觉得我与修伞匠前世认识，想要结交他。', 'requestId': secrets.token_hex(16)})
        self.characters.admin_review_profile(self.owner, updated['id'], {'revision': updated['revision'], 'approved': True,
            'reason': '保留角色主观想法', 'requestId': secrets.token_hex(16)})
        self.start()
        self.join()
        self.assertEqual({row['id'] for row in self.rows('actors')}, {'tkc-a'})
        self.assertEqual(self.rows('acquaintances'), [])

    def test_acquaintance_cannot_convert_previous_life_claim_into_contact_authority(self):
        self.start()
        self.join()
        self.actor('tkc-npc')
        source = self.event(['tkc-a', 'tkc-npc'], '街头住民声称自己与修伞匠前世认识。')
        with self.assertRaises(AccountError):
            self.execute([{'type': 'acquaintance', 'actorId': 'tkc-a', 'targetActorId': 'tkc-npc', 'sourceEventId': source}])
        self.assertEqual(self.rows('acquaintances'), [])
        with self.assertRaises(AccountError):
            self.communicate()

    def test_unknown_public_npc_portrait_requires_the_same_personal_acquaintance(self):
        profile = self.characters.save(self.owner, {'characterId': 'tkc-npc', 'revision': self.profiles['tkc-npc']['revision'],
            'text': self.profiles['tkc-npc']['text'], 'photo': portrait(), 'requestId': secrets.token_hex(16)})
        self.characters.admin_review_profile(self.owner, profile['id'], {'revision': profile['revision'], 'approved': True,
            'reason': '核定画像', 'requestId': secrets.token_hex(16)})
        self.start()
        self.join()
        self.actor('tkc-npc')
        self.assertTrue(next(row for row in self.rows('actors') if row['id'] == 'tkc-npc')['portrait_url'])
        with self.assertRaises(AccountError) as denied:
            self.game.portrait(self.player, 'tkc-npc')
        self.assertEqual(denied.exception.status, 404)
        self.acquaint()
        self.assertTrue(self.game.portrait(self.player, 'tkc-npc').startswith(b'\x89PNG'))

    def test_profile_assignment_and_third_party_claim_do_not_awaken_unknown_people(self):
        current = self.profiles['tkc-a']
        for text in ('街头住民负责调查内城大小姐的行踪。', '骗子声称我认识内城大小姐。'):
            with self.subTest(text=text):
                updated = self.characters.admin_save_profile(self.owner, current['id'], {'revision': current['revision'],
                    'text': text, 'requestId': secrets.token_hex(16)})
                self.characters.admin_review_profile(self.owner, updated['id'], {'revision': updated['revision'], 'approved': True,
                    'reason': '核定角色的活动与遭遇', 'requestId': secrets.token_hex(16)})
                if not self.game.game_status()['started']:
                    self.start()
                    self.join()
                self.game.sync_profile_actors()
                self.assertEqual({row['id'] for row in self.rows('actors')}, {'tkc-a'})
                self.assertEqual(self.rows('acquaintances'), [])
                current = updated

    def test_secret_profile_words_cannot_reveal_unknown_npc_candidates(self):
        secret = '赤霞蓝鲸债务九万三千元'
        current = self.profiles['tkc-npc']
        updated = self.characters.admin_save_profile(self.owner, current['id'], {'revision': current['revision'],
            'text': '经营普通修伞摊。秘密：' + secret + '，尚未告诉任何人。', 'requestId': secrets.token_hex(16)})
        self.characters.admin_review_profile(self.owner, updated['id'], {'revision': updated['revision'], 'approved': True,
            'reason': '核定私密人物背景', 'requestId': secrets.token_hex(16)})
        self.start()
        self.join()
        task = self.task(self.command('查一查' + secret + '的事情。')['id'])
        for role in ('secretary', 'npc'):
            with self.subTest(role=role):
                context, _ = self.game.context(task, role)
                self.assertNotIn('tkc-npc', packed(context['npcCandidates']))
                self.assertNotIn(secret, packed(context['npcCandidates']))
        director, _ = self.game.context(task, 'director')
        self.assertIn('tkc-npc', packed(director['npcCandidates']))
        self.assertIn(secret, packed(director['npcCandidates']))

    def test_completed_meeting_is_not_erased_by_a_later_appointment(self):
        self.start()
        self.join()
        self.actor('tkc-npc')
        summary = '街头住民与修伞匠当面交谈，并约定明天下午再看新货。'
        source = self.event(['tkc-a', 'tkc-npc'], summary)
        self.execute([{'type': 'acquaintance', 'actorId': 'tkc-a', 'targetActorId': 'tkc-npc', 'sourceEventId': source}])
        self.assertEqual(len(self.rows('acquaintances')), 2)

    def test_acquaintance_rejects_negation_future_biography_and_other_peoples_conversation(self):
        self.start()
        self.join()
        self.actor('tkc-b')
        self.actor('tkc-npc')
        cases = [
            ('街头住民没有与修伞匠交谈。', ['tkc-a', 'tkc-npc']),
            ('街头住民计划与修伞匠当面交谈。', ['tkc-a', 'tkc-npc']),
            ('街头住民收到一封介绍卖报人生平的信。', ['tkc-a', 'tkc-b']),
            ('修伞匠与卖报人交谈，街头住民在旁整理工具。', ['tkc-a', 'tkc-npc', 'tkc-b'])]
        for summary, participants in cases:
            target = 'tkc-b' if '生平' in summary else 'tkc-npc'
            source = self.event(participants, summary)
            with self.subTest(summary=summary), self.assertRaises(AccountError):
                self.execute([{'type': 'acquaintance', 'actorId': 'tkc-a', 'targetActorId': target, 'sourceEventId': source}])
            self.assertEqual(self.rows('acquaintances'), [])

    def test_named_real_conversation_establishes_personal_acquaintance(self):
        self.start()
        self.join()
        self.actor('tkc-npc')
        source = self.event(['tkc-a', 'tkc-npc'], '街头住民与修伞匠当面交谈，并交换姓名与联系方法。')
        self.execute([{'type': 'acquaintance', 'actorId': 'tkc-a', 'targetActorId': 'tkc-npc', 'sourceEventId': source}])
        self.communicate()
        self.assertEqual(len(self.rows('communications')), 1)

    def test_high_status_player_can_meet_ordinary_person_without_testing_own_status(self):
        self.start()
        self.join(identity='tkc-noble')
        self.actor('tkc-npc')
        with self.game.connect() as db:
            db.execute("UPDATE actors SET location_id='tk-outer',observed_location_id='tk-outer' WHERE id='tkc-noble'")
        source = self.event(['tkc-noble', 'tkc-npc'], '内城大小姐与修伞匠当面交谈，并交换姓名与联系方法。')
        self.execute([{'type': 'acquaintance', 'actorId': 'tkc-noble', 'targetActorId': 'tkc-npc', 'sourceEventId': source}])
        self.communicate(sender='tkc-noble')
        self.assertEqual(len(self.rows('communications')), 1)

    def test_legacy_round_baseline_cannot_reactivate_all_catalogue_people_on_end(self):
        for identity in ('tkc-a', 'tkc-b', 'tkc-npc', 'tkc-noble'):
            self.actor(identity)
        self.start()
        with self.game.connect() as db:
            session = db.execute('SELECT id,baseline FROM game_sessions WHERE ended_at IS NULL').fetchone()
            baseline = json.loads(session['baseline'])
            baseline.pop('peopleRulesVersion')
            db.execute('UPDATE game_sessions SET baseline=? WHERE id=?', (packed(baseline), session['id']))
            db.execute("DELETE FROM metadata WHERE key='people-rules-v1'")
        self.game = self.reopen()
        self.assertTrue(all(row['active'] == 0 for row in self.rows('actors')))
        self.game.end_game(self.owner, {'requestId': secrets.token_hex(16)})
        self.assertTrue(all(row['active'] == 0 for row in self.rows('actors')))
        self.assertEqual(self.game.bootstrap(self.player)['characters'], [])
        self.start()
        self.assertTrue(all(row['active'] == 0 for row in self.rows('actors')))

    def test_executed_real_meeting_automatically_establishes_both_peoples_acquaintance(self):
        self.start()
        self.join()
        self.actor('tkc-npc')
        event = self.execute([], participants=['tkc-a', 'tkc-npc'],
                             summary='街头住民与修伞匠当面交谈，并交换姓名与联系方法。')
        relationships = self.rows('acquaintances')
        self.assertEqual({(row['actor_id'], row['target_actor_id']) for row in relationships},
                         {('tkc-a', 'tkc-npc'), ('tkc-npc', 'tkc-a')})
        self.assertTrue(all(row['source_kind'] == 'event' and row['source_id'] == event['id'] for row in relationships))
        self.communicate()
        self.communicate(sender='tkc-npc', recipient='tkc-a')
        self.assertEqual(len(self.rows('communications')), 2)

    def test_executed_colocated_state_change_does_not_automatically_establish_acquaintance(self):
        self.start()
        self.join()
        self.actor('tkc-npc')
        event = self.execute([{'type': 'status', 'actorId': 'tkc-a', 'status': '整理衣物', 'expectedRevision': 0}],
                             participants=['tkc-a', 'tkc-npc'], summary='街头住民整理衣物，修伞匠在旁修伞。')
        self.assertTrue(event['id'])
        self.assertEqual(self.rows('acquaintances'), [])
        with self.assertRaises(AccountError):
            self.communicate()

    def test_new_npc_source_metadata_is_archived_then_removed_from_the_next_round(self):
        self.start()
        session_id = self.game.game_status()['sessionId']
        self.join()
        task = self.command('在外城街口找一个卖花人并与他交谈。')
        source = {'kind': 'player_request', 'id': task['id']}
        self.execute([{'type': 'npc_create', 'name': '街口卖花人', 'description': '在外城街口摆摊的普通卖花人。',
                       'locationId': 'tk-outer', 'source': source, 'relatedActorIds': ['tkc-a'], 'requiresAdmin': False}], task=task)
        new_actor = next(row for row in self.rows('actors') if row['name'] == '街口卖花人')
        key = 'npc-source:' + new_actor['id']
        current = next(row for row in self.rows('metadata') if row['key'] == key)
        self.assertEqual(json.loads(current['value']), source)
        flags = ['profile-paused:' + new_actor['id'], 'actor-disabled:' + new_actor['id']]
        with self.game.connect() as db:
            for flag in flags:
                db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', (flag, '1'))
        self.game.end_game(self.owner, {'requestId': secrets.token_hex(16)})
        transient_prefixes = ('npc-source:', 'profile-paused:', 'actor-disabled:')
        self.assertFalse(any(row['key'].startswith(transient_prefixes) for row in self.rows('metadata')))
        self.assertNotIn(new_actor['id'], {row['id'] for row in self.rows('actors')})
        archive = self.game.session_log(self.owner, session_id)
        archived_source = next(row for row in archive['source']['game']['metadata'] if row['key'] == key)
        self.assertEqual(json.loads(archived_source['value']), source)
        self.assertTrue(set(flags) <= {row['key'] for row in archive['source']['game']['metadata']})
        self.assertTrue(any(row['id'] == new_actor['id'] for row in archive['source']['game']['actors']))
        self.start()
        self.assertFalse(any(row['key'].startswith(transient_prefixes) for row in self.rows('metadata')))

    def test_round_reset_restores_the_opening_pause_and_admin_disable_markers(self):
        self.actor('tkc-npc')
        self.actor('tkc-noble')
        with self.game.connect() as db:
            db.execute("UPDATE actors SET active=0 WHERE id IN ('tkc-npc','tkc-noble')")
            db.execute("INSERT INTO metadata VALUES ('actor-disabled:tkc-npc','1')")
            db.execute("INSERT INTO metadata VALUES ('profile-paused:tkc-noble','1')")
        expected = {'actor-disabled:tkc-npc': '1', 'profile-paused:tkc-noble': '1'}
        self.start()
        with self.game.connect() as db:
            db.execute("DELETE FROM metadata WHERE key IN ('actor-disabled:tkc-npc','profile-paused:tkc-noble')")
            db.execute("UPDATE actors SET active=1 WHERE id IN ('tkc-npc','tkc-noble')")
        self.game.end_game(self.owner, {'requestId': secrets.token_hex(16)})
        actual = {row['key']: row['value'] for row in self.rows('metadata') if row['key'] in expected}
        self.assertEqual(actual, expected)
        self.assertTrue(all(row['active'] == 0 for row in self.rows('actors')))
        self.game = self.reopen()
        actual = {row['key']: row['value'] for row in self.rows('metadata') if row['key'] in expected}
        self.assertEqual(actual, expected)

    def test_migration_retires_an_unsourced_catalogue_actor_without_removing_its_row(self):
        self.actor('tkc-npc')
        with self.game.connect() as db:
            db.execute("DELETE FROM metadata WHERE key='people-rules-v2'")
        self.game = self.reopen()
        actor = next(row for row in self.rows('actors') if row['id'] == 'tkc-npc')
        self.assertEqual(actor['active'], 0)
        self.assertIn('tkc-npc', self.game.people_templates())

    def legacy_prelude_binding(self):
        self.actor('tkc-npc')
        with self.game.connect() as db:
            db.execute('INSERT INTO players VALUES (?,?)', (self.player['id'], 'tkc-npc'))
            db.execute('INSERT INTO secretaries VALUES (?,?,1)', (self.player['id'], packed({'prompt': '旧轮秘书设置'})))
            db.execute("INSERT INTO resources VALUES ('tkc-npc','元',5000000,1,'旧版初始账本')")

    def test_startup_retires_a_legacy_prelude_claim_and_ledger_without_spawning_its_person(self):
        self.legacy_prelude_binding()
        self.game = self.reopen()
        self.assertEqual(self.rows('players'), [])
        self.assertEqual(self.rows('secretaries'), [])
        self.assertEqual(next(row for row in self.rows('actors') if row['id'] == 'tkc-npc')['active'], 0)
        self.assertEqual(self.rows('resources')[0]['balance'], 5000000)
        retired = next(row for row in self.rows('metadata') if row['key'].startswith('people-retired-prelude-bindings:'))
        self.assertEqual(json.loads(retired['value'])['players'][0]['actor_id'], 'tkc-npc')

    def test_start_does_not_restore_a_legacy_claim_or_use_a_seed_ledger_as_awakening_evidence(self):
        self.legacy_prelude_binding()
        self.start()
        with self.game.connect() as db:
            baseline = json.loads(db.execute('SELECT baseline FROM game_sessions').fetchone()[0])
        self.assertEqual(baseline['game']['players'], [])
        self.assertEqual(baseline['game']['secretaries'], [])
        self.join()
        self.game.end_game(self.owner, {'requestId': secrets.token_hex(16)})
        self.assertEqual(self.rows('players'), [])
        self.assertFalse(any(row['active'] for row in self.rows('actors')))

    def test_restart_during_an_active_round_preserves_a_real_current_claim(self):
        self.start()
        self.join()
        self.game = self.reopen()
        self.assertEqual(self.rows('players')[0]['actor_id'], 'tkc-a')
        self.assertEqual(next(row for row in self.rows('actors') if row['id'] == 'tkc-a')['active'], 1)

    def test_each_start_excludes_an_unsourced_candidate_from_the_opening_baseline(self):
        self.actor('tkc-npc')
        self.start()
        with self.game.connect() as db:
            baseline = json.loads(db.execute('SELECT baseline FROM game_sessions').fetchone()[0])
        self.assertEqual(next(row for row in baseline['game']['actors'] if row['id'] == 'tkc-npc')['active'], 0)
        self.game.end_game(self.owner, {'requestId': secrets.token_hex(16)})
        self.start()
        self.assertFalse(any(row['active'] for row in self.rows('actors')))

    def test_source_backed_awakening_survives_start_and_end(self):
        with self.game.connect() as db:
            self.game._awaken_person(db, 'tkc-npc', {'kind': 'setting', 'id': 'confirmed-background'}, '已有设定中的具体人物。')
        self.start()
        self.game.end_game(self.owner, {'requestId': secrets.token_hex(16)})
        self.assertEqual(next(row for row in self.rows('actors') if row['id'] == 'tkc-npc')['active'], 1)

    def test_legacy_round_reset_does_not_restore_a_bare_catalogue_activation(self):
        self.actor('tkc-npc')
        self.start()
        with self.game.connect() as db:
            row = db.execute('SELECT id,baseline FROM game_sessions').fetchone()
            baseline = json.loads(row['baseline'])
            next(actor for actor in baseline['game']['actors'] if actor['id'] == 'tkc-npc')['active'] = 1
            db.execute('UPDATE game_sessions SET baseline=? WHERE id=?', (packed(baseline), row['id']))
        self.game.end_game(self.owner, {'requestId': secrets.token_hex(16)})
        self.assertEqual(next(row for row in self.rows('actors') if row['id'] == 'tkc-npc')['active'], 0)

    def population_create(self, source, name='工人代表王安'):
        return {'type': 'npc_create', 'name': name, 'description': '外城工棚的普通工人，受同伴推选商议雇工报酬。',
                'locationId': 'tk-outer', 'source': source, 'relatedActorIds': ['tkc-a'], 'requiresAdmin': False}

    def test_population_demand_recognizes_counts_groups_and_leaves_single_people_and_prices_alone(self):
        for phrase in ('找100个工人来。', '招募一百名工人。', '找１００个工人。', '雇两名技工。',
                       '找一批工人。', '召集全体居民。', '找100位机械师。', '找100个建筑工人。', '找100个熟练的工人。',
                       '招100个杂工。', 'hire 100 workers', 'find one hundred workers'):
            with self.subTest(phrase=phrase):
                self.assertTrue(self.game._collective_demand(phrase))
        for phrase in ('花100元找一名工人。', '找一个工人。', '需要100个零件。', '寻找修伞匠和卖报人，分别询价。'):
            with self.subTest(phrase=phrase):
                self.assertFalse(self.game._collective_demand(phrase))

    def test_create_and_awaken_share_a_hard_limit_even_with_admin_approval(self):
        self.start()
        self.join()
        task = self.command('寻找修伞匠、卖报人和一个普通帮手。')
        source = {'kind': 'player_request', 'id': task['id']}
        mutations = [{'type': 'npc_awaken', 'characterId': identity, 'source': source, 'reason': '到街口寻找当班的人。'}
                     for identity in ('tkc-npc', 'tkc-b')]
        mutations.append(self.population_create(source))
        with self.assertRaisesRegex(AccountError, '创建与唤起合计最多两位'):
            self.execute(mutations, task=task, admin=True)
        self.assertEqual({row['id'] for row in self.rows('actors')}, {'tkc-a'})
        self.assertEqual(self.rows('npc_portrait_jobs'), [])

    def test_hundred_workers_accept_one_representative_without_creating_the_workforce(self):
        self.start()
        self.join()
        task = self.command('在外城街口找100个工人来，请代表先商议报酬。')
        source = {'kind': 'player_request', 'id': task['id']}
        event = self.execute([self.population_create(source)], task=task,
                             summary='街头住民与工人代表王安商议招募100名工人的报酬。')
        people = self.rows('actors')
        self.assertEqual(len(people), 2)
        self.assertEqual(sum(row['name'] == '工人代表王安' for row in people), 1)
        self.assertEqual(len(self.rows('npc_portrait_jobs')), 1)
        self.assertEqual(len(event['confirmedEffects']), 1)
        self.assertEqual(self.rows('resources'), [])
        self.assertIn('100名工人', event['summary'])

    def test_collective_request_rejects_two_creates_awakenings_or_mixed_operations_atomically(self):
        self.start()
        self.join()
        for mode in ('create', 'awaken', 'mixed'):
            with self.subTest(mode=mode):
                task = self.command('在外城街口招募100名工人。')
                source = {'kind': 'player_request', 'id': task['id']}
                create = self.population_create(source)
                awaken = {'type': 'npc_awaken', 'characterId': 'tkc-npc', 'source': source, 'reason': '请手艺人代表工人商议报酬。'}
                mutations = ([create, dict(create, name='另一名工人')] if mode == 'create' else
                             [awaken, dict(awaken, characterId='tkc-b')] if mode == 'awaken' else [create, awaken])
                with self.assertRaisesRegex(AccountError, '群体行动只引入一位代表'):
                    self.execute(mutations, task=task, admin=True)
                self.assertEqual({row['id'] for row in self.rows('actors')}, {'tkc-a'})
                self.assertEqual(self.rows('npc_portrait_jobs'), [])
                self.assertEqual(self.rows('events'), [])

    def test_collective_request_cannot_substitute_a_different_source_to_avoid_the_single_representative(self):
        self.start()
        self.join()
        source_event = self.event(['tkc-a'], '街头住民得到外城工棚的营业消息。')
        task = self.command('我要找100个工人来。')
        source = {'kind': 'event', 'id': source_event}
        with self.assertRaisesRegex(AccountError, '群体行动只引入一位代表'):
            self.execute([self.population_create(source), self.population_create(source, '另一名工人')], task=task)
        self.assertEqual({row['id'] for row in self.rows('actors')}, {'tkc-a'})

    def test_group_representative_survives_restart_and_cannot_expand_via_follow_up_events(self):
        self.start()
        session_id = self.game.game_status()['sessionId']
        self.join()
        first = self.command('找一百名工人，由一个代表商议报酬。')
        event = self.execute([self.population_create({'kind': 'player_request', 'id': first['id']})], task=first,
                             summary='工人代表王安与街头住民商议招募一百名工人的报酬。')
        representative = next(row for row in self.rows('actors') if row['name'] == '工人代表王安')
        self.game = self.reopen()
        followup = self.command('继续按照已经发生的商议寻找帮手。')
        source = {'kind': 'event', 'id': event['id']}
        with self.assertRaisesRegex(AccountError, '已有代表'):
            self.execute([self.population_create(source, '第二名工人')], task=followup)
        # A follow-up without a new person keeps the same root, even when its
        # summary omits the workforce number entirely.
        with self.game.connect() as db:
            db.execute('UPDATE tasks SET event_id=? WHERE id=?', (event['id'], followup['id']))
        context, _ = self.game.context(self.task(followup['id']), 'secretary')
        self.assertTrue(context['npcPopulationPolicy']['collectiveRequest'])
        self.assertEqual(context['npcPopulationPolicy']['maxIntroductions'], 1)
        self.assertEqual(context['npcPopulationPolicy']['representatives'][0]['actorId'], representative['id'])
        followup_event = self.execute([], task=followup, participants=['tkc-a', representative['id']], summary='双方继续商议报酬。')
        second_followup = self.command('继续处理商议。')
        with self.assertRaisesRegex(AccountError, '已有代表'):
            self.execute([self.population_create({'kind': 'event', 'id': followup_event['id']}, '第三名工人')], task=second_followup)
        self.assertEqual(len(self.rows('actors')), 2)
        self.assertEqual(len(self.rows('npc_portrait_jobs')), 1)
        self.game.end_game(self.owner, {'requestId': secrets.token_hex(16)})
        self.assertFalse(any(row['key'].startswith('npc-source:population') for row in self.rows('metadata')))
        archive = self.game.session_log(self.owner, session_id)
        self.assertTrue(any(row['key'].startswith('npc-source:population') for row in archive['source']['game']['metadata']))

    def test_two_independently_needed_people_can_still_be_awakened_in_one_action(self):
        self.start()
        self.join()
        task = self.command('寻找修伞匠和卖报人，分别询问修伞价格和报纸销路。')
        source = {'kind': 'player_request', 'id': task['id']}
        self.execute([{'type': 'npc_awaken', 'characterId': identity, 'source': source, 'reason': '在街口分别寻找两项不同服务。'}
                      for identity in ('tkc-npc', 'tkc-b')], task=task)
        self.assertEqual({row['id'] for row in self.rows('actors')}, {'tkc-a', 'tkc-npc', 'tkc-b'})

    def test_unmet_collective_representative_is_reusable_by_director_without_granting_secretary_contact(self):
        self.start()
        self.join()
        task = self.command('找100名工人，先查明一个可商议的工人代表。')
        mutation = self.population_create({'kind': 'player_request', 'id': task['id']})
        mutation['relatedActorIds'] = []
        event = self.execute([mutation], task=task, summary='街头住民得知工人代表王安可以商议招募100名工人的渠道。')
        representative = next(row['id'] for row in self.rows('actors') if row['name'] == '工人代表王安')
        followup = self.command('继续跟进原工人代表的事情，先不联系他。')
        with self.game.connect() as db:
            db.execute('UPDATE tasks SET event_id=? WHERE id=?', (event['id'], followup['id']))
            self.assertFalse(self.game.knows_actor(db, 'tkc-a', representative))
        secretary_context, _ = self.game.context(self.task(followup['id']), 'secretary')
        director_context, _ = self.game.context(self.task(followup['id']), 'director')
        self.assertNotIn(representative, {item['actorId'] for item in secretary_context['npcPopulationPolicy']['representatives']})
        self.assertNotIn(representative, {item['id'] for item in secretary_context['characters']})
        self.assertIn(representative, {item['actorId'] for item in director_context['npcPopulationPolicy']['representatives']})
        self.assertNotIn(representative, {item['id'] for item in self.game.contacts(self.player)['contacts']})
        with self.assertRaises(AccountError) as blocked:
            self.game.conversation(self.player, representative)
        self.assertEqual(blocked.exception.status, 404)
        with self.assertRaisesRegex(AccountError, '已有代表'):
            self.execute([self.population_create({'kind': 'event', 'id': event['id']}, '第二名工人')], task=followup)
        self.assertEqual(len(self.rows('actors')), 2)

    def test_collective_message_send_counts_implicit_awakening_before_any_delivery(self):
        self.start()
        self.join()
        self.actor('tkc-npc')
        source = self.event(['tkc-a', 'tkc-npc'], '双方商议寻找100名工人的招募渠道。')
        with self.game.connect() as db:
            for target in ('tkc-b', 'tkc-noble'):
                self.game._acquaint(db, 'tkc-npc', target, 'introduction', 'verified-contact-' + target, '既有核定联系人')
            task = dict(self.game._new_task(db, 'tkc-npc', '询问招募渠道。', 'reaction', event_id=source))
        before_people, before_portraits = self.rows('actors'), self.rows('npc_portrait_jobs')
        messages = [{'type': 'message_send', 'actorId': 'tkc-npc', 'targetActorId': target, 'text': '请问哪里可以打听招募渠道？'}
                    for target in ('tkc-b', 'tkc-noble')]
        with self.assertRaisesRegex(AccountError, '群体行动只引入一位代表'):
            self.execute(messages, task=task, participants=['tkc-npc', 'tkc-b', 'tkc-noble'], admin=True)
        self.assertEqual(self.rows('actors'), before_people)
        self.assertEqual(self.rows('npc_portrait_jobs'), before_portraits)
        self.assertEqual(self.rows('direct_messages'), [])
        mixed = [messages[0], self.population_create({'kind': 'event', 'id': source})]
        with self.assertRaisesRegex(AccountError, '群体行动只引入一位代表'):
            self.execute(mixed, task=task, participants=['tkc-npc', 'tkc-b'], admin=True)
        self.assertEqual(self.rows('actors'), before_people)

    def test_secretary_contact_propagates_group_source_to_npc_reply_tasks(self):
        self.start()
        self.join()
        with self.game.connect() as db:
            self.game._acquaint(db, 'tkc-a', 'tkc-b', 'introduction', 'verified-first-contact', '既有核定联系人')
            self.game._acquaint(db, 'tkc-b', 'tkc-noble', 'introduction', 'verified-second-contact', '既有核定联系人')
        command = self.command('找100个工人，先联系卖报人打听渠道。')
        with self.game.connect() as db:
            self.game._communicate(db, 'tkc-a', 'tkc-b', '请问招募工人的渠道。', command['id'], 'population-secretary-contact')
            task = dict(db.execute("SELECT * FROM tasks WHERE kind='npc_contact' AND actor_id='tkc-b'").fetchone())
        context, _ = self.game.context(self.task(task['id']), 'npc')
        self.assertTrue(context['npcPopulationPolicy']['collectiveRequest'])
        self.assertEqual(context['npcPopulationPolicy']['representatives'][0]['actorId'], 'tkc-b')
        with self.assertRaisesRegex(AccountError, '已有代表'):
            self.execute([{'type': 'message_send', 'actorId': 'tkc-b', 'targetActorId': 'tkc-noble', 'text': '请问招募工人的渠道。'}],
                         task=task, participants=['tkc-b', 'tkc-noble'], admin=True)
        self.assertEqual({row['id'] for row in self.rows('actors')}, {'tkc-a', 'tkc-b'})

    def test_collective_plan_keeps_original_representative_after_unrelated_events_and_news_sweeps(self):
        self.start()
        self.join()
        task = self.command('找100名工人，先由代表商议，长期跟进招募进度。')
        self.execute([self.population_create({'kind': 'player_request', 'id': task['id']}),
                      {'type': 'plan', 'actorId': 'tkc-a', 'text': '继续跟进100名工人的招募渠道。', 'trigger': 'event', 'expectedRevision': 0}],
                     task=task, summary='街头住民与工人代表王安商议招募100名工人的渠道，并记下跟进计划。')
        representative = next(row['id'] for row in self.rows('actors') if row['name'] == '工人代表王安')
        unrelated = self.execute([{'type': 'status', 'actorId': 'tkc-a', 'status': '收到集市日期', 'expectedRevision': 1}],
                                 summary='街头住民收到下一周的集市日期。')['id']
        with self.game.connect() as db:
            db.execute("UPDATE events SET visibility='public' WHERE id=?", (unrelated,))
            followup = dict(db.execute("SELECT * FROM tasks WHERE kind='plan_check' AND event_id=?", (unrelated,)).fetchone())
        context, _ = self.game.context(self.task(followup['id']), 'secretary')
        self.assertTrue(context['npcPopulationPolicy']['collectiveRequest'])
        self.assertEqual(context['npcPopulationPolicy']['representatives'][0]['actorId'], representative)
        with self.assertRaisesRegex(AccountError, '已有代表'):
            self.execute([self.population_create({'kind': 'event', 'id': unrelated}, '第二名工人')], task=followup, admin=True)
        with self.game.connect() as db:
            db.execute('INSERT INTO plans(id,actor_id,text,trigger,state,task_id) VALUES (?,?,?,?,?,?)',
                       ('plan-worker-followup', representative, '继续跟进工人招募。', 'event', 'active', task['id']))
            sweep = dict(self.game._new_task(db, representative, '检查最近新闻与长期计划。', 'reaction',
                                            trigger_key='news:10:' + representative, event_id=unrelated))
        context, _ = self.game.context(self.task(sweep['id']), 'npc')
        self.assertTrue(context['npcPopulationPolicy']['collectiveRequest'])
        with self.assertRaisesRegex(AccountError, '已有代表'):
            self.execute([self.population_create({'kind': 'event', 'id': unrelated}, '第三名工人')], task=sweep, admin=True)
        self.assertEqual(len(self.rows('actors')), 2)
        self.assertEqual(len(self.rows('npc_portrait_jobs')), 1)


if __name__ == '__main__':
    unittest.main()
