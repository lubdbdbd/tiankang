"""Exercise private provisioning and dependency verification without cloud calls."""

from io import BytesIO
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tarfile
from types import SimpleNamespace
import unittest
from unittest import mock
import zipfile

SITE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SITE / 'deploy'))
sys.path.insert(0, str(SITE))
import install_portrait_runtime as installer
import make_codedeploy_request as deploy
from game_portrait_acceptance import accept
from game_runner import DshRunner


class PortraitDeploymentTests(unittest.TestCase):
    def test_browser_image_runtime_needs_only_pillow_and_preserves_old_rollback_environment(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            (root/'.managed-by-tiankang-map').write_text('owned')
            (root/'deps').mkdir()
            previous=root/'deps/portrait-runtime.env';previous.write_text('old-image-runtime-preserved\n')
            def cached_wheel(target,urls,checksum):target.write_bytes(b'unit-test-wheel')
            def installed(target,archive):target.mkdir(parents=True,exist_ok=True)
            with mock.patch.object(installer,'ROOT',root), mock.patch.object(installer.sys,'platform','linux'), \
                 mock.patch.object(installer.platform,'machine',return_value='x86_64'), \
                 mock.patch.object(installer.os,'geteuid',return_value=0,create=True), \
                 mock.patch.object(installer,'verify_private_credentials',side_effect=AssertionError('old image credentials accessed')), \
                 mock.patch.object(installer,'download',side_effect=cached_wheel) as download, \
                 mock.patch.object(installer,'install_wheel',side_effect=installed), \
                 mock.patch.object(installer.subprocess,'check_output',return_value='systemd 247') as commands, \
                 mock.patch.object(installer.subprocess,'run'):
                installer.main(browser_images=True)
            self.assertEqual(commands.call_count,1)
            self.assertEqual(commands.call_args.args[0],['systemctl','--version'])
            self.assertEqual(download.call_count,1)
            self.assertIn('pillow',download.call_args.args[0].name.lower())
            value=(root/'deps/image-browser-runtime.env').read_text()
            self.assertTrue(value.startswith('PYTHONPATH='))
            self.assertNotIn('ARK',value)
            self.assertEqual(previous.read_text(),'old-image-runtime-preserved\n')

    def test_verified_archive_normalizes_shell_line_endings_after_checksum_validation(self):
        bash = Path('C:/Program Files/Git/bin/bash.exe') if os.name == 'nt' else Path('/bin/bash')
        for ending in (b'\r\n', b'\r', b'\n'):
            with self.subTest(ending=ending), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                template = ending.join((b'#!/bin/bash', b'set -euo pipefail', b'printf "checked-@@PORT@@"', b''))
                (root / 'codedeploy-start.template.sh').write_bytes(template)
                archive = root / 'verified.tar.gz'
                with tarfile.open(str(archive), 'w:gz') as bundle:
                    member = tarfile.TarInfo('runtime/deploy-template.sh')
                    member.size = len(template)
                    bundle.addfile(member, BytesIO(template))
                values = {'ARCHIVE_BASENAME': archive.name, 'ARCHIVE_SHA256': hashlib.sha256(archive.read_bytes()).hexdigest(), 'PORT': '8080'}
                with mock.patch.object(deploy, 'DEPLOY', root):
                    hook = deploy.archive_hook(values)
                program = hook.split('\n', 1)[1].rsplit('\nTIANKANG_VERIFIED_ARCHIVE_INSTALLER', 1)[0]
                program = program.replace("pathlib.Path('/root')", 'pathlib.Path(' + repr(str(root)) + ')')
                with mock.patch('subprocess.run') as runner:
                    exec(compile(program, '<verified archive>', 'exec'), {})
                script = runner.call_args.kwargs['input']
                self.assertNotIn(b'\r', script)
                executed = subprocess.run([str(bash)], input=script, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                self.assertEqual(executed.returncode, 0, executed.stderr.decode())
                self.assertEqual(executed.stdout, b'checked-8080')
                archive.write_bytes(archive.read_bytes() + b'tampered')
                with mock.patch('subprocess.run') as runner, self.assertRaisesRegex(SystemExit, 'checksum mismatch'):
                    exec(compile(program, '<tampered archive>', 'exec'), {})
                runner.assert_not_called()

    def test_provision_exact_bytes_private_backup_and_no_diagnostics_leak(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'model.env').write_text('DEEPSEEK_API_KEY=existing-model-key\n', encoding='utf-8')
            key = 'ark-' + 'example' * 8
            previous = 'ark-' + 'previous' * 8
            (root / 'ark-api-key').write_bytes((previous + '\n').encode())
            script = deploy.ark_provision({'apiKey': key, 'model': 'verified-image-model'})
            body = script.split('\n', 1)[1].rsplit('TIANKANG_PRIVATE_ARK_CONFIG', 1)[0]
            body = body.replace("pathlib.Path('/opt/tiankang-map/private')", 'pathlib.Path(' + repr(str(root)) + ')')
            process = subprocess.run([sys.executable, '-c', body], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(process.returncode, 0)
            self.assertEqual((root / 'ark-api-key').read_bytes(), (key + '\n').encode())
            self.assertEqual((root / 'ark-api-key.previous').read_bytes(), (previous + '\n').encode())
            self.assertEqual((root / 'ark-credentials.env').read_bytes(), ('TIANKANG_ARK_API_KEY=' + key + '\n').encode())
            self.assertEqual((root / 'ark.env').read_text().splitlines(), [
                'TIANKANG_ARK_MODEL=verified-image-model',
                'TIANKANG_ARK_BASE_URL=https://ark.cn-beijing.volces.com/api/v3'])
            self.assertEqual((root / 'model.env').read_text(), 'DEEPSEEK_API_KEY=existing-model-key\n')
            self.assertNotIn(key.encode(), process.stdout + process.stderr)
            self.assertNotIn(key, (root / 'ark.env').read_text())

    def test_credential_mode_selects_legacy_and_modern_service_managers(self):
        self.assertEqual(installer.credential_mode('systemd 239 (239-82.al8)'), 'environment')
        self.assertEqual(installer.credential_mode('systemd 246 (246.16)'), 'environment')
        self.assertEqual(installer.credential_mode('systemd 247 (247.3)'), 'loadcredential')
        self.assertEqual(installer.credential_mode('systemd 255 (255.7)'), 'loadcredential')
        with self.assertRaises(RuntimeError):
            installer.credential_mode('unknown')

    def test_actual_service_and_isolated_check_scripts_keep_credential_modes_separate(self):
        bash = Path('C:/Program Files/Git/bin/bash.exe') if os.name == 'nt' else Path('/bin/bash')
        template = (SITE / 'deploy/codedeploy-start.template.sh').read_text(encoding='utf-8')
        start = template.index('if [ "$PORTRAIT_CREDENTIAL_MODE" = loadcredential ]; then\ncat >>')
        unit = template[start:template.index('# Test only our configuration.', start)]
        start = template.index('if [ "$PORTRAIT_CREDENTIAL_MODE" != disabled ]')
        check = template[start:template.index("python3 - <<'PORTRAIT_EVIDENCE'", start)] + '\nfi\n'
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            for mode in ('environment', 'loadcredential', 'disabled'):
                with self.subTest(mode=mode):
                    unit_path, capture = base / (mode + '.service'), base / (mode + '.args')
                    script = ('set -euo pipefail\nPORTRAIT_CREDENTIAL_MODE=' + mode + '\n'
                              'ACCOUNT_UNIT="$UNIT_OUTPUT"\n'
                              'PORTRAIT_RUNTIME_ARGS=(--setenv=TIANKANG_ARK_MODEL=verified-image-model --setenv=PYTHONPATH=/opt/tiankang-map/deps/portrait-python)\n'
                              'systemd-run() { printf "%s\\n" "$@" > "$ARG_OUTPUT"; }\n'
                              'reuse_acceptance() { return 1; }\n' + unit + check)
                    process = subprocess.run([str(bash)], input=script.encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                        env=dict(os.environ, UNIT_OUTPUT=unit_path.as_posix(), ARG_OUTPUT=capture.as_posix()))
                    self.assertEqual(process.returncode, 0, process.stderr.decode())
                    body = unit_path.read_text() if unit_path.exists() else ''
                    args = capture.read_text().splitlines() if capture.exists() else []
                    if mode == 'environment':
                        self.assertIn('EnvironmentFile=/opt/tiankang-map/private/ark-credentials.env', body)
                        self.assertIn('EnvironmentFile=/opt/tiankang-map/private/ark-credentials.env', args)
                        self.assertNotIn('LoadCredential=', body)
                        self.assertFalse(any('LoadCredential=' in arg or 'TIANKANG_ARK_SECRET_FILE=' in arg for arg in args))
                    elif mode == 'loadcredential':
                        self.assertIn('LoadCredential=ark-api-key:/opt/tiankang-map/private/ark-api-key', body)
                        self.assertIn('LoadCredential=ark-api-key:/opt/tiankang-map/private/ark-api-key', args)
                        self.assertNotIn('ark-credentials.env', body)
                        self.assertFalse(any('ark-credentials.env' in arg for arg in args))
                    else:
                        self.assertEqual(body, '')
                        self.assertEqual(args, [])

    def test_deepseek_agent_process_never_inherits_ark_credentials(self):
        with tempfile.TemporaryDirectory() as temporary:
            runtime = Path(temporary)
            (runtime / 'cli.mjs').write_text('// test fixture', encoding='utf-8')
            runner = DshRunner(runtime_root=runtime, secret_file=runtime / 'missing.json', state_root=runtime / 'state')
            fake = SimpleNamespace(returncode=0, communicate=lambda *args, **kwargs: (
                json.dumps({'output': {}, 'usage': {'costCny': 0}, 'model': 'test'}).encode(), b''))
            with mock.patch.dict(os.environ, {'DEEPSEEK_API_KEY': 'fixture-deepseek-key',
                    'TIANKANG_ARK_API_KEY': 'fixture-private-ark-key', 'ARK_API_KEY': 'fixture-generic-ark-key',
                    'TIANKANG_ARK_SECRET_FILE': '/private/credential', 'TIANKANG_ARK_MODEL': 'image-model'}), \
                    mock.patch('game_runner.subprocess.Popen', return_value=fake) as process:
                runner('director', 'director', {}, {}, [])
                environment = process.call_args.kwargs['env']
                self.assertFalse(any(key.startswith('TIANKANG_ARK_') for key in environment))
                self.assertNotIn('ARK_API_KEY', environment)
                self.assertNotIn('fixture-private-ark-key', environment.values())
                self.assertNotIn('fixture-generic-ark-key', environment.values())
                self.assertEqual(environment['DEEPSEEK_API_KEY'], 'fixture-deepseek-key')

    def test_provision_rejects_model_or_base_url_injection(self):
        valid = {'apiKey': 'ark-' + 'example' * 8, 'model': 'verified-image-model'}
        for changes in ({'model': 'model\nINJECT=true'}, {'baseUrl': 'https://other.example/api/v3'}, {'apiKey': 'bad'}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                deploy.ark_provision(dict(valid, **changes))

    def test_wheel_cannot_escape_or_install_hooks(self):
        for name in ('../evil.py', '/evil.py', 'PIL/../../evil.py', 'evil.pth'):
            stream = BytesIO()
            with zipfile.ZipFile(stream, 'w') as wheel:
                wheel.writestr(name, b'unsafe')
            with zipfile.ZipFile(BytesIO(stream.getvalue())) as wheel, self.assertRaises(RuntimeError):
                list(installer.wheel_members(wheel))
        info = zipfile.ZipInfo('PIL/evil.py')
        info.filename = 'PIL\\evil.py'
        with self.assertRaises(RuntimeError):
            list(installer.wheel_members(SimpleNamespace(infolist=lambda: [info])))

    def test_existing_wheel_tree_detects_missing_extra_or_changed_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = root / 'fixture.whl'
            with zipfile.ZipFile(archive, 'w') as wheel:
                wheel.writestr('PIL/__init__.py', b'fixture=True\n')
            target = root / 'installed'
            installer.install_wheel(target, archive)
            installer.verify_wheel_tree(target, archive)
            (target / 'PIL' / '__init__.py').write_bytes(b'changed=True\n')
            with self.assertRaises(RuntimeError):
                installer.verify_wheel_tree(target, archive)
            (target / 'PIL' / '__init__.py').write_bytes(b'fixture=True\n')
            (target / 'extra.py').write_bytes(b'extra=True\n')
            with self.assertRaises(RuntimeError):
                installer.verify_wheel_tree(target, archive)

    def test_disposable_acceptance_authorizes_reuses_and_keeps_game_idle(self):
        from PIL import Image
        class Generator:
            cost = 600000
            model = 'isolated-test-fixture'
            calls = 0
            def __call__(self, job, actor):
                self.calls += 1
                stream = BytesIO()
                Image.new('RGB', (300, 400), (90, 110, 130)).save(stream, format='PNG')
                return stream.getvalue()
        generator = Generator()
        with tempfile.TemporaryDirectory() as temporary:
            result = accept(SITE / 'dist', Path(temporary), generator)
            repeated = accept(SITE / 'dist', Path(temporary), generator)
            self.assertTrue(result['passed'])
            self.assertEqual(result['sha256'], repeated['sha256'])
            self.assertEqual(generator.calls, 1)
            self.assertEqual([result['anonymousStatus'], result['unrelatedUserStatus'], result['authorizedStatus']], [401, 404, 200])
            self.assertFalse(result['gameStarted'])
            self.assertEqual(result['worldAdvanceCalls'], 0)


if __name__ == '__main__':
    unittest.main()
