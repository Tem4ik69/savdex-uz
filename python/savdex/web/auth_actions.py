"""
Вход, выход, регистрация — формы на Django (этап 5, шаг 45). Копия
AuthenticatedSessionController, RegisteredUserController и
App\\Services\\Auth\\LoginThrottle.

Вход: единое сообщение для «нет такого» и «неверный пароль» с остатком
попыток; пять неудач за 15 минут по связке почта + IP — блокировка с
обратным отсчётом; заблокированного не пускает и с верным паролем.
Перебор с разных адресов (двадцать неудач по учётке) учётку не
запирает — вход в неё просит капчу.
Успех: счётчик сброшен, сессия под новым номером, метка последнего
входа, выданный пароль — на смену, иначе — туда, куда шёл (url.intended).

Сверка с настоящим Laravel — tests/test_web_auth_actions.py.
"""

from __future__ import annotations

import hashlib
import math
import re
import time
from datetime import datetime, timedelta
from typing import Any

from django.db import connection, transaction
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect

from savdex import laravel_cache
from savdex.audit import client_ip, client_network, network
from savdex.guards import allowed_writes
from savdex.web import analytics, captcha, eloquent, guard, locales, sms, throttle
from savdex.web.actions import form
from savdex.web.forms import _store, action, back, flash, input_of, invalid
from savdex.web.listing_actions import _stamp
from savdex.web.session import Store
from savdex.web.shared import Context
from savdex.web.validation import validate

# ── LoginThrottle ───────────────────────────────────────────────────

MAX_ATTEMPTS = 5
WINDOW_MINUTES = 15
#: Неудач по самой учётке со всех адресов за то же окно — дальше вход в
#: неё только с капчей: перебор с тысяч адресов (у каждого — свои пять
#: попыток) упирается в неё. Не замок: запереть можно было бы и хозяина,
#: набрав чужой почтой двадцать неверных паролей
ACCOUNT_MAX_ATTEMPTS = 20


