#!/usr/bin/env python3
"""Create an audited, deterministic static release without changing dist or data.

Run from map-site: python deploy/package_release.py
The archive has a public/ root; manifest/checksums stay outside that document root.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
from contextlib import closing
import tarfile

ROOT = Path(__file__).resolve().parent.parent
DEPLOY = ROOT / "deploy"
TOP_FILES = {"index.html", "app.js", "style.css", "map-preview.png", "build-info.json"}
OPTIONAL_TOP_FILES = {"map-preview-display.png", "place-references.js", "place-characters.js", "account.js", "login.html", "favicon.ico",
                      "characters.html", "characters.js", "characters.css", "character-presets.json",
                      "map.html", "workspace.css", "workspace.js", "auth.css",
                      "play.html", "play.js", "play.css", "play-workbench.css", "secretary-editor.js", "admin.html", "admin.js", "admin.css", "map-editor.js", "map-editor.css", "map-layers.js",
                      "replay.html", "replay.js", "replay.css", "request-id.js", "image-browser-ui.js"}
ASSET_DIRS = {"tiles", "photos"}
DATA_FILES = {"data/map.json", "data/buildings.json", "data/map-vectors.json"}
EXCLUDED = {"qa-runner.html", "docs/AGENT-UPDATES.md"}

PRIVATE_FILES = {'auth.py', 'server.py', 'characters.py', 'game.py', 'game_content_policy.py', 'game_adjudication.py', 'game_people.py', 'game_contacts.py', 'game_queries.py', 'game_progression.py', 'game_archive.py', 'game_log.py', 'game_workflow.py', 'game_portraits.py', 'game_portrait_acceptance.py', 'game_runner.py', 'game_acceptance.py', 'game_runtime_acceptance.py', 'game-seed.json', 'deploy-template.sh', 'admin.py', 'world.py', 'map_pixels.py'}
DEPLOY_RUNTIME_FILES = {'install_portrait_runtime.py', 'portrait-runtime-lock.json', 'acceptance_cache.py'}
AGENT_FILES = {'cli.mjs', 'bridge.mjs', 'contracts.mjs', 'content-policy.json', 'direct-dialogue.mjs', 'provider-json.mjs', 'package.json', 'package-lock.json', 'pricing.json', 'world-contract.json'}
PRIVATE_FILES.update({'game_image_browser.py','game_publicity.py','chat-image-fixture.png','chat-image-receipt.json'})
PRIVATE_FILES.update({'map_vectors.py','game_map.py'})
PRIVATE_FILES.update({'game_recruitment.py','npc_library.py'})
TOP_FILES.update({'recruitment.js','recruitment.css'})
TOP_FILES.update({'vector-map.js','map-activity.js','map-vectors.svg','place-window.js','place-window.css','place-activities.json'})

def allowed_runtime_path(value):
    if value == 'runtime/npc-library-seed.sqlite3':
        return True
    if value in {'runtime/' + name for name in PRIVATE_FILES | DEPLOY_RUNTIME_FILES}:
        return True
    prefix = 'runtime/agent-runtime/'
    if not value.startswith(prefix):
        return False
    name = value[len(prefix):]
    return (name in AGENT_FILES or name == 'skills/npc/DIRECT-DIALOGUE.md' or bool(re.fullmatch(r'plugins/[a-z0-9-]+\.mjs', name))
            or bool(re.fullmatch(r'skills/[a-z0-9-]+/SKILL\.md', name)))

def private_sources():
    pairs = [(ROOT / name, 'runtime/' + name) for name in sorted(PRIVATE_FILES) if (ROOT / name).is_file()]
    pairs.append((DEPLOY / 'codedeploy-start.template.sh', 'runtime/deploy-template.sh'))
    pairs.extend((DEPLOY / name, 'runtime/' + name) for name in sorted(DEPLOY_RUNTIME_FILES))
    library = ROOT / '.accounts' / 'npc-library.sqlite3'
    if library.is_file():
        snapshot = ROOT / '.accounts' / 'release-npc-library.sqlite3'
        if library.is_symlink() or snapshot.is_symlink():
            raise ValueError('Persona library must be a regular private database')
        def logical_hash(connection):
            value=hashlib.sha256()
            cursor=connection.execute('SELECT * FROM personas ORDER BY id')
            columns=[column[0] for column in cursor.description]
            for values in cursor:
                person={}
                for key,item in zip(columns,values):
                    if key in ('created_at','updated_at'):continue
                    if key in ('profile','places'):item=json.loads(item)
                    if isinstance(item,bytes):item={'sha256':hashlib.sha256(item).hexdigest()}
                    person[key]=item
                value.update(json.dumps(person,sort_keys=True,ensure_ascii=False).encode('utf-8'));value.update(b'\n')
            return value.digest()
        with closing(sqlite3.connect(library.as_uri()+'?mode=ro',uri=True)) as source:
            source.execute('BEGIN')
            unchanged=False
            if snapshot.is_file():
                with closing(sqlite3.connect(snapshot.as_uri()+'?mode=ro',uri=True)) as existing:
                    unchanged=logical_hash(source)==logical_hash(existing)
            if not unchanged:
                with closing(sqlite3.connect(snapshot)) as target:
                    source.backup(target)
        snapshot.chmod(0o600)
        pairs.append((snapshot, 'runtime/npc-library-seed.sqlite3'))
    agent = ROOT.parent / 'agent-runtime'
    if agent.is_dir():
        for source in sorted(agent.rglob('*')):
            if 'node_modules' in source.parts or not source.is_file():
                continue
            target = 'runtime/agent-runtime/' + source.relative_to(agent).as_posix()
            if allowed_runtime_path(target):
                if source.is_symlink():
                    raise ValueError('Agent runtime source cannot be a symlink')
                pairs.append((source, target))
    return pairs


def validate_installer_runtime(paths, template=None):
    source=(template or DEPLOY/'codedeploy-start.template.sh').read_text(encoding='utf-8')
    start=source.find('def allowed_runtime(name):')
    end=source.find('\ndef prepare_agents(',start)
    if start<0 or end<0:raise ValueError('Installer runtime contract is missing')
    scope={'re':re}
    exec(compile(source[start:end],'<installer-runtime-contract>','exec'),scope)
    rejected=[name for name in paths if not scope['allowed_runtime'](name)]
    if rejected:raise ValueError('Installer rejects runtime paths: '+', '.join(rejected))

def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def json_bytes(document) -> bytes:
    return (json.dumps(document, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def local_references(value):
    if isinstance(value, str) and value.startswith(("/photos/", "/map-preview", "/presentation/tiles/")):
        yield value.removeprefix("/")
    elif isinstance(value, dict):
        for child in value.values():
            yield from local_references(child)
    elif isinstance(value, list):
        for child in value:
            yield from local_references(child)


def select_files(dist: Path):
    selected, excluded = {}, []
    for path in sorted(dist.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"Symlinks are not allowed: {path.relative_to(dist)}")
        if path.is_dir():
            continue
        relative = path.relative_to(dist).as_posix()
        if relative in EXCLUDED:
            excluded.append(relative)
        elif (relative in TOP_FILES or relative in OPTIONAL_TOP_FILES or relative in DATA_FILES
                or relative.split("/")[0] in ASSET_DIRS
                or re.fullmatch(r"presentation/tiles/(0|[1-9][0-9]*)/(0|[1-9][0-9]*)_(0|[1-9][0-9]*)\.png", relative)):
            if any(part.startswith(".") for part in Path(relative).parts):
                raise ValueError(f"Hidden public asset is not allowed: {relative}")
            if path.suffix.lower() not in {".html", ".js", ".css", ".json", ".png", ".webp", ".jpg", ".jpeg", ".ico", ".svg"}:
                raise ValueError(f"Unexpected static file type: {relative}")
            selected[relative] = path
        else:
            raise ValueError(f"Unreviewed dist file; refusing to publish: {relative}")
    for required in TOP_FILES | DATA_FILES:
        if required not in selected:
            raise ValueError(f"Missing required file: {required}")
    return selected, excluded


def package(dist: Path, archive: bool = True):
    dist = dist.resolve()
    if dist != (ROOT / "dist").resolve():
        raise ValueError("This script only packages this project's existing dist/.")
    selected, excluded = select_files(dist)
    index = selected["index.html"].read_text(encoding="utf-8")
    if '/docs/AGENT-UPDATES.md' in index:
        raise ValueError("Public index links to an internal document; correct and test the source before packaging.")
    # Publish the reviewed dist byte-for-byte. No generated website prose or guides.
    overrides = {}
    catalogue = json.loads(selected["data/buildings.json"].read_text(encoding="utf-8"))
    map_data = json.loads(selected["data/map.json"].read_text(encoding="utf-8"))
    expected = set(local_references(catalogue)) | set(local_references(map_data))
    for level in map_data["levels"]:
        for x in range(level["columns"]):
            for y in range(level["rows"]):
                expected.add(map_data["tileUrl"].format(level=level["level"], x=x, y=y).lstrip("/"))
    missing = sorted(expected - selected.keys())
    if missing:
        raise ValueError(f"Missing referenced assets: {missing}")
    originals = [name for name in selected if name.startswith("photos/") and name.count("/") == 1]
    if len(originals) != 131:
        raise ValueError(f"Expected 131 preserved originals; found {len(originals)}")
    data_text = selected["data/buildings.json"].read_text(encoding="utf-8")
    if re.search(r"(?i)(x-amz-|accesskey|authorization|signature=|security-token)", data_text):
        raise ValueError("Possible temporary credentials in public catalogue; review before packaging.")
    records = []
    for name in sorted(selected.keys() | overrides.keys()):
        if name in overrides:
            size, digest = len(overrides[name]), hashlib.sha256(overrides[name]).hexdigest()
        else:
            size, digest = selected[name].stat().st_size, sha256(selected[name])
        records.append({"path": name, "bytes": size, "sha256": digest})
    runtime_sources = private_sources()
    validate_installer_runtime([target for source,target in runtime_sources])
    runtime = [{"path": target, "bytes": source.stat().st_size, "sha256": sha256(source)} for source, target in runtime_sources]
    content_id = hashlib.sha256(json_bytes({"public": records, "runtime": runtime})).hexdigest()
    release_name = f"r{catalogue['revision']}-{content_id[:16]}"
    release = DEPLOY / "releases" / release_name
    stage = release / "public"
    manifest = {
        "schemaVersion": 1, "release": release_name, "contentId": content_id,
        "catalogueRevision": catalogue["revision"], "catalogueEntries": len(catalogue["buildings"]), "documentRoot": "public/",
        "deploymentMode": "dedicated-origin-root", "readOnly": False, "catalogueReadOnly": True,
        "runtimeFiles": runtime, "accountSessionDays": 30,
        "fileCount": len(records), "totalBytes": sum(item["bytes"] for item in records),
        "originalPhotos": len(originals), "referencedAssetPathsChecked": len(expected),
        "excludedFromDist": excluded,
        "neverIncluded": ["sources/", "history/", "PSD", "credentials", "server.py", "tests/", "qa/"],
        "stagingChanges": [],
        "catalogueAndPhotosUnmodified": True, "files": records,
    }
    if release.exists():
        if (release / "manifest.json").read_bytes() != json_bytes(manifest):
            raise ValueError(f"Existing release metadata differs: {release_name}")
        verify(release)
    else:
        stage.mkdir(parents=True)
        for item in records:
            name = item["path"]
            destination = stage / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            if name in overrides:
                destination.write_bytes(overrides[name])
            else:
                shutil.copyfile(selected[name], destination)
        (release / "manifest.json").write_bytes(json_bytes(manifest))
        (release / "runtime").mkdir()
        for source, target in runtime_sources:
            (release / target).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, release / target)
        # Checksums are consumed by Linux sha256sum; never let Windows add CR.
        (release / "SHA256SUMS").write_text("".join(f"{item['sha256']}  public/{item['path']}\n" for item in records) + "".join(f"{item['sha256']}  {item['path']}\n" for item in runtime), encoding="utf-8", newline="\n")
        verify(release)
    result = {key: manifest[key] for key in ("release", "contentId", "catalogueRevision", "catalogueEntries", "fileCount", "totalBytes", "originalPhotos", "referencedAssetPathsChecked")}
    result["documentRoot"] = str(stage)
    if archive:
        archive_path = DEPLOY / "releases" / f"{release_name}.tar.gz"
        if not archive_path.exists():
            # Fixed metadata, ordering and gzip timestamp make repeated archives reproducible.
            with archive_path.open("wb") as raw, gzip.GzipFile(fileobj=raw, filename="", mode="wb", compresslevel=6, mtime=0) as compressed:
                with tarfile.open(fileobj=compressed, mode="w|") as tar:
                    for path in sorted(item for item in release.rglob("*") if item.is_file()):
                        name = path.relative_to(release).as_posix()
                        info = tarfile.TarInfo(name)
                        info.size, info.mode, info.mtime, info.uid, info.gid = path.stat().st_size, 0o644, 0, 0, 0
                        with path.open("rb") as stream:
                            tar.addfile(info, stream)
            archive_digest = sha256(archive_path)
            archive_path.with_suffix(archive_path.suffix + ".sha256").write_text(f"{archive_digest}  {archive_path.name}\n", encoding="ascii", newline="\n")
        result.update(archive=str(archive_path), archiveBytes=archive_path.stat().st_size, archiveSha256=sha256(archive_path), archiveEntries=len(records) + len(runtime) + 2)
    (DEPLOY / "release-latest.json").write_bytes(json_bytes(result))
    return result


def verify(release: Path):
    if release.is_symlink():
        raise ValueError("Verification target cannot be a symlink.")
    release = release.resolve()
    if release.parent != (DEPLOY / "releases").resolve():
        raise ValueError("Verification target must be a release directly under deploy/releases.")
    manifest = json.loads((release / "manifest.json").read_text(encoding="utf-8"))
    files = manifest["files"]
    expected = {item["path"] for item in files}
    if len(expected) != len(files) or manifest["fileCount"] != len(files):
        raise ValueError("Duplicate manifest paths or incorrect file count.")
    for name in expected:
        parts = PurePosixPath(name)
        if parts.is_absolute() or ".." in parts.parts or "\\" in name or str(parts) != name or not parts.parts:
            raise ValueError(f"Unsafe release path: {name}")
    if ((release / "public").is_symlink()
            or any(path.is_symlink() for path in (release / "public").rglob("*"))):
        raise ValueError("Release contains symlinks.")
    actual = {path.relative_to(release / "public").as_posix() for path in (release / "public").rglob("*") if path.is_file()}
    if actual != expected:
        raise ValueError("Release file list does not match manifest.")
    for item in files:
        path = release / "public" / item["path"]
        if path.is_symlink() or path.stat().st_size != item["bytes"] or sha256(path) != item["sha256"]:
            raise ValueError(f"Release integrity check failed: {item['path']}")
    for item in manifest.get("runtimeFiles", []):
        if not allowed_runtime_path(item['path']):
            raise ValueError("Unexpected private runtime file")
        path = release / item["path"]
        if path.is_symlink() or path.stat().st_size != item["bytes"] or sha256(path) != item["sha256"]:
            raise ValueError("Private runtime integrity failure")
    return {"ok": True, "release": manifest["release"], "filesVerified": len(expected)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-archive", action="store_true")
    parser.add_argument("--verify", type=Path, help="Verify an existing release; do not package.")
    args = parser.parse_args()
    print(json.dumps(verify(args.verify) if args.verify else package(ROOT / "dist", not args.no_archive), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
