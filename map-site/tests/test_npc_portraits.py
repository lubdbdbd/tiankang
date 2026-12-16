"""Portrait generation, ownership, durable recovery and round archives."""
import base64
from io import BytesIO
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

SITE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SITE))
from auth import AccountError
from game import packed
from game_portraits import ArkPortraitGenerator, PortraitService, grayscale_png, portrait_prompt
import test_people_rules as fixtures
from test_characters import portrait


def generated_photo():
    from PIL import Image
    target = BytesIO()
    Image.new('RGB', (600, 800), (150, 100, 50)).save(target, format='JPEG')
    return target.getvalue()


class NpcPortraitTests(unittest.TestCase):
    setUpClass = fixtures.PeopleRulesTests.__dict__['setUpClass']
    setUp = fixtures.PeopleRulesTests.setUp
    reopen = fixtures.PeopleRulesTests.reopen
    rows = fixtures.PeopleRulesTests.rows
    start = fixtures.PeopleRulesTests.start
    join = fixtures.PeopleRulesTests.join
    actor = fixtures.PeopleRulesTests.actor
    command = fixtures.PeopleRulesTests.command
    task = fixtures.PeopleRulesTests.task
    execute = fixtures.PeopleRulesTests.execute

    def awaken(self):
        self.game.sync_profile_actors()
        with self.game.connect() as db:
            self.game._awaken_person(db, 'tkc-npc', {'kind': 'profile', 'id': 'test'}, '在街口修伞。')

    def service(self, generator=None):
        with self.game.connect() as db:
            db.execute("INSERT OR REPLACE INTO metadata VALUES ('daily_budget','200000000')")
        self.calls = []
        def generate(job, actor):
            self.calls.append(job['id'])
            return generated_photo()
        return PortraitService(self.game, generator or generate)

    def test_awakening_queues_once_and_reuses_after_restart(self):
        self.awaken()
        self.awaken()
        self.assertEqual(len(self.rows('npc_portrait_jobs')), 1)
        self.assertEqual(self.rows('actors')[0]['portrait_state'], 'queued')
        service = self.service()
        self.assertTrue(service.run_once())
        self.assertFalse(service.run_once())
        self.assertEqual(len(self.calls), 1)
        self.game = self.reopen()
        self.game.sync_profile_actors()
        self.awaken()
        actor = self.rows('actors')[0]
        self.assertTrue(actor['portrait_url'].startswith('npc-portrait:'))
        self.assertEqual(self.game.actor_public(actor)['portraitUrl'], '/api/game/portraits/tkc-npc?v=1')
        self.assertFalse(PortraitService(self.game, lambda *_: self.fail('regenerated')).run_once())

    def test_pending_portrait_uses_current_approved_appearance_without_resetting_attempts(self):
        self.awaken()
        profile = self.profiles['tkc-npc']
        for state, description in (('queued', '修伞匠，45岁，左眉有疤，头发花白。'),
                                   ('failed', '修伞匠，46岁，戴圆框眼镜，留短胡须。')):
            with self.subTest(state=state):
                with self.game.connect() as db:
                    db.execute('UPDATE npc_portrait_jobs SET state=?,attempts=2', (state,))
                profile = self.characters.save(self.owner, {'characterId': 'tkc-npc',
                    'revision': profile['revision'], 'text': description, 'requestId': secrets.token_hex(16)})
                self.characters.admin_review_profile(self.owner, profile['id'], {'revision': profile['revision'],
                    'approved': True, 'reason': '定档外貌', 'requestId': secrets.token_hex(16)})
                self.game.sync_profile_actors()
                job = self.rows('npc_portrait_jobs')[0]
                self.assertIn(description, job['prompt'])
                self.assertEqual(job['state'], state)
                self.assertEqual(job['attempts'], 2)
        saved = job['prompt']
        with self.game.connect() as db:
            db.execute("UPDATE npc_portrait_jobs SET state='generating'")
            db.execute("UPDATE actors SET description='生成请求已发出后再次编辑' WHERE id='tkc-npc'")
            self.game._queue_npc_portrait(db, 'tkc-npc')
        self.assertEqual(self.rows('npc_portrait_jobs')[0]['prompt'], saved)

    def test_npc_create_queues_with_description_and_no_player_job(self):
        fixtures.PeopleRulesTests.test_new_npc_acquaintance_uses_related_people_only(self)
        job = self.rows('npc_portrait_jobs')[0]
        self.assertTrue(job['actor_id'].startswith('npc-'))
        self.assertIn('普通卖花人', job['prompt'])
        self.assertNotIn('tkc-a', {item['actor_id'] for item in self.rows('npc_portrait_jobs')})

    communicate = fixtures.PeopleRulesTests.communicate

    def test_approved_profile_acquaintance_also_queues(self):
        profile = self.characters.save(self.owner, {'characterId': 'tkc-a', 'text': '我是街头住民，我认识修伞匠。',
            'requestId': secrets.token_hex(16), 'revision': self.profiles['tkc-a']['revision']})
        self.characters.admin_review_profile(self.owner, profile['id'], {'revision': profile['revision'],
            'approved': True, 'reason': '验收', 'requestId': secrets.token_hex(16)})
        self.start()
        self.join()
        self.assertEqual(self.rows('npc_portrait_jobs'), [])
        self.communicate()
        self.assertIn('tkc-npc', {row['actor_id'] for row in self.rows('npc_portrait_jobs')})

    def test_existing_uploaded_photo_never_calls_generator(self):
        profile = self.characters.save(self.owner, {'characterId': 'tkc-npc', 'text': '修伞匠的档案。',
            'photo': portrait(), 'requestId': secrets.token_hex(16), 'revision': self.profiles['tkc-npc']['revision']})
        self.characters.admin_review_profile(self.owner, profile['id'], {'revision': profile['revision'],
            'approved': True, 'reason': '验收', 'requestId': secrets.token_hex(16)})
        self.awaken()
        self.assertEqual(self.rows('npc_portrait_jobs'), [])
        self.assertFalse(self.service(lambda *_: self.fail('replaced uploaded photo')).run_once())

    def test_actual_grayscale_png_and_same_knowledge_authority(self):
        self.start()
        self.join()
        self.awaken()
        self.service().run_once()
        with self.assertRaises(AccountError):
            self.game.portrait(self.player, 'tkc-npc')
        with self.game.connect() as db:
            self.game._acquaint(db, 'tkc-a', 'tkc-npc', 'test', 'test', '当面相识。')
        raw = self.game.portrait(self.player, 'tkc-npc')
        from PIL import Image
        with Image.open(BytesIO(raw)) as image:
            self.assertEqual(image.format, 'PNG')
            self.assertEqual(image.mode, 'L')
            self.assertEqual(image.size, (600, 800))
        with self.assertRaises(AccountError):
            self.game.portrait(self.other, 'tkc-npc')

    def test_invalid_provider_bytes_fail_retry_and_stop_after_three(self):
        self.awaken()
        service = self.service(lambda *_: b'not an image')
        for attempt in range(3):
            self.assertTrue(service.run_once())
            self.assertEqual(self.rows('npc_portrait_jobs')[0]['attempts'], attempt + 1)
            self.assertFalse(service.run_once())
            with self.game.connect() as db:
                db.execute('UPDATE npc_portrait_jobs SET retry_at=0')
        self.assertFalse(service.run_once())
        self.assertEqual(self.rows('npc_portrait_jobs')[0]['state'], 'failed')
        self.assertEqual(self.rows('actors')[0]['portrait_state'], 'failed')

    def test_failed_job_recovers_from_expired_lease_after_restart(self):
        self.awaken()
        service = self.service()
        claimed = service._claim()
        with self.game.connect() as db:
            db.execute('UPDATE npc_portrait_jobs SET lease_until=0')
        self.game = self.reopen()
        self.assertTrue(PortraitService(self.game, lambda *_: generated_photo()).run_once())
        self.assertEqual(self.rows('npc_portrait_jobs')[0]['state'], 'ready')

    def test_generation_does_not_hold_world_or_sqlite_lock(self):
        self.awaken()
        entered, release = threading.Event(), threading.Event()
        def generate(*_):
            entered.set()
            release.wait(5)
            return generated_photo()
        service = self.service(generate)
        thread = threading.Thread(target=service.run_once)
        thread.start()
        self.assertTrue(entered.wait(2))
        before = time.monotonic()
        with self.game.connect() as db:
            db.execute("INSERT OR REPLACE INTO metadata VALUES ('portrait-concurrency-test','1')")
        self.assertLess(time.monotonic() - before, 1)
        release.set()
        thread.join(5)
        self.assertFalse(thread.is_alive())

    def test_daily_budget_counts_images_and_does_not_use_text_per_call_limit(self):
        self.awaken()
        service = self.service()
        with self.game.connect() as db:
            db.execute("INSERT OR REPLACE INTO metadata VALUES ('daily_budget','599999')")
        self.assertFalse(service.run_once())
        with self.game.connect() as db:
            db.execute("INSERT OR REPLACE INTO metadata VALUES ('daily_budget','600000')")
            db.execute("INSERT OR REPLACE INTO metadata VALUES ('max_call','500000')")
        self.assertTrue(service.run_once())
        self.assertEqual(self.game.config()['spentCny'], 0.6)
        self.assertEqual(self.rows('npc_portrait_calls')[0]['cost'], 600000)

    def test_paused_game_retains_queued_portrait(self):
        self.start()
        self.awaken()
        service = self.service()
        self.game.pause_game(self.owner, {'requestId': secrets.token_hex(16)})
        self.assertFalse(service.run_once())
        self.game.resume_game(self.owner, {'requestId': secrets.token_hex(16)})
        self.assertTrue(service.run_once())

    def test_photo_and_price_survive_round_archive_and_reset(self):
        self.start()
        self.join()
        self.awaken()
        self.service().run_once()
        identity = self.game.game_status()['sessionId']
        self.game.end_game(self.owner, {'requestId': secrets.token_hex(16)})
        self.assertEqual(self.rows('npc_portrait_jobs')[0]['state'], 'ready')
        replay = self.game.replay_session(self.owner, identity)
        person = next(row for row in replay['characters'] if row['id'] == 'tkc-npc')
        self.assertTrue(person['photoDataUrl'].startswith('/api/game/replays/'))
        self.assertTrue(self.game.replay_asset(self.owner, identity, person['photoDataUrl'].split('/')[-1]).startswith(b'\x89PNG'))
        self.assertEqual(self.game.config()['spentCny'], 0.6)
        self.awaken()
        self.assertFalse(PortraitService(self.game, lambda *_: self.fail('paid twice across rounds')).run_once())
        self.assertEqual(self.game.actor_public(self.rows('actors')[0])['portraitState'], 'ready')

    def test_prompt_requires_real_1930s_and_uses_individual_details(self):
        prompt = portrait_prompt({'name': '林女士', 'description': '41岁，左眉有疤，印刷工人。'})
        for text in ('1930至1939', '黑白真人', '银盐', '左眉有疤', '1930年代'):
            self.assertIn(text, prompt)

    def test_completed_poll_does_not_write_photo_or_actor_journal_repeatedly(self):
        self.start()
        self.awaken()
        service = self.service()
        service.run_once()
        count = len(self.rows('game_change_journal'))
        for _ in range(3):
            self.game.sync_profile_actors()
            self.assertFalse(service.run_once())
        self.assertEqual(len(self.rows('game_change_journal')), count)

    def test_admin_can_retry_exhausted_photo_without_exposing_cli(self):
        self.awaken()
        service = self.service(lambda *_: b'invalid')
        service.run_once()
        payload = {'actorId': 'tkc-npc', 'requestId': secrets.token_hex(16)}
        with self.assertRaises(AccountError):
            self.game.retry_portrait(self.player, payload)
        result = self.game.retry_portrait(self.owner, payload)
        self.assertEqual(result['actor']['portraitState'], 'queued')
        self.assertEqual(self.game.retry_portrait(self.owner, payload), result)
        self.assertEqual(self.rows('npc_portrait_jobs')[0]['attempts'], 0)

    def test_fixed_cli_action_secret_in_environment_and_cached_reuse(self):
        config = self.root / 'ark-config.json'
        config.write_text(json.dumps({'apiKey': 'test-secret-never-an-argument', 'model': 'doubao-seedream-5-0-pro-260628',
            'baseUrl': 'https://ark.cn-beijing.volces.com/api/v3'}), encoding='utf-8')
        with patch.dict(os.environ, {'TIANKANG_ARKCLI_EXECUTABLE': sys.executable}, clear=False):
            generator = ArkPortraitGenerator(self.root)
        calls = []
        def run(command, **kwargs):
            calls.append(command)
            self.assertNotIn('test-secret-never-an-argument', str(command))
            self.assertEqual(kwargs['env']['ARK_API_KEY'], 'test-secret-never-an-argument')
            self.assertEqual(command[1:3], ['api', 'arkruntime.generate_images'])
            for argument in command:
                argument.encode('ascii')
            payload = json.loads(command[command.index('--params') + 1])
            self.assertEqual(payload['prompt'], job['prompt'])
            self.assertFalse(payload['watermark'])
            self.assertEqual(payload['size'], '1728x2304')
            return subprocess.CompletedProcess(command, 0, json.dumps({'data': [{'b64_json': base64.b64encode(generated_photo()).decode()}]}).encode(), b'')
        job = {'id': 'portrait-test', 'prompt': '1935年的真实黑白人物'}
        with patch('game_portraits.os.name', 'posix'), patch('game_portraits.subprocess.run', side_effect=run):
            first = generator(job, {})
            self.assertEqual(generator(job, {}), first)
        self.assertEqual(len(calls), 1)
        self.assertEqual(job['prompt'], '1935年的真实黑白人物')

    def test_last_attempt_crash_reuses_downloaded_asset_without_another_charge(self):
        self.awaken()
        service = self.service()
        original = service._claim()
        with self.game.connect() as db:
            db.execute("UPDATE npc_portrait_jobs SET state='generating',attempts=3,lease_until=0")
        config = self.root / 'ark-config.json'
        config.write_text(json.dumps({'apiKey': 'test-only', 'model': 'doubao-seedream-5-0-pro-260628'}), encoding='utf-8')
        cached = self.root / 'npc-portrait-work' / original['id']
        cached.mkdir(parents=True)
        (cached / 'portrait.png').write_bytes(grayscale_png(generated_photo()))
        with patch.dict(os.environ, {'TIANKANG_ARKCLI_EXECUTABLE': sys.executable}, clear=False):
            generator = ArkPortraitGenerator(self.root)
        with patch('game_portraits.subprocess.run', side_effect=AssertionError('paid again')):
            self.assertTrue(PortraitService(self.game, generator).run_once())
        self.assertEqual(self.rows('npc_portrait_jobs')[0]['state'], 'ready')
        self.assertEqual(self.game.config()['spentCny'], 0.6)


if __name__ == '__main__':
    unittest.main()
