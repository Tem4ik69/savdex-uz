"""
Админка на Django: «кто открыл раздел» и выход.

Сами разделы и сайт админки — в savdex/adminsite.py. Здесь — то, без
чего не обойдётся ни один раздел: кто этот человек. Вход — своя
страница (savdex/adminlogin.py) или уже открытая сессия сайта.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from django.db import connections
from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseBase,
    HttpResponseForbidden,
    HttpResponseRedirect,
)
from django.utils.html import format_html
from django.views.decorators.csrf import csrf_exempt

from savdex import bridge

#: Страница входа (savdex/adminlogin.py)
LOGIN = "/py/admin/login/"
#: Выход (savdex/adminlogin.py, logout)
LOGOUT = "/py/admin/logout/"


def _to_login(path: str) -> HttpResponseRedirect:
    """На страницу входа — с адресом, куда вернуться."""
    return HttpResponseRedirect(f"{LOGIN}?next={quote(path, safe='/')}")


class AdminMiddleware:
    """
    Кто открыл раздел Django-админки.

    На каждом запросе заново: подпись куки → номер → пользователь из
    базы с его ролью и правами. Куки нет или она истекла — сессия сайта
    (Laravel): вошедший на сайт сотрудник, уже вводивший в этой сессии
    код второго фактора, проходит без повторного входа, кука выдаётся
    заново; не вводивший — на страницу кода (savdex/twofactor.py). Не
    вошёл — на страницу входа; с выданным паролем — на его смену
    (RequirePasswordChange).
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponseBase]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        request.admin = None  # type: ignore[attr-defined]

        if not request.path.startswith(bridge.HOME) or request.path.startswith(LOGIN):
            return self.get_response(request)

        if not bridge.enabled():
            return HttpResponse(
                "Админка на Python отключена: на сервере не задан APP_KEY.",
                status=503,
                content_type="text/plain; charset=utf-8",
            )

        entry = bridge.session_data(request.COOKIES.get(bridge.COOKIE))
        admin = bridge.load_admin(connections["default"], entry[0]) if entry is not None else None

        # Пароль с тех пор сменили или сбросили — этот вход закрыт
        if admin is not None and entry is not None and admin.stamp != entry[1]:
            admin = None
        fresh = False

        if admin is None:
            # Сессия сайта — только чтение: страница админки не должна
            # продлевать её, старить флеш-сообщения сайта и т. п.
            from savdex import laravel_session

            visitor = laravel_session.identify(request.COOKIES, connections["default"])

            if visitor.user_id is None:
                return _to_login(request.get_full_path())

            admin = bridge.load_admin(connections["default"], visitor.user_id)

            if admin is None:
                return _refused(connections["default"], visitor.user_id)

            # Пароль на сайте — ещё не вход в админку: нужен код второго
            # фактора в этой сессии (savdex/twofactor.py)
            from savdex import twofactor

            if not twofactor.passed(visitor.session, admin.id):
                # Выйти можно и без кода: выход закрывает сессию сайта. Вид
                # выхода админки Django пускает только «вошедшего» — без
                # куки входа, она выдаётся только после кода
                if request.path == LOGOUT and request.method == "POST":
                    from savdex.adminsite import StaffUser

                    request.admin = admin  # type: ignore[attr-defined]
                    request.user = StaffUser(admin)  # type: ignore[assignment]

                    return self.get_response(request)

                return HttpResponseRedirect(
                    f"{twofactor.PAGE}?next={quote(request.get_full_path(), safe='/')}"
                )

            fresh = True

        request.admin = admin  # type: ignore[attr-defined]
        # Админка Django спрашивает права у request.user
        from savdex.adminsite import StaffUser

        request.user = StaffUser(admin)  # type: ignore[assignment]

        response = self.get_response(request)

        if fresh:
            response.set_cookie(
                bridge.COOKIE,
                bridge.session_cookie(admin.id, admin.stamp),
                max_age=bridge.SESSION_TTL,
                path=bridge.COOKIE_PATH,
                secure=request.is_secure(),
                httponly=True,
                samesite="Lax",
            )

        return response


def _refused(connection: Any, user_id: int) -> HttpResponseBase:  # noqa: ANN401
    """Вошёл на сайт, но в админку нельзя: выданный пароль — сменить, иначе — 403."""
    with connection.cursor() as cursor:
        cursor.execute(
            "select is_admin, status, must_change_password from users where id = %s", [user_id]
        )
        row = cursor.fetchone()

    if row is not None and row[0] and row[1] == "active" and row[2]:
        return HttpResponseRedirect("/password/change")

    return HttpResponseForbidden(
        format_html(
            '<!doctype html><meta charset="utf-8"><title>Нет доступа</title>'
            "<p>У этой учётной записи нет доступа к админке. "
            '<a href="{}">На сайт</a> · <a href="{}">Войти другим пользователем</a></p>',
            "/",
            LOGIN,
        )
    )


@csrf_exempt
def login(request: HttpRequest) -> HttpResponseBase:
    """
    /py/login — бывший вход по пропуску из Laravel. Пропуска больше никто
    не выдаёт и сайт их не принимает: адрес ведёт на обычный вход в админку.
    """
    return HttpResponseRedirect(LOGIN)


def logout(request: HttpRequest) -> HttpResponseBase:
    """/py/logout — старый адрес выхода: теперь выход из админки и с сайта."""
    from savdex import adminlogin

    return adminlogin.logout(request)
