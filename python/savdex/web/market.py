"""
Маркетплейс — страницы (ТЗ 18.11, раздел 11.1).

Сервер отдаёт страницу и то, что нужно знать до загрузки данных: адрес
товара или продавца, строку отбора каталога, вкладку кабинета. Сами
данные страница берёт запросами к /market/api/… (savdex/market/api.py,
docs/marketplace.md): каталог, товар, корзина, избранное, заявка
продавца, «Мои товары», поставки на склад, оформление и заказы, касса
продавца.

Пока маркетплейс не запущен, страницы закрыты от поисковиков, а на
боевом (APP_ENV=production) не открываются вовсе.
"""

from __future__ import annotations

import os

from django.http import HttpRequest, HttpResponse

from savdex.web import fallback, inertia
from savdex.web.request import context
from savdex.web.seo import Seo
from savdex.web.shared import Context, market_open, market_preview

#: Строка отбора каталога длиннее не бывает: адрес с фильтрами короче
_SEARCH_LIMIT = 2000

#: Заголовки страниц (<title>): русский и узбекский — языки маркетплейса
#: (решение 23.11); на остальных языках площадки — русский. Товар и
#: продавец свой заголовок ставят сами, когда придут данные
_TITLES: dict[str, tuple[str, str]] = {
    "home": ("SavdEx Market", "SavdEx Market"),
    "catalog": ("Каталог", "Katalog"),
    "cart": ("Корзина", "Savat"),
    "checkout": ("Оформление заказа", "Buyurtmani rasmiylashtirish"),
    "orders": ("Мои заказы", "Buyurtmalarim"),
    "order": ("Заказ", "Buyurtma"),
    "sell": ("Стать продавцом", "Sotuvchi bo‘lish"),
    "seller": ("Кабинет продавца", "Sotuvchi kabineti"),
    "soon": ("Скоро откроется", "Tez orada ochiladi"),
    "warehouse": ("Склад", "Ombor"),
    "point": ("Пункт выдачи", "Topshirish punkti"),
}


def _title(page: str, locale: str) -> str:
    """«Корзина · SavdEx Market»; главная, товар и продавец — просто «SavdEx Market»."""
    ru, uz = _TITLES.get(page, _TITLES["home"])
    name = uz if locale == "uz" else ru

    return name if name == "SavdEx Market" else f"{name} · SavdEx Market"


#: Вкладки кабинета продавца; первая — та, что открывается по умолчанию
_SELLER_TABS = ("products", "stock", "supplies", "removals", "orders", "payouts")

#: Экраны сотрудника склада (планшет) и пункта выдачи (телефон) — ТЗ
#: «2026-11-23 Команда — склад маркетплейса SavdEx», раздел «Экраны»
_WAREHOUSE_TABS = (
    "supplies",
    "receiving",
    "stock",
    "picking",
    "shipments",
    "returns",
    "removals",
    "writeoffs",
)
_POINT_TABS = ("issue", "batches", "unclaimed", "cash")

#: Где экраны склада, пункта и «Вывоз» продавца могут показать образец,
#: пока адреса на сервере нет (resources/js/market/staff/data.ts). Свой
#: список, а не market_open(): маркетплейс откроют и на боевом, а образец
#: там не нужен никогда — сотрудник выдал бы настоящий заказ по коду из
#: образца. Опечатка в APP_ENV образец не включает; без APP_ENV —
#: «local», как во всём проекте (на машинах его ставит образ: production).
STAFF_SAMPLE_ENVS = frozenset({"local", "testing", "staging"})


def staff_samples() -> bool:
    """Разрешён ли на этом сервере образец на экранах сотрудников и продавца."""
    return os.environ.get("APP_ENV", "local").strip().lower() in STAFF_SAMPLE_ENVS


def _seo(ctx: Context, title: str) -> Seo:
    seo = Seo(ctx.root, ctx.path.rstrip("/") or "/", ctx.locale).title(title)
    seo.noindex = True

    return seo


