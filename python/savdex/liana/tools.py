"""
Функции шлюза Лианы — только чтение CRM.

Каждая функция — заранее написанный запрос с явным списком столбцов:
что уходит Лиане, видно здесь, а не в базе. Запись узбекская или
иностранная — border.py; у узбекской имена, телефоны, почты, Telegram,
заметки и переписка не отдаются, свободный текст (название лида, сделки,
задачи) — с «[•••]» и «[имя]» вместо контактов и известных имён.

Право на функцию — у служебной учётки Лианы (access, роль «liana»):
отозвали «Лиды · Смотреть» — лиды не отдаются и в карточках.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import connection

from savdex import access
from savdex.crm.models import (
    COMMUNICATION_TYPES,
    CURRENCIES,
    LEAD_SOURCES,
    PROSPECT_KINDS,
)
from savdex.data.models import LEGAL_FORMS
from savdex.liana import border

LEAD = "App\\Models\\Crm\\Lead"
DEAL = "App\\Models\\Crm\\Deal"

#: Сколько записей отдаётся за раз: ответ инструмента у Claude — до
#: ~150 000 знаков
LIMIT = 20
MAX_LIMIT = 50

#: Что видит Лиана вместо спрятанного
HIDDEN = "не передаётся: персональные данные гражданина Узбекистана"


class ToolError(Exception):
    """Ошибка функции — Лиане текстом (isError), а не ошибкой протокола."""


# ── Чтение ───────────────────────────────────────────────────────────


def _rows(query: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
    with connection.cursor() as cursor:
        cursor.execute(query, list(params))
        columns = [column[0] for column in cursor.description or ()]

        return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]


def _local() -> ZoneInfo:
    return ZoneInfo(settings.TIME_ZONE)


def _when(value: datetime | None) -> str | None:
    """Время столбца timestamp (UTC без пояса) — по Ташкенту, до минуты."""
    if value is None:
        return None

    aware = value.replace(tzinfo=UTC) if value.tzinfo is None else value

    return aware.astimezone(_local()).strftime("%Y-%m-%dT%H:%M")


def _day(value: date | None) -> str | None:
    return value.isoformat() if value is not None else None


def _utc(value: datetime) -> datetime:
    """Граница для сравнения со столбцом timestamp: UTC без пояса."""
    return value.astimezone(UTC).replace(tzinfo=None)


def _limit(arguments: Mapping[str, Any]) -> tuple[int, int]:
    try:
        limit = int(arguments.get("limit") or LIMIT)
        offset = int(arguments.get("offset") or 0)
    except (TypeError, ValueError) as error:
        raise ToolError("limit и offset — целые числа") from error

    return max(1, min(limit, MAX_LIMIT)), max(0, offset)


def _id(arguments: Mapping[str, Any], key: str = "id") -> int:
    value = arguments.get(key)

    if isinstance(value, bool) or not isinstance(value, int | str) or not str(value).isdigit():
        raise ToolError(f"{key} — номер записи, целое число")

    return int(value)


def _text_arg(arguments: Mapping[str, Any], key: str) -> str:
    value = arguments.get(key)

    return " ".join(str(value).split())[:120] if isinstance(value, str) else ""


def _tin(value: str | None) -> str | None:
    """ИНН юрлица — да; ПИНФЛ (14 цифр) — персональные данные, нет."""
    return None if len(re.sub(r"\D", "", value or "")) == 14 else value


@dataclass
class Records:
    """Связанные записи одного ответа — каждая читается один раз."""

    admin: access.Admin
    companies: dict[int, dict[str, Any]] = field(default_factory=dict)
    contacts: dict[int, dict[str, Any]] = field(default_factory=dict)
    staff: dict[int, str] = field(default_factory=dict)
    stages: dict[tuple[str, str], tuple[str, str]] = field(default_factory=dict)
    #: Словарь известных имён (border.name_words) — когда понадобится
    known: frozenset[str] | None = None

    def can(self, ability: str) -> bool:
        return self.admin.can(ability)

    def scrub(self, text: str | None, names: Iterable[str | None] = ()) -> str | None:
        """border.scrub со словарём всех известных имён — читается раз на ответ."""
        if self.known is None:
            self.known = border.name_words(
                row["name"]
                for row in _rows(
                    "select name from crm_contacts where deleted_at is null "
                    "union select contact_name from crm_leads where deleted_at is null "
                    "union select contact_person from crm_prospects where deleted_at is null "
                    "union select name from crm_prospects where deleted_at is null "
                    "and kind is distinct from 'company' "
                    "union select contact_person from companies where deleted_at is null "
                    "union select name from companies where deleted_at is null "
                    "and legal_form in ('individual', 'freelancer') "
                    "union select name from users where deleted_at is null"
                )
            )

        return border.scrub(text, names, self.known)

    # ── Загрузка ──

    def load_companies(self, ids: Iterable[int | None]) -> None:
        need = sorted({i for i in ids if i is not None} - set(self.companies))

        if not need:
            return

        for row in _rows(
            "select c.id, c.name, c.legal_name, c.tin, c.legal_form, c.website, c.phone, "
            "c.email, c.telegram, c.whatsapp, c.contact_person, c.address, c.description, "
            "c.status, c.verification_level, co.code as country_code, "
            "(select t.name from country_translations t where t.country_id = co.id "
            " and t.locale = 'ru' limit 1) as country, "
            "(select t.name from city_translations t where t.city_id = c.city_id "
            " and t.locale = 'ru' limit 1) as city "
            "from companies c left join countries co on co.id = c.country_id "
            "where c.id = any(%s) and c.deleted_at is null",
            [need],
        ):
            self.companies[int(row["id"])] = row

    def load_contacts(self, ids: Iterable[int | None]) -> None:
        need = sorted({i for i in ids if i is not None} - set(self.contacts))

        if not need:
            return

        rows = _rows(
            "select id, company_id, name, position, phone, email, telegram, note "
            "from crm_contacts where id = any(%s) and deleted_at is null",
            [need],
        )

        for row in rows:
            self.contacts[int(row["id"])] = row

        self.load_companies(row["company_id"] for row in rows)

    def load_staff(self, ids: Iterable[int | None]) -> None:
        need = sorted({i for i in ids if i is not None} - set(self.staff))

        if need:
            for row in _rows(
                "select id, is_admin, admin_role from users where id = any(%s)", [need]
            ):
                role = row["admin_role"] if row["is_admin"] else None
                self.staff[int(row["id"])] = access.ROLES.get(role or "", "Сотрудник")

    def stage(self, pipeline: str, code: str | None) -> dict[str, Any]:
        if not self.stages:
            for row in _rows("select pipeline, code, name, kind from crm_stages"):
                self.stages[(row["pipeline"], row["code"])] = (row["name"], row["kind"])

        name, kind = self.stages.get((pipeline, code or ""), (code or "—", "open"))

        return {"code": code, "name": name, "kind": kind}

    # ── Признаки ──

    def company_signs(self, company_id: int | None) -> border.Signs:
        row = self.companies.get(company_id or 0)

        if row is None:
            return border.Signs()

        return border.signs(
            countries=[row["country_code"]],
            phones=[row["phone"], row["whatsapp"]],
            emails=[row["email"]],
            websites=[row["website"]],
            tins=[row["tin"]],
        )

    def contact_signs(self, contact_id: int | None) -> border.Signs:
        row = self.contacts.get(contact_id or 0)

        if row is None:
            return border.Signs()

        return border.signs(phones=[row["phone"]], emails=[row["email"]]).merge(
            self.company_signs(row["company_id"])
        )

    def contact_names(self, *ids: int | None) -> list[str | None]:
        return [self.contacts[i]["name"] for i in ids if i is not None and i in self.contacts]

    # ── Представление ──

    def person(self, staff_id: int | None) -> dict[str, Any] | None:
        """Сотрудник SavdEx: номер и роль — без имени."""
        if staff_id is None:
            return None

        return {"id": staff_id, "role": self.staff.get(staff_id, "Сотрудник")}

    def company(self, company_id: int | None, *, full: bool = False) -> dict[str, Any] | None:
        if company_id is None:
            return None

        row = self.companies.get(company_id)

        if row is None or not self.can("companies.view"):
            return {"id": company_id}

        foreign = self.company_signs(company_id).is_foreign
        form = row["legal_form"] or "legal"
        legal = form == "legal"
        out: dict[str, Any] = {
            "id": company_id,
            "foreign": foreign,
            "legal_form": LEGAL_FORMS.get(form, form),
            "country": row["country"],
            "city": row["city"],
        }

        if foreign or legal:
            out |= {"name": row["name"], "legal_name": row["legal_name"], "tin": _tin(row["tin"])}
            out |= {"website": row["website"], "status": row["status"]}
            out["verification_level"] = row["verification_level"]
        else:
            out["name"] = f"{LEGAL_FORMS.get(form, 'Физлицо').lower()} №{company_id}"
            out["hidden"] = HIDDEN

        if foreign:
            out |= {
                "contact_person": row["contact_person"],
                "phone": row["phone"],
                "email": row["email"],
                "telegram": row["telegram"],
                "whatsapp": row["whatsapp"],
                "address": row["address"],
            }
        elif legal:
            out["address"] = self.scrub(row["address"], [row["contact_person"]])

        if full and (foreign or legal):
            out["description"] = (
                row["description"]
                if foreign
                else self.scrub(row["description"], [row["contact_person"]])
            )

        return out

    def contact(self, contact_id: int | None) -> dict[str, Any] | None:
        if contact_id is None:
            return None

        row = self.contacts.get(contact_id)

        if row is None or not self.can("contacts.view"):
            return {"id": contact_id}

        if not self.contact_signs(contact_id).is_foreign:
            return {"id": contact_id, "label": f"контакт №{contact_id}", "hidden": HIDDEN}

        return {
            "id": contact_id,
            "foreign": True,
            "name": row["name"],
            "position": row["position"],
            "phone": row["phone"],
            "email": row["email"],
            "telegram": row["telegram"],
            "note": row["note"],
        }


# ── Лиды и сделки ────────────────────────────────────────────────────

_LEAD_COLUMNS = (
    "id, title, source, company_id, contact_id, contact_name, contact_phone, contact_email, "
    "owner_id, status, lost_reason, note, created_at, stage_changed_at"
)
_DEAL_COLUMNS = (
    "id, title, company_id, contact_id, lead_id, owner_id, amount, currency, stage, "
    "expected_close_at, closed_at, lost_reason, note, created_at, stage_changed_at"
)


def _prepare(records: Records, rows: list[dict[str, Any]]) -> None:
    records.load_contacts(row.get("contact_id") for row in rows)
    records.load_companies(row.get("company_id") for row in rows)
    records.load_staff(row.get("owner_id") for row in rows)


def _lead_signs(records: Records, row: Mapping[str, Any]) -> border.Signs:
    return (
        border.signs(phones=[row["contact_phone"]], emails=[row["contact_email"]])
        .merge(records.company_signs(row["company_id"]))
        .merge(records.contact_signs(row["contact_id"]))
    )


def _deal_signs(records: Records, row: Mapping[str, Any]) -> border.Signs:
    return records.company_signs(row["company_id"]).merge(records.contact_signs(row["contact_id"]))


def _lead(records: Records, row: Mapping[str, Any], *, full: bool = False) -> dict[str, Any]:
    foreign = _lead_signs(records, row).is_foreign
    names = [row["contact_name"], *records.contact_names(row["contact_id"])]
    out: dict[str, Any] = {
        "id": row["id"],
        "foreign": foreign,
        "title": row["title"] if foreign else records.scrub(row["title"], names),
        "stage": records.stage("leads", row["status"]),
        "source": LEAD_SOURCES.get(row["source"] or "", row["source"]),
        "company": records.company(row["company_id"]),
        "contact": records.contact(row["contact_id"]),
        "owner": records.person(row["owner_id"]),
        "created": _when(row["created_at"]),
        "on_stage_since": _when(row["stage_changed_at"]),
    }

    if row["contact_name"] or row["contact_phone"] or row["contact_email"]:
        out["applicant"] = (
            {
                "name": row["contact_name"],
                "phone": row["contact_phone"],
                "email": row["contact_email"],
            }
            if foreign
            else {"hidden": HIDDEN}
        )

    if full:
        out["lost_reason"] = (
            row["lost_reason"] if foreign else records.scrub(row["lost_reason"], names)
        )
        out["note"] = row["note"] if foreign else HIDDEN if row["note"] else None

    return out


def _deal(records: Records, row: Mapping[str, Any], *, full: bool = False) -> dict[str, Any]:
    foreign = _deal_signs(records, row).is_foreign
    names = records.contact_names(row["contact_id"])
    out: dict[str, Any] = {
        "id": row["id"],
        "foreign": foreign,
        "title": row["title"] if foreign else records.scrub(row["title"], names),
        "stage": records.stage("deals", row["stage"]),
        "amount": int(row["amount"] or 0),
        "currency": row["currency"],
        "currency_label": CURRENCIES.get(row["currency"] or "", row["currency"]),
        "expected_close": _day(row["expected_close_at"]),
        "closed": _when(row["closed_at"]),
        "lead_id": row["lead_id"],
        "company": records.company(row["company_id"]),
        "contact": records.contact(row["contact_id"]),
        "owner": records.person(row["owner_id"]),
        "created": _when(row["created_at"]),
        "on_stage_since": _when(row["stage_changed_at"]),
    }

    if full:
        out["lost_reason"] = (
            row["lost_reason"] if foreign else records.scrub(row["lost_reason"], names)
        )
        out["note"] = row["note"] if foreign else HIDDEN if row["note"] else None

    return out


def _list(
    table: str,
    columns: str,
    arguments: Mapping[str, Any],
    *,
    stage_column: str,
) -> list[dict[str, Any]]:
    limit, offset = _limit(arguments)
    where = ["deleted_at is null"]
    params: list[Any] = []

    if stage := _text_arg(arguments, "stage"):
        where.append(f"{stage_column} = %s")
        params.append(stage)

    if "company_id" in arguments:
        where.append("company_id = %s")
        params.append(_id(arguments, "company_id"))

    if arguments.get("open_only"):
        kind = "leads" if table == "crm_leads" else "deals"
        where.append(
            f"{stage_column} not in (select code from crm_stages "
            f"where pipeline = '{kind}' and kind <> 'open')"
        )

    return _rows(
        f"select {columns} from {table} where {' and '.join(where)} "
        "order by stage_changed_at desc nulls last, id desc limit %s offset %s",
        [*params, limit, offset],
    )


def leads(records: Records, arguments: Mapping[str, Any]) -> dict[str, Any]:
    rows = _list("crm_leads", _LEAD_COLUMNS, arguments, stage_column="status")
    _prepare(records, rows)

    return {"leads": [_lead(records, row) for row in rows]}


def deals(records: Records, arguments: Mapping[str, Any]) -> dict[str, Any]:
    rows = _list("crm_deals", _DEAL_COLUMNS, arguments, stage_column="stage")
    _prepare(records, rows)

    return {"deals": [_deal(records, row) for row in rows]}


def _subject_history(
    records: Records, subject_type: str, subject_id: int, foreign: bool, names: list[str | None]
) -> dict[str, Any]:
    out: dict[str, Any] = {}

    if records.can("tasks.view"):
        tasks = _rows(
            f"select {_TASK_COLUMNS} from crm_tasks where deleted_at is null "
            "and subject_type = %s and subject_id = %s order by due_at nulls last, id limit 30",
            [subject_type, subject_id],
        )
        records.load_staff(row["assignee_id"] for row in tasks)
        out["tasks"] = [_task(records, row, foreign=foreign, names=names) for row in tasks]

    if records.can("communications.view"):
        talks = _rows(
            "select id, type, happened_at, summary, body, author_id, contact_id "
            "from crm_communications where subject_type = %s and subject_id = %s "
            "order by happened_at desc, id desc limit 30",
            [subject_type, subject_id],
        )
        records.load_staff(row["author_id"] for row in talks)
        records.load_contacts(row["contact_id"] for row in talks)
        out["communications"] = [_talk(records, row, foreign=foreign) for row in talks]

    return out


def lead(records: Records, arguments: Mapping[str, Any]) -> dict[str, Any]:
    rows = _rows(
        f"select {_LEAD_COLUMNS} from crm_leads where id = %s and deleted_at is null",
        [_id(arguments)],
    )

    if not rows:
        raise ToolError("Лида с таким номером нет")

    _prepare(records, rows)
    row = rows[0]
    out = _lead(records, row, full=True)
    names = [row["contact_name"], *records.contact_names(row["contact_id"])]
    out |= _subject_history(records, LEAD, int(row["id"]), out["foreign"], names)

    if records.can("deals.view"):
        out["deals"] = [
            {"id": deal["id"], "stage": records.stage("deals", deal["stage"])}
            for deal in _rows(
                "select id, stage from crm_deals where lead_id = %s and deleted_at is null",
                [row["id"]],
            )
        ]

    return {"lead": out}


def deal(records: Records, arguments: Mapping[str, Any]) -> dict[str, Any]:
    rows = _rows(
        f"select {_DEAL_COLUMNS} from crm_deals where id = %s and deleted_at is null",
        [_id(arguments)],
    )

    if not rows:
        raise ToolError("Сделки с таким номером нет")

    _prepare(records, rows)
    row = rows[0]
    out = _deal(records, row, full=True)
    names = records.contact_names(row["contact_id"])
    out |= _subject_history(records, DEAL, int(row["id"]), out["foreign"], names)

    return {"deal": out}


# ── Задачи и касания ─────────────────────────────────────────────────

_TASK_COLUMNS = "id, title, description, assignee_id, due_at, done_at, subject_type, subject_id"


def _task(
    records: Records, row: Mapping[str, Any], *, foreign: bool, names: list[str | None]
) -> dict[str, Any]:
    due = row["due_at"]
    overdue = row["done_at"] is None and due is not None and due < _utc(datetime.now(UTC))

    return {
        "id": row["id"],
        "title": row["title"] if foreign else records.scrub(row["title"], names),
        "description": row["description"] if foreign else (HIDDEN if row["description"] else None),
        "due": _when(due),
        "done": _when(row["done_at"]),
        "overdue": overdue,
        "assignee": records.person(row["assignee_id"]),
    }


def _talk(records: Records, row: Mapping[str, Any], *, foreign: bool) -> dict[str, Any]:
    """Касание: что и когда — всем; о чём и как прошло — только иностранцам."""
    foreign = foreign and (
        row["contact_id"] is None or records.contact_signs(row["contact_id"]).is_foreign
    )
    out: dict[str, Any] = {
        "id": row["id"],
        "type": COMMUNICATION_TYPES.get(row["type"] or "", row["type"]),
        "when": _when(row["happened_at"]),
        "author": records.person(row["author_id"]),
        "contact": records.contact(row["contact_id"]),
    }

    if foreign:
        out |= {"summary": row["summary"], "body": row["body"]}
    else:
        out["summary"] = HIDDEN

    return out


def _subjects(
    records: Records, rows: list[dict[str, Any]]
) -> dict[tuple[str, int], tuple[dict[str, Any], bool, list[str | None]]]:
    """Лиды и сделки, к которым относятся задачи: ссылка, иностранный ли, имена."""
    found: dict[tuple[str, int], tuple[dict[str, Any], bool, list[str | None]]] = {}

    for kind, table, columns in (
        (LEAD, "crm_leads", _LEAD_COLUMNS),
        (DEAL, "crm_deals", _DEAL_COLUMNS),
    ):
        ids = sorted({int(r["subject_id"]) for r in rows if r["subject_type"] == kind})

        if not ids:
            continue

        subjects = _rows(
            f"select {columns} from {table} where id = any(%s) and deleted_at is null", [ids]
        )
        _prepare(records, subjects)

        for row in subjects:
            if kind == LEAD:
                foreign = _lead_signs(records, row).is_foreign
                names = [row["contact_name"], *records.contact_names(row["contact_id"])]
                view = _lead(records, row) if records.can("leads.view") else None
            else:
                foreign = _deal_signs(records, row).is_foreign
                names = records.contact_names(row["contact_id"])
                view = _deal(records, row) if records.can("deals.view") else None

            ref = {"type": "lead" if kind == LEAD else "deal", "id": row["id"]}

            if view is not None:
                ref["title"] = view["title"]

            found[(kind, int(row["id"]))] = (ref, foreign, names)

    return found


def tasks(records: Records, arguments: Mapping[str, Any]) -> dict[str, Any]:
    limit, offset = _limit(arguments)
    state = _text_arg(arguments, "state") or "open"
    now = datetime.now(_local())
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    where = {
        "open": ("done_at is null", []),
        "overdue": ("done_at is null and due_at < %s", [_utc(now)]),
        "today": (
            "done_at is null and due_at >= %s and due_at < %s",
            [_utc(start), _utc(start + timedelta(days=1))],
        ),
        "done": ("done_at is not null", []),
    }

    if state not in where:
        raise ToolError("state — open, overdue, today или done")

    condition, params = where[state]
    rows = _rows(
        f"select {_TASK_COLUMNS} from crm_tasks where deleted_at is null and {condition} "
        "order by due_at nulls last, id limit %s offset %s",
        [*params, limit, offset],
    )
    records.load_staff(row["assignee_id"] for row in rows)
    subjects = _subjects(records, rows)
    out = []

    for row in rows:
        key = (str(row["subject_type"] or ""), int(row["subject_id"] or 0))
        ref, foreign, names = subjects.get(key, (None, False, []))
        item = _task(records, row, foreign=foreign, names=names)
        item["subject"] = ref
        out.append(item)

    return {"state": state, "tasks": out}


# ── Компания и потенциальные клиенты ─────────────────────────────────


def company(records: Records, arguments: Mapping[str, Any]) -> dict[str, Any]:
    company_id = _id(arguments)
    records.load_companies([company_id])

    if company_id not in records.companies:
        raise ToolError("Компании с таким номером нет")

    out = records.company(company_id, full=True) or {}

    if records.can("contacts.view"):
        ids = [
            int(row["id"])
            for row in _rows(
                "select id from crm_contacts where company_id = %s and deleted_at is null "
                "order by id limit 30",
                [company_id],
            )
        ]
        records.load_contacts(ids)
        out["contacts"] = [records.contact(i) for i in ids]

    if records.can("leads.view"):
        rows = _list("crm_leads", _LEAD_COLUMNS, {"company_id": company_id}, stage_column="status")
        _prepare(records, rows)
        out["leads"] = [_lead(records, row) for row in rows]

    if records.can("deals.view"):
        rows = _list("crm_deals", _DEAL_COLUMNS, {"company_id": company_id}, stage_column="stage")
        _prepare(records, rows)
        out["deals"] = [_deal(records, row) for row in rows]

    return {"company": out}


_PROSPECT_COLUMNS = (
    "id, kind, name, tin, contact_person, phone, email, city, industry, website, source, note, "
    "company_id, mailings_count, last_mailed_at, lead_id, converted_at, unsubscribed_at, "
    "created_at"
)


def _prospect(records: Records, row: Mapping[str, Any]) -> dict[str, Any]:
    foreign = (
        border.signs(
            phones=[row["phone"]],
            emails=[row["email"]],
            websites=[row["website"]],
            tins=[row["tin"]],
        )
        .merge(records.company_signs(row["company_id"]))
        .is_foreign
    )
    kind = row["kind"] or ""
    out: dict[str, Any] = {
        "id": row["id"],
        "foreign": foreign,
        "kind": PROSPECT_KINDS.get(kind, "не указано"),
        "city": row["city"],
        "industry": row["industry"],
        "website": row["website"],
        # «Откуда в базе» — свободный текст (бывает и имя файла)
        "source": row["source"] if foreign else records.scrub(row["source"]),
        "mailings": row["mailings_count"],
        "last_mailed": _when(row["last_mailed_at"]),
        "unsubscribed": row["unsubscribed_at"] is not None,
        "lead_id": row["lead_id"],
        "company_id": row["company_id"],
        "added": _when(row["created_at"]),
    }

    if foreign:
        out |= {
            "name": row["name"],
            "tin": row["tin"],
            "contact_person": row["contact_person"],
            "phone": row["phone"],
            "email": row["email"],
            "note": row["note"],
        }
    elif kind == "company":
        # Название компании — не персональные данные; имя контактного лица
        # в нём прячется, как и контакты
        out["name"] = records.scrub(row["name"], [row["contact_person"]])
        out["tin"] = _tin(row["tin"])
        out["hidden"] = HIDDEN
    else:
        # Физлицо, фрилансер или «не указано»: в названии может быть ФИО
        out["name"] = f"запись №{row['id']}"
        out["hidden"] = HIDDEN + " (у записей не «Компания» прячется и название)"

    return out


def prospects(records: Records, arguments: Mapping[str, Any]) -> dict[str, Any]:
    limit, offset = _limit(arguments)
    where = ["deleted_at is null"]
    params: list[Any] = []

    if source := _text_arg(arguments, "source"):
        where.append("source ilike %s")
        params.append(f"%{source}%")

    if arguments.get("not_in_leads"):
        where.append("lead_id is null")

    rows = _rows(
        f"select {_PROSPECT_COLUMNS} from crm_prospects where {' and '.join(where)} "
        "order by created_at desc, id desc limit %s offset %s",
        [*params, limit, offset],
    )
    records.load_companies(row["company_id"] for row in rows)

    return {"prospects": [_prospect(records, row) for row in rows]}


# ── Обзор и поиск ────────────────────────────────────────────────────


def overview(records: Records, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Только числа — персональных данных в них нет."""
    out: dict[str, Any] = {}

    if records.can("leads.view"):
        out["leads_by_stage"] = [
            {**records.stage("leads", row["status"]), "count": row["n"]}
            for row in _rows(
                "select status, count(*) as n from crm_leads where deleted_at is null "
                "group by status order by n desc"
            )
        ]

    if records.can("deals.view"):
        out["deals_by_stage"] = [
            {
                **records.stage("deals", row["stage"]),
                "currency": row["currency"],
                "count": row["n"],
                "amount": int(row["total"] or 0),
            }
            for row in _rows(
                "select stage, currency, count(*) as n, sum(amount) as total from crm_deals "
                "where deleted_at is null group by stage, currency order by n desc"
            )
        ]

    if records.can("tasks.view"):
        now = _utc(datetime.now(UTC))
        [row] = _rows(
            "select count(*) filter (where done_at is null) as open, "
            "count(*) filter (where done_at is null and due_at < %s) as overdue "
            "from crm_tasks where deleted_at is null",
            [now],
        )
        out["tasks"] = {"open": row["open"], "overdue": row["overdue"]}

    if records.can("prospects.view"):
        [row] = _rows(
            "select count(*) as total, count(lead_id) as in_leads, "
            "count(unsubscribed_at) as unsubscribed from crm_prospects where deleted_at is null"
        )
        out["prospects"] = {
            **row,
            "by_source": [
                {"source": records.scrub(item["source"]), "count": item["count"]}
                for item in _rows(
                    "select coalesce(source, '') as source, count(*) as count "
                    "from crm_prospects where deleted_at is null "
                    "group by 1 order by 2 desc limit 15"
                )
            ],
        }

    return out


