"""
Второй фактор входа сотрудников (savdex/twofactor.py, проверка 16.12, №1)
— без базы: шифр секрета, коды и допуск часов, куда возвращаться.
Вход целиком — tests/test_admin_login.py и tests/test_market_staff_api.py.
"""

from __future__ import annotations

import base64

import pyotp
import pytest

from savdex import laravel_session, twofactor

KEY = b"twofactor-test-key-0123456789abc"


@pytest.fixture(autouse=True)
def ключ(monkeypatch):
    monkeypatch.setenv("APP_KEY", "base64:" + base64.b64encode(KEY).decode())
    monkeypatch.delenv("APP_PREVIOUS_KEYS", raising=False)


def test_секрет_шифруется_и_читается():
    секрет = twofactor.new_secret()
    шифр = twofactor.seal(секрет, 123)

    assert секрет not in шифр
    assert twofactor.unseal(шифр) == (секрет, 123)


def test_секрет_laravel_fortify_читается():
    """Fortify хранил encrypt($secret) — с сериализацией PHP."""
    шифр = laravel_session.encrypt('s:32:"JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP";', KEY)

    assert twofactor.unseal(шифр) == ("JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP", 0)


@pytest.mark.parametrize(
    "значение", [None, "", "мусор", laravel_session.encrypt("not base32!", KEY)]
)
def test_нечитаемый_секрет_не_подключён(значение):
    assert twofactor.unseal(значение) == (None, 0)


def test_чужой_ключ_не_читает(monkeypatch):
    шифр = twofactor.seal("JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP")
    monkeypatch.setenv("APP_KEY", "base64:" + base64.b64encode(b"x" * 32).decode())

    assert twofactor.unseal(шифр) == (None, 0)


def test_код_с_допуском_в_полминуты():
    секрет = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
    сейчас = 1_790_000_000
    шаг = сейчас // 30
    totp = pyotp.TOTP(секрет)

    assert twofactor.matching_step(секрет, totp.generate_otp(шаг), сейчас) == шаг
    assert twofactor.matching_step(секрет, totp.generate_otp(шаг - 1), сейчас) == шаг - 1
    assert twofactor.matching_step(секрет, totp.generate_otp(шаг + 1), сейчас) == шаг + 1
    assert twofactor.matching_step(секрет, totp.generate_otp(шаг - 2), сейчас) is None
    assert twofactor.matching_step(секрет, "12345", сейчас) is None
    assert twofactor.matching_step(секрет, "abcdef", сейчас) is None


def test_код_из_формы():
    assert twofactor.clean_code(" 123 456 ") == "123456"
    assert twofactor.clean_code("123-456") == "123456"
    assert twofactor.clean_code(None) == ""


def test_qr_и_адрес_для_приложения():
    адрес = twofactor.provisioning_uri("JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP", "admin@savdex.uz")

    assert адрес.startswith("otpauth://totp/SavdEx:admin%40savdex.uz?")
    assert "issuer=SavdEx" in адрес
    assert twofactor.qr_svg(адрес).startswith("<svg")
    assert twofactor.grouped("ABCDEFGHIJ") == "ABCD EFGH IJ"


@pytest.mark.parametrize(
    ("значение", "итог"),
    [
        ("/py/admin/geo/country/", "/py/admin/geo/country/"),
        ("/market/warehouse", "/market/warehouse"),
        ("/uz/market/warehouse", "/uz/market/warehouse"),
        ("/market/point?x=1", "/market/point?x=1"),
        ("//evil.example/market/warehouse", "/py/admin/"),
        ("https://evil.example/", "/py/admin/"),
        ("/market/warehouse/\\evil", "/py/admin/"),
        ("/market/cart", "/py/admin/"),
        (None, "/py/admin/"),
    ],
)
def test_куда_после_кода(значение, итог):
    assert twofactor.safe_next(значение) == итог


def test_отметка_сессии_другого_сотрудника_не_годится():
    assert not twofactor.passed({}, 5)
    assert not twofactor.passed({twofactor.SESSION_OK: {"uid": 6, "at": "x"}}, 5)
    assert not twofactor.passed({twofactor.SESSION_OK: "5"}, 5)


def test_шифр_помещается_в_столбец():
    """users.two_factor_secret — varchar(255)."""
    assert len(twofactor.seal(twofactor.new_secret(), 2**40)) <= 255


def test_отметка_сессии_со_сроком():
    """Без времени ввода или старше MARKER_TTL — не годится (до базы не доходит)."""
    import time

    старая = twofactor.marker(5, "2026-12-16 10:00:00", time.time() - twofactor.MARKER_TTL - 1)

    assert not twofactor.passed({twofactor.SESSION_OK: старая}, 5)
    assert not twofactor.passed({twofactor.SESSION_OK: {"uid": 5, "at": "x"}}, 5)
