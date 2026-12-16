"""Reviewed archives update people already awakened by an actual game need."""
import json
from pathlib import Path
import secrets
import sys
import tempfile
import unittest

SITE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SITE))
from auth import AccountStore
from characters import CharacterStore
from game import GameStore, GameService, TaskRetired, packed
from test_characters import portrait


class ProfileRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.accounts = AccountStore(self.root / 'accounts.sqlite3')
        self.admin = self.accounts.register({'username': '陆白', 'password': 'runtime-admin-password'}, 'admin')[0]
        self.author = self.accounts.register({'username': '档案作者', 'password': 'runtime-author-password'}, 'author')[0]
        self.other = self.accounts.register({'username': '其他作者', 'password': 'runtime-other-password'}, 'other')[0]
        catalogue = self.root / 'characters.json'
        catalogue.write_text(json.dumps({'schemaVersion': 1, 'characters': [
            {'id': 'tkc-banker', 'name': '中央银行行长', 'hint': '预设角色简介', 'group': '当代', 'placeIds': ['tk-001']},
            {'id': 'tkc-receiver', 'name': '事务所老板', 'hint': '收信人原简介', 'group': '当代', 'placeIds': ['tk-002']},
            {'id': 'tkc-old', 'name': '历史人物', 'hint': '旧事', 'group': '历史与传说'}]}), encoding='utf-8')
        places = self.root / 'places.json'
        places.write_text(json.dumps({'schemaVersion': 1, 'buildings': [
            {'id': 'tk-001', 'name': '中央银行'}, {'id': 'tk-002', 'name': '事务所'}]}), encoding='utf-8')
        self.characters = CharacterStore(self.accounts, catalogue, places)
        seed = self.root / 'seed.json'
        seed.write_text(json.dumps({'npcs': [{'id': 'tkc-banker', 'characterId': 'tkc-banker', 'name': '中央银行行长',
                                             'description': '完整原始银行设定', 'locationId': 'tk-001'}]}), encoding='utf-8')
        self.game = GameStore(self.accounts, self.characters, seed_path=seed)

    def save(self, user=None, identity='tkc-banker', **extra):
        payload = {'characterId': identity, 'text': '审核过的新人物设定。', 'title': '周从简', 'requestId': secrets.token_hex(16)}
        payload.update(extra)
        return self.characters.save(user or self.author, payload)

    def approve(self, profile):
        return self.characters.admin_review_profile(self.admin, profile['id'], {'revision': profile['revision'], 'approved': True, 'reason': '定档', 'requestId': secrets.token_hex(16)})

    def actor(self, identity='tkc-banker'):
        with self.game.connect() as db:
            row = db.execute('SELECT * FROM actors WHERE id=?', (identity,)).fetchone()
            return dict(row) if row else None

    def awaken(self, identity='tkc-banker'):
        self.game.sync_profile_actors()
        with self.game.connect() as db:
            self.game._awaken_person(db, identity, {'kind': 'event', 'id': 'fixture-real-game-need'}, '验收场景已经需要此人物。')

    def revision(self):
        with self.game.connect() as db:
            return self.game.world_revision(db)

    def task(self, identity='tkc-banker', kind='reaction', user=None):
        with self.game.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            return self.game._new_task(db, identity, '请依据当前人物档案回应来信。', kind, user['id'] if user else None)

    def test_approved_unclaimed_npc_uses_full_current_archive_photo_and_title(self):
        profile = self.save(photo=portrait())
        self.approve(profile)
        self.assertEqual(self.game.sync_profile_actors(), 0)
        self.assertIsNone(self.actor())
        self.awaken()
        actor = self.actor()
        self.assertEqual((actor['name'], actor['description'], actor['profile_title']), ('中央银行行长', profile['text'], '周从简'))
        self.assertEqual(actor['portrait_url'], profile['photoUrl'])
        self.assertEqual(actor['revision'], 0)
        with self.game.connect() as db:
            metadata = json.loads(db.execute("SELECT value FROM metadata WHERE key='canonical-profile:tkc-banker'").fetchone()[0])
            self.assertEqual(metadata, {'profileId': profile['id'], 'profileRevision': 1, 'title': '周从简'})
        context, history = self.game.context(self.task(), 'npc')
        self.assertEqual((context['actor']['description'], context['actor']['title']), (profile['text'], profile['title']))

    def test_approved_custom_character_stays_candidate_until_a_real_game_need(self):
        profile = self.save(identity=None, name='自建人物', title='林棠', placeIds=['tk-002'])
        self.assertIsNone(self.actor(profile['characterId']))
        self.approve(profile)
        bootstrap = self.game.bootstrap(self.other)
        self.assertNotIn(profile['characterId'], packed(bootstrap['characters']))
        self.assertIsNone(self.actor(profile['characterId']))
        self.awaken(profile['characterId'])
        actor = self.actor(profile['characterId'])
        self.assertEqual((actor['name'], actor['profile_title'], actor['location_id'], actor['description'], actor['active']),
                         ('自建人物', '林棠', 'tk-002', profile['text'], 1))

    def test_pending_archive_does_not_replace_original_npc_persona(self):
        self.awaken()
        self.save(text='未审核的秘密新设定。')
        self.assertEqual(self.game.sync_profile_actors(), 0)
        self.assertEqual(self.actor()['description'], '完整原始银行设定')
        self.assertEqual(self.revision(), 0)

    def test_archive_switch_updates_persona_once_and_invalidates_old_world_review_revision(self):
        first = self.save()
        self.approve(first)
        self.awaken()
        before = self.revision()
        other = self.save(self.other, text='另一份定档后的新设定。', title='赵临川')
        self.approve(other)
        self.assertEqual(self.game.sync_profile_actors(), 1)
        self.assertEqual(self.revision(), before + 1)
        self.assertEqual((self.actor()['description'], self.actor()['profile_title']), (other['text'], other['title']))
        self.assertEqual(self.game.sync_profile_actors(), 0)
        self.game.bootstrap(self.other)
        self.game.context(self.task(), 'npc')
        self.assertEqual(self.revision(), before + 1)

    def test_same_canonical_profile_preserves_administrator_runtime_overrides(self):
        profile = self.save()
        self.approve(profile)
        self.awaken()
        before = self.revision()
        with self.game.connect() as db:
            db.execute("UPDATE actors SET name='管理员改名',description='管理员明确设定的新背景',active=0 WHERE id='tkc-banker'")
        self.assertEqual(self.game.sync_profile_actors(), 0)
        actor = self.actor()
        self.assertEqual((actor['name'], actor['description'], actor['active']), ('管理员改名', '管理员明确设定的新背景', 0))
        self.assertEqual(self.revision(), before)
        updated = self.characters.admin_save_profile(self.admin, profile['id'], {'revision': 1, 'text': '重新定档的新档案。', 'title': '新名字', 'requestId': secrets.token_hex(16)})
        self.approve(updated)
        self.game.sync_profile_actors()
        actor = self.actor()
        self.assertEqual((actor['name'], actor['description'], actor['active']), ('管理员改名', '管理员明确设定的新背景', 0))
        self.awaken()
        actor = self.actor()
        self.assertEqual((actor['name'], actor['description'], actor['profile_title'], actor['active']), ('中央银行行长', updated['text'], updated['title'], 1))

    def test_profile_invalidation_restores_seed_without_changing_world_state_or_resources(self):
        profile = self.save(photo=portrait())
        self.approve(profile)
        self.awaken()
        with self.game.connect() as db:
            db.execute("UPDATE actors SET location_id='tk-002',observed_location_id='tk-002',status='外出办事',observed_status='外出办事',revision=9 WHERE id='tkc-banker'")
            db.execute("INSERT INTO resources VALUES ('tkc-banker','现金',5000000,3,'已发生交易')")
        self.save(revision=1, text='修改后等待审核的档案。')
        before = self.revision()
        self.game.sync_profile_actors()
        actor = self.actor()
        self.assertEqual((actor['description'], actor['profile_title'], actor['portrait_url']), ('完整原始银行设定', '', None))
        self.assertEqual((actor['location_id'], actor['observed_location_id'], actor['status'], actor['revision']), ('tk-002', 'tk-002', '外出办事', 9))
        self.assertEqual(self.revision(), before + 1)
        with self.game.connect() as db:
            self.assertEqual(tuple(db.execute("SELECT balance,revision FROM resources WHERE actor_id='tkc-banker'").fetchone()), (5000000, 3))
        self.assertEqual(self.game.sync_profile_actors(), 0)

    def test_invalid_custom_profile_deactivates_npc_and_retires_uncommitted_tasks(self):
        profile = self.save(identity=None, name='自建职位')
        self.approve(profile)
        self.awaken(profile['characterId'])
        task = self.task(profile['characterId'])
        self.save(identity=profile['characterId'], revision=1, text='新的待审核档案。')
        self.game.sync_profile_actors()
        actor = self.actor(profile['characterId'])
        self.assertEqual((actor['active'], actor['description'], actor['profile_title'], actor['portrait_url']), (0, '', '', None))
        with self.game.connect() as db:
            self.assertEqual(db.execute('SELECT state FROM tasks WHERE id=?', (task['id'],)).fetchone()[0], 'completed')
        with self.assertRaises(TaskRetired):
            self.game.context(task, 'npc')
        updated = self.characters.detail(profile['characterId'])['profiles'][0]
        self.approve(updated)
        self.game.sync_profile_actors()
        self.assertEqual(self.actor(profile['characterId'])['active'], 0)
        self.awaken(profile['characterId'])
        self.assertEqual((self.actor(profile['characterId'])['active'], self.actor(profile['characterId'])['description']), (1, updated['text']))

    def test_deleted_archive_clears_old_runtime_profile_photo_and_falls_back_to_preset_hint(self):
        profile = self.save(identity='tkc-receiver', photo=portrait())
        self.approve(profile)
        self.awaken('tkc-receiver')
        self.characters.delete_profile(self.author, profile['id'], {'revision': 1, 'requestId': secrets.token_hex(16)})
        self.game.sync_profile_actors()
        actor = self.actor('tkc-receiver')
        self.assertEqual((actor['description'], actor['profile_title'], actor['portrait_url']), ('收信人原简介', '', None))

    def test_invalid_custom_archive_keeps_already_committed_news_available(self):
        profile = self.save(identity=None, name='已发生事件的人物')
        self.approve(profile)
        self.awaken(profile['characterId'])
        task = self.task(profile['characterId'])
        event = 'event-' + secrets.token_hex(16)
        with self.game.connect() as db:
            db.execute('''INSERT INTO events(id,task_id,actor_id,summary,visibility,participants,related,mutations,world_revision,created_at,publish_news)
                VALUES (?,?,?,?,?,?,?,?,?,?,1)''', (event, task['id'], profile['characterId'], '已经发生的有效事件。', 'public', packed([profile['characterId']]), '[]', '[]', self.revision(), 1))
            db.execute("UPDATE tasks SET event_id=?,phase='news_write' WHERE id=?", (event, task['id']))
        self.save(identity=profile['characterId'], revision=1, text='新修改的未审核档案。')
        self.game.sync_profile_actors()
        with self.game.connect() as db:
            task = db.execute('SELECT * FROM tasks WHERE id=?', (task['id'],)).fetchone()
        self.assertNotEqual(task['state'], 'completed')
        context, history = self.game.context(task, 'news')
        self.assertEqual(context['event']['summary'], '已经发生的有效事件。')

    def test_canonical_authority_checks_real_reviewer_and_real_finalizer_accounts(self):
        profile = self.save()
        self.approve(profile)
        self.awaken()
        with self.accounts.connect() as db:
            db.execute('UPDATE character_profile_reviews SET reviewer_id=? WHERE profile_id=?', (self.author['id'], profile['id']))
        self.game.sync_profile_actors()
        self.assertEqual(self.actor()['description'], '完整原始银行设定')
        self.approve(profile)
        with self.accounts.connect() as db:
            db.execute('UPDATE character_canonical_profiles SET reviewer_id=? WHERE profile_id=?', (self.author['id'], profile['id']))
        self.game.sync_profile_actors()
        self.assertEqual(self.actor()['description'], '完整原始银行设定')

    def test_secretary_receives_latest_selected_profile_after_archive_switch(self):
        self.game.start_game(self.admin, {'requestId': 'fixture-start-secretary-runtime'})
        one = self.save(identity='tkc-receiver', text='旧秘书角色背景。')
        self.approve(one)
        self.game.join(self.other, {'characterId': 'tkc-receiver', 'requestId': secrets.token_hex(16)})
        self.game.sync_profile_actors()
        two = self.save(self.other, identity='tkc-receiver', text='来信前刚定档的新背景。', title='新人名')
        self.approve(two)
        self.awaken()
        with self.game.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self.game._acquaint(db, 'tkc-banker', 'tkc-receiver', 'admin', 'fixture-contact-authority', '管理员已核实双方认识。')
            comm = self.game._communicate(db, 'tkc-banker', 'tkc-receiver', '一封新信。', 'fixture-contact', 'fixture-contact-key')
            task = db.execute('SELECT t.* FROM tasks t JOIN communications c ON c.delivery_task_id=t.id WHERE c.id=?', (comm,)).fetchone()
        context, history = self.game.context(task, 'secretary')
        self.assertEqual((context['actor']['description'], context['actor']['title']), (two['text'], two['title']))
        self.assertEqual(context['incoming']['text'], '一封新信。')

    def test_places_provider_is_called_before_the_account_transaction(self):
        calls = []
        def provider():
            with self.accounts.connect() as db:
                db.execute('PRAGMA busy_timeout=50')
                db.execute('BEGIN IMMEDIATE')
            calls.append(True)
            return {'revision': 1, 'buildings': [{'id': 'tk-001', 'name': '中央银行'}, {'id': 'tk-002', 'name': '事务所'}]}
        self.characters.places_provider = provider
        profile = self.save()
        self.approve(profile)
        self.game.sync_profile_actors()
        self.assertTrue(calls)

    def test_old_actor_headers_without_title_remain_compatible(self):
        self.awaken()
        actor = self.actor()
        actor.pop('profile_title')
        self.assertNotIn('profile_title', actor)
        self.assertEqual(self.game.actor_public(actor)['title'], '')
        self.game.sync_profile_actors()
        self.assertIn('profile_title', self.actor())

    def test_service_claim_refreshes_profile_before_choosing_npc_task(self):
        self.game.start_game(self.admin, {'requestId': 'fixture-start-npc-runtime'})
        profile = self.save()
        self.approve(profile)
        self.awaken()
        self.task()
        selected = GameService(self.game)._claim()
        self.assertIsNotNone(selected)
        self.assertEqual(self.actor()['description'], profile['text'])


if __name__ == '__main__':
    unittest.main()
