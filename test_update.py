import unittest
from unittest.mock import patch
import test_core as base
from test_core import T, GAME, A, B, PEER, WIN
from gorilla import Lookup
from core import Core


class Update(unittest.TestCase):
    setUp = base.Scenarios.setUp
    say = base.Scenarios.say
    tick = base.Scenarios.tick
    attack = base.Scenarios.attack
    count = base.Scenarios.count

    def tearDown(self):
        self.core.db.close()

    def restart(self):
        self.core.db.close()
        self.core = Core(self.path, GAME)

    def test_lead_persists(self):
        self.say(A, "Напоминание 60")
        self.say(A, "Тихий вкл")
        self.restart()
        self.assertEqual(self.core.prefs(PEER, A), (60, 1))
        self.assertEqual(self.core.prefs(PEER, B), (5, 0))
        self.assertEqual(self.core.prefs(PEER + 1, A), (5, 0))
        self.assertFalse(self.say(A, "клан атака"))
        self.assertFalse(self.say(GAME, WIN, T + 1))
        self.tick(T + 540)
        self.assertFalse(self.sent)
        self.tick(T + 541)
        self.tick(T + 600)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("[id11|Андрей]", self.sent[0]["message"])

    def test_list(self):
        self.say(A, "интервал 7")
        self.attack(B, WIN)
        self.say(A, "клан атака", T + 2)
        text = self.say(B, "таймеры", T + 3)[0]["message"]
        self.assertIn("≈6:59", text)
        self.assertLess(text.index("Андрей"), text.index("Борис"))
        self.assertNotIn("[id", text)

    def test_late_result(self):
        self.say(A, "клан атака")
        self.tick(T + 595)
        self.restart()
        self.core.handle(
            dict(peer_id=PEER, from_id=GAME, conversation_message_id=299, date=T + 1, text=WIN),
            now=T + 596,
        )
        self.tick(T + 600)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.count(), (1, 1))

    def test_delivery(self):
        self.attack(A, WIN)

        def fail(msg):
            raise OSError()

        with self.assertRaises(OSError):
            self.core.tick(fail, T + 596)
        self.assertIn("ошибка отправки", self.say(A, "диагностика", T + 596)[0]["message"])
        self.tick(T + 597)
        self.assertIn("VK принял", self.say(A, "диагностика", T + 598)[0]["message"])

    @patch("gorilla.time.time", return_value=T + 5)
    def test_restart_lookup(self, clock):
        self.say(A, "клан атака")
        self.restart()
        worker = Lookup(self.core, None, None)
        worker.restore()
        self.assertEqual(len(worker.jobs), 1)
        clock.return_value = T + 45
        other = Lookup(self.core, None, None)
        other.restore()
        self.assertFalse(other.jobs)

    def test_fallback_lead(self):
        self.say(A, "напоминание 30")
        self.say(A, "клан атака")
        self.tick(T + 569)
        self.assertFalse(self.sent)
        self.tick(T + 570)
        self.assertEqual(len(self.sent), 1)
        self.say(A, "напоминание 5", T + 571)
        self.tick(T + 595)
        self.assertEqual(len(self.sent), 1)
