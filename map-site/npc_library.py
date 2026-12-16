"""Persistent reusable personas, independent of any round's relationships."""
import argparse
import base64
from contextlib import contextmanager, closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import time

from game_content_policy import restricted_payload


def library_path(accounts_path):
    explicit = os.environ.get('TIANKANG_NPC_LIBRARY')
    if explicit:
        return Path(explicit).resolve()
    parent = Path(accounts_path).resolve().parent
    root = next((p for p in (parent, *parent.parents) if p.name == '.accounts'), None)
    if root:
        return root / 'npc-library.sqlite3'
    if parent.name.startswith('world-'):
        parent = parent.parent
    return parent / 'npc-library.sqlite3'


def suitability(person):
    title = str(person.get('profile_title', person.get('title', '')))
    text = title + str(person.get('description', ''))[:240]
    subject = str(person.get('name','')) + title + str(person.get('description',''))[:80]
    subject = re.sub(r'(?:父亲|母亲|家父|家母)[^，。；\n]{0,35}', '', subject)
    subject = re.sub(r'(?:教授|教师|校长)[的之][子女]', '', subject)
    places = []
    if re.search(r'学生|大学生|考生|求学|在读|肄业|研究生|旁听生|训练生', text) and not re.search(r'校长|教授|教师|教官|讲师', subject):
        places.append('tk-012')
    if re.search(r'建筑工|木工|木匠|泥瓦|装修工|搬运|装卸|杂工|水管|油漆匠|石匠|临时工|零工|工头|招工把头|脚夫', text):
        places.append('tk-065')
    if re.search(r'樱文公园|公园来客|失业|落魄',title) or re.search(r'流浪|无家可归|街头|露宿|游民|游荡|帐篷|失去住处|公园.*谋生', text):
        places.append('tk-050')
    return places


def public_profile(person, profile):
    public=dict(profile)
    description=str(person.get('description',''))
    occupation=re.search(r'招工把头|工头',description[:100]) or re.search(r'建筑工|木工|木匠|泥瓦工|装修工|搬运工|装卸工|杂工|水管工|油漆匠|石匠|临时工|脚夫',description[:100])
    if public.get('title') in ('','人物','待工者') and occupation:
        public['title']=occupation.group()
    # Older awakening records have no separate public card. Only recover
    # their initial occupational introduction, never their private motives.
    if not public.get('background') and occupation:
        introduction=re.split(r'[，。；\n]',description,1)[0]
        if occupation.group() in introduction and len(introduction)<=100 and not re.search(r'秘密|隐秘|私下|内心|暗中|盘算|密谋|不为人知|未对外',introduction):
            public['background']=introduction
    return public


