#!/usr/bin/env python3
"""Pin and audit a local release for the existing Beijing ECS; no cloud calls.

After local QA, --package stages the current dist before creating an SDK-ready
OOS_CodeDeploy request. Existing releases, archives and deployment records stay
unchanged. The generated start hook derives all expectations from the verified
release manifest and actual archive, never from JavaScript-specific constants.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import tarfile
import zlib

import package_release

ROOT = Path(__file__).resolve().parent.parent
DEPLOY = ROOT / "deploy"
INSTANCE = "YOUR_INSTANCE_ID"
APPLICATION = "YOUR_APPLICATION"
GROUP = "YOUR_GROUP"
REGION = "cn-beijing"
PORT = 8080


def digest_stream(stream):
    digest = hashlib.sha256()
    for block in iter(lambda: stream.read(1048576), b""):
        digest.update(block)
    return digest.hexdigest()


def safe_name(value):
    if not isinstance(value, str):
        raise ValueError("Release paths must be strings")
    name = PurePosixPath(value)
    if (name.is_absolute() or ".." in name.parts or "\\" in value
            or str(name) != value or not name.parts):
        raise ValueError("Unsafe release path: " + str(value))
    return name


def bash_hook(script, tag):
    """Pass the exact body to Bash within the ECS command-content limit."""
    if tag in script.splitlines():
        raise ValueError("Bash hook delimiter collides with the script body")
    if len(script.encode("utf-8")) > 8000:
        raw = script.encode("utf-8")
        packed = base64.b64encode(zlib.compress(raw, 9)).decode("ascii")
        return ("python3 <<'" + tag + "'\n"
                "import base64, hashlib, subprocess, zlib\n"
                "script = zlib.decompress(base64.b64decode('" + packed + "'))\n"
                "if hashlib.sha256(script).hexdigest() != '" + hashlib.sha256(raw).hexdigest() + "':\n"
                "    raise SystemExit('Installer checksum mismatch')\n"
                "subprocess.run(['/bin/bash'], input=script, check=True)\n" + tag + "\n")
    return "bash <<'" + tag + "'\n" + script + ("" if script.endswith("\n") else "\n") + tag + "\n"


def archive_hook(values, provision=''):
    template_sha = package_release.sha256(DEPLOY / 'codedeploy-start.template.sh')
    data = json.dumps(values, sort_keys=True)
    extra = base64.b64encode(provision.encode()).decode('ascii')
    return ("python3 <<'TIANKANG_VERIFIED_ARCHIVE_INSTALLER'\n"
            "import base64,hashlib,json,pathlib,subprocess,tarfile\n"
            "values=json.loads(" + repr(data) + ")\n"
            "archive=pathlib.Path('/root')/values['ARCHIVE_BASENAME']\n"
            "if archive.is_symlink() or not archive.is_file(): raise SystemExit('Missing exact deployment archive')\n"
            "digest=hashlib.sha256()\n"
            "with archive.open('rb') as stream:\n"
            "    for block in iter(lambda:stream.read(1048576),b''): digest.update(block)\n"
            "if digest.hexdigest()!=values['ARCHIVE_SHA256']: raise SystemExit('Deployment archive checksum mismatch')\n"
            "with tarfile.open(str(archive),'r:gz') as bundle:\n"
            "    members=[m for m in bundle.getmembers() if m.name=='runtime/deploy-template.sh']\n"
            "    if len(members)!=1 or not members[0].isfile() or members[0].size>200000: raise SystemExit('Invalid deployment template')\n"
            "    template=bundle.extractfile(members[0]).read()\n"
            "if hashlib.sha256(template).hexdigest()!=" + repr(template_sha) + ": raise SystemExit('Deployment template checksum mismatch')\n"
            "script=template.decode('utf-8')\n"
            "for key,value in values.items(): script=script.replace('@@'+key+'@@',value)\n"
            "if '@@' in script: raise SystemExit('Unresolved deployment parameter')\n"
            "extra=base64.b64decode(" + repr(extra) + ").decode('utf-8')\n"
            "if extra: script=script.replace('# Provision private model integrations.',extra+'# Provision private model integrations.',1)\n"
            "script=script.replace('\\r\\n','\\n').replace('\\r','\\n')\n"
            "subprocess.run(['/bin/bash'],input=script.encode('utf-8'),check=True)\n"
            "TIANKANG_VERIFIED_ARCHIVE_INSTALLER\n")


def audit_latest():
    latest = json.loads((DEPLOY / "release-latest.json").read_text(encoding="utf-8"))
    release_name = latest["release"]
    if not re.fullmatch(r"r[0-9]+-[a-f0-9]{16}", release_name):
        raise ValueError("Invalid release ID")
    release = DEPLOY / "releases" / release_name
    archive = DEPLOY / "releases" / (release_name + ".tar.gz")
    if Path(latest["archive"]).resolve() != archive.resolve() or archive.is_symlink():
        raise ValueError("Archive must be the exact regular file in this project's releases/")
    if Path(latest["documentRoot"]).resolve() != (release / "public").resolve():
        raise ValueError("Unexpected document root")
    if archive.stat().st_size != latest["archiveBytes"] or package_release.sha256(archive) != latest["archiveSha256"]:
        raise ValueError("Archive SHA-256/size mismatch")
    package_release.verify(release)
    manifest_bytes = (release / "manifest.json").read_bytes()
    manifest = json.loads(manifest_bytes)
    catalogue = json.loads((release / "public/data/buildings.json").read_text(encoding="utf-8"))
    files = manifest["files"]
    lookup = {}
    for item in files:
        safe_name(item["path"])
        if item["path"] in lookup or not re.fullmatch(r"[a-f0-9]{64}", item["sha256"]):
            raise ValueError("Duplicate manifest path or invalid SHA-256")
        lookup[item["path"]] = item
    if len(files) != manifest["fileCount"]:
        raise ValueError("Manifest fileCount mismatch")
    for field in ("release", "contentId", "catalogueRevision", "fileCount", "totalBytes", "originalPhotos"):
        if latest[field] != manifest[field]:
            raise ValueError("Latest metadata disagrees with manifest: " + field)
    originals = [name for name in lookup if name.startswith("photos/") and name.count("/") == 1]
    if len(originals) != manifest["originalPhotos"]:
        raise ValueError("Original photo count mismatch")
    revision, entries = catalogue["revision"], len(catalogue["buildings"])
    if revision != manifest["catalogueRevision"]:
        raise ValueError("Catalogue revision mismatch")
    if sum(item["bytes"] for item in files) != manifest["totalBytes"]:
        raise ValueError("Manifest totalBytes mismatch")
    for document in (latest, manifest):
        if "catalogueEntries" in document and document["catalogueEntries"] != entries:
            raise ValueError("Catalogue entry count mismatch")
    runtime = {item["path"]: item for item in manifest.get("runtimeFiles", [])}
    if (not {"runtime/auth.py", "runtime/server.py"} <= runtime.keys()
            or any(not package_release.allowed_runtime_path(name) for name in runtime)):
        raise ValueError("Expected the reviewed private account runtime")
    expected = {"public/" + name for name in lookup} | {"manifest.json", "SHA256SUMS"} | runtime.keys()
    seen = set()
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            safe_name(member.name)
            if not member.isfile() or member.name in seen or member.name not in expected:
                raise ValueError("Unexpected or unsafe archive member: " + member.name)
            seen.add(member.name)
            with tar.extractfile(member) as stream:
                if member.name == "manifest.json":
                    if stream.read() != manifest_bytes:
                        raise ValueError("Archive manifest differs from the verified local manifest")
                elif member.name == "SHA256SUMS":
                    if stream.read() != (release / "SHA256SUMS").read_bytes():
                        raise ValueError("Archive checksum list differs from the local release")
                else:
                    item = runtime[member.name] if member.name in runtime else lookup[member.name.removeprefix("public/")]
                    if member.size != item["bytes"] or digest_stream(stream) != item["sha256"]:
                        raise ValueError("Archive file integrity failure: " + member.name)
    if seen != expected:
        raise ValueError("Archive file list mismatch")
    if "archiveEntries" in latest and latest["archiveEntries"] != len(seen):
        raise ValueError("Archive entry count mismatch")
    return latest, {
        "RELEASE": release_name, "ARCHIVE_BASENAME": archive.name,
        "ARCHIVE_SHA256": latest["archiveSha256"],
        "MANIFEST_SHA256": hashlib.sha256(manifest_bytes).hexdigest(),
        "FILE_COUNT": str(len(files)), "ORIGINAL_PHOTOS": str(len(originals)),
        "ARCHIVE_ENTRIES": str(len(seen)), "CATALOGUE_REVISION": str(revision),
        "CATALOGUE_ENTRIES": str(entries),
    }


def render_start(values):
    source = (DEPLOY / "codedeploy-start.template.sh").read_text(encoding="utf-8")
    found = set(re.findall(r"@@([A-Z0-9_]+)@@", source))
    if found != values.keys():
        raise ValueError("Installer template tokens disagree with the verified release")
    for key, value in values.items():
        source = source.replace("@@" + key + "@@", value)
    if "@@" in source:
        raise ValueError("Unresolved installer placeholder")
    return source


def write_text(path, text):
    if path.is_symlink() or path.parent.resolve() != DEPLOY.resolve():
        raise ValueError("Generated output must be a regular file directly in deploy/")
    path.write_text(text, encoding="utf-8", newline="\n")


def ark_provision(supplied):
    """Render a private-only credential install; no value is logged or packaged."""
    key = supplied.get('apiKey', '')
    model = supplied.get('model', '')
    base = supplied.get('baseUrl', 'https://ark.cn-beijing.volces.com/api/v3')
    if not isinstance(key, str) or not re.fullmatch(r'ark-[a-zA-Z0-9_-]{24,180}', key):
        raise ValueError('Invalid supplied Ark API key')
    if not isinstance(model, str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{2,159}', model):
        raise ValueError('A verified Ark image model or endpoint is required')
    if base != 'https://ark.cn-beijing.volces.com/api/v3':
        raise ValueError('Ark image calls must use the verified Beijing API base URL')
    data = {'apiKey': key, 'model': model, 'baseUrl': base}
    packed = base64.b64encode(json.dumps(data).encode('utf-8')).decode('ascii')
    return ("python3 - <<'TIANKANG_PRIVATE_ARK_CONFIG'\n"
            "import base64,json,os,pathlib,shutil,tempfile\n"
            "root=pathlib.Path('/opt/tiankang-map/private')\n"
            "if root.is_symlink(): raise SystemExit('Symlinked Ark config directory')\n"
            "root.mkdir(mode=0o700,exist_ok=True); root.chmod(0o700)\n"
            "data=json.loads(base64.b64decode('" + packed + "'))\n"
            "def save(name,body):\n"
            "    target=root/name; backup=root/(name+'.previous')\n"
            "    if target.is_symlink() or backup.is_symlink(): raise SystemExit('Symlinked Ark configuration')\n"
            "    if target.is_file(): shutil.copyfile(str(target),str(backup)); backup.chmod(0o600)\n"
            "    fd,temporary=tempfile.mkstemp(prefix='.ark-',dir=str(root))\n"
            "    try:\n"
            "        with os.fdopen(fd,'w',newline='') as stream: stream.write(body); stream.flush(); os.fsync(stream.fileno())\n"
            "        os.replace(temporary,str(target)); target.chmod(0o600)\n"
            "    finally:\n"
            "        if os.path.exists(temporary): os.unlink(temporary)\n"
            "save('ark-api-key',data['apiKey']+'\\n')\n"
            "save('ark-credentials.env','TIANKANG_ARK_API_KEY='+data['apiKey']+'\\n')\n"
            "save('ark.env','TIANKANG_ARK_MODEL='+data['model']+'\\nTIANKANG_ARK_BASE_URL='+data['baseUrl']+'\\n')\n"
            "print('PASS: private Ark portrait credential and verified model installed')\n"
            "TIANKANG_PRIVATE_ARK_CONFIG\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", action="store_true", help="Package the current dist after local QA; no cloud operation")
    parser.add_argument("--instance-id", default=INSTANCE, choices=[INSTANCE])
    parser.add_argument("--application", default=APPLICATION, choices=[APPLICATION])
    parser.add_argument("--group", default=GROUP, choices=[GROUP])
    parser.add_argument("--output", type=Path, default=DEPLOY / "codedeploy-next.request.json")
    parser.add_argument('--secret-file', type=Path, help='Provision the supplied DeepSeek key through a private request only')
    parser.add_argument('--ark-secret-file', type=Path, help='Provision Ark apiKey and verified image model through a private request only')
    args = parser.parse_args()
    target = json.loads((DEPLOY / "deployment.json").read_text(encoding="utf-8"))
    if (target["instanceId"], target["applicationName"], target["applicationGroup"], target["region"], target["publicPort"]) != (INSTANCE, APPLICATION, GROUP, REGION, PORT):
        parser.error("Deployment record differs from the approved isolated target; no request generated")
    output = args.output.resolve()
    private = (ROOT / '.accounts').resolve()
    if args.output.is_symlink() or output.parent not in (DEPLOY.resolve(), private):
        parser.error("Request output must stay directly under this project's deploy/")
    if (args.secret_file or args.ark_secret_file) and output.parent != private:
        parser.error('A request containing model credentials must be written inside the private .accounts directory')
    if args.package:
        package_release.package(ROOT / "dist")
    latest, expectations = audit_latest()
    start = render_start(expectations)
    safe_start = start
    provision = ''
    if args.secret_file:
        supplied = json.loads(args.secret_file.read_text(encoding='utf-8-sig'))
        key = supplied.get('apiKey', '')
        if not re.fullmatch(r'sk-[a-zA-Z0-9_-]{12,160}', key):
            parser.error('Invalid supplied model configuration')
        packed = base64.b64encode(json.dumps({'apiKey': key}).encode()).decode('ascii')
        provision = ("python3 - <<'TIANKANG_PRIVATE_MODEL_CONFIG'\n"
                     "import base64,json,os,pathlib,shutil,tempfile\n"
                     "root=pathlib.Path('/opt/tiankang-map/private')\n"
                     "if root.is_symlink(): raise SystemExit('Symlinked model config directory')\n"
                     "root.mkdir(mode=0o700,exist_ok=True)\n"
                     "root.chmod(0o700)\n"
                     "target=root/'model.env'\n"
                     "if target.is_symlink(): raise SystemExit('Symlinked model config')\n"
                     "data=json.loads(base64.b64decode('" + packed + "'))\n"
                     "if target.is_file(): shutil.copyfile(str(target),str(root/'model.env.previous'))\n"
                     "fd,temporary=tempfile.mkstemp(prefix='.model-',dir=str(root))\n"
                     "with os.fdopen(fd,'w') as f:\n"
                     "    f.write('DEEPSEEK_API_KEY='+data['apiKey']+'\\n'); f.flush(); os.fsync(f.fileno())\n"
                     "os.replace(temporary,str(target)); target.chmod(0o600)\n"
                     "if (root/'model.env.previous').is_file(): (root/'model.env.previous').chmod(0o600)\n"
                     "TIANKANG_PRIVATE_MODEL_CONFIG\n")
        start = start.replace('# Provision private model integrations.', provision + '# Provision private model integrations.', 1)
    if args.ark_secret_file:
        supplied = json.loads(args.ark_secret_file.read_text(encoding='utf-8-sig'))
        try:
            ark_script = ark_provision(supplied)
        except ValueError as error:
            parser.error(str(error))
        provision += ark_script
        start = start.replace('# Provision private model integrations.', ark_script + '# Provision private model integrations.', 1)
    stop = (DEPLOY / "codedeploy-stop.sh").read_text(encoding="utf-8")
    request = {
        "name": args.application, "deploy_region_id": REGION,
        "application_group_name": args.group,
        "object_name": expectations["ARCHIVE_BASENAME"], "file_path": latest["archive"],
        "deploy_language": "nginx", "port": PORT, "project_path": str(ROOT),
        "application_start": archive_hook(expectations, provision),
        "application_stop": bash_hook(stop, "TIANKANG_MAP_STOP_BASH"),
        "instance_ids": [args.instance_id],
    }
    if len((request["application_start"] + request["application_stop"]).encode("utf-8")) >= 11000:
        raise ValueError("Installer hooks exceed the checked ECS command budget")
    write_text(DEPLOY / "codedeploy-start.generated.sh", safe_start)
    write_text(DEPLOY / "start-hook.generated.sh", archive_hook(expectations))
    write_text(DEPLOY / "stop-hook.generated.sh", request["application_stop"])
    body = json.dumps({"tool": "OOS_CodeDeploy", "arguments": request}, ensure_ascii=False, indent=2) + '\n'
    if output.parent == private:
        private.mkdir(parents=True, exist_ok=True)
        output.write_text(body, encoding='utf-8', newline='\n')
    else:
        write_text(output, body)
    print(json.dumps({"requestFile": str(output), "instanceIds": request["instance_ids"],
                      "application": args.application, "group": args.group, "port": PORT,
                      "archiveBytes": latest["archiveBytes"], "expectations": expectations,
                      "startHookBytes": len(request["application_start"].encode("utf-8")),
                      "hookShell": "POSIX sh wrapper invokes explicit Bash", "cloudCalls": 0}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
