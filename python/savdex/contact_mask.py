"""
Контакты в свободном тексте: почта, ссылки, ники, телефоны.

Одно правило для свободного текста: в чате, объявлениях и описаниях компаний
контакт прячется («[•••]», mask_contacts) — их открывают за раскрытие; в
машинный перевод вместо контакта уходит метка (savdex/translator.py).

У деталей товара правило уже (mask_spec): в них размерные ряды, ГОСТы,
артикулы и штрихкоды, и прятать можно только явный контакт.

У разовой чистки старых текстов (clean_old_*) — третье правило, уже обоих:
она правит чужие записи без их хозяев и без возможности отменить, поэтому
трогает только явный контакт, а спорное оставляет человеку.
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


# ── Детали товара ────────────────────────────────────────────────────

#: Разделитель внутри номера телефона: «90 123-45-67», «(90) 123.45.67»
_SEP = r"[\s()\-–.]{0,3}"

#: Коды узбекских операторов и городов
_CODE = r"(?:20|33|50|55|6[1-79]|7\d|8[78]|9[013-57-9])"

#: Явный телефон: с «+», с 998, девять цифр узбекского номера, «8 9xx …».
#: Рядом нет ни букв, ни других цифр: часть артикула или ГОСТа — не телефон
_SPEC_PHONE = re.compile(
    rf"\+\s?\d(?:{_SEP}\d){{8,14}}(?!\d)"
    r"|(?<![^\W_])(?<![^\W_][-/])(?<!\d[.,])(?:"
    rf"(?:00)?99[\s-]?8{_SEP}{_CODE}(?:{_SEP}\d){{7}}"
    rf"|\(?{_CODE}{_SEP}\d{{3}}{_SEP}\d{{2}}{_SEP}\d{{2}}"
    rf"|[78]{_SEP}[79]\d{{2}}{_SEP}\d{{3}}{_SEP}\d{{2}}{_SEP}\d{{2}}"
    r")(?![^\W_])(?![-/.,]\d)"
)

#: Ссылка: со схемой или «www.», на мессенджер или соцсеть, на страницу
#: сайта. Просто «texno.uz» — имя марки: сайт компании и так виден всем
_SPEC_LINK = re.compile(
    r"https?://\S+|\bwww\.\S+"
    r"|(?<![\w.-])(?:[\w-]+\.)*(?:t\.me|telegram\.me|telegram\.dog|wa\.me|whatsapp\.com"
    r"|viber\.com|viber\.me|m\.me|signal\.me|instagram\.com|facebook\.com)\b(?:/\S*)?"
    r"|\b[\w-]+(?:\.[\w-]+)*\.(?:uz|ru|com|net|org|io|me|tj|kz|kg|tm|su|info|biz|pro"
    r"|shop|store|online|site|app)/\S+",
    re.I,
)

#: Ник после названия мессенджера — через «:» или «@» либо с подчёркиванием
_SPEC_MESSENGER = re.compile(
    r"\b(?:telegram|телеграмм?|tg|тг|whats\s?app|вотсап|ватсап|viber|вайбер|instagram"
    r"|инстаграмм?|insta|инста|skype|скайп)\b"
    r"(?:\s*(?::\s*@?|@)[a-z][a-z0-9_.]{3,}|\s+[a-z][a-z0-9.]*_[a-z0-9_.]+)",
    re.I,
)


def mask_spec(text: str) -> str:
    """Явные контакты в детали товара — «[•••]»; размеры, ГОСТы и артикулы — как есть."""
    for pattern in (_EMAIL, _SPEC_LINK, _SPEC_MESSENGER, _NICK, _SPEC_PHONE):
        text = pattern.sub(MASK, text)

    return text


# ── Разовая чистка старых текстов (manage.py contacts_cleanup) ───────

#: Разделитель внутри номера — без тире: его правило сайта номером не считает
_OLD_SEP = r"[\s()\-.]{0,3}"

#: С кодом страны номер виден и через «/» и «_» — «998/90/123/45/67»
_OLD_WIDE_SEP = r"[\s()\-./_]{0,3}"

#: Номер без «+» и 998: «90 123-45-67», «8 (901) 234-56-78», «8-495-123-45-67»
_OLD_LOCAL = (
    rf"(?:\(?{_CODE}{_OLD_SEP}\d{{3}}{_OLD_SEP}\d{{2}}{_OLD_SEP}\d{{2}}"
    rf"|[78]{_OLD_SEP}(?:[79]\d{{2}}|800){_OLD_SEP}\d{{3}}{_OLD_SEP}\d{{2}}{_OLD_SEP}\d{{2}}"
    r"|[78]\s?\(\d{3,5}\)\s?\d{1,3}[\s-]?\d{2}[\s-]?\d{2}"
    r"|[78][\s-]\d{3}[\s-]\d{3}-\d{2}-\d{2})"
)

#: Явный телефон в тексте. Рядом нет букв и цифр (часть артикула, ГОСТа,
#: ряда размеров), но через «/» или «,» может идти второй телефон
_OLD_PHONE = re.compile(
    rf"\+\s?998{_OLD_WIDE_SEP}\d(?:{_OLD_WIDE_SEP}\d){{8}}(?!\d)"
    rf"|\+\s?\d(?:{_OLD_WIDE_SEP}\d){{8,14}}(?!\d)"
    r"|(?<![^\W_])(?<![^\W_][-/])(?<!\d[.,])(?:"
    rf"(?:00)?99[\s-]?8{_OLD_WIDE_SEP}{_CODE}(?:{_OLD_WIDE_SEP}\d){{7}}|{_OLD_LOCAL})"
    rf"(?:(?![^\W_])(?![-/.,]\d)|(?=[-/.,]{_OLD_LOCAL}(?!\d)))"
)

#: Ник после названия мессенджера: через «:» или «@» либо с цифрой, точкой
#: или подчёркиванием. «Telegram bot», «signal lamp» — обычные слова
_OLD_MESSENGER = re.compile(
    r"\b(?:telegram|телеграмм?|tg|тг|whats\s?app|вотсап|ватсап|viber|вайбер|instagram"
    r"|инстаграмм?|insta|инста|skype|скайп)\b"
    r"(?:\s*(?::\s*@?|@)[a-z][a-z0-9_.]{3,}"
    r"|\s*[\-–—]?\s*(?=[a-z0-9_.]{4})[a-z][a-z0-9_.]*[0-9_.][a-z0-9_]+)",
    re.I,
)

#: Прямо перед числом сказано, что это телефон
_PHONE_LABEL = re.compile(
    r"(?<![^\W_])(?:тел(?:ефон)?|tel(?:efon)?(?:\s+raqam\w*)?|phone|моб(?:ильный)?|mob|факс|fax"
    r"|(?:по|на|наш|мой)\s+номеру?|(?:по)?звон\w*|набер\w*|call|aloqa|bog.?lan\w*"
    r"|qo.?ng.?iroq\w*|whats\s?app|вотсап|ватсап|viber|вайбер|telegram|телеграмм?|тг|tg)"
    r"[\s.:,;№\-–—]{0,5}$",
    re.I,
)

#: Прямо перед числом сказано, что это не телефон: реквизит, артикул, сумма
_NUMBER_LABEL = re.compile(
    r"(?<![^\W_])(?:инн|стир|stir|inn|tin|пинфл|pinfl|jshshir|жшшир|мфо|mfo|оквэд|окэд|oked"
    r"|окпо|огрн|кпп|бин|икпу|mxik|тн\s?вэд|р/с|h/r|сч[её]т\w*|арт|артикул\w*|код\w*|kod|code"
    r"|sku|ean|s/n|sn|модел\w*|model|штрих-?код\w*|гост|ту|лиценз\w*|сертификат\w*"
    r"|свидетельств\w*|договор\w*|парти[ияю]|цен[аы]|стоимость|сумм[аы]|оборот|капитал|narxi?"
    r"|price)"
    r"(?:\s+[^\W\d_]+)?[\s.:,;№#/\-–—]{0,5}$",
    re.I,
)

#: Сразу за числом — деньги или единица измерения
_UNIT_AFTER = re.compile(
    r"\s?(?:[$€₽]|(?:сум|сўм|so.?m|sum|uzs|usd|eur|rub|руб(?:лей|ля|ль)?|тенге|доллар\w*"
    r"|млн|млрд|шт|dona|кг|kg|тонн\w*|мм|mm|см|cm|м2|м3|м²|м³)(?![^\W_]))",
    re.I,
)

#: Числа через пробел сразу за «телефоном»
_ROW_AFTER = re.compile(r"(?: \d+)+(?![^\W_])")


def _phone_like(text: str, found: re.Match[str]) -> bool:
    """Число похоже на телефон; сказано ли рядом, что это что-то другое."""
    before, number = text[max(0, found.start() - 60) : found.start()], found.group(0)

    if _UNIT_AFTER.match(text, found.end()):
        return False

    if number.startswith("+") or _PHONE_LABEL.search(before):
        return True

    if number.isdecimal():
        # «200123456» — так начинаются и ИНН, «950000000» — сумма
        return not (
            _NUMBER_LABEL.search(before)
            or (len(number) == 9 and number.startswith("20"))
            or re.search(r"0{5}$", number)
        )

    # «50 100 20 25 30 40» — ряд размеров, а не телефон с хвостом; второй
    # телефон следом — ряд из целых номеров (длины: 2-3-2-2, 3-2-3-2-2…)
    row = _ROW_AFTER.match(text, found.end())

    if row and re.fullmatch(r"[\d ]+", number):
        sizes = "".join(str(min(len(n), 9)) for n in row.group(0).split())

        return re.fullmatch(r"(?:3?2322|3?27|13322|9)+", sizes) is not None

    return True


def _clean_old(
    text: str,
    site: Callable[[str], str],
    link: re.Pattern[str],
    messenger: re.Pattern[str],
    phone: re.Pattern[str],
    own: frozenset[str] = frozenset(),
) -> str:
    # Сайт сохранил бы этот текст как есть — чистке в нём делать нечего
    if site(text) == text:
        return text

    while True:
        before = text
        text = _EMAIL.sub(MASK, text)
        text = link.sub(lambda m: m[0] if m[0].casefold() in own else MASK, text)
        text = _NICK.sub(MASK, messenger.sub(MASK, text))
        text = phone.sub(lambda m, t=text: MASK if _phone_like(t, m) else m[0], text)  # type: ignore[misc]

        if phone is _OLD_PHONE:
            # «тел. 90-12-345-67»: разбит непривычно, но назван телефоном
            text = _PHONE.sub(lambda m, t=text: MASK if _named_phone(t, m) else m[0], text)  # type: ignore[misc]

        # Скрытый контакт мог заслонять соседний («номер/номер»): повтор, пока
        # есть что скрывать, — иначе второй запуск чистки менял бы ещё
        if text == before:
            return text


def _named_phone(text: str, found: re.Match[str]) -> bool:
    """Число от 9 до 13 цифр, перед которым прямо сказано «телефон», и не сумма."""
    return (
        9 <= len(re.findall(r"\d", found.group(0))) <= 13
        and _PHONE_LABEL.search(text[max(0, found.start() - 60) : found.start()]) is not None
        and _UNIT_AFTER.match(text, found.end()) is None
    )


def own_domains(name: str | None) -> frozenset[str]:
    """Домены в названии компании — «texno.uz» из «Texno.uz LLC»."""
    return frozenset(
        m.group(0).casefold()
        for m in _LINK.finditer(clean_old_value(name or ""))
        if "/" not in m[0]
    )


def clean_old_text(text: str, own: frozenset[str] = frozenset()) -> str:
    """
    Старый связный текст: телефоны, почта, ссылки и ники — «[•••]»; ИНН,
    артикулы, суммы, размеры и название своей компании (own) — как есть.
    """
    return _clean_old(text, mask_contacts, _LINK, _OLD_MESSENGER, _OLD_PHONE, own)


def clean_old_value(text: str) -> str:
    """Старое короткое значение — название, категория, поле раздела: домен в нём — имя."""
    return _clean_old(text, mask_contacts, _SPEC_LINK, _OLD_MESSENGER, _OLD_PHONE)


def clean_old_spec(text: str) -> str:
    """Старая деталь товара — не шире mask_spec, по которому её сохраняет сайт."""
    return _clean_old(text, mask_spec, _SPEC_LINK, _SPEC_MESSENGER, _SPEC_PHONE)