class LoginThrottle:
    """
    Неудачные попытки входа по связке почта + IP — в таблице login_attempts.
    Адрес в строке полный, а счёт у IPv6 — по сети /64 (audit.network).

    Порядок: claim — занять попытку до проверки пароля; пароль неверный —
    она и остаётся неудачей, верный — record_success, до проверки не дошло
    (капча, учётка заблокирована) — release.
    """

    def __init__(self, email: str, ip: str) -> None:
        self.email = email
        self.ip = ip
        self._claimed: int | None = None
        net = network(ip)
        # Условие на столбец ip и его параметр; CASE — чтобы к inet
        # приводились только адреса IPv6
        self._here, self._net = (
            ("case when strpos(ip, ':') > 0 then ip::inet <<= %s::inet else false end", net)
            if "/" in net
            else ("ip = %s", ip)
        )

    def _since(self) -> datetime:
        return eloquent.now() - timedelta(minutes=WINDOW_MINUTES)

    def failed_attempts(self) -> int:
        with connection.cursor() as cursor:
            cursor.execute(
                f"select count(*) from login_attempts where email = %s and {self._here} "
                "and successful = false and created_at >= %s",
                [self.email, self._net, _stamp(self._since())],
            )
            return int(cursor.fetchone()[0])

    def account_failures(self) -> int:
        """Неудачи по учётке со всех адресов за окно — без занятой сейчас попытки."""
        with connection.cursor() as cursor:
            cursor.execute(
                "select count(*) from login_attempts where email = %s "
                "and successful = false and created_at >= %s and id <> %s",
                [self.email, _stamp(self._since()), self._claimed or 0],
            )
            return int(cursor.fetchone()[0])

    def needs_captcha(self) -> bool:
        """Учётку перебирают с разных адресов; капча выключена — не просим."""
        return captcha.enabled() and self.account_failures() >= ACCOUNT_MAX_ATTEMPTS

    def remaining(self) -> int:
        return max(0, MAX_ATTEMPTS - self.failed_attempts())

    def locked(self) -> bool:
        return self.remaining() == 0

    def seconds_until_unlock(self) -> int:
        """
        Когда вход откроется: самая ранняя из пяти последних неудач уйдёт из
        окна — её время плюс 15 минут (Н29). Раньше бралась самая поздняя
        (первая строка выборки), и «через N минут» было больше, чем на деле.
        """
        if not self.locked():
            return 0

        with connection.cursor() as cursor:
            cursor.execute(
                f"select created_at from login_attempts where email = %s and {self._here} "
                "and successful = false and created_at >= %s "
                "order by created_at desc offset %s limit 1",
                [self.email, self._net, _stamp(self._since()), MAX_ATTEMPTS - 1],
            )
            row = cursor.fetchone()

        unlocks = (row[0] if row else eloquent.now()) + timedelta(minutes=WINDOW_MINUTES)

        return max(0, int((unlocks - eloquent.now()).total_seconds()))

    def _record(self, successful: bool, user_agent: str | None) -> int:
        with allowed_writes("login_attempts"), connection.cursor() as cursor:
            cursor.execute(
                "insert into login_attempts (email, ip, successful, user_agent_hash, created_at) "
                "values (%s, %s, %s, %s, %s) returning id",
                [
                    self.email,
                    self.ip,
                    successful,
                    hashlib.sha256(user_agent.encode()).hexdigest() if user_agent else None,
                    _stamp(eloquent.now()),
                ],
            )
            return int(cursor.fetchone()[0])

    def claim(self, user_agent: str | None) -> bool:
        """
        Занять попытку; False — предел уже выбран. Счёт и запись — под
        замком учётки: из параллельных запросов пароль проверят не больше
        MAX_ATTEMPTS.
        """
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(
                    "select pg_advisory_xact_lock(hashtextextended(%s, 0))",
                    [f"login_attempts:{self.email}"],
                )

            if self.locked():
                return False

            self._claimed = self._record(False, user_agent)

        return True

    def release(self) -> None:
        """Пароль не проверяли или он верный — занятая попытка не в счёт."""
        with allowed_writes("login_attempts"), connection.cursor() as cursor:
            cursor.execute("delete from login_attempts where id = %s", [self._claimed])

        self._claimed = None

    def record_success(self, user_agent: str | None) -> None:
        """Успешный вход обнуляет счётчик."""
        self._record(True, user_agent)

        with allowed_writes("login_attempts"), connection.cursor() as cursor:
            cursor.execute(
                f"delete from login_attempts where email = %s and {self._here} "
                "and successful = false",
                [self.email, self._net],
            )


def _lockout(ctx: Context, throttle: LoginThrottle) -> str:
    minutes = math.ceil(throttle.seconds_until_unlock() / 60)

    return ctx.t("messages.auth.locked_out", minutes=max(1, minutes))


def _captcha_problem(ctx: Context, problem: str) -> str:
    """Галочки нет — объяснить, почему вход вдруг просит капчу."""
    if problem == "not_confirmed":
        return ctx.t("messages.auth.captcha_needed")

    return ctx.t(f"captcha.errors.{problem}")


# ── Общее ───────────────────────────────────────────────────────────


def _session(ctx: Context) -> Store:
    store = _store(ctx)
    assert store is not None

    return store


def _to(ctx: Context, path: str) -> HttpResponse:
    """redirect($url): адрес на хосте — на язык запроса (LocalizeUrl)."""
    target = path if path.startswith("http") else ctx.url(path)

    if ctx.url_locale is not None and target.startswith(ctx.root):
        target = locales.url(ctx.root, target[len(ctx.root) :] or "/", ctx.url_locale)

    return HttpResponseRedirect(target)


def safe_intended(ctx: Context, saved: Any) -> str | None:  # noqa: ANN401
    """
    Адрес «вернуться после входа» — только свой: путь от корня или адрес
    этого же сайта (ctx.root; кука сессии — только его, поддомены не в
    счёт). Чужой — None: url.intended пишется и из Referer (XHR и формы
    гостя), а его задаёт страница, откуда пришёл запрос, — после входа
    человека уводило бы на чужой сайт. Как bridge.safe_next у админки.
    """
    if not isinstance(saved, str) or len(saved) > 2000:
        return None

    if re.search(r"[\x00-\x1f\x7f\\]", saved):
        return None

    if saved.startswith("/") and not saved.startswith("//"):
        return ctx.root + saved

    if saved == ctx.root or saved.startswith((ctx.root + "/", ctx.root + "?")):
        return saved

    return None


