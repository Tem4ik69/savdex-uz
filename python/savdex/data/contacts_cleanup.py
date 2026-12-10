"""
Разовая чистка контактов в старых текстах (Н21, решение директора 15.11).

С Н21 телефон, почта, ссылка и ник в свободном тексте прячутся при записи
(contact_mask.mask_contacts). Эта чистка прячет их в том, что записано
раньше:

- объявления: название, описание, условия доставки и оплаты, единица
  измерения и переводы первых четырёх;
- значения полей раздела со свободным вводом (строка, текст, число);
- детали товара (spec_*) со свободным вводом;
- компании: название, описание и своя категория;
- ответы компаний на отзывы;
- контакт «Сайт», который не адрес сайта (там прятали телефон или
  ссылку на мессенджер), — становится скрытым (is_public = false):
  владелец увидит его в «Моих контактах» и поправит, данные не теряются.

Чистка осторожнее сайта (contact_mask.clean_old_*): владельца рядом нет, и
вернуть испорченное некому. Она не трогает текст, который сайт сохранил бы
как есть, а из остального прячет только явный контакт: «Texno.uz LLC»,
ИНН, артикулы, суммы и размеры остаются. Что сайт скрыл бы, а чистка
оставила, — в счёте «посмотреть вручную».

Запись — по одной: строка перечитывается под замком и меняется целиком
вместе с поиском. Прервали — готовое остаётся готовым, второй запуск
доделает остальное. Правка владельца, пришедшая во время чистки, не
теряется.

updated_at не трогаем: это не правка владельца (порядок «Моих
объявлений», lastmod карты сайта). Отчёт — числа и номера записей, без
самих текстов: журналы видны многим.

manage.py contacts_cleanup — посчитать; --apply — записать. На боевом —
только после релиза и свежей копии базы.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

from django.db import connection, transaction

from savdex.contact_mask import (
    clean_old_spec,
    clean_old_text,
    clean_old_value,
    mask_contacts,
    mask_spec,
    own_domains,
)
from savdex.guards import allowed_writes
from savdex.web import specs
from savdex.web.companies import website_ok
from savdex.web.company_profile_actions import _search_text as company_search_text
from savdex.web.listing_actions import _search_text as listing_search_text

#: Строк за одно чтение
BATCH = 500

#: Связный текст объявления и его машинные переводы
_LISTING_TEXT = ("title", "description", "delivery_terms", "payment_terms")
_LISTING_I18N = tuple(f"{column}_i18n" for column in _LISTING_TEXT)

#: Ширина строковых столбцов: «[•••]» на знак длиннее самой короткой ссылки
_LENGTH = {"title": 255, "unit": 255, "value": 255, "name": 255, "custom_category": 80}

Row = dict[str, Any]


@dataclass
class Plan:
    """Что сделать со строкой."""

    changes: Row = field(default_factory=dict)
    #: Столбцы, где остался текст, который сайт при сохранении скрыл бы
    doubtful: list[str] = field(default_factory=list)

    def text(
        self,
        row: Row,
        column: str,
        clean: Callable[[str], str],
        site: Callable[[str], str] = mask_contacts,
    ) -> None:
        """Столбец с текстом или переводом {язык: текст}."""
        old = _parsed(row[column]) if column in _LISTING_I18N else row[column]

        if isinstance(old, dict):
            new: Any = {k: clean(v) if isinstance(v, str) else v for k, v in old.items()}
            left = any(site(v) != v for v in new.values() if isinstance(v, str))
        elif isinstance(old, str):
            new = clean(old)[: _LENGTH.get(column)]
            left = site(new) != new
        else:
            return

        if new != old:
            self.changes[column] = new

        if left:
            self.doubtful.append(column)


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


def _parsed(value: Any) -> Any:  # noqa: ANN401
    """Столбец json: драйвер отдаёт его то строкой, то уже разобранным."""
    return json.loads(value) if isinstance(value, str) else value


# ── Правила по частям ────────────────────────────────────────────────


def _listing(row: Row) -> Plan:
    plan = Plan()
    # Компания пишет о себе: «Texno.uz — производитель кирпича»
    own = own_domains(row["company_name"])

    for column in (*_LISTING_TEXT, *_LISTING_I18N):
        plan.text(row, column, lambda text: clean_old_text(text, own))

    plan.text(row, "unit", clean_old_value)

    return plan


def _listing_search(row: Row) -> Row:
    return {"search_text": listing_search_text({**row, "title_i18n": _parsed(row["title_i18n"])})}


def _attribute(row: Row) -> Plan:
    plan = Plan()

    if row["key"] in specs.FREE_KEYS:
        plan.text(row, "value", clean_old_spec, mask_spec)
    elif row["type"] is not None and not _chosen(row):
        plan.text(row, "value", clean_old_value)

    return plan


def _chosen(row: Row) -> bool:
    """Не свободный ввод (wizard_actions._field_value): вариант из списка, флажок, картинка."""
    return row["type"] in ("boolean", "image") or (
        row["type"] == "select" and bool(_parsed(row["options"]))
    )


def _company(row: Row) -> Plan:
    plan = Plan()
    own = own_domains(row["name"])
    # Название пишут и регистрация, и загрузка из файла, и админка — без
    # скрытия: домен в нём («Texno.uz LLC») сайт разрешает
    plan.text(row, "name", clean_old_value)
    plan.text(row, "description", lambda text: clean_old_text(text, own))
    plan.text(row, "custom_category", clean_old_value)

    return plan


def _reply(row: Row) -> Plan:
    plan = Plan()
    own = own_domains(row["company_name"])
    plan.text(row, "reply", lambda text: clean_old_text(text, own))

    return plan


def _website(row: Row) -> Plan:
    return Plan() if website_ok(row["value"]) else Plan({"is_public": False})


PARTS: dict[str, Part] = {
    "listings": Part(
        "listings",
        ", ".join(f"t.{c}" for c in ("id", *_LISTING_TEXT, *_LISTING_I18N, "unit"))
        + ", c.name as company_name from listings t left join companies c on c.id = t.company_id",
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
        "t.id, t.name, t.legal_name, t.description, t.custom_category from companies t",
        "true",
        _company,
        company_search_text,
    ),
    "replies": Part(
        "reviews",
        "t.id, t.reply, c.name as company_name from reviews t "
        "left join companies c on c.id = t.company_id",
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

    while rows := _select(
        f"select {part.select} where {part.where} and t.id > %s order by t.id limit %s",
        [last, BATCH],
    ):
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
        plan = part.plan(row)

        if apply and plan.changes:
            plan = _write(part, int(row["id"]))

        if plan.changes:
            report.changed.append(int(row[part.shown]))
            report.fields.update(plan.changes.keys())

        if plan.doubtful:
            report.doubtful.append(int(row[part.shown]))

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
