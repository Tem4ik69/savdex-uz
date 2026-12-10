"""
Этап 8: Django отвечает на все адреса — и на те, что раньше отдавал
Laravel сам, без маршрута в правилах Apache.

- 404 и 500 — страница ошибки в оформлении сайта, как обработчик
  исключений в bootstrap/app.php (savdex/web/views.error, «голая»: без
  сессии — посредники группы web на несовпавшем маршруте не работают);
  у разделов Django /py/… — свои страницы Django;
- чужой Host и нулевой байт в адресе — 400;
- адреса бывшей панели Filament (/admin, /admin/login, /admin/python,
  /admin/…) — в админку Django; служебные адреса Livewire и Filament — 404.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest
from django.http import HttpResponseRedirect as Redirect

log = logging.getLogger("savdex")


# ── Ошибки ───────────────────────────────────────────────────────────


def _bare_error(request: HttpRequest, status: int, message: str = "") -> HttpResponse:
    """Страница ошибки без сессии, язык — из префикса адреса."""
    from dataclasses import replace

    from savdex.web import locales
    from savdex.web.request import context
    from savdex.web.views import error

    first = context(request, redirect=False, start_session=False)

    if isinstance(first, HttpResponse):
        return first

    return error(
        replace(first, locale=first.url_locale or locales.DEFAULT), status, bare=True,
        message=message,
    )  # fmt: skip


def page_not_found(request: HttpRequest, exception: Exception | None = None) -> HttpResponse:
    """handler404: несовпавший маршрут — как NotFoundHttpException у Laravel."""
    if request.path.startswith("/py/"):
        from django.views.defaults import page_not_found as django_404

        return django_404(request, exception)

    return _bare_error(request, 404)


def server_error(request: HttpRequest) -> HttpResponse:
    """
    handler500: ошибка сервера — страница с кодом обращения, код и
    сообщение — в журнал. Если не собралась и она (база недоступна) —
    простой текст, а не вторая ошибка.
    """
    if request.path.startswith("/py/"):
        from django.views.defaults import server_error as django_500

        return django_500(request)

    try:
        return _bare_error(request, 500, message="Ошибка сервера")
    except Exception:
        log.exception("Страница ошибки 500 не собралась")

        return HttpResponse(
            "Ошибка сервера. Попробуйте обновить страницу через минуту.\n",
            status=500,
            content_type="text/plain; charset=utf-8",
        )


# ── Негодные запросы ─────────────────────────────────────────────────


class NulPathMiddleware:
    """
    Нулевой байт в пути (/company/%00) — 400 сразу: адрес такой не бывает,
    а дальше он дошёл бы до PostgreSQL и уронил бы запрос с 500.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if "\x00" in request.path_info or (
            # В админке нулевой байт в поиске, фильтре или поле формы тоже
            # доходил до базы (500); сайт свои поля чистит сам (forms._clean)
            request.path_info.startswith("/py/admin/") and _nul_in_input(request)
        ):
            return HttpResponseBadRequest("Bad Request", content_type="text/plain; charset=utf-8")

        return self.get_response(request)


def _nul_in_input(request: HttpRequest) -> bool:
    """Нулевой байт в строке запроса или в полях обычной формы."""
    if "%00" in request.META.get("QUERY_STRING", "").lower():
        return True

    if request.method == "POST" and request.content_type == "application/x-www-form-urlencoded":
        return any("\x00" in v for values in request.POST.lists() for v in values[1])

    return False


class KnownHostMiddleware:
    """
    Чужой Host — 400 до всего остального. Django сверяет его со своим
    списком (ALLOWED_HOSTS) только там, где код спрашивает адрес, а вход
    в админку и статика отвечают раньше, чем до этого доходит дело.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        # Не из списка — DisallowedHost, Django отвечает 400
        request.get_host()

        return self.get_response(request)


# ── Бывшая панель Filament ───────────────────────────────────────────


def admin(request: HttpRequest, rest: str = "") -> HttpResponse:
    """
    /admin… — в админку Django: вход — на её вход, переход /admin/python
    ?next=… (пропуск из Filament) — сразу туда, куда вёл, остальное — на
    её главную. Вход и права админка Django проверяет сама.
    """
    from savdex import bridge
    from savdex.adminlogin import LOGIN

    rest = rest.strip("/")

    if rest == "login":
        return Redirect(LOGIN)

    if rest == "python":
        return Redirect(bridge.safe_next(request.GET.get("next")))

    return Redirect(bridge.HOME)


def gone(request: HttpRequest, rest: str = "") -> HttpResponse:
    """Служебные адреса Livewire и Filament: их больше нет."""
    return page_not_found(request)
