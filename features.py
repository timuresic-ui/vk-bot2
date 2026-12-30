"""Статистика, настройки, управление беседами и служебные задачи."""

import os
import re
import sqlite3
from collections import Counter
from datetime import datetime
from pathlib import Path
from shared import MSK, CHAT_BASE, keyboard, rid, mention, parse_game

EXTRA = """
CREATE TABLE IF NOT EXISTS roles(peer INTEGER,user INTEGER,PRIMARY KEY(peer,user));
CREATE TABLE IF NOT EXISTS options(peer INTEGER,user INTEGER,k TEXT,v INTEGER,PRIMARY KEY(peer,user,k));
CREATE TABLE IF NOT EXISTS audit(ts INTEGER,peer INTEGER,actor INTEGER,action TEXT);
CREATE TABLE IF NOT EXISTS jobs(id INTEGER PRIMARY KEY,peer INTEGER,user INTEGER,kind TEXT,
    at INTEGER,expires INTEGER,body TEXT,attempt INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS jobs_at ON jobs(at);
CREATE TABLE IF NOT EXISTS missed(peer INTEGER,user INTEGER,due INTEGER,PRIMARY KEY(peer,user,due));
CREATE TABLE IF NOT EXISTS drafts(owner INTEGER PRIMARY KEY,until INTEGER,body TEXT);
CREATE INDEX IF NOT EXISTS results_by_day ON attacks(peer,ts);
CREATE INDEX IF NOT EXISTS requests_player ON requests(peer,user,ts);
"""
BADGES = [
    ("⚔️ Новобранец", 10),
    ("🛡 Воин", 100),
    ("👑 Легенда", 1000),
    ("🔥 Непобедимый", 10),
    ("⚡ Машина", 100),
]


def midnight(now):
    return int(
        datetime.fromtimestamp(now, MSK)
        .replace(hour=0, minute=0, second=0, microsecond=0)
        .timestamp()
    )


def metrics(rows):
    n = len(rows)
    wins = sum(w for _, w in rows)
    streak = best = 0
    for _, w in rows:
        streak = streak + 1 if w else 0
        best = max(best, streak)
    avg = round((rows[-1][0] - rows[0][0]) / (n - 1)) if n > 1 else None
    return n, wins, streak, best, avg


def percent(w, n):
    return f"{100*w/n:.2f}%".replace(".", ",") if n else "—"


