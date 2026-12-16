#!/bin/bash
# Template only: make_codedeploy_request.py pins every release expectation.
# OOS application_start receives the generated script, outside the public tar.
set -euo pipefail
export LC_ALL=C
APP_ROOT=/opt/tiankang-map
RELEASE=@@RELEASE@@
ARCHIVE_BASENAME=@@ARCHIVE_BASENAME@@
ARCHIVE_SHA256=@@ARCHIVE_SHA256@@
MANIFEST_SHA256=@@MANIFEST_SHA256@@
EXPECTED_FILES=@@FILE_COUNT@@
EXPECTED_ORIGINALS=@@ORIGINAL_PHOTOS@@
EXPECTED_MEMBERS=@@ARCHIVE_ENTRIES@@
EXPECTED_REVISION=@@CATALOGUE_REVISION@@
EXPECTED_ENTRIES=@@CATALOGUE_ENTRIES@@
PORT=8080
MARKER='# Managed exclusively by tiankang-map deployment'
UNIT=/etc/systemd/system/tiankang-map.service
ACCOUNT_UNIT=/etc/systemd/system/tiankang-map-accounts.service
[ "$(id -u)" = 0 ] || { echo 'Run this deployment as root.' >&2; exit 1; }
for command_name in python3 nginx systemctl ss find sha256sum; do
  command -v "$command_name" >/dev/null || { echo "Missing prerequisite: $command_name" >&2; exit 1; }
