import os
import sqlite3
import unittest
from pathlib import Path
import test_core as base
from test_core import GAME, PEER, A, B, T, WIN, LOSS
from core import Core
from features import midnight


class Plus(unittest.TestCase):
    setUp = base.Scenarios.setUp
    say = base.Scenarios.say
    attack = base.Scenarios.attack
    tick = base.Scenarios.tick
    timer = base.Scenarios.timer

    def tearDown(self):
        self.core.db.close()

    def restart(self):
        self.core.db.close()
        self.core = Core(self.path, GAME)

    def test_auto_and_manual(self):
        self.attack(A, WIN + " Ваш клан сможет атаковать через 7 мин.")
        self.assertEqual(self.timer()[0], T + 421)
        self.say(A, "Интервал 5", T + 500)
        self.attack(A, WIN + " Ваш клан сможет атаковать через 7 мин.", T + 501)
        self.assertEqual(self.timer()[0], T + 802)
        self.say(A, "Интервал авто", T + 803)
        self.attack(A, WIN, T + 804)
        self.attack(A, "Ваш клан сможет атаковать через 7 мин. 40 сек.", T + 824)
        self.assertEqual(self.timer()[0], T + 805 + 480)

    def test_repeat_and_missed(self):
        self.attack(A, WIN)
        self.tick(T + 596)
        self.restart()
        self.tick(T + 630)
        self.assertEqual(len(self.sent), 1)
        self.tick(T + 631)
        self.tick(T + 632)
        self.tick(T + 633)
        self.assertEqual(len(self.sent), 2)
        self.assertIn("Пропуски 1", self.core.stats(PEER, A, T + 640))

    def test_no_repeat_on_attack(self):
        self.attack(A, WIN)
        self.tick(T + 596)
        self.say(A, "клан атака", T + 605)
        self.tick(T + 632)
        self.tick(T + 633)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("Пропуски 0", self.core.stats(PEER, A, T + 650))

    def test_optin_and_buttons(self):
        self.core.attack_button = True
        self.say(A, "ЛС вкл")
        self.attack(A, WIN)
        self.tick(T + 596)
        self.assertEqual([x["peer_id"] for x in self.sent], [PEER, A])
        self.assertIn("Клан атака", self.sent[0]["keyboard"])
        self.assertIn("Моя статистика", self.sent[0]["keyboard"])
        self.assertIn("Побед сегодня 1", self.sent[0]["message"])

    def test_stale(self):
        self.attack(A, WIN)
        self.tick(T + 900)
        self.assertFalse(self.sent)
        self.assertEqual(self.timer()[1], "expired")

    def test_separate(self):
        self.say(A, "Группировка выкл", admin=True)
        for u in (A, B):
            self.say(u, "клан атака")
        self.tick(T + 595)
        self.assertEqual(len(self.sent), 2)

    def test_badges_stats(self):
        with self.core.db:
            for i in range(1000):
                self.core.run("INSERT INTO attacks VALUES(?,?,?,?)", PEER, A, 1, T - 999 + i)
        self.assertEqual(self.core.badges(PEER, A, T).count("✅"), 5)
        self.assertIn("100,00%", self.core.stats(PEER, A, T))
        self.assertIn("Средний интервал 0:01", self.core.stats(PEER, A, T))
        self.assertNotIn("✅", self.core.badges(PEER, B, T))

    def test_daily(self):
        self.attack(A, WIN)
        self.attack(B, LOSS, T + 10)
        boundary = midnight(T) + 86400
        self.tick(boundary)
        self.restart()
        self.tick(boundary + 5)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("50,00%", self.sent[0]["message"])
        self.assertIn("🥇 Андрей", self.sent[0]["message"])

    def test_admin(self):
        self.attack(A, WIN)
        self.say(B, "Сброс таймеров")
        self.assertEqual(self.timer()[1], "pending")
        self.say(A, "Назначить админа 22", admin=True)
        self.say(B, "Сброс таймера 11")
        self.assertEqual(self.timer()[1], "cancelled")
        self.say(B, "Отвязать чат")
        self.assertTrue(self.core.one("SELECT 1 FROM chats"))
        self.say(A, "Привязать чат", admin=True, peer=PEER + 1)
        self.assertIn("Недостаточно", self.say(B, "Админ", peer=PEER + 1)[0]["message"])
        self.say(A, "Снять админа 22", admin=True)
        self.assertIn("Недостаточно", self.say(B, "Админ")[0]["message"])
        self.say(A, "Отвязать чат", admin=True)
        self.assertFalse(self.core.one("SELECT 1 FROM chats WHERE peer=?", PEER))

    def test_broadcast(self):
        owner = self.core.owner
        self.say(A, "Рассылка тест", peer=A)
        self.assertFalse(self.core.one("SELECT 1 FROM drafts"))
        self.say(owner, "Рассылка Встреча в 12:00!", peer=owner)
        self.tick(T + 1)
        self.assertFalse(self.sent)
        self.say(owner, "Подтвердить рассылку", T + 2, peer=owner)
        self.tick(T + 3)
        self.assertEqual(self.sent[0]["message"], "Встреча в 12:00!")
        self.say(owner, "Подтвердить рассылку", T + 4, peer=owner)
        self.tick(T + 5)
        self.assertEqual(len(self.sent), 1)

    def test_backup(self):
        self.attack(A, WIN)
        self.core.backup(T)
        folder = Path(self.path).parent / "backups"
        file = next(folder.glob("*.sqlite"))
        conn = sqlite3.connect(file)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM attacks").fetchone()[0], 1)
        conn.close()
        for i in range(1, 9):
            self.core.backup(T + i * 86400)
        self.assertEqual(len(list(folder.glob("*.sqlite"))), 7)

    def test_repeat_group(self):
        for u in (A, B):
            self.say(u, "клан атака")
        self.tick(T + 595)
        self.tick(T + 630)
        self.assertEqual(len(self.sent), 2)
        for label in ("[id11|", "[id22|"):
            self.assertIn(label, self.sent[1]["message"])

    def test_chat_switches(self):
        self.say(A, "Отчёты выкл", admin=True)
        self.say(A, "Уведомления выкл", admin=True)
        self.attack(B, WIN)
        self.tick(T + 596)
        self.tick(midnight(T) + 86400)
        self.assertEqual(self.sent, [])

    def test_dm_failure(self):
        self.say(A, "ЛС вкл")
        self.attack(A, WIN)

        def fail_dm(message):
            if message["peer_id"] == A:
                raise RuntimeError("no permission")
            self.sent.append(message)

        self.core.tick(fail_dm, T + 596)
        self.tick(T + 601)
        self.assertEqual([x["peer_id"] for x in self.sent], [PEER, A])

    def test_cancel_draft(self):
        owner = self.core.owner
        self.say(owner, "Рассылка тест", peer=owner)
        self.say(owner, "Отменить рассылку", peer=owner)
        self.say(owner, "Подтвердить рассылку", peer=owner)
        self.tick(T + 1)
        self.assertFalse(self.sent)