def _visible(query: str, *values: Any) -> bool:
    """
    Совпадение видно в самом ответе: иначе поиск по спрятанному имени
    подтвердил бы, что такой человек есть в CRM.
    """
    needle = query.lower()

    return any(isinstance(value, str) and needle in value.lower() for value in values)


def find(records: Records, arguments: Mapping[str, Any]) -> dict[str, Any]:
    query = _text_arg(arguments, "query")

    if len(query) < 2:
        raise ToolError("query — от двух знаков: название компании, ИНН, слово из лида")

    like = f"%{query}%"
    # Сам запрос назад не отдаётся: в нём может быть имя или телефон
    out: dict[str, Any] = {}

    if records.can("companies.view"):
        ids = [
            int(row["id"])
            for row in _rows(
                "select id from companies where deleted_at is null and "
                "(name ilike %s or legal_name ilike %s or tin = %s) order by id desc limit 100",
                [like, like, query],
            )
        ]
        records.load_companies(ids)
        views = [records.company(i) or {} for i in ids]
        out["companies"] = [
            v for v in views if _visible(query, v.get("name"), v.get("legal_name"), v.get("tin"))
        ][:MAX_LIMIT]

    for key, ability, table, columns, build in (
        ("leads", "leads.view", "crm_leads", _LEAD_COLUMNS, _lead),
        ("deals", "deals.view", "crm_deals", _DEAL_COLUMNS, _deal),
    ):
        if not records.can(ability):
            continue

        rows = _rows(
            f"select {columns} from {table} where deleted_at is null and title ilike %s "
            "order by id desc limit 100",
            [like],
        )
        _prepare(records, rows)
        views = [build(records, row) for row in rows]
        out[key] = [v for v in views if _visible(query, v["title"])][:MAX_LIMIT]

    if records.can("prospects.view"):
        rows = _rows(
            f"select {_PROSPECT_COLUMNS} from crm_prospects where deleted_at is null and "
            "(name ilike %s or tin = %s or industry ilike %s) order by id desc limit 100",
            [like, query, like],
        )
        records.load_companies(row["company_id"] for row in rows)
        views = [_prospect(records, row) for row in rows]
        out["prospects"] = [
            v for v in views if _visible(query, v.get("name"), v.get("tin"), v.get("industry"))
        ][:MAX_LIMIT]

    return out


