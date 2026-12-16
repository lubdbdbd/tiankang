"""Move the two user-specified PSD credit labels into the page header.

The PSD and original tiles stay untouched. Only changed display tiles and a
display preview are emitted. Validate that the removed labels cover a uniform
background, and retain exact pixels everywhere outside their original bounds.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / '.python-deps'))
from PIL import Image, ImageChops, ImageDraw  # noqa: E402
from psd_tools import PSDImage  # noqa: E402

Image.MAX_IMAGE_PIXELS = None
LAYER_IDS = (96, 98)
BACKGROUND = (235, 235, 235)


def write_json(path, value):
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n',
                         encoding='utf-8', newline='\n')
    temporary.replace(path)


def main():
    manifest_path = ROOT / 'data/map.json'
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    source = ROOT.parent / manifest['source']['file']
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    if source_hash != manifest['sourceSha256']:
        raise ValueError('PSD does not match the current verified map')
    with Image.open(source) as opened:
        opened.load()
        original = opened.copy()
        icc = opened.info.get('icc_profile')
    edited = original.copy()
    psd = PSDImage.open(source)
    layers = {layer.layer_id: layer for layer in psd.descendants() if layer.layer_id in LAYER_IDS}
    if set(layers) != set(LAYER_IDS):
        raise ValueError('The approved PSD credit layers are missing')
    labels = []
    for layer_id in LAYER_IDS:
        layer = layers[layer_id]
        if layer.kind != 'type' or not layer.visible:
            raise ValueError('Approved credit layer changed type or visibility')
        bounds = tuple(layer.bbox)
        raster = layer.topil()
        if raster is None or raster.mode != 'RGBA' or raster.size != (bounds[2]-bounds[0], bounds[3]-bounds[1]):
            raise ValueError('Credit raster cannot be verified')
        empty_alpha = raster.getchannel('A').point(lambda value: 255 if value == 0 else 0)
        difference = ImageChops.difference(original.crop(bounds), Image.new('RGB', raster.size, BACKGROUND))
        unexplained = ImageChops.multiply(difference, Image.merge('RGB', (empty_alpha,)*3))
        if unexplained.getbbox() is not None:
            raise ValueError('Refusing to remove a label overlapping other visible map features')
        ImageDraw.Draw(edited).rectangle((bounds[0], bounds[1], bounds[2]-1, bounds[3]-1), fill=BACKGROUND)
        labels.append({'layerId': layer_id, 'text': layer.text.replace('\r', '\n').strip(),
                       'bounds': list(bounds), 'backgroundRGB': list(BACKGROUND)})
    difference = ImageChops.difference(original, edited)
    changed_pixels = original.width * original.height - difference.convert('L').histogram()[0]
    for item in labels:
        left, top, right, bottom = item['bounds']
        ImageDraw.Draw(difference).rectangle((left, top, right-1, bottom-1), fill=(0, 0, 0))
    if difference.getbbox() is not None:
        raise AssertionError('Pixels outside approved label bounds changed')

    overrides = {}
    counts = []
    tile_size = manifest['tileSize']
    for level in manifest['levels']:
        number = level['level']
        size = (level['width'], level['height'])
        resized = edited if number == manifest['maxLevel'] else edited.resize(size, Image.Resampling.LANCZOS, reducing_gap=3)
        changed = 0
        for y in range(level['rows']):
            for x in range(level['columns']):
                bounds = (x*tile_size, y*tile_size, min((x+1)*tile_size, size[0]), min((y+1)*tile_size, size[1]))
                tile = resized.crop(bounds)
                with Image.open(ROOT / f'public/tiles/{number}/{x}_{y}.png') as existing:
                    existing.load()
                    differs = ImageChops.difference(existing, tile).getbbox() is not None
                if differs:
                    destination = ROOT / f'public/presentation/tiles/{number}/{x}_{y}.png'
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    tile.save(destination, format='PNG', compress_level=6, icc_profile=icc)
                    overrides[f'{number}/{x}_{y}'] = f'/presentation/tiles/{number}/{x}_{y}.png'
                    changed += 1
                tile.close()
        counts.append({'level': number, 'overrideTiles': changed})
        if resized is not edited:
            resized.close()
    preview = edited.copy()
    preview.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
    preview.save(ROOT / 'public/map-preview-display.png', format='PNG', compress_level=6, icc_profile=icc)
    preview.close()
    manifest['title'] = layers[98].text.strip()
    manifest['preview'] = '/map-preview-display.png'
    manifest['presentation'] = {'schemaVersion': 1, 'headerTitle': layers[98].text.strip(),
                                'headerCredits': layers[96].text.replace('\r', '\n').strip().split('\n'),
                                'removedSourceLabels': labels, 'tileOverrides': overrides,
                                'originalPreview': '/map-preview.png',
                                'originalTilesPreserved': True, 'originalPsdPreserved': True,
                                'pixelsOutsideRemovedLabelsUnchanged': True}
    write_json(manifest_path, manifest)
    audit = {'sourceSha256': source_hash, 'removedLabels': labels,
             'changedNativePixels': changed_pixels, 'changedPixelsOutsideApprovedBounds': 0,
             'overrideTiles': len(overrides), 'levels': counts,
             'originalPsdAndTilesPreserved': True,
             'method': 'Verified flat background outside each approved text layer alpha; regenerate only differing display tiles using original lossless/Lanczos settings'}
    write_json(ROOT / 'sources/presentation-verification.json', audit)
    print(json.dumps({'ok': True, 'overrideTiles': len(overrides), 'changedNativePixels': changed_pixels,
                      'changedPixelsOutsideApprovedBounds': 0}, ensure_ascii=False))


if __name__ == '__main__':
    main()
