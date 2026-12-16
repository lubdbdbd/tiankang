"""Release-scoped runtime resolution and the deployed Python 3.6 boundary."""
import ast
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

SITE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SITE))
import game
import game_runner


class RuntimePathTests(unittest.TestCase):
    def test_only_structured_contract_diagnostics_are_retained_for_private_repairs(self):
        prefix = 'Error: TIANKANG_INVALID_OUTPUT:'
        trace = {'events': [{'type': 'tool/result', 'data': {'message': {'content': [{'type': 'text',
            'text': prefix + json.dumps({'message': 'publication 字段无效', 'received': 'PRIVATE_PROVIDER_DETAILS'})}]}}}]}
        result = {'error': {'code': 'INVALID_OUTPUT', 'message': 'PRIVATE_PROVIDER_ERROR'}, 'trace': trace}
        self.assertEqual(game_runner.contract_validation_error(result), 'publication 字段无效')
        for code in ('AUTH_FAILED', 'MODEL_FAILURE', 'TIMEOUT'):
            self.assertIsNone(game_runner.contract_validation_error(dict(result, error={'code': code})))
        self.assertIsNone(game_runner.contract_validation_error({'error': {'code': 'INVALID_OUTPUT'}}))

    def test_mutation_catalogue_matches_personal_correspondence_authority(self):
        self.assertNotIn('message_send', game.role_mutation_types('secretary', {'kind': 'command', 'phase': 'secretary'}))
        self.assertEqual(game.role_mutation_types('secretary', {'kind': 'incoming', 'phase': 'secretary_receive'}), [])
        self.assertIn('project', game.role_mutation_types('secretary', {'kind': 'plan_check', 'phase': 'secretary'}))
        self.assertNotIn('message_send', game.role_mutation_types('npc', {'kind': 'direct_dialogue', 'phase': 'npc_direct'}))
        self.assertIn('message_send', game.role_mutation_types('npc', {'kind': 'reaction', 'phase': 'npc'}))
        self.assertIn('message_send', game.role_mutation_types('director', {'kind': 'reaction', 'phase': 'action_review'}))

    def test_release_directory_is_shared_by_runner_and_world_contract(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            release = root / 'releases' / 'r3-test-release'
            python_runtime = release / 'runtime'
            python_runtime.mkdir(parents=True)
            agent_parent = root / 'game-runtime'
            agent = agent_parent / release.name
            agent.mkdir(parents=True)
            (agent / 'cli.mjs').write_text('// isolated path fixture', encoding='utf-8')
            expected = {'version': 2, 'limits': {'maxMutations': 30}}
            (agent / 'world-contract.json').write_text(json.dumps(expected), encoding='utf-8')
            with mock.patch.dict(os.environ, {'TK_GAME_RUNTIME': str(agent_parent)}), \
                    mock.patch.object(game, '__file__', str(python_runtime / 'game.py')), \
                    mock.patch.object(game_runner, '__file__', str(python_runtime / 'game_runner.py')):
                runner = game_runner.DshRunner()
                self.assertEqual(runner.runtime, agent.resolve())
                self.assertEqual(game.world_contract(), expected)

    def test_direct_runtime_directory_does_not_enter_an_unrelated_release(self):
        with tempfile.TemporaryDirectory() as folder:
            agent = Path(folder)
            (agent / 'cli.mjs').write_text('// direct runtime', encoding='utf-8')
            self.assertEqual(game_runner.resolve_runtime_directory(agent, SITE), agent.resolve())

    def test_complex_director_output_keeps_the_same_total_fee_ceiling(self):
        with tempfile.TemporaryDirectory() as folder:
            runner = game_runner.DshRunner(secret_file=Path(folder) / 'absent.json', state_root=Path(folder) / 'state')
            for role, phase, tokens, version in [('secretary', 'secretary', 4096, 0), ('director', 'action_review', 8192, 0),
                                        ('director', 'director_planning', 8192, 0), ('director', 'news_review', 4096, 0),
                                        ('director', 'action_review', 16384, 1)]:
                with self.subTest(role=role, phase=phase):
                    process = mock.Mock(returncode=0)
                    process.communicate.return_value = (json.dumps({'output': {}, 'usage': {'costCny': 0}}).encode('utf-8'), b'')
                    with mock.patch.object(runner, 'available', return_value=True), \
                            mock.patch.object(game_runner.subprocess, 'Popen', return_value=process):
                        runner(role, 'actor', {'phase': phase, 'actionFeedbackVersion': version}, {'budget': {'maxCostCny': .5}}, [])
                    request = json.loads(process.communicate.call_args[0][0].decode('utf-8'))
                    self.assertEqual(request['config']['maxTokens'], tokens)
                    self.assertEqual(request['config']['maxCallCny'], .5)
                    self.assertEqual(process.communicate.call_args.kwargs['timeout'], 300 if version == 1 else 150)

    def test_new_runtime_modules_accept_python36_grammar_and_imports(self):
        for name in ('game.py', 'game_queries.py', 'game_progression.py', 'game_runner.py',
                     'game_acceptance.py', 'game_runtime_acceptance.py', 'game_workflow.py'):
            with self.subTest(module=name):
                source = (SITE / name).read_text(encoding='utf-8-sig')
                tree = ast.parse(source, filename=name, **({'feature_version': (3, 6)} if sys.version_info >= (3, 8) else {}))
                for node in ast.walk(tree):
                    if isinstance(node, ast.ImportFrom):
                        self.assertFalse(node.module == '__future__' and any(alias.name == 'annotations' for alias in node.names))
                        self.assertFalse(node.module == 'contextlib' and any(alias.name in ('nullcontext', 'asynccontextmanager') for alias in node.names))
                        self.assertNotIn(node.module, ('dataclasses', 'zoneinfo', 'tomllib'))


if __name__ == '__main__':
    unittest.main()
