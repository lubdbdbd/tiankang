"""Administrator map snapshots, safe drawings, atomic revisions and image assets."""
import base64
import binascii
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import secrets
import struct
import sys
import tempfile
import threading
import unittest
import zlib

SITE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SITE))
from auth import AccountError, AccountStore
from characters import CharacterStore
from game import GameStore
from world import WorldStore


def png(width=8, height=6, pixels=None):
    def chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', binascii.crc32(tag + data) & 0xffffffff)
    pixels = pixels if pixels is not None else (b'\0' + bytes((230, 230, 230, 255)) * width) * height
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 6, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(pixels)) + chunk(b'IEND', b'')


def data_url(raw):
    return 'data:image/png;base64,' + base64.b64encode(raw).decode('ascii')


class WorldAdministratorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.public = self.root / 'public'
        (self.public / 'data').mkdir(parents=True)
        self.manifest = {'schemaVersion': 1, 'id': 'original-map', 'title': '天康城全圖', 'width': 1000, 'height': 800,
                         'tileUrl': '/tiles/{level}/{x}_{y}.png', 'presentation': {'headerTitle': '天康城全圖', 'headerCredits': ['原署名'], 'originalPsdPreserved': True}}
        self.places = {'schemaVersion': 1, 'revision': 3, 'source': 'original-notion-source', 'buildings': [
            {'id': 'tk-001', 'name': '中央银行', 'description': '原始银行正文', 'source': 'notion-block://original', 'sourceHeading': '原标题',
             'sourceSnapshot': 'sources/map.json', 'ordinal': 1, 'number': '1', 'level': 1, 'section': '内城', 'region': '内城',
             'kind': 'building', 'labelMode': 'base', 'parentId': None, 'status': 'visible', 'photos': [],
             'position': {'x': 250, 'y': 250}, 'bounds': [200, 200, 300, 300], 'focusBounds': None,
             'anchors': [{'key': 'psd-1', 'name': '银行原字', 'position': {'x': 260, 'y': 260}, 'bounds': [240, 240, 320, 320],
                          'labelBounds': [250, 250, 300, 280], 'labelIds': ['psd-1'], 'shapeIds': ['psd-shape'], 'coordinateBasis': 'graphic-center'}]},
            {'id': 'tk-002', 'name': '区域总述', 'description': '区域正文', 'status': 'visible', 'position': None, 'bounds': None, 'anchors': None},
            {'id': 'tk-003', 'name': '旧事务所', 'description': '旧所正文', 'status': 'destroyed', 'position': {'x': 500, 'y': 500}, 'bounds': None, 'anchors': None}]}
        self.map_path = self.public / 'data/map.json'
        self.places_path = self.public / 'data/buildings.json'
        self.map_path.write_text(json.dumps(self.manifest), encoding='utf-8')
        self.places_path.write_text(json.dumps(self.places), encoding='utf-8')
        self.accounts = AccountStore(self.root / 'accounts.sqlite3')
        self.admin = self.accounts.register({'username': '陆白', 'password': 'world-admin-password'}, 'admin')[0]
        self.player = self.accounts.register({'username': '普通玩家', 'password': 'world-player-password'}, 'player')[0]
        catalogue = self.public / 'characters.json'
        catalogue.write_text(json.dumps({'schemaVersion': 1, 'characters': [
            {'id': 'tkc-banker', 'name': '行长', 'hint': '人物介绍', 'group': '当代', 'placeIds': ['tk-001']}]}), encoding='utf-8')
        self.characters = CharacterStore(self.accounts, catalogue, self.places_path)
        self.game = GameStore(self.accounts, self.characters, seed_path=self.root / 'no-seed.json')
        self.game.sync_profile_actors()
        with self.game.connect() as db:
            self.game._awaken_person(db, 'tkc-banker', {'kind': 'fixture', 'id': 'existing-banker'}, '本测试已有银行人物')
        self.world = WorldStore(self.game, self.public)

    def update(self, operations, expected=None, request=None):
        return self.world.update(self.admin, operations, self.world.read()['revision'] if expected is None else expected, request or secrets.token_hex(16))

    def test_initial_snapshot_preserves_original_metadata_and_files(self):
        originals = [path.read_bytes() for path in (self.map_path, self.places_path)]
        state = self.world.read()
        self.assertEqual((state['revision'], state['map'], state['places']), (0, self.manifest, self.places['buildings']))
        self.assertEqual(self.world.catalogue()['source'], self.places['source'])
        self.update([{'type': 'place_edit', 'id': 'tk-001', 'patch': {'description': '新正文'}}])
        self.assertEqual([path.read_bytes() for path in (self.map_path, self.places_path)], originals)
        self.assertEqual(WorldStore(self.game, self.public).read()['revision'], 1)

    def test_source_root_and_dist_root_seed_layouts_are_supported(self):
        source = self.root / 'source'
        (source / 'data').mkdir(parents=True)
        (source / 'data/map.json').write_bytes(self.map_path.read_bytes())
        (source / 'data/buildings.json').write_bytes(self.places_path.read_bytes())
        other = GameStore(self.accounts, self.characters, database=self.root / 'source-game.sqlite3', seed_path=self.root / 'none.json')
        self.assertEqual(WorldStore(other, source).read()['map'], self.manifest)

    def test_real_database_administrator_is_required_for_every_mutation(self):
        for fake in (None, {}, {'id': self.player['id'], 'username': '陆白'}, {'id': 'missing', 'username': '陆白'}):
            with self.assertRaises(AccountError) as caught:
                self.world.update(fake, [{'type': 'map_clear'}], 0, secrets.token_hex(16))
            self.assertEqual(caught.exception.status, 403)
            with self.assertRaises(AccountError) as caught:
                self.world.upload_asset(fake, data_url(png()))
            self.assertEqual(caught.exception.status, 403)
        self.assertEqual(self.world.read()['revision'], 0)

    def test_place_text_and_coordinates_edit_without_changing_stable_identity(self):
        patch = {'name': '新银行名', 'description': '完整新正文', 'sourceHeading': '新章节', 'number': '一', 'sourceSnapshot': '新的原始记录说明',
                 'position': {'x': 280, 'y': 290}, 'bounds': [210, 220, 330, 340], 'anchors': [
                     {'key': 'psd-1', 'name': '新地图字样', 'position': {'x': 280, 'y': 290}, 'bounds': [210, 220, 330, 340]}]}
        result = self.update([{'type': 'place_edit', 'id': 'tk-001', 'patch': patch}])
        for key, value in patch.items():
            if key != 'anchors':
                self.assertEqual(result['places'][0][key], value)
        for key, value in patch['anchors'][0].items():
            self.assertEqual(result['places'][0]['anchors'][0][key], value)
        self.assertEqual(result['places'][0]['anchors'][0]['labelIds'], ['psd-1'])
        self.assertEqual(result['places'][0]['source'], 'notion-block://original')
        self.assertEqual(self.world.catalogue()['revision'], 1)
        for forbidden in ({'id': 'new'}, {'source': 'new'}, {'unknown': 'new'}):
            with self.assertRaises(AccountError):
                self.update([{'type': 'place_edit', 'id': 'tk-001', 'patch': forbidden}])

    def test_delete_masks_original_drawing_and_clears_actual_and_observed_locations(self):
        result = self.update([{'type': 'place_delete', 'id': 'tk-001'}])
        self.assertEqual(result['places'][0]['status'], 'deleted')
        self.assertNotIn('tk-001', {p['id'] for p in self.world.catalogue()['buildings']})
        mask = result['edits'][0]
        self.assertEqual((mask['x'], mask['y'], mask['width'], mask['height']), (192, 192, 136, 136))
        self.assertEqual((mask['purpose'], mask['fill']), ('place-delete', '#ebebeb'))
        with self.game.connect() as db:
            actor = db.execute("SELECT * FROM actors WHERE id='tkc-banker'").fetchone()
            self.assertIsNone(actor['location_id'])
            self.assertIsNone(actor['observed_location_id'])
            self.assertEqual(actor['revision'], 1)
            self.assertEqual(db.execute("SELECT value FROM metadata WHERE key='world_revision'").fetchone()[0], '1')
            audit = db.execute('SELECT user_id,revision,operation_index FROM world_audit').fetchone()
            self.assertEqual(tuple(audit), (self.admin['id'], 1, 0))

    def test_restore_place_removes_mask_and_recovers_prior_destroyed_status(self):
        self.update([{'type': 'place_delete', 'id': 'tk-003'}])
        result = self.update([{'type': 'place_restore', 'id': 'tk-003'}])
        self.assertEqual(result['places'][2]['status'], 'destroyed')
        self.assertEqual(result['edits'], [])

    def test_delete_mask_includes_label_bounds_and_samples_actual_surrounding_tile_color(self):
        tile = self.public / 'tiles/14/0_0.png'
        tile.parent.mkdir(parents=True)
        tile.write_bytes(png(512, 512))
        self.update([{'type': 'place_edit', 'id': 'tk-001', 'patch': {'anchors': [{'key': 'psd-1', 'labelBounds': [180, 150, 330, 190]}]}}])
        result = self.update([{'type': 'place_delete', 'id': 'tk-001'}])
        mask = result['edits'][0]
        self.assertEqual((mask['x'], mask['y'], mask['width'], mask['height']), (172, 142, 166, 186))
        self.assertEqual(mask['fill'], '#e6e6e6')
        result = self.update([{'type': 'place_delete', 'id': 'tk-001', 'color': '#abcdef'}])
        self.assertEqual(result['edits'][0]['fill'], '#abcdef')

    def test_coordinate_free_place_delete_requires_explicit_mask_or_erase_false(self):
        with self.assertRaisesRegex(AccountError, '擦除范围'):
            self.update([{'type': 'place_delete', 'id': 'tk-002'}])
        result = self.update([{'type': 'place_delete', 'id': 'tk-002', 'eraseMap': False}])
        self.assertEqual(result['edits'], [])
        self.update([{'type': 'place_restore', 'id': 'tk-002'}])
        result = self.update([{'type': 'place_delete', 'id': 'tk-002', 'rect': [10, 20, 30, 40], 'color': '#ff0000'}])
        self.assertEqual(result['edits'][0]['fill'], '#ff0000')

    def test_atomic_batch_rolls_back_earlier_operations_and_audit_on_failure(self):
        with self.assertRaises(AccountError):
            self.update([{'type': 'place_edit', 'id': 'tk-001', 'patch': {'name': '不应生效'}}, {'type': 'place_delete', 'id': 'unknown'}])
        self.assertEqual(self.world.read()['places'][0]['name'], '中央银行')
        self.assertEqual(self.world.read()['revision'], 0)
        with self.game.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM world_audit').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT count(*) FROM world_versions').fetchone()[0], 1)

    def test_revision_conflict_and_retry_idempotency_preserve_original_result(self):
        operations = [{'type': 'place_edit', 'id': 'tk-001', 'patch': {'name': '第一版'}}]
        request = secrets.token_hex(16)
        original = self.update(operations, expected=0, request=request)
        self.update([{'type': 'place_edit', 'id': 'tk-001', 'patch': {'name': '第二版'}}])
        self.assertEqual(self.update(operations, expected=0, request=request), original)
        with self.assertRaises(AccountError) as caught:
            self.update(operations, expected=0)
        self.assertEqual(caught.exception.status, 409)
        with self.assertRaises(AccountError) as caught:
            self.update([{'type': 'map_clear'}], expected=0, request=request)
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(len(self.world.history()), 3)

    def test_parallel_writes_allow_only_one_matching_revision(self):
        gate = threading.Barrier(2)
        def write(name):
            gate.wait()
            try:
                return self.update([{'type': 'place_edit', 'id': 'tk-001', 'patch': {'name': name}}], expected=0)['revision']
            except AccountError as error:
                return error.status
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(write, name) for name in ('并发甲', '并发乙')]
            self.assertEqual(sorted(f.result(timeout=5) for f in futures), [1, 409])

    def test_snapshot_restore_creates_new_version_and_preserves_forward_history(self):
        self.update([{'type': 'place_delete', 'id': 'tk-001'}, {'type': 'map_settings', 'patch': {'title': '新全图'}}])
        restored = self.update([{'type': 'restore_snapshot', 'revision': 0}])
        self.assertEqual((restored['revision'], restored['map'], restored['places'], restored['edits']), (2, self.manifest, self.places['buildings'], []))
        self.assertEqual([r['revision'] for r in self.world.history()], [2, 1, 0])
        with self.game.connect() as db:
            # Restoring a map does not fabricate a former actor position.
            self.assertIsNone(db.execute("SELECT location_id FROM actors WHERE id='tkc-banker'").fetchone()[0])

    def test_png_upload_is_bounded_content_addressed_and_deduplicated(self):
        raw = png()
        result = self.world.upload_asset(self.admin, data_url(raw))
        self.assertEqual(result['assetId'], hashlib.sha256(raw).hexdigest())
        self.assertEqual((result['width'], result['height'], result['bytes']), (8, 6, len(raw)))
        self.assertEqual(result['url'], '/api/world/assets/' + result['assetId'])
        self.assertEqual(self.world.get_asset(result['assetId']), raw)
        self.assertEqual(self.world.upload_asset(self.admin, data_url(raw)), result)
        with self.game.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM world_assets').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT count(*) FROM world_audit').fetchone()[0], 1)

    def test_invalid_png_crc_dimensions_decompression_and_type_are_rejected(self):
        raw = png()
        invalid = (data_url(raw[:-1] + b'x'), data_url(b'not a png'), 'data:image/jpeg;base64,YWJj', data_url(png(20000, 20000, b'\0')),
                   data_url(png(pixels=b'\0')), data_url(png(pixels=b'\0' * 100000)),
                   data_url(png(pixels=(b'\x05' + bytes((0, 0, 0, 255)) * 8) * 6)))
        for value in invalid:
            with self.assertRaises(AccountError):
                self.world.upload_asset(self.admin, value)

    def test_draw_all_kinds_upsert_remove_and_clear(self):
        objects = [
            {'id': 'pen', 'kind': 'stroke', 'points': [[10, 10], [20, 20]], 'color': '#123456', 'lineWidth': 4},
            {'id': 'box', 'kind': 'rect', 'x': 20, 'y': 30, 'width': 50, 'height': 40, 'fill': '#ffffff'},
            {'id': 'oval', 'kind': 'ellipse', 'x': 30, 'y': 40, 'width': 40, 'height': 30},
            {'id': 'words', 'kind': 'text', 'x': 20, 'y': 20, 'text': '地图文字', 'fontSize': 24}]
        state = self.update([{'type': 'map_draw', 'object': item} for item in objects])
        self.assertEqual([item['id'] for item in state['edits']], ['pen', 'box', 'oval', 'words'])
        state = self.update([{'type': 'map_draw', 'object': dict(objects[1], width=80)}])
        self.assertEqual(len(state['edits']), 4)
        self.assertEqual(state['edits'][1]['width'], 80)
        state = self.update([{'type': 'map_remove', 'id': 'oval'}])
        self.assertNotIn('oval', {item['id'] for item in state['edits']})
        self.assertEqual(self.update([{'type': 'map_clear'}])['edits'], [])

    def test_full_map_replacement_uses_only_uploaded_png_layer(self):
        image = {'kind': 'image', 'x': 0, 'y': 0, 'width': 1000, 'height': 800, 'assetId': '0' * 64}
        with self.assertRaises(AccountError):
            self.update([{'type': 'map_draw', 'object': image}])
        image['assetId'] = self.world.upload_asset(self.admin, data_url(png()))['assetId']
        result = self.update([{'type': 'map_draw', 'object': image}])
        self.assertEqual(result['edits'][0]['assetId'], image['assetId'])
        self.assertEqual(result['map']['tileUrl'], self.manifest['tileUrl'])
        with self.assertRaises(AccountError):
            self.update([{'type': 'map_draw', 'object': dict(image, url='https://external/image.png')}])

    def test_drawing_bounds_and_operation_fields_reject_invalid_or_nonfinite_values(self):
        bad = [
            {'kind': 'rect', 'x': 999, 'y': 0, 'width': 20, 'height': 20},
            {'kind': 'rect', 'x': float('nan'), 'y': 0, 'width': 20, 'height': 20},
            {'kind': 'rect', 'x': True, 'y': 0, 'width': 20, 'height': 20},
            {'kind': 'stroke', 'points': [[0, 0]]}, {'kind': 'stroke', 'points': [[0, 0], [1001, 0]]},
            {'kind': 'stroke', 'points': [[0, 0], [20, 20]], 'lineWidth': 513},
            {'kind': 'script', 'text': 'bad'}, {'kind': 'text', 'text': '', 'x': 0, 'y': 0}]
        for item in bad:
            with self.assertRaises(AccountError):
                self.update([{'type': 'map_draw', 'object': item}])
        for operation in ({'op': 'map_clear'}, {'type': 'map_clear', 'secret': 1}, {'type': 'exec', 'cmd': 'x'}):
            with self.assertRaises(AccountError):
                self.update([operation])
        self.assertEqual(self.world.read()['revision'], 0)

    def test_map_settings_change_display_metadata_without_replacing_tile_resources(self):
        result = self.update([{'type': 'map_settings', 'patch': {'title': '新标题', 'backgroundColor': '#efece4', 'presentation': {'headerTitle': '新图题', 'headerCredits': ['新署名']}}}])
        self.assertEqual(result['map']['presentation'], {'headerTitle': '新图题', 'headerCredits': ['新署名'], 'originalPsdPreserved': True})
        self.assertEqual(result['map']['tileUrl'], self.manifest['tileUrl'])
        for patch in ({'tileUrl': 'https://external/{x}'}, {'width': 20000, 'height': 20000}, {'presentation': {'tileOverrides': {}}}):
            with self.assertRaises(AccountError):
                self.update([{'type': 'map_settings', 'patch': patch}])

    def test_snapshot_checksum_and_asset_checksum_are_verified(self):
        asset = self.world.upload_asset(self.admin, data_url(png()))
        operations, request = [{'type': 'map_clear'}], secrets.token_hex(16)
        self.update(operations, expected=0, request=request)
        with self.game.connect() as db:
            db.execute("UPDATE world_versions SET sha256='wrong' WHERE revision=1")
            db.execute('UPDATE world_assets SET content=? WHERE id=?', (b'wrong', asset['assetId']))
        with self.assertRaises(AccountError) as caught:
            self.world.read()
        self.assertEqual(caught.exception.status, 503)
        with self.assertRaises(AccountError) as caught:
            self.update(operations, expected=0, request=request)
        self.assertEqual(caught.exception.status, 503)
        with self.assertRaises(AccountError) as caught:
            self.world.get_asset(asset['assetId'])
        self.assertEqual(caught.exception.status, 503)

    def test_operation_schema_exposes_required_optional_and_exact_drawing_contract(self):
        schemas = self.world.operation_schema()
        self.assertEqual(set(schemas), {'place_edit', 'place_delete', 'place_restore', 'map_draw', 'map_remove', 'map_clear', 'map_settings', 'restore_snapshot', 'vector_edit', 'vector_restore'})
        for schema in schemas.values():
            self.assertIsInstance(schema['required'], dict)
            self.assertIsInstance(schema['optional'], dict)
            self.assertIn('type', schema['required'])
        self.assertIn('assetId', schemas['map_draw']['required']['object'])
        self.assertIn('presentation', schemas['map_settings']['required']['patch'])


if __name__ == '__main__':
    unittest.main()
