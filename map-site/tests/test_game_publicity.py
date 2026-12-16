"""Public eyewitness facts survive private orders, newsroom failure and retries."""
import copy
import json
import unittest

import test_game as fixture
from game import AccountError, packed
from game_content_policy import narration_issue, result_report
from game_publicity import public_scene

class PublicityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):fixture.GameTests.setUpClass.__func__(cls)
    @classmethod
    def tearDownClass(cls):fixture.GameTests.tearDownClass.__func__(cls)
    setUp=fixture.GameTests.setUp
    tearDown=fixture.GameTests.tearDown
    model=fixture.GameTests.model
    budget=fixture.GameTests.budget
    command=fixture.GameTests.command
    task=fixture.GameTests.task
    drain=fixture.GameTests.drain
    count=fixture.GameTests.count

    def observed(self,fail_writer=False,cancel=False):
        self.budget();self.visibility='private';self.publish_news=False
        base=self.model;seen=[]
        public={'summary':'人物甲走访乙地，与市民当面交谈，听取住房修缮意见。','evidence':'市民和周围住户在场看见走访。'}
        def run(role,actor,task,context,history):
            if task['phase'] in ('news_write','news_review'):
                seen.append(copy.deepcopy(dict(context)))
                self.assertNotIn('私下目标标记',json.dumps({'task':task,'context':context},ensure_ascii=False))
                self.assertEqual(context['event']['summary'],public['summary'])
                self.assertEqual(context['event']['visibility'],'public')
                self.assertTrue(context['event']['newsRequired'])
                self.assertEqual(context['event']['confirmedEffects'],[])
                if fail_writer and role=='news':raise RuntimeError('news writer unavailable')
            response=base(role,actor,task,context,history)
            if task['phase']=='secretary':response['output']['proposal']['summary']='私下目标标记：人物甲安排一次走访。'
            if task['phase']=='action_review':
                self.assertEqual(task['publicObservationVersion'],1)
                response['output']['publicObservation']=public
                response['output']['publishNews']=False
            if task['phase']=='news_review' and cancel:
                response['output'].update(approved=False,newsDisposition='cancel',reason='没有公告所以不报道。')
            return response
        self.service.run_agent=run
        return public,seen

    def test_private_order_public_visit_is_reported_without_exposing_private_goal(self):
        public,seen=self.observed();task=self.command('去街巷走访')
        self.drain(20)
        with self.store.connect() as db:
            event=db.execute('SELECT * FROM events WHERE task_id=?',(task['id'],)).fetchone()
            self.assertEqual(event['visibility'],'private');self.assertEqual(event['publish_news'],1)
            self.assertEqual(json.loads(event['public_observation']),public)
            self.assertIn('私下目标标记',event['summary'])
        self.assertEqual(self.store.news(self.b)[0]['body'],public['summary'])
        self.assertGreaterEqual(len(seen),2)
        with self.store.connect() as db:
            public_source=self.store.event_known(db,event['id'],'tkc-b')
            self.assertEqual(public_source['summary'],public['summary'])
            other_task=self.store._new_task(db,'tkc-b','核对公开走访消息',user_id=self.b['id'])
            archive=self.store.build_role_archive(db,other_task,'secretary',{})
            self.assertNotIn('私下目标标记',json.dumps(archive,ensure_ascii=False))
            self.assertTrue(any(row['id']==event['id'] for row in archive['events']))

    def test_brief_is_atomic_with_execution_and_survives_writer_failure(self):
        public,_=self.observed(fail_writer=True);task=self.command('公开走访但写稿服务中断')
        for _ in range(10):
            self.service.run_once()
            with self.store.connect() as db:
                event=db.execute('SELECT id FROM events WHERE task_id=?',(task['id'],)).fetchone()
            if event:break
        self.assertEqual(self.store.news(self.b)[0]['body'],public['summary'])
        self.assertFalse(any(call[0]=='news' for call in self.calls))
        self.drain(10)
        self.assertEqual(self.count('news'),1)
        self.assertEqual(self.store.news(self.b)[0]['body'],public['summary'])

    def test_cancel_cannot_withdraw_public_brief_or_repeat_event(self):
        self.observed(cancel=True);task=self.command('完成已被旁观者看见的走访')
        self.drain(20)
        self.assertEqual(self.count('events'),1);self.assertEqual(self.count('news'),1)
        with self.store.connect() as db:
            event=db.execute('SELECT * FROM events WHERE task_id=?',(task['id'],)).fetchone()
            self.assertEqual(event['publish_news'],1)
            self.store.deliver_public_brief(db,event)
        self.assertEqual(self.count('news'),1)

    def test_actual_eyewitness_scene_cannot_be_labelled_private_by_omission(self):
        proposal={'visibility':'private','mutations':[]}
        for text in ['警员在众人眼下带走了两名成年人。','街坊聚拢堵住巷口。','与二十余名市民当面交谈。']:
            self.assertTrue(public_scene(text))
            with self.assertRaises(AccountError):self.store.validate_public_observation(None,True,proposal,text)
        for text in ['密室会面无人目睹。','避免围观，双方在封闭房间交谈。','如果当众执行会招来议论。']:
            self.assertFalse(public_scene(text))
            self.assertIsNone(self.store.validate_public_observation(None,True,proposal,text))

    def test_secret_activity_and_rejected_plan_do_not_create_public_news(self):
        self.budget();self.visibility='private';self.publish_news=False
        self.command('在书房核对私人资料');self.drain()
        self.assertEqual(self.count('events'),1);self.assertEqual(self.count('news'),0)

    def test_server_report_rejects_protective_padding_before_delivery(self):
        self.observed();task=self.command('走访');self.drain(20)
        with self.store.connect() as db:
            event=db.execute('SELECT id FROM events WHERE task_id=?',(task['id'],)).fetchone()
            report=self.store._new_task(db,'tkc-a','汇报','report',self.a['id'],'report-prose-test',event['id'])
            db.execute("UPDATE tasks SET state='running',phase='secretary_report',lease='prose-test' WHERE id=?",(report['id'],))
            report=db.execute('SELECT * FROM tasks WHERE id=?',(report['id'],)).fetchone()
        with self.assertRaises(AccountError):self.store.complete_personal_report(report,{'message':'先生，走访已经结束，未参与任何威逼。'})

    def test_fallback_reports_result_without_audit_prefix_or_protective_clauses(self):
        text=result_report('人物甲走访了三户住户。三户都提出修屋顶。未当场许诺钱粮。','人物甲')
        self.assertTrue(text.startswith('您'));self.assertIn('三户',text)
        self.assertNotIn('办理结果已经确认',text);self.assertNotIn('未当场许诺',text)

