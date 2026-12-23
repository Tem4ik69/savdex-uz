"""
Вход в админку на Django (шаг 67) — вместо страницы входа Filament.

Сотрудник — обычный пользователь площадки с is_admin, и вход у Filament
был входом в ту же сессию Laravel, что у сайта: вошёл в админку — вошёл
и на сайт. Здесь так же: пароль проверяется как у входа на сайт
(savdex/web/guard.py), сессия Laravel пишется той же записью
(guard.login), и сверху — кука разделов Django (savdex/bridge.py).
Поэтому после входа здесь открываются и сайт, и оставшиеся страницы
Filament, а вход на сайт пускает и в админку (adminpanel.AdminMiddleware
узнаёт сотрудника по сессии).

Как у Filament (App\\Filament\\Pages\\Auth\\Login):
- почта без учёта регистра и пробелов по краям;
- пароль — только как введён (без «забытой раскладки» сайта);
- не администратору и заблокированному — «неверная почта или пароль»:
  страница входа в админку не подтверждает, что учётка существует;
- пять попыток в минуту с адреса; плюс общий с сайтом замок по связке
  почта + IP (login_attempts);
- учётку перебирают с разных адресов — капчи здесь нет, вход только
  через сайт: там капча, а сессия общая;
- и независимо от капчи: ADMIN_ACCOUNT_MAX_ATTEMPTS неверных паролей по
  учётке со всех адресов за 15 минут — вход в админку закрыт до конца
  окна (проверка 16.12, №1);
- с выданным паролем — сначала его смена на сайте (RequirePasswordChange);
- верный пароль — ещё не вход: второй шаг — код из приложения-
  аутентификатора (two_factor_page, savdex/twofactor.py). Кука админки
  выдаётся только после кода.
"""

from __future__ import annotations

import logging
from urllib.parse import quote

from django.db import connections
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.utils.safestring import mark_safe
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from savdex import access, bridge

log = logging.getLogger(__name__)

LOGIN = "/py/admin/login/"
WRONG = "Неверная почта или пароль."
ACCOUNT_LOCKED = (
    "Слишком много неудачных попыток входа в эту учётную запись. Попробуйте через 15 минут."
)
VIA_SITE = (
    "К этой учётной записи было много неудачных попыток входа. Войдите через "
    "страницу входа на сайте — там нужно подтвердить, что вы не робот."
)


def _page(
    request: HttpRequest, *, email: str = "", error: str = "", status: int = 200
) -> TemplateResponse:
    from savdex.adminsite import _theme_version, site
    from savdex.web import session, shared

    started = session.start(request)

    return TemplateResponse(
        request,
        "admin/savdex_login.html",
        {
            # each_context собирает разделы для вошедшего — здесь только шапка
            "site_header": site.site_header,
            "site_title": site.site_title,
            "site_url": site.site_url,
            "has_permission": False,
            "is_popup": False,
            "is_nav_sidebar_enabled": False,
            "savdex_logo": shared.appearance_logo(shared.settings_values()),
            "savdex_theme_version": _theme_version(),
            "title": "Вход в админку",
            "token": started[0].token if started is not None else "",
            "next": bridge.safe_next(request.GET.get("next") or request.POST.get("next")),
            "email": email,
            "error": error,
        },
        status=status,
    )


def _session_cookie(
    response: HttpResponse, request: HttpRequest, uid: int, stamp: str
) -> HttpResponse:
    response.set_cookie(
        bridge.COOKIE,
        bridge.session_cookie(uid, stamp),
        max_age=bridge.SESSION_TTL,
        path=bridge.COOKIE_PATH,
        secure=request.is_secure(),
        httponly=True,
        samesite="Lax",
    )

    return response


