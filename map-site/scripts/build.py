#!/usr/bin/env python3
"""Validate and stage a public-only static build; no npm dependencies required."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import sys
import uuid

from manage import CatalogueError, CatalogueLock, DEFAULT_ROOT, PUBLIC_DATA_FILENAMES, atomic_json, canonical_hash, read_json, validate_document
from manage_character_presets import validate_document as validate_character_presets

PUBLIC_DOC = "AGENT-UPDATES.md"
RESERVED_OUTPUTS = {"public", "data", "sources", "history", "scripts", "tests", "docs", "node_modules"}


def discard_generated(path, root):
    """Only remove a checked, generated direct child of the selected site root."""
    root, path = Path(root).resolve(), Path(path).resolve()
    if path.parent != root or not (path.name.startswith(".build-stage-") or path.name.startswith(".build-backup-")):
        raise CatalogueError(f"Refusing to delete a non-generated build path: {path}")
    if path.exists():
        shutil.rmtree(path)


def copy_public(public, stage):
    count, size = 0, 0
    for path in public.rglob("*"):
        relative = path.relative_to(public)
        if any(part.startswith(".") for part in relative.parts):
            continue
        if path.is_symlink():
            raise CatalogueError(f"Public assets cannot be symlinks: {relative}")
        if path.is_dir():
            continue
        if not path.is_file():
            raise CatalogueError(f"Unsupported public asset: {relative}")
        if relative.parts[0] in RESERVED_OUTPUTS:
            raise CatalogueError(f"Reserved directory under public/: {relative.parts[0]}")
        destination = stage / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, destination)
        count += 1
        size += path.stat().st_size
    return count, size


def build(root=DEFAULT_ROOT, output=None, strict_locations=False):
    root = Path(root).resolve()
    output = (root / "dist") if output is None else Path(output).resolve()
    if output.parent != root or output.name in RESERVED_OUTPUTS or output.name.startswith("."):
        raise CatalogueError("Build output must be a nonreserved direct child of map-site (default: dist).")
    if output.is_symlink():
        raise CatalogueError("Build output cannot be a symlink.")
    with CatalogueLock(root):
        data_snapshot = {name: read_json(root / "data" / name) for name in PUBLIC_DATA_FILENAMES}
        summary = validate_document(root, data_snapshot["buildings.json"], strict_locations=strict_locations)
        if (root / 'public' / 'character-presets.json').is_file():
            validate_character_presets(root)
    if not (root / "public" / "index.html").is_file():
        raise CatalogueError("Missing public/index.html.")
    if not (root / "docs" / PUBLIC_DOC).is_file():
        raise CatalogueError(f"Missing docs/{PUBLIC_DOC}.")
    stage = root / f".build-stage-{uuid.uuid4().hex}"
    backup = root / f".build-backup-{uuid.uuid4().hex}"
    stage.mkdir()
    replaced = False
    try:
        count, size = copy_public(root / "public", stage)
        if (stage / 'play.html').is_file():
            size += (stage / 'play.html').stat().st_size - (stage / 'index.html').stat().st_size
            shutil.copyfile(stage / 'play.html', stage / 'index.html')
        (stage / "data").mkdir()
        hashes = {}
        for filename in PUBLIC_DATA_FILENAMES:
            atomic_json(stage / "data" / filename, data_snapshot[filename])
            hashes[filename] = canonical_hash(data_snapshot[filename])
        vector_source=root/'data/map-vectors.json'
        if vector_source.is_file():
            vectors=read_json(vector_source)
            if vectors.get('schemaVersion')!=1 or not isinstance(vectors.get('objects'),list):
                raise ValueError('Invalid vector map source')
            atomic_json(stage/'data/map-vectors.json',vectors)
            hashes['map-vectors.json']=canonical_hash(vectors)
        (stage / "docs").mkdir()
        shutil.copy2(root / "docs" / PUBLIC_DOC, stage / "docs" / PUBLIC_DOC)
        info = {"builtAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                "revision": summary["revision"], "entries": summary["entries"], "buildings": summary["buildings"],
                "positioned": summary["positioned"], "publicFiles": count, "publicBytes": size,
                "dataSha256": hashes}
        atomic_json(stage / "build-info.json", info)
        if output.exists():
            output.rename(backup)
            replaced = True
        try:
            stage.rename(output)
        except OSError:
            if replaced:
                backup.rename(output)
            raise
        if replaced:
            discard_generated(backup, root)
        return {"ok": True, "output": str(output), **info, "warnings": summary["warnings"]}
    finally:
        discard_generated(stage, root)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--strict-locations", action="store_true")
    args = parser.parse_args(argv)
    try:
        print(json.dumps(build(args.root, args.output, args.strict_locations), ensure_ascii=False, indent=2))
        return 0
    except (CatalogueError, OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
