#!/usr/bin/env python3
"""Install verified portrait dependencies only inside the owned map directory."""

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.request
import zipfile


ROOT = Path('/opt/tiankang-map')


def digest(path):
    result = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1048576), b''):
            result.update(block)
    return result.hexdigest()


def directory(path):
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        raise RuntimeError('Unsafe portrait dependency directory')
    path.mkdir(mode=0o755, parents=True, exist_ok=True)
    path.chmod(0o755)
    return path


def download(target, urls, checksum):
    if target.is_symlink():
        raise RuntimeError('Symlinked portrait dependency download')
    if target.is_file():
        if digest(target) != checksum:
            raise RuntimeError('Cached portrait dependency checksum mismatch')
        return
    for url in urls:
        temporary = None
        try:
            if not url.startswith('https://'):
                raise RuntimeError('Portrait dependency requires HTTPS')
            fd, temporary = tempfile.mkstemp(prefix='.portrait-download-', dir=str(target.parent))
            size = 0
            with os.fdopen(fd, 'wb') as stream, urllib.request.urlopen(url, timeout=60) as response:
                for block in iter(lambda: response.read(1048576), b''):
                    size += len(block)
                    if size > 120 * 1024 * 1024:
                        raise RuntimeError('Portrait dependency download exceeded its limit')
                    stream.write(block)
                stream.flush()
                os.fsync(stream.fileno())
            if digest(Path(temporary)) != checksum:
                raise RuntimeError('Downloaded portrait dependency checksum mismatch')
            os.replace(temporary, str(target))
            target.chmod(0o644)
            return
        except (OSError, RuntimeError):
            if url == urls[-1]:
                raise RuntimeError('Unable to install the verified portrait dependency') from None
        finally:
            if temporary and os.path.exists(temporary):
                os.unlink(temporary)


def wheel_members(wheel):
    """Reject zip traversal, links and executable install hooks before extraction."""
    seen = set()
    for member in wheel.infolist():
        name = PurePosixPath(member.filename)
        if (name.is_absolute() or '..' in name.parts or '\\' in member.filename
                or str(name) != member.filename.rstrip('/') or not name.parts
                or member.filename in seen or stat.S_ISLNK(member.external_attr >> 16)):
            raise RuntimeError('Unsafe portrait wheel path')
        seen.add(member.filename)
        top = name.parts[0]
        if top != 'PIL' and top not in ('pillow.libs', 'Pillow.libs') and not re.fullmatch(r'(?i)pillow-[0-9.]+\.dist-info', top):
            raise RuntimeError('Unexpected portrait wheel member')
        if not member.is_dir():
            yield member


def verify_wheel_tree(target, archive):
    with zipfile.ZipFile(str(archive)) as wheel:
        members = list(wheel_members(wheel))
        expected = {member.filename for member in members}
        if target.is_symlink() or any(path.is_symlink() for path in target.rglob('*')):
            raise RuntimeError('Symlinked installed portrait wheel')
        actual = {path.relative_to(target).as_posix() for path in target.rglob('*') if path.is_file()}
        if actual != expected:
            raise RuntimeError('Portrait wheel installed file list mismatch')
        for member in members:
            path = target / member.filename
            if path.stat().st_size != member.file_size or digest(path) != hashlib.sha256(wheel.read(member)).hexdigest():
                raise RuntimeError('Portrait wheel installed content mismatch')


def install_wheel(target, archive):
    if target.is_symlink():
        raise RuntimeError('Symlinked portrait Python dependency')
    if not target.exists():
        stage = Path(tempfile.mkdtemp(prefix='.portrait-python-', dir=str(target.parent)))
        try:
            with zipfile.ZipFile(str(archive)) as wheel:
                members = list(wheel_members(wheel))
                for member in members:
                    path = stage / member.filename
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(wheel.read(member))
            for path in stage.rglob('*'):
                path.chmod(0o755 if path.is_dir() else 0o644)
            stage.chmod(0o755)
            verify_wheel_tree(stage, archive)
            stage.rename(target)
        finally:
            if stage.exists():
                shutil.rmtree(str(stage))
    verify_wheel_tree(target, archive)


def credential_mode(systemd_version):
    match = re.search(r'systemd\s+([0-9]+)', systemd_version)
    if not match:
        raise RuntimeError('Unable to identify the service manager credential mode')
    return 'loadcredential' if int(match.group(1)) >= 247 else 'environment'


def verify_private_credentials(private, mode):
    if private.is_symlink() or private.stat().st_uid != 0 or stat.S_IMODE(private.stat().st_mode) != 0o700:
        raise RuntimeError('Portrait configuration directory must remain private to root')
    names = ['ark-api-key', 'ark.env'] + (['ark-credentials.env'] if mode == 'environment' else [])
    for name in names:
        target = private / name
        if (target.is_symlink() or not target.is_file() or target.stat().st_uid != 0
                or stat.S_IMODE(target.stat().st_mode) != 0o600):
            raise RuntimeError('Portrait configuration files must remain private to root')
    if mode == 'environment':
        key = (private / 'ark-api-key').read_text(encoding='utf-8').strip()
        if ((private / 'ark-credentials.env').read_text(encoding='utf-8')
                != 'TIANKANG_ARK_API_KEY=' + key + '\n'):
            raise RuntimeError('Private portrait credential files disagree')