@never_cache
@csrf_exempt
def login_page(request: HttpRequest) -> HttpResponse:
    """
    /py/admin/login/: форма и вход. CSRF — токеном сессии Laravel, как у
    форм сайта (forms.action), а не джанговским: вход пишет сессию Laravel.
    """
    from savdex.audit import client_ip
    from savdex.web import guard
    from savdex.web.auth_actions import LoginThrottle, _agent, _lockout, _session
    from savdex.web.forms import RefusedError, action, input_of

    if request.method != "POST":
        return _page(request)

    try:
        ctx = action(
            request, auth=False, throttle=5, throttle_minutes=1, throttle_prefix="admin-login"
        )
    except RefusedError as refused:
        return refused.response

    data = input_of(request)
    email = str(data.get("email") or "").strip(" \t\n\r\0\x0b").lower()
    password = str(data.get("password") or "")

    if email == "" or password == "":
        return _page(request, email=email, error="Введите почту и пароль.", status=422)

    throttle = LoginThrottle(email, client_ip(request) or "")

    if not throttle.claim(_agent(request)):
        return _page(request, email=email, error=_lockout(ctx, throttle), status=422)

    # Общий предел по учётке — есть капча на сайте или нет: тысяча адресов
    # по пять попыток не перебирает пароль сотрудника. Для любой почты —
    # ответ не выдаёт, есть ли такая учётка
    from savdex import twofactor

    if throttle.account_failures() >= twofactor.ADMIN_ACCOUNT_MAX_ATTEMPTS:
        throttle.release()

        return _page(request, email=email, error=ACCOUNT_LOCKED, status=429)

    if throttle.needs_captcha():
        throttle.release()

        return _page(request, email=email, error=VIA_SITE, status=422)

    user = guard.attempt(ctx, email, password)
    must_change = user is not None and bool(user.get("must_change_password"))

    # User::canAccessPanel: администратор и активен; с выданным паролем
    # пускаем — дальше смена пароля. Служебную учётку (ИИ-помощник
    # Лиана) — нет: тот же ответ, что на неверный пароль
    if (
        user is None
        or not user["is_admin"]
        or user["status"] != "active"
        or user.get("admin_role") in access.SERVICE_ROLES
    ):
        return _page(request, email=email, error=WRONG, status=422)

    store = _session(ctx)
    guard.login(ctx, store, user, bool(data.get("remember")))
    admin = bridge.load_admin(connections["default"], int(user["id"]))
    throttle.record_success(_agent(request))
    # Новый вход — код второго фактора заново, даже если в этой сессии его
    # уже вводили
    store.forget(twofactor.SESSION_OK)
    store.migrate()

    if must_change or admin is None:
        # RequirePasswordChange: выданный пароль — сначала сменить
        return HttpResponseRedirect("/password/change")

    target = bridge.safe_next(data.get("next"))

    return HttpResponseRedirect(f"{twofactor.PAGE}?next={quote(target, safe='/')}")


def _two_factor_page(
    request: HttpRequest,
    admin: access.Admin,
    *,
    token: str,
    next_url: str,
    setup: str | None,
    error: str = "",
    status: int = 200,
) -> TemplateResponse:
    from savdex import twofactor
    from savdex.adminsite import _theme_version, site
    from savdex.web import shared

    context: dict[str, object] = {
        "site_header": site.site_header,
        "site_title": site.site_title,
        "site_url": site.site_url,
        "has_permission": False,
        "is_popup": False,
        "is_nav_sidebar_enabled": False,
        "savdex_logo": shared.appearance_logo(shared.settings_values()),
        "savdex_theme_version": _theme_version(),
        "title": "Код подтверждения",
        "token": token,
        "next": next_url,
        "error": error,
        "setup": setup is not None,
        "account": admin.email,
    }

    if setup is not None:
        uri = twofactor.provisioning_uri(setup, admin.email)
        context["qr"] = mark_safe(twofactor.qr_svg(uri))  # SVG собран segno из нашего адреса
        context["secret"] = twofactor.grouped(setup)

    return TemplateResponse(request, "admin/savdex_2fa.html", context, status=status)


