"""
Сеть посетителя — ключ пределов и счётчиков (audit.network): IPv4 — сам
адрес, IPv6 — /64. Во всех местах, где предел считается по адресу. Без базы.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from django.test import RequestFactory

from savdex import audit
from savdex.market import api
from savdex.market.payments import base
from savdex.web import throttle, view_counter


@pytest.mark.parametrize(
    ("адрес", "сеть"),
    [
        ("203.0.113.7", "203.0.113.7"),
        ("2a05:45c0:1:2:3:4:5:6", "2a05:45c0:1:2::/64"),
        ("2A05:45C0:0001:0002::1", "2a05:45c0:1:2::/64"),
        ("::ffff:203.0.113.7", "203.0.113.7"),
        ("", ""),
        (None, ""),
        ("мусор", "мусор"),
    ],
)
def test_сеть(адрес, сеть):
    assert audit.network(адрес) == сеть


#: Ключ счётчика гостя по запросу
КЛЮЧИ = {
    "частота": lambda r: throttle.signature(_гость(r)),
    "просмотры": lambda r: view_counter._who(_гость(r)),
    "просмотры маркета": api._visitor_net,
    "колбэки оплаты": base._keys,
}


def _гость(request):
    return SimpleNamespace(visitor=SimpleNamespace(user_id=None), request=request)


@pytest.mark.parametrize("ключ", КЛЮЧИ)
def test_предел_по_сети(ключ):
    def с(адрес: str) -> object:
        return КЛЮЧИ[ключ](RequestFactory().get("/", headers={"X-Forwarded-For": адрес}))

    assert с("2a05:45c0:1:2::1") == с("2a05:45c0:1:2:ffff::9")
    assert с("2a05:45c0:1:2::1") != с("2a05:45c0:1:3::1")
    assert с("203.0.113.7") != с("203.0.113.8")
