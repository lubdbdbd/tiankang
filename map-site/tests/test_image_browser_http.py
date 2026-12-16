"""Real HTTP boundary for the authenticated browser image outbox."""
import base64
from io import BytesIO
import json
from pathlib import Path
import sys
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request,urlopen

SITE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(SITE))
from auth import COOKIE
from game_image_browser import CHAT_URL
from server import make_server
import test_people_rules as fixtures

class ImageBrowserHttpTests(unittest.TestCase):
    setUpClass=fixtures.PeopleRulesTests.__dict__['setUpClass']
    reopen=fixtures.PeopleRulesTests.reopen
    def setUp(self):
        fixtures.PeopleRulesTests.setUp(self)
        self.server=make_server(SITE,0,self.root/'accounts.sqlite3',game_database=self.root/'game.sqlite3',game_worker=False)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.addCleanup(self.close)
        self.base='http://127.0.0.1:'+str(self.server.server_port)
        self.owner_token=self.server.accounts.login({'username':'陆白','password':'people-owner-test-password'},'http-owner')[1]
        self.other_token=self.server.accounts.login({'username':'人物机制旁观','password':'people-other-test-password'},'http-other')[1]
        with self.server.game.connect() as db:
            db.execute("INSERT INTO actors(id,name,description,active,visibility) VALUES ('npc-http-image','照相匠','35岁的成年照相匠。',1,'public')")
            self.server.game._queue_npc_portrait(db,'npc-http-image')
        self.client='http-browser-'+('b'*32)
    def close(self):
        self.server.shutdown();self.server.game_service.stop();self.server.server_close();self.thread.join(3)
    def request(self,path='',payload=None,token=True,headers=None):
        h={'Origin':self.base,'X-Tiankang-Request':'1','Content-Type':'application/json'}
        if token:h['Cookie']=COOKIE+'='+(self.owner_token if token is True else token)
        if headers:h.update(headers)
        body=json.dumps(payload).encode() if payload is not None else None
        request=Request(self.base+('/api/game/admin/image-browser'+path if not path.startswith('/api/') else path),body,h)
        try:
            with urlopen(request,timeout=15) as response:return response.status,response.read(),dict(response.headers)
        except HTTPError as error:return error.code,error.read(),dict(error.headers)
    def claim(self):
        status,body,_=self.request('/poll',{'clientId':self.client,'chatUrl':CHAT_URL,'canClaim':True})
        self.assertEqual(status,200);return json.loads(body)['job']
    def binding(self,job):return {'clientId':self.client,'chatUrl':CHAT_URL,'jobId':job['id'],'lease':job['lease'],'messageId':'message-for-'+job['id']}

    def test_anonymous_and_non_owner_do_not_obtain_private_jobs(self):
        self.assertEqual(self.request(token=False)[0],401)
        self.assertEqual(self.request(token=self.other_token)[0],403)
        self.assertEqual(self.request('/poll',{'clientId':self.client,'chatUrl':CHAT_URL,'canClaim':True},self.other_token)[0],403)
        with self.server.game.connect() as db:self.assertEqual(db.execute('SELECT COUNT(*) FROM npc_portrait_calls').fetchone()[0],0)

    def test_owner_sees_fixed_provider_and_uncached_private_status(self):
        status,body,headers=self.request()
        self.assertEqual(status,200);self.assertEqual(json.loads(body)['chatUrl'],CHAT_URL)
        self.assertEqual(headers['Cache-Control'],'no-store')
        self.assertNotIn('prompt',json.loads(body))

    def test_csrf_is_still_enforced_for_browser_image_writes(self):
        status,_,_=self.request('/poll',{'clientId':self.client,'chatUrl':CHAT_URL,'canClaim':True},headers={'X-Tiankang-Request':'0'})
        self.assertEqual(status,403)

    def test_real_large_image_upload_is_processed_and_private(self):
        from PIL import Image
        image=Image.effect_noise((600,800),70).convert('RGB');raw=BytesIO();image.save(raw,format='PNG')
        data=raw.getvalue();self.assertGreater(len(data),50000)
        job=self.claim();binding=self.binding(job)
        self.assertEqual(self.request('/sent',binding)[0],200)
        payload=dict(binding,photo='data:image/png;base64,'+base64.b64encode(data).decode())
        status,body,_=self.request('/complete',payload)
        self.assertEqual(status,200);self.assertTrue(json.loads(body)['ready'])
        path='/api/game/portraits/'+job['actorId']
        self.assertEqual(self.request(path,token=False)[0],401)
        self.assertEqual(self.request(path,token=self.other_token)[0],404)
        status,photo,_=self.request(path)
        self.assertEqual(status,200)
        with Image.open(BytesIO(photo)) as output:self.assertEqual(output.mode,'L')
        with self.server.game.connect() as db:
            self.assertEqual(tuple(db.execute('SELECT state,reserved,cost FROM npc_portrait_calls').fetchone()),('settled',0,0))
            self.assertEqual(db.execute('SELECT COUNT(*) FROM model_calls').fetchone()[0],0)

    def test_changing_chat_url_or_lease_cannot_write_another_portrait(self):
        self.assertEqual(self.request('/poll',{'clientId':self.client,'chatUrl':'https://chatgpt.com/','canClaim':True})[0],409)
        job=self.claim();binding=self.binding(job);binding['lease']='a'*32
        self.assertEqual(self.request('/sent',binding)[0],409)

    def test_unknown_browser_error_does_not_echo_untrusted_text(self):
        job=self.claim();payload=self.binding(job);payload.pop('messageId');payload['code']='untrusted error text'
        status,body,_=self.request('/error',payload)
        self.assertEqual(status,400);self.assertNotIn(b'untrusted error text',body)
