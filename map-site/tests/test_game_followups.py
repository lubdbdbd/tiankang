"""Private requests create bounded consideration, never speech-authorized effects."""

import unittest
import time

from auth import AccountError
from game_progression import PRIVATE_DELAY
import test_game_contacts as contacts


class PrivateFollowupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        contacts.DirectContactTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        contacts.DirectContactTests.tearDownClass.__func__(cls)

    setUp = contacts.DirectContactTests.setUp
    tearDown = contacts.DirectContactTests.tearDown
    budget = contacts.DirectContactTests.budget
    task = contacts.DirectContactTests.task
    drain = contacts.DirectContactTests.drain
    count = contacts.DirectContactTests.count
    send = contacts.DirectContactTests.send
    model = contacts.DirectContactTests.model

    def test_meaningful_private_request_is_considered_later_without_immediate_world_effects(self):
        message = self.send(text='请帮我留意那本旧书，下周见面时告诉我。')
        self.drain()
        self.assertEqual(self.count('events'), 0)
        self.assertEqual(self.count('direct_messages'), 2)
        self.assertEqual(self.count('game_commitments'), 1)
        with self.store.connect() as db:
            item = db.execute('SELECT * FROM game_commitments').fetchone()
            self.assertEqual(item['source_message_id'], message['message']['id'])
            self.assertEqual(item['actor_id'], 'tkc-npc')
            self.assertEqual(item['authority'], '')
        self.store.progress_runtime(elapsed_ms=PRIVATE_DELAY + 1)
        with self.store.connect() as db:
            # Simulate the real response window independently from game-time jumps.
            db.execute('UPDATE game_commitments SET not_before_wall_ms=?', (int(time.time() * 1000) - 1,))
        self.store.progress_runtime(elapsed_ms=0)
        with self.store.connect() as db:
            followups = db.execute("SELECT * FROM tasks WHERE trigger_key LIKE 'progression:%'").fetchall()
        self.assertEqual(len(followups), 1)
        self.assertEqual(followups[0]['actor_id'], 'tkc-npc')
        self.assertEqual(self.count('events'), 0)

    def test_quiet_greeting_does_not_create_extra_paid_work(self):
        self.send(text='你好，今天茶不错。')
        self.drain()
        self.store.progress_runtime(elapsed_ms=PRIVATE_DELAY * 2)
        self.assertEqual(self.count('game_commitments'), 0)
        self.assertEqual(len(self.calls), 1)

    def test_same_source_is_idempotent_and_cross_pair_source_is_rejected(self):
        message = self.send(text='请调查旧书的来历。')
        self.drain()
        with self.store.connect() as db:
            first = self.store.register_private_consideration(db, 'tkc-npc', message['message']['id'], 'tkc-a', '请调查旧书的来历。')
            second = self.store.register_private_consideration(db, 'tkc-npc', message['message']['id'], 'tkc-a', '请调查旧书的来历。')
            self.assertEqual(first, second)
            with self.assertRaises(AccountError):
                self.store.register_private_consideration(db, 'tkc-b', message['message']['id'], 'tkc-npc', '伪造来源')
        self.assertEqual(self.count('game_commitments'), 1)

    def test_paused_private_consideration_never_advances_or_invokes_a_model(self):
        self.send(text='请下周提醒我查账。')
        self.drain()
        before = len(self.calls)
        self.store.pause_game(self.owner, {'requestId': 'followup-pause'})
        self.store.progress_runtime(elapsed_ms=PRIVATE_DELAY * 10)
        self.service.run_once(4)
        self.assertEqual(len(self.calls), before)
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks WHERE trigger_key LIKE 'progression:%'").fetchone()[0], 0)


if __name__ == '__main__':
    unittest.main()
