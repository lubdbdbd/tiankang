#!/usr/bin/env python3
"""Validate, version, and roll back local default-character place associations."""
from __future__ import annotations

import argparse
import copy
from datetime import datetime
import json
from pathlib import Path
import sys

from manage import (CatalogueError, CatalogueLock, DEFAULT_ROOT, ID_PATTERN,
                    atomic_json, canonical_hash, read_json, utc_now)


def live_path(root):
    return Path(root) / "public" / "character-presets.json"


def revision_path(root, revision):
    return Path(root) / "history" / "character-presets" / f"{revision:06d}.json"


def validate_document(root, document=None, require_visible=False):
    document = read_json(live_path(root)) if document is None else document
    if not isinstance(document, dict) or document.get("schemaVersion") not in (1, 2):
        raise CatalogueError("Character schemaVersion must be 1 or 2.")
    if isinstance(document.get("schemaVersion"), bool):
        raise CatalogueError("Character schemaVersion must be 1 or 2.")
    revision = document.get("revision", 1)
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
        raise CatalogueError("Character revision must be an integer >= 1.")
    if document["schemaVersion"] == 2 and "revision" not in document:
        raise CatalogueError("Character schemaVersion 2 requires revision.")
    if "updatedAt" in document or document["schemaVersion"] == 2:
        try:
            stamp = datetime.fromisoformat(document.get("updatedAt", "").replace("Z", "+00:00"))
            if stamp.utcoffset() is None:
                raise ValueError("timezone missing")
        except (ValueError, TypeError, AttributeError) as exc:
            raise CatalogueError("Character updatedAt must include an ISO 8601 timezone.") from exc
    characters = document.get("characters")
    if not isinstance(characters, list) or not characters:
        raise CatalogueError("characters must be a nonempty array.")
    buildings = read_json(Path(root) / "data" / "buildings.json")["buildings"]
    known_ids = {entry["id"] for entry in buildings}
    visible_ids = {entry["id"] for entry in buildings if entry.get("status") == "visible"}
    seen, linked, links, inactive_links = set(), 0, 0, 0
    for character in characters:
        if not isinstance(character, dict):
            raise CatalogueError("Each character must be an object.")
        identity = character.get("id")
        if not isinstance(identity, str) or not ID_PATTERN.fullmatch(identity) or identity in seen:
            raise CatalogueError(f"Invalid or duplicate character ID: {identity}")
        seen.add(identity)
        for field in ("name", "hint", "group", "source"):
            if not isinstance(character.get(field), str) or not character[field].strip():
                raise CatalogueError(f"{identity}.{field} must be nonempty text.")
        places = character.get("placeIds", [])
        if not isinstance(places, list) or any(not isinstance(place, str) for place in places):
            raise CatalogueError(f"{identity}.placeIds must be an array of IDs.")
        if len(places) != len(set(places)):
            raise CatalogueError(f"{identity}.placeIds contains duplicates.")
        if document["schemaVersion"] == 2 and not places:
            raise CatalogueError(f"{identity}.placeIds must link at least one place.")
        invalid = set(places) - (visible_ids if require_visible else known_ids)
        if invalid:
            requirement = "unknown or nonvisible" if require_visible else "unknown"
            raise CatalogueError(f"{identity} references {requirement} places: {', '.join(sorted(invalid))}")
        linked += bool(places)
        links += len(places)
        inactive_links += len(set(places) - visible_ids)
    return {"ok": True, "revision": revision, "characters": len(characters),
            "linkedCharacters": linked, "placeAssociations": links,
            "inactivePlaceAssociations": inactive_links,
            "sha256": canonical_hash(document)}


def read_record(root, revision):
    record = read_json(revision_path(root, revision))
    if (record.get("revision") != revision or
            record.get("sha256") != canonical_hash(record.get("snapshot"))):
        raise CatalogueError(f"Character revision {revision} checksum mismatch.")
    return record


def make_record(document, revision, event):
    return {"revision": revision, "sha256": canonical_hash(document),
            "event": event, "snapshot": document}


