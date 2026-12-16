import hashlib,json,os
from pathlib import Path
import shutil,tempfile,unittest
from unittest.mock import patch

SITE=Path(__file__).resolve().parents[1]
source=(SITE/'deploy/codedeploy-start.template.sh').read_text(encoding='utf-8').split('# STORAGE_POLICY_BEGIN\n')[1].split('# STORAGE_POLICY_END')[0]
scope=dict(hashlib=hashlib,json=json,os=os,pathlib=__import__('pathlib'),re=__import__('re'),shutil=shutil)
exec(compile(source,'<storage-policy>','exec'),scope)
maintain=scope['maintain_storage']

class StorageRetentionTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)/'app';self.root.mkdir()
        (self.root/'.managed-by-tiankang-map').touch()
        (self.root/'deployment-state').mkdir()
        self.archive=Path(self.temp.name)/'archive.tar.gz';self.archive.write_bytes(b'package')
        self.names=['r3-'+format(i,'016x') for i in range(8)]
        for i,name in enumerate(self.names):
            release=self.root/'releases'/name;release.mkdir(parents=True)
            (release/'manifest.json').write_text(json.dumps({'release':name}))
            runtime=self.root/'game-runtime'/name;runtime.mkdir(parents=True)
            (runtime/'cli.mjs').write_text('code')
            os.utime(release,(i+1,i+1))
        (self.root/'previous-release').write_text(str(self.root/'releases'/self.names[1]))

    def test_keeps_current_rollback_pins_proofs_and_data_and_retires_owned_copies(self):
        (self.root/'retained-releases.json').write_text(json.dumps([self.names[0]]))
        proof=self.root/'deployment-state'/self.names[2];proof.mkdir()
        (proof/'game-acceptance.json').write_text(json.dumps({'ok':True,'newsSample':'营业消息'},ensure_ascii=False),encoding='utf-8')
        database=self.root/'deployment-state'/'backup.sqlite3';database.write_bytes(b'private data')
        result=maintain(self.root,self.names[-1],self.archive)
        for name in self.names[:3]+self.names[-4:]:self.assertTrue((self.root/'releases'/name).exists())
        self.assertFalse((self.root/'releases'/self.names[3]).exists())
        self.assertFalse((self.root/'game-runtime'/self.names[3]).exists())
        self.assertEqual(database.read_bytes(),b'private data')
        self.assertGreater(result['freeBytes'],result['requiredBytes'])

    def test_low_space_blocks_before_runtime_switch_and_model_work(self):
        before=(self.root/'previous-release').read_text()
        with patch.object(shutil,'disk_usage',return_value=shutil._ntuple_diskusage(100,100,0)):
            with self.assertRaisesRegex(RuntimeError,'Insufficient free space'):maintain(self.root,self.names[-1],self.archive)
        self.assertEqual((self.root/'previous-release').read_text(),before)
        self.assertTrue((self.root/'releases'/self.names[-1]).exists())

    def test_rollback_outside_project_is_rejected_without_deleting_any_release(self):
        (self.root/'previous-release').write_text(str(Path(self.temp.name)))
        with self.assertRaisesRegex(ValueError,'outside owned'):maintain(self.root,self.names[-1],self.archive)
        self.assertEqual(len(list((self.root/'releases').iterdir())),8)
