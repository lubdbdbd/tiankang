"""Versioned administrator edits over the original map and place catalogues."""
import base64
import binascii
import copy
import hashlib
import json
import math
from pathlib import Path
import re
import secrets
import struct
import time
import zlib

from auth import AccountError

MAX_ASSET_BYTES = 32 * 1024 * 1024
MAX_PIXELS = 120000000
COLOR = re.compile(r'#[a-fA-F0-9]{3}(?:[a-fA-F0-9]{3}(?:[a-fA-F0-9]{2})?)?')
IDENTITY = re.compile(r'[A-Za-z0-9_-]{1,96}')
SHA = re.compile(r'[a-f0-9]{64}')


def packed(value):
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    except (ValueError, TypeError, OverflowError):
        raise AccountError('地图内容格式无效。') from None


def number(value, low, high):
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
        raise AccountError('地图坐标或尺寸无效。')
    return value


def text(value, limit=200000, empty=True):
    if not isinstance(value, str) or '\0' in value or len(value) > limit or not empty and not value.strip():
        raise AccountError('地点或地图文字无效。')
    return value


def color(value, allow_none=False):
    if allow_none and value in ('none', 'transparent'):
        return value
    if not isinstance(value, str) or not COLOR.fullmatch(value):
        raise AccountError('请选择有效颜色。')
    return value.lower()


def object_id(value):
    if not isinstance(value, str) or not IDENTITY.fullmatch(value):
        raise AccountError('地图对象编号无效。')
    return value