def main(browser_images=False):
    if (sys.platform != 'linux' or platform.machine() not in ('x86_64', 'amd64')
            or os.geteuid() != 0 or ROOT.is_symlink()
            or not (ROOT / '.managed-by-tiankang-map').is_file()
            or (ROOT / '.managed-by-tiankang-map').is_symlink()):
        raise SystemExit('Portrait runtime requires the owned Linux amd64 map directory')
    version = subprocess.check_output(['systemctl', '--version'], universal_newlines=True).splitlines()[0]
    mode = 'browser' if browser_images else credential_mode(version)
    if not browser_images: verify_private_credentials(ROOT / 'private', mode)
    settings = {} if browser_images else dict(line.split('=', 1) for line in (ROOT / 'private/ark.env').read_text(encoding='utf-8').splitlines())
    if not browser_images and (set(settings) != {'TIANKANG_ARK_MODEL', 'TIANKANG_ARK_BASE_URL'}
            or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{2,159}', settings['TIANKANG_ARK_MODEL'])
            or settings['TIANKANG_ARK_BASE_URL'] != 'https://ark.cn-beijing.volces.com/api/v3'):
        raise SystemExit('Portrait model configuration does not match its verified values')
    lock = json.loads(Path(__file__).with_name('portrait-runtime-lock.json').read_text(encoding='utf-8'))
    deps = directory(ROOT / 'deps')
    cache = directory(deps / 'portrait-downloads')
    cli_info = lock['arkcli']
    env = dict(os.environ)
    if not browser_images:
        cli_root = directory(deps / ('arkcli-' + cli_info['version']))
        binary = directory(cli_root / 'bin') / 'arkcli'
        download(binary, [cli_info['url'], cli_info['fallbackUrl']], cli_info['sha256'])
        binary.chmod(0o755)
        env.update(ARKCLI_NO_UPDATE_NOTIFIER='1', ARKCLI_CALLER_TYPE='ai_agent',
               ARKCLI_CALLER_NAME='tiankang-director', ARKCLI_SKILL_NAME='arkcli-gen')
        install_home = directory(cli_root / 'install-home')
        env.update(HOME=str(install_home), USERPROFILE=str(install_home), XDG_CONFIG_HOME=str(install_home / '.config'))
        actual = subprocess.check_output([str(binary), '--version'], env=env, universal_newlines=True, timeout=30).strip()
        if not re.search(r'\b' + re.escape(cli_info['version']) + r'\b', actual):
            raise SystemExit('Installed Ark CLI version mismatch')
    python_version = '%d.%d' % sys.version_info[:2]
    pillow = lock['pillow'].get(python_version)
    if not pillow:
        raise SystemExit('No verified portrait wheel for this Python interpreter')
    wheel = cache / pillow['filename']
    download(wheel, [pillow['url']], pillow['sha256'])
    python_root = directory(deps / 'portrait-python')
    target = python_root / ('py' + python_version + '-pillow-' + pillow['version'])
    install_wheel(target, wheel)
    check = ('import io; from PIL import Image; image=Image.new("RGB",(8,8),(22,44,66)).convert("L"); '
             'stream=io.BytesIO(); image.save(stream,format="PNG"); '
             'loaded=Image.open(io.BytesIO(stream.getvalue())); assert loaded.mode=="L" and loaded.size==(8,8)')
    subprocess.run([sys.executable, '-c', check], env=dict(env, PYTHONPATH=str(target), PYTHONDONTWRITEBYTECODE='1'),
                   check=True, timeout=30)
    envfile = deps / ('image-browser-runtime.env' if browser_images else 'portrait-runtime.env')
    if envfile.is_symlink():
        raise SystemExit('Symlinked portrait runtime environment')
    fd, temporary = tempfile.mkstemp(prefix='.portrait-runtime-', dir=str(deps))
    try:
        with os.fdopen(fd, 'w', newline='') as stream:
            stream.write(('PYTHONPATH='+str(target)+'\n') if browser_images else
                         'TIANKANG_ARKCLI_EXECUTABLE=' + str(binary) + '\nPYTHONPATH=' + str(target)
                         + '\nTIANKANG_ARK_CREDENTIAL_MODE=' + mode + '\n'
                         + ''.join(name + '=' + settings[name] + '\n' for name in sorted(settings)))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, str(envfile))
        envfile.chmod(0o644)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    print(('PASS: Chat browser images, Pillow '+pillow['version']) if browser_images else
          'PASS: isolated Ark CLI ' + cli_info['version'] + ', Pillow ' + pillow['version'] + ', credential mode ' + mode)


if __name__ == '__main__':
    main('--browser-images' in sys.argv)