class NarrativePolicyTests(unittest.TestCase):
    def test_official_speech_is_retained_without_orphan_narrator_hedges(self):
        official='警务小队强行带走周成。市政府声称只是例行处置。'
        self.assertFalse(narration_issue(official,{'summary':official}))
        for text in ['市府对外只称例行处置，未说明周成所涉事由。','不能证明此次处置违法。','尚不能确认存在滥权。']:
            self.assertTrue(narration_issue(text,{'summary':text}),text)
        quote='警长声称：“不能证明是我动的手。”'
        self.assertFalse(narration_issue(quote,{'summary':quote}))
        self.assertFalse(narration_issue('令人震惊的是，警察竟然没有任何理由就带走了一位商贩。'))

    def test_shared_policy_blocks_padding_but_preserves_failure_and_attributed_denial(self):
        for text in ['医官未参与威逼。','市府款项一分未支。','此次并非违法行为。','走访没有动用公款。']:
            self.assertTrue(narration_issue(text),text)
        for text in ['只找到四人，还差六人。','尚未付款，名单仍未补齐。','警员拒绝继续行动。']:
            self.assertFalse(narration_issue(text),text)
        source={'summary':'警长声称：“我未参与威逼。”'}
        self.assertFalse(narration_issue(source['summary'],source))

if __name__=='__main__':unittest.main()
