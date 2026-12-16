"""Actor-visible decisions, delegated preparation and durable goal continuation."""
import unittest
import sqlite3
from pathlib import Path

import test_game as fixture
from game import AccountError, GameStore, NeedsDecision, packed


class WorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.GameTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        fixture.GameTests.tearDownClass.__func__(cls)

    setUp = fixture.GameTests.setUp
    tearDown = fixture.GameTests.tearDown
    model = fixture.GameTests.model
    budget = fixture.GameTests.budget
    command = fixture.GameTests.command
    task = fixture.GameTests.task
    drain = fixture.GameTests.drain
    count = fixture.GameTests.count

    def test_storage_recovery_reuses_paid_ruling_and_commits_each_effect_once(self):
        self.budget()
        original_model=self.model
        def run(role,actor,task,context,history):
            response=original_model(role,actor,task,context,history)
            if role=='secretary' and task['phase']=='secretary':
                response['output']['proposal']['intent']={'goal':'公布营业消息','method':'在自家公告栏张贴','targetIds':[actor],'constraints':[]}
            if role=='director' and task['phase']=='action_review':
                response['output'].update(resolution={'outcome':'success','summary':'营业消息已张贴。',
                    'durationMinutes':30,'costs':[],'basisEventIds':[],
                    'mutations':[{'type':'status','actorId':actor,'status':'已张贴营业消息','expectedRevision':context['actor']['revision']}]})
            return response
        self.service.run_agent=run
        task=self.command('张贴营业消息')
        for _ in range(12):
            if self.task(task['id'])['phase']=='execute':break
            self.service.run_once()
        before=self.task(task['id']);self.assertEqual(before['phase'],'execute',dict(before))
        with self.store.connect() as db:
            db.execute('UPDATE tasks SET available_at=0 WHERE id=?',(task['id'],))
            charges=[tuple(row) for row in db.execute('SELECT id,cost,state FROM model_calls ORDER BY id')]
        execute=self.store._execute; failed=[]
        def unavailable(*args,**kwargs):
            result=execute(*args,**kwargs)
            if kwargs.get('connection') is not None and not failed:
                failed.append(True)
                raise sqlite3.OperationalError('database or disk is full')
            return result
        self.store._execute=unavailable
        self.service.run_once()
        current=self.task(task['id']);self.assertEqual(current['state'],'failed')
        with self.store.connect() as db:
            notices=db.execute("SELECT text FROM messages WHERE task_id=? AND step_key LIKE 'storage-interrupted:%'",(task['id'],)).fetchall()
            self.assertEqual(len(notices),1);self.assertIn('暂时中断',notices[0]['text'])
        for name in ('resolution','dependencies','reviewed_revision','available_tick'):
            self.assertEqual(current[name],before[name])
        self.assertEqual(self.count('events'),0);self.assertEqual(self.count('news'),0)
        with self.store.connect() as db:
            self.assertEqual(charges,[tuple(row) for row in db.execute('SELECT id,cost,state FROM model_calls ORDER BY id')])
        self.store._execute=execute
        payload={'taskId':task['id'],'requestId':'storage-recovery-retry-once'}
        self.store.decide(self.a,payload,retry=True)
        self.store.decide(self.a,payload,retry=True)
        self.drain(30)
        self.assertEqual(self.task(task['id'])['state'],'completed')
        self.assertEqual(self.count('events'),1);self.assertEqual(self.count('news'),1)
        with self.store.connect() as db:
            for identity,cost,state in charges:
                self.assertEqual(tuple(db.execute('SELECT cost,state FROM model_calls WHERE id=?',(identity,)).fetchone()),(cost,state))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM model_calls WHERE task_id=? AND phase='action_review'",(task['id'],)).fetchone()[0],1)
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0],'ok')
        self.store.end_game(self.owner,{'requestId':'storage-recovery-end-round'})
        self.assertFalse(self.store.game_status()['started'])

    def check_cancelled_report(self, preserve_brief=False):
        self.budget()
        original = self.model
        reviews = []
        def run(role, actor, request, context, history):
            response = original(role, actor, request, context, history)
            if request['phase'] == 'action_review':
                response['output']['feedback'] = None
            if request['phase'] == 'news_review':
                self.assertEqual(request['newsReviewVersion'], 1)
                self.assertTrue(context['newsQualification']['reason'])
                reviews.append(request)
                response['output'].update(approved=False, requiresAdmin=False, proposal=None,
                    reason='PRIVATE_NEWS_REASON: 本次没有新的公开变化。',
                    newsDisposition='rewrite' if preserve_brief and len(reviews) == 1 else 'cancel')
            return response
        self.service.run_agent = run
        task = self.command()
        if preserve_brief:
            with self.store.connect() as db:
                db.execute('UPDATE tasks SET generation=7,repair_phase=\'action_review\',phase_repair_count=1 WHERE id=?', (task['id'],))
        self.drain()
        settled = self.task(task['id'])
        self.assertEqual((settled['state'], settled['phase'], settled['error']), ('completed', 'done', ''))
        self.assertEqual(len(reviews), 2 if preserve_brief else 1)
        self.assertEqual(self.count('events'), 1)
        self.assertEqual(self.count('news'), 1)
        self.assertEqual(settled['publish_news'], 1)
        self.assertEqual(settled['brief_published'], 1)
        self.assertEqual(len([row for row in self.messages(task['id']) if row['step_key'].startswith('outcome:')]), 1)
        self.assertNotIn('PRIVATE_NEWS_REASON', packed(self.store.tasks(self.a)))
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT publish_news FROM events').fetchone()[0], 1)
            audit = db.execute("SELECT detail FROM admin_audit WHERE action='finish-news'").fetchone()[0]
            self.assertIn('PRIVATE_NEWS_REASON', audit)
        with self.assertRaises(AccountError):
            self.store.finish_unneeded_news(settled, '不能重用已完成的任务执行权。')

    def test_unneeded_news_ends_without_replaying_completed_action(self):
        self.check_cancelled_report()

    def test_unneeded_deeper_report_preserves_an_already_published_brief(self):
        self.check_cancelled_report(preserve_brief=True)

    def feedback(self, disposition='revise'):
        return {'disposition': disposition, 'reason': '尚未取得报馆的实际受理答复。',
                'nextSteps': ['先拟一份据实的广告，再到报馆广告柜台洽谈。'], 'basisEventIds': []}

    def messages(self, task_id):
        with self.store.connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM messages WHERE task_id=? AND role='secretary' ORDER BY id", (task_id,))]

    def test_report_failure_does_not_reopen_or_repeat_a_completed_action(self):
        self.budget()
        original = self.model
        def run(role, actor, task, context, history):
            if role == 'news':
                raise RuntimeError('report unavailable')
            return original(role, actor, task, context, history)
        self.service.run_agent = run
        task = self.command()
        self.drain()
        self.assertEqual(self.task(task['id'])['state'], 'failed')
        self.assertEqual(self.store.tasks(self.a)[0]['state'], 'completed')
        self.assertEqual(self.count('events'), 1)
        self.assertEqual(self.count('news'), 1)
        messages = self.messages(task['id'])
        self.assertEqual(len([row for row in messages if row['step_key'].startswith('outcome:')]), 1)
        self.assertFalse(any(row['step_key'].startswith('terminal:') for row in messages))

    def rejection_model(self, disposition='revise', always=False):
        original = self.model
        reviews = []

        def run(role, actor, task, context, history):
            response = original(role, actor, task, context, history)
            if role == 'secretary':
                response['output']['message'] = '先整理广告草稿。' if not context['workflow']['revision'] else '广告草稿已补好，接着洽谈受理。'
            if role == 'director' and task['phase'] == 'action_review':
                reviews.append(task['id'])
                if always or len(reviews) == 1:
                    response['output'].update(publicObservation=None, approved=False, proposal=None, publishNews=False,
                        adjudication=None, reason='PRIVATE_DIRECTOR_REASON: 报馆私下有一项未公开安排。',
                        feedback=self.feedback(disposition))
                else:
                    response['output']['feedback'] = None
            return response

        self.service.run_agent = run
        return reviews

    def test_rejection_without_intent_reaches_secretary_and_repairs_without_leaking_audit(self):
        self.budget()
        self.publish_news = False
        self.visibility = 'private'
        self.rejection_model()
        task = self.command('找个报纸发个广告')
        self.service.run_once()
        self.service.run_once()
        visible = self.messages(task['id'])
        self.assertEqual(len(visible), 1)
        self.assertEqual(self.task(task['id'])['state'], 'queued')
        self.drain(20)
        self.assertEqual(self.task(task['id'])['state'], 'completed')
        visible = self.messages(task['id'])
        self.assertEqual(len(visible), 2)
        self.assertEqual(visible[-1]['text'], self.task(task['id'])['message'])
        repaired = [call for call in self.calls if call[0] == 'secretary'][-1]
        self.assertEqual(repaired[3]['workflow']['originalGoal'], '找个报纸发个广告')
        self.assertEqual(repaired[3]['workflow']['decision'], self.feedback())
        self.assertIn('previousProposal', repaired[3]['workflow'])
        exposed = packed([repaired[2:], visible, self.store.tasks(self.a)])
        self.assertNotIn('PRIVATE_DIRECTOR_REASON', exposed)
        self.assertNotIn('未公开安排', exposed)
        self.assertEqual(self.count('events'), 1)
        self.assertEqual(self.store.tasks(self.b), [])

    def test_semantic_revision_is_independent_of_output_repair_allowance(self):
        self.budget()
        self.publish_news = False
        self.visibility = 'private'
        self.rejection_model()
        task = self.command()
        self.service.run_once()
        with self.store.connect() as db:
            db.execute('UPDATE tasks SET repair_count=1 WHERE id=?', (task['id'],))
        self.drain(20)
        current = self.task(task['id'])
        self.assertEqual((current['state'], current['repair_count'], current['workflow_revisions']), ('completed', 1, 1))

    def test_rejected_intent_is_replanned_and_adjudicated_with_its_actual_result(self):
        self.budget()
        self.publish_news = False
        self.visibility = 'private'
        original = self.model
        reviews = []
        def run(role, actor, task, context, history):
            response = original(role, actor, task, context, history)
            if role == 'secretary':
                response['output']['proposal']['intent'] = {'goal': '刊登修伞广告', 'method': '先拟稿，再经公开柜台办理', 'targetIds': [actor], 'constraints': []}
            if role == 'director' and task['phase'] == 'action_review':
                reviews.append(task['id'])
                if len(reviews) == 1:
                    response['output'].update(publicObservation=None, approved=False, proposal=None, adjudication=None, resolution=None, feedback=self.feedback())
                else:
                    response['output'].update(feedback=None, resolution={'outcome': 'success', 'summary': '修伞广告已受理。',
                        'durationMinutes': 0, 'costs': [], 'basisEventIds': [], 'mutations': []})
            return response
        self.service.run_agent = run
        task = self.command('找个报纸发个广告')
        self.drain(20)
        self.assertEqual(self.task(task['id'])['state'], 'completed')
        self.assertEqual(self.store.task_public(self.task(task['id']))['resolution']['summary'], '修伞广告已受理。')

    def test_invalid_review_does_not_publish_feedback_before_the_whole_contract_is_valid(self):
        self.budget()
        original = self.model
        def invalid(role, actor, task, context, history):
            response = original(role, actor, task, context, history)
            if role == 'director' and task['phase'] == 'action_review':
                response['output'].update(publicObservation=None, approved=False, proposal=None, feedback=self.feedback())
                # A refusal cannot also include an executable difficulty ruling.
            return response
        self.service.run_agent = invalid
        task = self.command()
        self.drain(20)
        self.assertEqual(self.task(task['id'])['state'], 'failed')
        self.assertFalse(any(row['step_key'].startswith('decision:') for row in self.messages(task['id'])))
        self.assertIn('重试', self.messages(task['id'])[-1]['text'])

    def test_clarification_and_real_block_return_reason_and_options_without_replanning(self):
        self.budget()
        for disposition in ('clarify', 'blocked'):
            with self.subTest(disposition=disposition):
                self.calls = []
                self.rejection_model(disposition, always=True)
                task = self.command(request='workflow-' + disposition)
                self.drain(10)
                current = self.task(task['id'])
                self.assertEqual((current['state'], current['workflow_revisions']), ('rejected', 0))
                public = self.store.task_public(current)
                self.assertEqual(public['error'], self.store.feedback_text(self.feedback(disposition)))
                self.assertEqual(len([call for call in self.calls if call[0] == 'secretary']), 1)
                self.assertEqual(self.messages(task['id'])[-1]['text'], public['error'])
        self.assertEqual(self.count('events'), 0)

    def test_repeated_revision_stops_with_visible_reason_and_keeps_each_reply(self):
        self.budget()
        reviews = self.rejection_model(always=True)
        task = self.command()
        self.drain(40)
        self.assertEqual(self.task(task['id'])['state'], 'rejected')
        self.assertEqual(len(reviews), 4)
        self.assertEqual(self.task(task['id'])['workflow_revisions'], 3)
        self.assertEqual(len(self.messages(task['id'])), 2)
        self.assertIn('报馆的实际受理', self.messages(task['id'])[-1]['text'])
        self.assertEqual(self.count('events'), 0)

    def test_feedback_rejects_private_evidence_control_words_and_empty_options(self):
        task = self.command()
        cases = [None, dict(self.feedback(), nextSteps=[]), dict(self.feedback(), disposition='continue'),
                 dict(self.feedback(), reason='请运行submit_proposal'),
                 dict(self.feedback(), basisEventIds=['event-private-other-person'])]
        with self.store.connect() as db:
            for value in cases:
                with self.subTest(value=value), self.assertRaises(AccountError):
                    self.store.validate_action_feedback(db, self.task(task['id']), value, False)
            self.assertIsNone(self.store.validate_action_feedback(db, task, None, True))

    def test_failed_provider_always_leaves_an_actor_visible_reply(self):
        self.budget()
        def failed(*_args):
            raise RuntimeError('PRIVATE_PROVIDER_CREDENTIAL')
        self.service.run_agent = failed
        task = self.command()
        self.drain()
        self.assertEqual(self.task(task['id'])['state'], 'failed')
        messages = self.messages(task['id'])
        self.assertEqual(len(messages), 1)
        self.assertIn('重试', messages[0]['text'])
        self.assertNotIn('PRIVATE_PROVIDER', packed(messages))

    def test_fully_priced_output_limit_is_corrected_once_without_retrying_unknown_transport(self):
        from game_runner import ModelRunError
        self.budget()
        self.publish_news = False
        self.visibility = 'private'
        original = self.model
        failures = []
        def limited(role, actor, task, context, history):
            if role == 'director' and task['phase'] == 'action_review' and not failures:
                failures.append(task['id'])
                raise ModelRunError('答复过长', {'costCny': .01, 'inputTokens': 10, 'outputTokens': 20}, code='OUTPUT_LIMIT')
            return original(role, actor, task, context, history)
        self.service.run_agent = limited
        task = self.command()
        self.drain(20)
        self.assertEqual(self.task(task['id'])['state'], 'completed')
        self.assertEqual(self.task(task['id'])['repair_count'], 1)
        self.assertEqual(self.count('events'), 1)
        self.assertAlmostEqual(self.store.config()['spentCny'], .03)
        attempts = []
        def unknown(*_args):
            attempts.append(1)
            raise ModelRunError('连接中断', code='TRANSPORT')
        self.service.run_agent = unknown
        second = self.command(request='workflow-unknown-transport')
        self.drain(20)
        self.assertEqual(self.task(second['id'])['state'], 'failed')
        self.assertEqual(len(attempts), 1)

    def test_secretary_and_director_have_independent_bounded_structural_repairs(self):
        from game_runner import ModelRunError
        self.budget()
        self.publish_news = False
        self.visibility = 'private'
        original = self.model
        failed = set()
        def run(role, actor, task, context, history):
            if role in ('secretary', 'director') and role not in failed:
                failed.add(role)
                raise ModelRunError('答复需要纠正', {'costCny': .01, 'inputTokens': 10, 'outputTokens': 20}, code='OUTPUT_LIMIT')
            return original(role, actor, task, context, history)
        self.service.run_agent = run
        task = self.command()
        self.drain(20)
        self.assertEqual(self.task(task['id'])['state'], 'completed')
        self.assertEqual(self.task(task['id'])['repair_count'], 2)
        self.assertEqual(self.task(task['id'])['phase_repair_count'], 1)
        self.assertEqual(self.count('events'), 1)
        self.assertAlmostEqual(self.store.config()['spentCny'], .04)

    def test_autonomous_person_receives_safe_repair_feedback_and_retains_revised_thought(self):
        self.budget()
        original = self.model
        def run(role, actor, task, context, history):
            response = original(role, actor, task, context, history)
            if role == 'npc' and not context.get('actionFeedback'):
                response['output'].update(kind='action', message='我先去报馆交广告。', proposal={
                    'summary': '记者丙尝试办理广告。', 'visibility': 'private', 'participants': [actor],
                    'relatedActorIds': [], 'expectedRevision': context['worldRevision'], 'mutations': [], 'requiresAdmin': False})
            elif role == 'npc':
                response['output']['message'] = '我先把广告内容核准，再去柜台。'
            elif role == 'director' and task['phase'] == 'action_review':
                response['output'].update(publicObservation=None, approved=False, adjudication=None, proposal=None, publishNews=False,
                    reason='PRIVATE_AUDIT_NOT_FOR_PERSON', feedback=self.feedback())
            return response
        self.service.run_agent = run
        with self.store.connect() as db:
            task = self.store._new_task(db, 'tkc-npc', '考虑广告客户的需求。', 'reaction')
        self.drain(20)
        self.assertEqual(self.task(task['id'])['state'], 'completed')
        revised = [call for call in self.calls if call[0] == 'npc'][-1]
        self.assertEqual(revised[3]['actionFeedback'], self.feedback())
        self.assertNotIn('PRIVATE_AUDIT', packed(revised[2:]))
        with self.store.connect() as db:
            thoughts = [row['text'] for row in db.execute("SELECT * FROM messages WHERE task_id=? AND channel='npc_thought'", (task['id'],))]
        self.assertEqual(len(thoughts), 2)
        self.assertEqual(self.count('communications'), 0)

    def test_message_index_migration_and_restart_keep_distinct_steps_idempotent(self):
        task = self.command()
        with self.store.connect() as db:
            self.store._message(db, 'tkc-a', 'secretary', '第一条', ['tkc-a'], task['id'], 'secretary', self.a['id'])
            db.execute('DROP INDEX message_once')
            db.execute('CREATE UNIQUE INDEX message_once ON messages(task_id,role)')
        again = GameStore(self.accounts, self.characters, self.path, seed_path=Path(self.temp.name) / 'none.json')
        with again.connect() as db:
            for _ in range(2):
                again._message(db, 'tkc-a', 'secretary', '第二条', ['tkc-a'], task['id'], 'secretary', self.a['id'], 'revision:1')
        self.assertEqual([row['text'] for row in self.messages(task['id'])], ['第一条', '第二条'])

    def continuation_model(self):
        original = self.model
        def run(role, actor, task, context, history):
            response = original(role, actor, task, context, history)
            step = context.get('workflow', {}).get('step', 0)
            if role == 'secretary':
                proposal = response['output']['proposal']
                proposal.update(summary='广告稿已拟定。' if step == 0 else '广告已交报馆受理。',
                    mutations=[{'type': 'status', 'actorId': actor, 'status': '广告已拟稿' if step == 0 else '广告已受理',
                                'expectedRevision': context['actor']['revision']}])
            elif role == 'director' and task['phase'] == 'action_review':
                response['output']['feedback'] = dict(self.feedback('continue'), reason='据实的广告稿已拟定。') if step == 0 else None
            return response
        self.service.run_agent = run

    def test_approved_partial_step_continues_after_commit_with_original_goal_and_fact(self):
        self.budget()
        self.publish_news = False
        self.visibility = 'private'
        self.visibility = 'private'
        self.continuation_model()
        task = self.command('找个报纸发个广告')
        self.service.run_once(); self.service.run_once()
        self.assertEqual(self.count('tasks'), 1)
        self.assertEqual(self.count('events'), 0)
        self.service.run_once()
        self.assertEqual(self.count('events'), 1)
        with self.store.connect() as db:
            child = dict(db.execute('SELECT * FROM tasks WHERE workflow_root_id=?', (task['id'],)).fetchone())
        self.assertEqual((child['actor_id'], child['user_id'], child['text']), ('tkc-a', self.a['id'], '找个报纸发个广告'))
        self.drain(20)
        self.assertEqual(self.task(child['id'])['state'], 'completed')
        followup = [call for call in self.calls if call[0] == 'secretary'][-1][3]['workflow']
        self.assertEqual(followup['step'], 1)
        self.assertEqual(followup['decision']['disposition'], 'continue')
        self.assertEqual(followup['completedEventId'], self.task(task['id'])['event_id'])
        self.assertEqual(self.count('events'), 2)
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT status FROM actors WHERE id='tkc-a'").fetchone()[0], '广告已受理')
            db.execute("UPDATE tasks SET state='running',lease='repeat-execute' WHERE id=?", (task['id'],))
        self.store.execute(task['id'], 'repeat-execute')
        self.assertEqual(self.count('tasks'), 2)
        self.assertEqual(self.count('events'), 2)

    def test_paused_continuation_waits_and_round_end_clears_pending_work(self):
        self.budget()
        self.publish_news = False
        self.visibility = 'private'
        self.continuation_model()
        self.command()
        for _ in range(3): self.service.run_once()
        self.store.pause_game(self.owner, {'requestId': 'workflow-pause-acceptance'})
        self.assertEqual(self.service.run_once(), 0)
        self.assertEqual(self.count('events'), 1)
        self.store.resume_game(self.owner, {'requestId': 'workflow-resume-acceptance'})
        self.drain(20)
        self.assertEqual(self.count('events'), 2)
        self.store.end_game(self.owner, {'requestId': 'workflow-end-acceptance'})
        self.assertEqual(self.count('tasks'), 0)

    def test_automatic_step_limit_returns_concrete_remaining_work_without_new_children(self):
        self.budget()
        self.publish_news = False
        self.visibility = 'private'
        original = self.model
        def continuing(role, actor, task, context, history):
            response = original(role, actor, task, context, history)
            if role == 'director' and task['phase'] == 'action_review':
                response['output']['feedback'] = self.feedback('continue')
            return response
        self.service.run_agent = continuing
        task = self.command()
        with self.store.connect() as db:
            db.execute('UPDATE tasks SET workflow_step=7 WHERE id=?', (task['id'],))
        self.drain()
        self.assertEqual(self.task(task['id'])['state'], 'completed')
        self.assertEqual(self.count('tasks'), 1)
        self.assertEqual(self.messages(task['id'])[-1]['text'], self.store.feedback_text(self.feedback('continue')))

    def test_failed_attempt_commits_actual_consequence_then_returns_reason_and_options(self):
        self.budget()
        self.publish_news = False
        self.visibility = 'private'
        original = self.model
        public_feedback = {'disposition': 'blocked', 'reason': '柜台告知本期版面已满，这次未能订版。',
                           'nextSteps': ['可以改投另一家报纸，或选择下一期。'], 'basisEventIds': []}
        def run(role, actor, task, context, history):
            response = original(role, actor, task, context, history)
            if role == 'secretary':
                response['output']['proposal']['intent'] = {'goal': '刊登修伞广告', 'method': '到报馆公开柜台订版', 'targetIds': [actor], 'constraints': []}
            elif role == 'director' and task['phase'] == 'action_review':
                response['output'].update(feedback=public_feedback, resolution={'outcome': 'failure',
                    'summary': '人物甲到广告柜台订版，本期版面已满，未能刊登。', 'durationMinutes': 0,
                    'costs': [], 'basisEventIds': [], 'mutations': []})
            return response
        self.service.run_agent = run
        task = self.command('找个报纸发个广告')
        self.service.run_once(); self.service.run_once()
        self.assertEqual(len(self.messages(task['id'])), 1)
        self.service.run_once()
        self.assertEqual(self.count('events'), 1)
        self.assertEqual(self.task(task['id'])['state'], 'completed')
        self.assertEqual(self.messages(task['id'])[-1]['text'], self.store.feedback_text(public_feedback))
        self.assertEqual(self.count('tasks'), 1)

    def test_delegate_business_does_not_need_magic_find_verb_and_awakened_person_needs_real_meeting(self):
        task = self.command('刊登一条广告')
        with self.store.connect() as db:
            db.execute("DELETE FROM acquaintances WHERE actor_id IN ('tkc-a','tkc-npc')")
            db.execute("UPDATE actors SET active=0 WHERE id='tkc-npc'")
            revision = db.execute("SELECT revision FROM actors WHERE id='tkc-a'").fetchone()[0]
            proposal = {'summary': '人物甲与记者丙当面交谈，了解广告受理办法。', 'visibility': 'private',
                'participants': ['tkc-a', 'tkc-npc'], 'relatedActorIds': [],
                'expectedRevision': self.store.world_revision(db), 'requiresAdmin': False,
                'mutations': [{'type': 'npc_awaken', 'characterId': 'tkc-npc', 'source': {'kind': 'player_request', 'id': task['id']},
                               'reason': '前往报馆公开柜台洽谈刊登广告。'},
                              {'type': 'location', 'actorId': 'tkc-a', 'locationId': 'tk-002', 'expectedRevision': revision}]}
            db.execute("UPDATE tasks SET state='running',phase='execute',lease='meeting',proposal=? WHERE id=?", (packed(proposal), task['id']))
        self.store.execute(task['id'], 'meeting')
        with self.store.connect() as db:
            self.assertTrue(self.store.knows_actor(db, 'tkc-a', 'tkc-npc'))
            self.assertFalse(self.store.knows_actor(db, 'tkc-b', 'tkc-npc'))

    def test_unreachable_contact_rolls_back_tentative_awakening_and_continuation(self):
        task = self.command('刊登一条广告')
        with self.store.connect() as db:
            db.execute("DELETE FROM acquaintances WHERE actor_id IN ('tkc-a','tkc-npc')")
            db.execute("UPDATE actors SET active=0 WHERE id='tkc-npc'")
            proposal = {'summary': '人物甲与记者丙当面交谈。', 'visibility': 'private',
                'participants': ['tkc-a', 'tkc-npc'], 'relatedActorIds': [],
                'expectedRevision': self.store.world_revision(db), 'requiresAdmin': False,
                'mutations': [{'type': 'npc_awaken', 'characterId': 'tkc-npc', 'source': {'kind': 'player_request', 'id': task['id']},
                               'reason': '广告受理需要普通报馆人员。'}]}
            db.execute("UPDATE tasks SET state='running',phase='execute',lease='unreachable',proposal=?,review_feedback=? WHERE id=?",
                       (packed(proposal), packed(self.feedback('continue')), task['id']))
        with self.assertRaises(NeedsDecision): self.store.execute(task['id'], 'unreachable')
        self.assertEqual(self.count('events'), 0)
        self.assertEqual(self.count('tasks'), 1)
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT active FROM actors WHERE id='tkc-npc'").fetchone()[0], 0)


if __name__ == '__main__':
    unittest.main()
