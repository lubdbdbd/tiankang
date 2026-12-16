"""Generate expendable photo previews; preserve all Notion original image bytes.

Run python map-site/scripts/make-photo-previews.py, then import-content.py.
Requires Pillow. The 600px thumbnails serve hover cards; 1000px displays serve
details; src continues to point to the untouched original.
"""
import concurrent.futures
import hashlib
import json
import time
from pathlib import Path

from PIL import Image, ImageOps

SITE = Path(__file__).resolve().parents[1]
# Trusted, inspected Notion map overview is 10240 x 10240 pixels.
Image.MAX_IMAGE_PIXELS = 120_000_000
manifest = json.loads((SITE / 'sources/image-sources.json').read_text(encoding='utf-8'))
started = time.monotonic()


def preview(source):
    path = SITE / 'public' / source['path'].lstrip('/')
    if not path.is_file():
        return {'path': source['path'], 'status': 'missing-source'}
    result = {'path': source['path'], 'status': 'created', 'originalBytes': path.stat().st_size}
    with Image.open(path) as image:
        image = ImageOps.exif_transpose(image)
        result['originalSize'] = image.size
        for directory, size, quality in [('thumbs', 600, 85), ('display', 1000, 91)]:
            dest = SITE / 'public/photos' / directory / (path.stem + '.webp')
            dest.parent.mkdir(parents=True, exist_ok=True)
            if not dest.is_file() or dest.stat().st_mtime < path.stat().st_mtime:
                frame = image.copy()
                frame.thumbnail((size,size), Image.Resampling.LANCZOS)
                if frame.mode not in ('RGB','RGBA'):
                    frame = frame.convert('RGBA' if 'transparency' in frame.info else 'RGB')
                frame.save(dest, 'WEBP', quality=quality, method=4)
            result[directory] = {'path': '/photos/' + directory + '/' + dest.name, 'bytes': dest.stat().st_size, 'sha256': hashlib.sha256(dest.read_bytes()).hexdigest()}
    return result


with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
    results = list(pool.map(preview, manifest['images']))
receipt = {'schemaVersion': 1, 'originalsPreserved': True, 'thumbMaxDimension':600, 'displayMaxDimension':1000, 'imageCount':len(results), 'elapsedSeconds':round(time.monotonic()-started,3), 'images':results}
(SITE / 'sources/photo-preview-receipt.json').write_text(json.dumps(receipt, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
print(json.dumps({'images':len(results), 'originalBytes':sum(row.get('originalBytes',0) for row in results), 'thumbnailBytes':sum(row.get('thumbs',{}).get('bytes',0) for row in results), 'displayBytes':sum(row.get('display',{}).get('bytes',0) for row in results), 'elapsedSeconds':receipt['elapsedSeconds'], 'errors':[row for row in results if row['status']!='created']}))
