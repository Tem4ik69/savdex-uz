"""
Письмо хозяину учётной записи: изменился телефон или Telegram — то, чем
возвращают доступ. Чужая рука в кабинете иначе осталась бы незамеченной.

На почту учётки, только подтверждённую, на языке профиля; нового номера в
письме нет. От настроек уведомлений не зависит. Отправка — после ответа
(later): сбой почты действие не отменяет.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

from savdex.web import locales, mail, ui

#: messages.security.*
PHONE_CHANGED = "phone_changed"
PHONE_CONFIRMED = "phone_confirmed"
TELEGRAM_LINKED = "telegram_linked"
TELEGRAM_UNLINKED = "telegram_unlinked"


def letter(user: dict[str, Any], event: str) -> Callable[[], None]:
    """Отправка письма о событии event; user — строка users."""

    def send() -> None:
        if user["email_verified_at"] is None:
            return

        lang = mail.language(user["locale"])
        root = (os.environ.get("APP_URL") or "http://localhost").rstrip("/")
        subject, body_html, body_text = mail.render(
            "security",
            url=locales.url(root, "/cabinet/settings", lang),
            app_url=root,
            lang=lang,
            fields={"EVENT": ui.t(f"messages.security.{event}", lang)},
        )
        mail.send(str(user["email"]), subject, body_html, body_text)

    return send