# ── Список функций ───────────────────────────────────────────────────

_PAGE = {
    "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIMIT, "default": LIMIT},
    "offset": {"type": "integer", "minimum": 0, "default": 0},
}
_ID = {"id": {"type": "integer", "minimum": 1, "description": "Номер записи"}}


@dataclass(frozen=True)
class Tool:
    name: str
    title: str
    description: str
    ability: str
    properties: dict[str, Any]
    run: Callable[[Records, Mapping[str, Any]], dict[str, Any]]
    required: tuple[str, ...] = ()

    def schema(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": {
                "type": "object",
                "properties": self.properties,
                "required": list(self.required),
                "additionalProperties": False,
            },
            "annotations": {
                "title": self.title,
                "readOnlyHint": True,
                "destructiveHint": False,
                "idempotentHint": True,
                "openWorldHint": False,
            },
        }


TOOLS: dict[str, Tool] = {
    tool.name: tool
    for tool in (
        Tool(
            "savdex_crm_overview",
            "CRM SavdEx: сводка",
            "Сводка CRM SavdEx: лиды и сделки по этапам (с суммами), открытые и "
            "просроченные задачи, база потенциальных клиентов по источникам.",
            "leads.view",
            {},
            overview,
        ),
        Tool(
            "savdex_crm_find",
            "CRM SavdEx: поиск",
            "Найти в CRM SavdEx компании (по названию или ИНН), лиды и сделки (по словам "
            "из названия) и потенциальных клиентов (по названию, ИНН, отрасли). По "
            "именам людей и телефонам не ищет.",
            "leads.view",
            {"query": {"type": "string", "minLength": 2, "maxLength": 120}},
            find,
            ("query",),
        ),
        Tool(
            "savdex_crm_leads",
            "CRM SavdEx: лиды",
            "Список лидов, свежие по этапу сверху. Фильтры: stage — код этапа, "
            "company_id, open_only — только в работе.",
            "leads.view",
            {
                "stage": {"type": "string"},
                "company_id": {"type": "integer", "minimum": 1},
                "open_only": {"type": "boolean"},
                **_PAGE,
            },
            leads,
        ),
        Tool(
            "savdex_crm_lead",
            "CRM SavdEx: карточка лида",
            "Лид целиком: компания, контакт, ответственный, задачи, история касаний, "
            "сделки из него.",
            "leads.view",
            _ID,
            lead,
            ("id",),
        ),
        Tool(
            "savdex_crm_deals",
            "CRM SavdEx: сделки",
            "Список сделок с суммами, свежие по этапу сверху. Фильтры: stage — код "
            "этапа, company_id, open_only — только в работе.",
            "deals.view",
            {
                "stage": {"type": "string"},
                "company_id": {"type": "integer", "minimum": 1},
                "open_only": {"type": "boolean"},
                **_PAGE,
            },
            deals,
        ),
        Tool(
            "savdex_crm_deal",
            "CRM SavdEx: карточка сделки",
            "Сделка целиком: сумма, этап, срок, компания, контакт, задачи, история касаний.",
            "deals.view",
            _ID,
            deal,
            ("id",),
        ),
        Tool(
            "savdex_crm_tasks",
            "CRM SavdEx: задачи",
            "Задачи менеджеров: state — open (все открытые), overdue (просроченные), "
            "today (на сегодня по Ташкенту), done (выполненные).",
            "tasks.view",
            {"state": {"type": "string", "enum": ["open", "overdue", "today", "done"]}, **_PAGE},
            tasks,
        ),
        Tool(
            "savdex_company",
            "SavdEx: карточка компании",
            "Компания на SavdEx: реквизиты, город, сайт, её контакты, лиды и сделки.",
            "companies.view",
            _ID,
            company,
            ("id",),
        ),
        Tool(
            "savdex_crm_prospects",
            "CRM SavdEx: потенциальные клиенты",
            "База потенциальных клиентов (рассылки): source — откуда в базе, например "
            "«Лиана»; not_in_leads — ещё не перенесённые в лиды.",
            "prospects.view",
            {"source": {"type": "string"}, "not_in_leads": {"type": "boolean"}, **_PAGE},
            prospects,
        ),
    )
}
