#!/usr/bin/env python3
"""Read the original PSD without modifying it; export metadata and PNG tiles.

Run from any directory: python map-site/scripts/convert_map.py
Dependencies can be installed privately with:
python -m pip install --target map-site/.python-deps -r map-site/scripts/requirements-map.txt
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import io
import json
import math
from pathlib import Path
import struct
import sys
from datetime import datetime, timezone

SITE = Path(__file__).resolve().parents[1]
PRIVATE_DEPS = SITE / ".python-deps"
if PRIVATE_DEPS.exists():
    sys.path.insert(0, str(PRIVATE_DEPS))

from PIL import Image, ImageChops, ImageCms  # noqa: E402
from psd_tools import PSDImage  # noqa: E402

Image.MAX_IMAGE_PIXELS = None  # The explicitly chosen local source is trusted.


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def extract_layers(source: Path, fingerprint: str) -> dict:
    psd = PSDImage.open(source)
    rows = []

    def visit(group, ancestors=(), parent_visible=True):
        for order, layer in enumerate(group):
            path = (*ancestors, layer.name)
            visible = bool(layer.visible)
            effective = parent_visible and visible and layer.opacity > 0
            bbox = [int(value) for value in layer.bbox]
            row = {
                "id": f"psd-{layer.layer_id}" if layer.layer_id >= 0 else f"path-{len(rows)}",
                "layerId": layer.layer_id,
                "name": layer.name,
                "path": list(path),
                "orderInParent": order,
                "kind": layer.kind,
                "bbox": bbox,
                "center": [(bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2],
                "visible": visible,
                "effectiveVisible": effective,
                "opacity": layer.opacity,
                "blendMode": str(layer.blend_mode.value.decode("ascii", errors="replace")),
            }
            if layer.kind == "type":
                row["text"] = layer.text
                row["textNormalized"] = layer.text.replace("\r", "\n").strip()
                row["transform"] = list(layer.transform)
            rows.append(row)
            if layer.is_group():
                visit(layer, path, effective)

    visit(psd)
    text_rows = [row for row in rows if row["kind"] == "type"]
    return {
        "schemaVersion": 1,
        "source": source.name,
        "sourceSha256": fingerprint,
        "width": psd.width,
        "height": psd.height,
        "coordinateSystem": "PSD document pixels; origin at upper left; bbox = [left, top, right, bottom]",
        "statistics": {
            "allLayers": len(rows),
            "groups": sum(row["kind"] == "group" for row in rows),
            "textLayers": len(text_rows),
            "nonemptyTextLayers": sum(bool(row["textNormalized"]) for row in text_rows),
            "visibleTextLayers": sum(row["effectiveVisible"] for row in text_rows),
            "layerKinds": {kind: sum(row["kind"] == kind for row in rows) for kind in sorted({row["kind"] for row in rows})},
        },
        "layers": rows,
        "textLayers": text_rows,
        "notes": [
            "文字层 bbox 提供有证据的位置，通常是标签位置，不等同于建筑轮廓。热点需结合原图逐项校准。",
            "effectiveVisible 包含父组可见性及图层不透明度；隐藏草稿不得自动作为已确认热点。",
            "底图严格使用 PSD 内嵌合成图，保留原图已有文字；网站无需再重复绘制这些名称。",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, help="PSD path; defaults to newest PSD in project root")
    parser.add_argument("--tile-size", type=int, default=512)
    parser.add_argument("--inspect-only", action="store_true", help="Only export PSD layer metadata")
    parser.add_argument("--verify-only", action="store_true", help="Compare existing native-resolution tiles against the original embedded composite")
    args = parser.parse_args()
    sources = sorted(SITE.parent.glob("*.psd"), key=lambda path: path.stat().st_mtime, reverse=True)
    source = (args.source or (sources[0] if sources else SITE.parent / "地图.psd")).resolve(strict=True)
    if args.tile_size < 64 or args.tile_size > 2048:
        parser.error("--tile-size must be between 64 and 2048")
    fingerprint = sha256_file(source)
    before_stat = source.stat()
    with source.open("rb") as stream:
        signature, version, _reserved, channels, height, width, depth, color_mode = struct.unpack(">4sH6sHIIHH", stream.read(26))
    if signature != b"8BPS" or version != 1 or depth != 8 or color_mode != 3:
        raise ValueError("This pipeline requires an 8-bit RGB PSD; refusing an unsupported format or silent color conversion")
    if not args.verify_only:
        metadata = extract_layers(source, fingerprint)
        write_json(SITE / "data/psd-layers.json", metadata)
        print(json.dumps(metadata["statistics"], ensure_ascii=False), flush=True)
    if args.inspect_only:
        return 0

    # Pillow's default PSD frame reads Photoshop's stored merged composite. We
    # deliberately do not call psd.composite(), whose blend/font support differs.
    image = Image.open(source)
    image.load()
    if image.size != (width, height) or image.mode != "RGB":
        raise ValueError(f"Unexpected embedded composite: {image.mode} {image.size}")
    icc_profile = image.info.get("icc_profile")
    profile_description = ImageCms.getProfileDescription(ImageCms.ImageCmsProfile(io.BytesIO(icc_profile))).strip() if icc_profile else None
    if icc_profile:
        (SITE / "sources").mkdir(parents=True, exist_ok=True)
        (SITE / "sources/map-source.icc").write_bytes(icc_profile)

    max_level = math.ceil(math.log2(max(width, height)))
    tile_root = SITE / "public/tiles"
    levels = []
    tile_count = 0
    native_verified = 0
    public = SITE / "public"
    public.mkdir(parents=True, exist_ok=True)
    if not args.verify_only:
        preview = image.copy()
        preview.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
        preview.save(public / "map-preview.png", format="PNG", compress_level=6, icc_profile=icc_profile)
        preview.close()

    for level in range(max_level, -1, -1):
        divisor = 2 ** (max_level - level)
        size = (math.ceil(width / divisor), math.ceil(height / divisor))
        columns, rows = math.ceil(size[0] / args.tile_size), math.ceil(size[1] / args.tile_size)
        levels.append({"level": level, "width": size[0], "height": size[1], "columns": columns, "rows": rows})
        if args.verify_only and level != max_level:
            continue
        level_image = image if level == max_level else image.resize(size, Image.Resampling.LANCZOS, reducing_gap=3)
        output = tile_root / str(level)
        if not args.verify_only:
            output.mkdir(parents=True, exist_ok=True)
        for y in range(rows):
            for x in range(columns):
                box = (x * args.tile_size, y * args.tile_size, min((x + 1) * args.tile_size, size[0]), min((y + 1) * args.tile_size, size[1]))
                tile = level_image.crop(box)
                target = output / f"{x}_{y}.png"
                if not args.verify_only:
                    tile.save(target, format="PNG", compress_level=6, icc_profile=icc_profile)
                if level == max_level:
                    with Image.open(target) as saved:
                        saved.load()
                        if saved.mode != tile.mode or saved.size != tile.size or ImageChops.difference(tile, saved).getbbox() is not None:
                            raise AssertionError(f"Native-resolution tile does not match PSD pixels: {target}")
                    native_verified += 1
                tile_count += 1
                tile.close()
        if level_image is not image:
            level_image.close()
        print(f"Level {level}: {size[0]} x {size[1]}, {columns * rows} PNG tiles", flush=True)

    after_stat = source.stat()
    if (before_stat.st_size, before_stat.st_mtime_ns) != (after_stat.st_size, after_stat.st_mtime_ns) or sha256_file(source) != fingerprint:
        raise AssertionError("Source PSD changed during conversion")
    now = datetime.now(timezone.utc).isoformat()
    if args.verify_only:
        write_json(SITE / "sources/map-pixel-verification.json", {"verifiedAt": now, "sourceSha256": fingerprint, "nativeTilesVerified": native_verified, "differentPixels": 0, "comparison": "all native-resolution tiles compared pixel-for-pixel to embedded PSD composite"})
        print(f"Verified {native_verified} native tiles; 0 different pixels; source preserved", flush=True)
        return 0

    manifest = {
        "schemaVersion": 1,
        "id": "tiankang-psd-map",
        "title": "徵羽经辞录 · 天康",
        "width": width,
        "height": height,
        "tileSize": args.tile_size,
        "format": "png",
        "overlap": 0,
        "minLevel": 0,
        "maxLevel": max_level,
        "tileUrl": "/tiles/{level}/{x}_{y}.png",
        "preview": "/map-preview.png",
        "levels": sorted(levels, key=lambda row: row["level"]),
        "source": {"file": source.name, "sha256": fingerprint, "modifiedAt": datetime.fromtimestamp(before_stat.st_mtime, timezone.utc).isoformat(), "bytes": before_stat.st_size, "psdVersion": version, "channels": channels, "bitDepth": depth, "colorMode": "RGB", "iccProfile": profile_description},
        "sourceSha256": fingerprint,
        "generatedAt": now,
        "rendering": {"source": "Photoshop embedded merged composite", "nativeResolutionLossless": True, "nativeTilesPixelVerified": native_verified, "lowerLevelsResampling": "Lanczos", "sourceLabelsEmbedded": True, "editableOverlayCoordinates": "PSD document pixels, top-left origin", "originalPsdPreserved": True},
        "tileCount": tile_count,
    }
    write_json(SITE / "data/map.json", manifest)
    write_json(SITE / "sources/psd-source.json", {**manifest["source"], "metadataFile": "data/psd-layers.json", "conversionScript": "scripts/convert_map.py", "software": {package: importlib.metadata.version(package) for package in ("Pillow", "psd-tools")}, "conversion": manifest["rendering"], "tileCount": tile_count, "generatedAt": now})
    write_json(SITE / "sources/map-pixel-verification.json", {"verifiedAt": now, "sourceSha256": fingerprint, "nativeTilesVerified": native_verified, "differentPixels": 0, "comparison": "all native-resolution tiles compared pixel-for-pixel to embedded PSD composite"})
    print(f"Complete: {tile_count} tiles; {native_verified} native tiles pixel-verified; source preserved", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
