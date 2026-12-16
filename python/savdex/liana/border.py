"""
Граница Узбекистана: чья запись и что из неё можно отдать Лиане.

Лиана работает в Claude, а Claude — за границей. Персональные данные
граждан Узбекистана (имена, телефоны, почты, Telegram контактных лиц,
ФИО и ПИНФЛ физлиц, переписка) наружу не уходят; данные компании, этапы,
задачи и суммы — уходят (ТЗ «Тимур — Лиана в SavdEx», раздел 1).

**Кто иностранец.** Решает сервер, не Лиана. Запись иностранная, только
если есть явный иностранный признак — страна компании не Узбекистан или
телефон с кодом страны не +998 — и нет ни одного узбекского: телефон
+998 или без кода страны, почта или сайт на .uz, ИНН из 9 цифр или ПИНФЛ
из 14, страна — Узбекистан. Признаков нет — запись узбекская.

**Второй замок** (leaks): перед отправкой ответ проверяется целиком — нет
ли в нём узбекского телефона, почты на .uz или ПИНФЛ. Нашлось — ответ не
уходит. Имена так не найти: их прячет сборка ответа (tools.py).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from savdex import contact_mask

UZ = "UZ"

#: Подставляется вместо имени человека в свободном тексте узбекской записи
NAME_MASK = "[имя]"

_SPLIT = re.compile(r"[,;\n]+")
_EMAIL_UZ = re.compile(r"\.uz\s*$", re.I)
_PINFL = re.compile(r"(?<!\d)\d{14}(?!\d)")


def _digits(value: str) -> str:
    return re.sub(r"\D", "", value)


def _parts(value: str | None) -> list[str]:
    """Поле с несколькими значениями через запятую, точку с запятой, строки."""
    return [part.strip() for part in _SPLIT.split(value or "") if part.strip()]


def phone_sign(value: str | None) -> str | None:
    """
    «uz», «foreign» или None (номера нет).

    Иностранный — только номер с явным кодом страны («+7 …», «0086 …»),
    не 998. Номер без кода страны не разобрать: считаем узбекским.
    """
    signs = set()

    for part in _parts(value):
        digits = _digits(part)

        if not digits:
            continue

        if part.startswith("+"):
            signs.add("uz" if digits.startswith("998") else "foreign")
        elif part.startswith("00"):
            signs.add("uz" if digits[2:].startswith("998") else "foreign")
        else:
            signs.add("uz")

    return "uz" if "uz" in signs else ("foreign" if signs else None)


def email_sign(value: str | None) -> str | None:
    """Почта на .uz — узбекский признак; другая ничего не говорит."""
    return "uz" if any(_EMAIL_UZ.search(part) for part in _parts(value)) else None


def website_sign(value: str | None) -> str | None:
    host = re.sub(r"^[a-z]+://", "", (value or "").strip().lower()).split("/")[0]

    return "uz" if host.endswith(".uz") else None


def tin_sign(value: str | None) -> str | None:
    """ИНН Узбекистана — 9 цифр, ПИНФЛ — 14."""
    return "uz" if len(_digits(value or "")) in (9, 14) else None


def country_sign(code: str | None) -> str | None:
    if not code:
        return None

    return "uz" if code.strip().upper() == UZ else "foreign"


@dataclass
class Signs:
    """Признаки записи и всего, что к ней привязано."""

    uz: bool = False
    foreign: bool = False

    def add(self, sign: str | None) -> Signs:
        if sign == "uz":
            self.uz = True
        elif sign == "foreign":
            self.foreign = True

        return self

    def merge(self, other: Signs) -> Signs:
        self.uz = self.uz or other.uz
        self.foreign = self.foreign or other.foreign

        return self

    @property
    def is_foreign(self) -> bool:
        return self.foreign and not self.uz


def signs(
    *,
    countries: Iterable[str | None] = (),
    phones: Iterable[str | None] = (),
    emails: Iterable[str | None] = (),
    websites: Iterable[str | None] = (),
    tins: Iterable[str | None] = (),
) -> Signs:
    found = Signs()

    for code in countries:
        found.add(country_sign(code))

    for phone in phones:
        found.add(phone_sign(phone))

    for email in emails:
        found.add(email_sign(email))

    for site in websites:
        found.add(website_sign(site))

    for tin in tins:
        found.add(tin_sign(tin))

    return found


def _name_parts(names: Iterable[str | None]) -> list[str]:
    """Имена целиком и по словам (от трёх букв), длинные — первыми."""
    parts: set[str] = set()

    for name in names:
        clean = " ".join((name or "").split())

        if len(clean) < 3:
            continue

        parts.add(clean)
        parts.update(word for word in re.findall(r"[^\W\d_]{3,}", clean))

    return sorted(parts, key=len, reverse=True)


#: Слова, которые бывают в поле «имя», но именами не являются: их не прятать
#: в названиях задач и сделок
_NOT_NAMES = frozenset(
    {
        "имя", "ооо", "мчж", "ачж", "llc", "ltd", "inc", "admin", "test", "тест",
        "менеджер", "директор", "компания", "company", "клиент", "сотрудник",
        "отдел", "продаж", "поддержка",
    }
)  # fmt: skip

_WORD = re.compile(r"[^\W\d_]{3,}")


def name_words(names: Iterable[str | None]) -> frozenset[str]:
    """
    Словарь известных имён: основы слов от трёх букв в нижнем регистре.
    У слова от четырёх букв — ещё и основы без одной и двух последних:
    «Нодира» узнаётся и в «Нодире», «Каримов» — в «Каримовой».
    """
    stems: set[str] = set()

    for name in names:
        for word in _WORD.findall(name or ""):
            low = word.lower()

            if low in _NOT_NAMES:
                continue

            stems.add(low)
            stems.update(low[:-cut] for cut in (1, 2) if len(low) - cut >= 4)

    return frozenset(stems)


def _known(text: str, known: frozenset[str]) -> str:
    """Слово, у которого основа (без окончания до трёх букв) — из словаря, — «[имя]»."""

    def word(found: re.Match[str]) -> str:
        token = found.group(0)
        low = token.lower()

        for cut in range(4):
            stem = low[: len(low) - cut]

            if len(stem) >= 3 and stem in known:
                return NAME_MASK

        return token

    return _WORD.sub(word, text)


def scrub(
    text: str | None,
    names: Iterable[str | None] = (),
    known: frozenset[str] = frozenset(),
) -> str | None:
    """
    Свободный текст узбекской записи: контакты — «[•••]», имена людей —
    «[имя]». names — люди самой записи (контактное лицо, обратившийся),
    целиком и по словам; known — словарь всех известных имён (name_words):
    в название задачи менеджер мог вписать человека, не привязанного к ней.
    """
    if text is None:
        return None

    clean = contact_mask.mask_contacts(text)

    for part in _name_parts(names):
        clean = re.sub(rf"(?<!\w){re.escape(part)}", NAME_MASK, clean, flags=re.I)

    return _known(clean, known) if known else clean


# ── Второй замок ─────────────────────────────────────────────────────

#: Поля, где ожидаемо то, что замок иначе счёл бы находкой: публичный сайт
#: компании (на .uz) и ИНН юрлица (9 цифр). ПИНФЛ в ИНН замок ловит
_SITE_KEYS = frozenset({"website"})
_TIN_KEYS = frozenset({"tin"})


def _uz_phone(found: str) -> bool:
    """Номер из текста похож на узбекский: +998, 998…, 9 цифр, 8 и 9 цифр."""
    raw = found.strip()
    digits = _digits(raw)

    if raw.startswith("+"):
        return digits.startswith("998")

    if raw.startswith("00"):
        return digits[2:].startswith("998")

    return (
        len(digits) == 9
        or (len(digits) == 12 and digits.startswith("998"))
        or (len(digits) == 11 and digits.startswith("8"))
    )


def _text_leaks(text: str) -> set[str]:
    kinds: set[str] = set()

    def look(found: str) -> str:
        if "@" in found or "(at)" in found.lower() or "[at]" in found.lower():
            if _EMAIL_UZ.search(found):
                kinds.add("почта .uz")
        elif _digits(found) and _uz_phone(found):
            kinds.add("телефон Узбекистана")

        return found

    contact_mask.replace_contacts(text, look)

    if _PINFL.search(text):
        kinds.add("ПИНФЛ")

    return kinds


def leaks(payload: Any, key: str | None = None) -> set[str]:  # noqa: ANN401
    """
    Что в ответе похоже на персональные данные граждан Узбекистана — виды
    находок, без самих значений (их нельзя писать и в журнал).
    """
    if isinstance(payload, Mapping):
        found: set[str] = set()

        for name, value in payload.items():
            found |= leaks(value, str(name))

        return found

    if isinstance(payload, list | tuple):
        found = set()

        for item in payload:
            found |= leaks(item, key)

        return found

    if not isinstance(payload, str):
        return set()

    if key in _SITE_KEYS:
        return set()

    if key in _TIN_KEYS:
        return {"ПИНФЛ"} if len(_digits(payload)) == 14 else set()

    return _text_leaks(payload)
