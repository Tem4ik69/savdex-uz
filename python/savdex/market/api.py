"""
Адреса /market/api/… — JSON для страниц маркетплейса (ветка maksud).

Витрина — GET без входа: категории, каталог, подсказки, товар, продавец.
Корзина, избранное, заказы, «Стать продавцом» и «Мои товары» — только со входом:
гость получает 401 и адрес входа (``login``), а адрес страницы, с которой
он пришёл, запоминается — после входа он вернётся к товару (ТЗ, раздел 4).

Запись — POST с токеном CSRF, как у всех форм сайта (заголовок
X-XSRF-TOKEN из куки — так его шлют Inertia и axios), с ограничением
частоты. Ошибка проверки — 422 {message, errors: {поле: [текст]}}, как у
остальных JSON-ответов сайта.

Языковой префикс работает как у страниц: /uz/market/api/… — названия
категорий и тексты по-узбекски.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import wraps
from typing import Any

from django.db import transaction
from django.http import HttpRequest, HttpResponse, JsonResponse

from savdex.audit import client_ip
from savdex.market import banners as market_banners
from savdex.market import cart, cash, catalog, oneid, orders, products, sellers, warehouse
from savdex.market.common import one, t
from savdex.web import session, throttle
from savdex.web.actions import form
from savdex.web.cabinet import _authenticate, company_of
from savdex.web.forms import action, input_of
from savdex.web.request import context
from savdex.web.shared import Context

#: Ответы API в поиск не попадают
_HEADERS = {"X-Robots-Tag": "noindex, nofollow", "Cache-Control": "private, no-store"}


def _json(data: Any, status: int = 200) -> JsonResponse:  # noqa: ANN401
    response = JsonResponse(
        data, status=status, safe=False, json_dumps_params={"ensure_ascii": False}
    )

    for name, value in _HEADERS.items():
        response[name] = value

    return response


def _message(ctx: Context, key: str, status: int, **replace: object) -> JsonResponse:
    return _json({"message": t(key, ctx.locale, **replace)}, status)


def _errors(ctx: Context, errors: products.Errors) -> JsonResponse:
    texts = {name: [t(key, ctx.locale) for key in keys] for name, keys in errors.fields.items()}
    first = next((m for messages in texts.values() for m in messages), "")

    return _json({"message": first, "errors": texts}, 422)


def _reader(request: HttpRequest) -> Context | HttpResponse:
    """Контекст чтения: без перехода на запомненный язык — это не страница."""
    return context(request, redirect=False)


def _guest(ctx: Context) -> JsonResponse:
    """401 со входом: страница, с которой пришёл, запоминается (url.intended)."""
    _authenticate(ctx)

    return _json({"message": t("login", ctx.locale), "login": ctx.url("/login")}, 401)


def _get(view: Callable[..., HttpResponse]) -> Callable[..., HttpResponse]:
    """Только GET (и HEAD)."""

    @wraps(view)
    def wrapped(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if request.method not in ("GET", "HEAD"):
            return _json({"message": "Method not allowed"}, 405)

        return view(request, *args, **kwargs)

    return wrapped


def _limited(ctx: Context, name: str, per_minute: int) -> JsonResponse | None:
    """
    Ограничение частоты витрины: счётчик на посетителя (номер или IP) и
    адрес — поиск и каталог дорогие, без предела их можно заваливать.
    """
    from savdex import laravel_cache

    if not laravel_cache.is_file_store():
        return None

    import time

    key = f"market-{name}|{throttle.signature(ctx)}"
    # Гость считается по адресу, а у мобильных операторов один адрес — на
    # многих абонентов (CGNAT): гостю предел втрое выше, чем вошедшему
    limit = per_minute if ctx.visitor.user_id is not None else per_minute * 3

    if throttle.too_many(key, limit):
        response = _json({"message": "Too many requests"}, 429)
        until = laravel_cache._to_int(laravel_cache.get(f"{key}:timer") or 0)
        response["Retry-After"] = str(max(1, until - int(time.time())))

        return response

    throttle.hit(key)

    return None


def _visitor_net(request: HttpRequest) -> str | None:
    """
    Гость для счётчика просмотров: IPv4 — адрес, IPv6 — сеть /64. У одного
    абонента IPv6 — целая /64, и по адресу каждый запрос был бы «новым
    гостем»: накрутка и бесконечные пометки в кэше.
    """
    import ipaddress

    raw = client_ip(request)

    if not raw:
        return None

    try:
        address = ipaddress.ip_address(raw)
    except ValueError:
        return raw

    if address.version == 6:
        return str(ipaddress.ip_network(f"{address}/64", strict=False))

    return str(address)


def _id(value: Any) -> int | None:  # noqa: ANN401
    try:
        number = int(str(value))
    except (TypeError, ValueError):
        return None

    return number if 0 < number < 2**62 else None


# ── Витрина ─────────────────────────────────────────────────────────


@_get
def categories(request: HttpRequest) -> HttpResponse:
    ctx = _reader(request)

    if isinstance(ctx, HttpResponse):
        return ctx

    return _json({"categories": catalog.category_tree(ctx.locale)})


@_get
def category_attributes(request: HttpRequest, slug: str) -> HttpResponse:
    """
    Характеристики категории для формы товара: {category, leaf, attributes:
    [{key, name, kind, unit, required, filter, options}]}. Без входа — это
    справочник витрины. Нет такой включённой категории — 404.
    """
    ctx = _reader(request)

    if isinstance(ctx, HttpResponse):
        return ctx

    category = catalog.category_by_slug(slug)

    if category is None:
        return _message(ctx, "category_not_found", 404)

    return _json(catalog.form_attributes(category, ctx.locale))


@_get
def listing(request: HttpRequest) -> HttpResponse:
    ctx = _reader(request)

    if isinstance(ctx, HttpResponse):
        return ctx

    if (refused := _limited(ctx, "listing", 120)) is not None:
        return refused

    user = ctx.user
    query = catalog.Query.parse(request.GET)

    return _json(catalog.search(query, ctx.locale, user["id"] if user else None))


@_get
def suggest(request: HttpRequest) -> HttpResponse:
    ctx = _reader(request)

    if isinstance(ctx, HttpResponse):
        return ctx

    if (refused := _limited(ctx, "suggest", 120)) is not None:
        return refused

    return _json(catalog.suggest(str(request.GET.get("q", ""))[:100], ctx.locale))


@_get
def product(request: HttpRequest, slug: str) -> HttpResponse:
    ctx = _reader(request)

    if isinstance(ctx, HttpResponse):
        return ctx

    if (refused := _limited(ctx, "product", 120)) is not None:
        return refused

    user = ctx.user
    found = catalog.product(slug, ctx.locale, user["id"] if user else None)

    if found is None:
        return _message(ctx, "not_found", 404)

    # HEAD — не просмотр: так ходят проверки ссылок и роботы
    if request.method == "GET":
        catalog.seen(found["id"], f"user:{user['id']}" if user else _visitor_net(request))

    return _json({"product": found})


@_get
def seller_page(request: HttpRequest, slug: str) -> HttpResponse:
    ctx = _reader(request)

    if isinstance(ctx, HttpResponse):
        return ctx

    if (refused := _limited(ctx, "seller_page", 120)) is not None:
        return refused

    user = ctx.user
    found = catalog.seller(
        slug, catalog.Query.parse(request.GET), ctx.locale, user["id"] if user else None
    )

    if found is None:
        return _message(ctx, "seller.not_found", 404)

    return _json(found)


@_get
def banners(request: HttpRequest) -> HttpResponse:
    """?place=slider|strip|catalog — живые баннеры места (savdex/market/banners.py)."""
    ctx = _reader(request)

    if isinstance(ctx, HttpResponse):
        return ctx

    place = str(request.GET.get("place", "slider"))

    if place not in market_banners.PLACES:
        return _json({"banners": []})

    return _json({"banners": market_banners.live(ctx, place)})


# ── Корзина и избранное ─────────────────────────────────────────────


@_get
def cart_view(request: HttpRequest) -> HttpResponse:
    ctx = _reader(request)

    if isinstance(ctx, HttpResponse):
        return ctx

    user = ctx.user

    if user is None:
        return _guest(ctx)

    return _json(cart.summary(user["id"]))


def _quantity(value: Any, default: int) -> int | None:  # noqa: ANN401
    if value is None or value == "":
        return default

    try:
        return int(str(value))
    except ValueError:
        return None


@form()
def cart_add(request: HttpRequest) -> HttpResponse:
    """POST {variantId, quantity = 1}: положить в корзину."""
    ctx = action(request, auth=False, throttle=60, throttle_prefix="market-cart")
    user = ctx.user

    if user is None:
        return _guest(ctx)

    data = input_of(request)
    variant_id = _id(data.get("variantId"))
    quantity = _quantity(data.get("quantity"), 1)

    if variant_id is None or quantity is None:
        return _message(ctx, "not_found", 404)

    ok, key, extra = cart.add(user["id"], variant_id, quantity)

    if not ok:
        return _message(ctx, key, 404 if key == "not_found" else 422, **extra)

    return _json({"message": t(key, ctx.locale), "cart": cart.summary(user["id"])})


@form()
def cart_set(request: HttpRequest, variant_id: str) -> HttpResponse:
    """POST {quantity}: сколько штук; 0 — убрать."""
    ctx = action(request, auth=False, throttle=120, throttle_prefix="market-cart")
    user = ctx.user

    if user is None:
        return _guest(ctx)

    quantity = _quantity(input_of(request).get("quantity"), 0)

    if quantity is None or quantity < 0:
        return _message(ctx, "cart.quantity", 422, max=cart.MAX_QUANTITY)

    ok, key, extra = cart.set_quantity(user["id"], int(variant_id), quantity)

    if not ok:
        return _message(ctx, key, 404 if key == "not_found" else 422, **extra)

    return _json({"message": t(key, ctx.locale), "cart": cart.summary(user["id"])})


@form()
def favorite(request: HttpRequest, product_id: str) -> HttpResponse:
    """POST: в избранное и обратно."""
    ctx = action(request, auth=False, throttle=60, throttle_prefix="market-favorite")
    user = ctx.user

    if user is None:
        return _guest(ctx)

    state = cart.toggle_favorite(user["id"], int(product_id))

    if state is None:
        return _message(ctx, "not_found", 404)

    return _json({"favorite": state})


@_get
def favorites(request: HttpRequest) -> HttpResponse:
    ctx = _reader(request)

    if isinstance(ctx, HttpResponse):
        return ctx

    user = ctx.user

    if user is None:
        return _guest(ctx)

    return _json({"ids": cart.favorite_ids(user["id"])})


# ── Заказ (savdex/market/orders.py) ─────────────────────────────────


def _order_refused(ctx: Context, refused: orders.OrderRefused, user_id: int) -> JsonResponse:
    """Отказ оформления или отмены: 422 — с полем, 409 — со свежей корзиной."""
    message = t(refused.key, ctx.locale, **refused.replace)
    body: dict[str, Any] = {"message": message}

    if refused.field:
        body["errors"] = {refused.field: [message]}

    if refused.fresh_cart:
        body["cart"] = cart.summary(user_id)

    return _json(body, refused.status)


@_get
def pickup_points(request: HttpRequest) -> HttpResponse:
    """Пункты выдачи для оформления (пока Ташкент)."""
    ctx = _reader(request)

    if isinstance(ctx, HttpResponse):
        return ctx

    return _json({"pickupPoints": orders.pickup_points()})


@form()
def checkout(request: HttpRequest) -> HttpResponse:
    """
    POST {pickupPoint, paymentMethod: card | cash, expectedTotal}: оформить
    заказ из корзины. Сумма не совпала с серверной или товар кончился —
    409 и свежая корзина (``cart``).
    """
    ctx = action(request, auth=False, throttle=10, throttle_prefix="market-checkout")
    user = ctx.user

    if user is None:
        return _guest(ctx)

    user_id = int(user["id"])

    try:
        number = orders.checkout(user_id, input_of(request))
    except orders.OrderRefused as refused:
        return _order_refused(ctx, refused, user_id)

    return _json(
        {
            "message": t("order.created", ctx.locale),
            "order": orders.detail(user_id, number, ctx.locale),
        },
        201,
    )


@_get
def my_orders(request: HttpRequest) -> HttpResponse:
    """Заказы покупателя — только свои."""
    ctx = _reader(request)

    if isinstance(ctx, HttpResponse):
        return ctx

    user = ctx.user

    if user is None:
        return _guest(ctx)

    return _json({"orders": orders.mine(int(user["id"]), ctx.locale)})


@_get
def order(request: HttpRequest, number: str) -> HttpResponse:
    """Заказ по номеру — только свой; чужой и несуществующий — одинаково 404."""
    ctx = _reader(request)

    if isinstance(ctx, HttpResponse):
        return ctx

    user = ctx.user

    if user is None:
        return _guest(ctx)

    found = orders.detail(int(user["id"]), number, ctx.locale)

    if found is None:
        return _message(ctx, "order.not_found", 404)

    return _json({"order": found})


@form()
def order_cancel(request: HttpRequest, number: str) -> HttpResponse:
    """POST {reason?}: отменить свой заказ — только до отгрузки со склада."""
    ctx = action(request, auth=False, throttle=10, throttle_prefix="market-order")
    user = ctx.user

    if user is None:
        return _guest(ctx)

    user_id = int(user["id"])
    reason = str(input_of(request).get("reason") or "").strip()[:500] or None

    try:
        status = orders.cancel(user_id, number, reason)
    except orders.OrderRefused as refused:
        return _order_refused(ctx, refused, user_id)

    return _json(
        {
            "message": t(f"order.{status}", ctx.locale),
            "order": orders.detail(user_id, number, ctx.locale),
        }
    )


@form()
def order_pay(request: HttpRequest, number: str) -> HttpResponse:
    """
    POST {provider: uzum | payme | click}: открыть счёт у провайдера (или
    вернуть уже открытый) — ответ {provider, redirect: адрес страницы
    оплаты}. Только свой заказ (чужой — 404), только картой и только
    ждущий оплаты (savdex/market/payments/base.py, open_invoice).
    """
    from savdex.market import domain
    from savdex.market.payments import base as payments

    ctx = action(request, auth=False, throttle=10, throttle_prefix="market-pay")
    user = ctx.user

    if user is None:
        return _guest(ctx)

    user_id = int(user["id"])
    provider = str(input_of(request).get("provider") or "").strip().lower()
    clean = orders.normalize_number(number)
    back = payments.return_url(
        clean,
        domain.market_url(f"/orders/{clean}") or ctx.url(f"/market/orders/{clean}"),
    )

    try:
        _, url = payments.open_invoice(user_id, clean, provider, locale=ctx.locale, back=back)
    except orders.OrderRefused as refused:
        return _order_refused(ctx, refused, user_id)

    return _json({"provider": provider, "redirect": url})


# ── «Стать продавцом» ───────────────────────────────────────────────


@_get
def seller_state(request: HttpRequest) -> HttpResponse:
    """Кабинет: статус заявки продавца и чего не хватает для неё."""
    ctx = _reader(request)

    if isinstance(ctx, HttpResponse):
        return ctx

    user = ctx.user

    if user is None:
        return _guest(ctx)

    return _json(sellers.state(user, company_of(ctx)))


@form()
def seller_apply(request: HttpRequest) -> HttpResponse:
    """POST {offer: true, note?}: заявка «Стать продавцом»."""
    ctx = action(
        request, auth=False, throttle=5, throttle_minutes=60, throttle_prefix="market-seller"
    )
    user = ctx.user

    if user is None:
        return _guest(ctx)

    data = input_of(request)

    if data.get("offer") not in (True, 1, "1", "true", "on", "yes"):
        return _json(
            {
                "message": t("seller.need_offer", ctx.locale),
                "errors": {"offer": [t("seller.need_offer", ctx.locale)]},
            },
            422,
        )

    note = str(data.get("note") or "").strip()[:1000] or None
    company = company_of(ctx)
    ok, key = sellers.apply(user, company, note)

    if not ok:
        return _message(ctx, key, 422)

    return _json({"message": t(key, ctx.locale), "seller": sellers.state(user, company)})


@form()
def oneid_start(request: HttpRequest) -> HttpResponse:
    """
    POST {offer: true}: подтверждение продавца через OneID — ответ
    {redirect: адрес OneID}; state — в сессии (savdex/market/oneid.py).
    """
    ctx = action(
        request, auth=False, throttle=10, throttle_minutes=60, throttle_prefix="market-oneid"
    )
    user = ctx.user

    if user is None:
        return _guest(ctx)

    cfg = oneid.config()
    started = session.start(request)

    if cfg is None or started is None:
        return _message(ctx, "oneid.off", 409)

    if input_of(request).get("offer") not in (True, 1, "1", "true", "on", "yes"):
        return _json(
            {
                "message": t("seller.need_offer", ctx.locale),
                "errors": {"offer": [t("seller.need_offer", ctx.locale)]},
            },
            422,
        )

    company = company_of(ctx)
    need = sellers.checks(user, company)

    for key in ("company", "owner", "tin"):
        if not need[key]:
            return _message(ctx, f"seller.need_{key}", 422)

    assert company is not None
    seller = sellers.of_company(company["id"])

    if seller is not None and seller["status"] == "blocked":
        return _message(ctx, "seller.blocked", 422)

    state = oneid.issue_state(started[0], int(user["id"]), int(company["id"]))

    return _json({"redirect": oneid.authorize_url(cfg, state)})


# ── «Мои товары» (кабинет продавца) ─────────────────────────────────


def _seller_ctx(ctx: Context) -> tuple[dict[str, Any] | None, HttpResponse | None]:
    """Подтверждённый продавец — или готовый отказ (гостю 401, не продавцу 403)."""
    user = ctx.user

    if user is None:
        return None, _guest(ctx)

    seller = sellers.approved_of_user(user)

    if seller is None:
        return None, _message(ctx, "seller.required", 403)

    return seller, None


@_get
def my_products(request: HttpRequest) -> HttpResponse:
    ctx = _reader(request)

    if isinstance(ctx, HttpResponse):
        return ctx

    seller, refused = _seller_ctx(ctx)

    if refused is not None:
        return refused

    assert seller is not None

    return _json({"products": products.mine(seller), "needsReview": products.needs_review(seller)})


@_get
def my_seller_orders(request: HttpRequest) -> HttpResponse:
    """
    Заказы продавца — только его части; о покупателе — имя и номер заказа,
    без телефона и почты (ТЗ, раздел 10).
    """
    ctx = _reader(request)

    if isinstance(ctx, HttpResponse):
        return ctx

    seller, refused = _seller_ctx(ctx)

    if refused is not None:
        return refused

    assert seller is not None

    return _json({"orders": orders.seller_orders(int(seller["id"]), ctx.locale)})


# ── Поставки продавца на склад (savdex/market/warehouse.py) ─────────


@_get
def my_warehouses(request: HttpRequest) -> HttpResponse:
    """Склады, куда продавец может везти поставку."""
    ctx = _reader(request)

    if isinstance(ctx, HttpResponse):
        return ctx

    _, refused = _seller_ctx(ctx)

    if refused is not None:
        return refused

    return _json({"warehouses": warehouse.warehouses()})


@_get
def my_supplies(request: HttpRequest) -> HttpResponse:
    """Поставки продавца — только свои."""
    ctx = _reader(request)

    if isinstance(ctx, HttpResponse):
        return ctx

    seller, refused = _seller_ctx(ctx)

    if refused is not None:
        return refused

    assert seller is not None

    return _json({"supplies": warehouse.supplies_of(seller, ctx.locale)})


@form()
def my_supply_create(request: HttpRequest) -> HttpResponse:
    """
    POST {warehouse, expectedAt?, note?, items: [{variantId, quantity}],
    submit?}: заявка на поставку (черновик; submit: true — сразу на склад).
    """
    ctx = action(request, auth=False, throttle=20, throttle_prefix="market-supply")
    seller, refused = _seller_ctx(ctx)

    if refused is not None:
        return refused

    assert seller is not None and ctx.user is not None
    data = input_of(request)

    try:
        with transaction.atomic():
            number = warehouse.supply_create(seller, int(ctx.user["id"]), data)

            if data.get("submit") is True:
                warehouse.supply_submit(seller, number)
    except orders.OrderRefused as refusal:
        return _order_refused(ctx, refusal, int(ctx.user["id"]))

    return _json(
        {
            "message": t("supply.created", ctx.locale),
            "supply": warehouse.supply_detail(seller, number, ctx.locale),
        },
        201,
    )


def my_supply(request: HttpRequest, number: str) -> HttpResponse:
    """GET — поставка; POST — правка до приёмки."""
    if request.method == "POST":
        return _my_supply_update(request, number)

    return _my_supply_view(request, number)


@form()
def _my_supply_update(request: HttpRequest, number: str) -> HttpResponse:
    """
    POST {expectedAt?, note?, items: [{variantId, quantity}]}: изменить
    поставку до приёмки — количество и новые строки; убрать строку нельзя.
    """
    ctx = action(request, auth=False, throttle=20, throttle_prefix="market-supply")
    seller, refused = _seller_ctx(ctx)

    if refused is not None:
        return refused

    assert seller is not None and ctx.user is not None

    try:
        warehouse.supply_update(seller, number, input_of(request))
    except orders.OrderRefused as refusal:
        return _order_refused(ctx, refusal, int(ctx.user["id"]))

    return _json(
        {
            "message": t("supply.updated", ctx.locale),
            "supply": warehouse.supply_detail(seller, number, ctx.locale),
        }
    )


@_get
def _my_supply_view(request: HttpRequest, number: str) -> HttpResponse:
    """Поставка по номеру — только своя; чужая и несуществующая — 404."""
    ctx = _reader(request)

    if isinstance(ctx, HttpResponse):
        return ctx

    seller, refused = _seller_ctx(ctx)

    if refused is not None:
        return refused

    assert seller is not None
    found = warehouse.supply_detail(seller, number, ctx.locale)

    if found is None:
        return _message(ctx, "supply.not_found", 404)

    return _json({"supply": found})


def _supply_step(request: HttpRequest, number: str, step: str) -> HttpResponse:
    ctx = action(request, auth=False, throttle=20, throttle_prefix="market-supply")
    seller, refused = _seller_ctx(ctx)

    if refused is not None:
        return refused

    assert seller is not None and ctx.user is not None

    try:
        (warehouse.supply_submit if step == "submit" else warehouse.supply_cancel)(seller, number)
    except orders.OrderRefused as refusal:
        return _order_refused(ctx, refusal, int(ctx.user["id"]))

    return _json(
        {
            "message": t(
                "supply.submitted" if step == "submit" else "supply.cancelled", ctx.locale
            ),
            "supply": warehouse.supply_detail(seller, number, ctx.locale),
        }
    )


@form()
def my_supply_submit(request: HttpRequest, number: str) -> HttpResponse:
    """POST: отправить черновик поставки на склад."""
    return _supply_step(request, number, "submit")


@form()
def my_supply_cancel(request: HttpRequest, number: str) -> HttpResponse:
    """POST: отменить поставку — до приёмки."""
    return _supply_step(request, number, "cancel")


# ── Касса продавца: баланс и реквизиты ─────────────────────────────


@_get
def my_balance(request: HttpRequest) -> HttpResponse:
    """
    Баланс продавца — только свой: начислено, держится (не выдан или срок
    на возврат не прошёл), доступно к выплате, в работе, выплачено и
    последние выплаты (savdex/market/cash.py).
    """
    ctx = _reader(request)

    if isinstance(ctx, HttpResponse):
        return ctx

    seller, refused = _seller_ctx(ctx)

    if refused is not None:
        return refused

    assert seller is not None

    return _json({"balance": cash.seller_balance(int(seller["id"]), ctx.locale)})


def _owner_seller(ctx: Context) -> tuple[dict[str, Any] | None, HttpResponse | None]:
    """Продавец, от имени которого действует владелец компании: реквизиты — только ему."""
    seller, refused = _seller_ctx(ctx)

    if refused is not None:
        return None, refused

    assert ctx.user is not None

    if ctx.user.get("company_role") != "owner":
        return None, _message(ctx, "cash.owner_only", 403)

    return seller, None


def my_requisites(request: HttpRequest) -> HttpResponse:
    """GET — реквизиты для выплат, POST — сохранить (только владелец компании)."""
    if request.method == "POST":
        return _my_requisites_save(request)

    return _my_requisites_view(request)


@_get
def _my_requisites_view(request: HttpRequest) -> HttpResponse:
    ctx = _reader(request)

    if isinstance(ctx, HttpResponse):
        return ctx

    seller, refused = _owner_seller(ctx)

    if refused is not None:
        return refused

    assert seller is not None

    return _json({"requisites": cash.requisites_view(int(seller["id"]))})


@form()
def _my_requisites_save(request: HttpRequest) -> HttpResponse:
    """
    POST {bankAccount, bankMfo, bankName, recipientName, recipientTin,
    password}. Пароль от входа — ещё раз (как при входе, guard.check):
    чужая открытая сессия реквизиты не подменит. Каждая смена — строка
    истории и уведомление владельцам; выплата на новые реквизиты — через
    сутки или после отдельной сверки кассой.
    """
    from savdex.web import guard

    ctx = action(
        request, auth=False, throttle=10, throttle_minutes=60, throttle_prefix="market-requisites"
    )
    seller, refused = _owner_seller(ctx)

    if refused is not None:
        return refused

    assert seller is not None and ctx.user is not None
    data = input_of(request)
    _, errors = cash.validate_requisites(data)

    if errors:
        texts = {field: [t(key, ctx.locale)] for field, key in errors.items()}

        return _json({"message": next(iter(texts.values()))[0], "errors": texts}, 422)

    seller_id = int(seller["id"])

    # Пять неверных паролей подряд — смена закрыта на сутки (письмо владельцам)
    if cash.requisites_locked(seller_id):
        return _message(ctx, "cash.locked", 429)

    hashed = (one("select password from users where id = %s", [ctx.user["id"]]) or {}).get(
        "password"
    )

    # Пароля нет (вошёл без него) — подтвердить нечем: пусть задаст пароль.
    # TODO(касса): запасной путь — код на почту (как savdex/web/verification.py)
    if not hashed:
        text = t("cash.password_missing", ctx.locale)

        return _json({"message": text, "errors": {"password": [text]}}, 422)

    if not guard.check(str(data.get("password") or ""), str(hashed)):
        cash.password_failed(seller_id)
        text = t("cash.password", ctx.locale)

        return _json({"message": text, "errors": {"password": [text]}}, 422)

    cash.password_ok(seller_id)
    changed, _ = cash.save_requisites(
        seller_id, int(ctx.user["id"]), data, ip=client_ip(ctx.request)
    )

    if changed:
        cash.notify_requisites_changed(seller_id)

    return _json(
        {
            "message": t("cash.saved", ctx.locale),
            "requisites": cash.requisites_view(int(seller["id"])),
        }
    )


@form()
def my_product_create(request: HttpRequest) -> HttpResponse:
    ctx = action(request, auth=False, throttle=60, throttle_prefix="market-product")
    seller, refused = _seller_ctx(ctx)

    if refused is not None:
        return refused

    assert seller is not None
    product_id, errors = products.save(seller, input_of(request))

    if errors:
        return _errors(ctx, errors)

    assert product_id is not None

    return _json(
        {"message": t("product.saved", ctx.locale), "product": products.detail(seller, product_id)},
        201,
    )


def my_product(request: HttpRequest, product_id: str) -> HttpResponse:
    """GET — товар для формы правки, POST — сохранить правку."""
    if request.method == "POST":
        return _my_product_update(request, product_id)

    return _my_product_detail(request, product_id)


@_get
def _my_product_detail(request: HttpRequest, product_id: str) -> HttpResponse:
    ctx = _reader(request)

    if isinstance(ctx, HttpResponse):
        return ctx

    seller, refused = _seller_ctx(ctx)

    if refused is not None:
        return refused

    assert seller is not None
    found = products.detail(seller, int(product_id))

    if found is None:
        return _message(ctx, "not_found", 404)

    return _json({"product": found})


@form()
def _my_product_update(request: HttpRequest, product_id: str) -> HttpResponse:
    ctx = action(request, auth=False, throttle=60, throttle_prefix="market-product")
    seller, refused = _seller_ctx(ctx)

    if refused is not None:
        return refused

    assert seller is not None
    saved, errors = products.save(seller, input_of(request), int(product_id))

    if errors:
        if "product" in errors.fields:
            key = errors.fields["product"][0]

            return _message(ctx, key, 404 if key == "not_found" else 422)

        return _errors(ctx, errors)

    assert saved is not None

    return _json(
        {"message": t("product.saved", ctx.locale), "product": products.detail(seller, saved)}
    )


@form()
def my_product_submit(request: HttpRequest, product_id: str) -> HttpResponse:
    """POST: «Отправить на продажу» — на модерацию или сразу в продажу."""
    ctx = action(request, auth=False, throttle=30, throttle_prefix="market-product")
    seller, refused = _seller_ctx(ctx)

    if refused is not None:
        return refused

    assert seller is not None
    status, gaps = products.submit(seller, int(product_id))

    if status is None:
        if gaps == ["not_found"]:
            return _message(ctx, "not_found", 404)

        if gaps in (["product.not_draft"], ["product.locked"]):
            return _message(ctx, gaps[0], 422)

        fields = ", ".join(t(f"product.field.{gap}", ctx.locale) for gap in gaps)

        return _json(
            {"message": t("product.missing", ctx.locale, fields=fields), "missing": gaps}, 422
        )

    return _json(
        {
            "message": t(f"product.{'sent' if status == 'pending' else 'published'}", ctx.locale),
            "status": status,
        }
    )


@form()
def my_product_hide(request: HttpRequest, product_id: str) -> HttpResponse:
    ctx = action(request, auth=False, throttle=30, throttle_prefix="market-product")
    seller, refused = _seller_ctx(ctx)

    if refused is not None:
        return refused

    assert seller is not None

    if not products.hide(seller, int(product_id)):
        return _message(ctx, "not_found", 404)

    return _json({"message": t("product.hidden", ctx.locale), "status": "hidden"})


@form()
def my_product_image(request: HttpRequest, product_id: str) -> HttpResponse:
    """
    POST multipart: file — фото (до 10 на товар), variantId — необязательно:
    фото одного варианта (цвета) этого товара; без него — общее.
    """
    ctx = action(request, auth=False, throttle=60, throttle_prefix="market-image")
    seller, refused = _seller_ctx(ctx)

    if refused is not None:
        return refused

    assert seller is not None
    upload = request.FILES.get("file")

    if upload is None:
        return _message(ctx, "product.image_invalid", 422)

    raw = request.POST.get("variantId") or None
    variant_id = _id(raw) if raw is not None else None

    if raw is not None and variant_id is None:
        return _message(ctx, "product.variant_invalid", 422)

    path, key = products.add_image(seller, int(product_id), upload, variant_id)

    if path is None:
        return _message(ctx, key, 404 if key == "not_found" else 422)

    return _json({"product": products.detail(seller, int(product_id))}, 201)


@form()
def my_product_image_delete(request: HttpRequest, product_id: str, image_id: str) -> HttpResponse:
    ctx = action(request, auth=False, throttle=60, throttle_prefix="market-image")
    seller, refused = _seller_ctx(ctx)

    if refused is not None:
        return refused

    assert seller is not None

    if not products.remove_image(seller, int(product_id), int(image_id)):
        return _message(ctx, "not_found", 404)

    return _json({"product": products.detail(seller, int(product_id))})


@form()
def my_product_image_variant(request: HttpRequest, product_id: str, image_id: str) -> HttpResponse:
    """POST {variantId: номер | null}: фото — одного варианта или общее."""
    ctx = action(request, auth=False, throttle=60, throttle_prefix="market-image")
    seller, refused = _seller_ctx(ctx)

    if refused is not None:
        return refused

    assert seller is not None
    raw = input_of(request).get("variantId")
    variant_id = _id(raw) if raw not in (None, "") else None

    if raw not in (None, "") and variant_id is None:
        return _message(ctx, "product.variant_invalid", 422)

    key = products.set_image_variant(seller, int(product_id), int(image_id), variant_id)

    if key:
        return _message(ctx, key, 404 if key == "not_found" else 422)

    return _json({"product": products.detail(seller, int(product_id))})
