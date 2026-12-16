"""Initial catalogue assembly. Refuses to overwrite the editable live catalogue.

Later changes must use manage.py to preserve revision history.
"""
from pathlib import Path
import json
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]

def main():
    target = ROOT / 'data' / 'buildings.json'
    if target.exists():
        raise SystemExit('buildings.json already exists. Use manage.py for versioned updates.')
    content = json.loads((ROOT / 'data/content.json').read_text(encoding='utf-8'))
    locations = json.loads((ROOT / 'data/locations.json').read_text(encoding='utf-8'))
    by_id = {item['id']: item for item in locations['locations']}
    records = []
    for item in content['entries']:
        record = {k:v for k,v in item.items() if k != 'coordinates'}
        loc = by_id.pop(item['id'])
        if loc['name'] != item['name']:
            raise ValueError(f"Name mismatch: {item['id']}")
        for key in ['position', 'bounds', 'focusBounds', 'anchors', 'labelMode']:
            record[key] = loc.get(key, None if key != 'labelMode' else 'base')
        record['locationEvidence'] = loc['evidence']
        record['status'] = 'visible'
        records.append(record)
    if by_id:
        raise ValueError(f'Unconsumed locations: {list(by_id)}')
    data = {'schemaVersion':1, 'revision':1, 'updatedAt':datetime.now(timezone.utc).isoformat(),
            'title':'天康舆图', 'source':content['source'],
            'sourceLastEditedAt':content['sourceLastEditedAt'], 'buildings':records,
            'referenceMaps':content['maps']}
    target.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(f'Assembled {len(records)} records, {sum(bool(r["position"]) for r in records)} located; source catalogue retained.')

if __name__ == '__main__':
    main()
