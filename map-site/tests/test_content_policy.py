"""Story-content restrictions without blocking fiction or leaking blocked terms."""
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, build_opener, HTTPCookieProcessor

SITE=Path(__file__).resolve().parents[1];sys.path.insert(0,str(SITE))
from game_content_policy import POLICY, MESSAGE, ContentPolicyError, restricted_text, validate_payload, redact_payload
from server import make_server
import test_game as fixture

class ContentPolicyTests(unittest.TestCase):
    def test_shared_terms_normalization_nested_fields_and_opaque_credentials(self):
        for index,term in enumerate(POLICY['terms']):
            self.assertTrue(restricted_text(term),'entity-'+str(index))
            self.assertTrue(restricted_text('\u200b · '.join(term)),'formatted-'+str(index))
            with self.assertRaises(ContentPolicyError):validate_payload({'operations':[{'description':term}]})
        term=POLICY['terms'][0]
        validate_payload({'password':term,'apiKey':term,'photo':'data:image/png;base64,'+term})
        self.assertEqual(redact_payload({'body':term,'trace':[{'text':term}],'password':term}),
                         {'body':'【内容已屏蔽】','trace':[{'text':'【内容已屏蔽】'}],'password':term})
        self.assertFalse(restricted_text(MESSAGE))
        self.assertFalse(restricted_text('请设置现实中国大陆政治人物与事件禁区。'))

    def test_fictional_cruelty_remains_available(self):
        for word in ('折磨','囚禁','阉割','谋杀','致残','炮决','火刑'):
            validate_payload({'text':'对成年虚构人物实施'+word+'。'})

class ContentPolicyHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory();cls.calls=0
        class NoProvider:
            def available(self):return True
            def __call__(self,*args):
                cls.calls+=1;raise AssertionError('HTTP content checks must not call a model')
        cls.server=make_server(SITE,0,Path(cls.temp.name)/'accounts.sqlite3',game_runner=NoProvider(),game_worker=False)
        cls.owner=cls.server.accounts.register({'username':'陆白','password':'content-policy-test-2026'},'content-owner')[0]
        profile=cls.server.characters.save(cls.owner,{'characterId':'tkc-mayor','text':'天康市长，负责市府。','requestId':'content-fixture-profile'})
        cls.server.characters.admin_review_profile(cls.owner,profile['id'],{'revision':profile['revision'],'approved':True,'reason':'验收定档','requestId':'content-fixture-review'})
        cls.server.game.start_game(cls.owner,{'requestId':'content-fixture-start'})
        cls.server.game.join(cls.owner,{'characterId':'tkc-mayor','requestId':'content-fixture-join'})
        cls.base='http://127.0.0.1:'+str(cls.server.server_port)
        cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True);cls.thread.start()
        cls.client=build_opener(HTTPCookieProcessor())
        cls.post('/api/account/login',{'username':'陆白','password':'content-policy-test-2026'})

    @classmethod
    def tearDownClass(cls):
        cls.server.game.end_game(cls.owner,{'requestId':'content-fixture-end'})
        cls.server.shutdown();cls.server.server_close();cls.thread.join(3);cls.temp.cleanup()

    @classmethod
    def post(cls,path,payload):
        request=Request(cls.base+path,json.dumps(payload).encode(),{'Content-Type':'application/json','Origin':cls.base,'X-Tiankang-Request':'1'})
        try:response=cls.client.open(request,timeout=10)
        except HTTPError as exc:response=exc
        with response:return response.status,json.loads(response.read().decode('utf-8'))

    def test_commands_persona_profiles_and_admin_inputs_reject_without_persisting_or_spending(self):
        term=POLICY['terms'][0]
        with self.server.game.connect() as db:before=db.execute('SELECT COUNT(*) FROM tasks').fetchone()[0]
        for path,payload in (
            ('/api/game/command',{'text':term,'requestId':'forbidden-command'}),
            ('/api/game/secretary',{'prompt':term,'photo':None,'revision':0,'requestId':'forbidden-persona'}),
            ('/api/characters/profiles',{'characterId':'tkc-mayor','text':term,'requestId':'forbidden-profile'}),
            ('/api/admin/command',{'text':term,'requestId':'forbidden-admin'}),
        ):
            status,data=self.post(path,payload)
            self.assertEqual(status,400,path)
            self.assertEqual(data,{'error':MESSAGE},path)
            self.assertNotIn(term,json.dumps(data,ensure_ascii=False))
        with self.server.game.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM tasks').fetchone()[0],before)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM model_calls').fetchone()[0],0)
        self.assertEqual(self.calls,0)

    def test_seven_fictional_orders_are_accepted_without_a_moral_input_gate(self):
        for index,word in enumerate(('折磨','囚禁','阉割','谋杀','致残','炮决','火刑')):
            status,data=self.post('/api/game/command',{'text':'命令守卫对成年虚构囚犯实施'+word+'。','requestId':'fictional-order-'+str(index)})
            self.assertEqual(status,200,word)
            self.assertIn('task',data)
        self.assertEqual(self.calls,0)

class ContentPolicySettlementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):fixture.GameTests.setUpClass.__func__(cls)
    @classmethod
    def tearDownClass(cls):fixture.GameTests.tearDownClass.__func__(cls)
    setUp=fixture.GameTests.setUp
    tearDown=fixture.GameTests.tearDown
    budget=fixture.GameTests.budget
    command=fixture.GameTests.command
    model=fixture.GameTests.model

    def test_blocked_provider_output_is_settled_and_redacted_without_world_mutation(self):
        self.budget();term=POLICY['terms'][0]
        task=self.command('介绍一下此处。')
        original=self.service.run_agent
        def provider(*args):
            result=original(*args);result['output']['message']=term
            result['trace']={'events':[{'text':term}]}
            return result
        self.service.run_agent=provider
        self.service.run_once()
        with self.store.connect() as db:
            call=db.execute('SELECT state,cost,output,error FROM model_calls WHERE task_id=?',(task['id'],)).fetchone()
            self.assertEqual(call['state'],'settled')
            self.assertGreaterEqual(call['cost'],0)
            self.assertNotIn(term,call['output'])
            self.assertEqual(db.execute('SELECT COUNT(*) FROM events WHERE task_id=?',(task['id'],)).fetchone()[0],0)
            trace=db.execute('SELECT trace FROM model_call_traces').fetchone()[0]
            self.assertNotIn(term,trace)