done
NGINX_BIN=$(command -v nginx)
[[ "$NGINX_BIN" = /* && "$NGINX_BIN" != *[[:space:]]* ]] || exit 1
[ -f /etc/nginx/mime.types ] || { echo 'Missing nginx MIME table.' >&2; exit 1; }
EXISTING_UNIT=$(systemctl show --property=FragmentPath --value tiankang-map.service 2>/dev/null || true)
if [ -n "$EXISTING_UNIT" ] && [ "$EXISTING_UNIT" != "$UNIT" ]; then
  echo 'Refusing to shadow an existing service from another location.' >&2; exit 1
fi
if [ -e "$UNIT" ]; then
  [ ! -L "$UNIT" ] || { echo 'Refusing a symlinked service unit.' >&2; exit 1; }
  grep -Fxq "$MARKER" "$UNIT" || { echo 'Refusing to replace an unowned service unit.' >&2; exit 1; }
fi
if [ -e "$APP_ROOT" ] || [ -L "$APP_ROOT" ]; then
  [ ! -L "$APP_ROOT" ] && [ -f "$APP_ROOT/.managed-by-tiankang-map" ] && [ ! -L "$APP_ROOT/.managed-by-tiankang-map" ] || { echo 'Unowned application directory.' >&2; exit 1; }
fi
if [ -e "$ACCOUNT_UNIT" ]; then
  [ ! -L "$ACCOUNT_UNIT" ] && grep -Fxq "$MARKER" "$ACCOUNT_UNIT" || { echo 'Unowned account service.' >&2; exit 1; }
else
  [ -z "$(ss -H -ltn 'sport = :8790')" ] || { echo 'Account loopback port is occupied.' >&2; exit 1; }
fi
if ! systemctl is-active --quiet tiankang-map.service; then
  [ -z "$(ss -H -ltn 'sport = :8080')" ] || { echo 'Port 8080 is already in use; no other service will be stopped.' >&2; exit 1; }
fi

# OOS uses /root as WorkingDir. Only this exact downloaded path is accepted.
# Old releases and copies in other directories must never affect selection.
ARCHIVE="/root/$ARCHIVE_BASENAME"
[ -f "$ARCHIVE" ] && [ ! -L "$ARCHIVE" ] || { echo "Expected regular archive $ARCHIVE." >&2; exit 1; }
printf '%s  %s\n' "$ARCHIVE_SHA256" "$ARCHIVE" | sha256sum --check --status

# Retire only verified project releases before snapshots, extraction or model work.
export APP_ROOT RELEASE ARCHIVE ARCHIVE_SHA256
python3 - <<'STORAGE_POLICY'
import hashlib,json,os,pathlib,re,shutil
# STORAGE_POLICY_BEGIN
def maintain_storage(root, release, archive):
    def file_digest(path):
        value=hashlib.sha256()
        with path.open('rb') as stream:
            for block in iter(lambda:stream.read(1048576),b''): value.update(block)
        return value.hexdigest()
    if root.is_symlink() or not (root/'.managed-by-tiankang-map').is_file():
        raise ValueError('Unowned application storage')
    root=root.resolve(); releases=root/'releases'; runtimes=root/'game-runtime'; state=root/'deployment-state'
    for folder in (releases,runtimes,state):
        if folder.is_symlink(): raise ValueError('Symlinked storage directory')
    keep={release}; candidates=[]
    for marker in ('current','previous-release'):
        path=root/marker
        if path.exists():
            target=path.resolve() if marker=='current' else pathlib.Path(path.read_text(encoding='utf-8').strip()).resolve()
            if target.parent!=releases: raise ValueError('Rollback target outside owned releases')
            keep.add(target.name)
    pins=root/'retained-releases.json'
    if pins.exists():
        if pins.is_symlink(): raise ValueError('Symlinked retention list')
        values=json.loads(pins.read_text(encoding='utf-8'))
        if not isinstance(values,list) or any(not isinstance(v,str) or not re.fullmatch(r'r[0-9]+-[a-f0-9]{16}',v) for v in values):
            raise ValueError('Invalid retention list')
        keep.update(values)
    for folder in releases.iterdir() if releases.is_dir() else []:
        if folder.is_symlink() or not folder.is_dir() or not re.fullmatch(r'r[0-9]+-[a-f0-9]{16}',folder.name): continue
        manifest=folder/'manifest.json'
        try:
            if manifest.is_symlink() or json.loads(manifest.read_text(encoding='utf-8'))['release']!=folder.name: continue
        except (OSError,ValueError,KeyError): continue
        candidates.append(folder)
    candidates.sort(key=lambda p:p.stat().st_mtime,reverse=True)
    keep.update(p.name for p in candidates[:4])
    # Preserve the newest paid proof for each gate, including its source assets.
    for name in ('game-acceptance.json','runtime-acceptance.json','portrait-acceptance/portrait-acceptance.json'):
        for folder in candidates:
            proof=state/folder.name/name
            try:
                value=json.loads(proof.read_text(encoding='utf-8'))
                if not proof.is_symlink() and (value.get('ok') is True or value.get('passed') is True):
                    keep.add(folder.name); break
            except (OSError,ValueError): pass
    removed=[]; before=shutil.disk_usage(str(root)).free
    for folder in candidates:
        if folder.name in keep: continue
        runtime=runtimes/folder.name
        if runtime.exists() and (runtime.is_symlink() or not (runtime/'cli.mjs').is_file()): continue
        for path in (runtime,folder):
            if not path.exists(): continue
            if path.is_symlink() or path.resolve().parent not in (releases,runtimes): raise ValueError('Unsafe retirement target')
            shutil.rmtree(str(path)); removed.append(str(path))
        ownership=state/folder.name/'archive-owned.json'
        if ownership.is_file() and not ownership.is_symlink():
            row=json.loads(ownership.read_text(encoding='utf-8')); old=pathlib.Path('/root')/(folder.name+'.tar.gz')
            if old.is_file() and not old.is_symlink() and row.get('sha256')==file_digest(old):
                old.unlink(); removed.append(str(old))
    free=shutil.disk_usage(str(root)).free; required=archive.stat().st_size*4+1024**3
    result={'retained':sorted(keep),'removed':removed,'freeBefore':before,'freeBytes':free,'requiredBytes':required}
    state.mkdir(exist_ok=True)
    (state/'storage-retention.json').write_text(json.dumps(result,indent=2))
    if free<required: raise RuntimeError('Insufficient free space before deployment; no runtime switch or model work performed')
    owned=state/release
    if owned.is_symlink(): raise ValueError('Symlinked archive ownership record')
    owned.mkdir(exist_ok=True)
    (owned/'archive-owned.json').write_text(json.dumps({'sha256':file_digest(archive)}))
    return result
# STORAGE_POLICY_END
result=maintain_storage(pathlib.Path(os.environ['APP_ROOT']),os.environ['RELEASE'],pathlib.Path(os.environ['ARCHIVE']))
print('PASS: project storage preflight',json.dumps(result))
STORAGE_POLICY

for owned_directory in "$APP_ROOT/releases" "$APP_ROOT/nginx" "$APP_ROOT/deployment-state"; do
  [ ! -L "$owned_directory" ] || { echo 'Refusing a symlinked application subdirectory.' >&2; exit 1; }
done
mkdir -p "$APP_ROOT/releases" "$APP_ROOT/nginx"
touch "$APP_ROOT/.managed-by-tiankang-map"
# Preserve pre-update routing and units for rollback across the static/auth transition.
BACKUP="$APP_ROOT/deployment-state/$RELEASE"
[ ! -L "$BACKUP" ] || { echo 'Symlinked deployment backup.' >&2; exit 1; }
mkdir -p "$BACKUP"
for saved_file in "$APP_ROOT/nginx/nginx.conf" "$UNIT" "$ACCOUNT_UNIT"; do
  if [ -f "$saved_file" ] && [ ! -e "$BACKUP/$(basename "$saved_file").before" ]; then
    [ ! -L "$saved_file" ] && grep -Fxq "$MARKER" "$saved_file" || exit 1
    cp -- "$saved_file" "$BACKUP/$(basename "$saved_file").before"
  fi
done
if [ -L "$APP_ROOT/current" ] && [ ! -e "$BACKUP/current.before" ]; then
  readlink -f "$APP_ROOT/current" > "$BACKUP/current.before"
fi
# Provision private model integrations.
export APP_ROOT RELEASE ARCHIVE MANIFEST_SHA256 EXPECTED_FILES EXPECTED_ORIGINALS EXPECTED_MEMBERS EXPECTED_REVISION EXPECTED_ENTRIES
python3 - <<'PY'
import hashlib, json, os, pathlib, re, shutil, subprocess, sys, tarfile, tempfile, time, urllib.request
if sys.version_info < (3, 6):
    raise SystemExit('Python 3.6 or newer is required before switching this release')
print('Verified Python runtime:', sys.version.split()[0])
root, release, archive = pathlib.Path(os.environ['APP_ROOT']), os.environ['RELEASE'], pathlib.Path(os.environ['ARCHIVE'])
destination = root / 'releases' / release
for path in (root / 'releases', root / 'nginx', destination):
    if path.is_symlink():
        raise SystemExit('Refusing symlinked deployment directory: ' + str(path))
def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1048576), b''): h.update(block)
    return h.hexdigest()

def allowed_runtime(name):
    if name in {'runtime/npc_library.py','runtime/npc-library-seed.sqlite3','runtime/game_recruitment.py','runtime/game_image_browser.py','runtime/game_publicity.py','runtime/game_map.py','runtime/map_vectors.py','runtime/chat-image-fixture.png','runtime/chat-image-receipt.json'}:
        return True
    if name in {'runtime/' + p for p in ('auth.py','server.py','characters.py','game.py','game_content_policy.py','game_adjudication.py','game_people.py','game_contacts.py','game_queries.py','game_progression.py','game_archive.py','game_log.py','game_workflow.py','game_portraits.py','game_portrait_acceptance.py','game_runner.py','game_acceptance.py','game_runtime_acceptance.py','game-seed.json','deploy-template.sh','admin.py','world.py','map_pixels.py','install_portrait_runtime.py','portrait-runtime-lock.json','acceptance_cache.py')}:
        return True
    prefix = 'runtime/agent-runtime/'
    if not name.startswith(prefix): return False
    name = name[len(prefix):]
    return (name in {'cli.mjs','bridge.mjs','contracts.mjs','direct-dialogue.mjs','provider-json.mjs','content-policy.json','package.json','package-lock.json','pricing.json','world-contract.json','skills/npc/DIRECT-DIALOGUE.md'}
            or bool(re.fullmatch(r'plugins/[a-z0-9-]+\.mjs', name))
            or bool(re.fullmatch(r'skills/[a-z0-9-]+/SKILL\.md', name)))

def prepare_agents(path):
    source = path / 'runtime/agent-runtime'
    if not source.is_dir(): return
    node_root = root / 'deps/node-v24.22.0-linux-x64'
    deps = root / 'deps'
    if deps.is_symlink() or node_root.is_symlink(): raise SystemExit('Symlinked agent dependency root')
    deps.mkdir(exist_ok=True)
    deps.chmod(0o755)
    if not (node_root / 'bin/node').is_file():
        archive = deps / 'node-v24.22.0-linux-x64.tar.xz'
        if archive.is_symlink(): raise SystemExit('Symlinked Node archive')
        if not archive.is_file():
            partial = deps / ('.node-download-' + str(os.getpid()))
            if partial.is_symlink(): raise SystemExit('Symlinked Node download')
            try:
                with urllib.request.urlopen('https://nodejs.org/dist/v24.22.0/node-v24.22.0-linux-x64.tar.xz', timeout=60) as response, partial.open('wb') as stream:
                    shutil.copyfileobj(response, stream)
                if digest(partial) != 'cc2f601cee82d9a5a233302fe307abc600727035fd7d2c3a3571755989e95008':
                    raise SystemExit('Downloaded Node SHA-256 mismatch')
                os.replace(str(partial), str(archive))
            finally:
                if partial.exists(): partial.unlink()
        if digest(archive) != 'cc2f601cee82d9a5a233302fe307abc600727035fd7d2c3a3571755989e95008':
            raise SystemExit('Node runtime SHA-256 mismatch')
        with tarfile.open(str(archive), 'r:xz') as bundle:
            for m in bundle.getmembers():
                p = pathlib.PurePosixPath(m.name)
                if p.is_absolute() or '..' in p.parts or not p.parts or p.parts[0] != node_root.name:
                    raise SystemExit('Unsafe Node archive')
                if not (m.isfile() or m.isdir() or m.issym() or m.islnk()):
                    raise SystemExit('Unsupported Node archive member')
                if m.issym():
                    target = (deps / str(p.parent) / m.linkname).resolve()
                    if node_root.resolve() not in target.parents: raise SystemExit('Unsafe Node link')
            bundle.extractall(str(deps))
    parent = root / 'game-runtime'
    runtime = parent / release
    if parent.is_symlink() or runtime.is_symlink(): raise SystemExit('Symlinked game runtime')
    parent.mkdir(exist_ok=True)
    parent.chmod(0o755)
    runtime.mkdir(exist_ok=True)
    runtime.chmod(0o755)
    for p in source.rglob('*'):
        if p.is_file():
            dest = runtime / p.relative_to(source)
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.is_symlink(): raise SystemExit('Symlinked game module')
            shutil.copyfile(str(p), str(dest))
    node = str(node_root / 'bin/node')
    env = dict(os.environ, PATH=str(node_root / 'bin') + ':' + os.environ['PATH'],
               npm_config_cache=str(root / 'deps/npm-cache'), npm_config_audit='false', npm_config_fund='false')
    stamp = runtime / '.dependencies-lock'
    lock = digest(runtime / 'package-lock.json')
    if not stamp.is_file() or stamp.read_text().strip() != lock:
        subprocess.run([node, str(node_root / 'lib/node_modules/npm/bin/npm-cli.js'),
                        'ci','--omit=dev','--ignore-scripts','--no-audit','--no-fund'],
                        cwd=str(runtime), env=env, check=True, timeout=600)
        stamp.write_text(lock + '\n')
    subprocess.run([node, str(runtime / 'provider-json.mjs'), '--apply'], cwd=str(runtime), env=env, check=True, timeout=15)
    # The service uses DynamicUser; program files contain no credentials.
    for p in runtime.rglob('*'):
        if not p.is_symlink(): p.chmod(0o755 if p.is_dir() else 0o644)
    subprocess.run([node, str(runtime / 'cli.mjs'), '--check'], cwd=str(runtime), env=env, check=True, timeout=45)
    print('PASS: isolated Node and DeepSeek Harness plugin readiness')
def verify(path):
    if digest(path / 'manifest.json') != os.environ['MANIFEST_SHA256']:
        raise SystemExit('Release manifest SHA-256 mismatch')
    manifest = json.loads((path / 'manifest.json').read_text(encoding='utf-8'))
    if manifest['release'] != release: raise SystemExit('Unexpected release in manifest')
    files = manifest['files']
    expected = {item['path'] for item in files}
    if len(expected) != len(files): raise SystemExit('Duplicate manifest paths')
    for name in expected:
        parts = pathlib.PurePosixPath(name)
        if parts.is_absolute() or '..' in parts.parts or '\\' in name or str(parts) != name:
            raise SystemExit('Unsafe manifest path')
    if (path / 'public').is_symlink() or any(p.is_symlink() for p in (path / 'public').rglob('*')):
        raise SystemExit('Symlinked release asset')
    actual = {p.relative_to(path / 'public').as_posix() for p in (path / 'public').rglob('*') if p.is_file()}
    originals = [name for name in expected if name.startswith('photos/') and name.count('/') == 1]
    if (actual != expected or manifest['fileCount'] != int(os.environ['EXPECTED_FILES'])
            or len(files) != int(os.environ['EXPECTED_FILES'])
            or manifest['originalPhotos'] != int(os.environ['EXPECTED_ORIGINALS'])
            or len(originals) != int(os.environ['EXPECTED_ORIGINALS'])):
        raise SystemExit('Release file list mismatch')
    for item in files:
        p = path / 'public' / item['path']
        if p.is_symlink() or p.stat().st_size != item['bytes'] or digest(p) != item['sha256']:
            raise SystemExit('Release integrity failure: ' + item['path'])
    catalogue = json.loads((path / 'public/data/buildings.json').read_text(encoding='utf-8'))
    runtime = manifest.get('runtimeFiles', [])
    paths = {item['path'] for item in runtime}
    if not {'runtime/auth.py', 'runtime/server.py'} <= paths or any(not allowed_runtime(name) for name in paths):
        raise SystemExit('Unexpected private runtime')
    for item in runtime:
        p = path / item['path']
        if p.is_symlink() or p.stat().st_size != item['bytes'] or digest(p) != item['sha256']:
            raise SystemExit('Account runtime integrity failure')
        if p.suffix == '.py': compile(p.read_text(encoding='utf-8'), str(p), 'exec')
    sys.path.insert(0, str(path / 'runtime'))
    import server as runtime_server
    import warnings
    from game_content_policy import narration_issue, result_report
    with warnings.catch_warnings():
        warnings.simplefilter('error', FutureWarning)
        for text in ('市府对外只称例行处置，未说明周成所涉事由。', '不能证明此次处置违法。'):
            if not narration_issue(text, {'summary': text}):
                raise SystemExit('Runtime narration tail check failed')
        for text in ('市政府声称只是例行处置。', '警长声称：“不能证明是我动的手。”', '只找到四人，还差六人，尚未付款。'):
            if narration_issue(text, {'summary': text}):
                raise SystemExit('Runtime narration attribution check failed')
        if result_report('人物甲完成走访。未当场许诺钱粮。', '人物甲') != '您完成走访。':
            raise SystemExit('Runtime secretary report segmentation check failed')
    print('PASS: actual Python narration attribution, protective tails and secretary fallback')
    if runtime_server.resolve_request(path / 'public', '/') is None:
        raise SystemExit('Private runtime cannot resolve its public document root')
    with tempfile.TemporaryDirectory(prefix='.runtime-check-', dir=str(root)) as smoke:
        check = runtime_server.make_server(path / 'public', 0, pathlib.Path(smoke) / 'check.sqlite3')
        try:
            credentials = {'username': 'runtime_check', 'password': 'temporary-runtime-check-123'}
            user, token = check.accounts.register(credentials, '127.0.0.1')
            account = check.accounts.current(token)
            if account is None or account['id'] != user['id']:
                raise SystemExit('Runtime temporary account check failed')
            profile = check.characters.save(account, {'characterId':'tkc-mayor', 'text':'temporary runtime validation', 'requestId':'runtime-check-request-123456'})
            if check.characters.detail('tkc-mayor')['profiles'][0]['author']['id'] != user['id']:
                raise SystemExit('Runtime temporary character check failed')
            check.accounts.logout(token)
            if check.accounts.current(token) is not None:
                raise SystemExit('Runtime temporary logout check failed')
            _, token = check.accounts.login(credentials, '127.0.0.1')
            if check.accounts.current(token) is None:
                raise SystemExit('Runtime temporary login check failed')
        finally:
            check.server_close()
    print('PASS: actual Python SQLite/accounts/characters smoke test in an isolated temporary database')
    if (catalogue['revision'] != int(os.environ['EXPECTED_REVISION'])
            or len(catalogue['buildings']) != int(os.environ['EXPECTED_ENTRIES'])
            or manifest['catalogueRevision'] != catalogue['revision']):
        raise SystemExit('Release catalogue revision/count mismatch')
    return manifest
def stamp_public_files(path, manifest):
    # Deterministic tar entries use mtime=0. Give only this verified release's
    # public manifest files one deployment epoch so nginx size+mtime ETags change.
    release_epoch = time.time()
    for item in manifest['files']:
        os.utime(path / 'public' / item['path'], (release_epoch, release_epoch), follow_symlinks=False)
if destination.exists():
    stamp_public_files(destination, verify(destination))
else:
    stage = pathlib.Path(tempfile.mkdtemp(prefix='.incoming-', dir=str(root / 'releases')))
    try:
        with tarfile.open(str(archive), 'r:gz') as t:
            members = t.getmembers()
            if len(members) != int(os.environ['EXPECTED_MEMBERS']): raise SystemExit('Unexpected archive member count')
            seen = set()
            for member in members:
                name = pathlib.PurePosixPath(member.name)
                if (not member.isfile() or name.is_absolute() or '..' in name.parts
                        or '\\' in member.name or str(name) != member.name or member.name in seen):
                    raise SystemExit('Unsafe archive member')
                if member.name not in ('manifest.json', 'SHA256SUMS') and not allowed_runtime(member.name) and not member.name.startswith('public/'):
                    raise SystemExit('Unexpected archive path')
                seen.add(member.name)
            t.extractall(str(stage), members=members)
        stamp_public_files(stage, verify(stage))
        for path in stage.rglob('*'): path.chmod(0o755 if path.is_dir() else 0o644)
        stage.chmod(0o755)
        stage.rename(destination)
    except BaseException:
        # stage was created by this process directly inside the checked releases directory.
        if stage.exists(): shutil.rmtree(str(stage))
        raise
prepare_agents(destination)
subprocess.run([sys.executable, str(destination / 'runtime/install_portrait_runtime.py'), '--browser-images'], check=True, timeout=360)
# Take consistent private database snapshots before code and schema changes.
import sqlite3
snapshot_dir = root / 'deployment-state' / release / 'databases'
if snapshot_dir.is_symlink(): raise SystemExit('Symlinked database backup')
snapshot_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
snapshot_dir.chmod(0o700)
for filename in ('accounts.sqlite3', 'game.sqlite3'):
    original = pathlib.Path('/var/lib/tiankang-map-accounts') / filename
    target = snapshot_dir / filename
    if original.is_file() and not target.exists() and not target.with_suffix('.sql').exists():
        connection = sqlite3.connect(str(original), timeout=20)
        try:
            if hasattr(connection, 'backup'):
                copy = sqlite3.connect(str(target))
                try: connection.backup(copy)
                finally: copy.close()
                target.chmod(0o600)
            else:
                connection.execute('BEGIN')
                sql = target.with_suffix('.sql')
                with sql.open('w', encoding='utf-8') as stream:
                    for statement in connection.iterdump(): stream.write(statement + '\n')
                sql.chmod(0o600)
        finally: connection.close()
current = root / 'current'
if current.exists() and not current.is_symlink(): raise SystemExit('current must be an owned symlink')
if current.is_symlink():
    previous = current.resolve(strict=True)
    if previous.parent != root / 'releases': raise SystemExit('current points outside owned releases')
    if previous != destination:
        (root / 'previous-release').write_text(str(previous) + '\n', encoding='utf-8')
temporary = root / ('.current-' + str(os.getpid()))
temporary.symlink_to(destination, target_is_directory=True)
os.replace(str(temporary), str(current))
print('Verified release and activated current:', release)
PY

PORTRAIT_CREDENTIAL_MODE=browser
PORTRAIT_RUNTIME_ARGS=()
while IFS='=' read -r setting value; do
  case "$setting" in
    PYTHONPATH) PORTRAIT_RUNTIME_ARGS+=("--setenv=$setting=$value") ;;
    *) echo 'Unexpected image runtime setting.' >&2; exit 1 ;;
  esac
done < "$APP_ROOT/deps/image-browser-runtime.env"

cat > "$APP_ROOT/nginx/nginx.conf" <<'NGINX'
# Managed exclusively by tiankang-map deployment
worker_processes auto;
pid /run/tiankang-map/nginx.pid;
error_log /var/log/tiankang-map/error.log warn;
events { worker_connections 512; }
http {
    include /etc/nginx/mime.types;
    default_type application/octet-stream;
    access_log /var/log/tiankang-map/access.log;
    sendfile on;
    tcp_nopush on;
    keepalive_timeout 30;
    server_tokens off;
    limit_req_zone $binary_remote_addr zone=tk_accounts:1m rate=5r/s;
    gzip on;
    gzip_min_length 512;
    gzip_types text/css application/javascript application/json image/svg+xml;
    client_body_temp_path /var/lib/tiankang-map/client_temp;
    proxy_temp_path /var/lib/tiankang-map/proxy_temp;
    fastcgi_temp_path /var/lib/tiankang-map/fastcgi_temp;
    uwsgi_temp_path /var/lib/tiankang-map/uwsgi_temp;
    scgi_temp_path /var/lib/tiankang-map/scgi_temp;
    server {
        listen 8080;
        server_name _;
        root /opt/tiankang-map/current/public;
        index index.html;
        autoindex off;
        add_header X-Content-Type-Options nosniff always;
        add_header Referrer-Policy no-referrer always;
        add_header X-Frame-Options SAMEORIGIN always;
        location ^~ /api/account/ {
            limit_req zone=tk_accounts burst=10 nodelay;
            limit_req_status 429;
            client_max_body_size 200k;
            proxy_pass http://127.0.0.1:8790;
            proxy_set_header Host $http_host;
            proxy_set_header X-Real-IP $remote_addr;
            proxy_set_header X-Forwarded-Proto $scheme;
            proxy_connect_timeout 3s;
            proxy_read_timeout 15s;
            proxy_buffering off;
            add_header X-Content-Type-Options nosniff always;
            add_header X-Frame-Options DENY always;
            add_header Referrer-Policy no-referrer always;
        }
        location ^~ /api/characters {
            limit_req zone=tk_accounts burst=10 nodelay;
            limit_req_status 429;
            client_max_body_size 3m;
            proxy_pass http://127.0.0.1:8790;
            proxy_set_header Host $http_host;
            proxy_set_header X-Real-IP $remote_addr;
            proxy_connect_timeout 3s;
            proxy_read_timeout 30s;
            proxy_buffering off;
        }
        location = /api/game/admin/start {
            limit_req zone=tk_accounts burst=10 nodelay;
            limit_req_status 429;
            client_max_body_size 200k;
            proxy_pass http://127.0.0.1:8790;
            proxy_set_header Host $http_host;
            proxy_set_header X-Real-IP $remote_addr;
            proxy_set_header X-Forwarded-Proto $scheme;
            proxy_connect_timeout 3s;
            proxy_read_timeout 210s;
            proxy_buffering off;
        }
        location ^~ /api/admin/game/ {
            limit_req zone=tk_accounts burst=10 nodelay;
            limit_req_status 429;
            client_max_body_size 200k;
            proxy_pass http://127.0.0.1:8790;
            proxy_set_header Host $http_host;
            proxy_set_header X-Real-IP $remote_addr;
            proxy_set_header X-Forwarded-Proto $scheme;
            proxy_connect_timeout 3s;
            proxy_read_timeout 210s;
            proxy_buffering off;
        }
        location ^~ /api/admin/ {
            limit_req zone=tk_accounts burst=10 nodelay;
            limit_req_status 429;
            client_max_body_size 48m;
            proxy_pass http://127.0.0.1:8790;
            proxy_set_header Host $http_host;
            proxy_set_header X-Real-IP $remote_addr;
            proxy_set_header X-Forwarded-Proto $scheme;
            proxy_connect_timeout 3s;
            proxy_read_timeout 60s;
            proxy_buffering off;
        }
        location / {
            proxy_pass http://127.0.0.1:8790;
            proxy_set_header Host $http_host;
            proxy_set_header X-Real-IP $remote_addr;
            proxy_set_header X-Forwarded-Proto $scheme;
            proxy_connect_timeout 3s;
            proxy_read_timeout 30s;
            client_max_body_size 200k;
        }
        location ~ /\. { deny all; }
    }
}
NGINX
cat > "$UNIT" <<UNIT
$MARKER
[Unit]
Description=Tiankang map isolated static web server
After=network.target

[Service]
Type=simple
ExecStartPre=$NGINX_BIN -t -q -c /opt/tiankang-map/nginx/nginx.conf -p /opt/tiankang-map/nginx/
ExecStart=$NGINX_BIN -c /opt/tiankang-map/nginx/nginx.conf -p /opt/tiankang-map/nginx/ -g "daemon off;"
ExecReload=/bin/kill -s HUP \$MAINPID
KillSignal=SIGQUIT
KillMode=mixed
TimeoutStopSec=20
Restart=on-failure
RestartSec=3
RuntimeDirectory=tiankang-map
RuntimeDirectoryMode=0755
LogsDirectory=tiankang-map
StateDirectory=tiankang-map
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=full
ReadOnlyPaths=/opt/tiankang-map

[Install]
WantedBy=multi-user.target
UNIT
cat > "$ACCOUNT_UNIT" <<'ACCOUNTUNIT'
# Managed exclusively by tiankang-map deployment
[Unit]
Description=Tiankang map accounts API
After=network.target

[Service]
Type=simple
DynamicUser=yes
ExecStart=/usr/bin/python3 /opt/tiankang-map/current/runtime/server.py --root /opt/tiankang-map/current/public --database /var/lib/tiankang-map-accounts/accounts.sqlite3 --origin http://127.0.0.1:8787 --port 8790 --proxy --game --game-budget 200 --game-budget-approval user-20261021-200
Environment=PYTHONDONTWRITEBYTECODE=1
EnvironmentFile=-/opt/tiankang-map/private/model.env
EnvironmentFile=-/opt/tiankang-map/deps/image-browser-runtime.env
Environment=TK_GAME_NODE=/opt/tiankang-map/deps/node-v24.22.0-linux-x64/bin/node
Environment=TK_GAME_STATE=/var/lib/tiankang-map-accounts/dsh
Environment=TK_GAME_RUNTIME=/opt/tiankang-map/game-runtime
Restart=on-failure
RestartSec=3
StateDirectory=tiankang-map-accounts
StateDirectoryMode=0700
UMask=0077
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadOnlyPaths=/opt/tiankang-map
RestrictAddressFamilies=AF_INET AF_UNIX

[Install]
WantedBy=multi-user.target
ACCOUNTUNIT
if [ "$PORTRAIT_CREDENTIAL_MODE" = loadcredential ]; then
cat >> "$ACCOUNT_UNIT" <<'PORTRAITUNIT'

[Service]
LoadCredential=ark-api-key:/opt/tiankang-map/private/ark-api-key
Environment=TIANKANG_ARK_SECRET_FILE=/run/credentials/tiankang-map-accounts.service/ark-api-key
PORTRAITUNIT
elif [ "$PORTRAIT_CREDENTIAL_MODE" = environment ]; then
cat >> "$ACCOUNT_UNIT" <<'PORTRAITLEGACYUNIT'

[Service]
EnvironmentFile=/opt/tiankang-map/private/ark-credentials.env
PORTRAITLEGACYUNIT
fi
# Test only our configuration. No nginx -s reload and no nginx.service operations.
mkdir -p /run/tiankang-map /var/log/tiankang-map /var/lib/tiankang-map
"$NGINX_BIN" -t -q -c "$APP_ROOT/nginx/nginx.conf" -p "$APP_ROOT/nginx/"
systemctl daemon-reload
reuse_acceptance() {
  local acceptance_status
  if python3 "$APP_ROOT/current/runtime/acceptance_cache.py" --release "$RELEASE" --gate "$1"; then
    return 0
  else
    acceptance_status=$?
    [ "$acceptance_status" -eq 3 ] || exit "$acceptance_status"
    if [ "${TK_ACCEPTANCE_REUSE_ONLY:-0}" = 1 ]; then
      echo "Acceptance dependencies changed for $1; no paid model check was started." >&2
      exit 1
    fi
    return 1
  fi
}
if [ "$PORTRAIT_CREDENTIAL_MODE" != disabled ] && ! reuse_acceptance portrait; then
PORTRAIT_CREDENTIAL_ARGS=()
if [ "$PORTRAIT_CREDENTIAL_MODE" = loadcredential ]; then
  PORTRAIT_CREDENTIAL_ARGS+=( -p LoadCredential=ark-api-key:/opt/tiankang-map/private/ark-api-key
    --setenv=TIANKANG_ARK_SECRET_FILE=/run/credentials/tiankang-map-portrait-check.service/ark-api-key )
elif [ "$PORTRAIT_CREDENTIAL_MODE" = environment ]; then
  PORTRAIT_CREDENTIAL_ARGS+=( -p EnvironmentFile=/opt/tiankang-map/private/ark-credentials.env )
fi
systemd-run --unit=tiankang-map-portrait-check --wait --pipe --collect \
  -p DynamicUser=yes -p RuntimeDirectory=tiankang-map-portrait-check \
  -p RuntimeDirectoryPreserve=yes -p RuntimeDirectoryMode=0700 -p UMask=0077 \
  -p ProtectHome=yes -p ProtectSystem=strict -p NoNewPrivileges=yes \
  -p RestrictAddressFamilies="AF_INET AF_UNIX" \
  "${PORTRAIT_RUNTIME_ARGS[@]}" "${PORTRAIT_CREDENTIAL_ARGS[@]}" \
  --setenv=PYTHONDONTWRITEBYTECODE=1 \
  /usr/bin/python3 /opt/tiankang-map/current/runtime/game_portrait_acceptance.py \
  --root /opt/tiankang-map/current/public --work /run/tiankang-map-portrait-check
python3 - <<'PORTRAIT_EVIDENCE'
import json, os, pathlib, shutil
work = pathlib.Path('/run/tiankang-map-portrait-check')
target = pathlib.Path('/opt/tiankang-map/deployment-state') / os.environ['RELEASE'] / 'portrait-acceptance'
if work.is_symlink() or target.is_symlink(): raise SystemExit('Symlinked portrait acceptance evidence')
target.mkdir(mode=0o700, exist_ok=True)
target.chmod(0o700)
for name in ('portrait-acceptance.json', 'portrait.png'):
    source, destination = work / name, target / name
    if source.is_symlink() or not source.is_file() or destination.is_symlink(): raise SystemExit('Invalid portrait acceptance evidence')
    shutil.copyfile(str(source), str(destination)); destination.chmod(0o600)
evidence = json.loads((target / 'portrait-acceptance.json').read_text(encoding='utf-8'))
if evidence.get('passed') is not True: raise SystemExit('Portrait acceptance did not pass')
shutil.rmtree(str(work))
print('PASS: private portrait acceptance evidence retained in this release deployment state')
PORTRAIT_EVIDENCE
fi
systemctl enable tiankang-map-accounts.service
systemctl restart tiankang-map-accounts.service
systemctl is-active --quiet tiankang-map-accounts.service
for evidence_name in game-acceptance.json runtime-acceptance.json; do
  [ ! -L "$BACKUP/$evidence_name" ] || { echo 'Symlinked game acceptance evidence.' >&2; exit 1; }
done
if ! reuse_acceptance game; then
(umask 077
systemd-run --unit=tiankang-map-game-check --wait --pipe --collect \
  -p DynamicUser=yes -p RuntimeDirectory=tiankang-map-game-check \
  -p RuntimeDirectoryPreserve=yes -p RuntimeDirectoryMode=0700 -p UMask=0077 \
  -p ProtectHome=yes -p ProtectSystem=strict -p NoNewPrivileges=yes \
  -p RestrictAddressFamilies="AF_INET AF_UNIX" \
  -p EnvironmentFile=/opt/tiankang-map/private/model.env \
  --setenv=PYTHONDONTWRITEBYTECODE=1 \
  --setenv=TK_GAME_NODE=/opt/tiankang-map/deps/node-v24.22.0-linux-x64/bin/node \
  --setenv=TK_GAME_RUNTIME=/opt/tiankang-map/game-runtime \
  /usr/bin/python3 /opt/tiankang-map/current/runtime/game_acceptance.py \
  --root /opt/tiankang-map/current/public --work /run/tiankang-map-game-check | tee "$BACKUP/game-acceptance.json"
)
fi
if ! reuse_acceptance runtime; then
(umask 077
systemd-run --unit=tiankang-map-runtime-check --wait --pipe --collect \
  -p DynamicUser=yes -p RuntimeDirectory=tiankang-map-runtime-check \
  -p RuntimeDirectoryPreserve=yes -p RuntimeDirectoryMode=0700 -p UMask=0077 \
  -p ProtectHome=yes -p ProtectSystem=strict -p NoNewPrivileges=yes \
  -p RestrictAddressFamilies="AF_INET AF_UNIX" \
  -p EnvironmentFile=/opt/tiankang-map/private/model.env \
  --setenv=PYTHONDONTWRITEBYTECODE=1 \
  --setenv=TK_GAME_NODE=/opt/tiankang-map/deps/node-v24.22.0-linux-x64/bin/node \
  --setenv=TK_GAME_RUNTIME=/opt/tiankang-map/game-runtime \
  /usr/bin/python3 /opt/tiankang-map/current/runtime/game_runtime_acceptance.py \
  --root /opt/tiankang-map/current/public --work /run/tiankang-map-runtime-check | tee "$BACKUP/runtime-acceptance.json"
)
fi
chmod 600 "$BACKUP/game-acceptance.json" "$BACKUP/runtime-acceptance.json"
python3 - "$APP_ROOT" <<'KEEP_TEST_PERSONAS'
import os,sys
from pathlib import Path
root=Path(sys.argv[1])
sys.path.insert(0,str(root/'current/runtime'))
from npc_library import NpcLibrary
state=Path('/var/lib/tiankang-map-accounts')
owner=(state/'accounts.sqlite3').stat()
target=state/'npc-library-import.sqlite3'
if target.is_symlink():raise SystemExit('Invalid persona import target')
library=NpcLibrary(target)
for source in (Path('/run/tiankang-map-game-check/npc-library.sqlite3'),Path('/run/tiankang-map-runtime-check/npc-library.sqlite3')):
    if source.is_file():library.import_database(source)
with library.connect() as db:db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
for path in (target,Path(str(target)+'-wal'),Path(str(target)+'-shm')):
    if path.exists():os.chown(path,owner.st_uid,owner.st_gid);os.chmod(path,0o600)
print('PASS: generated acceptance personas retained for reuse')
KEEP_TEST_PERSONAS
systemctl restart tiankang-map-accounts.service
systemctl is-active --quiet tiankang-map-accounts.service
systemctl enable tiankang-map.service
if systemctl is-active --quiet tiankang-map.service; then
    systemctl reload tiankang-map.service
else
    systemctl start tiankang-map.service
fi
systemctl is-active --quiet tiankang-map.service
python3 - <<'PY'
import hashlib, json, os, pathlib, sqlite3, time, urllib.error, urllib.request
base = 'http://127.0.0.1:8080'
manifest = json.loads((pathlib.Path(os.environ['APP_ROOT']) / 'current/manifest.json').read_text(encoding='utf-8'))
lookup = {item['path']: item for item in manifest['files']}
game = sqlite3.connect('file:/var/lib/tiankang-map-accounts/game.sqlite3?mode=ro', uri=True)
try:
    approved = game.execute("SELECT value FROM metadata WHERE key='budget-approval:user-20261021-200'").fetchone()
    if approved != ('200000000',):
        raise SystemExit('Approved daily game budget was not applied')
finally:
    game.close()
for attempt in range(10):
    try:
        with urllib.request.urlopen(base + '/', timeout=3) as response:
            if response.status == 200: break
    except (urllib.error.URLError, OSError):
        pass
    time.sleep(1)
else:
    raise SystemExit('The dedicated service did not become HTTP-ready')
routes = ['login.html', 'account.js', 'auth.css', 'style.css']
for name in routes:
    with urllib.request.urlopen(base + ('/' if name == 'index.html' else '/' + name), timeout=15) as response:
        if response.status != 200 or hashlib.sha256(response.read()).hexdigest() != lookup[name]['sha256']:
            raise SystemExit('HTTP integrity check failed: ' + name)
catalogue = json.loads((pathlib.Path(os.environ['APP_ROOT']) / 'current/public/data/buildings.json').read_text(encoding='utf-8'))
if catalogue['revision'] != int(os.environ['EXPECTED_REVISION']) or len(catalogue['buildings']) != int(os.environ['EXPECTED_ENTRIES']):
    raise SystemExit('Catalogue revision/count check failed')
for route in ('/app.js', '/data/buildings.json', '/map-preview.png', '/api/characters'):
    try: urllib.request.urlopen(base + route, timeout=15)
    except urllib.error.HTTPError as error:
        if error.code == 401: continue
    raise SystemExit('Anonymous protected route unexpectedly available: ' + route)
for route in ('/qa-runner.html', '/docs/AGENT-UPDATES.md', '/manifest.json', '/server.py', '/auth.py', '/runtime/auth.py', '/accounts.sqlite3'):
    try: urllib.request.urlopen(base + route, timeout=15)
    except urllib.error.HTTPError as error:
        if error.code == 404: continue
    raise SystemExit('Internal path unexpectedly available: ' + route)
with urllib.request.urlopen(base + '/api/account/session', timeout=15) as response:
    if json.load(response) != {'user': None} or response.headers.get('Cache-Control') != 'no-store':
        raise SystemExit('Account session endpoint failed')
print('PASS: isolated port 8080, revision', catalogue['revision'], 'entries', len(catalogue['buildings']), 'assets and private-path exclusions')
PY
