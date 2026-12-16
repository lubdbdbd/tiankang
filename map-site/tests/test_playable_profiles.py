import json
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, TimeoutError
import tempfile
import threading
import unittest

from auth import AccountError, AccountStore
from characters import CharacterStore


class PlayableProfileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.accounts = AccountStore(self.root / 'accounts.sqlite3')
        self.a = self.accounts.register({'username': '档案作者甲', 'password': 'profile-author-password-a'}, 'a')[0]
        self.b = self.accounts.register({'username': '认领人物乙', 'password': 'profile-author-password-b'}, 'b')[0]
        self.admin = self.accounts.register({'username': '陆白', 'password': 'profile-admin-password'}, 'admin')[0]
        catalogue = self.root / 'characters.json'
        catalogue.write_text(json.dumps({'schemaVersion': 1, 'characters': [
            {'id': 'tkc-current', 'name': '当代人物', 'hint': '原介绍', 'group': '当代'},
            {'id': 'tkc-old', 'name': '历史人物', 'hint': '原介绍', 'group': '历史与传说'}]}), encoding='utf-8')
        self.store = CharacterStore(self.accounts, catalogue)

    def tearDown(self):
        self.temp.cleanup()

    def write(self, user=None, identity='tkc-current', text='人物已经书写的完整档案。', approve=True, **extra):
        payload = dict(characterId=identity, text=text, revision=0, requestId='profile-' + str(len(text)) + '-request-00000000')
        payload.update(extra)
        profile = self.store.save(user or self.a, payload)
        if approve:
            self.store.admin_review_profile(self.admin, profile['id'], {'revision': profile['revision'], 'approved': True,
                'reason': '审阅定档', 'requestId': 'approve-' + profile['id'] + '-' + str(profile['revision'])})
        return profile

    def test_unwritten_and_introduction_only_are_not_playable(self):
        self.assertEqual(self.store.playable_characters(self.b['id']), [])
        with self.assertRaisesRegex(AccountError, '尚未书写'):
            self.store.resolve_playable(self.b['id'], 'tkc-current')

    def test_single_archive_is_available_to_other_players_and_uses_its_actual_text(self):
        profile = self.write(approve=False)
        self.assertEqual(self.store.playable_characters(self.b['id']), [])
        self.store.admin_review_profile(self.admin, profile['id'], {'revision': 1, 'approved': True, 'reason': '审阅定档', 'requestId': 'approve-single-archive'})
        resolved = self.store.resolve_playable(self.b['id'], 'tkc-current')
        self.assertEqual(resolved['text'], profile['text'])
        self.assertEqual(resolved['profileId'], profile['id'])
        self.assertEqual(resolved['profileRevision'], 1)
        candidates = self.store.playable_characters(self.b['id'])
        self.assertEqual([r['id'] for r in candidates], ['tkc-current'])
        self.assertEqual(set(candidates[0]), {'id', 'characterId', 'name', 'portraitUrl'})
        self.assertNotIn('author', candidates[0])

    def test_multiple_pending_archives_require_administrator_selection(self):
        first = self.write(approve=False)
        self.write(self.b, text='另一位作者的版本。', approve=False)
        self.assertEqual(self.store.playable_characters(self.a['id']), [])
        for user in (self.a, self.b):
            with self.assertRaisesRegex(AccountError, '管理员审核定档'):
                self.store.resolve_playable(user['id'], 'tkc-current')
        self.store.admin_review_profile(self.admin, first['id'], {'revision': 1, 'approved': True, 'reason': '选定版本', 'requestId': 'approve-multiple-archive'})
        self.assertEqual(self.store.resolve_playable(self.b['id'], 'tkc-current')['profileId'], first['id'])

    def test_custom_archive_is_not_restricted_to_its_author(self):
        profile = self.write(identity=None, name='自建人物')
        resolved = self.store.resolve_playable(self.b['id'], profile['characterId'])
        self.assertEqual(resolved['name'], '自建人物')
        self.assertEqual(resolved['profileId'], profile['id'])
        self.assertIn(profile['characterId'], [r['id'] for r in self.store.playable_characters(self.b['id'])])

    def test_history_stays_excluded_even_with_an_archive(self):
        self.write(identity='tkc-old')
        self.assertEqual(self.store.playable_characters(self.b['id']), [])
        with self.assertRaises(AccountError):
            self.store.resolve_playable(self.b['id'], 'tkc-old')

    def test_edit_and_delete_are_reflected_in_eligibility(self):
        first = self.write()
        updated = self.write(text='新修订的唯一档案。', revision=1, requestId='profile-edit-request-00000', approve=False)
        self.assertEqual(self.store.playable_characters(self.b['id']), [])
        self.store.admin_review_profile(self.admin, updated['id'], {'revision': 2, 'approved': True, 'reason': '复核修订', 'requestId': 'approve-edited-archive'})
        resolved = self.store.resolve_playable(self.b['id'], 'tkc-current')
        self.assertEqual((resolved['profileRevision'], resolved['text']), (2, updated['text']))
        self.store.delete_profile(self.a, first['id'], {'revision': 2, 'requestId': 'profile-delete-request-00000'})
        self.assertEqual(self.store.playable_characters(self.b['id']), [])

    def test_claim_snapshot_blocks_a_competing_archive_until_claim_finishes(self):
        self.write()
        started = threading.Event()
        def competing_write():
            started.set()
            return self.write(self.b, text='同时提交的第二份档案。', approve=False)
        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.store.claim_profile(self.b['id'], 'tkc-current') as resolved:
                pending = pool.submit(competing_write)
                self.assertTrue(started.wait(2))
                with self.assertRaises(TimeoutError):
                    pending.result(timeout=0.1)
                self.assertEqual(resolved['profileRevision'], 1)
            pending.result(timeout=5)
        self.assertEqual(self.store.resolve_playable(self.b['id'], 'tkc-current')['profileRevision'], 1)


if __name__ == '__main__':
    unittest.main()
