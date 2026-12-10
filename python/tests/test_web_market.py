"""
Маркетплейс: страницы (savdex/web/market.py).

Сервер отдаёт страницу и то, что нужно до загрузки данных; сами данные
страница берёт запросами к /market/api/… (проверки — test_market.py).
Здесь проверяется, что адреса открываются на всех языках, что каталог
передаёт странице строку отбора, а кабинет продавца знает свои вкладки,
и что до запуска страницы закрыты от поисковиков и не открываются на
боевом.

Нужен PostgreSQL (SAVDEX_PARITY_PG_URL); общая часть — в web_site.py.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from .pg_admin import нужна_база, свежая_база
from .web_site import адрес, открыть, страница

pytestmark = нужна_база


@pytest.fixture(scope="module")
def сайт() -> Iterator[str]:
    свежая_база()

    with адрес() as root:
        yield root


@pytest.mark.parametrize(
    ("path", "component"),
    [
        ("/market", "market/Home"),
        ("/uz/market", "market/Home"),
        ("/market/catalog", "market/Catalog"),
        ("/en/market/catalog", "market/Catalog"),
        ("/market/product/kazan-chugunnyj-12l", "market/Product"),
        ("/market/cart", "market/Cart"),
        ("/market/checkout", "market/Checkout"),
        ("/market/orders", "market/Orders"),
        ("/market/orders/AB23CD45EF", "market/Order"),
        ("/market/shop/technomir", "market/Shop"),
        ("/tr/market/sell", "market/Sell"),
        ("/market/seller", "market/Seller"),
    ],
)
def test_страницы_открываются(сайт, path, component):
    д = открыть(сайт, path)

    assert д["status"] == 200
    assert страница(д["body"])["component"] == component
    # До запуска страницы в поиск не попадают
    assert "noindex" in д["body"]


def test_каталог_передаёт_странице_строку_отбора(сайт):
    д = открыть(сайт, "/market/catalog?category=home&sort=cheap&attr.color=red,blue&page=2")

    assert страница(д["body"])["props"]["search"] == (
        "category=home&sort=cheap&attr.color=red,blue&page=2"
    )


def test_каталог_не_пускает_бесконечную_строку_отбора(сайт):
    д = открыть(сайт, "/market/catalog?q=" + "a" * 5000)

    assert len(страница(д["body"])["props"]["search"]) == 2000


def test_товар_получает_свой_адрес(сайт):
    д = открыть(сайт, "/market/product/smartfon-nova-x5-256")

    assert страница(д["body"])["props"]["slug"] == "smartfon-nova-x5-256"


def test_кривой_адрес_товара_не_открывается(сайт):
    assert открыть(сайт, "/market/product/Товар!")["status"] == 404


@pytest.mark.parametrize(
    ("адрес_вкладки", "вкладка"),
    [("", "products"), ("?tab=stock", "stock"), ("?tab=чужая", "products")],
)
def test_кабинет_продавца_знает_только_свои_вкладки(сайт, адрес_вкладки, вкладка):
    д = открыть(сайт, "/market/seller" + адрес_вкладки)

    assert страница(д["body"])["props"]["tab"] == вкладка


БОЕВОЙ = {"APP_ENV": "production", "DJANGO_ALLOWED_HOSTS": "*"}


@pytest.mark.parametrize(
    "path",
    [
        "/market",
        "/market/catalog",
        "/uz/market/catalog",
        "/market/product/krem-dlya-ruk",
        "/market/shop/magazin",
        "/market/soon",
        "/uz/market/soon",
    ],
)
def test_на_боевом_бета_открывает_просмотр(сайт, path):
    """Бета до запуска: главная, каталог, товар, продавец и «Скоро откроется»."""
    д = открыть(сайт, path, env=БОЕВОЙ)

    assert д["status"] == 200
    assert страница(д["body"])["props"]["marketPreview"] is True


@pytest.mark.parametrize(
    "path",
    [
        "/market/cart",
        "/market/checkout",
        "/market/orders",
        "/market/orders/AB23CD45EF",
        "/market/sell",
        "/market/seller",
        "/market/warehouse",
        "/market/point",
    ],
)
def test_на_боевом_бета_не_пускает_покупать_и_продавать(сайт, path):
    assert открыть(сайт, path, env=БОЕВОЙ)["status"] == 404


@pytest.mark.parametrize(
    "path",
    [
        "/market/api/catalog",
        "/market/api/categories",
        "/market/api/suggest?q=крем",
        "/market/api/banners?place=slider",
    ],
)
def test_на_боевом_json_бета_только_на_чтение(сайт, path):
    д = открыть(сайт, path, headers={"Accept": "application/json"}, env=БОЕВОЙ)

    assert д["status"] == 200


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/market/api/me/seller"),
        ("GET", "/uz/market/api/cart"),
        ("GET", "/market/api/favorites"),
        ("GET", "/market/api/orders"),
        ("GET", "/market/api/pickup-points"),
        ("POST", "/market/api/cart/add"),
        ("POST", "/market/api/checkout"),
        # Адрес из списка чтения, но не на чтение — в бете тоже 404
        ("POST", "/market/api/catalog"),
    ],
)
def test_на_боевом_json_маркетплейса_закрыт(сайт, method, path):
    д = открыть(сайт, path, headers={"Accept": "application/json"}, env=БОЕВОЙ, method=method)

    assert д["status"] == 404


@pytest.mark.parametrize(
    ("окружение", "бета"),
    [
        ("production", True),
        (" Production ", True),
        ("staging", False),
        ("local", False),
        ("testing", False),
        ("prod", False),
        ("", False),
    ],
)
def test_бета_только_на_боевом(monkeypatch, окружение, бета):
    from savdex.web.shared import market_preview

    monkeypatch.setenv("APP_ENV", окружение)

    assert market_preview() is бета


@pytest.mark.parametrize(
    ("окружение", "открыт"),
    [
        ("local", True),
        ("testing", True),
        ("staging", True),
        (" Staging ", True),
        ("production", False),
        ("prod", False),
        ("Production", False),
        ("", False),
    ],
)
def test_маркетплейс_открыт_только_явно(monkeypatch, окружение, открыт):
    from savdex import demo
    from savdex.web.shared import market_open

    monkeypatch.setenv("APP_ENV", окружение)

    assert market_open() is открыт
    assert (demo.refused() is None) is открыт


def test_пункт_в_шапке_есть_везде_кроме_боевого(сайт):
    assert страница(открыть(сайт, "/about")["body"])["props"]["market"] is True

    боевой = открыть(сайт, "/about", env={"APP_ENV": "production", "DJANGO_ALLOWED_HOSTS": "*"})

    assert страница(боевой["body"])["props"]["market"] is False
    # Полоса «Демо-версия» — там же, где маркетплейс открыт не на боевом
    assert страница(открыть(сайт, "/market")["body"])["props"]["marketDemo"] is True
    assert страница(боевой["body"])["props"]["marketDemo"] is False
    # На боевом вместо пункта — «Маркетплейс beta» (бета, только просмотр)
    assert страница(боевой["body"])["props"]["marketPreview"] is True
    assert страница(открыть(сайт, "/about")["body"])["props"]["marketPreview"] is False


def test_заказ_получает_номер_заглавными(сайт):
    д = открыть(сайт, "/market/orders/ab23cd45ef")

    assert страница(д["body"])["props"]["number"] == "AB23CD45EF"


@pytest.mark.parametrize(
    ("path", "title"),
    [
        ("/market/cart", ">Корзина · SavdEx Market"),
        ("/uz/market/cart", ">Savat · SavdEx Market"),
        ("/uz/market/sell", ">Sotuvchi bo‘lish · SavdEx Market"),
        # Языки маркетплейса — русский и узбекский: на прочих — по-русски
        ("/en/market/orders", ">Мои заказы · SavdEx Market"),
    ],
)
def test_заголовок_страницы_на_русском_или_узбекском(сайт, path, title):
    assert title in открыть(сайт, path)["body"]


@pytest.mark.parametrize(
    ("path", "component", "tab"),
    [
        ("/market/warehouse", "market/Warehouse", "supplies"),
        ("/market/warehouse?tab=picking", "market/Warehouse", "picking"),
        ("/market/warehouse?tab=nope", "market/Warehouse", "supplies"),
        ("/uz/market/point", "market/Point", "issue"),
        ("/market/point?tab=cash", "market/Point", "cash"),
        ("/market/seller?tab=removals", "market/Seller", "removals"),
    ],
)
def test_экраны_склада_и_пункта_знают_свои_вкладки(сайт, path, component, tab):
    д = открыть(сайт, path)

    assert д["status"] == 200
    assert страница(д["body"])["component"] == component
    assert страница(д["body"])["props"]["tab"] == tab
    # Тестовый сайт идёт с APP_ENV=local — образец до адресов разрешён
    assert страница(д["body"])["props"]["samples"] is True
    assert "noindex" in д["body"]


@pytest.mark.parametrize(
    ("env", "allowed"),
    [
        ("local", True),
        ("testing", True),
        (" Staging ", True),
        ("production", False),
        ("", False),
        ("prod", False),
    ],
)
def test_образец_экранов_сотрудников_не_на_боевом(monkeypatch, env, allowed):
    # Образец выдачи по коду на боевом — риск отдать настоящий заказ
    from savdex.web import market

    monkeypatch.setenv("APP_ENV", env)

    assert market.staff_samples() is allowed
