"""Public goals survive conversation turns and deliver committed publications."""
import copy
import json
import unittest
from types import SimpleNamespace

import test_game as fixture
from game import AccountError, GameStore, NeedsDecision, packed


class PlayerTaskTests(unittest.TestCase):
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

    def goals(self):
        return self.store.tasks(self.a)

    def issue(self, text, output_kind='chat', item=None, mutations=None):
        self.output_kind = output_kind
        self.mutations = mutations or []
        original = self.model

        def run(role, actor, task, context, history):
            response = original(role, actor, task, context, history)
            if role == 'secretary' and task.get('playerTaskVersion') == 1:
                response['output']['workItem'] = copy.deepcopy(item)
            return response

        self.service.run_agent = run
        task = self.command(text, 'player-goal-' + str(self.count('tasks')))
        self.drain(30)
        return self.task(task['id'])

    def publication(self):
        return {'type': 'publication', 'actorId': 'tkc-a', 'kind': 'advertisement',
                'outlet': '徵羽日报广告版', 'title': '', 'body': '甲家修伞铺，承接伞面修补与伞骨更换。'}

    def test_private_commission_publishes_the_actual_result_once_and_keeps_preparations_private(self):
        self.budget()
        self.entity_publication_model()
        original = self.service.run_agent

        def run(role, actor, task, context, history):
            response = original(role, actor, task, context, history)
            if role == 'secretary':
                response['output']['proposal'].update(visibility='private', mutations=[], summary='PRIVATE_PREPARATION: 私下委托报馆刊登修伞广告。')
            if role == 'director' and task['phase'] == 'action_review':
                self.assertEqual(task['proposal']['visibility'], 'private')
            if role == 'news':
                self.assertEqual(context['event']['visibility'], 'public')
                self.assertNotIn('PRIVATE_PREPARATION', json.dumps(context['event'], ensure_ascii=False))
            return response

        self.service.run_agent = run
        task = self.command('找一个报社老板，让他刊登一下我们书店的广告。')
        self.drain(35)
        settled = self.task(task['id'])
        self.assertEqual((settled['state'], settled['repair_count']), ('completed', 0), settled['error'])
        self.assertEqual((self.count('events'), self.count('news'), len(self.goals())), (1, 1, 1))
        self.assertEqual(json.loads(settled['proposal'])['visibility'], 'private')
        with self.store.connect() as db:
            event = db.execute('SELECT * FROM events WHERE task_id=?', (task['id'],)).fetchone()
            self.assertEqual(event['visibility'], 'public')
            self.assertNotIn('PRIVATE_PREPARATION', event['summary'])
        for viewer in (self.a, self.b):
            news = self.store.news(viewer)
            self.assertEqual(len(news), 1)
            self.assertIn(self.publication()['body'], news[0]['body'])
            self.assertNotIn('PRIVATE_PREPARATION', news[0]['body'])

    def entity_publication_model(self, invalid_first=False, always_invalid=False):
        self.store.seed['factions'] = [{'id': 'org-publisher', 'name': '徵羽出版社'}]
        self.mutations = [self.publication()]
        original = self.model
        attempts = []
        def run(role, actor, task, context, history):
            response = original(role, actor, task, context, history)
            if role == 'secretary':
                attempts.append(task)
                proposal = response['output']['proposal']
                proposal['intent'] = {'goal': '刊登修伞广告', 'method': '经报馆公开营业渠道刊登一次',
                                      'targetIds': ['org-publisher', 'tk-002'], 'constraints': []}
                proposal['relatedActorIds'] = ['missing-person' if always_invalid or invalid_first and len(attempts) == 1 else 'org-publisher']
            elif role == 'director' and task['phase'] == 'action_review':
                self.assertEqual(task['proposal']['relatedActorIds'], [])
                self.assertIn('org-publisher', task['proposal']['intent']['targetIds'])
                response['output'].update(feedback=None, resolution={'outcome': 'success', 'summary': '修伞广告已刊登。',
                    'durationMinutes': 0, 'costs': [], 'basisEventIds': [], 'mutations': [self.publication()]})
            return response
        self.service.run_agent = run
        return attempts

    def test_public_institution_reference_keeps_its_target_and_does_not_create_a_person(self):
        self.budget()
        self.entity_publication_model()
        before = self.count('actors')
        task = self.command('找个报纸发个广告')
        self.drain(30)
        self.assertEqual(self.task(task['id'])['state'], 'completed')
        self.assertEqual((self.count('events'), self.count('news'), len(self.goals())), (1, 1, 1))
        self.assertEqual(self.count('actors'), before)
        self.assertIn(self.publication()['body'], self.store.news(self.a)[0]['body'])
        with self.store.connect() as db:
            raw = json.loads(db.execute("SELECT output FROM model_calls WHERE task_id=? AND phase='secretary'", (task['id'],)).fetchone()[0])
            self.assertEqual(raw['proposal']['relatedActorIds'], ['org-publisher'])
            self.assertIsNone(db.execute("SELECT 1 FROM actors WHERE id='org-publisher'").fetchone())

    def test_invalid_person_reference_returns_specific_repair_before_director_review(self):
        self.budget()
        attempts = self.entity_publication_model(invalid_first=True)
        task = self.command('找个报纸发个广告')
        self.drain(30)
        self.assertEqual(self.task(task['id'])['state'], 'completed')
        self.assertEqual(len(attempts), 2)
        self.assertIn('relatedActorIds: missing-person', attempts[1]['revisionInstructions'])
        self.assertEqual(len([call for call in self.calls if call[0] == 'director' and call[2]['phase'] == 'action_review']), 1)
        self.assertEqual((len(self.goals()), self.count('events'), self.count('news')), (1, 1, 1))

    def test_exhausted_person_reference_repair_explains_obstacle_and_alternatives(self):
        self.budget()
        attempts = self.entity_publication_model(always_invalid=True)
        task = self.command('找个报纸发个广告')
        self.drain(30)
        current = self.task(task['id'])
        self.assertEqual(current['state'], 'rejected')
        self.assertEqual(len(attempts), 2)
        feedback = json.loads(current['review_feedback'])
        self.assertIn('接洽途径', feedback['reason'])
        self.assertTrue(feedback['nextSteps'])
        public = self.store.task_public(current)
        self.assertNotIn('relatedActorIds', public['error'])
        self.assertNotIn('missing-person', public['error'])
        self.assertIn('公开营业渠道', public['error'])
        self.assertEqual((self.count('events'), self.count('news')), (0, 0))

    def test_entity_normalization_never_grants_participant_or_contact_personhood(self):
        self.store.seed['factions'] = [{'id': 'org-publisher', 'name': '徵羽出版社'}]
        proposal = {'summary': '向出版社询问。', 'visibility': 'private', 'participants': ['tkc-a', 'org-publisher'],
                    'relatedActorIds': [], 'expectedRevision': self.initial_world_revision, 'mutations': [], 'requiresAdmin': False,
                    'intent': {'goal': '询问刊登办法', 'method': '公开营业渠道', 'targetIds': ['org-publisher'], 'constraints': []}}
        with self.store.connect() as db:
            normalized = self.store.normalize_related_entities(db, proposal, 'tkc-a')
            self.assertEqual(normalized['participants'], proposal['participants'])
            with self.assertRaises(NeedsDecision):self.store.validate_proposal(normalized, 'tkc-a', db)
            self.assertFalse(self.store.knows_actor(db, 'tkc-a', 'org-publisher'))

    def test_casual_conversation_and_pending_model_jobs_do_not_count_as_goals(self):
        self.budget()
        queued = self.command('你好')
        self.assertIs(queued['playerTask'], False)
        self.assertEqual(self.goals(), [])
        self.output_kind = 'chat'
        self.drain()
        self.issue('今天心情怎么样？')
        self.issue('谢谢。')
        self.assertEqual(self.count('tasks'), 3)
        self.assertEqual(self.goals(), [])
        self.assertEqual(self.count('messages'), 6)

    def test_one_goal_spans_questions_details_execution_and_progress_queries(self):
        self.budget()
        self.publish_news = False
        first = self.issue('我想发个广告。', item={'id': None, 'title': '刊登修伞铺广告', 'needsInput': True})
        goal = self.goals()[0]
        identity = goal['id']
        self.assertEqual(goal['state'], 'awaiting_input')
        self.issue('你需要了解哪些业务？', item={'id': identity, 'title': goal['taskTitle'], 'needsInput': False})
        self.assertEqual(self.goals()[0]['state'], 'awaiting_input')
        self.issue('只介绍修伞，不要写优惠。', 'action', {'id': identity, 'title': goal['taskTitle'], 'needsInput': False})
        self.assertEqual(len(self.goals()), 1)
        self.assertEqual((self.goals()[0]['id'], self.goals()[0]['state']), (identity, 'completed'))
        self.issue('这件事进展如何？', item={'id': identity, 'title': '刊登修伞铺广告', 'needsInput': False})
        self.assertEqual((len(self.goals()), self.goals()[0]['state']), (1, 'completed'))
        self.assertEqual(self.goals()[0]['taskTitle'], '刊登修伞铺广告')
        self.issue('还有一件独立的事，查阅市场目录。', 'action', {'id': None, 'title': '查阅市场目录', 'needsInput': False})
        self.assertEqual(len(self.goals()), 2)
        self.assertEqual(self.count('tasks'), 5)
        self.assertEqual(self.count('events'), 2)
        with self.store.connect() as db:
            linked = db.execute('SELECT COUNT(*) FROM tasks WHERE player_task_id=?', (identity,)).fetchone()[0]
            original = self.store.workflow_context(db, self.task(first['id']))
        self.assertEqual(linked, 4)
        self.assertEqual(original['originalGoal'], '我想发个广告。')
        self.assertEqual(self.store.tasks(self.b), [])

    def test_internal_continuations_keep_one_goal_even_when_older_news_finishes_last(self):
        self.budget()
        original = self.model
        def run(role, actor, task, context, history):
            response = original(role, actor, task, context, history)
            if role == 'director' and task['phase'] == 'action_review':
                response['output']['feedback'] = None if context['workflow']['step'] else {
                    'disposition': 'continue', 'reason': '报馆已接洽，接着办理刊登。',
                    'nextSteps': ['按原委托继续刊登。'], 'basisEventIds': []}
            return response
        self.service.run_agent = run
        task = self.command('找个报纸发个广告')
        self.drain(40)
        goals = self.goals()
        self.assertEqual((len(goals), goals[0]['state']), (1, 'completed'))
        with self.store.connect() as db:
            children = db.execute('SELECT * FROM tasks WHERE workflow_root_id=?', (task['id'],)).fetchall()
        self.assertEqual(len(children), 1)
        self.assertEqual(children[0]['player_task_id'], self.task(task['id'])['player_task_id'])
        self.assertEqual(self.count('events'), 2)

    def test_foreign_goal_cannot_be_attached_by_another_player_or_character(self):
        self.budget()
        goal = self.issue('刊登广告', 'action', {'id': None, 'title': '刊登广告', 'needsInput': False})
        target = goal['player_task_id']
        other = self.store.command(self.b, {'text': '补充广告内容', 'requestId': 'goal-other-owner'})['task']
        with self.store.connect() as db, self.assertRaises(AccountError):
            self.store.assign_player_task(db, self.task(other['id']), {'id': target, 'title': '冒用任务', 'needsInput': False})
        self.assertIsNone(self.task(other['id'])['player_task_id'])
        self.assertEqual(self.store.tasks(self.b), [])

    def test_updated_proposal_supersedes_an_old_uncommitted_approval_in_one_goal(self):
        self.budget()
        self.publish_news = False
        first = self.issue('先拟一项待我批准的投放方案。', 'plan', {'id': None, 'title': '刊登广告', 'needsInput': False})
        self.assertEqual(first['state'], 'awaiting_player')
        identity = self.goals()[0]['id']
        latest = self.issue('按刚才补充后的方案办理。', 'action', {'id': identity, 'title': '刊登广告', 'needsInput': False})
        self.assertEqual((self.task(first['id'])['state'], latest['state']), ('rejected', 'completed'))
        self.assertEqual((len(self.goals()), self.goals()[0]['state'], self.count('events')), (1, 'completed', 1))

    def test_advertisement_is_dispatched_written_reviewed_and_delivered_once(self):
        self.budget()
        self.mutations = [self.publication()]
        task = self.command('找个报纸发个广告')
        self.drain(25)
        self.assertEqual(self.task(task['id'])['state'], 'completed')
        self.assertEqual((self.count('events'), self.count('news')), (1, 1))
        self.assertEqual([call[0] for call in self.calls if call[0] in ('secretary', 'news')], ['secretary'])
        self.assertFalse(any(call[2]['phase'] == 'news_review' for call in self.calls))
        self.assertIn(self.publication()['body'], self.store.news(self.b)[0]['body'])
        with self.store.connect() as db:
            event = db.execute('SELECT * FROM events').fetchone()
            self.assertEqual(self.store.event_public(event)['confirmedEffects'][0], self.publication())
        self.assertEqual((len(self.goals()), self.goals()[0]['state']), (1, 'completed'))

    def test_published_ad_cannot_be_silently_excluded_from_news(self):
        self.budget()
        self.mutations = [self.publication()]
        original = self.model
        rejected_once = []
        def run(role, actor, task, context, history):
            response = original(role, actor, task, context, history)
            if role == 'director' and task['phase'] == 'action_review' and not rejected_once:
                rejected_once.append(task['id'])
                response['output']['publishNews'] = False
            return response
        self.service.run_agent = run
        task = self.command('刊登广告')
        self.drain(30)
        self.assertEqual(self.task(task['id'])['repair_count'], 0)
        self.assertEqual((self.count('events'), self.count('news')), (1, 1))

    def test_published_ad_cancel_preserves_copy_and_does_not_repeat_action(self):
        self.budget()
        self.mutations = [self.publication()]
        original = self.model
        reviews = []
        def run(role, actor, task, context, history):
            response = original(role, actor, task, context, history)
            if role == 'director' and task['phase'] == 'news_review':
                reviews.append(task['id'])
                if len(reviews) == 1:
                    response['output'].update(approved=False, newsDisposition='cancel', reason='只是一条广告。')
            return response
        self.service.run_agent = run
        task = self.command('刊登广告')
        self.drain(30)
        self.assertEqual((self.count('events'), self.count('news')), (1, 1))
        self.assertIn(self.publication()['body'], self.store.news(self.a)[0]['body'])
        self.assertEqual(len([call for call in self.calls if call[2]['phase'] == 'action_review']), 1)

    def test_unavailable_news_writer_does_not_delay_committed_advertising_copy(self):
        self.budget()
        self.mutations = [self.publication()]
        original = self.model
        def run(role, actor, task, context, history):
            if role == 'news':
                raise RuntimeError('writer unavailable')
            return original(role, actor, task, context, history)
        self.service.run_agent = run
        task = self.command('刊登广告')
        self.drain()
        self.assertEqual(self.task(task['id'])['state'], 'completed')
        self.assertEqual(self.count('news'), 1)
        self.assertIn(self.publication()['body'], self.store.news(self.b)[0]['body'])
        self.assertEqual(self.goals()[0]['state'], 'completed')

    def test_private_draft_is_not_publication_and_cannot_leak_as_public_ad(self):
        self.budget()
        self.visibility = 'private'
        self.mutations = [self.publication()]
        task = self.command('先私下拟稿')
        self.drain()
        self.assertEqual(self.task(task['id'])['state'], 'failed')
        self.assertEqual((self.count('events'), self.count('news')), (0, 0))
        proposal = {'summary': '公开广告', 'visibility': 'public', 'participants': ['tkc-a'], 'relatedActorIds': [],
                    'expectedRevision': 0, 'mutations': [dict(self.publication(), actorId='tkc-b')], 'requiresAdmin': False}
        with self.assertRaises(AccountError): self.store.validate_proposal(proposal, 'tkc-a')

    def test_acceptance_with_an_outstanding_plan_remains_one_unfinished_task(self):
        self.budget()
        self.publish_news = False
        task = self.issue('等待报馆刊登后核对。', 'action', {'id': None, 'title': '刊登修伞广告', 'needsInput': False},
                          [{'type': 'plan', 'actorId': 'tkc-a', 'text': '刊登后核对样报', 'trigger': 'event', 'expectedRevision': 0}])
        # The fixture actor starts at revision zero. No publication has happened.
        self.assertEqual(task['state'], 'completed')
        self.assertEqual((len(self.goals()), self.goals()[0]['state']), (1, 'waiting'))
        with self.store.connect() as db:
            plan = db.execute('SELECT * FROM plans').fetchone()
            check = self.store._new_task(db, 'tkc-a', '核对排期', 'plan_check', self.a['id'], 'plan:' + plan['id'] + ':fixture')
            self.store.link_followup_player_task(db, check, 'plan', plan['id'])
        self.output_kind = 'chat'
        self.service.run_agent = self.model
        self.drain()
        self.assertEqual(self.task(check['id'])['player_task_id'], task['player_task_id'])
        self.assertEqual((len(self.goals()), self.goals()[0]['state']), (1, 'waiting'))

    def test_end_game_clears_goals_and_archives_their_actual_identity(self):
        self.budget()
        self.issue('拟广告，先问宣传什么。', item={'id': None, 'title': '刊登广告', 'needsInput': True})
        identity = self.goals()[0]['id']
        self.store.end_game(self.owner, {'requestId': 'player-goals-end'})
        self.assertEqual(self.count('player_tasks'), 0)
        with self.store.connect() as db:
            archived = json.loads(db.execute('SELECT payload FROM game_sessions').fetchone()[0])
        self.assertEqual(archived['source']['game']['player_tasks'][0]['id'], identity)
        self.assertEqual(self.goals(), [])

    def test_administrator_task_count_uses_goals_and_keeps_all_model_runs(self):
        from admin import AdminStore
        self.budget()
        self.issue('我想刊登广告，先商量。', item={'id': None, 'title': '刊登广告', 'needsInput': True})
        identity = self.goals()[0]['id']
        self.issue('先看看草稿。', item={'id': identity, 'title': '刊登广告', 'needsInput': True})
        admin = AdminStore(self.store, SimpleNamespace(read=lambda: {'revision': 0}))
        stats = admin.bootstrap(self.owner)['stats']
        self.assertEqual((stats['tasks'], stats['runs']), (1, 2))
        self.assertEqual(len(admin.runs(self.owner)['runs']), 2)

    def test_restart_migrates_only_proved_legacy_actions_and_continuations(self):
        with self.store.connect() as db:
            root = self.store._new_task(db, 'tkc-a', '请核对 actorId 和 task-old', user_id=self.a['id'])
            db.execute("UPDATE tasks SET state='completed',phase='done',request_draft=? WHERE id=?", (packed({'summary': '查阅旧账'}), root['id']))
            child = self.store._new_task(db, 'tkc-a', '继续原事', user_id=self.a['id'])
            db.execute("UPDATE tasks SET state='completed',phase='done',workflow_root_id=? WHERE id=?", (root['id'], child['id']))
            self.store._new_task(db, 'tkc-a', '普通问候', user_id=self.a['id'])
        self.store = GameStore(self.accounts, self.characters, self.path, seed_path=self.path.parent / 'none.json')
        goals = self.goals()
        self.assertEqual(len(goals), 1)
        self.assertEqual(self.task(root['id'])['player_task_id'], self.task(child['id'])['player_task_id'])
        self.assertEqual(self.count('tasks'), 3)

    def test_large_task_history_keeps_current_context_small_and_full_records_queryable(self):
        with self.store.connect() as db:
            identities = []
            for index in range(40):
                job = self.store._new_task(db, 'tkc-a', '查阅第' + str(index) + '项旧账', user_id=self.a['id'])
                self.store.assign_player_task(db, job, {'id': None, 'title': job['text'], 'needsInput': False})
                db.execute("UPDATE tasks SET state='completed',phase='done',message=? WHERE id=?", ('已有答复。' * 1000, job['id']))
                identities.append(job['id'])
            current = db.execute('SELECT * FROM tasks WHERE id=?', (identities[0],)).fetchone()
            working = self.store.player_task_context(db, current)
            archive = self.store.player_task_context(db, current, limit=None)
        self.assertEqual(len(working), 30)
        self.assertEqual(working[0]['id'], current['player_task_id'])
        self.assertTrue(all(len(item['message']) <= 240 and item['messageTruncated'] for item in working))
        self.assertEqual(len(archive), 40)
        self.assertTrue(all(len(item['message']) == 5000 for item in archive))

    def test_task_discussion_preserves_instructions_and_excludes_other_accounts(self):
        self.budget()
        job = self.issue('只写修伞，不提优惠，先别发布。', item={'id': None, 'title': '刊登广告', 'needsInput': True})
        other = self.store.command(self.b, {'text': '乙自己的私人业务限制', 'requestId': 'other-private-goal'})['task']
        with self.store.connect() as db:
            self.store.assign_player_task(db, self.task(other['id']), {'id': None, 'title': '乙的另一件事', 'needsInput': True})
            archive = self.store.build_role_archive(db, job, 'secretary')
            director = self.store.build_role_archive(db, job, 'director')
        for source in (archive, director):
            discussion = source['playerTaskDiscussion']
            self.assertIn('只写修伞，不提优惠，先别发布。', packed(discussion))
            self.assertNotIn('乙自己的私人业务限制', packed(discussion))
            self.assertEqual(discussion[0]['source'], 'player_instruction')
            self.assertEqual(discussion[0]['playerTaskId'], job['player_task_id'])

    def test_live_acceptance_uses_a_command_receipt_when_chat_has_no_task_card(self):
        from game_acceptance import acceptance_command_result
        self.budget()
        job = self.issue('你好，确认收到即可。')
        self.assertEqual(self.goals(), [])
        receipt = acceptance_command_result(self.store, self.a, job['id'])
        self.assertEqual((receipt['id'], receipt['state']), (job['id'], 'completed'))
        with self.assertRaises(AssertionError): acceptance_command_result(self.store, self.b, job['id'])

    def test_completed_copywriting_is_one_real_task_without_a_world_publication(self):
        self.budget()
        job = self.issue('拟一则广告文案给我，不去投放。', item={'id': None, 'title': '拟写修伞广告', 'needsInput': False})
        self.assertEqual(job['state'], 'completed')
        self.assertEqual((len(self.goals()), self.goals()[0]['state']), (1, 'completed'))
        self.assertEqual((self.count('events'), self.count('news')), (0, 0))

    def test_live_acceptance_keeps_execution_identity_distinct_from_goal_identity(self):
        from game_acceptance import acceptance_command_result
        self.budget()
        job = self.issue('刊登广告', 'action', {'id': None, 'title': '刊登广告', 'needsInput': False})
        receipt = acceptance_command_result(self.store, self.a, job['id'])
        self.assertEqual(receipt['id'], job['id'])
        self.assertNotEqual(self.goals()[0]['id'], job['id'])
        self.assertEqual(len(self.goals()), 1)


if __name__ == '__main__':
    unittest.main()