class Features:
    def option(self, p, u, k, default=1):
        row = self.one("SELECT v FROM options WHERE peer=? AND user=? AND k=?", p, u, k)
        return row[0] if row else default

    def toggle(self, p, u, k, v):
        self.run("INSERT OR REPLACE INTO options VALUES(?,?,?,?)", p, u, k, int(v))

    def log_action(self, now, p, u, text):
        self.run("INSERT INTO audit VALUES(?,?,?,?)", now, p, u, text)

    def history(self, p, u, now):
        return self.run(
            "SELECT ts,won FROM attacks WHERE peer=? AND user=? AND ts<=? ORDER BY ts,rowid",
            p,
            u,
            now,
        ).fetchall()

    def stats(self, p, u, now):
        day = midnight(now)
        dt = datetime.fromtimestamp(day, MSK)
        rows = self.history(p, u, now)
        lines = ["📊 Статистика · МСК"]
        for label, start in (
            ("Сегодня", day),
            ("Неделя", day - dt.weekday() * 86400),
            ("Месяц", int(dt.replace(day=1).timestamp())),
            ("Всё время", 0),
        ):
            n, w, s, b, avg = metrics([r for r in rows if r[0] >= start])
            miss = self.one(
                "SELECT COUNT(*) FROM missed WHERE peer=? AND user=? AND due BETWEEN ? AND ?",
                p,
                u,
                start,
                now,
            )[0]
            gap = f"{avg//60}:{avg%60:02d}" if avg is not None else "—"
            lines.append(
                f"{label}: атак {n}, побед {w}, поражений {n-w}\n"
                f"Винрейт {percent(w,n)} · Пропуски {miss}\n"
                f"Серия {s} · Рекорд {b} · Средний интервал {gap}"
            )
        return "\n\n".join(lines)

    def badges(self, p, u, now):
        rows = self.history(p, u, now)
        best = metrics(rows)[3]
        peak = max(Counter(midnight(ts) for ts, _ in rows).values(), default=0)
        values = [len(rows)] * 3 + [best, peak]
        return (
            "🎖 Достижения клана\n"
            + "\n".join(
                f"{'✅' if v>=goal else '▫️'} {label} · {min(v,goal)}/{goal}"
                for (label, goal), v in zip(BADGES, values)
            )
            + "\n\nПервые три — атаки за всё время. Далее — серия побед и атаки за сутки."
        )

    def learn(self, p, u, text, ts, kind, seconds, minutes):
        if not self.option(p, u, "auto"):
            return minutes
        # Остаток сам по себе не равен полному интервалу.
        span = None
        if kind == "cooldown":
            last = self.one(
                "SELECT MAX(ts) FROM attacks WHERE peer=? AND user=? AND ts<=?", p, u, ts
            )[0]
            if last is not None and 0 < ts - last < 600:
                span = ts - last + seconds
        else:
            extra = parse_game(re.sub(r"ваш\s+клан", "клан", text, flags=re.I))
            if extra and extra[0] == "cooldown":
                span = extra[1]
        if (
            span is not None
            and 300 - 2 <= span <= 600 + 2
            and abs(span - round(span / 60) * 60) <= 2
        ):
            minutes = round(span / 60)
            self.run("UPDATE settings SET minutes=? WHERE peer=? AND user=?", minutes, p, u)
        return minutes

    def report(self, p, start):
        rows = self.run(
            "SELECT a.user,COUNT(*),SUM(a.won),p.name FROM attacks a "
            "LEFT JOIN players p ON p.vk_id=a.user WHERE a.peer=? AND a.ts>=? AND a.ts<? "
            "GROUP BY a.user ORDER BY COUNT(*) DESC,SUM(a.won) DESC,a.user",
            p,
            start,
            start + 86400,
        ).fetchall()
        n, w = sum(r[1] for r in rows), sum(r[2] for r in rows)
        lines = [
            datetime.fromtimestamp(start, MSK).strftime("📊 Итоги за %d.%m.%Y · МСК"),
            f"⚔️ Атак {n} · Побед {w} · Поражений {n-w}",
            f"Винрейт {percent(w,n)}",
        ]
        for medal, (uid, count, _, name) in zip("🥇🥈🥉", rows):
            lines.append(f"{medal} {name or 'Игрок'} (id{uid}) · {count} атак")
        return "\n".join(lines)

    def enqueue(self, p, u, kind, at, expires, body, identity):
        self.run(
            "INSERT OR IGNORE INTO jobs(id,peer,user,kind,at,expires,body) VALUES(?,?,?,?,?,?,?)",
            rid(kind, p, u, identity),
            p,
            u,
            kind,
            at,
            expires,
            body,
        )

    def cancel(self, p, u=None):
        extra, args = (" AND user=?", (p, u)) if u is not None else ("", (p,))
        self.run("DELETE FROM estimates WHERE peer=?" + extra, *args)
        self.run("UPDATE timers SET state='cancelled' WHERE peer=?" + extra, *args)
        self.run("UPDATE requests SET state='done' WHERE peer=?" + extra, *args)
        self.run(
            "DELETE FROM jobs WHERE kind IN ('check','repeat','dm','dmrepeat') AND peer=?" + extra,
            *args,
        )

    def admin(self, cmd, msg, now, reply, is_admin):
        p, u = msg["peer_id"], msg["from_id"]
        owner = u == self.owner and u > 0
        dm = p < CHAT_BASE
        if dm and owner:
            if cmd == "админ":
                reply(
                    "🛠 Управление ботом\nБеседы · Журнал · Резервная копия\nРассылка текст → Подтвердить рассылку\n"
                    "Команды конкретной беседы доступны в ней по слову «Админ».",
                    keyboard([["Беседы", "Журнал"], ["Резервная копия"]]),
                )
                return True
            if cmd == "беседы":
                rows = self.run("SELECT peer,title FROM chats ORDER BY peer").fetchall()
                reply(
                    "Подключено бесед · "
                    + str(len(rows))
                    + "\n"
                    + "\n".join(f"{i} · {t}" for i, t in rows)[:3800],
                    None,
                )
                return True
            if cmd == "резервная копия":
                self.toggle(0, 0, "backup", 1)
                self.log_action(now, 0, u, cmd)
                reply("Копирование запланировано. Статус появится в журнале.", None)
                return True
            if cmd in ("подтвердить рассылку", "отменить рассылку"):
                row = self.one("SELECT body FROM drafts WHERE owner=? AND until>=?", u, now)
                self.run("DELETE FROM drafts WHERE owner=?", u)
                if cmd.startswith("отменить") or not row:
                    reply("Рассылка отменена или срок подтверждения истёк.", None)
                    return True
                chats = self.run("SELECT peer FROM chats").fetchall()
                for (peer,) in chats:
                    self.enqueue(
                        peer,
                        0,
                        "broadcast",
                        now,
                        now + 3600,
                        row[0],
                        msg.get("conversation_message_id") or now,
                    )
                self.log_action(now, 0, u, f"Рассылка · {len(chats)} бесед")
                reply(f"В очереди бесед · {len(chats)}", None)
                return True
            if cmd.startswith("рассылка "):
                text = re.sub(r"^\s*рассылка\s+", "", msg["text"], flags=re.I).strip()
                if len(text) > 3000:
                    reply("Не более 3000 символов.", None)
                    return True
                self.run("INSERT OR REPLACE INTO drafts VALUES(?,?,?)", u, now + 300, text)
                reply(
                    "Предпросмотр для всех бесед · 5 минут на подтверждение\n" + text,
                    keyboard([["Подтвердить рассылку"], ["Отменить рассылку"]]),
                )
                return True
        match = re.fullmatch(
            r"(назначить админа|снять админа|сброс таймера) (?:id)?(\d{1,10})", cmd
        )
        switch = re.fullmatch(r"(уведомления|отчеты|повторы|группировка) (вкл|выкл)", cmd)
        if not (
            match
            or switch
            or cmd in ("админ", "журнал", "отвязать чат", "сброс таймеров", "отчет вчера")
        ):
            return False
        if dm and not (owner and cmd == "журнал"):
            reply("Управление беседой доступно в самой беседе.", None)
            return True
        native = owner or is_admin(p, u)
        if not native and not self.one("SELECT 1 FROM roles WHERE peer=? AND user=?", p, u):
            self.log_action(now, p, u, "Отклонена команда управления")
            reply("Недостаточно прав.", None)
            return True
        if cmd == "журнал":
            rows = self.run(
                "SELECT ts,peer,actor,action FROM audit WHERE (? OR peer=?) ORDER BY rowid DESC LIMIT 20",
                dm,
                p,
            ).fetchall()
            reply(
                "📋 Журнал · МСК\n"
                + "\n".join(
                    f"{datetime.fromtimestamp(t,MSK):%d.%m %H:%M} · {q} · {a} · {x}"
                    for t, q, a, x in rows
                ),
                None,
            )
            return True
        if not self.one("SELECT 1 FROM chats WHERE peer=?", p):
            reply("Сначала привяжите беседу.", None)
            return True
        if cmd == "админ":
            flags = [
                f"{k} · {'вкл' if self.option(p,0,k) else 'выкл'}"
                for k in ("уведомления", "отчеты", "повторы", "группировка")
            ]
            reply(
                "🛠 Управление беседой\n"
                + "\n".join(flags)
                + "\nДобавьте «вкл» или «выкл» к названию настройки.\n"
                "Назначить админа ID · Снять админа ID\nСброс таймера ID · Сброс таймеров · Отвязать чат",
                keyboard(
                    [
                        ["Журнал", "Отчёт вчера"],
                        ["Отчёты вкл", "Отчёты выкл"],
                        ["Повторы вкл", "Повторы выкл"],
                    ]
                ),
            )
            return True
        if cmd == "отчет вчера":
            reply(self.report(p, midnight(now) - 86400), None)
            return True
        if (cmd == "отвязать чат" or (match and match[1] != "сброс таймера")) and not native:
            reply("Требуются права администратора VK или владельца бота.", None)
            return True
        if match:
            target = int(match[2])
            if not 0 < target < CHAT_BASE:
                reply("Нужен числовой VK ID игрока.", None)
                return True
            if match[1] == "назначить админа":
                self.run("INSERT OR IGNORE INTO roles VALUES(?,?)", p, target)
            elif match[1] == "снять админа":
                self.run("DELETE FROM roles WHERE peer=? AND user=?", p, target)
            else:
                self.cancel(p, target)
        elif switch:
            self.toggle(p, 0, switch[1], switch[2] == "вкл")
            if cmd == "отчеты выкл":
                self.run("DELETE FROM jobs WHERE peer=? AND kind='report'", p)
        else:
            self.cancel(p)
            if cmd == "отвязать чат":
                for table in ("chats", "roles", "jobs"):
                    self.run(f"DELETE FROM {table} WHERE peer=?", p)
        self.log_action(now, p, u, cmd)
        reply("✅ Выполнено · " + cmd, None)
        return True

    def backup(self, now):
        if self.path == ":memory:":
            return
        day = midnight(now)
        if self.option(0, 0, "last_backup", 0) == day and not self.option(0, 0, "backup", 0):
            return
        root = Path(self.path).resolve().parent / "backups"
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        prefix = Path(self.path).name + "-"
        file = root / (
            prefix + datetime.fromtimestamp(now, MSK).strftime("%Y%m%d-%H%M%S") + ".sqlite"
        )
        tmp = file.with_suffix(".tmp")
        dest = sqlite3.connect(tmp)
        try:
            self.db.backup(dest)
            if dest.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("Повреждённая копия")
        finally:
            dest.close()
        os.replace(tmp, file)
        for old in sorted(root.glob(prefix + "????????-??????.sqlite"))[:-7]:
            old.unlink()
        with self.db:
            self.toggle(0, 0, "last_backup", day)
            self.toggle(0, 0, "backup", 0)
            self.log_action(now, 0, 0, "Копия создана · " + file.name)

    def reports(self, now):
        today = midnight(now)
        for (p,) in self.run("SELECT peer FROM chats").fetchall():
            last = self.option(p, 0, "report_day", 0)
            if last >= today:
                continue
            if (last or now - today < 300) and self.option(p, 0, "отчеты"):
                self.enqueue(
                    p, 0, "report", now, today + 86400, self.report(p, today - 86400), today
                )
            self.toggle(p, 0, "report_day", today)

    def settle(self, p, u, now):
        # Одна возможность на цикл, включая перезапуск после дедлайна.
        row = self.one("SELECT at FROM jobs WHERE peer=? AND user=? AND kind='check'", p, u)
        if row and now >= row[0]:
            self.run("INSERT OR IGNORE INTO missed VALUES(?,?,?)", p, u, row[0] - 30)
        self.run(
            "DELETE FROM jobs WHERE peer=? AND user=? AND kind IN ('check','repeat','dm','dmrepeat')",
            p,
            u,
        )

    def reminder_text(self, row, now):
        p, u, start, due, name, state = row
        left = due - now
        elapsed = max(0, now - start)
        wins = self.one(
            "SELECT COUNT(*) FROM attacks WHERE peer=? AND user=? AND won=1 AND ts BETWEEN ? AND ?",
            p,
            u,
            midnight(now),
            now,
        )[0]
        streak = 0
        for (won,) in self.run(
            "SELECT won FROM attacks WHERE peer=? AND user=? AND ts<=? ORDER BY ts DESC,rowid DESC",
            p,
            u,
            now,
        ):
            if not won:
                break
            streak += 1
        if state == "estimated":
            head = "проверь готовность к атаке."
            timing = "Расчёт по команде · " + (
                f"примерно {left} сек." if left > 0 else "время вышло"
            )
        else:
            head = f"через {left} сек. можно атаковать!" if left > 0 else "пора атаковать!"
            timing = f"Прошло {elapsed//60} мин. {elapsed%60} сек."
        if left < 0:
            timing += f"\nНапоминание опоздало на {-left//60} мин. {-left%60} сек."
        return (
            f"⚔️ {mention(u,name)}, {head}\n⏳ {timing}\n"
            f"🏆 Побед сегодня {wins} · 🔥 Серия {streak}"
        )

    def notify(self, rows, send, now):
        groups = {}
        for row in rows:
            p, u, start, due, name, state = row
            if now - due > self.stale or not self.option(p, 0, "уведомления"):
                self.run("UPDATE timers SET state='expired' WHERE peer=? AND user=?", p, u)
                self.note(p, "delivery", "отменено · истёк срок или отключены уведомления", u)
                continue
            key = (p, due, 0 if self.option(p, 0, "группировка") else u)
            groups.setdefault(key, []).append(row)
        error = None
        for (p, due, _), items in groups.items():
            for offset in range(0, len(items), 10):
                batch = items[offset : offset + 10]
                bodies = [self.reminder_text(row, now) for row in batch]
                payload = dict(
                    peer_id=p,
                    random_id=rid("alert", p, due, *(r[1:3] for r in batch)),
                    message="\n\n".join(bodies) + "\n\nКоманда · клан атака",
                )
                if self.attack_button:
                    payload["keyboard"] = keyboard([["Клан атака", "Моя статистика"]])
                stamp = datetime.fromtimestamp(now, MSK).strftime("%d.%m %H:%M:%S")
                try:
                    send(payload)
                except Exception as exc:
                    for _, u, *rest in batch:
                        self.note(p, "delivery", stamp + " · ошибка отправки, повторю", u)
                    self.log_action(now, p, 0, "Ошибка напоминания · " + type(exc).__name__)
                    error = exc
                    continue
                for (_, u, start, _, name, state), body in zip(batch, bodies):
                    self.note(p, "delivery", stamp + " · VK принял сообщение", u)
                    self.run(
                        "UPDATE timers SET state=? WHERE peer=? AND user=?",
                        "sent_estimated" if state == "estimated" else "sent",
                        p,
                        u,
                    )
                    if self.option(p, u, "лс", 0):
                        self.enqueue(p, u, "dm", now, due + self.stale, body, due)
                    if now < due + 30:
                        self.enqueue(p, u, "check", due + 30, due + 90, mention(u, name), due)
                    else:
                        self.run("INSERT OR IGNORE INTO missed VALUES(?,?,?)", p, u, due)
        return error

    def process_jobs(self, send, now):
        checks = self.run(
            "SELECT id,peer,user,at,expires,body FROM jobs WHERE kind='check' AND at<=? ORDER BY peer,at,user",
            now,
        ).fetchall()
        for jid, p, u, at, expires, body in checks:
            self.run("DELETE FROM jobs WHERE id=?", jid)
            self.run("INSERT OR IGNORE INTO missed VALUES(?,?,?)", p, u, at - 30)
            if (
                now <= expires
                and self.option(p, 0, "повторы")
                and self.option(p, u, "повтор")
                and self.option(p, 0, "уведомления")
            ):
                text = f"🔔 {body}, проверь готовность. После таймера не было команды «клан атака»."
                self.enqueue(p, u, "repeat", at, expires, text, jid)
                if self.option(p, u, "лс", 0):
                    self.enqueue(p, u, "dmrepeat", at, expires, text, jid)
        rows = self.run(
            "SELECT id,peer,user,kind,at,expires,body,attempt FROM jobs "
            "WHERE at<=? ORDER BY CASE kind WHEN 'repeat' THEN 0 WHEN 'dm' THEN 1 "
            "WHEN 'dmrepeat' THEN 2 WHEN 'report' THEN 3 ELSE 4 END,at,peer,user LIMIT 12",
            now,
        ).fetchall()
        combined = set()
        for index, (jid, p, u, kind, at, expires, body, attempt) in enumerate(rows):
            if jid in combined:
                continue
            self.run("DELETE FROM jobs WHERE id=?", jid)
            if not self.one("SELECT 1 FROM chats WHERE peer=?", p):
                continue
            if now > expires or (u and not self.option(p, 0, "уведомления")):
                continue
            if kind in ("repeat", "dmrepeat") and not (
                self.option(p, 0, "повторы") and self.option(p, u, "повтор")
            ):
                continue
            dest = p
            if kind.startswith("dm"):
                if not self.option(p, u, "лс", 0):
                    continue
                dest = u
                title = self.one("SELECT title FROM chats WHERE peer=?", p)[0]
                body_out = f"💬 {title}\n{body}"
            else:
                body_out = body
            batch = [(jid, u, body)]
            if kind == "repeat" and self.option(p, 0, "группировка"):
                for other, q, v, k, when, end, text, tries in rows[index + 1 :]:
                    if (
                        other != jid
                        and other not in combined
                        and q == p
                        and k == kind
                        and when == at
                        and end == expires
                        and tries == attempt
                        and self.option(p, v, "повтор")
                    ):
                        self.run("DELETE FROM jobs WHERE id=?", other)
                        combined.add(other)
                        batch.append((other, v, text))
                        if len(batch) == 10:
                            break
                combined.add(jid)
                body_out = "\n".join(x[2] for x in batch)
            send_id = jid if len(batch) == 1 else rid("combined", *(x[0] for x in batch))
            try:
                send(dict(peer_id=dest, random_id=send_id, message=body_out))
            except Exception as exc:
                self.log_action(now, p, u, f"Ошибка {kind} · {type(exc).__name__}")
                if attempt < 3:
                    for retry_id, uid, text in batch:
                        self.run(
                            "INSERT OR IGNORE INTO jobs VALUES(?,?,?,?,?,?,?,?)",
                            retry_id,
                            p,
                            uid,
                            kind,
                            now + 5 * (2**attempt),
                            expires,
                            text,
                            attempt + 1,
                        )
                if kind.startswith("dm"):
                    self.note(
                        p, "dmstatus", "ошибка · проверьте разрешение сообщений сообщества", u
                    )
            else:
                if kind.startswith("dm"):
                    self.note(p, "dmstatus", "VK принял сообщение", u)
                if kind in ("report", "broadcast"):
                    self.log_action(now, p, 0, "Доставлено в VK · " + kind)