def mutate(root, action, expected_revision, mapping=None, target_revision=None,
           actor="local-agent", message="", lock_timeout=5.0):
    root = Path(root)
    with CatalogueLock(root, timeout=lock_timeout):
        current = read_json(live_path(root))
        summary = validate_document(root, current)
        revision = summary["revision"]
        if revision != expected_revision:
            raise CatalogueError(f"Revision conflict: expected {expected_revision}, current {revision}.")
        head_path = revision_path(root, revision)
        if head_path.exists() and read_record(root, revision)["sha256"] != canonical_hash(current):
            raise CatalogueError("Live character catalogue differs from its committed checksum.")
        if action == "link":
            expected_ids = {character["id"] for character in current["characters"]}
            if not isinstance(mapping, dict) or set(mapping) != expected_ids:
                raise CatalogueError("Mapping must contain exactly the current character IDs.")
            candidate = copy.deepcopy(current)
            for character in candidate["characters"]:
                character["placeIds"] = copy.deepcopy(mapping[character["id"]])
            candidate["schemaVersion"] = 2
            # Existing and historical links survive a place being hidden. A new
            # link command can only select places available to writers now.
            validate_document(root, dict(candidate, revision=revision,
                                         updatedAt=candidate.get("updatedAt", utc_now())),
                              require_visible=True)
        elif action == "rollback":
            if (not isinstance(target_revision, int) or isinstance(target_revision, bool)
                    or not 1 <= target_revision <= revision):
                raise CatalogueError("Rollback target must be an existing committed revision.")
            if target_revision == revision:
                return {"changed": False, **summary}
            candidate = copy.deepcopy(read_record(root, target_revision)["snapshot"])
            # A historical rollback can restore the original v1 catalogue.
            # That format predates place links and remains valid and supported.
        else:
            raise CatalogueError(f"Unknown character action: {action}")
        comparable = lambda value: {key: item for key, item in value.items() if key not in {"revision", "updatedAt"}}
        if comparable(candidate) == comparable(current):
            return {"changed": False, **summary}
        candidate["revision"] = revision + 1
        candidate["updatedAt"] = utc_now()
        validation = validate_document(root, candidate)
        event = {"action": action, "parentRevision": revision, "at": candidate["updatedAt"],
                 "actor": actor, "message": message}
        if action == "rollback":
            event["restoredRevision"] = target_revision
        if not head_path.exists():
            atomic_json(head_path, make_record(current, revision,
                {"action": "baseline", "parentRevision": None, "at": utc_now(),
                 "actor": actor, "message": "Snapshot before the first managed character change."}))
        atomic_json(revision_path(root, revision + 1), make_record(candidate, revision + 1, event))
        atomic_json(live_path(root), candidate)
        return {"changed": True, **validation, "event": event}


def history(root):
    current = read_json(live_path(root))
    summary = validate_document(root, current)
    head, records = summary["revision"], []
    for path in sorted((Path(root) / "history" / "character-presets").glob("*.json")):
        if path.stem.isdigit() and 1 <= int(path.stem) <= head:
            record = read_record(root, int(path.stem))
            records.append({key: record[key] for key in ("revision", "sha256", "event")})
    if not any(record["revision"] == head for record in records):
        records.append({"revision": head, "sha256": canonical_hash(current),
                        "event": {"action": "live-baseline"}})
    return {"currentRevision": head, "records": records}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    commands = parser.add_subparsers(dest="command", required=True)
    validate = commands.add_parser("validate")
    validate.add_argument("--file", type=Path)
    commands.add_parser("history")
    for action in ("link", "rollback"):
        command = commands.add_parser(action)
        command.add_argument("--expected-revision", required=True, type=int)
        command.add_argument("--actor", default="local-agent")
        command.add_argument("--message", default="")
        command.add_argument("--lock-timeout", type=float, default=5.0)
        if action == "link":
            command.add_argument("--file", type=Path, required=True,
                                 help="JSON object of every character ID to its place ID array")
        else:
            command.add_argument("revision", type=int)
    args = parser.parse_args(argv)
    try:
        if args.command == "validate":
            output = validate_document(args.root, read_json(args.file) if args.file else None)
        elif args.command == "history":
            output = history(args.root)
        else:
            output = mutate(args.root, args.command, args.expected_revision,
                mapping=read_json(args.file) if args.command == "link" else None,
                target_revision=args.revision if args.command == "rollback" else None,
                actor=args.actor, message=args.message, lock_timeout=max(0, args.lock_timeout))
        print(json.dumps(output, ensure_ascii=False, indent=2, allow_nan=False))
        return 0
    except (CatalogueError, OSError, ValueError, KeyError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