def _page(
    request: HttpRequest,
    component: str,
    page: str,
    props: dict[str, object],
    *,
    preview: bool = False,
) -> HttpResponse:
    # Пока маркетплейс не запущен, на боевом он — бета (market_preview):
    # открыты только страницы просмотра (preview=True) — главная, каталог,
    # товар, продавец. Где покупают, продают или работают — «страница не
    # найдена»
    if not (market_open() or (preview and market_preview())):
        return fallback.page_not_found(request)

    ctx = context(request)

    if isinstance(ctx, HttpResponse):
        return ctx

    return inertia.render(ctx, component, props, _seo(ctx, _title(page, ctx.locale)))


def home(request: HttpRequest) -> HttpResponse:
    return _page(request, "market/Home", "home", {}, preview=True)


def catalog(request: HttpRequest) -> HttpResponse:
    # Отбор (категория, поиск, цена, характеристики, сортировка, страница)
    # страница передаёт серверу как есть — /market/api/catalog сам
    # отбрасывает непонятное, разбирать адрес дважды незачем
    search = request.META.get("QUERY_STRING", "")[:_SEARCH_LIMIT]

    return _page(request, "market/Catalog", "catalog", {"search": search}, preview=True)


def product(request: HttpRequest, slug: str) -> HttpResponse:
    return _page(request, "market/Product", "home", {"slug": slug}, preview=True)


def cart(request: HttpRequest) -> HttpResponse:
    return _page(request, "market/Cart", "cart", {})


def checkout(request: HttpRequest) -> HttpResponse:
    return _page(request, "market/Checkout", "checkout", {})


def orders(request: HttpRequest) -> HttpResponse:
    return _page(request, "market/Orders", "orders", {})


def order(request: HttpRequest, number: str) -> HttpResponse:
    """Один заказ: сюда же возвращает покупателя страница оплаты провайдера."""
    return _page(request, "market/Order", "order", {"number": number.strip().upper()})


def shop(request: HttpRequest, slug: str) -> HttpResponse:
    return _page(request, "market/Shop", "home", {"slug": slug}, preview=True)


def soon(request: HttpRequest) -> HttpResponse:
    """
    «Маркетплейс скоро откроется» — сюда ведёт «Маркетплейс beta» из шапки
    на боевом; ниже — «Посмотреть, как будет выглядеть». Открыта и там, где
    маркетплейс уже работает (тестовый), — чтобы её можно было проверить.
    """
    return _page(request, "market/Soon", "soon", {}, preview=True)


def sell(request: HttpRequest) -> HttpResponse:
    return _page(request, "market/Sell", "sell", {})


def seller(request: HttpRequest) -> HttpResponse:
    tab = request.GET.get("tab", "")

    return _page(
        request,
        "market/Seller",
        "seller",
        {"tab": tab if tab in _SELLER_TABS else _SELLER_TABS[0], "samples": staff_samples()},
    )


def _tab(request: HttpRequest, tabs: tuple[str, ...]) -> str:
    tab = request.GET.get("tab", "")

    return tab if tab in tabs else tabs[0]


def warehouse_screen(request: HttpRequest) -> HttpResponse:
    """
    Экран сотрудника склада (планшет). Сама страница данных не несёт и
    открывается любому: гостя экран отправляет на вход, а роль и свой склад
    сервер проверяет в каждом запросе /market/api/warehouse/… — чужому он
    отвечает 403, и экран говорит, что доступа нет.
    """
    return _page(
        request,
        "market/Warehouse",
        "warehouse",
        {"tab": _tab(request, _WAREHOUSE_TABS), "samples": staff_samples()},
    )


def point_screen(request: HttpRequest) -> HttpResponse:
    """Экран сотрудника пункта выдачи (телефон); права — как у склада, на сервере."""
    return _page(
        request,
        "market/Point",
        "point",
        {"tab": _tab(request, _POINT_TABS), "samples": staff_samples()},
    )
