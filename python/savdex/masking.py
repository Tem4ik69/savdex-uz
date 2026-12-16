"""
Телефоны и почты в журналах сервера — со звёздочками.

Журнал контейнера читают и хранят отдельно от базы, а ответ поставщика
SMS или почтовика повторяет номер и адрес, на который не ушло. Для
разбора сбоя хватает кода ошибки, текста и конца номера.
"""

from __future__ import annotations

import re

_EMAIL = re.compile(r"([A-Za-z0-9])[A-Za-z0-9._%+\-]*@([A-Za-z0-9.\-]+)")

#: Номер: от девяти цифр подряд, между ними — пробел, дефис, скобки или
#: «+», закодированный в адресе (%2B)
_PHONE = re.compile(r"(?:\+|%2B)?\d(?:[\s().\-]{0,2}\d){8,}", re.IGNORECASE)


def _phone(match: re.Match[str]) -> str:
    return "***" + re.sub(r"\D", "", match.group())[-2:]


def masked(value: object) -> str:
    """Текст для журнала: «aziz@mebel.uz» → «a***@mebel.uz», «+998901234567» → «***67»."""
    return _PHONE.sub(_phone, _EMAIL.sub(r"\1***@\2", str(value)))


def http_error(error: BaseException) -> str:
    """
    Сбой запроса httpx для журнала — без адреса. Текст ошибки httpx
    содержит полный адрес запроса, а в нём бывают ключи: api_secret у GA4,
    токен бота в пути у Telegram. Ответ с кодом — «HTTP 403», прочее —
    только вид сбоя («ConnectTimeout»).
    """
    import httpx

    if isinstance(error, httpx.HTTPStatusError):
        return f"HTTP {error.response.status_code}"

    return type(error).__name__