class NpcLibrary:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self.connect() as db:
            db.executescript('''PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS personas (
                    id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
                    description TEXT NOT NULL, title TEXT NOT NULL, profile TEXT NOT NULL,
                    places TEXT NOT NULL, photo BLOB, photo_sha TEXT, portrait_provenance TEXT NOT NULL DEFAULT '',
                    created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS origins (
                    persona_id TEXT NOT NULL REFERENCES personas(id), source TEXT NOT NULL, actor_id TEXT NOT NULL,
                    PRIMARY KEY(source,actor_id));
                CREATE TABLE IF NOT EXISTS library_imports (sha256 TEXT PRIMARY KEY,imported_at INTEGER NOT NULL);
            ''')
        os.chmod(self.path, 0o600)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(str(self.path), timeout=15)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def remember(self, actor, source, profile=None, places=None, photo=None, provenance=''):
        actor = dict(actor)
        if not actor.get('id', '').startswith('npc-') or not actor.get('description') or restricted_payload(actor):
            return None
        description, name = actor['description'], actor['name']
        title = actor.get('profile_title') or ''
        fingerprint = hashlib.sha256(json.dumps([name, description], ensure_ascii=False).encode()).hexdigest()
        identity = 'person-' + fingerprint[:32]
        eligible = sorted(set((places or []) + suitability(actor)))
        public = profile or {'title': title or ('学生' if 'tk-012' in eligible else '待工者' if 'tk-065' in eligible else '公园来客' if 'tk-050' in eligible else '人物'),
                             'background': '', 'skills': [], 'aspiration': ''}
        public=public_profile(actor,public)
        if restricted_payload(public):
            return None
        now = int(time.time() * 1000)
        with self.connect() as db:
            db.execute('''INSERT OR IGNORE INTO personas(id,fingerprint,name,description,title,profile,places,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,?,?)''', (identity, fingerprint, name, description, title,
                json.dumps(public, ensure_ascii=False), json.dumps(eligible), now, now))
            previous = db.execute('SELECT * FROM personas WHERE id=?', (identity,)).fetchone()
            merged = sorted(set(json.loads(previous['places']) + eligible))
            db.execute('UPDATE personas SET places=?,updated_at=? WHERE id=?', (json.dumps(merged), now, identity))
            if profile:
                db.execute('UPDATE personas SET profile=?,title=? WHERE id=?', (json.dumps(public, ensure_ascii=False), title or public['title'], identity))
            if photo:
                sha = hashlib.sha256(photo).hexdigest()
                db.execute('UPDATE personas SET photo=?,photo_sha=?,portrait_provenance=?,updated_at=? WHERE id=? AND photo IS NULL',
                           (photo, sha, provenance, now, identity))
            db.execute('INSERT OR IGNORE INTO origins VALUES (?,?,?)', (identity, str(source), actor['id']))
        return identity

    def find(self, place_id, used, names=()):
        with self.connect() as db:
            rows = db.execute("SELECT * FROM personas WHERE instr(places,?)>0 ORDER BY (photo IS NOT NULL) DESC,created_at,id",
                              ('"' + place_id + '"',)).fetchall()
        for row in rows:
            if place_id not in suitability(dict(row)):
                continue
            if row['id'] not in used and row['name'] not in names and not restricted_payload({'name': row['name'], 'description': row['description'], 'profile': row['profile']}):
                person=dict(row)
                person['profile']=json.dumps(public_profile(person,json.loads(person['profile'])),ensure_ascii=False)
                return person
        return None

    def remember_photo(self, source, actor_id, photo, provenance):
        with self.connect() as db:
            db.execute('''UPDATE personas SET photo=?,photo_sha=?,portrait_provenance=?,updated_at=?
                WHERE id=(SELECT persona_id FROM origins WHERE source=? AND actor_id=?) AND photo IS NULL''',
                (photo, hashlib.sha256(photo).hexdigest(), provenance, int(time.time()*1000), str(source), actor_id))

    def capture(self, game, db):
        """Also recover older generated people before an old round is reset."""
        count = 0
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for row in db.execute("SELECT * FROM actors WHERE id LIKE 'npc-%'").fetchall():
            candidate = db.execute('SELECT profile,place_id FROM recruitment_candidates WHERE actor_id=?', (row['id'],)).fetchone() if 'recruitment_candidates' in tables else None
            portrait = db.execute("SELECT photo,browser_stage FROM npc_portrait_jobs WHERE actor_id=? AND state='ready' AND photo IS NOT NULL", (row['id'],)).fetchone() if 'npc_portrait_jobs' in tables else None
            identity = self.remember(row, game.path, json.loads(candidate['profile']) if candidate else None,
                [candidate['place_id']] if candidate else None,
                bytes(portrait['photo']) if portrait else None, portrait['browser_stage'] if portrait else '')
            if identity:
                db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', ('npc-library:' + row['id'], identity))
                count += 1
        count += self.harvest_generation(db, game.path)
        return count

    @staticmethod
    def _archived_photo(db, value, tables):
        if isinstance(value, dict):
            if value.get('asset') and 'game_archive_assets' in tables:
                row = db.execute('SELECT data FROM game_archive_assets WHERE sha256=?', (value['asset'],)).fetchone()
                return bytes(row['data']) if row else None
            if value.get('encoding') == 'base64':
                return base64.b64decode(value['data'], validate=True)
            if value.get('encoding') == 'hex':
                return bytes.fromhex(value['data'])
        return None

    def import_database(self, path):
        path = Path(path).resolve()
        if path == self.path:
            return 0
        count = 0
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=5)) as db:
            db.row_factory = sqlite3.Row
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if 'personas' in tables:
                for row in db.execute('SELECT * FROM personas'):
                    person = {'id': 'npc-import-' + row['id'], 'name': row['name'], 'description': row['description'], 'profile_title': row['title']}
                    count += bool(self.remember(person, path, json.loads(row['profile']), json.loads(row['places']), row['photo'], row['portrait_provenance']))
                return count
            if 'actors' not in tables:
                return 0
            portrait_columns = {r['name'] for r in db.execute('PRAGMA table_info(npc_portrait_jobs)')} if 'npc_portrait_jobs' in tables else set()
            for actor in db.execute("SELECT * FROM actors WHERE id LIKE 'npc-%'"):
                portrait = db.execute("SELECT * FROM npc_portrait_jobs WHERE actor_id=? AND state='ready' AND photo IS NOT NULL", (actor['id'],)).fetchone() if portrait_columns else None
                candidate = db.execute('SELECT * FROM recruitment_candidates WHERE actor_id=?', (actor['id'],)).fetchone() if 'recruitment_candidates' in tables else None
                count += bool(self.remember(actor, path, json.loads(candidate['profile']) if candidate else None,
                    [candidate['place_id']] if candidate else None, photo=bytes(portrait['photo']) if portrait else None,
                    provenance=portrait['browser_stage'] if portrait and 'browser_stage' in portrait_columns else 'legacy'))
            if 'game_replay_characters' in tables:
                for row in db.execute("SELECT detail FROM game_replay_characters WHERE actor_id LIKE 'npc-%'"):
                    data = json.loads(row['detail'])
                    person = data.get('character', data)
                    if isinstance(person, dict) and person.get('description'):
                        count += bool(self.remember({'id': person.get('id', ''), 'name': person.get('name', ''),
                            'description': person['description'], 'profile_title': person.get('title', '')}, path))
            # Full saved sources retain private persona descriptions, including
            # people who no longer exist in the live actors table.
            if 'game_sessions' in tables:
                for row in db.execute('SELECT payload FROM game_sessions WHERE payload IS NOT NULL'):
                    try:
                        archive = json.loads(row['payload'])
                        source = archive.get('source', {}).get('game', archive.get('game', {}))
                        profiles = {p['actor_id']: p for p in source.get('recruitment_candidates', [])}
                        portraits = {p['actor_id']: p for p in source.get('npc_portrait_jobs', [])}
                        people = list(source.get('actors', []))
                        for change in archive.get('changes', {}).get('game', []):
                            if change.get('source_table') == 'actors':
                                people.extend(p for p in (change.get('before_row'), change.get('after_row')) if isinstance(p, dict))
                        for person in people:
                            candidate, portrait = profiles.get(person.get('id')), portraits.get(person.get('id'))
                            profile = json.loads(candidate['profile']) if candidate and isinstance(candidate['profile'], str) else candidate['profile'] if candidate else None
                            photo = self._archived_photo(db, portrait.get('photo'), tables) if portrait else None
                            count += bool(self.remember(person, path, profile, [candidate['place_id']] if candidate else None, photo, 'archived'))
                    except (ValueError, TypeError, AttributeError):
                        continue
            count += self.harvest_generation(db,path)
        return count

    def harvest_generation(self, db, source):
        count=0
        tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if {'model_call_traces','model_calls','model_call_inputs'} <= tables:
            for row in db.execute("""SELECT c.id,t.trace,i.payload FROM model_calls c JOIN model_call_traces t USING(id)
                JOIN model_call_inputs i USING(id) WHERE c.phase='candidate_generate'"""):
                request=json.loads(row['payload']);place=request.get('context',{}).get('place',{}).get('id')
                for event in json.loads(row['trace']).get('events',[]):
                    if event.get('type')!='assistant/message':continue
                    for block in event.get('data',{}).get('message',{}).get('content',[]):
                        if block.get('type')!='tool-call' or block.get('name')!='submit_proposal':continue
                        try:
                            output=json.loads(block['arguments']).get('output',{})
                            output={key:value for key,value in output.items() if key in {'name','description','title','background','skills','aspiration'} or value not in ('',None)}
                            required={'name','description','title','background','skills','aspiration'}
                            if set(output)!=required or not all(isinstance(output[k],str) and 0<len(output[k])<=n for k,n in [('name',64),('description',3000),('title',80),('background',400),('aspiration',240)]):continue
                            if not isinstance(output['skills'],list) or not 1<=len(output['skills'])<=3 or not all(isinstance(s,str) and 0<len(s)<=40 for s in output['skills']):continue
                            profile={k:output[k] for k in ('title','background','skills','aspiration')}
                            count+=bool(self.remember({'id':'npc-call-'+hashlib.sha256(row['id'].encode()).hexdigest()[:24],
                                'name':output['name'],'description':output['description'],'profile_title':output['title']},source,profile,[place] if place in ('tk-012','tk-065','tk-050') else []))
                        except (ValueError,KeyError,TypeError):continue
        return count

    def export_database(self, path):
        target = Path(path).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as source, closing(sqlite3.connect(target)) as dest:
            source.backup(dest)
        os.chmod(target, 0o600)

    def import_seed(self, path):
        path=Path(path)
        if not path.is_file() or path.resolve()==self.path:
            return 0
        digest=hashlib.sha256(path.read_bytes()).hexdigest()
        with self.connect() as db:
            if db.execute('SELECT 1 FROM library_imports WHERE sha256=?',(digest,)).fetchone():return 0
        count=self.import_database(path)
        with self.connect() as db:db.execute('INSERT OR IGNORE INTO library_imports VALUES (?,?)',(digest,int(time.time()*1000)))
        return count


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--library', required=True)
    parser.add_argument('--import-db', action='append', default=[])
    parser.add_argument('--import-tree')
    parser.add_argument('--export')
    args = parser.parse_args()
    library = NpcLibrary(args.library)
    sources = [Path(p) for p in args.import_db]
    if args.import_tree:
        sources.extend(Path(args.import_tree).rglob('*.sqlite3'))
    imported, failures = 0, []
    for path in sources:
        try:
            imported += library.import_database(path)
        except (sqlite3.Error, ValueError, OSError) as exc:
            failures.append({'path': str(path), 'error': type(exc).__name__})
    with library.connect() as db:
        total, portraits = db.execute('SELECT COUNT(*),COUNT(photo) FROM personas').fetchone()
    if args.export:
        library.export_database(args.export)
    print(json.dumps({'personas': total, 'portraits': portraits, 'imported': imported, 'failures': failures}, ensure_ascii=False))


if __name__ == '__main__':
    main()
