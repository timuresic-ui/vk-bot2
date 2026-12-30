"""Логика бота: разбор сообщений, таймеры, статистика. Сети здесь нет."""

import json
import re
import unicodedata
import zlib
from datetime import timedelta, timezone

MSK = timezone(timedelta(hours=3))
CHAT_BASE = 2_000_000_000
INTERVALS = (5, 7, 8, 9, 10)
LEAD = 5  # за сколько секунд до конца напоминать


def normalize(text):
    text = "".join(
        c
        for c in unicodedata.normalize("NFKC", text or "")
        if unicodedata.category(c) not in ("Cf", "Mn", "Me") or c == "\u0306"
    )
    text = unicodedata.normalize("NFC", text).lower().replace("ё", "е")
    return " ".join(re.findall(r"[a-zа-я0-9]+", text))


def parse_game(text):
    """('win'|'loss', None), ('cooldown', секунды) или None."""
    t = normalize(text)
    if re.search(r"\bваш клан (?:победил|выиграл|одержал победу)\b", t):
        return "win", None
    if re.search(r"\bваш клан (?:проиграл|потерпел поражение)\b", t):
        return "loss", None
    if not re.search(r"\b(?:клан|клана|кланов)\b", t) or "атак" not in t:
        return None
    match = re.search(r"\b(?:через|осталось|осталось ждать)\b(.{0,55})", (text or "").lower(), re.S)
    if not match:
        return None
    tail = match[1]
    clock = re.search(r"\b(\d{1,3}):([0-5]\d)\b", tail)
    if clock:
        return "cooldown", int(clock[1]) * 60 + int(clock[2])
    mins = re.search(r"(\d{1,3})\s*(?:мин(?:ут[аыу]?)?|м)\b", tail)
    secs = re.search(r"(\d{1,4})\s*(?:сек(?:унд[аыу]?)?|с)\b", tail)
    if mins or secs:
        return "cooldown", (int(mins[1]) * 60 if mins else 0) + (int(secs[1]) if secs else 0)
    return None


def command(text):
    text = re.sub(
        r"^\s*(?:\[(?:club|public)\d+\|[^\]]*\]|@gorillabot\b)[\s,]*", "", text or "", flags=re.I
    )
    return normalize(text)


def mention(user, name):
    label = " ".join(re.sub(r"[\[\]|]", "", name or "").split())[:48] or "Игрок"
    return f"[id{int(user)}|{label}]"


def rid(*parts):
    """Постоянный random_id: VK не создаст дубль при повторной отправке."""
    return (zlib.crc32(":".join(map(str, parts)).encode()) & 0x7FFFFFFF) or 1


def keyboard(rows):
    return json.dumps(
        {
            "inline": True,
            "buttons": [
                [
                    {"action": {"type": "text", "label": label[:40]}, "color": "secondary"}
                    for label in row
                ]
                for row in rows
            ],
        },
        ensure_ascii=False,
    )