def _intended(ctx: Context, default: str) -> HttpResponse:
    """redirect()->intended(route(default)): только свой адрес (safe_intended)."""
    store = _session(ctx)
    saved = safe_intended(ctx, store.get("url.intended"))
    store.forget("url.intended")
    response = _to(ctx, saved if saved is not None else default)

    # Сохранённый адрес может быть не страницей Inertia — счёт, выгрузка,
    # файл: переход Inertia открыл бы его окном поверх формы входа. Туда —
    # полной загрузкой (409 и X-Inertia-Location), как Inertia::location
    if saved is not None and ctx.request.headers.get("X-Inertia"):
        conflict = HttpResponse("", status=409)
        conflict["X-Inertia-Location"] = response["Location"]

        return conflict

    return response


def _guest(ctx: Context) -> HttpResponse | None:
    """RedirectIfAuthenticated: вошедшему форма входа не нужна — на главную."""
    return _to(ctx, "/") if ctx.user is not None else None


def _agent(request: HttpRequest) -> str | None:
    return request.headers.get("User-Agent")


# ── Вход и выход ────────────────────────────────────────────────────


@form()
def login(request: HttpRequest) -> HttpResponse:
    """AuthenticatedSessionController::store (guest, throttle:20,1,login)."""
    ctx = action(request, auth=False, throttle=20, throttle_minutes=1, throttle_prefix="login")

    if (refused := _guest(ctx)) is not None:
        return refused

    data = input_of(request)
    raw = _php_string(data.get("email")).strip(" \t\n\r\0\x0b")

    # Вход по номеру: подтверждённый телефон вместо почты (регистрация по
    # телефону). Неподтверждённый номер не годится — вписать можно любой
    by_phone = "@" not in raw and re.fullmatch(r"\+?[\d\s\-()]{7,20}", raw) is not None
    rules: dict[str, list[Any]] = {
        "email": ["required", "string"] if by_phone else ["required", "string", "email"],
        "password": ["required", "string"],
    }
    errors = validate(
        data,
        rules,
        ctx.locale,
        {
            "email.required": ctx.t("messages.auth.login_required"),
            "email.email": ctx.t("messages.auth.login_invalid"),
            "password.required": ctx.t("messages.auth.password_required"),
        },
    )

    if errors:
        return invalid(ctx, errors)

    if by_phone:
        owner = sms.verified_user(raw)
        # Нет такого номера — тот же ответ, что и при неверном пароле
        email = str(owner["email"]) if owner is not None else "phone:" + re.sub(r"\D+", "", raw)
    else:
        email = raw.lower()

    throttle = LoginThrottle(email, client_ip(request) or "")

    if not throttle.claim(_agent(request)):
        return invalid(ctx, {"email": [_lockout(ctx, throttle)]})

    # Учётку перебирают с разных адресов: пароль проверяем только после
    # капчи. Без неё попытка не засчитывается
    if throttle.needs_captcha() and (
        problem := captcha.confirm(_session(ctx), "login", data.get("captcha"))
    ):
        throttle.release()

        return invalid(ctx, {"captcha": [_captcha_problem(ctx, problem)]})

    remember = _boolean(data.get("remember"))
    user = guard.attempt(ctx, email, str(data["password"])) or guard.attempt_forgiving(
        ctx, email, str(data["password"])
    )

    if user is None:
        fresh = LoginThrottle(email, client_ip(request) or "")
        message = (
            _lockout(ctx, fresh)
            if fresh.locked()
            else ctx.t(
                "messages.auth.wrong_credentials", left=fresh.remaining(), total=MAX_ATTEMPTS
            )
        )

        errors = {"email": [message]}

        # Учётку перебирают: форма сразу покажет галочку к следующей попытке
        if not fresh.locked() and fresh.needs_captcha():
            errors["captcha"] = [_captcha_problem(ctx, "not_confirmed")]

        return invalid(ctx, errors)

    store = _session(ctx)
    guard.login(ctx, store, user, remember)

    # Заблокированного не пускаем даже с верным паролем
    if user["status"] != "active":
        throttle.release()
        guard.logout(ctx, store)
        store.invalidate()

        return invalid(ctx, {"email": [ctx.t("messages.auth.blocked")]})

    throttle.record_success(_agent(request))
    store.migrate()
    row = _row(user["id"])
    eloquent.save(
        ctx,
        "users",
        row,
        {"last_login_at": eloquent.now(), "last_login_ip": client_ip(request)},
        section="users",
        model="User",
    )

    # Пароль, выданный вручную, обязателен к смене
    if row["must_change_password"]:
        return _to(ctx, "/password/change")

    return _intended(ctx, "/cabinet")


