"""Проверка ближайших сообщений после команды атаки в привязанной беседе."""

import logging
import re
import time


def resolve_game(api, value):
    address = (
        re.sub(r"^(?:https?://)?(?:www\.|m\.)?vk\.(?:ru|com)/", "", value.strip(), flags=re.I)
        .split("?")[0]
        .strip("/")
        or "gorillabot"
    )
    if re.fullmatch(r"-?\d+", address):
        if not int(address):
            raise ValueError("Нулевой GAME_BOT_ID")
        return -abs(int(address))
    groups = api("groups.getById", group_id=address)
    items = groups.get("groups", []) if isinstance(groups, dict) else groups
    if not items or not items[0].get("id"):
        raise ValueError("Не удалось определить ID Gorilla Bot. Проверьте GAME_BOT_ID.")
    return -abs(int(items[0]["id"]))


class Lookup:
    def __init__(self, core, api, send):
        self.core, self.api, self.send = core, api, send
        self.jobs = {}
        self.next_call = 0

    def restore(self):
        with self.core.lock:
            rows = self.core.run(
                "SELECT peer,cmid,ts FROM requests WHERE state='open' " "AND cmid>0 AND ts>=?",
                int(time.time()) - self.core.window,
            ).fetchall()
        for peer, cmid, ts in rows:
            self.schedule(dict(peer_id=peer, conversation_message_id=cmid, date=ts))

    def schedule(self, msg):
        peer = msg["peer_id"]
        cmid = msg.get("conversation_message_id")
        if not cmid or time.time() - msg.get("date", 0) > self.core.window:
            return
        with self.core.lock:
            if self.core.one(
                "SELECT 1 FROM requests r JOIN settings s ON s.peer=r.peer "
                "AND s.user=r.user WHERE r.peer=? AND r.cmid=? AND s.enabled=1 "
                "AND r.state='open'",
                peer,
                cmid,
            ):
                self.jobs.setdefault((peer, cmid), (time.monotonic() + 2, 0))

    def poll(self):
        now = time.monotonic()
        if now < self.next_call:
            return
        with self.core.lock:
            job = next((k for k, v in self.jobs.items() if v[0] <= now), None)
            if job is None:
                return
            peer, cmid = job
            _, attempt = self.jobs.pop(job)
            if not self.core.one(
                "SELECT 1 FROM requests WHERE peer=? AND cmid=? " "AND state!='done' AND ts>=?",
                peer,
                cmid,
                int(time.time()) - self.core.window,
            ):
                return
        self.next_call = now + 0.6
        try:
            result = self.api(
                "messages.getByConversationMessageId",
                peer_id=peer,
                conversation_message_ids=",".join(str(i) for i in range(cmid + 1, cmid + 21)),
            )
        except Exception as exc:
            logging.warning("Проверка Gorilla Bot в %s: %s", peer, exc)
            with self.core.lock, self.core.db:
                self.core.note(peer, "lookup", "ошибка доступа или запроса VK, см. журнал")
            return
        found = False
        for item in sorted(
            result.get("items", []), key=lambda x: x.get("conversation_message_id", 0)
        ):
            if (
                item.get("from_id") != self.core.game
                or item.get("peer_id") != peer
                or not cmid < item.get("conversation_message_id", 0) <= cmid + 20
            ):
                continue
            found = True
            for answer in self.core.handle(item):
                self.send(answer)
        with self.core.lock, self.core.db:
            self.core.note(
                peer, "lookup", "сообщение игры найдено" if found else "ответ игры не найден"
            )
            if not attempt:
                self.jobs[job] = (time.monotonic() + 5, 1)
