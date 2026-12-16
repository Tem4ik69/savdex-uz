"""
Защитные заголовки, которых SecurityMiddleware Django не ставит сам
(настройки HTTPS, HSTS и прочего — savdex/settings.py).

- Content-Security-Policy: frame-ancestors 'self' — современная замена
  X-Frame-Options: страницы площадки нельзя встроить в чужой сайт и
  подсунуть под невидимую кнопку. Остальной CSP не задаётся: сторонние
  счётчики, карты и платёжная форма потребовали бы списка, который легко
  сломать.
- Content-Security-Policy-Report-Only со script-src (проверка 16.12,
  №11): пока только отчёт — браузер пишет нарушения в консоль и ничего
  не блокирует. Список источников — сайт, gtag.js Google и отпечаток
  встроенной части тега (savdex/web/analytics.py), шрифты Bunny, карта
  OpenStreetMap. Когда нарушений на тестовом и боевом не останется —
  перевести в Content-Security-Policy (сначала не включать: сломается
  аналитика).
- Permissions-Policy — камера, микрофон и прочее площадке не нужны;
  геолокация — только своему сайту.
Ответ, где заголовок уже стоит, не трогается.
"""

from __future__ import annotations

from collections.abc import Callable

from django.http import HttpRequest, HttpResponse

FRAME_ANCESTORS = "frame-ancestors 'self'; object-src 'none'; base-uri 'self'"
PERMISSIONS = (
    "camera=(), microphone=(), payment=(), usb=(), geolocation=(self), "
    "display-capture=(), serial=(), hid=(), bluetooth=(), browsing-topics=()"
)

#: Будущий CSP — пока в режиме отчёта. script-src без 'unsafe-inline':
#: встроенные скрипты (кроме тега GA с его отпечатком) попадут в отчёт
_REPORT_ONLY = (
    "default-src 'self'",
    "script-src 'self' {gtag}",
    "style-src 'self' 'unsafe-inline' https://fonts.bunny.net",
    "font-src 'self' data: https://fonts.bunny.net",
    "img-src 'self' data: blob: https:",
    "connect-src 'self' https://*.google-analytics.com https://*.analytics.google.com "
    "https://www.googletagmanager.com",
    "frame-src 'self' https://www.openstreetmap.org",
    "form-action 'self' https:",
    "frame-ancestors 'self'",
    "object-src 'none'",
    "base-uri 'self'",
)


def report_only_policy() -> str:
    """CSP в режиме отчёта: с адресом gtag.js и отпечатком встроенного тега GA."""
    from savdex.web import analytics

    gtag = " ".join([analytics.GTAG_ORIGIN, *analytics.csp_script_hashes()])

    return "; ".join(part.format(gtag=gtag) for part in _REPORT_ONLY)


class SecurityHeadersMiddleware:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        response = self.get_response(request)

        if "Content-Security-Policy" not in response:
            response["Content-Security-Policy"] = FRAME_ANCESTORS

        if "Content-Security-Policy-Report-Only" not in response:
            response["Content-Security-Policy-Report-Only"] = report_only_policy()

        if "Permissions-Policy" not in response:
            response["Permissions-Policy"] = PERMISSIONS

        return response
