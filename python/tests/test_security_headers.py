"""
Защитные заголовки и HTTPS (savdex/settings.py, savdex/web/headers.py):
http:// — на https://, кроме проверки здоровья; HSTS; страницы
площадки нельзя встроить в чужой сайт.
"""

from __future__ import annotations

from django.test import Client, override_settings

БОЕВЫЕ = {
    "SECURE_SSL_REDIRECT": True,
    "SECURE_HSTS_SECONDS": 31_536_000,
}


@override_settings(**БОЕВЫЕ)
def test_http_на_https():
    response = Client().get("/catalog")

    assert response.status_code == 301
    assert response["Location"] == "https://testserver/catalog"


@override_settings(**БОЕВЫЕ)
def test_проверка_здоровья_без_редиректа():
    # Проверка контейнера ходит внутрь по HTTP: редирект — не ответ сайта
    assert Client().get("/up").status_code != 301
    assert Client().get("/py/up").status_code != 301


@override_settings(**БОЕВЫЕ)
def test_заголовки_на_https():
    response = Client().get("/up", secure=True)

    assert response["Strict-Transport-Security"] == "max-age=31536000"
    assert response["X-Frame-Options"] == "SAMEORIGIN"
    assert response["Content-Security-Policy"] == (
        "frame-ancestors 'self'; object-src 'none'; base-uri 'self'"
    )
    assert response["X-Content-Type-Options"] == "nosniff"
    assert "camera=()" in response["Permissions-Policy"]


# ── CSP в режиме отчёта (проверка 16.12, №11) ───────────────────────


def _директивы(policy: str) -> dict[str, list[str]]:
    return {
        part.split()[0]: part.split()[1:] for part in (p.strip() for p in policy.split(";")) if part
    }


def test_csp_пока_только_отчёт(monkeypatch):
    monkeypatch.delenv("GA4_MEASUREMENT_ID", raising=False)
    monkeypatch.setenv("APP_ENV", "local")
    response = Client().get("/up")
    отчёт = _директивы(response["Content-Security-Policy-Report-Only"])

    # Блокирующий CSP — прежний, без script-src: сначала только отчёт
    assert "script-src" not in response["Content-Security-Policy"]
    assert отчёт["script-src"] == ["'self'", "https://www.googletagmanager.com"]
    assert "'unsafe-inline'" not in отчёт["script-src"]
    assert отчёт["object-src"] == ["'none'"]
    assert отчёт["frame-ancestors"] == ["'self'"]


def test_csp_учитывает_тег_ga(monkeypatch):
    """Отпечаток в script-src — ровно от встроенного скрипта, который ставит head_tags."""
    import base64
    import hashlib
    import re

    from savdex.web import analytics, headers

    monkeypatch.setenv("GA4_MEASUREMENT_ID", "G-TEST1234")
    теги = analytics.head_tags("/catalog")
    [встроенный] = [t for t in теги if t.startswith("<script>")]
    тело = re.fullmatch(r"<script>(.*)</script>", встроенный, re.S).group(1)
    отпечаток = base64.b64encode(hashlib.sha256(тело.encode()).digest()).decode()

    отчёт = _директивы(headers.report_only_policy())

    assert f"'sha256-{отпечаток}'" in отчёт["script-src"]
    assert "https://www.googletagmanager.com" in отчёт["script-src"]
    assert "https://*.google-analytics.com" in отчёт["connect-src"]
