"""
Контакты в свободном тексте: почта, ссылки, ники, телефоны.

Одно правило на всю площадку: в чате, объявлениях и описаниях компаний
контакт прячется («[•••]», mask_contacts) — их открывают за раскрытие; в
машинный перевод вместо контакта уходит метка (savdex/translator.py).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

#: ChatService::MASK
MASK = "[•••]"

#: Почта, в том числе «name(at)mail.uz», «name [at] mail.uz» (Н21)
_EMAIL = re.compile(
    r"[\w.+-]+\s?(?:@|\(at\)|\[at\]|\{at\})\s?[\w-]+(?:\.[\w-]+)*"
    r"(?:\.|\(dot\)|\[dot\])[a-z]{2,}",
    re.I,
)

#: Ссылки и адреса сайтов без «http» — «savdex.uz/catalog», «wa.me/998…» (Н21)
_LINK = re.compile(
    r"(?:https?://|www\.|t\.me/|wa\.me/)\S+"
    r"|\b[\w-]+(?:\.[\w-]+)*\.(?:uz|ru|com|net|org|io|me|tj|kz|kg|tm|su|info|biz|pro"
    r"|shop|store|online|site|app)\b(?:/\S*)?",
    re.I,
)

#: Ник после названия мессенджера — «telegram ivan_petrov», «тг: ivan.petrov» (Н21)
_MESSENGER = re.compile(
    r"\b(?:telegram|телеграмм?|tg|тг|whats\s?app|вотсап|ватсап|viber|вайбер|instagram"
    r"|инстаграмм?|insta|инста|imo|signal|skype|скайп)\b\s*[:\-–—]?\s*@?[a-z0-9_.]{4,}",
    re.I,
)

#: Ник с «@» — не хвост почты
_NICK = re.compile(r"(?<![\w.])@[a-z0-9_]{4,}", re.I)

#: Телефон: цифры с пробелами, скобками и разделителями «- . / _» (Н21)
_PHONE = re.compile(r"\+?[\d(][\d\s()./_-]{6,}\d")


def replace_contacts(text: str, replace: Callable[[str], str]) -> str:
    """
    Каждый контакт в тексте — почта, ссылка, ник, телефон от девяти цифр —
    заменить на replace(контакт).

    Н21: и адрес с «(at)», и сайт без «http», и ник без «@» после
    названия мессенджера, и телефон с точками, косой чертой и
    подчёркиванием между цифрами.
    """
    for pattern in (_EMAIL, _LINK, _MESSENGER, _NICK):
        text = pattern.sub(lambda m: replace(m.group(0)), text)

    return _PHONE.sub(
        lambda m: replace(m.group(0)) if len(re.findall(r"\d", m.group(0))) >= 9 else m.group(0),
        text,
    )


def mask_contacts(text: str) -> str:
    """ChatService::maskContacts: контакты в тексте — «[•••]»."""
    return replace_contacts(text, lambda _: MASK)


def mask_fields(values: dict[str, Any], keys: tuple[str, ...]) -> None:
    """Контакты в свободном тексте этих полей — «[•••]» (на месте)."""
    for key in keys:
        if isinstance(values.get(key), str):
            values[key] = mask_contacts(values[key])
