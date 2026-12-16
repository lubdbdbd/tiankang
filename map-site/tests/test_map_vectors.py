"""Source preservation and atomic edits of original vector objects."""
import hashlib
import json
from pathlib import Path
import unittest
import xml.etree.ElementTree as ET

import test_world_admin as fixture
from auth import AccountError
from map_vectors import valid_path
from world import WorldStore

SITE=Path(__file__).resolve().parents[1]

class VectorEditingTests(unittest.TestCase):
    def setUp(self):
        fixture.WorldAdministratorTests.setUp(self)
        self.vector={'schemaVersion':1,'sourceSha256':'a'*64,'objects':[
            {'id':'psd-1','sourceLayerId':'psd-1','kind':'text','text':'中央银行','x':250,'y':250,'width':100,'height':30,'fontSize':20,'color':'#26483f'},
            {'id':'psd-shape','sourceLayerId':'psd-shape','kind':'path','path':'M0 0L50 0L50 50Z','x':200,'y':200,'width':50,'height':50,'originalWidth':50,'originalHeight':50,'fill':'#ffffff','color':'#000000','lineWidth':2}]}
        self.source=self.public/'data/map-vectors.json'
        self.source.write_text(json.dumps(self.vector),encoding='utf-8')
        self.original=self.source.read_bytes()
        self.world=WorldStore(self.game,self.public)
    update=fixture.WorldAdministratorTests.update

    def test_original_objects_are_editable_with_history_and_restore(self):
        initial=self.world.read()
        self.assertEqual(initial['map']['renderMode'],'vector')
        changed=self.update([{'type':'vector_edit','id':'psd-1','patch':{'x':301,'text':'新名称','fontSize':30}},
            {'type':'vector_edit','id':'psd-shape','patch':{'fill':'#dbe1cf','path':'M0 0C5 5 10 10 20 20Z'}}])
        self.assertEqual(changed['vectorOverrides']['psd-1']['text'],'新名称')
        self.assertEqual(self.source.read_bytes(),self.original)
        self.update([{'type':'vector_restore','id':'psd-1'}])
        self.assertNotIn('psd-1',self.world.read()['vectorOverrides'])
        restored=self.update([{'type':'restore_snapshot','revision':changed['revision']}])
        self.assertEqual(restored['vectorOverrides'],changed['vectorOverrides'])

    def test_hide_restore_and_retry_are_atomic_without_losing_geometry(self):
        result=self.update([{'type':'vector_edit','id':'psd-shape','patch':{'hidden':True}}],request='vector-hide-request-1234')
        same=self.update([{'type':'vector_edit','id':'psd-shape','patch':{'hidden':True}}],expected=0,request='vector-hide-request-1234')
        self.assertEqual(result,same)
        current=self.world.read()
        with self.assertRaises(AccountError):self.update([{'type':'vector_restore','id':'psd-shape'},{'type':'vector_edit','id':'unknown','patch':{'hidden':True}}])
        self.assertEqual(self.world.read(),current)
        self.assertEqual(self.source.read_bytes(),self.original)

    def test_invalid_payloads_cannot_inject_svg_or_corrupt_coordinates(self):
        for patch in ({'x':float('nan')},{'opacity':2},{'width':0},{'hidden':1},{'path':'M0 0<script>alert(1)</script>'},{'path':'M0 0C2 3'},{'text':'wrong kind'},{'fontFamily':'url(evil)'}):
            with self.subTest(patch=patch),self.assertRaises(AccountError):self.update([{'type':'vector_edit','id':'psd-shape','patch':patch}])
        self.assertEqual(self.world.read()['revision'],0)
        with self.assertRaises(AccountError):self.world.update(self.player,[{'type':'vector_restore','id':'psd-1'}],0,'vector-unauth-1234')

class ConvertedSourceTests(unittest.TestCase):
    def test_source_vectors_have_no_raster_and_keep_every_shape_and_label(self):
        data=json.loads((SITE/'data/map-vectors.json').read_text(encoding='utf-8'))
        proof=json.loads((SITE/'sources/vector-map-verification.json').read_text(encoding='utf-8'))
        self.assertEqual(len(data['objects']),281)
        self.assertEqual(len([o for o in data['objects'] if o['kind']=='text']),130)
        self.assertEqual(len([o for o in data['objects'] if o['sourceKind']=='shape']),130)
        self.assertTrue(all(o['kind'] in ('path','rect','text') for o in data['objects']))
        self.assertEqual(data['sourceSha256'],proof['sourceSha256'])
        self.assertEqual(hashlib.sha256((SITE.parent/'地图.psd').read_bytes()).hexdigest(),data['sourceSha256'])
        for o in data['objects']:
            if o['kind']=='path':valid_path(o['path'])
        root=ET.fromstring((SITE/'public/map-vectors.svg').read_text(encoding='utf-8'))
        self.assertEqual(len(root.findall('.//{http://www.w3.org/2000/svg}image')),0)
        self.assertTrue(all(o['hidden'] for o in data['objects'] if o['sourceLayerId'] in ('psd-96','psd-98')))

if __name__=='__main__':unittest.main()
