"""
Текущий пароль ещё раз — перед тем, что меняет доступ к учётной записи:
смена и подтверждение телефона, привязка и отвязка Telegram, смена пароля,
удаление учётной записи.

Открытая сессия — ещё не хозяин учётки, поэтому неверные пароли
считаются: десять за час на учётку, одним счётом на все эти действия, —
и до конца часа ни одно из них не пройдёт. Верный пароль начинает счёт
заново. Попытка засчитывается до проверки пароля, под блокировкой файла
кэша (laravel_cache.update): параллельные запросы предела не обходят.
"""

from __future__ import annotations

import math
import time
from typing import Any

from savdex import laravel_cache
from savdex.web import guard

MAX_FAILURES = 10
WINDOW_SECONDS = 60 * 60


def _key(user_id: int) -> str:
    return f"password_check.{user_id}"


def _take(user_id: int) -> int:
    """Занять попытку: 0 — можно проверять, иначе — сколько минут ждать."""
    now = int(time.time())
    wait = 0

    def count(previous: object) -> laravel_cache.Value:
        nonlocal wait
        entry = previous if isinstance(previous, dict) else {}
        until = entry.get("until")

        if not isinstance(until, int) or until <= now:
            return {"failures": 1, "until": now + WINDOW_SECONDS}

        failures = int(entry.get("failures") or 0)

        if failures >= MAX_FAILURES:
            wait = max(1, math.ceil((until - now) / 60))
        else:
            failures += 1

        return {"failures": failures, "until": until}

    laravel_cache.update(_key(user_id), count, WINDOW_SECONDS)

    return wait


def problem(ctx: Any, user: dict[str, Any], password: object) -> str | None:  # noqa: ANN401
    """Пароль учётки user верен — None, иначе текст ошибки для поля пароля."""
    if not isinstance(password, str) or password == "":
        return str(ctx.t("messages.settings.password_confirm"))

    if (minutes := _take(int(user["id"]))) > 0:
        return str(ctx.t("messages.auth.code_locked", minutes=minutes))

    if not guard.check(password, user["password"]):
        return str(ctx.t("messages.settings.password_wrong"))

    laravel_cache.forget_file(_key(int(user["id"])))

    return None
