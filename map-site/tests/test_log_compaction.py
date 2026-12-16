"""Narrative preservation, historical migration and bounded replay reads."""
import gzip
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import secrets
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from auth import AccountError, AccountStore
from characters import CharacterStore
from game import GameStore
from game_log import compact_archive, dialogue_rows, narrative, text
from world import WorldStore


class LogCompactionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'data').mkdir()
        (self.root / 'data/map.json').write_text('{"schemaVersion":1,"width":100,"height":100}', encoding='utf8')
        self.places = self.root / 'data/buildings.json'
        self.places.write_text(json.dumps({'schemaVersion': 1, 'buildings': [
            {'id': 'tk-001', 'name': '甲地', 'description': '地图正文', 'status': 'visible', 'position': {'x': 5, 'y': 8}}]}), encoding='utf8')
        self.catalogue = self.root / 'characters.json'
        self.catalogue.write_text('{"schemaVersion":1,"characters":[]}', encoding='utf8')
        self.accounts = AccountStore(self.root / 'accounts.sqlite3')
        self.owner = self.accounts.register({'username': '陆白', 'password': 'log-acceptance-owner-private'}, 'log-owner')[0]
        self.reader = self.accounts.register({'username': '复盘读者', 'password': 'log-acceptance-reader-private'}, 'log-reader')[0]
        self.characters = CharacterStore(self.accounts, self.catalogue, self.places)
        self.game = self.open()
        self.world = WorldStore(self.game, self.root)

    def open(self):
        return GameStore(self.accounts, self.characters, self.root / 'game.sqlite3', seed_path=self.root / 'none.json')

    def start(self):
        result = self.game.start_game(self.owner, {'requestId': secrets.token_hex(16)})
        with self.game.connect() as db:
            db.execute("INSERT INTO actors(id,name,description) VALUES ('log-person','记录人物','完整人物正文')")
        return result['sessionId']

    def end(self):
        return self.game.end_game(self.owner, {'requestId': secrets.token_hex(16)})

    def message(self, words, task=None):
        with self.game.connect() as db:
            self.game._message(db, 'log-person', 'npc', words, ['log-person'], task or secrets.token_hex(16), 'npc')

    def test_markup_removed_without_losing_prose_or_comparison_symbols(self):
        source = '# 标题\n\n**正文** 和 `文字`，数量 2 < 3。\n- [来源](https://example.test)\n\n---\n<p>第二段<br>末行</p>'
        plain = text(source)
        self.assertEqual(plain, '标题\n\n正文 和 文字，数量 2 < 3。\n来源\n\n第二段\n末行')
        self.assertEqual(text('3 * 5 = 15，档案 tk-001'), '3 * 5 = 15，档案 tk-001')
        self.assertEqual(narrative({'agenda': [{'summary': '**继续调查**'}], 'followups': [{'reason': '收到新的证据'}]}), '继续调查\n收到新的证据')

    def test_large_context_and_streaming_trace_are_not_journaled_or_exported(self):
        sid = self.start()
        self.message('**真正的对话**', 'conversation')
        with self.game.connect() as db:
            db.execute("INSERT INTO model_calls(id,task_id,phase,state,model,reserved,cost,usage,output,day,created_at,session_id) VALUES ('log-run','conversation','npc','settled','fixture',0,0,'{}',?,'2026-10-22',?,?)",
                       (json.dumps({'message': '**真正的对话**'}), int(time.time()*1000), sid))
            db.execute('INSERT INTO model_call_inputs VALUES (?,?)', ('log-run', json.dumps({'role': 'npc', 'context': {'irrelevant': '重复背景' * 300000}})))
            db.execute('INSERT INTO model_call_traces VALUES (?,?)', ('log-run', json.dumps({'systemPrompt': '系统提示' * 300000, 'events': [{'delta': '流式输出'}] * 100})))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM game_change_journal WHERE source_table IN ('model_call_inputs','model_call_traces','world_versions')").fetchone()[0], 0)
        self.end()
        archive = self.game.session_log(self.owner, sid)
        encoded = json.dumps(archive, ensure_ascii=False)
        self.assertLess(len(encoded.encode()), 12000)
        self.assertNotIn('重复背景', encoded)
        self.assertNotIn('systemPrompt', encoded)
        output = self.game.session_log_text(self.owner, sid).decode()
        self.assertEqual(output.count('真正的对话'), 1)
        self.assertNotIn('**', output)
        self.assertNotIn('model_call_inputs', output)
        before = json.dumps(archive, sort_keys=True)
        with self.game.connect() as db:
            row = db.execute('SELECT * FROM game_sessions WHERE id=?', (sid,)).fetchone()
        self.game._replay_document(row, archive)
        self.assertEqual(json.dumps(archive, sort_keys=True), before)

    def test_paging_search_and_lazy_detail_read_indexes_without_reading_archive(self):
        sid = self.start()
        for index in range(205):
            self.message('完整长局原文%03d' % index)
        long = '长正文' * 30000
        self.message(long)
        self.end()
        statements = []
        real_connect = self.game.connect

        @contextmanager
        def traced():
            with real_connect() as db:
                db.set_trace_callback(statements.append)
                yield db
        self.game.connect = traced
        page = self.game.replay_page(self.reader, sid)
        self.assertEqual(len(page['entries']), 40)
        self.assertEqual(page['total'], 206)
        self.assertLess(len(json.dumps(page, ensure_ascii=False).encode()), 30000)
        self.assertEqual(len(self.game.list_sessions(self.reader)['sessions']), 1)
        found = self.game.replay_page(self.reader, sid, {'q': ['长正文']})
        self.assertEqual(len(found['entries'][0]['data']['text']), 1200)
        detail = self.game.replay_entry(self.reader, sid, found['entries'][0]['id'])
        self.assertEqual(detail['data']['text'], long)
        visited = list(page['entries'])
        while page['nextCursor'] is not None:
            page = self.game.replay_page(self.reader, sid, {'cursor': [str(page['nextCursor'])]})
            visited.extend(page['entries'])
        self.assertEqual(len({row['id'] for row in visited}), 206)
        self.assertFalse(any('payload' in sql.lower() or 'json_extract' in sql.lower() for sql in statements))
        self.game.connect = real_connect
        self.assertIn(long, self.game.session_log_text(self.owner, sid).decode())

    def test_historical_archive_is_backed_up_then_compacted_once(self):
        sid = self.start()
        self.message('旧局原话不可丢失')
        self.end()
        original = self.game.session_log(self.owner, sid)
        original['schemaVersion'] = 1
        original['source']['game']['model_call_inputs'] = [{'id': 'old', 'payload': json.dumps({'context': '不相关的旧地图' * 250000})}]
        raw = json.dumps(original, ensure_ascii=False).encode()
        digest = hashlib.sha256(raw).hexdigest()
        with self.game.connect() as db:
            db.execute('UPDATE game_sessions SET payload=?,sha256=?,summary=NULL,replay_metadata=NULL WHERE id=?', (raw.decode(), digest, sid))
        self.game._write_session_file(sid, raw)
        reopened = self.open()
        backup = reopened.archive_dir / 'legacy' / (sid + '-' + digest + '.json.gz')
        self.assertEqual(gzip.decompress(backup.read_bytes()), raw)
        compact = reopened.session_log(self.owner, sid)
        self.assertEqual(compact['schemaVersion'], 2)
        self.assertLess((reopened.archive_dir / (sid + '.json')).stat().st_size, len(raw) / 50)
        self.assertIn('旧局原话不可丢失', reopened.session_log_text(self.owner, sid).decode())
        checksum = hashlib.sha256((reopened.archive_dir / (sid + '.json')).read_bytes()).hexdigest()
        self.open()
        self.assertEqual(hashlib.sha256((reopened.archive_dir / (sid + '.json')).read_bytes()).hexdigest(), checksum)
        self.assertEqual(len(list(backup.parent.glob('*.gz'))), 1)

    def test_paging_parameters_and_permissions(self):
        sid = self.start()
        self.end()
        for query in ({'limit':['81']}, {'cursor':['-1']}, {'cursor':['9'*50]}, {'cursor':['no']}, {'view':['bogus']}, {'q':['a','b']}, {'q':['a'*201]}):
            with self.subTest(query=query), self.assertRaises(AccountError):
                self.game.replay_page(self.reader, sid, query)
        for operation in (lambda: self.game.replay_page(None, sid), lambda: self.game.replay_entry(None, sid, '0'), lambda: self.game.replay_asset(None, sid, 'missing')):
            with self.assertRaises(AccountError) as error:
                operation()
            self.assertEqual(error.exception.status, 401)
        with self.assertRaises(AccountError):
            self.game.session_log_text(self.reader, sid)

    def test_only_related_profiles_export_and_deleted_unplayed_revisions_survive(self):
        self.characters.save(self.owner, {'name': '未参与旧档', 'text': '这一份旧档不属于本轮', 'requestId': 'unused-before-round'})
        with self.game.connect() as db:
            db.execute("INSERT INTO actors(id,name,description,active) VALUES ('unused-candidate','未参与候选','未参与候选正文',0)")
        sid = self.start()
        profile = self.characters.save(self.owner, {'name': '本轮新档', 'text': '**本轮第一版正文**', 'requestId': 'created-during-round'})
        profile = self.characters.save(self.owner, {'characterId': profile['characterId'], 'revision': profile['revision'],
                                                  'text': '本轮第二版正文', 'requestId': 'revised-during-round'})
        self.characters.delete_profile(self.owner, profile['id'], {'revision': profile['revision'], 'requestId': 'deleted-during-round'})
        self.end()
        output = self.game.session_log_text(self.owner, sid).decode()
        self.assertNotIn('这一份旧档不属于本轮', output)
        self.assertNotIn('未参与候选正文', output)
        self.assertIn('本轮第一版正文', output)
        self.assertIn('本轮第二版正文', output)
        self.assertNotIn('**', output)
        page = self.game.replay_page(self.reader, sid, {'view': ['characters']})
        self.assertTrue(any(row['name'] == '本轮新档' for row in page['entries']))


if __name__ == '__main__':
    unittest.main()