def _row(user_id: int) -> dict[str, Any]:
    from savdex.web.cabinet import _rows

    return _rows("select * from users where id = %s", [user_id])[0]


def _boolean(value: Any) -> bool:  # noqa: ANN401
    """$request->boolean(): FILTER_VALIDATE_BOOLEAN."""
    from savdex.web.company_contact_actions import _php_boolean

    return _php_boolean(value)


@form()
def logout(request: HttpRequest) -> HttpResponse:
    """AuthenticatedSessionController::destroy (auth)."""
    ctx = action(request)
    store = _session(ctx)
    guard.logout(ctx, store)
    store.invalidate()
    store.regenerate_token()

    # redirect('/') — адрес без языка; LocalizeUrl его не трогает только
    # для внешних, здесь — хост площадки. Вход в админку Django — та же
    # учётка: выход с сайта закрывает и его
    from savdex import bridge

    response = _to(ctx, "/")
    response.delete_cookie(bridge.COOKIE, path=bridge.COOKIE_PATH)

    return response


def either(
    get: Any,  # noqa: ANN401
    post: Any,  # noqa: ANN401
) -> Any:  # noqa: ANN401
    """Один адрес: GET — страница, POST — форма (маршруты Laravel с тем же путём)."""

    def view(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        handler = post if request.method == "POST" else get

        return handler(request, *args, **kwargs)  # type: ignore[no-any-return]

    return view


# ── Регистрация ─────────────────────────────────────────────────────


def _unique_email() -> Any:  # noqa: ANN401
    """Rule::unique('users', 'email')->withoutTrashed(): отключённый адрес не держит."""
    from savdex.web.cabinet import _rows
    from savdex.web.validation import Check

    def passes(value: Any) -> bool:  # noqa: ANN401
        return not _rows(
            "select 1 from users where email = %s and deleted_at is null limit 1", [str(value)]
        )

    return Check("unique", passes)


def _ordered(errors: dict[str, list[str]], order: list[str]) -> dict[str, list[str]]:
    """Ошибки полей в порядке правил, как их копит MessageBag (правило «x.*» — все «x.N»)."""
    result: dict[str, list[str]] = {}

    for rule in order:
        if rule.endswith(".*"):
            head = rule[:-1]
            result.update({k: v for k, v in errors.items() if k.startswith(head)})
        elif rule in errors:
            result[rule] = errors[rule]

    return result


@form()
def register(request: HttpRequest) -> HttpResponse:
    """
    RegisteredUserController::store (guest, throttle:20,10,register) и
    RegisterRequest — третий шаг регистрации, анкета. Почта — не из формы,
    а подтверждённая кодом на втором шаге (сессия register.verified_email);
    без неё — к первому шагу. Шаги 1–2 (/register/email, /register/code) —
    savdex/web/register_code.py.
    """
    from savdex.web import password_rule
    from savdex.web.company_profile_actions import _country_code, _country_id, _tin, _unique_tin
    from savdex.web.resume_actions import _exists
    from savdex.web.resumes import SERVICE_SECTIONS

    ctx = action(request, auth=False, throttle=20, throttle_minutes=10, throttle_prefix="register")

    if (refused := _guest(ctx)) is not None:
        return refused

    store = _session(ctx)
    data = input_of(request)

    # Регистрация по телефону: номер подтверждён кодом из SMS и идёт в учётку
    # он, а не вписанный в анкету; почта — из анкеты, без подтверждения
    sms_verified = sms_phone(store)

    if sms_verified is not None:
        verified, skipped = _php_string(data.get("email")), False
        data["phone"] = sms_verified
    else:
        email_verified, skipped = registration_email(store)

        if email_verified is None:
            return _to(ctx, "/register")

        verified = email_verified

    kind = _account_type(data.get("account_type"))
    legal, freelancer = kind == "legal", kind == "freelancer"

    # prepareForValidation: почта — строчными без пробелов, имя и название —
    # без пробелов, из ИНН и ПИНФЛ — пробелы и дефисы вставленного номера
    data["email"] = verified.strip(" \t\n\r\0\x0b").lower()
    data["name"] = _php_string(data.get("name")).strip(" \t\n\r\0\x0b")
    data["company_name"] = _php_string(data.get("company_name")).strip(" \t\n\r\0\x0b")

    for key in ("tin", "pinfl"):
        number = re.sub(r"[\s\-]+", "", _php_string(data.get(key))).upper()
        data[key] = number if number not in ("", "0") else None

    custom = {
        "name.required": ctx.t("messages.register.full_name_required"),
        "name.min": ctx.t("messages.register.name_min"),
        "email.required": ctx.t("messages.register.email_required"),
        "email.email": ctx.t("messages.register.email_format"),
        "email.unique": ctx.t("messages.register.email_taken"),
        "phone.required": ctx.t("messages.register.phone_required"),
        "phone.regex": ctx.t("messages.phone_format"),
        "password.required": ctx.t("messages.auth.password_new"),
        "password.confirmed": ctx.t("messages.auth.password_mismatch"),
        **password_rule.custom_messages(ctx.t),
        "terms.accepted": ctx.t("messages.register.terms"),
        "account_type.in": ctx.t("messages.register.account_type"),
        "company_name.required": ctx.t("messages.company.name_required"),
        "company_name.min": ctx.t("messages.company.name_required"),
        "tin.unique": ctx.t("messages.company.tin_unique"),
        "country_id.required": ctx.t("messages.company.country_required"),
        "city_id.required": ctx.t("messages.company.city_required"),
        "city_id.city_country": ctx.t("messages.company.city_country"),
        "categories.required": ctx.t("messages.register.categories_required"),
        "categories.min": ctx.t("messages.register.categories_required"),
        "categories.max": ctx.t("messages.company.categories_max"),
        "pinfl.required": ctx.t("messages.register.pinfl_required"),
        "pinfl.unique": ctx.t("messages.register.pinfl_unique"),
        "service_section.required": ctx.t("messages.register.service_section_required"),
        "service_section.in": ctx.t("messages.register.service_section_required"),
    }
    tin_messages: list[str] = []
    rules: dict[str, list[Any]] = {
        "name": ["required", "string", "min:2", "max:120"],
        "email": ["required", "string", "email:rfc,strict", "max:190", _unique_email()],
        "phone": ["required", "string", r"regex:/^\+?\d[\d\s\-()]{8,17}$/"],
        "password": ["required", "string", "confirmed"],
        "terms": ["accepted"],
        "account_type": ["nullable", "in:legal,individual,freelancer"],
        "locale": ["nullable", "string", "in:ru,uz,en,zh,tr"],
    }

    # Набор полей — по тому, кто регистрируется; остальное — exclude
    # Страна — у всех и до номера: номер проверяется по правилам её страны
    # (ТЗ-02). Раньше физлицо и фрилансер страну не выбирали и получали
    # узбекский ПИНФЛ — иностранный фрилансер не мог зарегистрироваться
    rules["country_id"] = ["required", _exists("countries")]

    # Код пропущен — страна та, что на первом шаге: без кода пускают только
    # страны с галочкой «Регистрация без кода», сменить её здесь нельзя
    if skipped:
        data["country_id"] = store.get(SESSION_COUNTRY)

    country = _country_code(data, None)

    # Физлицо и фрилансер: город — сразу в анкете (у юрлица — на шаге
    # компании). Без него объявления человека создавались без города и не
    # находились фильтром по городу. «Другой город» — запись справочника
    if not legal:
        from savdex.web.city_choice import city_in_country, resolve_other

        resolve_other(data)
        rules["city_id"] = ["required", _exists("cities"), city_in_country(data)]

    if legal:
        rules["company_name"] = ["required", "string", "min:2", "max:190"]
        rules["tin"] = [
            "nullable",
            "string",
            "max:20",
            _tin(ctx, _country_code(data, None), tin_messages),
            _unique_tin(None, _country_id(data, None), ctx=ctx),
        ]
        rules["categories"] = ["required", "array", "min:1", "max:5"]
        rules["categories.*"] = ["integer", _top_category()]
    elif country in (None, "uz"):
        rules["pinfl"] = [
            "required" if freelancer else "nullable",
            "string",
            _pinfl(ctx, tin_messages),
            _unique_tin(None),
        ]
    else:
        # Не Узбекистан: ПИНФЛ там нет — свой номер по правилам страны, по желанию
        rules["pinfl"] = [
            "nullable",
            "string",
            "max:20",
            _tin(ctx, country, tin_messages, person=True),
            _unique_tin(None, _country_id(data, None), ctx=ctx),
        ]

    if freelancer:
        rules["service_section"] = ["required", "string", "in:" + ",".join(SERVICE_SECTIONS)]

    errors = validate(data, rules, ctx.locale, custom)
    password = data.get("password")
    confirmed_failed = custom["password.confirmed"] in errors.get("password", [])

    # Password::defaults() — после required, string и confirmed
    if _filled(password):
        extra = password_rule.messages("password", password, ctx.locale, custom)
        merged = errors.get("password", [])
        merged += [m for m in extra if m not in merged]

        if merged:
            errors["password"] = merged

    # Текст ошибки правил Tin и Pinfl выбирает само правило
    for key in ("tin", "pinfl"):
        if key in errors and tin_messages:
            errors[key] = [
                tin_messages[0] if m in ("validation.tin", "validation.pinfl") else m
                for m in errors[key]
            ]

    errors = _ordered(errors, list(rules))

    # after(): «пароли не совпадают» — под вторым полем, а не под обоими:
    # одна и та же фраза дважды подряд читалась как две разные ошибки
    if confirmed_failed:
        errors["password_confirmation"] = [custom["password.confirmed"]]
        rest = [m for m in errors.get("password", []) if m != custom["password.confirmed"]]

        if rest:
            errors["password"] = rest
        else:
            errors.pop("password", None)

    # after(): почта без «@» или без точки после неё — своя подсказка
    email = data["email"]

    if email != "" and "email" in errors and errors["email"] != [custom["email.unique"]]:
        hint = None

        if "@" not in email:
            hint = ctx.t("messages.register.email_no_at")
        elif "." not in email[email.index("@") :]:
            hint = ctx.t("messages.register.email_incomplete")

        if hint is not None:
            del errors["email"]
            errors["email"] = [hint]

    # Номер подтвердили, пока человек заполнял анкету, — другой учёткой
    if sms_verified is not None and "phone" not in errors and sms.verified_elsewhere(sms_verified):
        errors["phone"] = [ctx.t("messages.register.phone_taken")]

    if errors:
        return invalid(ctx, errors)

    # Созданные аккаунты с одного адреса сети — не больше MAX_PER_HOUR в час
    limit = "register:" + client_network(ctx.request)
    counted = laravel_cache.is_file_store()

    if counted and throttle.too_many(limit, MAX_REGISTRATIONS_PER_HOUR):
        timer = laravel_cache._to_int(laravel_cache.get(f"{limit}:timer") or 0)
        minutes = max(1, math.ceil(max(0, timer - int(time.time())) / 60))
        flash(ctx, "error", ctx.t("messages.register.too_many", minutes=minutes))

        return back(ctx)

    now = _stamp(eloquent.now())

    with transaction.atomic():
        company_id = _register_company(ctx, data, kind)
        locale = data.get("locale", "ru")
        row: dict[str, Any] = {
            "name": _php_string(data.get("name")),
            "email": email,
            "phone": _php_string(data.get("phone")),
            "password": guard.make(str(password)),
            "locale": _php_string(locale),
            "account_type": kind,
            "company_id": company_id,
            "company_role": "owner",
            "updated_at": now,
            "created_at": now,
            # Почта подтверждена кодом ещё до анкеты (markEmailAsVerified);
            # код пропущен — подтвердит позже, а пока «Не подтверждено».
            # Подтверждён код из SMS — почта ещё не подтверждена, а телефон да
            "email_verified_at": now if store.get(SESSION_VERIFIED) == email else None,
            "email_code_skipped": skipped,
            "phone_verified_at": now if sms_verified is not None else None,
        }

        columns = list(row)

        with allowed_writes("users"), connection.cursor() as cursor:
            cursor.execute(
                f"insert into users ({', '.join(columns)}) "
                f"values ({', '.join(['%s'] * len(columns))}) returning id",
                list(row.values()),
            )
            row["id"] = cursor.fetchone()[0]

        if skipped:
            with allowed_writes("companies"), connection.cursor() as cursor:
                cursor.execute(
                    "update companies set email_unconfirmed = true where id = %s", [company_id]
                )

    if counted:
        throttle.hit(limit, 3600)

    user = _row(row["id"])
    store.forget(SESSION_EMAIL)
    store.forget(SESSION_VERIFIED)
    store.forget(SESSION_SKIPPED)
    store.forget(SESSION_COUNTRY)
    store.forget(SESSION_SMS_PHONE)
    store.forget(SESSION_SMS_VERIFIED)
    store.forget(SESSION_METHOD)

    # Registered: почта уже подтверждена — второго письма нет
    guard.login(ctx, _session(ctx), user)
    analytics.queue(ctx, "sign_up_completed", {"legal_form": kind})

    # Второй шаг — данные компании — только у юрлица; остальным —
    # туда, куда шли (оплата тарифа), иначе в кабинет
    if legal:
        return _to(ctx, "/onboarding/company")

    # У человека не компания, а профиль; почта уже подтверждена кодом (или
    # код пропущен — об этом напомнит плашка кабинета)
    flash(ctx, "success", ctx.t("messages.company.person_created"))

    return _intended(ctx, "/cabinet")


#: Созданные аккаунты с одного адреса сети в час (не отправки формы). Было
#: 5: китайские клиенты выходят через общие VPN, а менеджер заводит
#: нескольких клиентов из одного офиса — лимит кончался на чужих регистрациях
MAX_REGISTRATIONS_PER_HOUR = 20

#: RegisteredUserController::SESSION_EMAIL и SESSION_VERIFIED
SESSION_EMAIL = "register.email"
SESSION_VERIFIED = "register.verified_email"

#: Страна с первого шага и адрес, для которого код пропущен (страна с
#: галочкой «Регистрация без кода» — countries.email_code_optional)
SESSION_COUNTRY = "register.country_id"
SESSION_SKIPPED = "register.skipped_email"

#: Регистрация по телефону (Telnyx, savdex/web/sms.py): способ первого шага
#: («email» или «phone»), номер, на который ушёл код, и подтверждённый номер
SESSION_METHOD = "register.method"
SESSION_SMS_PHONE = "register.sms_phone"
SESSION_SMS_VERIFIED = "register.sms_verified"


def sms_phone(store: Any) -> str | None:  # noqa: ANN401
    """
    Регистрация по телефону: номер первого шага, подтверждённый кодом из SMS,
    иначе None. Почту человек укажет в анкете — без подтверждения.
    """
    phone = store.get(SESSION_SMS_PHONE)
    verified = store.get(SESSION_SMS_VERIFIED)

    if (
        store.get(SESSION_METHOD) == "phone"
        and isinstance(phone, str)
        and phone != ""
        and isinstance(verified, dict)
        and verified.get("phone") == phone
    ):
        return phone

    return None


def registration_email(store: Any) -> tuple[str | None, bool]:  # noqa: ANN401
    """
    Адрес, с которым открыта анкета (третий шаг), и пропущен ли код. Код
    верный — (адрес, False); пропущен — (адрес, True); иначе (None, False).
    """
    email = store.get(SESSION_EMAIL)

    if not (isinstance(email, str) and email != ""):
        return None, False

    if store.get(SESSION_VERIFIED) == email:
        return email, False

    if store.get(SESSION_SKIPPED) == email and code_optional(store.get(SESSION_COUNTRY)):
        return email, True

    return None, False


def code_optional(country_id: Any) -> bool:  # noqa: ANN401
    """Страна с галочкой «Регистрация без кода»."""
    try:
        key = int(str(country_id))
    except (TypeError, ValueError):
        return False

    from savdex.web.cabinet import _rows

    return bool(
        _rows("select 1 from countries where id = %s and email_code_optional and is_active", [key])
    )


def _account_type(value: Any) -> str:  # noqa: ANN401
    """RegisterRequest::accountType: без выбора — юрлицо."""
    kind = _php_string(value)

    return kind if kind in ("legal", "individual", "freelancer") else "legal"


def _top_category() -> Any:  # noqa: ANN401
    """Rule::exists('categories')->whereNull('parent_id')->where('is_active', true)."""
    from savdex.web.cabinet import _rows
    from savdex.web.validation import Check

    def passes(value: Any) -> bool:  # noqa: ANN401
        if isinstance(value, dict | list) or value is None:
            return False

        try:
            key = int(str(value).strip())
        except ValueError:
            return False

        return bool(
            _rows(
                "select 1 from categories where id = %s and parent_id is null and is_active "
                "limit 1",
                [key],
            )
        )

    return Check("exists", passes)


def _pinfl(ctx: Context, messages: list[str]) -> Any:  # noqa: ANN401
    """App\\Rules\\Pinfl: ровно 14 цифр, не повтор одной цифры."""
    from savdex.web.validation import Check

    def passes(value: Any) -> bool:  # noqa: ANN401
        pinfl = _php_string(value)

        if re.fullmatch(r"\d{14}", pinfl, re.ASCII) is None:
            messages.append(ctx.t("messages.register.pinfl_format"))

            return False

        if re.fullmatch(r"(\d)\1+", pinfl, re.ASCII):
            messages.append(ctx.t("messages.register.pinfl_invalid"))

            return False

        return True

    return Check("pinfl", passes)


def _register_company(ctx: Context, data: dict[str, Any], kind: str) -> int:
    """
    RegisteredUserController::companyData и Company::create: профиль
    заводится вместе с человеком; у юрлица — и выбранные разделы каталога.
    """
    from savdex.web.company_profile_actions import CASTS, _search_text, slug_fields
    from savdex.web.it_tasks import types_under

    row: dict[str, Any] = {"legal_form": kind, "status": "active", "primary_role": "both"}

    if kind == "legal":
        row.update(name=data["company_name"], tin=data.get("tin"))
    else:
        # Телефон из анкеты — сразу в профиль человека («Мой профиль»)
        row.update(
            name=data["name"],
            tin=data.get("pinfl"),
            phone=_php_string(data.get("phone")).strip() or None,
        )

    row["country_id"] = int(data["country_id"])

    if kind != "legal":
        row["city_id"] = int(data["city_id"])

    if kind == "freelancer":
        # $base += [...]: primary_role уже есть — остаётся «both»
        row.update(
            is_it_provider=True,
            it_specializations=types_under(_php_string(data.get("service_section"))),
        )

    row.update(_search_text(row))
    row.update(slug_fields(str(row["name"])))
    now = _stamp(eloquent.now())
    row.update(updated_at=now, created_at=now)
    columns = list(row)

    with allowed_writes("companies"), connection.cursor() as cursor:
        cursor.execute(
            f"insert into companies ({', '.join(columns)}) "
            f"values ({', '.join(['%s'] * len(columns))}) returning id",
            [eloquent._written(CASTS.get(c), row[c]) for c in columns],
        )
        company_id = int(cursor.fetchone()[0])

    if kind == "legal":
        from savdex.web.onboarding_actions import _sync_categories

        _sync_categories(company_id, list(data.get("categories") or []))

    return company_id


def _php_string(value: Any) -> str:  # noqa: ANN401
    """$request->string(): (string) значения, null — пусто."""
    if value is None:
        return ""

    if value is True:
        return "1"

    if value is False:
        return ""

    return str(value)


def _filled(value: Any) -> bool:  # noqa: ANN401
    return value is not None and not (isinstance(value, str) and value.strip() == "")
