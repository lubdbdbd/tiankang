"""Live checks wait for re-reviewed commands without waiting on future plans."""
import sqlite3
import time
import unittest
from game_acceptance import acceptance_pending_work

class AcceptancePendingTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript('CREATE TABLE tasks(user_id TEXT,kind TEXT,state TEXT,phase TEXT,available_at INTEGER,available_tick INTEGER); CREATE TABLE game_clock(singleton INTEGER,tick_ms INTEGER); INSERT INTO game_clock VALUES(1,0);')
        self.game=type('Game',(),{'connect':lambda _self:self.db})()

    def test_requeued_review_is_pending_even_without_a_time_delay(self):
        self.db.execute("INSERT INTO tasks VALUES('player','command','queued','action_review',0,0)")
        self.assertTrue(acceptance_pending_work(self.game))
        self.db.execute("UPDATE tasks SET state='completed',phase='done'")
        self.assertFalse(acceptance_pending_work(self.game))

    def test_deferred_execute_and_player_reports_remain_pending(self):
        self.db.execute("INSERT INTO tasks VALUES(NULL,'npc','queued','execute',?,0)",(int(time.time()*1000)+5000,))
        self.assertTrue(acceptance_pending_work(self.game))
        self.db.execute('DELETE FROM tasks')
        self.db.execute("INSERT INTO tasks VALUES('player','report','running','secretary_report',0,0)")
        self.assertTrue(acceptance_pending_work(self.game))

    def test_future_background_plans_do_not_keep_a_finished_command_open(self):
        self.db.execute("INSERT INTO tasks VALUES('player','plan_check','queued','secretary',9999999999999,99999)")
        self.db.execute("INSERT INTO tasks VALUES(NULL,'npc','queued','npc_propose',9999999999999,99999)")
        self.assertFalse(acceptance_pending_work(self.game))

if __name__=='__main__':unittest.main()
