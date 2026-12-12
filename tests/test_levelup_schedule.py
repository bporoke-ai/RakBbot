import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from levelup import LevelUpWalker


class WalkScheduleTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.api = Mock()
        self.api.getbotposition.return_value = (100.0, 200.0, 30.0)
        self.api.MoveToCoord.return_value = 11
        self.api.StopMoveToCoord.return_value = True
        self.api.session.sync = SimpleNamespace(rate_player_min=0.1, rate_player_max=0.2)
        self.walker = LevelUpWalker(clock=lambda: self.now, wall=lambda: self.now)

    def tick(self, at, *, in_world=True, ready=True):
        self.now = at
        return self.walker.tick(self.api, in_world, ready, spawn=1)

    def test_an_hour_has_six_numbered_walks_even_with_tick_jitter(self):
        self.tick(0)
        for number, jitter in enumerate((0.5, 0.5, 0.5, 0.5, 0.5, 0), 1):
            scheduled = 600 * number
            self.assertFalse(self.tick(scheduled - 0.1))
            self.assertEqual(self.tick(scheduled + jitter), [f"Прогулка {number} · началась"])
            self.assertEqual(self.tick(scheduled + jitter + 2), [f"Прогулка {number} · завершена"])
        self.assertEqual(self.walker.snapshot()["walks"], 6)
        self.assertEqual(self.api.MoveToCoord.call_count, 6)
        self.assertEqual(self.api.StopMoveToCoord.call_count, 6)

    def test_restarted_worker_resumes_delay_and_number(self):
        self.tick(0)
        self.tick(600)
        self.tick(602)
        self.tick(840, in_world=False)
        snapshot = self.walker.snapshot()
        self.assertEqual(snapshot["walk_delay"], 360)
        self.walker = LevelUpWalker(
            clock=lambda: self.now, first_delay=snapshot["walk_delay"], walks=snapshot["walks"],
        )
        self.tick(1000)
        self.assertFalse(self.tick(1359))
        self.assertEqual(self.tick(1360), ["Прогулка 2 · началась"])

    def test_short_block_does_not_shift_the_next_scheduled_walk(self):
        self.tick(0)
        self.tick(600, ready=False)
        self.api.MoveToCoord.assert_not_called()
        self.assertEqual(self.tick(630), ["Прогулка 1 · началась"])
        self.tick(632)
        self.assertEqual(self.tick(1200), ["Прогулка 2 · началась"])
