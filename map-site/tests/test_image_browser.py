"""Fixed-conversation image routing, durable binding and existing image access."""
import base64
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

SITE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(SITE))
from auth import AccountError
from game_image_browser import CHAT_URL,IMAGE_MODEL
from game_portraits import PortraitService,ArkPortraitGenerator
from test_npc_portraits import generated_photo
import test_people_rules as fixtures

class ImageBrowserTests(unittest.TestCase):
    setUpClass=fixtures.PeopleRulesTests.__dict__['setUpClass']
    setUp=fixtures.PeopleRulesTests.setUp
    reopen=fixtures.PeopleRulesTests.reopen
    rows=fixtures.PeopleRulesTests.rows
    start=fixtures.PeopleRulesTests.start

    client='test-browser-'+('a'*32)
    def awaken(self):
        self.game.sync_profile_actors()
        with self.game.connect() as db:
            self.game._awaken_person(db,'tkc-npc',{'kind':'profile','id':'test'},'在街口修伞。')
    def poll(self,user=None,client=None,canClaim=True):
        return self.game.image_browser_poll(user or self.owner,{
            'clientId':client or self.client,'chatUrl':CHAT_URL,'canClaim':canClaim})
    def claim(self):
        self.awaken()
        return self.poll()['job']
    def binding(self,job):
        return {'clientId':self.client,'chatUrl':CHAT_URL,'jobId':job['id'],'lease':job['lease']}
    def sent(self,job):
        payload=dict(self.binding(job),messageId='message-for-'+job['id'])
        return self.game.image_browser_sent(self.owner,payload)
    def complete(self,job,**overrides):
        payload=dict(self.binding(job),messageId='message-for-'+job['id'],
            photo='data:image/jpeg;base64,'+base64.b64encode(generated_photo()).decode('ascii'))
        payload.update(overrides)
        return self.game.image_browser_complete(self.owner,payload)

    def test_default_router_never_calls_old_provider(self):
        self.awaken()
        with patch.object(ArkPortraitGenerator,'__call__',side_effect=AssertionError('legacy provider')):
            service=PortraitService(self.game)
            self.assertEqual(service.generator.model,IMAGE_MODEL)
            self.assertFalse(service.run_once())
        self.assertEqual(self.rows('npc_portrait_calls'),[])

    def test_one_claim_and_one_fixed_chat_survive_poll_and_restart(self):
        job=self.claim()
        self.game=self.reopen()
        again=self.poll()['job']
        self.assertEqual((job['id'],job['lease']),(again['id'],again['lease']))
        self.assertIn('任务编号：'+job['id'],job['prompt'])
        self.assertEqual(job['chatUrl'],CHAT_URL)
        self.assertEqual(len(self.rows('npc_portrait_calls')),1)
        self.assertEqual(self.rows('npc_portrait_calls')[0]['reserved'],0)

    def test_other_account_cannot_read_or_claim_jobs(self):
        self.awaken()
        for operation in (lambda:self.game.image_browser_status(self.other),lambda:self.poll(self.other)):
            with self.assertRaises(AccountError) as error:operation()
            self.assertEqual(error.exception.status,403)
        self.assertEqual(self.rows('npc_portrait_calls'),[])

    def test_changed_conversation_is_rejected(self):
        self.awaken()
        with self.assertRaises(AccountError):
            self.game.image_browser_poll(self.owner,{'clientId':self.client,'chatUrl':'https://chatgpt.com/','canClaim':True})
        self.assertEqual(self.rows('npc_portrait_calls'),[])

    def test_only_one_browser_can_own_the_shared_conversation(self):
        job=self.claim()
        with self.assertRaises(AccountError) as error:self.poll(client='different-browser-'+('b'*24))
        self.assertEqual(error.exception.status,409)
        self.assertEqual(self.poll()['job']['id'],job['id'])

    def test_concurrent_polls_share_one_reservation(self):
        self.awaken()
        with ThreadPoolExecutor(max_workers=3) as pool:results=list(pool.map(lambda _:self.poll(),range(3)))
        self.assertEqual(len({r['job']['lease'] for r in results}),1)
        self.assertEqual(len(self.rows('npc_portrait_calls')),1)

    def test_busy_chat_does_not_claim_a_second_task(self):
        self.awaken()
        self.assertIsNone(self.poll(canClaim=False)['job'])
        self.assertEqual(self.rows('npc_portrait_calls'),[])
        first=self.poll()['job']
        self.assertEqual(self.poll(canClaim=False)['job']['id'],first['id'])

    def test_chat_images_have_no_external_api_budget_gate(self):
        self.awaken()
        with self.game.connect() as db:db.execute("INSERT OR REPLACE INTO metadata VALUES ('daily_budget','0')")
        self.assertIsNotNone(self.poll()['job'])
        self.assertEqual(self.rows('npc_portrait_calls')[0]['reserved'],0)

    def test_complete_is_real_grayscale_durable_and_idempotent(self):
        from PIL import Image
        job=self.claim();self.sent(job)
        first=self.complete(job)
        self.game=self.reopen()
        second=self.complete(job)
        self.assertTrue(first['ready'] and second['reused'])
        self.assertEqual(first['sha256'],second['sha256'])
        row=self.rows('npc_portrait_jobs')[0]
        with Image.open(BytesIO(row['photo'])) as image:self.assertEqual(image.mode,'L')
        self.assertEqual(self.rows('npc_portrait_calls')[0]['cost'],0)
        self.assertIsNone(self.poll()['job'])
        self.assertEqual(self.game.portrait(self.owner,job['actorId']),row['photo'])
        with self.assertRaises(AccountError):self.game.portrait(self.other,job['actorId'])

    def test_photo_cannot_arrive_without_the_original_message_binding(self):
        job=self.claim()
        with self.assertRaises(AccountError):self.complete(job)
        self.sent(job)
        with self.assertRaises(AccountError):self.complete(job,messageId='another-message')
        self.assertEqual(self.rows('npc_portrait_jobs')[0]['state'],'generating')

    def test_lease_cannot_be_rebound_to_another_actor(self):
        job=self.claim();self.sent(job)
        for change in ({'lease':'f'*32},{'jobId':'portrait-'+('f'*32)},{'clientId':'another-browser-'+('b'*24)}):
            with self.assertRaises(AccountError):self.complete(job,**change)
        self.assertIsNone(self.rows('npc_portrait_jobs')[0]['photo'])

    def test_message_acknowledgement_is_idempotent(self):
        job=self.claim();self.sent(job);self.sent(job)
        with self.assertRaises(AccountError):
            self.game.image_browser_sent(self.owner,dict(self.binding(job),messageId='different-message'))
        self.complete(job);self.sent(job)
        self.assertEqual(self.rows('npc_portrait_jobs')[0]['browser_stage'],'complete')

    def test_bad_image_does_not_publish_or_settle_a_job(self):
        job=self.claim();self.sent(job)
        for photo in ('https://example.invalid/image.png','data:image/png;base64,not-an-image',
                      'data:image/png;base64,'+base64.b64encode(b'not an image').decode()):
            with self.assertRaises(AccountError):self.complete(job,photo=photo)
        self.assertEqual(self.rows('npc_portrait_calls')[0]['state'],'reserved')
        self.assertIsNone(self.rows('npc_portrait_jobs')[0]['photo'])

    def test_persona_change_retires_old_image_and_assigns_a_new_request(self):
        job=self.claim();self.sent(job)
        with self.game.connect() as db:db.execute("UPDATE actors SET description='中年修伞匠，留胡须。' WHERE id=?",(job['actorId'],))
        result=self.complete(job)
        self.assertTrue(result['retired'])
        row=self.rows('npc_portrait_jobs')[0]
        self.assertNotEqual(row['id'],job['id'])
        self.assertIsNone(row['photo'])
        self.assertEqual(row['state'],'queued')

    def test_user_supplied_portrait_is_not_overwritten(self):
        job=self.claim();self.sent(job)
        with self.game.connect() as db:db.execute("UPDATE actors SET portrait_url='/api/characters/photos/own-photo' WHERE id=?",(job['actorId'],))
        self.assertTrue(self.complete(job)['retired'])
        with self.game.connect() as db:self.assertEqual(db.execute('SELECT portrait_url FROM actors WHERE id=?',(job['actorId'],)).fetchone()[0],'/api/characters/photos/own-photo')
        self.assertIsNone(self.poll()['job'])

    def test_late_image_after_game_end_cannot_enter_the_next_round(self):
        self.start()
        with self.game.connect() as db:
            db.execute("INSERT INTO actors(id,name,description,active,visibility) VALUES ('npc-round-only','行脚商','40岁的成年商人。',1,'public')")
            self.game._queue_npc_portrait(db,'npc-round-only')
        job=self.poll()['job'];self.sent(job)
        self.game.end_game(self.owner,{'requestId':'browser-game-end-acceptance'})
        self.assertTrue(self.complete(job)['cached'])
        self.assertIsNone(self.poll()['job'])
        self.assertEqual(self.game.image_browser_status(self.owner)['chatUrl'],CHAT_URL)
        self.assertFalse(any(r['id']==job['actorId'] for r in self.rows('actors')))
        self.assertEqual(self.rows('npc_portrait_jobs')[0]['browser_stage'],'cache_only')

    def test_same_person_image_can_finish_after_round_and_is_reused(self):
        self.start();job=self.claim();self.sent(job)
        self.game.end_game(self.owner,{'requestId':'browser-cache-end-acceptance'})
        self.assertEqual(self.poll()['job']['id'],job['id'])
        self.assertTrue(self.complete(job)['ready'])
        self.awaken()
        self.assertIsNone(self.poll()['job'])
        self.assertEqual(len(self.rows('npc_portrait_calls')),1)

    def test_download_failure_preserves_the_sent_request_without_new_generation(self):
        job=self.claim();self.sent(job)
        self.game.image_browser_error(self.owner,dict(self.binding(job),code='download'))
        self.assertEqual(self.poll()['job']['id'],job['id'])
        self.assertEqual(self.poll()['job']['stage'],'sent')
        self.assertEqual(len(self.rows('npc_portrait_calls')),1)

    def test_refused_image_is_not_retried_automatically(self):
        job=self.claim();self.sent(job)
        self.game.image_browser_error(self.owner,dict(self.binding(job),code='refused'))
        self.assertIsNone(self.poll()['job'])
        self.assertEqual(self.rows('npc_portrait_jobs')[0]['state'],'failed')
        self.assertEqual(self.rows('npc_portrait_calls')[0]['cost'],0)

    def test_pause_retains_waiting_jobs(self):
        self.start();self.awaken()
        self.game.pause_game(self.owner,{'requestId':'browser-game-pause-acceptance'})
        self.assertIsNone(self.poll()['job'])
        self.assertEqual(self.rows('npc_portrait_jobs')[0]['state'],'queued')

    def test_legacy_unknown_charges_are_preserved(self):
        self.awaken()
        row=self.rows('npc_portrait_jobs')[0]
        with self.game.connect() as db:
            db.execute("UPDATE npc_portrait_jobs SET state='generating',model='old-image-provider',lease='old-reservation' WHERE id=?",(row['id'],))
            db.execute("INSERT INTO npc_portrait_calls(id,job_id,day,state,reserved,model,created_at) VALUES (?,?,?,'reserved',600000,'old-image-provider',0)",('old-reservation',row['id'],self.game.day()))
        self.game=self.reopen()
        old=self.rows('npc_portrait_calls')[0]
        self.assertEqual((old['state'],old['reserved'],old['cost']),('unknown',600000,None))
        self.assertEqual(self.poll()['job']['id'],row['id'])
        self.assertEqual(self.rows('npc_portrait_calls')[-1]['reserved'],0)
