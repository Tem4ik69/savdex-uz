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

Перевод, в котором после чистки похожего на контакт больше, чем в
оригинале, удаляется: фоновый перевод (translation_jobs) сделает его заново
по очищенному тексту, а до того страница показывает оригинал. Удаляется
только то, что он вернёт: языки TARGETS у названия и описания (русский — у
названия не по-русски), когда перевод включён. Загруженное из книги
(source = import) писал человек — не удаляется. Перевод, внесённый вручную
в админке, по базе от машинного не отличить: записи, которые теряют язык, —
отдельной строкой отчёта.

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

from savdex.contact_mask import MASK, clean_old, doubts, mask_contacts, mask_spec, slug_has_phone
from savdex.guards import allowed_writes
from savdex.translation_jobs import needs_russian
from savdex.translator import TARGETS, enabled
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
    #: Языки, перевод на которые удаляется
    dropped: set[str] = field(default_factory=set)

    def text(self, row: Row, column: str, site: Callable[[str], str] = mask_contacts) -> None:
        """Столбец с текстом."""
        old = row[column]

        if not isinstance(old, str):
            return

        new = clean_old(old, site)[: _LENGTH.get(column)]

        if new != old:
            self.changes[column] = new

        self.doubtful |= doubts(new, site) > 0

    def translations(self, row: Row, column: str) -> None:
        """Столбец {язык: перевод} текста из column."""
        old = _parsed(row[f"{column}_i18n"])

        if not isinstance(old, dict):
            # Не переводы: не трогать, но контакт в них человеку показать
            self.doubtful |= old is not None and doubts(str(old)) > 0

            return

        original = str(self.changes.get(column, row[column]) or "")
        redo = _redone(column, original) if row["source"] != "import" else ()
        new: Row = {}

        for locale, value in old.items():
            if not isinstance(value, str):
                new[locale] = value

                continue

            cleaned = clean_old(value)
            more = doubts(cleaned) > doubts(original)

            # Оригинал скрыт раньше, а след в переводе не скрыт — вернулся
            # перевод старого текста, начатый до чистки
            stale = column in self.changes or cleaned.count(MASK) < original.count(MASK)

            if locale in redo and more and stale:
                self.dropped.add(locale)

                continue

            new[locale] = cleaned
            self.doubtful |= doubts(cleaned) > 0

        if new != old:
            self.changes[f"{column}_i18n"] = new or None


def _redone(column: str, original: str) -> tuple[str, ...]:
    """Языки, которые фоновый перевод сделает заново (translation_jobs.CATCHUP)."""
    if column not in _MACHINE or not enabled():
        return ()

    return (*TARGETS, "ru") if column == "title" and needs_russian(original) else TARGETS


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
    #: Номер записи → языки, которые она теряет до нового перевода
    dropped: dict[int, list[str]] = field(default_factory=dict)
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


def _storable(value: Any) -> Any:  # noqa: ANN401
    """Половинка эмодзи из «\\ud83d» и нулевой знак: база такой текст не примет."""
    if not isinstance(value, str):
        return value

    return value.replace("\0", "").encode("utf-8", "replace").decode("utf-8")


def _update(table: str, row_id: int, changes: Row) -> None:
    sets = ", ".join(f"{column} = %s" for column in changes)
    values = [
        _storable(json.dumps(v, ensure_ascii=False) if isinstance(v, dict) else v)
        for v in changes.values()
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

        if plan.dropped:
            report.dropped[number] = sorted(plan.dropped)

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
