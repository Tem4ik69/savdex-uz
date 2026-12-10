"""
Контакты в свободном тексте: почта, ссылки, ники, телефоны.

Одно правило для свободного текста: в чате, объявлениях и описаниях компаний
контакт прячется («[•••]», mask_contacts) — их открывают за раскрытие; в
машинный перевод вместо контакта уходит метка (savdex/translator.py).

У деталей товара правило уже (mask_spec): в них размерные ряды, ГОСТы,
артикулы и штрихкоды, и прятать можно только явный контакт.

У разовой чистки старых текстов (clean_old) — третье правило, уже обоих:
она правит чужие записи без их хозяев и без возможности отменить, поэтому
трогает только однозначный контакт, а спорное оставляет человеку.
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
#
# Отмены у чистки нет, поэтому скрывается только однозначный контакт, а
# остальное, что сайт счёл бы контактом, остаётся человеку («посмотреть
# вручную»). Правило расширяют, только если новый вид номера или ссылки
# не спутать ни с размером, ни с артикулом: забытый номер найдут в
# спорных, а испорченный текст не вернуть.

#: Разделители внутри номера; у номера с +998 — и длинные тире
_S = r"[\s()\-./_]{0,3}"
_W = r"[\s()\-./_‐‑–—−]{0,3}"
_D = "[0-9]"
#: Буквы, вплотную к которым число — часть артикула: «SKU901234567», «М400».
#: Иероглифы и окончания после номера («998901234567ga») — не помеха
_ABC = "A-Za-zА-Яа-яЁё"

#: Номер, который ни с чем не спутать: с кодом страны. «998 500 000 000» без
#: «+» — тройки цифр, так пишут суммы
_SURE_PHONE = re.compile(
    r"(?:\(?\+\s?\(?998|(?<![0-9A-Za-z])(?<![0-9A-Za-z][-/._])"
    rf"(?!998(?:\s{_D}{{3}}){{3}}(?!{_D}))\(?(?:00)?998)"
    rf"{_W}{_CODE}(?:{_W}{_D}){{7}}(?!{_D})"
    rf"|\+998(?:{_W}{_D}){{9}}(?!{_D})"
    rf"|\+7{_S}[3-9]{_D}{{2}}{_S}{_D}{{3}}{_S}{_D}{{2}}{_S}{_D}{{2}}(?!{_D})"
    rf"|\+86{_S}1[3-9]{_D}{_S}{_D}{{4}}{_S}{_D}{{4}}(?!{_D})"
    rf"|\+99[26]{_S}{_D}{{2,3}}{_S}{_D}{{2,3}}{_S}{_D}{{2}}{_S}{_D}{{2}}(?!{_D})"
    # «8 (495) 123-45-67»: и скобки, и дефисы на местах
    rf"|(?<![0-9{_ABC}])(?<![0-9{_ABC}][-/.])[78]\s?\({_D}{{3}}\)\s?{_D}{{3}}-{_D}{{2}}-{_D}{{2}}"
    rf"(?![0-9]|-{_D})"
)

#: Сразу за числом — деньги или единица измерения: не телефон
_UNIT = (
    r"\s?(?:[$€₽×°%]|(?:сум|сўм|so.?m|sum|uzs|usd|eur|rub|руб(?:лей|ля|ль)?|тенге|млн|млрд|шт|dona"
    rf"|кг|kg|г|т|л|мм|mm|см|cm|м|m|м2|м3|м²|м³|кВт|kW|Вт|W|В|V|А|A|x|х)(?![0-9{_ABC}]|\.[{_ABC}]))"
)

#: Номер, каким его пишут: «90 123 45 67», «90 1234567», «90-12-345-67»…
_LOCAL = (
    rf"\(?{_CODE}{_S}(?:{_D}{{7}}|{_D}{{3}}{_S}{_D}{{2}}{_S}{_D}{{2}}"
    rf"|{_D}{{2}}{_S}{_D}{{3}}{_S}{_D}{{2}}|{_D}{{2}}{_S}{_D}{{2}}{_S}{_D}{{3}}"
    rf"|{_D}{{3}}{_S}{_D}{{4}})"
    rf"|[78]{_S}{_D}{{3}}{_S}{_D}{{3}}{_S}{_D}{{2}}{_S}{_D}{{2}}"
)

#: После слова о связи годится и номер другой страны: «тел. +971 50 123 4567»
_NAMED = (
    rf"(?:\+{_D}(?:{_S}{_D}){{8,13}}|(?![0-9]*0{{6}}){_LOCAL})"
    rf"(?!{_D})(?!{_UNIT})(?!\s?-\s?{_D}{{3}}\s)"
)

#: «тел.», «звоните», «WhatsApp», «aloqa uchun», «请致电» — и сразу номер.
#: Несколько номеров через запятую — все
_NAMED_PHONES = re.compile(
    rf"((?:(?<![0-9{_ABC}])(?:тел(?:ефон)?|tel(?:efon)?|phone|call|моб(?:ильный)?|mob|сот|факс|fax"
    r"|(?:по)?звон(?:ите|ить|и)|набер(?:ите|и)|пишите\s+по\s+номеру|наш\s+номер|whats\s?app|вотсап|ватсап|viber|вайбер"
    r"|telegram|телеграмм?|тг|tg|imo|aloqa|алоқа|murojaat|мурожаат|arayın)"
    r"(?:\s+(?:учун|uchun|raqam\w{0,4}|рақам\w{0,4}|по|на|номеру?)){0,2}"
    r"|致电|拨打|电话|手机)"
    rf"[\s.:,№\-–—：]{{0,5}})((?:{_NAMED}|\[•••\])(?:\s?(?:[,;/]|и|va)?\s?(?:{_NAMED}|\[•••\]))*)",
    re.I,
)
_NAMED_PHONE = re.compile(_NAMED, re.I)

#: Без слова о связи — только записи, какими не пишут размеры: «(90) 123 45 67»,
#: «90 123-45-67», «90-123-45-67». Одни пробелы — «75 278 17 19» — в спорные
_GROUPED_PHONE = re.compile(
    rf"(?<![0-9{_ABC}])(?<![0-9{_ABC}][-/.])"
    rf"(?:\({_CODE}\)\s?{_D}{{3}}[\s-]{_D}{{2}}[\s-]{_D}{{2}}|{_CODE}[\s-]{_D}{{3}}-{_D}{{2}}-{_D}{{2}})"
    rf"(?![0-9]|[-/.]{_D})(?!{_UNIT})"
)

#: Рядом — размер, номер товара или документа, сумма: число может быть ими
_NOT_PHONE_NEAR = re.compile(
    rf"(?<![{_ABC}])(?:размер|диаметр|толщин|длин|ширин|высот|плотн|мощн|ряд|номинал|набор|ячейк"
    r"|арт|модел|код|каталож|серийн|номер|oem|оем|детал|запчаст|гост|din|iso|ту\s|тн\s?вэд|сертиф"
    r"|лиценз|патент|договор|контракт|заказ|накладн|инвойс|сч[её]т|лот|парти|инн|стир|stir|inn"
    r"|р/с|цена|цены|сумм|бюджет|стоим|narx|o.?lcham|kod|raqam|model|hisob|shartnoma|size|part"
    r"|sku|serial|price)[^.;!?\n]{0,40}$",
    re.I,
)

#: Почта: имя и адрес — латиница, пробелы — только вокруг «(at)», «[at]»
_SURE_EMAIL = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]{1,64}"
    r"(?:@|\s?(?:\(at\)|\[at\]|\{at\})\s?)"
    r"(?:[A-Za-z0-9-]{1,63}(?:\.|\(dot\)|\[dot\])){1,5}[A-Za-z]{2,24}",
    re.I,
)

#: Адрес страницы — латиница до пробела, скобки, запятой или другой буквы;
#: точка и двоеточие в конце — уже знаки предложения
_URL = r"(?:[A-Za-z0-9/?#&=%_~+@!$*.:-]*[A-Za-z0-9/#=&_-])"

#: Явная ссылка. Голый домен не в счёт: «ASP.NET», «Payme.uz» — это имена
_SURE_LINK = re.compile(
    rf"https?://[A-Za-z0-9]{_URL}?"
    rf"|(?<![A-Za-z0-9.-])www\.[A-Za-z0-9-]+\.{_URL}"
    r"|(?<![A-Za-z0-9.-])(?:t\.me|telegram\.me|telegram\.dog|wa\.me|viber\.me|m\.me|signal\.me"
    rf"|(?:(?:www|api|chat|m)\.)?(?:instagram|whatsapp|facebook)\.com)/{_URL}"
    r"|(?<![A-Za-z0-9.-])[A-Za-z0-9_-]{4,32}\.t\.me(?![A-Za-z0-9.])",
    re.I,
)

#: «сайт: baza.uz», «官网 baza.uz». Без двоеточия «сайт Tilda.com» — речь и не
#: о своём сайте
_NAMED_SITE = re.compile(
    rf"((?:(?<![0-9{_ABC}])(?:веб-?сайт|сайт|web-?site|site|sayt|web)\s?[:：]|(?:网站|官网|网址)[:：]?)\s?)"
    r"(?:[A-Za-z0-9-]{1,63}\.){1,4}"
    rf"(?:uz|ru|com|net|org|io|me|tj|kz|kg|tm|su|info|biz|pro|shop|store|online|site|app)"
    rf"(?![A-Za-z0-9])(?:/{_URL}?)?",
    re.I,
)

#: Ник: с «@» — или после мессенджера: с подчёркиванием, а через двоеточие и
#: с цифрой. «Telegram: marketing», «Telegram bot2024» — услуги, а не ник
_SURE_NICK = re.compile(
    r"(?<![0-9A-Za-z_.@])@(?!(?:USD|EUR|UZS|RUB)[0-9])[A-Za-z][A-Za-z0-9_]{3,31}(?:\.[A-Za-z0-9_]{1,30})*",
    re.A,
)
_MESSENGER_NICK = re.compile(
    rf"(?<![0-9{_ABC}])(?:telegram|телеграмм?|tg|тг|whats\s?app|вотсап|ватсап|viber|вайбер"
    r"|instagram|инстаграмм?|insta|инста|skype|скайп)"
    r"(?:\s?:\s?(?=[A-Za-z0-9_.]{5})[A-Za-z][A-Za-z.]{0,31}[0-9_]"
    r"|(?:\s?[–—-]\s?|\s)(?=[A-Za-z0-9_.]{5})[A-Za-z][A-Za-z0-9.]{0,31}_)[A-Za-z0-9_.]{0,31}"
    r"(?<!\.)",
    re.I,
)


#: Сайт этого не ищет, а человеку показать надо: номер с длинными тире, ник
#: после «телеграмм-канал», «ig:», «wechat:», домены других зон и вплотную к
#: иероглифам
_DOUBTFUL = re.compile(
    rf"(?<!{_D})(?:998{_W})?{_CODE}{_W}{_D}{{3}}{_W}{_D}{{2}}{_W}{_D}{{2}}(?!{_D})"
    rf"|(?:(?<![0-9{_ABC}])(?:telegram|телеграм|телега|tg|тг|instagram|инстаграм|insta?|инста?|ig"
    r"|whats\s?app|viber|wechat|tik\s?tok|facebook|fb|imo|signal|skype)[а-яё]{0,2}|微信)"
    r"(?:[\s-]?(?:канал\w{0,2}|kanal\w{0,4}|id))?"
    r"(?:\s?[:：]\s?@?[a-z][a-z0-9_.]{3,}|[\s–—-]{1,3}[a-z][a-z.]*[0-9_][a-z0-9_.]{2,})"
    r"|(?<![0-9A-Za-z.-])[a-z0-9-]{2,63}\.(?:uz|ru|com|cn|dev|tech|group|market|uk|de|tr|by|ua)(?![0-9A-Za-z])"
    r"|[а-яё0-9-]{2,63}\.рф(?![а-яё])",
    re.I,
)


def doubts(text: str, site: Callable[[str], str] = mask_contacts) -> int:
    """Сколько в тексте похожего на контакт: что скрыл бы сайт и ещё _DOUBTFUL."""
    masked = site(text)

    return masked.count(MASK) - text.count(MASK) + len(_DOUBTFUL.findall(masked))


def _grouped(found: re.Match[str]) -> str:
    """Номер без слова о связи — «[•••]», если это точно не размеры и не артикул."""
    text, number = found.string, found.group(0)

    if _NOT_PHONE_NEAR.search(text, max(0, found.start() - 60), found.start()):
        return number

    # «55-100-20-30» — размеры через дефис
    return number if re.fullmatch(r"\d\d-\d\d[05]-\d\d-\d\d", number) else MASK


def _named(found: re.Match[str]) -> str:
    """Номер после слова о связи; «Tel 50 112 20 25» — ряд размеров."""
    sizes = re.fullmatch(r"(\d\d) \d{3} (\d\d) (\d\d)", found.group(0))

    return found.group(0) if sizes and all(int(n) % 5 == 0 for n in sizes.groups()) else MASK


def clean_old(text: str, site: Callable[[str], str] = mask_contacts) -> str:
    """
    Старый текст: однозначные телефоны, почта, ссылки и ники — «[•••]».
    site — правило, по которому этот текст сохраняет сайт: что оно
    пропускает, чистка не трогает (кроме номера +998 с длинными тире).
    """
    if not doubts(text, site):
        return text

    while True:
        before = text

        for pattern in (_SURE_EMAIL, _SURE_LINK, _SURE_NICK, _MESSENGER_NICK, _SURE_PHONE):
            text = pattern.sub(MASK, text)

        text = _NAMED_SITE.sub(lambda m: m[1] + MASK, text)
        text = _NAMED_PHONES.sub(lambda m: m[1] + _NAMED_PHONE.sub(_named, m[2]), text)
        text = _GROUPED_PHONE.sub(_grouped, text)

        # Скрытый контакт мог заслонять соседний: повтор, пока есть что
        # скрывать, — иначе второй запуск чистки менял бы ещё
        if text == before:
            return text


def slug_has_phone(slug: str | None) -> bool:
    """В адресе страницы остался номер из прежнего названия: «…-90-123-45-67-15»."""
    return (
        re.search(
            rf"(?:^|-)(?:998-?{_CODE}-?{_D}{{3}}-?{_D}{{2}}-?{_D}{{2}}"
            rf"|{_CODE}-?{_D}{{3}}-?{_D}{{2}}-?{_D}{{2}})(?:-|$)",
            slug or "",
        )
        is not None
    )
