#!/usr/bin/env python3
"""Validated local-only changes to the map catalogue; no network write API."""
from __future__ import annotations

import argparse
import copy
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import sys
import tempfile
import time
from urllib.parse import unquote, urlsplit

DEFAULT_ROOT = Path(__file__).resolve().parents[1]
PUBLIC_DATA_FILENAMES = ("map.json", "buildings.json")
REQUIRED_BUILDING_FIELDS = {
    "id", "name", "section", "description", "photos", "source", "position",
    "bounds", "status", "labelMode", "locationEvidence",
}
OPTIONAL_BUILDING_FIELDS = {"kind", "focusBounds", "anchors", "parentId", "region", "level",
                            "ordinal", "number", "sourceHeading", "sourceSnapshot", "aliases", "tags"}
ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,95}$")


class CatalogueError(Exception):
    pass


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise CatalogueError(f"Cannot read JSON {path}: {exc}") from exc


def canonical_hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def atomic_json(path, value):
    """Write in the target directory, flush, then atomically replace one file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        if os.name != "nt":
            directory_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class CatalogueLock:
    """OS advisory lock: released automatically even if a writer crashes."""
    def __init__(self, root, timeout=5.0):
        self.path = Path(root) / ".manage.lock"
        self.timeout = timeout
        self.stream = None

    def __enter__(self):
        self.stream = self.path.open("a+b")
        self.stream.seek(0, os.SEEK_END)
        if self.stream.tell() == 0:
            self.stream.write(b"\0")
            self.stream.flush()
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                self.stream.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(self.stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self.stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except OSError as exc:
                if time.monotonic() >= deadline:
                    self.stream.close()
                    self.stream = None
                    raise CatalogueError("Another catalogue writer holds the lock; retry after it finishes.") from exc
                time.sleep(min(0.05, max(0.001, deadline - time.monotonic())))

    def __exit__(self, *_):
        if self.stream is not None:
            self.stream.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.stream.fileno(), fcntl.LOCK_UN)
            self.stream.close()


def is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def local_photo_path(root, src):
    if not isinstance(src, str) or not src:
        raise CatalogueError("photo.src must be a nonempty local URL path.")
    try:
        parsed = urlsplit(src)
    except ValueError as exc:
        raise CatalogueError(f"Invalid photo URL path: {src}") from exc
    if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment:
        raise CatalogueError(f"photo.src must be local, without a query or fragment: {src}")
    decoded = unquote(parsed.path)
    parts = decoded.lstrip("/").split("/")
    if "\\" in decoded or "\0" in decoded or any(part in ("", ".", "..") or part.startswith(".") for part in parts):
        raise CatalogueError(f"Unsafe photo path: {src}")
    public = (Path(root) / "public").resolve()
    path = public.joinpath(*PurePosixPath(decoded.lstrip("/")).parts).resolve()
    if not path.is_relative_to(public) or not path.is_file():
        raise CatalogueError(f"Photo does not exist inside public/: {src}")
    if path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".avif", ".svg", ".bmp", ".ico"}:
        raise CatalogueError(f"Unsupported browser image format: {src}")
    return path


def validate_document(root, document=None, strict_locations=False):
    root = Path(root)
    document = read_json(root / "data" / "buildings.json") if document is None else document
    map_data = read_json(root / "data" / "map.json")
    errors, warnings = [], []
    if not isinstance(map_data, dict):
        raise CatalogueError("data/map.json must be an object.")
    width, height = map_data.get("width"), map_data.get("height")
    if not all(is_number(n) and n > 0 for n in (width, height)):
        raise CatalogueError("data/map.json must have positive finite width and height.")
    if not isinstance(document, dict):
        raise CatalogueError("The catalogue must be an object.")
    if document.get("schemaVersion") != 1 or isinstance(document.get("schemaVersion"), bool):
        errors.append("schemaVersion must be 1.")
    revision = document.get("revision")
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
        errors.append("revision must be an integer >= 1.")
    try:
        stamp = datetime.fromisoformat(document.get("updatedAt", "").replace("Z", "+00:00"))
        if stamp.utcoffset() is None:
            raise ValueError("timezone missing")
    except (ValueError, TypeError, AttributeError):
        errors.append("updatedAt must be an ISO 8601 timestamp with a timezone.")
    buildings = document.get("buildings")
    if not isinstance(buildings, list):
        raise CatalogueError("buildings must be an array.")
    ids, unmatched, counts = set(), [], {"visible": 0, "hidden": 0, "destroyed": 0}
    kinds = {"building": 0, "area": 0, "region": 0, "district": 0}
    photo_paths, variant_paths = set(), set()
    entry_photos, positioned, anchor_count, overview_count = 0, 0, 0, 0

    def check_position(value, prefix, nullable=True):
        if value is None and nullable:
            return
        if not isinstance(value, dict) or not all(is_number(value.get(k)) for k in ("x", "y")):
            errors.append(f"{prefix} must be {'null or ' if nullable else ''}an object with finite x and y.")
        elif not (0 <= value["x"] <= width and 0 <= value["y"] <= height):
            errors.append(f"{prefix} is outside the {width} x {height} map.")

    def check_bounds(value, prefix):
        if value is None:
            return
        if not isinstance(value, list) or len(value) != 4 or not all(is_number(v) for v in value):
            errors.append(f"{prefix} must be null or [x0, y0, x1, y1].")
        elif not (0 <= value[0] < value[2] <= width and 0 <= value[1] < value[3] <= height):
            errors.append(f"{prefix} is empty, reversed, or outside the map.")

    def check_photo(photo, prefix):
        if not isinstance(photo, dict):
            errors.append(f"{prefix} must be an object.")
            return
        if not isinstance(photo.get("source"), (str, dict)) or not photo.get("source"):
            errors.append(f"{prefix}.source must identify the original image source.")
        for key in ("src", "thumbSrc", "displaySrc"):
            if key != "src" and key not in photo:
                continue
            try:
                path = local_photo_path(root, photo.get(key))
                (photo_paths if key == "src" else variant_paths).add(str(path))
            except CatalogueError as exc:
                errors.append(f"{prefix}.{key}: {exc}")

    for index, building in enumerate(buildings):
        prefix = f"buildings[{index}]"
        if not isinstance(building, dict):
            errors.append(f"{prefix} must be an object.")
            continue
        missing = sorted(REQUIRED_BUILDING_FIELDS - building.keys())
        if missing:
            errors.append(f"{prefix} is missing fields: {', '.join(missing)}")
        identity = building.get("id")
        if not isinstance(identity, str) or not ID_PATTERN.fullmatch(identity):
            errors.append(f"{prefix}.id must match {ID_PATTERN.pattern}")
        elif identity in ids:
            errors.append(f"Duplicate building ID: {identity}")
        else:
            ids.add(identity)
            prefix = identity
        for key in ("name", "section", "description"):
            if not isinstance(building.get(key), str):
                errors.append(f"{prefix}.{key} must be a string.")
        if isinstance(building.get("name"), str) and not building["name"].strip():
            errors.append(f"{prefix}.name must not be empty.")
        if building.get("description") == "":
            warnings.append(f"{prefix}: description is empty; check its original source.")
        if not isinstance(building.get("source"), (str, dict)) or not building.get("source"):
            errors.append(f"{prefix}.source must identify the original source (string or object).")
        if not isinstance(building.get("locationEvidence"), dict):
            errors.append(f"{prefix}.locationEvidence must be an object.")
        kind = building.get("kind", "building")
        if isinstance(kind, str) and kind in kinds:
            kinds[kind] += 1
        else:
            errors.append(f"{prefix}.kind must be building, area, region, or district.")
        status = building.get("status")
        if isinstance(status, str) and status in counts:
            counts[status] += 1
        else:
            errors.append(f"{prefix}.status must be visible, hidden, or destroyed.")
        if building.get("labelMode") not in ("base", "overlay", "none"):
            errors.append(f"{prefix}.labelMode must be base, overlay, or none.")
        position = building.get("position")
        if position is None:
            if kind in ("region", "district"):
                overview_count += 1
            else:
                unmatched.append(identity or f"index-{index}")
        else:
            positioned += 1
        check_position(position, f"{prefix}.position")
        for key in ("bounds", "focusBounds"):
            check_bounds(building.get(key), f"{prefix}.{key}")
        anchors = building.get("anchors")
        if anchors is not None:
            if not isinstance(anchors, list):
                errors.append(f"{prefix}.anchors must be null or an array.")
            else:
                anchor_keys = set()
                for anchor_index, anchor in enumerate(anchors):
                    anchor_prefix = f"{prefix}.anchors[{anchor_index}]"
                    if not isinstance(anchor, dict):
                        errors.append(f"{anchor_prefix} must be an object.")
                        continue
                    key = anchor.get("key")
                    if not isinstance(key, str) or not key:
                        errors.append(f"{anchor_prefix}.key must be a nonempty stable key.")
                    elif key in anchor_keys:
                        errors.append(f"{anchor_prefix}.key duplicates another anchor: {key}")
                    else:
                        anchor_keys.add(key)
                    check_position(anchor.get("position"), f"{anchor_prefix}.position", nullable=False)
                    for key in ("bounds", "labelBounds"):
                        check_bounds(anchor.get(key), f"{anchor_prefix}.{key}")
                    anchor_count += 1
        media = building.get("photos")
        if not isinstance(media, list):
            errors.append(f"{prefix}.photos must be an array.")
        else:
            if not media:
                warnings.append(f"{prefix}: no photos; check its original source.")
            entry_photos += len(media)
            for photo_index, photo in enumerate(media):
                check_photo(photo, f"{prefix}.photos[{photo_index}]")
    reference_maps = document.get("referenceMaps", [])
    if not isinstance(reference_maps, list):
        errors.append("referenceMaps must be an array.")
        reference_maps = []
    for reference_index, photo in enumerate(reference_maps):
        check_photo(photo, f"referenceMaps[{reference_index}]")
    if unmatched:
        message = f"{len(unmatched)} physical sites have no verified map position: {', '.join(unmatched)}"
        (errors if strict_locations else warnings).append(message)
    # Reject nonstandard NaN/Infinity even in optional, preserved metadata.
    try:
        canonical_hash(document)
    except (TypeError, ValueError) as exc:
        errors.append(f"The catalogue must contain only standard JSON values: {exc}")
    if errors:
        raise CatalogueError("Validation failed:\n" + "\n".join(f"- {item}" for item in errors))
    return {"valid": True, "revision": revision, "entries": len(buildings), "buildings": kinds["building"],
            "areas": kinds["area"], "regions": kinds["region"], "districts": kinds["district"],
            "photos": len(photo_paths), "entryPhotoReferences": entry_photos, "referenceMaps": len(reference_maps),
            "imageVariants": len(variant_paths), "anchors": anchor_count,
            "positioned": positioned, "regionOverviewsWithoutPoint": overview_count, "unmatchedIds": unmatched,
            "statuses": counts, "map": {"width": width, "height": height}, "warnings": warnings}


def revision_path(root, revision):
    return Path(root) / "history" / "revisions" / f"{revision:08d}.json"


def read_record(root, revision):
    record = read_json(revision_path(root, revision))
    if (not isinstance(record, dict) or record.get("revision") != revision
            or not isinstance(record.get("snapshot"), dict)
            or record["snapshot"].get("revision") != revision
            or not isinstance(record.get("event"), dict)
            or record.get("sha256") != canonical_hash(record["snapshot"])):
        raise CatalogueError(f"History record {revision} is damaged or its checksum does not match.")
    return record


def make_record(document, event):
    return {"revision": document["revision"], "sha256": canonical_hash(document),
            "event": event, "snapshot": document}


def mutate(root, action, expected_revision, *, identity=None, payload=None, hard=False,
           target_revision=None, actor="local-agent", message="", lock_timeout=5.0):
    root = Path(root).resolve()
    with CatalogueLock(root, timeout=lock_timeout):
        current = read_json(root / "data" / "buildings.json")
        validate_document(root, current)
        if current["revision"] != expected_revision:
            raise CatalogueError(f"Revision conflict: expected {expected_revision}, current is {current['revision']}. Read again before retrying.")
        head_path = revision_path(root, current["revision"])
        if head_path.exists() and read_record(root, current["revision"])["sha256"] != canonical_hash(current):
            raise CatalogueError("The live catalogue was edited outside manage.py; its recorded revision checksum differs. Restore the live file from history before continuing.")
        candidate = copy.deepcopy(current)
        index = next((i for i, item in enumerate(candidate["buildings"]) if item["id"] == identity), None)
        if action == "add":
            if not isinstance(payload, dict):
                raise CatalogueError("The add file must contain one complete building object.")
            if any(item["id"] == payload.get("id") for item in candidate["buildings"]):
                raise CatalogueError(f"Building ID already exists: {payload.get('id')}")
            candidate["buildings"].append(copy.deepcopy(payload))
            identity = payload.get("id")
        elif action in ("update", "delete"):
            if index is None:
                raise CatalogueError(f"Unknown building ID: {identity}")
            if action == "update":
                if not isinstance(payload, dict) or not payload:
                    raise CatalogueError("The update file must contain a nonempty object of building fields to replace.")
                if "id" in payload and payload["id"] != identity:
                    raise CatalogueError("Stable IDs cannot be changed by update.")
                unknown = payload.keys() - (REQUIRED_BUILDING_FIELDS | OPTIONAL_BUILDING_FIELDS | candidate["buildings"][index].keys())
                if unknown:
                    raise CatalogueError(f"Unknown update fields: {', '.join(sorted(unknown))}")
                candidate["buildings"][index].update(copy.deepcopy(payload))
            elif hard:
                del candidate["buildings"][index]
            else:
                candidate["buildings"][index]["status"] = "hidden"
        elif action == "rollback":
            if target_revision == current["revision"]:
                return {"changed": False, "revision": current["revision"], "reason": "Already at this revision."}
            if target_revision is None or not 1 <= target_revision <= current["revision"]:
                raise CatalogueError("Rollback target must be an existing earlier committed revision.")
            candidate = copy.deepcopy(read_record(root, target_revision)["snapshot"])
        else:
            raise CatalogueError(f"Unknown mutation: {action}")
        if candidate == current:
            return {"changed": False, "revision": current["revision"], "id": identity}
        candidate["revision"] = current["revision"] + 1
        candidate["updatedAt"] = utc_now()
        summary = validate_document(root, candidate)
        event = {"action": action, "id": identity, "parentRevision": current["revision"],
                 "at": candidate["updatedAt"], "actor": actor, "message": message}
        if action == "delete":
            event["mode"] = "hard" if hard else "soft"
        if action == "rollback":
            event["restoredRevision"] = target_revision
        # A revision record contains snapshot and event in one atomic file. The
        # live catalogue is the commit pointer; records above it are uncommitted.
        if not head_path.exists():
            atomic_json(head_path, make_record(current, {"action": "baseline", "parentRevision": None,
                        "at": utc_now(), "actor": actor, "message": "Snapshot before the first managed change."}))
        atomic_json(revision_path(root, candidate["revision"]), make_record(candidate, event))
        atomic_json(root / "data" / "buildings.json", candidate)
        return {"changed": True, "revision": candidate["revision"], "id": identity,
                "event": event, "validation": summary}


def history(root):
    current = read_json(Path(root) / "data" / "buildings.json")
    head = current["revision"]
    records = []
    for path in sorted((Path(root) / "history" / "revisions").glob("*.json")):
        if not path.stem.isdigit() or int(path.stem) > head:
            continue
        record = read_record(root, int(path.stem))
        records.append({"revision": record["revision"], "sha256": record["sha256"],
                        "event": record["event"], "archived": True})
    if not any(record["revision"] == head for record in records):
        records.append({"revision": head, "sha256": canonical_hash(current), "archived": False,
                        "event": {"action": "live-baseline", "at": current["updatedAt"]}})
    return {"currentRevision": head, "records": records}


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--root", type=Path, default=DEFAULT_ROOT, help="Map-site directory (default: this project)")
    commands = result.add_subparsers(dest="command", required=True)
    validate = commands.add_parser("validate", help="Validate catalogue, coordinates, and local image files")
    validate.add_argument("--file", type=Path, help="Validate an alternative whole catalogue without writing it")
    validate.add_argument("--strict-locations", action="store_true", help="Fail if a physical site is unpositioned; region/district overviews are exempt")
    listing = commands.add_parser("list", help="List stable IDs and current positions")
    listing.add_argument("--section")
    listing.add_argument("--status", choices=("visible", "hidden", "destroyed"))
    listing.add_argument("--unmatched", action="store_true")
    commands.add_parser("show", help="Show one complete building").add_argument("id")
    commands.add_parser("history", help="Show committed revision events")
    for action in ("add", "update", "delete", "rollback"):
        command = commands.add_parser(action)
        if action in ("update", "delete"):
            command.add_argument("id")
        if action in ("add", "update"):
            command.add_argument("--file", type=Path, required=True)
        if action == "delete":
            command.add_argument("--hard", action="store_true", help="Remove the record; default only sets status=hidden")
        if action == "rollback":
            command.add_argument("revision", type=int)
        command.add_argument("--expected-revision", type=int, required=True, help="Revision read before preparing this change")
        command.add_argument("--actor", default="local-agent")
        command.add_argument("--message", default="")
        command.add_argument("--lock-timeout", type=float, default=5.0)
    return result


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        root = args.root.resolve()
        if args.command == "validate":
            output = validate_document(root, read_json(args.file) if args.file else None, args.strict_locations)
        elif args.command == "history":
            output = history(root)
        elif args.command in ("list", "show"):
            document = read_json(root / "data" / "buildings.json")
            validate_document(root, document)
            if args.command == "show":
                building = next((b for b in document["buildings"] if b["id"] == args.id), None)
                if building is None:
                    raise CatalogueError(f"Unknown building ID: {args.id}")
                output = {"revision": document["revision"], "building": building}
            else:
                selected = [b for b in document["buildings"] if (args.section is None or b["section"] == args.section)
                            and (args.status is None or b["status"] == args.status)
                            and (not args.unmatched or b["position"] is None)]
                output = {"revision": document["revision"], "count": len(selected), "buildings": [
                    {k: b[k] for k in ("id", "name", "section", "position", "status", "labelMode")} for b in selected]}
        else:
            output = mutate(root, args.command, args.expected_revision,
                            identity=getattr(args, "id", None), payload=read_json(args.file) if hasattr(args, "file") else None,
                            hard=getattr(args, "hard", False), target_revision=getattr(args, "revision", None),
                            actor=args.actor, message=args.message, lock_timeout=max(0, args.lock_timeout))
        print(json.dumps(output, ensure_ascii=False, indent=2, allow_nan=False))
        return 0
    except (CatalogueError, OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
