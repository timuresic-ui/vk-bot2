import unittest
from unittest.mock import Mock, patch
import test_core as base
from test_core import A, B, GAME, PEER, T, WIN
from core import parse_game
from gorilla import resolve_game, Lookup


class Gorilla(unittest.TestCase):
    setUp = base.Scenarios.setUp
    say = base.Scenarios.say
    tick = base.Scenarios.tick
    timer = base.Scenarios.timer
    count = base.Scenarios.count

    def tearDown(self):
        self.core.db.close()

    def test_address(self):
        api = Mock(return_value={"groups": [{"id": 100}]})
        self.assertEqual(resolve_game(api, "https://vk.ru/gorillabot/"), GAME)
        api.assert_called_once_with("groups.getById", group_id="gorillabot")

    def test_cooldown(self):
        self.assertEqual(
            parse_game("Ваш клан сможет атаковать через 3 минуты 15 секунд"), ("cooldown", 195)
        )
        self.assertEqual(parse_game("Следующая атака клана через 2м 5с"), ("cooldown", 125))
        self.assertIsNone(parse_game("Бонус через 15 секунд"))

    def test_edit(self):
        answer = self.say(A, "@gorillabot клан атака")
        self.assertIn("[id11|Андрей]", answer[0]["message"])
        self.say(GAME, "Идёт бой", T + 1)
        self.last["text"] = WIN
        answer = self.core.handle(self.last, now=T + 2)
        self.assertIn("победа", answer[0]["message"])
        self.assertFalse(self.core.handle(self.last, now=T + 3))
        self.assertEqual(self.count(), (1, 1))
        self.tick(T + 596)
        self.assertEqual(len(self.sent), 1)

    def test_addressed_without_request(self):
        out = self.say(GAME, "🦍 [id22|Борис], ваш клан проиграл!", T + 1)
        self.assertIn("[id22|Борис]", out[0]["message"])
        self.assertIsNotNone(self.timer(B))
        self.assertIsNone(self.timer(A))

    def test_wrong_sender(self):
        self.say(A, "клан атака")
        self.say(-999, WIN, T + 1)
        self.assertEqual(self.count(), (0, 0))
        self.assertIsNone(self.timer())

    def test_quote(self):
        self.say(A, "клан атака")
        out = self.say(
            A,
            "таймер",
            T + 3,
            reply_message=dict(
                from_id=GAME, peer_id=PEER, text=WIN, date=T + 1, conversation_message_id=48
            ),
        )
        self.assertIn("Gorilla Bot", out[0]["message"])
        self.assertEqual(self.count(), (1, 1))

    def test_diagnostics(self):
        self.say(A, "клан атака")
        self.say(GAME, "Неизвестный ответ", T + 1)
        self.assertIn("не распознан", self.say(A, "горилла", T + 2)[0]["message"])

    @patch("gorilla.time.time", return_value=T + 2)
    @patch("gorilla.time.monotonic")
    def test_lookup(self, clock, wall):
        self.say(A, "[club100|Горилла], клан атака")
        cid = self.last["conversation_message_id"]
        result = dict(
            peer_id=PEER, from_id=GAME, date=T + 1, conversation_message_id=cid + 1, text=WIN
        )
        api = Mock(
            return_value={
                "items": [dict(result, peer_id=PEER + 1), dict(result, from_id=-9), result]
            }
        )
        worker = Lookup(self.core, api, self.sent.append)
        clock.return_value = 1
        worker.schedule(self.last)
        clock.return_value = 4
        worker.poll()
        self.assertEqual(len(self.sent), 1)
        self.assertIn("победа", self.sent[0]["message"])
        self.assertFalse(self.core.handle(result, now=T + 3))
        self.assertEqual(self.count(), (1, 1))
        clock.return_value = 11
        worker.poll()
        self.assertEqual(api.call_count, 1)
