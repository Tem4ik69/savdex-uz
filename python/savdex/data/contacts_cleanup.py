"""
Разовая чистка контактов в старых текстах (Н21, решение директора 15.11).

С Н21 телефон, почта, ссылка и ник в свободном тексте прячутся при записи
(contact_mask.mask_contacts). Эта чистка прячет их в том, что записано
раньше:

- объявления: название, описание, условия доставки и оплаты, единица
  измерения и переводы первых четырёх;
- значения полей раздела со свободным вводом, в том числе полей, которых
  у нынешнего раздела уже нет: карточка показывает и их;
- детали товара (spec_*) со свободным вводом;
- компании: название, описание и своя категория;
- ответы компаний на отзывы;
- контакт «Сайт», который не адрес сайта (там прятали телефон или
  ссылку на мессенджер), — становится скрытым (is_public = false):
  владелец увидит его в «Моих контактах» и поправит, данные не теряются.

Отмены нет, поэтому скрывается только однозначный контакт
(contact_mask.clean_old), а что ещё скрыл бы сайт — в счёте «посмотреть
вручную» и остаётся как есть.

Машинный перевод, в котором после чистки остался контакт, удаляется:
фоновый перевод (translation_jobs) сделает его заново по очищенному
тексту, а до того страница показывает оригинал. Так — только название и
описание: условия фоновый перевод не переводит, а переводы загруженного
из книги (source = import) писал человек.

Запись — по одной: строка перечитывается под замком и меняется целиком
вместе с поиском. Прервали — готовое остаётся готовым, второй запуск
доделает остальное. Правка владельца, пришедшая во время чистки, не
теряется. Ошибка базы — только таблица и номер: в её тексте бывает сама
строка.

updated_at не трогаем: это не правка владельца (порядок «Моих
объявлений», lastmod карты сайта). Отчёт — числа и номера записей, без
самих текстов: журналы видны многим.

Адреса страниц не меняются: сайт при правке названия их тоже не меняет.
Сколько адресов с номером из прежнего названия — в отчёте.

manage.py contacts_cleanup — посчитать; --apply — записать. На боевом —
только после релиза и свежей копии базы.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

from django.db import DatabaseError, connection, transaction

from savdex.contact_mask import MASK, clean_old, mask_contacts, mask_spec, slug_has_phone
from savdex.guards import allowed_writes
from savdex.web import specs
from savdex.web.companies import website_ok
from savdex.web.company_profile_actions import _search_text as company_search_text
from savdex.web.listing_actions import _search_text as listing_search_text

#: Строк за одно чтение
BATCH = 500

#: Связный текст объявления и его машинные переводы
_LISTING_TEXT = ("title", "description", "delivery_terms", "payment_terms")
#: Из них переводит сайт сам (translation_jobs.translate_listing)
_MACHINE = ("title", "description")
_LISTING_I18N = tuple(f"{column}_i18n" for column in _LISTING_TEXT)

#: Ширина строковых столбцов: «[•••]» на знак длиннее самой короткой ссылки
_LENGTH = {"title": 255, "unit": 255, "value": 255, "name": 255, "custom_category": 80}

Row = dict[str, Any]


class CleanupError(Exception):
    """База отказала: только где, без её текста — в нём бывают данные строки."""


@dataclass
class Plan:
    """Что сделать со строкой."""

    changes: Row = field(default_factory=dict)
    #: Остался текст, который сайт при сохранении скрыл бы
    doubtful: bool = False
    #: В адресе страницы — номер из прежнего названия
    slug: bool = False

    def text(self, row: Row, column: str, site: Callable[[str], str] = mask_contacts) -> None:
        """Столбец с текстом."""
        old = row[column]

        if not isinstance(old, str):
            return

        new = clean_old(old, site)[: _LENGTH.get(column)]

        if new != old:
            self.changes[column] = new

        self.doubtful |= site(new) != new

    def translations(self, row: Row, column: str) -> None:
        """Столбец {язык: перевод} текста из column."""
        old = _parsed(row[f"{column}_i18n"])

        if not isinstance(old, dict):
            # Не переводы: не трогать, но контакт в них человеку показать
            self.doubtful |= old is not None and mask_contacts(str(old)) != str(old)

            return

        machine = column in _MACHINE and row["source"] != "import"
        original = str(self.changes.get(column, row[column]) or "")
        new: Row = {}

        for locale, value in old.items():
            if not isinstance(value, str):
                new[locale] = value

                continue

            cleaned = clean_old(value)
            left = mask_contacts(cleaned) != cleaned
            fewer = cleaned.count(MASK) < original.count(MASK)

            # В переводе остался контакт, скрытый в оригинале: язык — заново.
            # Оригинал скрыт раньше — это перевод старого текста, вернувшийся
            # во время чистки
            if machine and ((column in self.changes and (left or fewer)) or (left and fewer)):
                continue

            new[locale] = cleaned
            self.doubtful |= left

        if new != old:
            self.changes[f"{column}_i18n"] = new or None


@dataclass(frozen=True)
class Part:
    """Часть чистки: откуда строки (t — сама таблица) и что с ними делать."""

    table: str
    select: str
    where: str
    plan: Callable[[Row], Plan]
    #: Что пересчитать вместе с изменёнными столбцами
    derived: Callable[[Row], Row] = lambda _: {}
    #: Чей номер показать человеку: у поля — объявления, у контакта — компании
    shown: str = "id"


@dataclass
class Report:
    """Итог по части: номера записей и счёт по полям — без текстов."""

    changed: list[int] = field(default_factory=list)
    fields: Counter[str] = field(default_factory=Counter)
    doubtful: list[int] = field(default_factory=list)
    slugs: list[int] = field(default_factory=list)
    #: Номера строк таблицы, которые база не дала записать
    failed: list[int] = field(default_factory=list)


def _parsed(value: Any) -> Any:  # noqa: ANN401
    """Столбец json: драйвер отдаёт его то строкой, то уже разобранным."""
    if not isinstance(value, str):
        return value

    try:
        return json.loads(value)
    except ValueError:
        return value


# ── Правила по частям ────────────────────────────────────────────────


def _listing(row: Row) -> Plan:
    plan = Plan(slug=slug_has_phone(row["slug"]))

    for column in _LISTING_TEXT:
        plan.text(row, column)
        plan.translations(row, column)

    plan.text(row, "unit")

    return plan


def _listing_search(row: Row) -> Row:
    return {"search_text": listing_search_text({**row, "title_i18n": _parsed(row["title_i18n"])})}


def _attribute(row: Row) -> Plan:
    plan = Plan()

    if row["key"] in specs.FREE_KEYS:
        plan.text(row, "value", mask_spec)
    elif not _chosen(row):
        plan.text(row, "value")

    return plan


def _chosen(row: Row) -> bool:
    """Не свободный ввод (wizard_actions._field_value): вариант из списка, флажок, картинка."""
    return (
        row["key"].startswith(specs.PREFIX)
        or row["type"] in ("boolean", "image")
        or (row["type"] == "select" and bool(_parsed(row["options"])))
    )


def _company(row: Row) -> Plan:
    plan = Plan(slug=slug_has_phone(row["slug"]))

    for column in ("name", "description", "custom_category"):
        plan.text(row, column)

    return plan


def _reply(row: Row) -> Plan:
    plan = Plan()
    plan.text(row, "reply")

    return plan


def _website(row: Row) -> Plan:
    return Plan() if website_ok(row["value"]) else Plan({"is_public": False})


PARTS: dict[str, Part] = {
    "listings": Part(
        "listings",
        ", ".join(
            f"t.{c}" for c in ("id", *_LISTING_TEXT, *_LISTING_I18N, "unit", "source", "slug")
        )
        + " from listings t",
        "true",
        _listing,
        _listing_search,
    ),
    "attributes": Part(
        "listing_attributes",
        "t.id, t.listing_id, t.key, t.value, f.type, f.options from listing_attributes t "
        "join listings l on l.id = t.listing_id "
        "left join category_fields f on f.category_id = l.category_id and f.key = t.key",
        "true",
        _attribute,
        shown="listing_id",
    ),
    "companies": Part(
        "companies",
        "t.id, t.slug, t.name, t.legal_name, t.description, t.custom_category from companies t",
        "true",
        _company,
        company_search_text,
    ),
    "replies": Part(
        "reviews",
        "t.id, t.reply from reviews t",
        "t.reply is not null",
        _reply,
    ),
    "websites": Part(
        "company_contacts",
        "t.id, t.company_id, t.value from company_contacts t",
        "t.type = 'website' and t.is_public",
        _website,
        shown="company_id",
    ),
}


# ── Проход ───────────────────────────────────────────────────────────


def _select(sql: str, params: list[Any]) -> list[Row]:
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        columns = [c.name for c in cursor.description or []]

        return [dict(zip(columns, r, strict=True)) for r in cursor.fetchall()]


def _scan(part: Part) -> Iterator[Row]:
    """Строки части по номеру, пачками."""
    last = 0

    while True:
        try:
            rows = _select(
                f"select {part.select} where {part.where} and t.id > %s order by t.id limit %s",
                [last, BATCH],
            )
        except DatabaseError:
            raise CleanupError(f"{part.table}: не читается после id {last}") from None

        if not rows:
            return

        yield from rows
        last = int(rows[-1]["id"])


def _write(part: Part, row_id: int) -> Plan:
    """
    Одна запись — одна транзакция: перечитать под замком (её могли
    поправить, пока шёл проход), решить заново и записать целиком.
    """
    with transaction.atomic():
        rows = _select(
            f"select {part.select} where {part.where} and t.id = %s for update of t", [row_id]
        )

        if not rows:
            return Plan()

        plan = part.plan(rows[0])

        if plan.changes:
            _update(
                part.table, row_id, {**plan.changes, **part.derived({**rows[0], **plan.changes})}
            )

        return plan


def _update(table: str, row_id: int, changes: Row) -> None:
    sets = ", ".join(f"{column} = %s" for column in changes)
    values = [
        json.dumps(v, ensure_ascii=False) if isinstance(v, dict) else v for v in changes.values()
    ]

    with allowed_writes(table), connection.cursor() as cursor:
        cursor.execute(f"update {table} set {sets} where id = %s", [*values, row_id])


def _pass(part: Part, apply: bool) -> Report:
    report = Report()

    for row in _scan(part):
        plan, number = part.plan(row), int(row[part.shown])

        if apply and plan.changes:
            try:
                plan = _write(part, int(row["id"]))
            except DatabaseError:
                report.failed.append(int(row["id"]))

                continue

        if plan.changes:
            report.changed.append(number)
            report.fields.update(plan.changes.keys())

        if plan.doubtful:
            report.doubtful.append(number)

        if plan.slug:
            report.slugs.append(number)

    return report


def run(apply: bool = False) -> dict[str, Report]:
    """Что в каждой части изменится (apply — и записать)."""
    if apply:
        return {key: _pass(part, apply=True) for key, part in PARTS.items()}

    # Подсчёт — в транзакции только для чтения: записать не даст сама база
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("set transaction read only")

        return {key: _pass(part, apply=False) for key, part in PARTS.items()}