def png_asset(value):
    """Validate PNG structure and bounded decompression without image libraries."""
    try:
        if not isinstance(value, str) or not value.startswith('data:image/png;base64,') or len(value) > (MAX_ASSET_BYTES * 4 // 3 + 128):
            raise ValueError()
        raw = base64.b64decode(value.split(',', 1)[1], validate=True)
        if len(raw) > MAX_ASSET_BYTES or raw[:8] != b'\x89PNG\r\n\x1a\n':
            raise ValueError()
        offset, header, ended, idat, palette, compressed = 8, None, False, False, False, []
        while offset < len(raw):
            if len(raw) - offset < 12:
                raise ValueError()
            size = struct.unpack('>I', raw[offset:offset + 4])[0]
            tag = raw[offset + 4:offset + 8]
            end = offset + 12 + size
            if end > len(raw) or binascii.crc32(raw[offset + 4:end - 4]) & 0xffffffff != struct.unpack('>I', raw[end - 4:end])[0]:
                raise ValueError()
            payload = raw[offset + 8:end - 4]
            if header is None and tag != b'IHDR':
                raise ValueError()
            if tag == b'IHDR':
                if header is not None or size != 13:
                    raise ValueError()
                width, height, depth, kind, compression, filtering, interlace = struct.unpack('>IIBBBBB', payload)
                depths = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
                if width < 1 or height < 1 or width * height > MAX_PIXELS or depth not in depths.get(kind, ()) or compression or filtering or interlace not in (0, 1):
                    raise ValueError()
                header = True
            elif tag == b'PLTE':
                if idat or size == 0 or size % 3 or size > 768:
                    raise ValueError()
                palette = True
            elif tag == b'IDAT':
                if ended:
                    raise ValueError()
                idat = True
                compressed.append(payload)
            elif tag == b'IEND':
                if size or end != len(raw) or not idat:
                    raise ValueError()
                ended = True
            elif not tag[0] & 32:
                raise ValueError()
            offset = end
        if not ended or kind == 3 and not palette:
            raise ValueError()
        channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[kind]
        if interlace:
            passes = ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4), (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2))
            layouts = []
            for x, y, dx, dy in passes:
                w, h = max(0, (width - x + dx - 1) // dx), max(0, (height - y + dy - 1) // dy)
                if w and h:
                    layouts.append((1 + (w * channels * depth + 7) // 8, h))
        else:
            layouts = [(1 + (width * channels * depth + 7) // 8, height)]
        expected = sum(stride * rows for stride, rows in layouts)
        decoder, total = zlib.decompressobj(), 0
        next_filter, layout_index, layout_rows = 0, 0, 0
        for chunk in compressed:
            remaining = chunk
            while remaining:
                result = decoder.decompress(remaining, min(1024 * 1024, expected - total + 1))
                while next_filter < total + len(result) and layout_index < len(layouts):
                    if result[next_filter - total] > 4:
                        raise ValueError()
                    next_filter += layouts[layout_index][0]
                    layout_rows += 1
                    if layout_rows == layouts[layout_index][1]:
                        layout_index += 1
                        layout_rows = 0
                total += len(result)
                if total > expected:
                    raise ValueError()
                remaining = decoder.unconsumed_tail
        if total != expected or not decoder.eof or decoder.unused_data:
            raise ValueError()
        return raw, width, height
    except (ValueError, TypeError, struct.error, binascii.Error, zlib.error, IndexError, OverflowError):
        raise AccountError('请选择有效PNG图片，文件最多32MiB，总像素最多1.2亿。') from None


class WorldStore:
    def __init__(self, game, public_root):
        self.game = game
        self.public_root = Path(public_root)
        from map_vectors import load_vectors
        self.vector_source = load_vectors(self.public_root)
        self.vector_objects = {item['id']:item for item in self.vector_source['objects']} if self.vector_source else {}
        with game.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS world_versions (
                    revision INTEGER PRIMARY KEY, snapshot TEXT NOT NULL, sha256 TEXT NOT NULL,
                    user_id TEXT, created_at INTEGER NOT NULL, operations TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS world_requests (
                    user_id TEXT NOT NULL, request_id TEXT NOT NULL, digest TEXT NOT NULL,
                    revision INTEGER NOT NULL REFERENCES world_versions(revision), PRIMARY KEY(user_id,request_id));
                CREATE TABLE IF NOT EXISTS world_assets (
                    id TEXT PRIMARY KEY, content BLOB NOT NULL, width INTEGER NOT NULL, height INTEGER NOT NULL,
                    user_id TEXT NOT NULL, created_at INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS world_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL, revision INTEGER,
                    operation_index INTEGER NOT NULL, operation TEXT NOT NULL, created_at INTEGER NOT NULL);
            ''')
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM world_versions LIMIT 1').fetchone() is None:
                base = self.public_root / 'data'
                if not (base / 'map.json').is_file():
                    base = self.public_root.parent / 'data'
                manifest = json.loads((base / 'map.json').read_text(encoding='utf-8'))
                places = json.loads((base / 'buildings.json').read_text(encoding='utf-8'))
                if manifest.get('schemaVersion') != 1 or places.get('schemaVersion') != 1 or not isinstance(places.get('buildings'), list):
                    raise ValueError('Invalid original world catalogue')
                snapshot = packed({'map': manifest, 'placesDocument': places, 'edits': [], 'deletedStatuses': {}})
                db.execute('INSERT INTO world_versions VALUES (0,?,?,?,?,?)', (snapshot, hashlib.sha256(snapshot.encode('utf-8')).hexdigest(), None, int(time.time() * 1000), '[]'))

    @staticmethod
    def _latest(db):
        row = db.execute('SELECT * FROM world_versions ORDER BY revision DESC LIMIT 1').fetchone()
        if row is None:
            raise AccountError('地图数据暂不可用。', 503)
        raw = row['snapshot']
        if hashlib.sha256(raw.encode('utf-8')).hexdigest() != row['sha256']:
            raise AccountError('地图版本校验失败。', 503)
        return row, json.loads(raw)

    def _state(self, revision, document):
        manifest=copy.deepcopy(document['map'])
        overrides=copy.deepcopy(document.get('vectorOverrides',{}))
        if self.vector_source:
            manifest.update(renderMode='vector',vectorSource='/data/map-vectors.json',vectorSourceSha256=self.vector_source['sourceSha256'],vectorOverrides=overrides)
        return {'revision': revision, 'map': manifest, 'vectorOverrides':overrides,
                'edits': copy.deepcopy(document['edits']), 'places': copy.deepcopy(document['placesDocument']['buildings'])}

    def read(self):
        with self.game.connect() as db:
            row, document = self._latest(db)
            return self._state(row['revision'], document)

    def catalogue(self):
        with self.game.connect() as db:
            row, document = self._latest(db)
            result = copy.deepcopy(document['placesDocument'])
            result['revision'] = row['revision']
            result['buildings'] = [p for p in result['buildings'] if p.get('status', 'visible') != 'deleted']
            return result

    def history(self):
        with self.game.connect() as db:
            return [{'revision': r['revision'], 'createdAt': r['created_at'], 'userId': r['user_id'], 'operations': json.loads(r['operations'])}
                    for r in db.execute('SELECT revision,user_id,created_at,operations FROM world_versions ORDER BY revision DESC')]

    @staticmethod
    def operation_schema():
        """The same concrete contract used by administrator agents and editors."""
        coordinates = {'position': '{x:number,y:number}|null', 'bounds': '[x1,y1,x2,y2]|null',
                       'focusBounds': '[x1,y1,x2,y2]|null',
                       'anchors': '[{key:原稳定key,name?:string,position?:{x,y},bounds?:[x1,y1,x2,y2],labelBounds?:[x1,y1,x2,y2],...原元数据}]|null；省略元数据保留，labelIds/shapeIds稳定编号不可改'}
        drawing = {'id': '可省略；1–96位字母数字下划线短横线，同id覆盖原对象并保留层级',
                   'kind': 'stroke|rect|ellipse|text|image', 'x': '0至map.width', 'y': '0至map.height',
                   'width': '正数，x+width不超过map.width；rect/ellipse/image必填',
                   'height': '正数，y+height不超过map.height；rect/ellipse/image必填',
                   'points': 'stroke必填，2至20000个[x,y]，每点必须位于地图范围',
                   'color': '#RGB|#RRGGBB|#RRGGBBAA|none|transparent，默认#243a36',
                   'fill': '#RGB|#RRGGBB|#RRGGBBAA|none|transparent，默认none',
                   'lineWidth': '0至512，默认3', 'fontSize': 'text可用，1至1024，默认24',
                   'text': 'text必填，1至10000字', 'assetId': 'image必填，已上传PNG的64位sha256；禁止外链或dataURL'}
        schemas = {
            'place_edit': {'required': ['type', 'id', 'patch'], 'optional': [],
                           'fields': {'id': '现有地点id', 'patch': {
                               'rule': '可修改该地点原有字段；id及source稳定块引用不可改；文字最多200000字，name为1至200字；不添加未知字段',
                               'coordinates': coordinates, 'status': 'visible|hidden|destroyed|deleted',
                               'kind': 'region|district|area|building', 'labelMode': 'none|base|overlay',
                               'parentId': '现有地点id|null', 'ordinal': '0至100000整数', 'level': '0至100000整数',
                               'photos': '原photos对象数组，最多200项，src/thumbSrc/displaySrc仅站内绝对路径'}}},
            'place_delete': {'required': ['type', 'id'], 'optional': ['eraseMap', 'rect', 'color'],
                             'fields': {'id': '现有地点id', 'eraseMap': 'boolean，默认true，同时遮盖地图原图形与文字',
                                        'rect': '可省略[x,y,width,height]；默认依据anchors及bounds，后备position；无坐标地点须指定rect或eraseMap:false',
                                        'color': '#RGB|#RRGGBB|#RRGGBBAA，默认map.backgroundColor或#ebebeb'}},
            'place_restore': {'required': ['type', 'id'], 'optional': [], 'fields': {'id': '地点id，恢复删除前status并移除自动擦除矩形'}},
            'map_draw': {'required': ['type', 'object'], 'optional': [], 'fields': {'object': drawing}},
            'map_remove': {'required': ['type', 'id'], 'optional': [], 'fields': {'id': '现有绘图对象id'}},
            'vector_edit': {'required':['type','id','patch'],'optional':[], 'fields':{'id':'现有原始矢量对象id','patch':'x/y/width/height/color/fill/lineWidth/text/fontSize/opacity/hidden/vertical/path；只修改给出的字段，路径仅允许SVG路径命令与有限坐标'}},
            'vector_restore': {'required':['type','id'],'optional':[], 'fields':{'id':'现有原始矢量对象id，恢复该对象的原始几何、文字、样式和可见性'}},
            'map_clear': {'required': ['type'], 'optional': [], 'fields': {}, 'effect': '清空所有绘图层，不改原始瓦片、地点或原文件'},
            'map_settings': {'required': ['type', 'patch'], 'optional': [], 'fields': {'patch': {
                'title': '1至200字', 'width': '1至65536整数', 'height': '1至65536整数，总像素最多1.2亿',
                'backgroundColor': '#RGB|#RRGGBB|#RRGGBBAA',
                'presentation': '{headerTitle?:1至200字,headerCredits?:最多20项，每项最多500字}；不可更改tileUrl/preview等资源地址'}}},
            'restore_snapshot': {'required': ['type', 'revision'], 'optional': [],
                                 'fields': {'revision': 'history中已有的地图内容revision，不是游戏worldRevision'},
                                 'effect': '将完整地图/地点/绘图恢复为该快照，生成新的递增revision，保留后续历史'}
        }
        for kind, schema in schemas.items():
            descriptions = schema['fields']
            schema['required'] = {key: ('固定值' + kind if key == 'type' else descriptions.get(key, '必填')) for key in schema['required']}
            schema['optional'] = {key: descriptions.get(key, '可省略') for key in schema['optional']}
        return schemas

    @staticmethod
    def _bounds(value, width, height, box=False):
        if not isinstance(value, list) or len(value) != 4:
            raise AccountError('地图范围需填写四个数值。')
        x, y = number(value[0], 0, width), number(value[1], 0, height)
        if box:
            w, h = number(value[2], 0.01, width), number(value[3], 0.01, height)
            if x + w > width or y + h > height:
                raise AccountError('地图对象超出地图范围。')
            return [x, y, w, h]
        x2, y2 = number(value[2], x, width), number(value[3], y, height)
        if x2 <= x or y2 <= y:
            raise AccountError('地点范围需有正宽度和高度。')
        return [x, y, x2, y2]

    @staticmethod
    def _position(value, width, height):
        if not isinstance(value, dict) or set(value) != {'x', 'y'}:
            raise AccountError('地点坐标需填写x和y。')
        return {'x': number(value['x'], 0, width), 'y': number(value['y'], 0, height)}

    def _place_patch(self, place, patch, places, manifest):
        if not isinstance(patch, dict) or not patch or set(patch) - set(place) or set(patch) & {'id', 'source'}:
            raise AccountError('地点修改字段无效。')
        width, height = manifest['width'], manifest['height']
        for key, value in patch.items():
            if key == 'name':
                text(value, 200, False)
            elif key in ('bounds', 'focusBounds') and value is not None:
                self._bounds(value, width, height)
            elif key == 'position' and value is not None:
                self._position(value, width, height)
            elif key == 'anchors' and value is not None:
                if not isinstance(value, list) or len(value) > 200:
                    raise AccountError('地点锚点无效。')
                original_anchors = {a.get('key'): a for a in place.get('anchors') or []}
                seen = set()
                normalized = []
                for anchor in value:
                    if (not isinstance(anchor, dict) or not isinstance(anchor.get('key'), str)
                            or anchor['key'] not in original_anchors or anchor['key'] in seen):
                        raise AccountError('地点锚点稳定编号不能修改。')
                    original = original_anchors[anchor['key']]
                    if set(anchor) - set(original):
                        raise AccountError('地点锚点字段无效。')
                    for stable in ('key', 'labelIds', 'shapeIds', 'source'):
                        if stable in anchor and anchor[stable] != original.get(stable):
                            raise AccountError('地点锚点稳定编号不能修改。')
                    seen.add(anchor['key'])
                    merged = copy.deepcopy(original)
                    merged.update(anchor)
                    text(merged['name'], 200, False)
                    self._position(merged['position'], width, height)
                    if merged.get('bounds') is not None:
                        self._bounds(merged['bounds'], width, height)
                    if merged.get('labelBounds') is not None:
                        self._bounds(merged['labelBounds'], width, height)
                    if 'coordinateBasis' in merged:
                        text(merged['coordinateBasis'], 200)
                    normalized.append(merged)
                patch = dict(patch, anchors=normalized)
            elif key == 'status' and value not in ('visible', 'hidden', 'destroyed', 'deleted'):
                raise AccountError('地点状态无效。')
            elif key == 'kind' and value not in ('region', 'district', 'area', 'building'):
                raise AccountError('地点类型无效。')
            elif key == 'labelMode' and value not in ('none', 'base', 'overlay'):
                raise AccountError('地点标签方式无效。')
            elif key == 'parentId' and value is not None and (not isinstance(value, str) or value not in {p['id'] for p in places}):
                raise AccountError('上级地点不存在。')
            elif key in ('ordinal', 'level'):
                if type(value) is not int or value < 0 or value > 100000:
                    raise AccountError('地点层级或序号无效。')
            elif key == 'photos':
                if not isinstance(value, list) or len(value) > 200:
                    raise AccountError('地点照片无效。')
                for photo in value:
                    if not isinstance(photo, dict):
                        raise AccountError('地点照片无效。')
                    for field in ('src', 'thumbSrc', 'displaySrc'):
                        if field in photo and (not isinstance(photo[field], str) or not photo[field].startswith('/') or photo[field].startswith('//') or '\\' in photo[field] or '..' in photo[field]):
                            raise AccountError('地点照片需使用站内资源。')
            elif isinstance(value, str):
                text(value)
            elif value is not None and key not in ('locationEvidence', 'position', 'bounds', 'focusBounds', 'anchors'):
                raise AccountError('地点字段格式无效。')
        place.update(copy.deepcopy(patch))

    def _drawing(self, db, value, manifest):
        allowed = {'id', 'kind', 'x', 'y', 'width', 'height', 'points', 'color', 'fill', 'lineWidth', 'fontSize', 'text', 'assetId'}
        if not isinstance(value, dict) or set(value) - allowed or value.get('kind') not in ('stroke', 'rect', 'ellipse', 'text', 'image'):
            raise AccountError('地图绘图对象无效。')
        item = copy.deepcopy(value)
        item['id'] = object_id(item.get('id', 'draw-' + secrets.token_hex(12)))
        width, height = manifest['width'], manifest['height']
        kind = item['kind']
        item['color'] = color(item.get('color', '#243a36'), True)
        item['fill'] = color(item.get('fill', 'none'), True)
        item['lineWidth'] = number(item.get('lineWidth', 3), 0, 512)
        if kind == 'stroke':
            points = item.get('points')
            if not isinstance(points, list) or not 2 <= len(points) <= 20000:
                raise AccountError('画笔至少需要两个点，最多两万个点。')
            for point in points:
                if not isinstance(point, list) or len(point) != 2:
                    raise AccountError('画笔坐标无效。')
                number(point[0], 0, width)
                number(point[1], 0, height)
        else:
            x, y = number(item.get('x', 0), 0, width), number(item.get('y', 0), 0, height)
            if kind == 'text':
                text(item.get('text'), 10000, False)
                font_size = number(item.get('fontSize', 24), 1, 1024)
                item['fontSize'] = font_size
                w, h = item.get('width', min(max(font_size, len(item['text']) * font_size), width - x)), item.get('height', min(font_size * 1.5, height - y))
            else:
                w, h = item.get('width'), item.get('height')
            self._bounds([x, y, w, h], width, height, box=True)
            item.update(x=x, y=y, width=w, height=h)
        if kind == 'image':
            asset = item.get('assetId')
            if not isinstance(asset, str) or not SHA.fullmatch(asset) or not db.execute('SELECT 1 FROM world_assets WHERE id=?', (asset,)).fetchone():
                raise AccountError('请先上传地图图片。')
        elif 'assetId' in item:
            raise AccountError('仅图片对象可引用图片资源。')
        return item

    def _mask(self, place, operation, manifest):
        width, height = manifest['width'], manifest['height']
        rect = operation.get('rect')
        if rect is None:
            boxes = [a['bounds'] for a in place.get('anchors') or [] if a.get('bounds')]
            boxes.extend(a['labelBounds'] for a in place.get('anchors') or [] if a.get('labelBounds'))
            if place.get('bounds'):
                boxes.append(place['bounds'])
            if place.get('labelBounds'):
                boxes.append(place['labelBounds'])
            if boxes:
                x1, y1 = max(0, min(b[0] for b in boxes) - 8), max(0, min(b[1] for b in boxes) - 8)
                x2, y2 = min(width, max(b[2] for b in boxes) + 8), min(height, max(b[3] for b in boxes) + 8)
                rect = [x1, y1, x2 - x1, y2 - y1]
            elif place.get('position'):
                p = place['position']
                x1, y1 = max(0, p['x'] - 40), max(0, p['y'] - 40)
                x2, y2 = min(width, p['x'] + 40), min(height, p['y'] + 40)
                rect = [x1, y1, x2 - x1, y2 - y1]
            else:
                raise AccountError('此地点没有精确范围，请指定擦除范围或关闭擦除地图。')
        rect = WorldStore._bounds(rect, width, height, box=True)
        shade = operation.get('color')
        if shade is None:
            try:
                from map_pixels import sample_background
                shade = sample_background(self.public_root, rect, manifest)
            except (ImportError, OSError, ValueError):
                shade = None
        shade = color(shade or manifest.get('backgroundColor', '#ebebeb'))
        return {'id': 'erase-' + place['id'], 'kind': 'rect', 'x': rect[0], 'y': rect[1], 'width': rect[2], 'height': rect[3],
                'color': shade, 'fill': shade, 'lineWidth': 0, 'placeId': place['id'], 'purpose': 'place-delete'}

    @staticmethod
    def _upsert(edits, item):
        for index, old in enumerate(edits):
            if old['id'] == item['id']:
                edits[index] = item
                return
        edits.append(item)

    def _operation(self, db, document, operation):
        if not isinstance(operation, dict) or not isinstance(operation.get('type'), str):
            raise AccountError('地图操作格式无效。')
        schemas = {'place_edit': {'type', 'id', 'patch'}, 'place_delete': {'type', 'id', 'eraseMap', 'rect', 'color'},
                   'place_restore': {'type', 'id'}, 'map_draw': {'type', 'object'}, 'map_remove': {'type', 'id'},
                   'map_clear': {'type'}, 'map_settings': {'type', 'patch'}, 'restore_snapshot': {'type', 'revision'},
                   'vector_edit':{'type','id','patch'},'vector_restore':{'type','id'}}
        kind = operation['type']
        if kind not in schemas or set(operation) - schemas[kind]:
            raise AccountError('地图操作字段无效。')
        manifest, edits, places = document['map'], document['edits'], document['placesDocument']['buildings']
        if kind.startswith('vector_'):
            identity=object_id(operation.get('id'))
            original=self.vector_objects.get(identity)
            if original is None:raise AccountError('矢量对象不存在。',404)
            overrides=document.setdefault('vectorOverrides',{})
            if kind=='vector_restore':overrides.pop(identity,None)
            else:
                from map_vectors import vector_patch
                overrides.setdefault(identity,{}).update(vector_patch(original,operation.get('patch')))
        elif kind.startswith('place_'):
            identity = operation.get('id')
            place = next((p for p in places if p['id'] == identity), None)
            if place is None:
                raise AccountError('地点不存在。', 404)
            if kind == 'place_edit':
                self._place_patch(place, operation.get('patch'), places, manifest)
            elif kind == 'place_delete':
                erase = operation.get('eraseMap', True)
                if type(erase) is not bool:
                    raise AccountError('擦除选项无效。')
                mask = self._mask(place, operation, manifest) if erase else None
                if place.get('status', 'visible') != 'deleted':
                    document.setdefault('deletedStatuses', {})[identity] = place.get('status', 'visible')
                place['status'] = 'deleted'
                if mask:
                    self._upsert(edits, mask)
            else:
                place['status'] = document.setdefault('deletedStatuses', {}).pop(identity, 'visible')
                edits[:] = [item for item in edits if not (item.get('purpose') == 'place-delete' and item.get('placeId') == identity)]
        elif kind == 'map_draw':
            self._upsert(edits, self._drawing(db, operation.get('object'), manifest))
        elif kind == 'map_remove':
            identity = object_id(operation.get('id'))
            if not any(item['id'] == identity for item in edits):
                raise AccountError('地图对象不存在。', 404)
            edits[:] = [item for item in edits if item['id'] != identity]
        elif kind == 'map_clear':
            edits[:] = []
        elif kind == 'map_settings':
            patch = operation.get('patch')
            if not isinstance(patch, dict) or not patch or set(patch) - {'title', 'width', 'height', 'backgroundColor', 'presentation'}:
                raise AccountError('地图设置字段无效。')
            for key, value in patch.items():
                if key == 'title':
                    text(value, 200, False)
                elif key in ('width', 'height'):
                    if type(value) is not int or not 1 <= value <= 65536:
                        raise AccountError('地图尺寸无效。')
                elif key == 'backgroundColor':
                    color(value)
                elif key == 'presentation':
                    if not isinstance(value, dict) or set(value) - {'headerTitle', 'headerCredits'}:
                        raise AccountError('地图显示文字无效。')
                    if 'headerTitle' in value:
                        text(value['headerTitle'], 200, False)
                    if 'headerCredits' in value and (not isinstance(value['headerCredits'], list) or len(value['headerCredits']) > 20):
                        raise AccountError('地图署名无效。')
                    for line in value.get('headerCredits', []):
                        text(line, 500)
            if patch.get('width', manifest['width']) * patch.get('height', manifest['height']) > MAX_PIXELS:
                raise AccountError('地图总像素最多1.2亿。')
            settings = copy.deepcopy(patch)
            presentation = settings.pop('presentation', None)
            manifest.update(settings)
            if presentation is not None:
                manifest.setdefault('presentation', {}).update(presentation)
        else:
            revision = operation.get('revision')
            if type(revision) is not int or revision < 0:
                raise AccountError('恢复版本无效。')
            row = db.execute('SELECT * FROM world_versions WHERE revision=?', (revision,)).fetchone()
            if row is None:
                raise AccountError('地图版本不存在。', 404)
            if hashlib.sha256(row['snapshot'].encode('utf-8')).hexdigest() != row['sha256']:
                raise AccountError('地图版本校验失败。', 503)
            document.clear()
            document.update(json.loads(row['snapshot']))

    def update(self, user, operations, expected_revision, request_id):
        administrator = self.game.characters.require_admin(user)
        if not isinstance(request_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}', request_id):
            raise AccountError('请刷新页面后重新提交。')
        if type(expected_revision) is not int or expected_revision < 0:
            raise AccountError('地图版本无效。')
        if not isinstance(operations, list) or not 1 <= len(operations) <= 200:
            raise AccountError('每次需提交1至200项地图操作。')
        serialized = packed({'operations': operations, 'expectedRevision': expected_revision})
        if len(serialized.encode('utf-8')) > 10 * 1024 * 1024:
            raise AccountError('地图修改过大，请分批保存。', 413)
        digest = hashlib.sha256(serialized.encode('utf-8')).hexdigest()
        with self.game.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            previous = db.execute('SELECT * FROM world_requests WHERE user_id=? AND request_id=?', (administrator['id'], request_id)).fetchone()
            if previous:
                if previous['digest'] != digest:
                    raise AccountError('提交内容已变化，请重新操作。', 409)
                saved = db.execute('SELECT * FROM world_versions WHERE revision=?', (previous['revision'],)).fetchone()
                if hashlib.sha256(saved['snapshot'].encode('utf-8')).hexdigest() != saved['sha256']:
                    raise AccountError('地图版本校验失败。', 503)
                return self._state(saved['revision'], json.loads(saved['snapshot']))
            latest, document = self._latest(db)
            if latest['revision'] != expected_revision:
                raise AccountError('地图已更新，请重新读取后编辑。', 409)
            for operation in operations:
                self._operation(db, document, operation)
            revision, now = latest['revision'] + 1, int(time.time() * 1000)
            snapshot = packed(document)
            db.execute('INSERT INTO world_versions VALUES (?,?,?,?,?,?)',
                       (revision, snapshot, hashlib.sha256(snapshot.encode('utf-8')).hexdigest(), administrator['id'], now, packed(operations)))
            db.execute('INSERT INTO world_requests VALUES (?,?,?,?)', (administrator['id'], request_id, digest, revision))
            for index, operation in enumerate(operations):
                db.execute('INSERT INTO world_audit(user_id,revision,operation_index,operation,created_at) VALUES (?,?,?,?,?)', (administrator['id'], revision, index, packed(operation), now))
            deleted = [p['id'] for p in document['placesDocument']['buildings'] if p.get('status') == 'deleted']
            for identity in deleted:
                db.execute('''UPDATE actors SET location_id=CASE WHEN location_id=? THEN NULL ELSE location_id END,
                    observed_location_id=CASE WHEN observed_location_id=? THEN NULL ELSE observed_location_id END,
                    revision=revision+1 WHERE location_id=? OR observed_location_id=?''', (identity, identity, identity, identity))
            db.execute("UPDATE metadata SET value=CAST(value AS INTEGER)+1 WHERE key='world_revision'")
            return self._state(revision, document)

    def upload_asset(self, user, data_url):
        administrator = self.game.characters.require_admin(user)
        raw, width, height = png_asset(data_url)
        identity, now = hashlib.sha256(raw).hexdigest(), int(time.time() * 1000)
        with self.game.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM world_assets WHERE id=?', (identity,)).fetchone() is None:
                db.execute('INSERT INTO world_assets VALUES (?,?,?,?,?,?)', (identity, raw, width, height, administrator['id'], now))
                operation = {'type': 'asset_upload', 'assetId': identity, 'width': width, 'height': height, 'bytes': len(raw)}
                db.execute('INSERT INTO world_audit(user_id,revision,operation_index,operation,created_at) VALUES (?,NULL,0,?,?)', (administrator['id'], packed(operation), now))
        return {'id': identity, 'assetId': identity, 'url': '/api/world/assets/' + identity, 'width': width, 'height': height, 'bytes': len(raw)}

    def get_asset(self, identity):
        if not isinstance(identity, str) or not SHA.fullmatch(identity):
            raise AccountError('地图图片不存在。', 404)
        with self.game.connect() as db:
            row = db.execute('SELECT content FROM world_assets WHERE id=?', (identity,)).fetchone()
        if row is None:
            raise AccountError('地图图片不存在。', 404)
        content = bytes(row['content'])
        if hashlib.sha256(content).hexdigest() != identity:
            raise AccountError('地图图片校验失败。', 503)
        return content
