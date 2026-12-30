import unittest
import test_core as base
from test_core import A, B, GAME, PEER, T, WIN, LOSS
from core import Core, mention, parse_game


class Mentions(unittest.TestCase):
    setUp = base.Scenarios.setUp
    say = base.Scenarios.say
    tick = base.Scenarios.tick
    count = base.Scenarios.count
    timer = base.Scenarios.timer

    def tearDown(self):
        self.core.db.close()

    def test_check(self):
        self.assertIn("[id11|Андрей]", self.say(A, "Проверка упоминания")[0]["message"])
        self.assertIsNone(self.timer())
        self.assertEqual(mention(A, "[]|"), "[id11|Игрок]")

    def test_missing_profile(self):
        self.say(A, "клан атака")
        self.say(GAME, WIN, T + 1)
        self.core.run("DELETE FROM players WHERE vk_id=?", A)
        self.tick(T + 596)
        self.assertIn("[id11|Игрок]", self.sent[0]["message"])

    def test_overlap(self):
        for user in (A, B):
            self.say(user, "клан атака")
        self.say(GAME, "[id22|Борис], " + WIN, T + 1)
        self.say(GAME, "[id11|Андрей], " + LOSS, T + 2)
        self.assertEqual(self.count(), (2, 1))
        self.tick(T + 597)
        self.assertIn("[id22|Борис]", self.sent[0]["message"])
        self.assertIn("[id11|Андрей]", self.sent[1]["message"])

    def test_restart_no_response(self):
        self.say(A, "клан атака")
        self.say(A, "клан атака", T + 4)
        self.core.db.close()
        self.core = Core(self.path, GAME)
        self.tick(T + 594)
        self.assertFalse(self.sent)
        self.tick(T + 595)
        self.tick(T + 600)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("Расчёт", self.sent[0]["message"])
        self.assertEqual(self.count(), (0, 0))

    def test_fallback_cancel(self):
        self.say(A, "клан атака")
        self.say(A, "таймер выкл", T + 3)
        self.say(A, "таймер вкл", T + 4)
        self.tick(T + 600)
        self.assertFalse(self.sent)

    def test_strict(self):
        self.core.fallback = False
        self.say(A, "клан атака")
        self.tick(T + 600)
        self.assertFalse(self.sent)

    def test_late_reply(self):
        self.say(A, "клан атака")
        self.tick(T + 40)
        self.say(
            GAME,
            "Клан сможет атаковать через 01:15",
            T + 45,
            reply_message={"from_id": A, "text": "клан атака"},
        )
        self.tick(T + 115)
        self.tick(T + 600)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("через 5 сек.", self.sent[0]["message"])

    def test_chat_isolation(self):
        self.say(A, "клан атака", peer=PEER + 1)
        self.tick(T + 600)
        self.assertFalse(self.sent)

    def test_same_event_forward(self):
        self.core.allow_forwards = True
        self.say(A, "клан атака")
        self.say(GAME, WIN, T + 1, reply_message={"from_id": A, "text": "клан атака"})
        self.say(A, "", T + 2, reply_message=self.last)
        self.assertEqual(self.count(), (1, 1))


class Transport(unittest.TestCase):
    def test_long_poll_mention(self):
        import bot
        from unittest.mock import patch

        sent = []
        polls = iter(
            [
                {
                    "ts": "2",
                    "updates": [
                        {
                            "type": "message_new",
                            "object": {
                                "message": {
                                    "peer_id": PEER,
                                    "from_id": 314941834,
                                    "conversation_message_id": n,
                                    "date": T,
                                    "text": cmd,
                                }
                            },
                        }
                        for n, cmd in enumerate(["Привязать чат", "Проверка упоминания"], 1)
                    ],
                }
            ]
        )

        def fake(url, data, timeout):
            if url == "poll":
                batch = next(polls, None)
                if batch is None:
                    raise SystemExit
                return batch
            method = url.split("/")[-1]
            if method == "messages.send":
                sent.append(data)
                return {"response": 1}
            return {
                "response": {
                    "groups.getLongPollServer": {"server": "poll", "ts": "1", "key": "demo"},
                    "users.get": [{"first_name": "Миша"}],
                    "messages.getConversationsById": {
                        "items": [{"chat_settings": {"title": "Клан"}}]
                    },
                }[method]
            }

        env = dict(VK_TOKEN="example", VK_GROUP_ID="1", GAME_BOT_ID="100", DB_PATH=":memory:")
        with patch.dict(bot.os.environ, env, clear=True), patch.object(
            bot, "post", fake
        ), patch.object(bot, "load_env"), patch.object(bot.threading, "Thread"), patch.object(
            bot.sys, "argv", ["bot.py"]
        ), self.assertRaises(
            SystemExit
        ):
            bot.main()
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[-1]["peer_id"], PEER)
        self.assertEqual(sent[-1]["disable_mentions"], 0)
        self.assertIn("[id314941834|Миша]", sent[-1]["message"])
