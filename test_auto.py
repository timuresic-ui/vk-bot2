import unittest
from test_core import GAME, PEER, WIN, T
from core import Core


class AutoTimer(unittest.TestCase):
    def setUp(self):
        self.core = Core(":memory:", GAME)
        self.addCleanup(self.core.db.close)
        self.mid = 0
        self.say(1, "Привязать чат")

    def say(self, uid, text, at=T, peer=PEER):
        self.mid += 1
        return self.core.handle(
            dict(from_id=uid, peer_id=peer, text=text, conversation_message_id=self.mid, date=at),
            lambda p, u: u == 1,
            now=at,
        )

    def test_new_player(self):
        response = self.say(123, "Клан атака")
        self.assertIn("Таймер включён", response[0]["message"])
        self.say(GAME, WIN, T + 1)
        sent = []
        self.core.tick(sent.append, T + 596)
        self.assertEqual(len(sent), 1)
        self.assertIn("[id123|", sent[0]["message"])

    def test_reactivate_and_keep_interval(self):
        self.say(22, "Интервал 7")
        self.say(22, "клан атака")
        self.say(22, "Таймер выкл", T + 1)
        sent = []
        self.core.tick(sent.append, T + 420)
        self.assertFalse(sent)
        self.say(22, "[club100|Горилла] клан атака", T + 430)
        self.core.tick(sent.append, T + 845)
        self.assertEqual(len(sent), 1)
        self.assertIn("[id22|", sent[0]["message"])

    def test_independent_players(self):
        self.say(1, "Привязать чат", peer=PEER + 1)
        self.say(11, "Мой таймер", peer=PEER + 1)
        self.say(11, "клан атака")
        self.say(22, "клан атака")
        rows = self.core.run(
            "SELECT peer,user FROM settings WHERE enabled=1 ORDER BY user"
        ).fetchall()
        self.assertEqual(rows, [(PEER, 11), (PEER, 22)])
        sent = []
        self.core.tick(sent.append, T + 595)
        self.assertEqual(len(sent), 1)
        self.assertIn("[id11|", sent[0]["message"])
        self.assertIn("[id22|", sent[0]["message"])
