"""
Проверка 16.12, №7: ключи из адресов запросов не попадают в журнал и на
экран. Текст ошибки httpx содержит полный адрес — с api_secret GA4 и
токеном бота Telegram в пути.
"""

from __future__ import annotations

import httpx

from savdex.masking import http_error

СЕКРЕТ = "s3cr3t-api-key"


def _ошибка_статуса() -> httpx.HTTPStatusError:
    запрос = httpx.Request("POST", f"https://example.test/mp/collect?api_secret={СЕКРЕТ}")
    ответ = httpx.Response(403, request=запрос)

    return httpx.HTTPStatusError(f"403 for url {запрос.url}", request=запрос, response=ответ)


def test_код_ответа_без_адреса():
    ошибка = _ошибка_статуса()

    assert СЕКРЕТ in str(ошибка)
    assert http_error(ошибка) == "HTTP 403"


def test_сбой_связи_только_видом():
    запрос = httpx.Request("POST", f"https://api.telegram.org/bot{СЕКРЕТ}/sendMessage")
    ошибка = httpx.ConnectTimeout(f"timeout {запрос.url}", request=запрос)

    assert http_error(ошибка) == "ConnectTimeout"


def test_вызов_telegram_не_отдаёт_токен(monkeypatch):
    from savdex.web import messaging

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", СЕКРЕТ)

    def отказ(url, **kwargs):
        raise httpx.ConnectError(f"cannot connect to {url}")

    monkeypatch.setattr(messaging.httpx, "post", отказ)

    ok, текст = messaging._call("getMe", {})

    assert not ok
    assert СЕКРЕТ not in текст
    assert "ConnectError" in текст


def test_журналы_отправки_без_текста_ошибки_httpx():
    """Сбои GA4, Telegram и WhatsApp пишутся через http_error, а не текстом ошибки."""
    from pathlib import Path

    корень = Path(__file__).resolve().parents[1] / "savdex"
    события = (корень / "product_events.py").read_text(encoding="utf-8")
    сообщения = (корень / "web/messaging.py").read_text(encoding="utf-8")

    assert '"product_events.ga4_failed: %s", http_error(e)' in события
    assert 'send_error: %s", masked(e)' not in сообщения
    assert сообщения.count('send_error: %s", http_error(e)') == 3
