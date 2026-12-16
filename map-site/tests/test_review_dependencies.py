"""Concurrency regressions for the director's immutable actor read snapshot."""
import copy
import json
import unittest

import test_game as fixture
from game import ReviewAgain


class ReviewDependencyTests(unittest.TestCase):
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

    def review_while_target_changes(self, reference, target='tkc-b', awaken=False):
        self.budget()
        self.publish_news = False
        self.visibility = 'private'
        original = self.model
        def concurrent_model(role, actor, request, context, history):
            result = original(role, actor, request, context, history)
            output = result['output']
            if role == 'secretary':
                proposal = output['proposal']
                if reference == 'related':
                    proposal['relatedActorIds'] = [target]
                elif reference == 'intent':
                    proposal['intent'] = {'goal': '核对对方的当前状态', 'method': '查阅已有资料',
                                          'targetIds': [target, 'tk-002'], 'constraints': []}
                elif reference == 'awaken':
                    proposal['mutations'] = [{'type': 'npc_awaken', 'characterId': target,
                        'source': {'kind': 'player_request', 'id': request['id']}, 'reason': '查阅资料需要接触记者'}]
            elif role == 'director' and request['phase'] == 'action_review':
                if awaken:
                    self.assertNotIn(target, context['readArchive']['preflight']['actorRevisions'])
                    self.assertNotIn(target, {row['id'] for row in context['characters']})
                    self.assertIn(target, {row['id'] for row in context['npcCandidates']})
                if reference == 'intent':
                    output['resolution'] = {'outcome': 'success', 'summary': '已核对当前资料。',
                        'durationMinutes': 0, 'costs': [], 'basisEventIds': [], 'mutations': []}
                with self.store.connect() as db:
                    if awaken:
                        self.store._awaken_person(db, target, {'kind': 'fixture', 'id': 'concurrent-awakening'}, '另一路已唤起')
                    else:
                        db.execute('UPDATE actors SET status=?,revision=revision+1 WHERE id=?', ('审批期间已发生变化', target))
                    db.execute("UPDATE metadata SET value=CAST(value AS INTEGER)+1 WHERE key='world_revision'")
            return result
        self.service.run_agent = concurrent_model
        task = self.command('核对相关人物资料', 'dependency-' + reference + '-' + str(awaken))
        self.service.run_once()
        self.service.run_once()
        reviewed = self.task(task['id'])
        self.assertEqual((reviewed['state'], reviewed['phase']), ('queued', 'execute'))
        return task, json.loads(reviewed['dependencies'])

    def assert_review_again_before_any_event(self, task, dependencies):
        with self.store.connect() as db:
            with self.assertRaisesRegex(ReviewAgain, '相关人物状态已变化'):
                self.store.verify_dependencies(db, dependencies)
        self.service.run_once()
        current = self.task(task['id'])
        self.assertEqual((current['state'], current['phase'], current['review_retries']), ('queued', 'action_review', 1))
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM events WHERE task_id=?', (task['id'],)).fetchone()[0], 0)

    def test_related_actor_change_during_review_requires_new_review(self):
        task, dependencies = self.review_while_target_changes('related')
        self.assertEqual(dependencies['actors']['tkc-b'], 0)
        self.assert_review_again_before_any_event(task, dependencies)

    def test_intent_actor_change_requires_review_but_place_is_not_an_actor(self):
        task, dependencies = self.review_while_target_changes('intent')
        self.assertEqual(dependencies['actors']['tkc-b'], 0)
        self.assertNotIn('tk-002', dependencies['actors'])
        self.assert_review_again_before_any_event(task, dependencies)

    def test_unrelated_actor_change_does_not_repeat_the_director_call(self):
        task, dependencies = self.review_while_target_changes('unrelated')
        self.assertEqual(set(dependencies['actors']), {'tkc-a'})
        self.service.run_once()
        current = self.task(task['id'])
        self.assertEqual((current['state'], current['review_retries']), ('completed', 0))
        self.assertEqual(len([call for call in self.calls if call[2]['phase'] == 'action_review']), 1)

    def test_awakening_reuse_detects_existing_target_change(self):
        task, dependencies = self.review_while_target_changes('awaken', target='tkc-npc')
        self.assertEqual(dependencies['actors']['tkc-npc'], 0)
        self.assert_review_again_before_any_event(task, dependencies)

    def test_candidate_awakening_detects_concurrent_instantiation(self):
        with self.store.connect() as db:
            db.execute("UPDATE actors SET active=0 WHERE id='tkc-npc'")
        task, dependencies = self.review_while_target_changes('awaken', target='tkc-npc', awaken=True)
        self.assertIn('tkc-npc', dependencies['actors'])
        self.assertIsNone(dependencies['actors']['tkc-npc'])
        self.assert_review_again_before_any_event(task, dependencies)

    def test_archive_revision_is_used_without_inventing_null_dependencies(self):
        task = self.command('读取导演快照', 'dependency-archive-snapshot')
        context, _ = self.store.context(self.task(task['id']), 'director')
        source = copy.deepcopy(dict(context))
        source['readArchive'] = copy.deepcopy(context.read_archive)
        source['characters'] = [row for row in source['characters'] if row['id'] != 'tkc-npc']
        source['readArchive']['characters'] = [row for row in source['readArchive']['characters'] if row['id'] != 'tkc-npc']
        proposal = {'participants': ['tkc-a'], 'relatedActorIds': ['tkc-npc', 'unexposed-person'],
                    'intent': {'targetIds': ['tk-002', 'unexposed-institution']}, 'mutations': []}
        dependencies = self.store.review_dependencies(source, proposal)
        self.assertEqual(dependencies['actors'], {'tkc-a': 0, 'tkc-npc': 0})
        with self.store.connect() as db:
            db.execute("UPDATE actors SET revision=1 WHERE id='tkc-npc'")
            with self.assertRaises(ReviewAgain):
                self.store.verify_dependencies(db, dependencies)

    def test_original_and_resolution_effects_both_retain_person_read_dependencies(self):
        task = self.command('读取导演快照', 'dependency-resolution-refs')
        context, _ = self.store.context(self.task(task['id']), 'director')
        proposal = {'participants': ['tkc-a'], 'relatedActorIds': [],
                    'mutations': [{'type': 'npc_awaken', 'characterId': 'tkc-npc'}]}
        resolution = {'mutations': [{'type': 'institution', 'actorId': 'tkc-a',
                                    'representativeActorIds': ['tkc-b'], 'participantActorIds': ['tkc-b']} ]}
        dependencies = self.store.review_dependencies(context, proposal, resolution)
        self.assertEqual(dependencies['actors'], {'tkc-a': 0, 'tkc-b': 0, 'tkc-npc': 0})


if __name__ == '__main__':
    unittest.main()