@never_cache
@csrf_exempt
def two_factor_page(request: HttpRequest) -> HttpResponse:
    """
    /py/admin/login/2fa/: второй шаг входа (проверка 16.12, №1). Вошедший
    паролем сотрудник вводит код из приложения; ещё не подключавший —
    сначала сканирует QR-код (секрет живёт в сессии до первого верного
    кода). Верный код — отметка в сессии сайта и кука админки; неверный —
    строка журнала, пять за 15 минут — код не принимается до конца окна.
    CSRF — токеном сессии Laravel, как у страницы входа.
    """
    from savdex import twofactor
    from savdex.audit import client_ip
    from savdex.web import session
    from savdex.web.forms import RefusedError, action, input_of

    started = session.start(request)
    visitor = started[1] if started is not None else None
    uid = visitor.user_id if visitor is not None else None
    admin = bridge.load_admin(connections["default"], uid) if uid is not None else None
    next_url = twofactor.safe_next(request.GET.get("next") or request.POST.get("next"))

    if started is None or admin is None:
        # Не вошёл паролем, не сотрудник или выданный пароль — как без входа
        return HttpResponseRedirect(f"{LOGIN}?next={quote(next_url, safe='/')}")

    store = started[0]
    current = twofactor.state(admin.id)
    setup: str | None = None

    if current.confirmed_at is not None and current.secret is None:
        # Подключено, но секрет не расшифровать (сменили APP_KEY без
        # прежнего ключа в APP_PREVIOUS_KEYS): подключать заново по одному
        # паролю нельзя — это и был бы обход второго фактора
        log.error("twofactor.secret_unreadable", extra={"user": admin.id})

        return HttpResponse(
            "Код подтверждения сейчас не проверить. Обратитесь к мегаадмину: "
            "он сбросит подключение (manage.py reset_2fa).",
            status=503,
            content_type="text/plain; charset=utf-8",
        )

    if not current.enrolled:
        # Подключение: секрет — в сессии (зашифрован), пока код не подтвердит его
        sealed = store.get(twofactor.SESSION_SETUP)
        setup = twofactor.unseal(sealed)[0] if isinstance(sealed, str) else None

        if setup is None:
            setup = twofactor.new_secret()
            store.put(twofactor.SESSION_SETUP, twofactor.seal(setup))

    if request.method != "POST":
        return _two_factor_page(request, admin, token=store.token, next_url=next_url, setup=setup)

    try:
        action(request, auth=False, throttle=30, throttle_minutes=1, throttle_prefix="admin-2fa")
    except RefusedError as refused:
        return refused.response

    code = twofactor.clean_code(input_of(request).get("code"))
    result, now = twofactor.attempt(admin, code, setup_secret=setup, ip=client_ip(request))

    if result != "ok" or now.confirmed_at is None:
        error = (
            "Слишком много неверных кодов. Попробуйте через 15 минут."
            if result == "over"
            else "Неверный код. Проверьте время на телефоне и введите код заново."
        )

        return _two_factor_page(
            request,
            admin,
            token=store.token,
            next_url=next_url,
            setup=setup,
            error=error,
            status=429 if result == "over" else 422,
        )

    store.forget(twofactor.SESSION_SETUP)
    store.put(twofactor.SESSION_OK, twofactor.marker(admin.id, now.confirmed_at))
    # Права выросли — номер сессии новый (как после пароля)
    store.migrate()
    store.regenerate_token()
    # Отпечаток куки — уже с временем подключения второго фактора
    fresh = bridge.load_admin(connections["default"], admin.id)
    response = HttpResponseRedirect(next_url)

    if fresh is None or not next_url.startswith(bridge.HOME):
        return response

    return _session_cookie(response, request, fresh.id, fresh.stamp)


@require_POST
@never_cache
def logout(request: HttpRequest) -> HttpResponse:
    """
    Выход — из админки и с сайта разом, как у Filament (одна сессия
    Laravel). Форма админки защищена джанговским CSRF.
    """
    from savdex import laravel_session
    from savdex.web import guard, session
    from savdex.web.request import context

    # Без куки сессии Laravel выходить с сайта не из чего — не создаём
    # пустую сессию ради того, чтобы её тут же закрыть
    if laravel_session.cookie_name() in request.COOKIES:
        started = session.start(request)
        ctx = context(request, redirect=False)

        if started is not None and not isinstance(ctx, HttpResponse):
            store = started[0]
            guard.logout(ctx, store)
            store.invalidate()
            store.regenerate_token()

    response = HttpResponseRedirect(LOGIN)
    response.delete_cookie(bridge.COOKIE, path=bridge.COOKIE_PATH)

    return response
