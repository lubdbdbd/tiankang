"""Materialize fresh Notion download URLs; never persist signed URLs in sources.

python map-site/scripts/download-notion-content.py .work/content-download.json
The argument is a temporary get-file-download-urls tool response JSON object.
"""
import concurrent.futures
import hashlib
import json
import sys
import urllib.request
from pathlib import Path

from PIL import Image

SITE = Path(__file__).resolve().parents[1]
SOURCE_PATH = SITE / 'sources/image-sources.json'
request_path = Path(sys.argv[1])
pending = json.loads(request_path.read_text(encoding='utf-8-sig'))
manifest = json.loads(SOURCE_PATH.read_text(encoding='utf-8'))
by_ref = {s['reference']: s for s in manifest['images']}

def download(row):
    source = by_ref[row['reference']]
    path = SITE / 'public' / source['path'].lstrip('/')
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with urllib.request.urlopen(row['url'], timeout=60) as response:
            raw = response.read()
        temporary = path.with_suffix('.download')
        temporary.write_bytes(raw)
        with Image.open(temporary) as image:
            image.verify()
        temporary.replace(path)
        return {'reference':row['reference'], 'path':source['path'], 'sha256':hashlib.sha256(raw).hexdigest(), 'bytes':len(raw), 'status':'downloaded'}
    except Exception as exc:
        return {'reference':row['reference'], 'path':source['path'], 'status':'error', 'error':str(exc)}

with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
    results = list(pool.map(download, pending['files']))
receipt = {'files': results, 'unresolved': pending.get('unresolved',[])}
(SITE / 'sources/download-receipt.json').write_text(json.dumps(receipt, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
# Remove only the exact temporary response file containing expiring signed URLs.
request_path.unlink()
print(json.dumps({'downloaded':sum(r['status']=='downloaded' for r in results), 'errors':[r for r in results if r['status']!='downloaded']}, ensure_ascii=True))
