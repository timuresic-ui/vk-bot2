"""Обработка команд и таймеров Clan Timer."""

import re
import sqlite3
import threading
import time
import zlib
import logging
from datetime import datetime
from features import Features, EXTRA, midnight
from shared import (
    CHAT_BASE,
    INTERVALS,
    LEAD,
    MSK,
    command,
    keyboard,
    mention,
    normalize,
    parse_game,
    rid,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS players(pid INTEGER PRIMARY KEY AUTOINCREMENT,
  vk_id INTEGER UNIQUE NOT NULL, name TEXT NOT NULL, dm_chat INTEGER);
CREATE TABLE IF NOT EXISTS chats(peer INTEGER PRIMARY KEY, title TEXT);
CREATE TABLE IF NOT EXISTS settings(peer INTEGER, user INTEGER,
  enabled INTEGER NOT NULL DEFAULT 0, minutes INTEGER NOT NULL DEFAULT 10,
  PRIMARY KEY(peer, user));
CREATE TABLE IF NOT EXISTS timers(peer INTEGER, user INTEGER, started INTEGER,
  due INTEGER, state TEXT, PRIMARY KEY(peer, user));
CREATE TABLE IF NOT EXISTS requests(peer INTEGER, cmid INTEGER, user INTEGER,
  ts INTEGER, state TEXT DEFAULT 'open', PRIMARY KEY(peer, cmid));
CREATE TABLE IF NOT EXISTS seen(peer INTEGER, key TEXT, PRIMARY KEY(peer, key));
CREATE TABLE IF NOT EXISTS attacks(peer INTEGER, user INTEGER, won INTEGER, ts INTEGER);
CREATE INDEX IF NOT EXISTS request_time ON requests(peer,ts);
CREATE INDEX IF NOT EXISTS timer_due ON timers(state,due);
CREATE INDEX IF NOT EXISTS attack_time ON attacks(peer,user,ts);
CREATE TABLE IF NOT EXISTS estimates(peer INTEGER, user INTEGER, started INTEGER,
  due INTEGER, PRIMARY KEY(peer,user));
CREATE INDEX IF NOT EXISTS estimate_time ON estimates(started);
CREATE TABLE IF NOT EXISTS preferences(peer INTEGER, user INTEGER,
  lead INTEGER NOT NULL DEFAULT 5, quiet INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(peer,user));
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
"""


MENU = keyboard(
    [
        ["Таймер вкл", "Таймер выкл"],
        ["Интервал", "Мой таймер"],
        ["Моя статистика", "Проверка упоминания"],
        ["Напоминание", "Достижения"],
        ["Помощь таймера"],
    ]
)


class Core(Features):
    def __init__(
        self,
        path,
        game_bot_id,
        window=30,
        attack_button=False,
        allow_forwards=False,
        fallback=True,
        owner=314941834,
        stale=120,
    ):
        self.owner, self.path, self.stale = owner, path, max(30, stale)
        self.next_backup = 0
        self.report_day = None
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.executescript(SCHEMA + EXTRA)
        self.lock = threading.RLock()
        self.fallback = fallback
        self.game, self.window = game_bot_id, window
        self.attack_button, self.allow_forwards = attack_button, allow_forwards

    def one(self, sql, *args):
        return self.db.execute(sql, args).fetchone()

    def run(self, sql, *args):
        return self.db.execute(sql, args)

    def prefs(self, peer, user):
        return self.one(
            "SELECT lead,quiet FROM preferences WHERE peer=? AND user=?", peer, user
        ) or (LEAD, 0)

    def ensure_player(self, user, name):
        with self.lock, self.db:
            self.run(
                "INSERT INTO players(vk_id,name) VALUES(?,?) ON CONFLICT(vk_id) "
                "DO UPDATE SET name=excluded.name WHERE excluded.name!='Игрок'",
                user,
                name,
            )

    def handle(self, msg, is_admin=lambda p, u: False, title=lambda p: None, now=None):
        """Обрабатывает message_new. Возвращает список ответов."""
        now = int(now or time.time())
        with self.lock, self.db:
            peer, user = msg["peer_id"], msg["from_id"]
            mid = msg.get("conversation_message_id") or msg.get("id")
            key = str(mid or -rid(user, msg.get("date", now), msg.get("text")))
            if user == self.game:
                # Один ID может сначала содержать заглушку, затем итог боя.
                key = "gorilla:" + key + (":result" if parse_game(msg.get("text")) else ":other")
            if not self.run("INSERT OR IGNORE INTO seen VALUES(?,?)", peer, key).rowcount:
                return []
            out = []

            def reply(text, kb=MENU):
                out.append(
                    {
                        "peer_id": peer,
                        "message": text,
                        "keyboard": kb,
                        "random_id": rid("r", peer, key, len(out)),
                    }
                )

            bound = peer >= CHAT_BASE and self.one("SELECT 1 FROM chats WHERE peer=?", peer)
            if user == self.game:
                if bound:
                    self.game_event(peer, msg, now, reply)
                return out
            if user <= 0:
                return out
            if not self.one("SELECT 1 FROM players WHERE vk_id=?", user):
                self.run("INSERT INTO players(vk_id,name) VALUES(?,?)", user, "Игрок")
            cmd = command(msg.get("text"))
            if peer >= CHAT_BASE and cmd == "привязать чат":
                if user != self.owner and not is_admin(peer, user):
                    reply("Привязать чат может только администратор беседы.", None)
                else:
                    self.run(
                        "INSERT OR REPLACE INTO chats VALUES(?,?)",
                        peer,
                        title(peer) or f"Беседа {peer - CHAT_BASE}",
                    )
                    self.run("INSERT OR IGNORE INTO settings(peer,user) VALUES(?,?)", peer, user)
                    if not bound:
                        self.log_action(now, peer, user, "Привязка чата")
                        self.toggle(peer, 0, "report_day", midnight(now))
                    reply(
                        "Чат привязан. Команда «клан атака» автоматически включает личный таймер."
                    )
                return out
            if self.admin(cmd, msg, now, reply, is_admin):
                return out
            if peer >= CHAT_BASE:
                if not bound:
                    if cmd in ("диагностика", "горилла", "таймер вкл", "тест"):
                        reply(
                            "Беседа не привязана. Администратор должен написать «Привязать чат».",
                            None,
                        )
                    return out
                self.run("INSERT OR IGNORE INTO settings(peer,user) VALUES(?,?)", peer, user)
                if cmd == "клан атака":
                    self.settle(peer, user, msg.get("date", now))
                    self.run(
                        "UPDATE settings SET enabled=1 WHERE peer=? AND user=? AND enabled=0",
                        peer,
                        user,
                    )
                    self.run(
                        "INSERT OR IGNORE INTO requests(peer,cmid,user,ts) VALUES(?,?,?,?)",
                        peer,
                        int(key),
                        user,
                        msg.get("date", now),
                    )
                    if self.fallback:
                        ts = msg.get("date", now)
                        self.run(
                            "DELETE FROM estimates WHERE peer=? AND user=? AND due<=?",
                            peer,
                            user,
                            ts,
                        )
                        self.run(
                            """
                            INSERT OR IGNORE INTO estimates
                            SELECT peer,user,?,?+60*minutes FROM settings
                            WHERE peer=? AND user=? AND enabled=1 AND NOT EXISTS
                            (SELECT 1 FROM timers WHERE peer=? AND user=?
                             AND state!='cancelled' AND due>?)
                        """,
                            ts,
                            ts,
                            peer,
                            user,
                            peer,
                            user,
                            ts,
                        )
                    name = self.one("SELECT name FROM players WHERE vk_id=?", user)[0]
                    status = "Таймер включён. Жду ответ Gorilla Bot."
                    if self.one("SELECT 1 FROM estimates WHERE peer=? AND user=?", peer, user):
                        mins = self.one(
                            "SELECT minutes FROM settings WHERE peer=? AND user=?", peer, user
                        )[0]
                        status += f" Резервный интервал — {mins} мин."
                    if (
                        self.option(peer, 0, "уведомления")
                        and not self.prefs(peer, user)[1]
                        and now - msg.get("date", now) <= self.window
                    ):
                        reply(f"⚔️ {mention(user, name)}, {status}", None)
                if self.allow_forwards or (
                    msg.get("reply_message") and cmd in ("таймер", "горилла")
                ):
                    self.forwarded(peer, msg, now, reply)
                    if cmd == "таймер":
                        cmd = "мой таймер"
                if cmd == "таймеры":
                    self.list_timers(peer, now, reply)
                else:
                    self.user_command(cmd, peer, user, now, reply)
            else:
                self.direct(cmd, user, now, reply)
            return out

    def forwarded(self, peer, msg, now, reply):
        """Запасной режим: игрок переслал/процитировал подлинное сообщение игрового бота.
        from_id вложения проставляет сам VK; скопированный текст сюда не попадает."""
        items = [msg.get("reply_message")]
        if self.allow_forwards:
            items.extend(msg.get("fwd_messages") or [])
        for m in filter(None, items):
            # peer_id есть не всегда; если есть и чужой, пересылка из другого чата
            if m.get("from_id") != self.game or m.get("peer_id", peer) not in (0, peer):
                continue
            if not 0 <= now - m.get("date", 0) <= 600:
                continue
            if m.get("conversation_message_id"):
                self.game_event(peer, m, now, reply)
                continue
            key = f"fwd:{m.get('date')}:{zlib.crc32(m.get('text', '').encode())}"
            if self.run("INSERT OR IGNORE INTO seen VALUES(?,?)", peer, key).rowcount:
                self.game_event(peer, m, now, reply)

    def note(self, peer, kind, value, user=0):
        with self.lock:
            self.run("INSERT OR REPLACE INTO meta VALUES(?,?)", f"{kind}:{peer}:{user}", value)

    def game_event(self, peer, msg, now, reply):
        event = parse_game(msg.get("text"))
        ts = msg.get("date", now)
        stamp = datetime.fromtimestamp(ts, MSK).strftime("%d.%m %H:%M:%S")
        if not event:
            self.note(peer, "game", stamp + " · сообщение получено, результат атаки не распознан")
            return
        cid = msg.get("conversation_message_id")
        if cid and self.one("SELECT 1 FROM seen WHERE peer=? AND key=?", peer, f"game:{cid}"):
            return
        user = self.author(peer, msg, ts)
        if not user:
            self.note(peer, "game", stamp + " · результат получен, игрок не определён")
            return
        if cid:
            self.run("INSERT OR IGNORE INTO seen VALUES(?,?)", peer, f"game:{cid}")
        self.note(peer, "game", stamp + " · результат распознан")
        self.run("INSERT OR IGNORE INTO settings(peer,user) VALUES(?,?)", peer, user)
        enabled, minutes = self.one(
            "SELECT enabled,minutes FROM settings WHERE peer=? AND user=?", peer, user
        )
        kind, seconds = event
        previous = minutes
        old = self.one("SELECT started,due,state FROM timers WHERE peer=? AND user=?", peer, user)
        if not old or ts >= old[0]:
            minutes = self.learn(peer, user, msg.get("text", ""), ts, kind, seconds, minutes)
        if kind != "cooldown":
            self.run("INSERT INTO attacks VALUES(?,?,?,?)", peer, user, kind == "win", ts)
            seconds = minutes * 60
        self.run("DELETE FROM estimates WHERE peer=? AND user=? AND started<=?", peer, user, ts)
        if not enabled:
            return
        if old:
            if old[2] == "sent_estimated" and old[0] <= ts < old[1] and ts - old[0] <= self.window:
                # Уже напомнили об этой попытке до получения результата игры.
                self.run(
                    "UPDATE timers SET state='sent',due=? WHERE peer=? AND user=?",
                    ts + seconds,
                    peer,
                    user,
                )
                return
            if (
                kind == "cooldown"
                and old[2] not in ("cancelled", "estimated")
                and old[1] > ts
                and minutes == previous
            ):
                return  # таймер ещё идёт (даже если напоминание уже ушло)
            if old[0] > ts:
                return  # запоздавшее событие не заменяет более новое
        self.settle(peer, user, ts)
        self.run(
            "INSERT OR REPLACE INTO timers VALUES(?,?,?,?,'pending')", peer, user, ts, ts + seconds
        )

        name = self.one("SELECT name FROM players WHERE vk_id=?", user)
        result = {"win": "победа", "loss": "поражение", "cooldown": "ожидание"}[kind]
        due = datetime.fromtimestamp(ts + seconds, MSK).strftime("%H:%M:%S")
        lead, quiet = self.prefs(peer, user)
        if (
            self.option(peer, 0, "уведомления")
            and not quiet
            and now < ts + seconds - lead
            and now - ts <= self.window
        ):
            reply(
                f"✅ {mention(user, name and name[0])}, Gorilla Bot · {result}.\n"
                f"Следующая атака в {due} МСК. Напомню за {lead} сек.",
                None,
            )

    def author(self, peer, msg, ts):
        linked = [msg.get("reply_message")] + list(msg.get("fwd_messages") or [])
        direct = {
            m["from_id"]
            for m in linked
            if m and m.get("from_id", 0) > 0 and command(m.get("text")) == "клан атака"
        }
        rows = self.db.execute(
            "SELECT cmid,user,state FROM requests WHERE peer=? AND state!='done' "
            "AND ts BETWEEN ? AND ? ORDER BY ts,cmid",
            (peer, ts - self.window, ts),
        ).fetchall()
        # Упоминание учитываем только для ожидающих ответа игроков этой беседы.
        tags = {int(i) for i in re.findall(r"\[id(\d+)\|", msg.get("text") or "")}
        matched = tags.intersection(u for _, u, _ in rows)
        if not direct and not matched and tags:
            # Обращение в начале ответа может быть единственной привязкой к игроку.
            prefix = re.match(r"^[^\w\[]*\[id(\d+)\|", msg.get("text") or "")
            if prefix and self.one(
                "SELECT 1 FROM settings WHERE peer=? AND user=? AND enabled=1", peer, int(prefix[1])
            ):
                return int(prefix[1])
            if prefix:
                return None
        if direct or matched:
            candidates = direct or matched
            if len(candidates) != 1:
                return None
            user = next(iter(candidates))
            ref = (msg.get("reply_message") or {}).get("conversation_message_id")
            ids = [cid for cid, uid, _ in rows if uid == user]
            if ids:
                self.run(
                    "UPDATE requests SET state='done' WHERE peer=? AND cmid=?",
                    peer,
                    ref if ref in ids else min(ids),
                )
            return user
        if rows and len({u for _, u, _ in rows}) == 1 and all(r[2] == "open" for r in rows):
            self.run("UPDATE requests SET state='done' WHERE peer=? AND cmid=?", peer, rows[0][0])
            return rows[0][1]
        # неоднозначно: эти запросы нельзя использовать и для следующих ответов
        for cmid, _, _ in rows:
            self.run("UPDATE requests SET state='ambiguous' WHERE peer=? AND cmid=?", peer, cmid)
        return None

    def direct(self, cmd, user, now, reply):
        # Регистрация и приветствие по командам в личных сообщениях.
        if cmd in ("начать", "старт"):
            row = self.one("SELECT name,pid FROM players WHERE vk_id=?", user)
            if row:
                name, pid = row
            else:
                name, pid = "Игрок", None
                self.ensure_player(user, name)
                row = self.one("SELECT name,pid FROM players WHERE vk_id=?", user)
                name, pid = row if row else (name, None)
            chats_count = self.one(
                "SELECT COUNT(*) FROM chats c JOIN settings s ON s.peer=c.peer " "WHERE s.user=?",
                user,
            )[0]
            greeting = (
                f"👋 Добро пожаловать, {name}!\n"
                f"✅ Регистрация завершена. Ваш ID: {pid or 'будет присвоен автоматически'}.\n\n"
                "Я помогу отслеживать время до следующей атаки клана.\n"
            )
            if chats_count:
                greeting += "Выберите действие в меню ниже."
            else:
                greeting += (
                    "Чтобы подключить таймер, добавьте бота в нужную беседу. "
                    "Администратор беседы должен написать «Привязать чат», "
                    "после чего напишите «клан атака». Таймер включится автоматически."
                )
            reply(greeting, MENU)
            return
        chats = self.db.execute(
            "SELECT c.peer,c.title FROM chats c JOIN settings s ON s.peer=c.peer "
            "WHERE s.user=? ORDER BY c.peer",
            (user,),
        ).fetchall()
        if not chats:
            reply("Сначала напишите что-нибудь в привязанной беседе.", None)
            return
        listing = "\n".join(f"{i}. {t}" for i, (_, t) in enumerate(chats, 1))
        choose = keyboard([[f"Чат {i}"] for i in range(1, min(len(chats), 6) + 1)])
        m = re.fullmatch(r"чат (\d+)", cmd)
        if m and 0 < int(m[1]) <= len(chats):
            peer, name = chats[int(m[1]) - 1]
            self.run("UPDATE players SET dm_chat=? WHERE vk_id=?", peer, user)
            reply(f"Настраиваем: {name}")
            return
        row = self.one("SELECT dm_chat FROM players WHERE vk_id=?", user)
        peer = row and row[0]
        if len(chats) == 1:
            peer = chats[0][0]
        if cmd.startswith("чат") or peer not in dict(chats):
            reply("Выберите беседу командой «Чат N»:\n" + listing, choose)
        elif not self.user_command(cmd, peer, user, now, reply):
            reply("Команды на кнопках. Сменить беседу: «Чат».")

    def list_timers(self, peer, now, reply):
        rows = self.run(
            """
            SELECT a.user,p.name,a.due,a.estimated FROM (
              SELECT user,due,state IN ('estimated','sent_estimated') AS estimated
              FROM timers WHERE peer=? AND state!='cancelled' AND due>?
              UNION ALL SELECT user,due,1 FROM estimates WHERE peer=? AND due>?
            ) a LEFT JOIN players p ON p.vk_id=a.user ORDER BY a.due,a.user
        """,
            peer,
            now,
            peer,
            now,
        ).fetchall()
        if not rows:
            reply("В этой беседе нет активных таймеров.", None)
            return
        lines = [f"⏱ Таймеры беседы · {len(rows)}"]
        for uid, name, due, estimated in rows[:30]:
            label = re.sub(r"[\[\]|@]", "", " ".join((name or "Игрок").split()))[:36]
            left = due - now
            lines.append(f"{'≈' if estimated else ''}{left//60}:{left%60:02d} · {label} ({uid})")
        if len(rows) > 30:
            lines.append(f"Ещё таймеров: {len(rows)-30}")
        lines.append("≈ Время по команде, без подтверждения игры.")
        reply("\n".join(lines), None)

    def user_command(self, cmd, peer, user, now, reply):
        where = "peer=? AND user=?"
        if cmd in ("таймер вкл", "таймер выкл"):
            on = cmd.endswith("вкл")
            self.run(f"UPDATE settings SET enabled=? WHERE {where}", on, peer, user)
            if not on:
                self.cancel(peer, user)
            reply(
                "Таймер включён. Напишите «клан атака» в беседе."
                if on
                else "Напоминание отменено. Следующая команда «клан атака» снова включит таймер."
            )
        elif cmd in ("достижения", "мои достижения"):
            reply(self.badges(peer, user, now))
        elif m := re.fullmatch(r"(лс|повтор) (вкл|выкл)", cmd):
            self.toggle(peer, user, m[1], m[2] == "вкл")
            reply(
                "Дублирование в ЛС включено. Разрешите сообщения сообщества в VK."
                if cmd == "лс вкл"
                else "Настройка сохранена · " + cmd
            )
        elif cmd == "интервал авто":
            self.toggle(peer, user, "auto", 1)
            reply("Автоинтервал включён. До определения интервала действует текущая настройка.")
        elif cmd == "помощь таймера":
            reply(
                "📖 ПОМОЩЬ ТАЙМЕРА · команды\\n\\n"
                "⚔️ ОСНОВНЫЕ\\n"
                "Клан атака — запустить отсчёт; таймер включится автоматически.\\n"
                "Мой таймер — статус, настройки и оставшееся время.\\n"
                "Таймеры — список ближайших таймеров игроков беседы.\\n"
                "Таймер вкл / Таймер выкл — включить или отменить свой таймер.\\n\\n"
                "⏱ НАСТРОЙКИ\\n"
                "Интервал — выбрать длительность вручную.\\n"
                "Интервал 5 / 7 / 8 / 9 / 10 — задать минуты до следующей атаки.\\n"
                "Интервал авто — автоматически определять интервал по ответам игры.\\n"
                "Напоминание — выбрать предупреждение за 5, 10, 30 или 60 секунд.\\n"
                "Напоминание 5 / 10 / 30 / 60 — установить время предупреждения.\\n"
                "Тихий вкл / Тихий выкл — скрыть или вернуть сообщения о ходе таймера.\\n"
                "ЛС вкл / ЛС выкл — дублировать личное напоминание в сообщения VK.\\n"
                "Повтор вкл / Повтор выкл — включить или отключить повтор через 30 секунд.\\n\\n"
                "📊 ПРОФИЛЬ И ПРОВЕРКА\\n"
                "Моя статистика — атаки, победы, винрейт, серии и пропуски.\\n"
                "Достижения — прогресс наград за атаки, победы и активность.\\n"
                "Диагностика / Горилла — проверить связь с Gorilla Bot и доставку уведомлений.\\n"
                "Тест / Проверка упоминания — проверить упоминание вашего VK-профиля.\\n"
                "Таймер (ответом на сообщение Gorilla Bot) — обработать результат вручную.\\n"
                "Помощь таймера — показать эту памятку.\\n\\n"
                "👥 БЕСЕДА И АДМИНИСТРИРОВАНИЕ\\n"
                "Привязать чат — подключить беседу (только администратор VK или владелец).\\n"
                "Админ — панель управления беседой.\\n"
                "Назначить админа ID / Снять админа ID — выдать или снять роль таймера.\\n"
                "Сброс таймера ID — отменить таймер выбранного игрока.\\n"
                "Сброс таймеров — отменить все таймеры беседы.\\n"
                "Уведомления вкл / выкл — включить или выключить напоминания беседы.\\n"
                "Повторы вкл / выкл — разрешить или запретить повторы в беседе.\\n"
                "Группировка вкл / выкл — объединять одновременные напоминания.\\n"
                "Отчёты вкл / выкл — включить или выключить ежедневную сводку.\\n"
                "Отчёт вчера — показать вчерашнюю статистику беседы.\\n"
                "Журнал — последние действия и ошибки.\\n"
                "Отвязать чат — отключить беседу и удалить её роли/очередь.\\n\\n"
                "💬 ЛИЧНЫЕ СООБЩЕНИЯ БОТУ\\n"
                "Начать / Старт — регистрация и открытие меню.\\n"
                "Чат — выбрать беседу; Чат 1, Чат 2 и т. д. — переключить её.\\n"
                "Админ (владелец) — управление ботом; Беседы — список подключений.\\n"
                "Резервная копия — поставить создание копии базы в очередь.\\n"
                "Рассылка текст — подготовить рассылку; Подтвердить рассылку / Отменить рассылку — завершить её.\\n\\n"
                "ℹ️ Команды пишутся без /, регистр не важен. ID — числовой VK ID. "
                "Настройки персональны для каждой беседы. Время и отчёты — по Москве."
            )
        elif cmd in ("тихий вкл", "тихий выкл"):
            quiet = int(cmd.endswith("вкл"))
            self.run(
                "INSERT INTO preferences(peer,user,quiet) VALUES(?,?,?) ON CONFLICT(peer,user) "
                "DO UPDATE SET quiet=excluded.quiet",
                peer,
                user,
                quiet,
            )
            reply(
                "🔕 Оставлю только напоминание об атаке."
                if quiet
                else "🔔 Подтверждения возвращены."
            )
        elif cmd == "напоминание":
            reply(
                f"Сейчас напомню за {self.prefs(peer,user)[0]} сек. Выберите время.",
                keyboard([[f"Напоминание {n}" for n in group] for group in ((5, 10), (30, 60))]),
            )
        elif m := re.fullmatch(r"напоминание (\d+)", cmd):
            if m[1] not in ("5", "10", "30", "60"):
                reply("Доступно 5, 10, 30 или 60 секунд.")
            else:
                self.run(
                    "INSERT INTO preferences(peer,user,lead) VALUES(?,?,?) ON CONFLICT(peer,user) "
                    "DO UPDATE SET lead=excluded.lead",
                    peer,
                    user,
                    int(m[1]),
                )
                reply(f"Напомню за {m[1]} сек. Уже отправленные напоминания не повторятся.")
        elif cmd in ("диагностика", "горилла"):

            def status(kind, uid=0):
                row = self.one("SELECT value FROM meta WHERE key=?", f"{kind}:{peer}:{uid}")
                return row[0] if row else "нет данных"

            on, mins = self.one(f"SELECT enabled,minutes FROM settings WHERE {where}", peer, user)
            last = self.one("SELECT MAX(ts) FROM requests WHERE peer=? AND user=?", peer, user)[0]
            seen = (
                datetime.fromtimestamp(last, MSK).strftime("%d.%m %H:%M:%S")
                if last
                else "не получена"
            )
            reply(
                f"🦍 Gorilla Bot · club{-self.game}\n"
                f"Мой таймер · {'вкл' if on else 'выкл'} · {mins} мин.\n"
                f"Моя команда атаки · {seen}\nПоследнее сообщение игры · {status('game')}\n"
                f"Проверка через API · {status('lookup')}\nМоё последнее напоминание · {status('delivery', user)}\nЛС · {status('dmstatus', user)}\nВремя по Москве.",
                None,
            )
        elif cmd in ("проверка упоминания", "тест упоминания", "тест"):
            name = self.one("SELECT name FROM players WHERE vk_id=?", user)[0]
            reply(f"🔔 {mention(user, name)}, проверка упоминания. Таймер не изменён.", None)
        elif cmd == "интервал":
            reply(
                "Выберите интервал, минут:",
                keyboard(
                    [[f"Интервал {n}" for n in group] for group in (INTERVALS[:3], INTERVALS[3:])]
                    + [["Интервал авто"]]
                ),
            )
        elif m := re.fullmatch(r"интервал (\d+)", cmd):
            if int(m[1]) in INTERVALS:
                self.toggle(peer, user, "auto", 0)
                self.run(f"UPDATE settings SET minutes=? WHERE {where}", int(m[1]), peer, user)
                reply(f"Интервал: {m[1]} мин. Действует со следующей атаки.")
            else:
                reply("Доступны интервалы: 5, 7, 8, 9, 10.")
        elif cmd == "мой таймер":
            pid, name = self.one("SELECT pid,name FROM players WHERE vk_id=?", user)
            on, mins = self.one(f"SELECT enabled,minutes FROM settings WHERE {where}", peer, user)
            t = self.one(f"SELECT due,'estimated' FROM estimates WHERE {where}", peer, user)
            if not t:
                t = self.one(
                    f"SELECT due,state FROM timers WHERE {where} AND state!='cancelled'", peer, user
                )
            left = max(0, t[0] - now) if t else 0
            lead, quiet = self.prefs(peer, user)
            mode = "авто" if self.option(peer, user, "auto") else "вручную"
            dm = "вкл" if self.option(peer, user, "лс", 0) else "выкл"
            repeat = (
                "вкл"
                if self.option(peer, user, "повтор") and self.option(peer, 0, "повторы")
                else "выкл"
            )
            reply(
                f"{mention(user, name)}\nVK ID: {user}\nID в боте: {pid}\n"
                f"Таймер: {'вкл' if on else 'выкл'}, интервал {mins} мин. ({mode})\nЛС {dm} · Повтор {repeat}\n"
                f"Напоминание за {lead} сек. · Тихий режим {'вкл' if quiet else 'выкл'}\n"
                + (
                    "Расчёт по команде без подтверждения игры.\n"
                    if t and t[1] in ("estimated", "sent_estimated")
                    else ""
                )
                + (f"До атаки: {left // 60}:{left % 60:02d}" if left else "Активного таймера нет.")
            )
        elif cmd == "моя статистика":
            reply(self.stats(peer, user, now))
        else:
            return False
        return True

    def tick(self, send, now=None):
        live = now is None
        if live and time.time() >= self.next_backup:
            self.next_backup = time.time() + 15
            with self.lock:
                try:
                    self.backup(int(time.time()))
                except Exception as exc:
                    logging.exception("Ошибка копирования")
                    with self.db:
                        self.log_action(
                            int(time.time()), 0, 0, "Ошибка копии · " + type(exc).__name__
                        )
        now = int(now or time.time())
        with self.lock, self.db:
            # Даём игре время ответить. Повтор команды не сдвигает отсчёт.
            if self.fallback:
                self.run(
                    """
                    INSERT OR REPLACE INTO timers
                    SELECT e.peer,e.user,e.started,e.due,'estimated' FROM estimates e
                    JOIN settings s ON s.peer=e.peer AND s.user=e.user
                    WHERE s.enabled=1 AND e.started<=? AND NOT EXISTS
                    (SELECT 1 FROM timers t WHERE t.peer=e.peer AND t.user=e.user
                     AND t.state!='cancelled' AND t.due>e.started)
                """,
                    now - self.window,
                )
                self.run("DELETE FROM estimates WHERE started<=?", now - self.window)
            else:
                self.run("DELETE FROM estimates")
                self.run("UPDATE timers SET state='cancelled' WHERE state='estimated'")
            rows = self.db.execute(
                "SELECT t.peer,t.user,t.started,t.due,p.name,t.state FROM timers t "
                "LEFT JOIN players p ON p.vk_id=t.user "
                "LEFT JOIN preferences f ON f.peer=t.peer AND f.user=t.user "
                "WHERE t.state IN ('pending','estimated') AND t.due<=? "
                "AND t.due-COALESCE(f.lead,?)<=? ORDER BY t.due,t.peer,t.user",
                (now + 60, LEAD, now),
            ).fetchall()
            error = self.notify(rows, send, now)
        with self.lock, self.db:
            day = datetime.fromtimestamp(now, MSK).date()
            if self.report_day != day:
                self.reports(now)
                self.report_day = day
            self.process_jobs(send, now)
        if error:
            raise error
