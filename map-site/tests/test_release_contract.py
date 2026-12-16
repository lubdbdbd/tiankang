"""A locally accepted package must also pass the server's extraction boundary."""
from pathlib import Path
from contextlib import closing
import hashlib
import json
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
SITE=Path(__file__).resolve().parents[1];sys.path.insert(0,str(SITE/'deploy'))
from package_release import private_sources,validate_installer_runtime
import package_release

class ReleaseContractTests(unittest.TestCase):
    def test_every_packaged_runtime_path_is_accepted_by_the_actual_installer(self):
        paths=[target for source,target in private_sources()]
        self.assertIn('runtime/game_map.py',paths)
        self.assertIn('runtime/map_vectors.py',paths)
        validate_installer_runtime(paths)

    def test_unsupported_new_files_and_unsafe_paths_fail_before_upload(self):
        for name in ('runtime/new-unlisted.py','runtime/../secrets.json','runtime/agent-runtime/../../secrets.json','other/service.py'):
            with self.subTest(name=name),self.assertRaises(ValueError):validate_installer_runtime([name])

    def test_a_drifted_installer_is_detected_without_running_its_shell(self):
        with tempfile.TemporaryDirectory() as temporary:
            path=Path(temporary)/'template.sh'
            path.write_text('def allowed_runtime(name):\n    return False\n\ndef prepare_agents(path):\n    pass\n',encoding='utf-8')
            with self.assertRaises(ValueError):validate_installer_runtime(['runtime/game_map.py'],path)

    def test_unchanged_personas_keep_seed_bytes_when_only_round_origins_and_timestamps_change(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);private=root/'.accounts';private.mkdir()
            database=private/'npc-library.sqlite3'
            with closing(sqlite3.connect(database)) as db, db:
                db.execute('CREATE TABLE personas (id TEXT PRIMARY KEY,profile TEXT,places TEXT,photo BLOB,updated_at INTEGER)')
                db.execute('CREATE TABLE origins (actor_id TEXT)')
                db.execute('INSERT INTO personas VALUES (?,?,?,?,?)',('person-a',json.dumps({'title':'学生','skills':['抄写']}),'["tk-012"]',b'photo',1))
            with patch.object(package_release,'ROOT',root):
                private_sources();seed=private/'release-npc-library.sqlite3';first=hashlib.sha256(seed.read_bytes()).hexdigest()
                with closing(sqlite3.connect(database)) as db, db:
                    db.execute('INSERT INTO origins VALUES (?)',('new-round-actor',))
                    db.execute('UPDATE personas SET updated_at=2,profile=?',(json.dumps({'skills':['抄写'],'title':'学生'}),))
                private_sources();self.assertEqual(hashlib.sha256(seed.read_bytes()).hexdigest(),first)
                with closing(sqlite3.connect(database)) as db, db:db.execute('UPDATE personas SET photo=?',(b'new-photo',))
                private_sources();self.assertNotEqual(hashlib.sha256(seed.read_bytes()).hexdigest(),first)

if __name__=='__main__':unittest.main()
