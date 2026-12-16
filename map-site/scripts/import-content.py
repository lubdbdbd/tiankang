"""Import the fetched Notion map snapshot without mutating the source or images.

Run from map-site or its parent: python map-site/scripts/import-content.py
Downloads are a separate, explicit preparation step; see image-sources.json.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

SITE = Path(__file__).resolve().parents[1]
ROOT = SITE.parent
PAGE_URL = "https://app.notion.com/p/3f6afa1249398063b8d7c124bd8fd464"
IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")
HEADING_RE = re.compile(r"^(#{1,6}) +(.+)$", re.M)


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def image_name(reference):
    return parse_qs(urlparse(reference).query).get("name", [""])[0]


def main():
    fetched = load(SITE / "sources/map-current.json")
    text = fetched["text"].split("<content>\n", 1)[1].rsplit("</content>", 1)[0]
    previous = (ROOT / ".work/revision4/after-final.md").read_text(encoding="utf-8-sig")
    previous_references = {m[1] for m in IMAGE_RE.findall(previous)}
    inventory = {row["file"]: row for row in load(ROOT / ".work/image-inventory-final.json")}
    jobs = load(ROOT / ".work/jobs.json")
    replacement_check = load(ROOT / ".work/revision4/verification-final.json")
    registry_path = SITE / "sources/content-id-registry.json"
    registry = load(registry_path).get("entries", []) if registry_path.is_file() else []
    by_name = {row["name"]: row for row in registry}
    by_reference = {ref: row for row in registry for ref in row["photoReferences"]}
    next_id = max([int(row["id"].split("-")[-1]) for row in registry], default=0) + 1
    used_ids = set()
    headings = list(HEADING_RE.finditer(text))
    stack = []
    entries, sources, issues, changed_local, maps = [], [], [], [], []
    image_occurrences = 0

    def photo(reference, owner, role):
        nonlocal image_occurrences
        image_occurrences += 1
        original_name = image_name(reference)
        numeric = re.fullmatch(r"\d{3}\.png", original_name)
        if numeric:
            basename = original_name
        elif original_name == "内城.png":
            basename = "001-current.png"
        else:
            basename = "notion-" + urlparse(reference).netloc + ".png"
        destination = SITE / "public/photos" / basename
        local = ROOT / "images" / original_name if numeric else None
        evidence = []
        state = "missing"
        if local is not None and local.is_file():
            actual = sha256(local)
            expected = inventory.get(original_name, {}).get("sha256")
            if reference in previous_references and actual == expected:
                destination.parent.mkdir(parents=True, exist_ok=True)
                if not destination.is_file() or sha256(destination) != actual:
                    shutil.copy2(local, destination)
                evidence = ["Exact stable URI occurs in .work/revision4/after-final.md", ".work/image-inventory-final.json SHA-256 equals current local file"]
                state = "verified-local-copy"
            else:
                changed_local.append({"file": str(local.relative_to(ROOT)), "sha256": actual, "expected": expected, "stableReferenceKnown": reference in previous_references})
        if destination.is_file():
            state = state if state == "verified-local-copy" else "downloaded"
            digest, size = sha256(destination), destination.stat().st_size
        else:
            digest, size = None, None
        result = {"src": "/photos/" + basename, "source": reference, "role": role, "alt": owner or "天康原始地图"}
        thumbnail = SITE / "public/photos/thumbs" / (Path(basename).stem + ".webp")
        if thumbnail.is_file():
            result["thumbSrc"] = "/photos/thumbs/" + thumbnail.name
        display = SITE / "public/photos/display" / (Path(basename).stem + ".webp")
        if display.is_file():
            result["displaySrc"] = "/photos/display/" + display.name
        sources.append({"entryId": owner, "role": role, "reference": reference, "originalName": original_name, "path": result["src"], "status": state, "sha256": digest, "bytes": size, "evidence": evidence})
        return result

    # Images before the first heading are independent map documents.
    for alt, reference in IMAGE_RE.findall(text[:headings[0].start()]):
        item = photo(reference, None, "reference-map")
        maps.append({"name": image_name(reference), **item})

    for i, heading in enumerate(headings):
        ordinal = i + 1
        title = heading[2].strip()
        number_match = re.match(r"^(\d+(?:\.\d+)*\.?)[ \t]*(.*)$", title)
        number = number_match[1].rstrip(".") if number_match else None
        name = number_match[2].strip() if number_match else title
        level = len(heading[1])
        body = text[heading.end():headings[i+1].start() if i+1 < len(headings) else len(text)]
        references = [row[1] for row in IMAGE_RE.findall(body)]
        previous_identity = next((by_reference[r] for r in references if r in by_reference), None) or by_name.get(name)
        if previous_identity:
            stable_id = previous_identity["id"]
        else:
            stable_id = f"tk-{next_id:03d}"
            next_id += 1
            previous_identity = {"id": stable_id, "name": name, "photoReferences": references, "ordinalFirstImported": ordinal}
            registry.append(previous_identity)
        if stable_id in used_ids:
            raise ValueError(f"Ambiguous source identity: {name}: {stable_id}")
        used_ids.add(stable_id)
        previous_identity.update(name=name, photoReferences=references)
        # Keep Notion's numbering, spelling, paragraphs, and details verbatim.
        description = IMAGE_RE.sub("", body).replace("<empty-block/>", "").strip()
        while stack and stack[-1]["level"] >= level:
            stack.pop()
        parent = stack[-1] if stack else None
        top_region = next((p["name"] for p in stack if p["level"] == 1), name if level == 1 else None)
        district = next((p["name"] for p in reversed(stack) if p["kind"] == "district"), None)
        kind = "region" if level == 1 else "district" if level == 2 and number and number.startswith("2.") else "area" if name in {"中央行政区", "中央公园", "集中安置区", "天地仁义四门", "奶龙活动区", "奶蛙活动区", "东楼商圈", "西楼商圈", "外天门商圈&外天门大街", "内天门大街", "红梅街", "义门外大街", "樱文公园", "天依高尔夫球场", "瑞鹤北岸"} else "building"
        entry = {"id": stable_id, "ordinal": ordinal, "number": number, "name": name, "kind": kind, "level": level, "parentId": parent["id"] if parent else None, "section": district or top_region or name, "region": top_region, "description": description, "source": PAGE_URL, "sourceHeading": heading[0], "sourceSnapshot": "sources/map-current.json", "coordinates": None, "photos": []}
        # Numbered illustrations are photos. Non-numeric district maps remain maps.
        for alt, reference in IMAGE_RE.findall(body):
            original_name = image_name(reference)
            role = "photo" if re.fullmatch(r"\d{3}\.png", original_name) or original_name == "内城.png" else "reference-image" if ordinal == 115 else "reference-map"
            item = photo(reference, entry["id"], role)
            item["alt"] = name + (" · 原图" if role != "photo" else "")
            entry["photos"].append(item)
            if role == "reference-map":
                maps.append({"name": name, "entryId": entry["id"], **item})
        if not entry["photos"]:
            issues.append({"id": entry["id"], "type": "missing-image"})
        if ordinal <= len(jobs):
            original = jobs[i]
            if name != original["name"]:
                issues.append({"id": entry["id"], "type": "name-difference-from-jobs", "current": name, "previous": original["name"]})
        entries.append(entry)
        stack.append(entry)

    missing = [s for s in sources if s["status"] == "missing"]
    numbers = Counter(e["number"] for e in entries)
    all_references = [m[1] for m in IMAGE_RE.findall(text)]
    counts = {"entries": len(entries), "kinds": dict(Counter(e["kind"] for e in entries)), "imageBlocks": image_occurrences, "uniqueImageReferences": len(set(all_references)), "photos": sum(s["role"] == "photo" for s in sources), "originalMaps": sum(s["role"] == "reference-map" for s in sources), "additionalReferenceImages": sum(s["role"] == "reference-image" for s in sources), "verifiedLocalCopies": sum(s["status"] == "verified-local-copy" for s in sources), "downloaded": sum(s["status"] == "downloaded" for s in sources), "missing": len(missing), "detailsBlocks": sum(e["description"].count("<details>") for e in entries)}
    metadata = {"schemaVersion": 1, "source": PAGE_URL, "sourceLastEditedAt": fetched.get("page_last_edited_at"), "sourceSha256": sha256(SITE / "sources/map-current.json"), "importedAt": datetime.now(timezone.utc).isoformat(), "counts": counts}
    introduction = IMAGE_RE.sub("", text[:headings[0].start()]).replace("<table_of_contents/>", "").strip()
    save(SITE / "data/content.json", {**metadata, "introduction": introduction, "entries": entries, "maps": maps})
    save(registry_path, {"schemaVersion": 1, "source": PAGE_URL, "entries": registry, "matchingPolicy": "Reuse stable ID by exact image reference, then exact name. If both name and images change together, review content-id-registry.json before import. IDs are never reused."})
    save(SITE / "sources/image-sources.json", {**metadata, "images": sources})
    save(SITE / "sources/content-audit.json", {**metadata, "allCurrentReferencesMatchRevision4Snapshot": all(r in previous_references for r in all_references), "missingImages": missing, "changedLocalImages": changed_local, "issues": issues, "sourceNumberDuplicates": [{"number": n, "entries": [e["id"] for e in entries if e["number"] == n]} for n, count in numbers.items() if count > 1], "latestReplacements": replacement_check, "unlocatedEntries": [{"id": e["id"], "name": e["name"], "kind": e["kind"]} for e in entries], "locationStatus": "Coordinates are deliberately null; hotspot localization is a separate PSD-based reconciliation task.", "sourceTextPreserved": True})
    save(SITE / "sources/section-overview.json", {**metadata, "classificationNote": "kind is a display classification; area/building categories are not claims that each entry is a single structure. parentId follows actual Notion heading depth; source numbering and spelling are retained.", "regions": [{"id": e["id"], "name": e["name"], "entryCount": sum(row["region"] == e["name"] for row in entries)} for e in entries if e["kind"] == "region"], "sections": [{"name": section, "entries": [{"id": e["id"], "ordinal": e["ordinal"], "name": e["name"], "kind": e["kind"], "photos": len(e["photos"])} for e in entries if e["section"] == section]} for section in dict.fromkeys(e["section"] for e in entries)], "missingMaps": [s for s in missing if s["role"] == "reference-map"], "sourceStructureNotes": [{"id": "tk-062", "note": "Notion uses a fourth-level heading for 2.4.2, so the source parent is tk-056; this is not silently repaired."}, {"id": "tk-001", "note": "Source text says ten administrative districts, while the current middle-city page enumerates twelve. Original text retained."}]})
    print(json.dumps(counts, ensure_ascii=True))


if __name__ == "__main__":
    main()
