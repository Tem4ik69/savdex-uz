"""
Кука входа в админку Django (savdex/bridge.py) и её страницы: кто вошёл,
куда вернуть после входа, выход. Старый вход по пропуску из Laravel
(/py/login) закрыт: адрес ведёт на страницу входа.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

import pytest
from django.test import Client

from savdex import access, adminpanel, bridge
from savdex.dashboard import widgets

APP_KEY = "base64:" + base64.b64encode(b"k" * 32).decode()


@pytest.fixture(autouse=True)
def ключи(monkeypatch, settings):
    monkeypatch.setenv("APP_KEY", APP_KEY)
    settings.SECRET_KEY = "проверочный-ключ-" + "x" * 40
    settings.SECRET_KEY_IS_REAL = True


class TestВход:
    @pytest.mark.parametrize(
        "next_",
        [
            "https://evil.example/",
            "//evil.example/",
            "/py/admin//x",
            "/admin",
            None,
            5,
            "/py/admin/\n",
        ],
    )
    def test_чужой_адрес_заменяется(self, next_):
        assert bridge.safe_next(next_) == bridge.HOME
        assert bridge.safe_next("/py/admin/geo/") == "/py/admin/geo/"

    def test_без_app_key_вход_выключен(self, monkeypatch):
        monkeypatch.delenv("APP_KEY")

        assert not bridge.enabled()

    def test_без_настоящего_secret_key_вход_выключен(self, settings):
        settings.SECRET_KEY_IS_REAL = False

        assert not bridge.enabled()


class TestКука:
    def test_туда_и_обратно(self):
        assert bridge.session_uid(bridge.session_cookie(7)) == 7

    def test_подделанная(self):
        value = bridge.session_cookie(7)

        assert bridge.session_uid(value[:-2] + "xx") is None
        assert bridge.session_uid("") is None
        assert bridge.session_uid(None) is None

    def test_истёкшая(self, monkeypatch):
        value = bridge.session_cookie(7)
        сейчас = time.time()
        monkeypatch.setattr(time, "time", lambda: сейчас + bridge.SESSION_TTL + 5)

        assert bridge.session_uid(value) is None


def сотрудник(**поправки) -> access.Admin:
    return access.Admin(
        **{
            "id": 7,
            "name": "Анна",
            "email": "anna@savdex.uz",
            "is_admin": True,
            "role": "content_manager",
            "status": "active",
        }
        | поправки
    )


def вошедший(**настройки) -> Client:
    """Браузер с кукой входа Анны."""
    client = Client(**настройки)
    client.cookies[bridge.COOKIE] = bridge.session_cookie(7)

    return client


def пропуск(uid: int) -> str:
    """Верно подписанный пропуск, какой раньше выдавала админка на Laravel."""
    key = hmac.new(base64.b64decode(APP_KEY[7:]), b"savdex-django-bridge-v1", hashlib.sha256)
    payload = {"uid": uid, "next": "/py/admin/geo/", "exp": int(time.time()) + 60, "nonce": "n"}
    body, _, _ = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().partition("=")
    подпись = hmac.new(key.digest(), body.encode(), hashlib.sha256).digest()

    return body + "." + base64.urlsafe_b64encode(подпись).decode().rstrip("=")


class TestСтраницы:
    """Вход, раздел и выход — с подменённым чтением пользователя из базы."""

    @pytest.fixture
    def база(self, monkeypatch):
        люди: dict[int, access.Admin | None] = {7: сотрудник()}
        monkeypatch.setattr(bridge, "load_admin", lambda _conn, uid: люди.get(uid))
        # Базы здесь нет, а виджеты главной её читают; они проверены
        # на PostgreSQL в tests/test_dashboard.py
        monkeypatch.setattr(widgets, "for_request", lambda request: [])
        # Логотип в шапке — из настроек площадки в базе; здесь его нет
        from savdex.web import shared

        monkeypatch.setattr(shared, "settings_values", lambda: {})

        return люди

    def test_вход_и_раздел(self, база):
        page = вошедший().get("/py/admin/")

        assert page.status_code == 200
        assert "Анна" in page.content.decode()
        # Контент-менеджеру справочники выданы — раздел стран виден
        assert "Страны" in page.content.decode()

    def test_без_входа_на_страницу_входа(self, база):
        # С шага 67 вход — своя страница Django, а не пропуск из Laravel
        response = Client().get("/py/admin/geo/?page=2")

        assert response.status_code == 302
        assert response["Location"] == "/py/admin/login/?next=/py/admin/geo/%3Fpage%3D2"

    def test_снятые_права_действуют_сразу(self, база):
        client = вошедший()

        база[7] = None  # заблокировали, удалили или сняли роль

        assert client.get("/py/admin/").status_code == 302

    def test_пропуск_больше_не_принимается(self, база):
        """Даже верно подписанный: адрес только ведёт на страницу входа."""
        client = Client(enforce_csrf_checks=True)

        for response in (client.post("/py/login", {"token": пропуск(7)}), client.get("/py/login")):
            assert response.status_code == 302
            assert response["Location"] == "/py/admin/login/"
            assert bridge.COOKIE not in response.cookies

        assert client.get("/py/admin/").status_code == 302

    def test_выход_защищён_от_подделки_запроса(self, база):
        client = вошедший(enforce_csrf_checks=True)

        assert client.post("/py/logout").status_code == 403

    def test_выход(self, база):
        response = вошедший().post("/py/logout")

        assert response.status_code == 302
        assert response.cookies[bridge.COOKIE].value == ""

    def test_без_app_key_раздел_закрыт(self, база, monkeypatch):
        monkeypatch.delenv("APP_KEY")

        assert Client().get("/py/admin/").status_code == 503

    def test_промежуточный_слой_не_трогает_прочие_адреса(self):
        assert Client().get("/py/up").status_code == 200
        assert adminpanel.LOGIN == "/py/admin/login/"
