"""Revision-bound canonical review, per-archive titles and administrator authority."""
from concurrent.futures import ThreadPoolExecutor, TimeoutError
import json
from pathlib import Path
import secrets
import sys
import tempfile
import threading
import unittest

SITE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SITE))
from auth import AccountError, AccountStore
from characters import CharacterStore


class CharacterAdministratorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.accounts = AccountStore(self.root / 'accounts.sqlite3')
        self.admin = self.accounts.register({'username': '陆白', 'password': 'admin-profile-password'}, 'admin')[0]
        self.a = self.accounts.register({'username': '作者甲', 'password': 'author-profile-password'}, 'a')[0]
        self.b = self.accounts.register({'username': '作者乙', 'password': 'other-profile-password'}, 'b')[0]
        self.catalogue = self.root / 'characters.json'
        self.catalogue.write_text(json.dumps({'schemaVersion': 1, 'characters': [
            {'id': 'tkc-current', 'name': '中央银行行长', 'hint': '原介绍', 'group': '当代', 'placeIds': ['tk-001']},
            {'id': 'tkc-old', 'name': '历史人物', 'hint': '原介绍', 'group': '历史与传说'}]}), encoding='utf-8')
        self.places = self.root / 'places.json'
        self.places.write_text(json.dumps({'schemaVersion': 1, 'buildings': [
            {'id': 'tk-001', 'name': '中央银行'}, {'id': 'tk-002', 'name': '事务所'}]}), encoding='utf-8')
        self.store = CharacterStore(self.accounts, self.catalogue, self.places)

    def save(self, user=None, **extra):
        payload = {'characterId': 'tkc-current', 'text': '完整人物档案。', 'requestId': secrets.token_hex(16)}
        payload.update(extra)
        return self.store.save(user or self.a, payload)

    def review(self, profile, approved=True, **extra):
        payload = {'revision': profile['revision'], 'approved': approved, 'reason': '', 'requestId': secrets.token_hex(16)}
        payload.update(extra)
        return self.store.admin_review_profile(self.admin, profile['id'], payload)

    def edit(self, profile, **extra):
        payload = {'revision': profile['revision'], 'text': '管理员修改的完整人物档案。', 'requestId': secrets.token_hex(16)}
        payload.update(extra)
        return self.store.admin_save_profile(self.admin, profile['id'], payload)

    def test_title_is_per_archive_and_does_not_replace_default_character_name(self):
        one = self.save(title='周从简')
        two = self.save(self.b, title='李临川')
        detail = self.store.detail('tkc-current', self.a['id'])
        self.assertEqual(detail['name'], '中央银行行长')
        self.assertEqual({p['title'] for p in detail['profiles']}, {'周从简', '李临川'})
        listing = self.store.listing(self.a['id'])[0]
        self.assertEqual(listing['myTitle'], '周从简')
        self.assertEqual({p['id'] for p in listing['profileTitles']}, {one['id'], two['id']})
        self.assertIsNone(listing['approvedProfileId'])

    def test_title_validation_empty_preservation_and_revision_history(self):
        first = self.save(title='  周从简  ')
        self.assertEqual(first['title'], '周从简')
        second = self.save(revision=1, text='第二版档案。')
        self.assertEqual(second['title'], first['title'])
        third = self.save(revision=2, title='')
        self.assertEqual(third['title'], '')
        for value in (None, 10, 'x' * 65, '甲\n乙', '\0', '甲\u2028乙'):
            with self.assertRaises(AccountError):
                self.save(revision=3, title=value)
        with self.accounts.connect() as db:
            self.assertEqual([tuple(r) for r in db.execute('SELECT revision,title FROM character_profile_title_history WHERE profile_id=? ORDER BY revision', (first['id'],))],
                             [(1, '周从简'), (2, '周从简'), (3, '')])

    def test_custom_role_and_profile_have_separate_titles(self):
        profile = self.save(characterId=None, name='自建职位', title='林棠')
        detail = self.store.detail(profile['characterId'], self.b['id'])
        self.assertEqual((detail['name'], detail['profiles'][0]['title']), ('自建职位', '林棠'))
        self.review(profile)
        resolved = self.store.resolve_playable(self.b['id'], profile['characterId'])
        self.assertEqual((resolved['name'], resolved['title']), ('自建职位', '林棠'))

    def test_custom_shared_title_rename_withdraws_other_authors_canonical_archive(self):
        creator = self.save(characterId=None, name='原职位')
        selected = self.save(self.b, characterId=creator['characterId'], title='被定档的人物')
        self.review(selected)
        self.save(characterId=creator['characterId'], name='新职位', revision=1)
        self.assertEqual(self.store.playable_characters(), [])
        current = next(p for p in self.store.detail(creator['characterId'])['profiles'] if p['id'] == selected['id'])
        self.assertEqual(current['review']['status'], 'pending')

    def test_even_unique_archive_requires_explicit_review(self):
        profile = self.save()
        self.assertEqual(profile['review'], {'status': 'pending', 'effective': False, 'reason': '', 'revision': 1, 'reviewedAt': None})
        self.assertEqual(self.store.playable_characters(self.b['id']), [])
        with self.assertRaisesRegex(AccountError, '审核定档'):
            self.store.resolve_playable(self.b['id'], 'tkc-current')
        approved = self.review(profile)
        self.assertTrue(approved['review']['effective'])
        self.assertEqual(self.store.resolve_playable(self.b['id'], 'tkc-current')['profileId'], profile['id'])

    def test_admin_selects_one_of_multiple_archives_and_switches_canonical(self):
        first, second = self.save(), self.save(self.b, text='另一份人物档案。')
        self.review(first)
        self.assertEqual(self.store.resolve_playable(self.b['id'], 'tkc-current')['profileId'], first['id'])
        self.review(second)
        self.assertEqual(self.store.resolve_playable(self.a['id'], 'tkc-current')['profileId'], second['id'])
        archives = self.store.detail('tkc-current')['profiles']
        self.assertEqual(sum(p['review']['effective'] for p in archives), 1)
        self.assertTrue(all(p['review']['status'] == 'approved' for p in archives))
        self.assertEqual(self.store.listing(self.b['id'])[0]['approvedProfileId'], second['id'])

    def test_author_edit_invalidates_only_that_archives_canonical_revision(self):
        first, other = self.save(), self.save(self.b)
        self.review(first)
        self.save(self.b, revision=1, text='未定档候选修改。')
        self.assertEqual(self.store.resolve_playable(self.b['id'], 'tkc-current')['profileId'], first['id'])
        edited = self.save(revision=1, text='已定档角色的新修订。')
        self.assertEqual(edited['review']['status'], 'pending')
        self.assertEqual(self.store.playable_characters(self.b['id']), [])
        self.review(edited)
        self.assertEqual(self.store.resolve_playable(self.b['id'], 'tkc-current')['profileRevision'], 2)

    def test_admin_edits_other_authors_archive_preserving_authorship_and_history(self):
        first = self.save(title='原人物名', placeIds=['tk-001'])
        self.review(first)
        updated = self.edit(first, title='新人物名', placeIds=['tk-002'])
        self.assertEqual(updated['author'], first['author'])
        self.assertEqual((updated['revision'], updated['title'], updated['placeIds']), (2, '新人物名', ['tk-002']))
        self.assertEqual(updated['review']['status'], 'pending')
        self.assertFalse(updated['review']['effective'])
        with self.accounts.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM character_profile_history WHERE profile_id=?', (first['id'],)).fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT count(*) FROM character_admin_audit WHERE action='edit-profile'").fetchone()[0], 1)

    def test_real_administrator_is_loaded_from_account_database(self):
        profile = self.save()
        for fake in ({'id': self.a['id'], 'username': '陆白', 'username_key': '陆白'}, {'id': 'missing', 'username': '陆白'}, {}, None):
            with self.assertRaises(AccountError) as caught:
                self.store.admin_profiles(fake)
            self.assertEqual(caught.exception.status, 403)
            with self.assertRaises(AccountError) as caught:
                self.store.admin_save_profile(fake, profile['id'], {'revision': 1, 'text': '非法编辑', 'requestId': secrets.token_hex(16)})
            self.assertEqual(caught.exception.status, 403)
            with self.assertRaises(AccountError):
                self.store.admin_review_profile(fake, profile['id'], {'revision': 1, 'approved': True, 'requestId': secrets.token_hex(16)})
            with self.assertRaises(AccountError):
                self.store.admin_delete_profile(fake, profile['id'], {'revision': 1, 'requestId': secrets.token_hex(16)})

    def test_stale_review_cannot_approve_a_new_revision(self):
        first = self.save()
        self.edit(first)
        with self.assertRaises(AccountError) as caught:
            self.review(first)
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(self.store.playable_characters(), [])

    def test_review_and_edit_requests_are_idempotent_without_reapproval_after_later_edit(self):
        first = self.save()
        request = {'revision': 1, 'approved': True, 'reason': '定档', 'requestId': secrets.token_hex(16)}
        self.store.admin_review_profile(self.admin, first['id'], request)
        self.store.admin_review_profile(self.admin, first['id'], request)
        edit = {'revision': 1, 'text': '新版档案。', 'title': '新版标题', 'requestId': secrets.token_hex(16)}
        updated = self.store.admin_save_profile(self.admin, first['id'], edit)
        repeated = self.store.admin_save_profile(self.admin, first['id'], edit)
        self.assertEqual(updated, repeated)
        stale_retry = self.store.admin_review_profile(self.admin, first['id'], request)
        self.assertEqual(stale_retry['review']['status'], 'pending')
        self.assertFalse(stale_retry['review']['effective'])
        with self.accounts.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM character_admin_audit').fetchone()[0], 2)
        with self.assertRaises(AccountError):
            self.store.admin_review_profile(self.admin, first['id'], dict(request, approved=False))

    def test_rejection_withdraws_selected_archive_without_activating_another(self):
        first, other = self.save(), self.save(self.b)
        self.review(first)
        self.review(other)
        self.review(other, False, reason='调整履历')
        self.assertEqual(self.store.playable_characters(), [])
        rejected = next(p for p in self.store.detail('tkc-current')['profiles'] if p['id'] == other['id'])
        self.assertEqual((rejected['review']['status'], rejected['review']['reason']), ('rejected', '调整履历'))

    def test_delete_purges_titles_reviews_history_and_canonical_but_keeps_metadata_audit(self):
        first = self.save(title='应完整删除的标题', placeIds=['tk-002'])
        self.review(first)
        self.edit(first, title='删除前的新标题')
        payload = {'revision': 2, 'requestId': secrets.token_hex(16)}
        self.assertEqual(self.store.admin_delete_profile(self.admin, first['id'], payload), {'deleted': True})
        self.assertEqual(self.store.admin_delete_profile(self.admin, first['id'], payload), {'deleted': True})
        with self.accounts.connect() as db:
            for table, column in (('character_profiles', 'id'), ('character_profile_history', 'profile_id'),
                                  ('character_profile_titles', 'profile_id'), ('character_profile_title_history', 'profile_id'),
                                  ('character_profile_reviews', 'profile_id'), ('character_profile_places', 'profile_id'),
                                  ('character_profile_place_history', 'profile_id'), ('character_canonical_profiles', 'profile_id')):
                self.assertEqual(db.execute('SELECT count(*) FROM ' + table + ' WHERE ' + column + '=?', (first['id'],)).fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT count(*) FROM character_admin_audit WHERE profile_id=?', (first['id'],)).fetchone()[0], 3)

    def test_author_delete_also_withdraws_approval(self):
        profile = self.save()
        self.review(profile)
        self.store.delete_profile(self.a, profile['id'], {'revision': 1, 'requestId': secrets.token_hex(16)})
        self.assertEqual(self.store.playable_characters(), [])

    def test_legacy_archives_migrate_pending_without_losing_content(self):
        profile = self.save(title='新功能以前不会存在的标题')
        with self.accounts.connect() as db:
            for table in ('character_canonical_profiles', 'character_profile_reviews', 'character_profile_titles', 'character_profile_title_history'):
                db.execute('DROP TABLE ' + table)
        restarted = CharacterStore(self.accounts, self.catalogue, self.places)
        migrated = restarted.detail('tkc-current')['profiles'][0]
        self.assertEqual(migrated['text'], profile['text'])
        self.assertEqual(migrated['title'], '')
        self.assertEqual(migrated['review']['status'], 'pending')
        self.assertEqual(restarted.playable_characters(), [])

    def test_admin_listing_contains_other_authors_and_supports_review_filters(self):
        one = self.save(title='周从简')
        two = self.save(self.b, title='李临川')
        self.review(one)
        all_profiles = self.store.admin_profiles(self.admin)
        self.assertEqual({p['author']['id'] for p in all_profiles['profiles']}, {self.a['id'], self.b['id']})
        selected = self.store.admin_profiles(self.admin, {'status': 'pending', 'query': '李临川'})
        self.assertEqual([p['id'] for p in selected['profiles']], [two['id']])
        self.assertEqual([p['id'] for p in self.store.admin_profiles(self.admin, {'status': 'effective'})['profiles']], [one['id']])

    def test_claim_holds_review_and_archive_stable_until_world_claim_commits(self):
        profile = self.save()
        self.review(profile)
        started = threading.Event()
        def withdraw():
            started.set()
            return self.review(profile, False)
        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.store.claim_profile(self.b['id'], 'tkc-current') as snapshot:
                pending = pool.submit(withdraw)
                self.assertTrue(started.wait(2))
                with self.assertRaises(TimeoutError):
                    pending.result(timeout=0.1)
                self.assertEqual(snapshot['profileId'], profile['id'])
            pending.result(timeout=5)
        self.assertEqual(self.store.playable_characters(), [])

    def test_parallel_approval_produces_one_effective_canonical_archive(self):
        first, second = self.save(), self.save(self.b)
        gate = threading.Barrier(2)
        def approve(profile):
            gate.wait()
            return self.review(profile)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(approve, profile) for profile in (first, second)]
            for future in futures:
                future.result(timeout=8)
        detail = self.store.detail('tkc-current')
        self.assertEqual(sum(p['review']['effective'] for p in detail['profiles']), 1)
        self.assertEqual(len(self.store.playable_characters()), 1)

    def test_dynamic_places_follow_revision_and_provider_runs_before_account_write_lock(self):
        document = {'revision': 1, 'buildings': [
            {'id': 'tk-001', 'name': '原银行'}, {'id': 'tk-002', 'name': '原事务所'}]}
        provider_calls = []
        def provide():
            # A provider that needs its own write transaction would deadlock if
            # CharacterStore called it while holding the accounts write lock.
            with self.accounts.connect() as db:
                db.execute('PRAGMA busy_timeout=50')
                db.execute('BEGIN IMMEDIATE')
            provider_calls.append(document['revision'])
            return document
        self.store.places_provider = provide
        self.assertEqual(self.store.active_places()['tk-001']['name'], '原银行')
        profile = self.save(placeIds=['tk-002'])
        self.review(profile)
        self.edit(profile, placeIds=['tk-001'])
        document.update(revision=2, buildings=[
            {'id': 'tk-001', 'name': '已删除银行', 'status': 'deleted'},
            {'id': 'tk-002', 'name': '隐藏事务所', 'status': 'hidden'},
            {'id': 'tk-003', 'name': '新事务所'}])
        self.assertEqual(set(self.store.active_places()), {'tk-003'})
        self.assertEqual(self.store.known_places, {'tk-002', 'tk-003'})
        self.assertEqual(self.store.default_places('tkc-current'), [])
        with self.assertRaises(AccountError):
            self.save(revision=2, placeIds=['tk-001'])
        updated = self.save(revision=2, placeIds=['tk-003'])
        self.review(updated)
        with self.store.claim_profile(self.b['id'], 'tkc-current') as snapshot:
            self.assertEqual(snapshot['placeIds'], ['tk-003'])
        self.assertIn(2, provider_calls)


if __name__ == '__main__':
    unittest.main()
