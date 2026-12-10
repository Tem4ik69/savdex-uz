"""
Профиль своей компании — форма на Django (этап 5, шаг 33): правка и
создание компании. Копия App\\Http\\Controllers\\Cabinet\\CompanyProfileController::update;
логотип, обложка и файлы — отдельными шагами.

ИНН — правило App\\Rules\\Tin (цифры, не «учебные» последовательности,
9 цифр для Узбекистана, 6–15 для других стран) и одна компания на ИНН.
Запись — как Eloquent: search_text из названия и юридического имени
(событие saving), у новой — адрес из названия, свободный и среди
удалённых (creating); у администратора — строки журнала (companies и
users).

Сверка с настоящим Laravel — tests/test_web_company_profile_actions.py.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from django.db import connection, transaction
from django.http import HttpRequest, HttpResponse

from savdex import audit
from savdex.contact_mask import MASK, mask_fields, replace_contacts
from savdex.guards import allowed_writes
from savdex.tenders.slug import slugify
from savdex.web import analytics, eloquent, ui
from savdex.web import tin as tin_rules
from savdex.web.actions import form
from savdex.web.cabinet import SERVICE_TYPES, _rows, company_of
from savdex.web.city_choice import city_in_country, resolve_other
from savdex.web.companies import has_domain, website_ok
from savdex.web.forms import action, back, flash, input_of, invalid, redirect
from savdex.web.listing_actions import _notify_company, _stamp
from savdex.web.resume_actions import _exists
from savdex.web.search_text import index
from savdex.web.shared import Context
from savdex.web.validation import Check, validate, validated
from savdex.web.views import not_found

#: Приведения Company для сравнения
CASTS = {"is_it_provider": "bool", "it_specializations": "json", "founded_year": "int"}


#: Company::PROFILE_FIELDS — сведения о компании из блока в настройках
PROFILE_FIELDS = (
    "name",
    "legal_name",
    "tin",
    "country_id",
    "city_id",
    "address",
    "employees_range",
    "founded_year",
    "type",
    "description",
    "is_it_provider",
    "it_specializations",
)


#: Реквизиты: заполненные меняются только в настройках и раз в полгода.
#: Остальные сведения меняются когда угодно
LOCKED_FIELDS = ("name", "legal_name", "tin", "address")

#: Свободный текст компании, который видят все: телефон, почта, ник в нём —
#: мимо платного раскрытия, поэтому «[•••]», как в объявлении (Н21)
FREE_TEXT = ("name", "description", "custom_category")


def mask_free_text(fields: dict[str, Any]) -> None:
    """Контакты в названии, описании и своей категории компании — «[•••]» (на месте)."""
    mask_fields(fields, FREE_TEXT)


#: Домен в названии — «Texno.uz LLC»: сайт без пути. Не номер через точки
#: и не ссылка на канал («texno.t.me»)
_DOMAIN = re.compile(r"(?!www\.)(?!.*\bt\.me$)(?:[\w-]+\.)+[a-z]{2,}", re.I)


def mask_changed_text(fields: dict[str, Any], company: dict[str, Any] | None) -> None:
    """
    mask_free_text для правки компании. Название, которое не меняли,
    остаётся с доменом: иначе «Texno.uz LLC» при любом сохранении
    становилось «[•••] LLC» и теряло проверку. Телефон, почта и ссылка на
    мессенджер скрываются и в нём.
    """
    name = fields.get("name")
    kept = (
        company is not None
        and isinstance(name, str)
        and _profile_value("name", name) == _profile_value("name", company.get("name"))
    )
    mask_free_text(fields)

    if kept:
        fields["name"] = replace_contacts(
            str(name), lambda found: found if _DOMAIN.fullmatch(found) else MASK
        )


#: Физлицо и фрилансер: ограничений на смену сведений нет
FREE_FORMS = ("individual", "freelancer")

#: Сведения организации, которых у физлица и фрилансера нет: в их профиле
#: этих полей нет, а пришедшие в запросе не записываются
COMPANY_ONLY = ("legal_name", "address", "founded_year", "employees_range")

#: Телефон в профиле — как при регистрации
PHONE = r"/^\+?\d[\d\s\-()]{8,17}$/"


def locked_fields(company: dict[str, Any]) -> tuple[str, ...]:
    """Какие заполненные сведения меняются только раз в полгода."""
    return () if company.get("legal_form") in FREE_FORMS else LOCKED_FIELDS


def _profile_value(field: str, value: Any) -> str | None:  # noqa: ANN401
    """Company::profileValue: пустое — None, список — отсортирован, флаг «нет» — пусто."""
    if field == "is_it_provider":
        truthy = ("1", "true", "on", "yes")
        on = value if isinstance(value, bool) else str(value).strip().lower() in truthy

        return "1" if on else None

    if field == "it_specializations":
        if isinstance(value, str):
            value = json.loads(value) if value.strip() else []

        items = sorted(str(v) for v in (value or []) if v not in (None, ""))

        return ",".join(items) if items else None

    text = "" if value is None else str(value).strip()

    return text or None


def changed_profile_fields(company: dict[str, Any], data: dict[str, Any]) -> list[str]:
    """Company::changedProfileFields: какие из заполненных реквизитов запрос меняет."""
    changed = []

    for field in locked_fields(company):
        if field not in data:
            continue

        current = _profile_value(field, company.get(field))

        if current is None:
            continue

        if current != _profile_value(field, data[field]):
            changed.append(field)

    return changed


#: По этим сведениям модератор проверял компанию: сменились — проверка заново
VERIFIED_FIELDS = ("name", "legal_name", "tin")

#: Документы, которые подтверждают компанию (CompanyDocument::VERIFICATION_TYPES)
VERIFICATION_DOCUMENTS = ("registration", "license", "certificate", "quality")


def _verified_value(field: str, value: Any) -> str | None:  # noqa: ANN401
    """Сведение для сравнения: регистр и лишние пробелы (у номера — и дефисы) не в счёт."""
    text = _profile_value(field, value)

    if text is None:
        return None

    if field == "tin":
        return str(tin_rules.normalize(text))

    return " ".join(text.split()).casefold()


def replaced_verified_fields(company: dict[str, Any], fields: dict[str, Any]) -> list[str]:
    """Какие из проверенных сведений стали другими; заполнить пустое — не смена."""
    return [
        field
        for field in VERIFIED_FIELDS
        if field in fields
        and (current := _verified_value(field, company.get(field))) is not None
        and current != _verified_value(field, fields[field])
    ]


def save_profile(ctx: Context, company: dict[str, Any], values: dict[str, Any]) -> bool:
    """
    Правка своей компании владельцем. Сменились название, юридическое имя
    или номер — уровень проверки снимается (любой: и «Контакты
    подтверждены» дан прежней компании), а принятые документы проверки
    возвращаются в очередь модератора. Вернуть — снята ли проверка.

    Компания без проверки сохраняется как обычно.
    """
    changed = replaced_verified_fields(company, values)

    with transaction.atomic():
        # Уровень — под замком: модератор мог поставить его только что
        fresh = _rows(
            "select verification_level, verified_at, verified_by from companies "
            "where id = %s for update",
            [company["id"]],
        )[0]
        company.update(fresh)
        level = int(fresh["verification_level"] or 0)
        reset = bool(changed) and level > 0
        before = {field: company.get(field) for field in changed}

        if reset:
            values = {
                **values,
                "verification_level": 0,
                "verified_at": None,
                "verified_by": None,
            }

        eloquent.save(
            ctx,
            "companies",
            company,
            values,
            section="companies",
            model="Company",
            saving=_search_text,
            casts=CASTS,
        )

        if reset:
            _verification_reset(ctx, company, level, before)

    return reset


def _verification_reset(
    ctx: Context, company: dict[str, Any], level: int, before: dict[str, Any]
) -> None:
    """Документы — на проверку заново, строка журнала и уведомление компании."""
    now = _stamp(eloquent.now())

    with allowed_writes("company_documents"), connection.cursor() as cursor:
        cursor.execute(
            "update company_documents set moderation_status = 'pending', moderation_note = null, "
            "moderated_by = null, moderated_at = null, updated_at = %s "
            "where company_id = %s and type = any(%s) and moderation_status = 'approved'",
            [now, company["id"], list(VERIFICATION_DOCUMENTS)],
        )

    # Номер в журнал не пишется: у физлица и фрилансера это ПИНФЛ
    names = [field for field in before if field != "tin"]
    audit.record(
        connection,
        action="updated",
        section="companies",
        actor=None,
        subject_type="App\\Models\\Company",
        subject_id=company["id"],
        subject_label=audit.label(company, "Company", company["id"]),
        changes={
            "before": {**{f: before[f] for f in names}, "verification_level": level},
            "after": {**{f: company[f] for f in names}, "verification_level": 0},
        },
        note="Владелец сменил " + ", ".join(_FIELD_NAMES[f] for f in before) + " — проверка снята",
        ip=audit.client_ip(ctx.request),
    )
    _notify_company(
        ctx,
        company,
        "moderation",
        lambda locale: ui.t("messages.moderation.verification_reset", locale),
        "warning",
        "/cabinet/company",
    )


#: Названия проверенных сведений — для строки журнала
_FIELD_NAMES = {"name": "название", "legal_name": "юридическое название", "tin": "ИНН"}


def _tin(ctx: Context, country: str | None, messages: list[str], *, person: bool = False) -> Check:
    """
    App\\Rules\\Tin: номер по правилам страны (savdex/web/tin.py); текст
    ошибки — свой у каждого случая. Физлицу и фрилансеру в Узбекистане
    годится и ПИНФЛ (14 цифр).
    """

    def passes(value: Any) -> bool:  # noqa: ANN401
        key = tin_rules.problem("" if value is None else str(value), country, person=person)

        if key is not None:
            messages.append(ctx.t(f"messages.tin.{key}"))
            # GA4 (ТЗ-02): где номер не проходит — по стране и причине, без номера
            analytics.tin_validation_failed(ctx, country, key)

        return key is None

    return Check("tin", passes)


def _country_id(data: dict[str, Any], company: dict[str, Any] | None) -> int | None:
    """Страна из запроса, иначе страна компании — для уникальности номера."""
    return _int_or_none(data.get("country_id")) or (company["country_id"] if company else None)


def normalize_tin(data: dict[str, Any], company: dict[str, Any] | None = None) -> None:
    """
    Номер без пробелов и дефисов, буквы заглавные — до проверки и записи.
    Прежний номер компании заново не проверяется: сменили страну — а
    записанный при старой стране номер мешал бы сохранить всё остальное.
    """
    if "tin" not in data:
        return

    data["tin"] = tin_rules.normalize(data["tin"])

    if company is not None and company.get("tin") and data["tin"] == company["tin"]:
        del data["tin"]


def _country_code(data: dict[str, Any], company: dict[str, Any] | None) -> str | None:
    """Country::find($request->integer('country_id'))?->code ?? страна компании."""
    raw = data.get("country_id")

    try:
        key = int(str(raw).strip()) if raw is not None and not isinstance(raw, dict | list) else 0
    except ValueError:
        key = 0

    for country_id in (key, company["country_id"] if company else None):
        if country_id:
            rows = _rows("select code from countries where id = %s", [country_id])

            if rows:
                return str(rows[0]["code"])

    return None


def _unique_tin(
    company_id: int | None,
    country_id: Any = None,  # noqa: ANN401
    *,
    ctx: Context | None = None,
) -> Check:
    """
    Одна компания на номер — в паре со страной (ТЗ-02): у китайской и
    узбекской компании номера могут совпасть. Без удалённых и без своей.
    """

    country = _int_or_none(country_id)

    def passes(value: Any) -> bool:  # noqa: ANN401
        # Страна не известна (ПИНФЛ при регистрации) — по всем, как раньше
        sql = "select count(*) as n from companies where tin = %s and deleted_at is null"
        params: list[Any] = [str(value)]

        if country is not None:
            sql += " and country_id is not distinct from %s"
            params.append(country)

        if company_id is not None:
            sql += " and id <> %s"
            params.append(company_id)

        free = int(_rows(sql, params)[0]["n"]) == 0

        if not free and ctx is not None:
            analytics.tin_validation_failed(ctx, analytics.country_code(country), "taken")

        return free

    return Check("unique", passes)


def _int_or_none(value: Any) -> int | None:  # noqa: ANN401
    try:
        return int(str(value).strip()) if value not in (None, "") else None
    except ValueError:
        return None


def _search_text(company: dict[str, Any]) -> dict[str, Any]:
    """Company saving: search_text из названия и юридического имени."""
    text = f"{company.get('name') or ''} {company.get('legal_name') or ''}".strip()

    return {"search_text": index(text)}


def slug_fields(name: str) -> dict[str, Any]:
    """
    Адрес новой компании (ТЗ-02 §4): название латиницей (кириллица, пиньинь,
    турецкие буквы — savdex/tenders/slug.py), до 60 знаков. Адрес занят (в том
    числе удалённой) или короче 3 знаков — с номером компании через дефис:
    «ce-shi-gong-si-<номер>», «company-<номер>». Номер для этого берётся из
    последовательности заранее — тогда его и нужно записать как id.
    """
    base = slugify(name)[:60].strip("-")

    if len(base) >= 3 and not _rows("select 1 from companies where slug = %s limit 1", [base]):
        return {"slug": base}

    key = int(_rows("select nextval(pg_get_serial_sequence('companies', 'id')) as id")[0]["id"])

    return {"id": key, "slug": f"{base if len(base) >= 3 else 'company'}-{key}"}


def not_owner(ctx: Context, company: dict[str, Any] | None) -> HttpResponse | None:
    """
    Профиль компании правит только владелец (как реквизиты в
    company_info_actions): сотруднику — 403. Без компании — можно: так
    её заводят, и заведший становится владельцем.
    """
    assert ctx.user is not None

    if company is None:
        return None

    role = _rows("select company_role from users where id = %s", [ctx.user["id"]])[0]

    if role["company_role"] == "owner":
        return None

    from savdex.web.views import error

    return error(ctx, 403)


@form("PATCH")
def update(request: HttpRequest) -> HttpResponse:
    """CompanyProfileController::update."""
    ctx = action(request)
    assert ctx.user is not None
    data = dict(input_of(request))
    company = company_of(ctx)

    if (refused := not_owner(ctx, company)) is not None:
        return refused
    year = datetime.now(UTC).year

    # «cement.uz» — тоже сайт: протокол дописывается, а «не сайт ###» не проходит
    site = data.get("website")

    if isinstance(site, str) and site.strip() and "://" not in site:
        data["website"] = "https://" + site.strip()

    # Заполненные реквизиты здесь не меняются (только в настройках и раз в
    # полгода): в форме они только для чтения. Пришли другими — остаются
    # прежними, а остальное сохраняется: раньше из-за одного такого поля не
    # сохранялось ничего
    if company is not None:
        for field in changed_profile_fields(company, data):
            data[field] = company[field]

    normalize_tin(data, company)
    resolve_other(data)

    # Физлицо и фрилансер: номер — ПИНФЛ (14 цифр), реквизитов организации
    # нет, телефон обязателен. Раньше ПИНФЛ проверялся как ИНН компании
    # (9 цифр), и ни ввести его, ни исправить в кабинете было нельзя
    person = company is not None and company.get("legal_form") in FREE_FORMS

    if person:
        for field in COMPANY_ONLY:
            data.pop(field, None)

    tin_messages: list[str] = []
    rules: dict[str, list[str | Check]] = {
        "name": ["required", "string", "min:2", "max:190"],
        "legal_name": ["nullable", "string", "max:255"],
        "tin": [
            "nullable",
            "string",
            "max:20",
            _tin(ctx, _country_code(data, company), tin_messages, person=person),
            _unique_tin(ctx.user["company_id"], _country_id(data, company), ctx=ctx),
        ],
        "phone": ["required" if person else "nullable", "string", f"regex:{PHONE}"],
        "email": ["nullable", "string", "max:255", "email"],
        "country_id": ["nullable", _exists("countries")],
        "city_id": ["nullable", _exists("cities"), city_in_country(data, company)],
        "address": ["nullable", "string", "max:255"],
        "description": ["nullable", "string", "max:5000"],
        "website": [
            "nullable",
            "string",
            "max:190",
            "url",
            Check("url", has_domain),
            Check("website", website_ok),
        ],
        "founded_year": ["nullable", "integer", f"between:1850,{year}"],
        "employees_range": ["nullable", "string", "max:20"],
        "type": ["nullable", "string", "max:30"],
        "custom_category": ["nullable", "string", "max:80"],
        "primary_role": ["nullable", "in:supplier,buyer,both"],
        "is_it_provider": ["nullable", "boolean"],
        "it_specializations": ["nullable", "array", f"max:{len(SERVICE_TYPES)}"],
        "it_specializations.*": ["in:" + ",".join(SERVICE_TYPES)],
    }
    errors = validate(
        data,
        rules,
        ctx.locale,
        {
            "name.required": ctx.t(
                "messages.company.person_name_required"
                if person
                else "messages.company.name_required"
            ),
            "founded_year.between": ctx.t("messages.company.founded_between", year=year),
            "tin.unique": ctx.t("messages.company.tin_unique"),
            "city_id.city_country": ctx.t("messages.company.city_country"),
            "website.website": ctx.t("messages.contact.website_format"),
            "phone.required": ctx.t("messages.register.phone_required"),
            "phone.regex": ctx.t("messages.phone_format"),
            "email.email": ctx.t("messages.register.email_format"),
        },
    )

    # Текст ошибки правила Tin выбирает само правило
    if "tin" in errors and tin_messages:
        errors["tin"] = [tin_messages[0] if m == "validation.tin" else m for m in errors["tin"]]

    # Одна причина на поле: два сообщения подряд под ИНН читались как дубль
    if "tin" in errors:
        errors["tin"] = errors["tin"][:1]

    if errors:
        return invalid(ctx, errors)

    fields = validated(data, rules)
    mask_changed_text(fields, company)

    # Пустое в обязательных колонках — без изменений (у новой — умолчание),
    # иначе запись падала с 500
    for key in ("primary_role", "is_it_provider"):
        if key in fields and fields[key] is None:
            del fields[key]

    # Заполненные сведения здесь не меняются — только из настроек
    # профиля и раз в полгода (CompanyInfoController у Laravel)
    if company is None:
        _create(ctx, fields)
        flash(ctx, "success", ctx.t("messages.company.created"))

        return redirect(ctx, ctx.url("/cabinet/company"))

    if save_profile(ctx, company, fields):
        flash(ctx, "warning", ctx.t("messages.company.saved_unverified"))
    else:
        flash(ctx, "success", ctx.t("messages.company.saved"))

    return back(ctx)


def _create(
    ctx: Context,
    fields: dict[str, Any],
    before_owner: Callable[[int], None] | None = None,
) -> int:
    """
    Company::create([...$data, 'status' => 'active']), затем владелец —
    пользователь; before_owner — то, что контроллер делает между ними
    (направления второго шага регистрации). Итог — номер компании.
    """
    assert ctx.user is not None
    row: dict[str, Any] = {**fields, "status": "active"}
    mask_free_text(row)
    row.update(_search_text(row))
    row.update({"slug": fields["slug"]} if fields.get("slug") else slug_fields(str(row["name"])))
    now = _stamp(eloquent.now())
    row.update(updated_at=now, created_at=now)
    columns = list(row)

    with allowed_writes("companies"), connection.cursor() as cursor:
        cursor.execute(
            f"insert into companies ({', '.join(columns)}) "
            f"values ({', '.join(['%s'] * len(columns))}) returning id",
            [eloquent._written(CASTS.get(c), row[c]) for c in columns],
        )
        company_id = cursor.fetchone()[0]

    row["id"] = company_id
    # getAttributes(): массив — текстом, как его держит модель после записи
    after = {c: eloquent._written(CASTS.get(c), v) for c, v in row.items()}
    eloquent.journal(ctx, "created", "companies", "Company", row, {"after": after})

    if before_owner is not None:
        before_owner(company_id)

    user = _rows("select * from users where id = %s", [ctx.user["id"]])[0]
    eloquent.save(
        ctx,
        "users",
        user,
        {"company_id": company_id, "company_role": "owner"},
        section="users",
        model="User",
    )

    return int(company_id)


def page(request: HttpRequest) -> HttpResponse:
    """/cabinet/company: GET — страница (cabinet.company_page), PATCH — правка."""
    from savdex.web.cabinet import company_page

    if request.method == "PATCH":
        return update(request)

    return company_page(request)


# ── Логотип и обложка (этап 5, шаг 34) ─────────────────────────────


def _upload(request: HttpRequest, field: str, size: Any, saved: str) -> HttpResponse:  # noqa: ANN401
    """CompanyProfileController::uploadLogo / uploadCover (throttle:30,60)."""
    from savdex.web import image_store

    ctx = action(request, throttle=30, throttle_minutes=60, throttle_prefix=f"company-{field}")
    company = company_of(ctx)

    if company is None:
        flash(ctx, "error", ctx.t("messages.company.fill_first"))

        return back(ctx)

    if (refused := not_owner(ctx, company)) is not None:
        return refused

    data = {**input_of(request), **request.FILES.dict()}
    errors = validate(
        data,
        {field: ["required", "file", "mimes:jpg,jpeg,png,webp", "max:8192"]},
        ctx.locale,
        {
            f"{field}.required": ctx.t("messages.file.required"),
            f"{field}.mimes": ctx.t("messages.image.mimes"),
            f"{field}.max": ctx.t("messages.image.max"),
        },
    )

    if errors:
        return invalid(ctx, errors)

    try:
        path = image_store.store(data[field].read(), f"companies/{company['id']}", size)
    except image_store.UnreadableImageError:
        flash(ctx, "error", ctx.t("messages.image.unreadable"))

        return back(ctx)

    column = f"{field}_path"
    previous = company[column]
    eloquent.save(
        ctx,
        "companies",
        company,
        {column: path},
        section="companies",
        model="Company",
        saving=_search_text,
        casts=CASTS,
    )
    image_store.delete(previous)
    flash(ctx, "success", ctx.t(saved))

    return back(ctx)


def _remove(request: HttpRequest, field: str, deleted: str) -> HttpResponse:
    """CompanyProfileController::removeLogo / removeCover."""
    from savdex.web import image_store

    ctx = action(request)
    company = company_of(ctx)

    if company is None:
        return not_found(ctx)

    if (refused := not_owner(ctx, company)) is not None:
        return refused

    column = f"{field}_path"
    image_store.delete(company[column])
    eloquent.save(
        ctx,
        "companies",
        company,
        {column: None},
        section="companies",
        model="Company",
        saving=_search_text,
        casts=CASTS,
    )
    flash(ctx, "success", ctx.t(deleted))

    return back(ctx)


@form()
def upload_logo(request: HttpRequest) -> HttpResponse:
    from savdex.web import image_store

    return _upload(request, "logo", image_store.LOGO, "messages.company.logo_saved")


@form("DELETE")
def remove_logo(request: HttpRequest) -> HttpResponse:
    return _remove(request, "logo", "messages.company.logo_deleted")


@form()
def upload_cover(request: HttpRequest) -> HttpResponse:
    from savdex.web import image_store

    return _upload(request, "cover", image_store.COVER, "messages.company.cover_saved")


@form("DELETE")
def remove_cover(request: HttpRequest) -> HttpResponse:
    return _remove(request, "cover", "messages.company.cover_deleted")


def logo(request: HttpRequest) -> HttpResponse:
    """/cabinet/company/logo: POST — загрузить, DELETE — убрать."""
    return remove_logo(request) if request.method == "DELETE" else upload_logo(request)


def cover(request: HttpRequest) -> HttpResponse:
    """/cabinet/company/cover: POST — загрузить, DELETE — убрать."""
    return remove_cover(request) if request.method == "DELETE" else upload_cover(request)
