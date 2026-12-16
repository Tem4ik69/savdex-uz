"""
Адреса экранов склада и пункта выдачи — /market/api/warehouse/… и
/market/api/point/… (экраны Максуда: /market/warehouse, /market/point;
контракт — resources/js/market/staff/contract.ts и docs/marketplace.md,
«Экраны склада и пункта — контракт»), и «Вывоз» продавца —
/market/api/me/removals…. Действия — те же, что в админке
(savdex/market/warehouse_admin.py), через savdex/market/warehouse.py.

Права — в каждом запросе (docs/marketplace.md, «Права»):

1. Роль — право действовать: склад — ``market_stock.moderate``, пункт —
   ``market_pickup.moderate``. Строка «кто где работает» без роли доступа
   не даёт. Нет входа — 401, нет роли или места — 403 с текстом.
2. Своё место: склад или пункт — из ``warehouse.places_of``;
   администратор заказов (``market_orders.moderate``) — любое, выбирает
   его параметром ``?warehouse=код`` / ``?point=код``.
3. Каждый номер в адресе и каждый номер в теле ищется с условием «моё
   место»: чужое — тот же 404, что и несуществующее. Сборка — только
   заказы своего склада (warehouse.picking_sql).
4. Ответ — только перечисленные поля: без имени и телефона покупателя и
   без кода выдачи; сумма — только «к оплате при получении».

Тексты и статусы — на языке адреса (``/uz/market/api/…`` — по-узбекски):
словарь ``market.staff``, ``market.order.status``, ``market.supply``,
``market.writeoff``, ``market.removal``; отказы склада — по ключу
``WarehouseError.key``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import quote

from django.db import connection
from django.http import HttpRequest, HttpResponse, JsonResponse

from savdex import audit, twofactor
from savdex.access import Admin
from savdex.bridge import load_admin
from savdex.market import orders, sellers, warehouse
from savdex.market.common import one, rows, som, t
from savdex.web.actions import form
from savdex.web.forms import action, input_of
from savdex.web.shared import Context

#: Права на действия склада и пункта (как в админке)
STOCK_ABILITY = "market_stock.moderate"
PICKUP_ABILITY = "market_pickup.moderate"
EVERYTHING_ABILITY = "market_orders.moderate"

#: Ответы — без кэша и без поисковиков
_HEADERS = {"X-Robots-Tag": "noindex, nofollow", "Cache-Control": "private, no-store"}

#: Статусы партий — коды контракта экранов
_BATCH = {"assembling": "draft", "in_transit": "sent", "delivered": "delivered"}

#: Часовой пояс пункта — «день» для наличных и сроков
_TASHKENT = timedelta(hours=5)

#: Короткая сессия сотрудника пункта (решение Нозима 07.12 — до кода в
#: Telegram): 30 минут без действий или 12 часов от первого действия —
#: выход, войти снова. Пункт — на открытом сайте, вход — только паролем,
#: а телефон пункта может остаться без присмотра.
POINT_IDLE_SECONDS = 30 * 60
POINT_SHIFT_SECONDS = 12 * 3600
_SEEN_KEY = "market_point_seen"
_SINCE_KEY = "market_point_since"

#: Код входа сотрудника пункта в Telegram (решение Тимура 7.12): после
#: пароля экран пункта открывается только с кодом из бота SavdEx. В
#: сообщении — только код, без имени и других данных человека.
POINT_CODE_TTL = 5 * 60
POINT_CODE_TRIES = 5
POINT_CODE_RESEND = 60
POINT_CODE_PER_HOUR = 5
_CODE_KEY = "market_point_code"
_CODE_OK_KEY = "market_point_code_ok"


def _json(data: Any, status: int = 200) -> JsonResponse:  # noqa: ANN401
    response = JsonResponse(
        data, status=status, safe=False, json_dumps_params={"ensure_ascii": False}
    )

    for name, value in _HEADERS.items():
        response[name] = value

    return response


def _when(value: Any) -> str | None:  # noqa: ANN401
    return orders._when(value)


def _options(value: Any) -> str:  # noqa: ANN401
    options = value if isinstance(value, dict) else {}

    return ", ".join(str(v) for k, v in options.items() if not str(k).startswith("_"))


# ── Кто спрашивает ──────────────────────────────────────────────────


class _Staff:
    """Сотрудник, его место (склад или пункт) и язык ответа — для одного запроса."""

    def __init__(
        self, admin: Admin, place: dict[str, Any], locale: str, ctx: Context | None = None
    ) -> None:
        self.admin = admin
        self.place = place
        self.locale = locale
        self.ctx = ctx

    @property
    def id(self) -> int:
        return int(self.place["id"])

    def t(self, key: str, **replace: object) -> str:
        return t(key, self.locale, **replace)

    def say(self, key: str, status: int, **replace: object) -> JsonResponse:
        return _json({"message": self.t(f"staff.{key}", **replace)}, status)

    def field(self, name: str, key: str, **replace: object) -> JsonResponse:
        """422 с полем формы."""
        text = self.t(f"staff.{key}", **replace)

        return _json({"message": text, "errors": {name: [text]}}, 422)

    def status(self, group: str, code: str) -> dict[str, str]:
        return {"code": code, "text": self.t(f"{group}.status.{code}")}


def _context(request: HttpRequest) -> Context:
    """Контекст: чтение — без CSRF, запись — с токеном (RefusedError ловит @form)."""
    return action(request, auth=False, throttle=60, throttle_prefix="market-staff")


def _who(
    request: HttpRequest, ability: str, kind: str, *, need_code: bool = True
) -> tuple[_Staff | None, Context | None, HttpResponse | None]:
    """
    Сотрудник с правом ``ability`` и его место ``kind`` (warehouse | point)
    — или готовый отказ: 401 без входа, 403 без роли или места.
    """
    ctx = _context(request)
    user = ctx.user

    if user is None:
        return (
            None,
            ctx,
            _json({"message": t("staff.login", ctx.locale), "login": ctx.url("/login")}, 401),
        )

    admin = load_admin(connection, int(user["id"]))

    if admin is None or not admin.can(ability):
        return None, ctx, _json({"message": t("staff.no_role", ctx.locale)}, 403)

    everything = admin.can(EVERYTHING_ABILITY)
    mine = warehouse.places_of(admin.id, everything=everything)
    code = str(request.GET.get(kind) or "").strip().lower()[:32]

    if kind == "warehouse":
        found = rows(
            "select id, code, name, address from market_warehouses where is_active "
            "and (%s or id = any(%s)) and (%s = '' or code = %s) order by sort, id",
            [everything, sorted(mine.warehouses), code, code],
        )
    else:
        found = rows(
            "select id, code, name, address, hours from market_pickup_points "
            "where (%s or id = any(%s)) and (%s = '' or code = %s) order by sort, id",
            [everything, sorted(mine.points), code, code],
        )

    if not found:
        return None, ctx, _json({"message": t("staff.no_place", ctx.locale)}, 403)

    if kind == "point" and not everything and _point_session_over(ctx):
        return (
            None,
            ctx,
            _json(
                {"message": t("staff.session_over", ctx.locale), "login": ctx.url("/login")}, 401
            ),
        )

    # Второй фактор: на складе — код из приложения-аутентификатора (TOTP,
    # savdex/twofactor.py, проверка 16.12, №1); на пункте — код из Telegram
    # ниже, а администратору заказов, которому код Telegram не нужен, — тоже
    # TOTP. Не вводил — на страницу кода, оттуда обратно на экран
    if (kind == "warehouse" or everything) and not _two_factor_ok(ctx, admin.id):
        prefix = "" if ctx.locale == "ru" else f"/{ctx.locale}"
        screen = f"{prefix}/market/{kind}"

        return (
            None,
            ctx,
            _json(
                {
                    "message": t("staff.two_factor_needed", ctx.locale),
                    "login": f"{twofactor.PAGE}?next={quote(screen, safe='/')}",
                },
                401,
            ),
        )

    # Код из Telegram — сотруднику пункта, кроме самих адресов кода
    if kind == "point" and not everything and need_code and not _point_code_ok(ctx, admin.id):
        return (
            None,
            ctx,
            _json({"message": t("staff.code_needed", ctx.locale), "needCode": True}, 401),
        )

    return _Staff(admin, found[0], ctx.locale, ctx), ctx, None


def _point_store(ctx: Context) -> Any:  # noqa: ANN401
    from savdex.web import session

    started = session.start(ctx.request)

    return started[0] if started is not None else None


def _two_factor_ok(ctx: Context, admin_id: int) -> bool:
    """Код второго фактора в этой сессии уже введён — этим сотрудником."""
    store = _point_store(ctx)

    return store is not None and twofactor.passed(store.data, admin_id)


def _point_code_ok(ctx: Context, admin_id: int) -> bool:
    """Код из Telegram в этой сессии уже введён — этим сотрудником."""
    store = _point_store(ctx)

    return store is not None and warehouse._count(store.get(_CODE_OK_KEY)) == admin_id


def _code_hash(admin_id: int, value: str) -> str:
    import hashlib
    import hmac

    from django.conf import settings

    message = f"market-point-code:{admin_id}:{value}".encode()

    return hmac.new(str(settings.SECRET_KEY).encode(), message, hashlib.sha256).hexdigest()


def _point_session_over(ctx: Context) -> bool:
    """
    Короткая сессия сотрудника пункта: простой дольше POINT_IDLE_SECONDS или
    смена дольше POINT_SHIFT_SECONDS — выход (и «запомнить меня» — тоже),
    True. Иначе — отметка «был сейчас» в сессии, False.
    """
    import time

    from savdex.web import guard, session

    started = session.start(ctx.request)

    if started is None:
        return False

    store = started[0]
    moment = int(time.time())
    seen = warehouse._count(store.get(_SEEN_KEY))
    since = warehouse._count(store.get(_SINCE_KEY))

    if (seen is not None and moment - seen > POINT_IDLE_SECONDS) or (
        since is not None and moment - since > POINT_SHIFT_SECONDS
    ):
        guard.logout(ctx, store)
        store.invalidate()

        return True

    store.put(_SEEN_KEY, moment)

    if since is None:
        store.put(_SINCE_KEY, moment)

    return False


def _record(
    request: HttpRequest,
    staff: _Staff,
    section: str,
    action_name: str,
    model: str,
    pk: int,
    label: str,
    note: str | None = None,
    changes: dict[str, Any] | None = None,
) -> None:
    audit.record(
        connection,
        action=action_name,
        section=section,
        actor=staff.admin,
        subject_type=f"Savdex\\Market\\{model}",
        subject_id=pk,
        subject_label=label,
        changes=changes,
        note=note,
        ip=audit.client_ip(request),
    )


def _get(
    ability: str, kind: str, *, need_code: bool = True
) -> Callable[[Callable[..., HttpResponse]], Callable[..., HttpResponse]]:
    """Чтение: GET, сотрудник и его место — первым аргументом."""

    def decorate(view: Callable[..., HttpResponse]) -> Callable[..., HttpResponse]:
        @form("GET")
        def wrapped(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
            staff, _, refused = _who(request, ability, kind, need_code=need_code)

            if refused is not None:
                return refused

            assert staff is not None

            return view(request, staff, *args, **kwargs)

        wrapped.__name__ = view.__name__
        wrapped.__doc__ = view.__doc__

        return wrapped

    return decorate


def _refusal(staff: _Staff, error: warehouse.WarehouseError) -> JsonResponse:
    """Отказ склада — 409 с текстом на языке экрана (без ключа — русский текст)."""
    if error.key:
        return staff.say(error.key, 409, **error.replace)

    return _json({"message": str(error)}, 409)


def _post(
    ability: str, kind: str, *, need_code: bool = True
) -> Callable[[Callable[..., HttpResponse]], Callable[..., HttpResponse]]:
    """Запись: POST с токеном CSRF; отказ склада — 409 с текстом."""

    def decorate(view: Callable[..., HttpResponse]) -> Callable[..., HttpResponse]:
        @form()
        def wrapped(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
            staff, _, refused = _who(request, ability, kind, need_code=need_code)

            if refused is not None:
                return refused

            assert staff is not None

            try:
                return view(request, staff, input_of(request), *args, **kwargs)
            except warehouse.WarehouseError as error:
                return _refusal(staff, error)

        wrapped.__name__ = view.__name__
        wrapped.__doc__ = view.__doc__

        return wrapped

    return decorate


def _number(value: Any) -> str:  # noqa: ANN401
    return orders.normalize_number(str(value or ""))[:16]


# ── Склад: свой склад ───────────────────────────────────────────────


@_get(STOCK_ABILITY, "warehouse")
def warehouse_me(request: HttpRequest, staff: _Staff) -> HttpResponse:
    """GET warehouse/me — свой склад, сотрудник и сколько ждёт работы."""
    picking, params = warehouse.picking_sql(staff.id)
    counts = one(
        "select "
        "(select count(*) from market_supplies where warehouse_id = %s and status = 'submitted') "
        " as supplies, "
        f"(select count(*) from market_orders o where {picking}) as picking, "
        "(select count(*) from market_shipments where warehouse_id = %s and direction = 'to_point' "
        " and status = 'assembling') as shipments, "
        "(select count(*) from market_shipments where warehouse_id = %s "
        " and direction = 'to_warehouse' and status = 'in_transit') as returns, "
        "(select count(*) from market_removals where warehouse_id = %s and status = 'requested') "
        " as removals, "
        "(select count(*) from market_writeoffs where warehouse_id = %s and status = 'requested') "
        " as writeoffs",
        [staff.id, *params, staff.id, staff.id, staff.id, staff.id],
    )

    return _json(
        {
            "warehouse": {
                "code": staff.place["code"],
                "name": staff.place["name"],
                "address": staff.place["address"],
            },
            "staff": {"name": staff.admin.name},
            "counts": {key: int(value) for key, value in (counts or {}).items()},
        }
    )


# ── Склад: поставки ─────────────────────────────────────────────────

_SUPPLY_STATUSES = ("submitted", "received", "rejected")


def _supplies(staff: _Staff, where: str, params: list[Any]) -> list[dict[str, Any]]:
    found = rows(
        "select s.id, s.number, s.status, s.note, s.expected_at, s.submitted_at, s.received_at, "
        "s.reject_reason, c.name as seller from market_supplies s "
        "join market_sellers ms on ms.id = s.seller_id join companies c on c.id = ms.company_id "
        f"where s.warehouse_id = %s and {where} order by s.submitted_at desc nulls last, s.id desc "
        "limit 200",
        [staff.id, *params],
    )
    items: dict[int, list[dict[str, Any]]] = {}

    if found:
        for r in rows(
            "select i.id, i.supply_id, i.variant_id, i.quantity_declared, i.quantity_accepted, "
            "i.quantity_defect, p.title, v.options from market_supply_items i "
            "join market_products p on p.id = i.product_id "
            "join market_product_variants v on v.id = i.variant_id "
            "where i.supply_id = any(%s) order by i.id",
            [[int(r["id"]) for r in found]],
        ):
            items.setdefault(int(r["supply_id"]), []).append(
                {
                    "itemId": int(r["id"]),
                    "variantId": int(r["variant_id"]),
                    "title": r["title"],
                    "options": _options(r["options"]),
                    "declared": int(r["quantity_declared"]),
                    "accepted": r["quantity_accepted"],
                    "defect": r["quantity_defect"],
                }
            )

    return [
        {
            "number": r["number"],
            "status": staff.status("supply", str(r["status"])),
            "seller": {"name": r["seller"]},
            "expectedAt": r["expected_at"].isoformat() if r["expected_at"] else None,
            "note": r["note"],
            "rejectReason": r["reject_reason"],
            "items": items.get(int(r["id"]), []),
            "submittedAt": _when(r["submitted_at"]),
            "receivedAt": _when(r["received_at"]),
        }
        for r in found
    ]


def _supply(staff: _Staff, number: str) -> dict[str, Any] | None:
    """Поставка своего склада по номеру (черновики складу не видны)."""
    return one(
        "select id, number, status from market_supplies where number = %s "
        "and warehouse_id = %s and status <> 'draft'",
        [_number(number), staff.id],
    )


@_get(STOCK_ABILITY, "warehouse")
def warehouse_supplies(request: HttpRequest, staff: _Staff) -> HttpResponse:
    """GET warehouse/supplies?status=submitted|received|rejected (по умолчанию — ждут приёмки)."""
    status = str(request.GET.get("status") or "submitted")

    if status not in _SUPPLY_STATUSES:
        status = "submitted"

    return _json({"supplies": _supplies(staff, "s.status = %s", [status])})


def _supply_answer(staff: _Staff, supply_id: int, message: str) -> HttpResponse:
    return _json(
        {"message": message, "supply": next(iter(_supplies(staff, "s.id = %s", [supply_id])))}
    )


@_post(STOCK_ABILITY, "warehouse")
def warehouse_supply_receive(
    request: HttpRequest, staff: _Staff, data: Mapping[str, Any], number: str
) -> HttpResponse:
    """
    POST warehouse/supplies/<номер>/receive {items: [{itemId, accepted,
    defect}]} — по факту: годное — в остаток, брак — в остаток брака.
    """
    supply = _supply(staff, number)

    if supply is None:
        return staff.say("supply_not_found", 404)

    raw = data.get("items")
    counts: dict[int, tuple[int, int]] = {}

    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, Mapping):
            continue

        item_id = warehouse._count(item.get("itemId"))
        accepted = warehouse._count(item.get("accepted"))
        defect = warehouse._count(item.get("defect") if item.get("defect") is not None else 0)

        if item_id is None or accepted is None or defect is None or item_id in counts:
            return staff.field("items", "err.lines")

        counts[item_id] = (accepted, defect)

    warehouse.supply_receive(int(supply["id"]), counts, actor_user_id=staff.admin.id)
    _record(
        request,
        staff,
        "market_stock",
        "received",
        "Supply",
        int(supply["id"]),
        str(supply["number"]),
        changes={"after": {str(k): {"accepted": a, "defect": d} for k, (a, d) in counts.items()}},
    )

    return _supply_answer(
        staff, int(supply["id"]), staff.t("staff.done.supply_received", number=supply["number"])
    )


@_post(STOCK_ABILITY, "warehouse")
def warehouse_supply_reject(
    request: HttpRequest, staff: _Staff, data: Mapping[str, Any], number: str
) -> HttpResponse:
    """POST warehouse/supplies/<номер>/reject {reason} — отказ с причиной (её видит продавец)."""
    supply = _supply(staff, number)

    if supply is None:
        return staff.say("supply_not_found", 404)

    reason = str(data.get("reason") or "").strip()

    if len(reason) < warehouse.MIN_REJECT_REASON:
        return staff.field("reason", "err.reject_reason", min=warehouse.MIN_REJECT_REASON)

    warehouse.supply_reject(int(supply["id"]), reason, actor_user_id=staff.admin.id)
    _record(
        request,
        staff,
        "market_stock",
        "rejected",
        "Supply",
        int(supply["id"]),
        str(supply["number"]),
        reason[:500],
    )

    return _supply_answer(
        staff, int(supply["id"]), staff.t("staff.done.supply_rejected", number=supply["number"])
    )


# ── Склад: остатки ──────────────────────────────────────────────────


@_get(STOCK_ABILITY, "warehouse")
def warehouse_stock(request: HttpRequest, staff: _Staff) -> HttpResponse:
    """
    GET warehouse/stock?q= — остатки своего склада: годное на полке, в
    резерве под заказы и брак (отдельный остаток, к продаже не идёт).
    Резерв варианта — общий на все склады (пока склад один, это точно).
    Ячеек в схеме нет — ``cell`` пусто.
    """
    query = str(request.GET.get("q") or "").strip()[:100]
    found = rows(
        "select v.id as variant_id, coalesce(s.quantity, 0) as quantity, "
        "coalesce(d.quantity, 0) as defect, v.options, v.sku, v.reserved, p.title, "
        "c.name as seller from market_product_variants v "
        "join market_products p on p.id = v.product_id "
        "join market_sellers ms on ms.id = p.seller_id join companies c on c.id = ms.company_id "
        "left join market_warehouse_stock s on s.variant_id = v.id and s.warehouse_id = %s "
        "left join market_warehouse_defects d on d.variant_id = v.id and d.warehouse_id = %s "
        "where (coalesce(s.quantity, 0) > 0 or coalesce(d.quantity, 0) > 0 "
        " or (s.variant_id is not null and v.reserved > 0)) "
        "and (%s = '' or p.title ilike %s or v.sku ilike %s or c.name ilike %s) "
        "order by p.title, v.sort, v.id limit 500",
        [staff.id, staff.id, query, f"%{query}%", f"%{query}%", f"%{query}%"],
    )

    return _json(
        {
            "stock": [
                {
                    "variantId": int(r["variant_id"]),
                    "title": r["title"],
                    "options": _options(r["options"]),
                    "sku": r["sku"],
                    "cell": None,
                    "quantity": int(r["quantity"]),
                    "reserved": int(r["reserved"]),
                    "defect": int(r["defect"]),
                    "seller": {"name": r["seller"]},
                }
                for r in found
            ]
        }
    )


# ── Склад: сборка ───────────────────────────────────────────────────


def _order_lines(order_ids: list[int]) -> dict[int, list[dict[str, Any]]]:
    found: dict[int, list[dict[str, Any]]] = {}

    for r in rows(
        "select i.order_id, i.variant_id, i.title, i.options, i.quantity, v.sku "
        "from market_order_items i join market_product_variants v on v.id = i.variant_id "
        "where i.order_id = any(%s) order by i.id",
        [order_ids],
    ):
        found.setdefault(int(r["order_id"]), []).append(
            {
                "variantId": int(r["variant_id"]),
                "title": r["title"],
                "options": _options(r["options"]),
                "sku": r["sku"],
                "cell": None,
                "quantity": int(r["quantity"]),
            }
        )

    return found


def _picking(staff: _Staff, where: str, params: list[Any]) -> list[dict[str, Any]]:
    """Заказы к сборке своего склада (warehouse.picking_sql) плюс условие ``where``."""
    picking, picking_params = warehouse.picking_sql(staff.id)
    found = rows(
        "select o.id, o.number, o.status, o.places, o.created_at, p.code, p.name "
        "from market_orders o join market_pickup_points p on p.id = o.pickup_point_id "
        f"where {picking} and {where} order by p.sort, p.id, o.created_at, o.id limit 500",
        [*picking_params, *params],
    )
    lines = _order_lines([int(r["id"]) for r in found]) if found else {}

    return [
        {
            "number": r["number"],
            "status": {
                # Контракт экрана: «оплачен» — и картой, и «при получении»
                "code": r["status"]
                if r["status"] in (orders.ASSEMBLING, orders.ASSEMBLED)
                else "paid",
                "text": staff.t(f"order.status.{r['status']}"),
            },
            "places": r["places"],
            "pickupPoint": {"code": r["code"], "name": r["name"]},
            "items": lines.get(int(r["id"]), []),
            "createdAt": _when(r["created_at"]),
        }
        for r in found
    ]


@_get(STOCK_ABILITY, "warehouse")
def warehouse_picking(request: HttpRequest, staff: _Staff) -> HttpResponse:
    """GET warehouse/picking — заказы к сборке своего склада, по пунктам выдачи."""
    return _json({"orders": _picking(staff, "true", [])})


def _picking_order(staff: _Staff, number: str) -> dict[str, Any] | None:
    """Заказ к сборке своего склада по номеру — чужой и несуществующий одинаково None."""
    picking, params = warehouse.picking_sql(staff.id)

    return one(
        f"select o.id, o.number, o.status from market_orders o where o.number = %s and {picking}",
        [_number(number), *params],
    )


def _picking_answer(staff: _Staff, order_id: int, message: str) -> HttpResponse:
    found = _picking(staff, "o.id = %s", [order_id])

    return _json({"message": message, "order": found[0] if found else None})


@_post(STOCK_ABILITY, "warehouse")
def warehouse_picking_start(
    request: HttpRequest, staff: _Staff, data: Mapping[str, Any], number: str
) -> HttpResponse:
    """POST warehouse/picking/<номер>/start — «собирается»."""
    order = _picking_order(staff, number)

    if order is None:
        return staff.say("order_not_found", 404)

    if order["status"] in (orders.ASSEMBLING, orders.ASSEMBLED):
        return staff.say("already_assembling", 409)

    if not orders.advance(int(order["id"]), str(order["status"]), actor_user_id=staff.admin.id):
        return staff.say("err.changed", 409)

    _record(
        request,
        staff,
        "market_stock",
        "status_changed",
        "Order",
        int(order["id"]),
        str(order["number"]),
        changes={"before": {"status": order["status"]}, "after": {"status": orders.ASSEMBLING}},
    )

    return _picking_answer(
        staff, int(order["id"]), staff.t("staff.done.picking_started", number=order["number"])
    )


@_post(STOCK_ABILITY, "warehouse")
def warehouse_picking_done(
    request: HttpRequest, staff: _Staff, data: Mapping[str, Any], number: str
) -> HttpResponse:
    """POST warehouse/picking/<номер>/done {places} — «собран», мест — от 1 до 99."""
    order = _picking_order(staff, number)

    if order is None:
        return staff.say("order_not_found", 404)

    places = warehouse._count(data.get("places"))

    if places is None or not 1 <= places <= orders.MAX_PLACES:
        return staff.field("places", "places", max=orders.MAX_PLACES)

    if order["status"] != orders.ASSEMBLING or not orders.assemble(
        int(order["id"]), places, actor_user_id=staff.admin.id
    ):
        return staff.say("err.changed", 409)

    _record(
        request,
        staff,
        "market_stock",
        "status_changed",
        "Order",
        int(order["id"]),
        str(order["number"]),
        f"мест: {places}",
        {"before": {"status": orders.ASSEMBLING}, "after": {"status": orders.ASSEMBLED}},
    )

    return _picking_answer(
        staff,
        int(order["id"]),
        staff.t("staff.done.picking_done", number=order["number"], places=places),
    )


# ── Склад: партии в пункты ──────────────────────────────────────────


def _batches(
    staff: _Staff, where: str, params: list[Any], *, returns: bool = False
) -> list[dict[str, Any]]:
    """Партии (отгрузки) — по контракту экранов: склад → пункт или возврат."""
    found = rows(
        "select s.id, s.number, s.status, s.shipped_at, s.delivered_at, "
        "w.code as w_code, w.name as w_name, p.code as p_code, p.name as p_name, "
        "p.address as p_address from market_shipments s "
        "join market_warehouses w on w.id = s.warehouse_id "
        "join market_pickup_points p on p.id = s.pickup_point_id "
        f"where {where} order by s.created_at desc, s.id desc limit 100",
        params,
    )
    inside: dict[int, list[dict[str, Any]]] = {}

    if found:
        for r in rows(
            "select so.shipment_id, so.problem, o.id, o.number, o.places, o.pickup_outcome, "
            "o.cancel_reason from market_shipment_orders so "
            "join market_orders o on o.id = so.order_id "
            "where so.shipment_id = any(%s) order by o.id",
            [[int(r["id"]) for r in found]],
        ):
            inside.setdefault(int(r["shipment_id"]), []).append(r)

    lines = (
        _order_lines([int(o["id"]) for batch in inside.values() for o in batch])
        if returns and inside
        else {}
    )
    result = []

    for r in found:
        code = (
            ("received" if r["status"] == "delivered" else "sent")
            if returns
            else _BATCH.get(r["status"], r["status"])
        )
        batch: dict[str, Any] = {
            "number": r["number"],
            "status": {"code": code, "text": staff.t(f"staff.batch.{code}")},
            "warehouse": {"code": r["w_code"], "name": r["w_name"]},
            "pickupPoint": {"code": r["p_code"], "name": r["p_name"], "address": r["p_address"]},
            "sentAt": _when(r["shipped_at"]),
        }
        members = inside.get(int(r["id"]), [])

        if returns:
            batch["receivedAt"] = _when(r["delivered_at"])
            batch["orders"] = [
                {
                    "number": o["number"],
                    "reason": staff.t(f"staff.reason.{_reason(o)}"),
                    "items": lines.get(int(o["id"]), []),
                }
                for o in members
            ]
        else:
            batch["deliveredAt"] = _when(r["delivered_at"])
            batch["orders"] = [
                {"number": o["number"], "places": o["places"], "problem": o["problem"]}
                for o in members
            ]

        result.append(batch)

    return result


def _reason(order: Mapping[str, Any]) -> str:
    """Почему заказ возвращается из пункта: отказ, не забрали или отменён администратором."""
    outcome = order.get("pickup_outcome")

    if outcome == "refused":
        return "refused"

    if outcome == "unclaimed":
        return "expired"

    return "cancelled"


@_get(STOCK_ABILITY, "warehouse")
def warehouse_shipments_ready(request: HttpRequest, staff: _Staff) -> HttpResponse:
    """GET warehouse/shipments/ready — сколько собранных заказов этого склада ждёт отгрузки."""
    points = []

    for p in rows("select id, code, name from market_pickup_points order by sort, id"):
        count = len(warehouse._candidates(staff.id, int(p["id"]), "to_point"))

        if count:
            points.append({"code": p["code"], "name": p["name"], "orders": count})

    return _json({"points": points})


@_get(STOCK_ABILITY, "warehouse")
def warehouse_shipments(request: HttpRequest, staff: _Staff) -> HttpResponse:
    """GET warehouse/shipments — партии склад → пункт (кроме отменённых)."""
    return _json(
        {
            "shipments": _batches(
                staff,
                "s.warehouse_id = %s and s.direction = 'to_point' and s.status <> 'cancelled'",
                [staff.id],
            )
        }
    )


@_post(STOCK_ABILITY, "warehouse")
def warehouse_shipment_create(
    request: HttpRequest, staff: _Staff, data: Mapping[str, Any]
) -> HttpResponse:
    """POST warehouse/shipments/create {pickupPoint} — партия из всех собранных заказов пункта."""
    code = str(data.get("pickupPoint") or "").strip().lower()[:32]
    point = (
        one("select id, name from market_pickup_points where code = %s", [code]) if code else None
    )

    if point is None:
        return staff.field("pickupPoint", "point_required")

    shipment_id, number, count = warehouse.shipment_create(
        staff.id, int(point["id"]), "to_point", actor_user_id=staff.admin.id
    )
    _record(
        request,
        staff,
        "market_stock",
        "created",
        "Shipment",
        shipment_id,
        number,
        f"{warehouse.DIRECTIONS['to_point']}, заказов: {count}",
    )

    return _json(
        {
            "message": staff.t(
                "staff.done.shipment_created", number=number, point=point["name"], count=count
            ),
            "shipment": next(iter(_batches(staff, "s.id = %s", [shipment_id]))),
        },
        201,
    )


def _own_shipment(staff: _Staff, number: str, direction: str, side: str) -> dict[str, Any] | None:
    column = "warehouse_id" if side == "warehouse" else "pickup_point_id"

    return one(
        f"select id, number, status from market_shipments where number = %s and {column} = %s "
        "and direction = %s",
        [_number(number), staff.id, direction],
    )


@_post(STOCK_ABILITY, "warehouse")
def warehouse_shipment_send(
    request: HttpRequest, staff: _Staff, data: Mapping[str, Any], number: str
) -> HttpResponse:
    """POST warehouse/shipments/<номер>/send — партия уехала: заказы «в пути»."""
    shipment = _own_shipment(staff, number, "to_point", "warehouse")

    if shipment is None:
        return staff.say("batch_not_found", 404)

    count = warehouse.shipment_ship(int(shipment["id"]), actor_user_id=staff.admin.id)
    _record(
        request, staff, "market_stock", "shipped", "Shipment", int(shipment["id"]), number, "send"
    )

    return _json(
        {
            "message": staff.t("staff.done.shipment_sent", number=shipment["number"], count=count),
            "shipment": next(iter(_batches(staff, "s.id = %s", [int(shipment["id"])]))),
        }
    )


# ── Склад: возвраты из пунктов ──────────────────────────────────────


@_get(STOCK_ABILITY, "warehouse")
def warehouse_returns(request: HttpRequest, staff: _Staff) -> HttpResponse:
    """GET warehouse/returns — возвратные партии из пунктов: в пути и принятые."""
    return _json(
        {
            "returns": _batches(
                staff,
                "s.warehouse_id = %s and s.direction = 'to_warehouse' "
                "and s.status in ('in_transit', 'delivered')",
                [staff.id],
                returns=True,
            )
        }
    )


@_post(STOCK_ABILITY, "warehouse")
def warehouse_return_receive(
    request: HttpRequest, staff: _Staff, data: Mapping[str, Any], number: str
) -> HttpResponse:
    """
    POST warehouse/returns/<номер>/receive {items?: [{order, variantId, good,
    defect}]} — возврат принят: годное и так в остатке (товар наш), брак —
    переводится из годного в брак (``to_defect`` по заказу). Заказ не из
    этой партии или брак больше позиции — 422.
    """
    shipment = _own_shipment(staff, number, "to_warehouse", "warehouse")

    if shipment is None:
        return staff.say("batch_not_found", 404)

    ids = {str(o["number"]): int(o["id"]) for o in warehouse.shipment_orders(int(shipment["id"]))}
    defects: dict[int, dict[int, int]] = {}
    raw = data.get("items")

    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, Mapping):
            continue

        order_id = ids.get(_number(item.get("order")))
        variant_id = warehouse._count(item.get("variantId"))
        defect = warehouse._count(item.get("defect") if item.get("defect") is not None else 0)

        if order_id is None:
            return staff.field("items", "err.not_in_batch")

        if variant_id is None or defect is None or defect < 0:
            return staff.field("items", "err.defect_line")

        if defect:
            defects.setdefault(order_id, {})[variant_id] = defect

    try:
        count = warehouse.shipment_deliver(
            int(shipment["id"]), actor_user_id=staff.admin.id, defects=defects
        )
    except warehouse.WarehouseError as error:
        if error.key == "err.defect_line":
            return staff.field("items", "err.defect_line")

        raise

    _record(
        request,
        staff,
        "market_stock",
        "delivered",
        "Shipment",
        int(shipment["id"]),
        str(shipment["number"]),
        f"брак: {sum(sum(v.values()) for v in defects.values())}" if defects else None,
    )

    return _json(
        {
            "message": staff.t(
                "staff.done.return_received", number=shipment["number"], count=count
            ),
            "batch": next(iter(_batches(staff, "s.id = %s", [int(shipment["id"])], returns=True))),
        }
    )


# ── Склад: заявки на списание ───────────────────────────────────────


def _writeoffs(staff: _Staff, where: str, params: list[Any]) -> list[dict[str, Any]]:
    found = rows(
        "select w.id, w.number, w.status, w.grade, w.quantity, w.reason, w.reject_reason, "
        "w.created_at, w.decided_at, v.id as variant_id, v.options, v.sku, p.title, "
        "u.name as author from market_writeoffs w "
        "join market_product_variants v on v.id = w.variant_id "
        "join market_products p on p.id = w.product_id "
        "left join users u on u.id = w.requested_by "
        f"where w.warehouse_id = %s and {where} order by w.created_at desc, w.id desc limit 200",
        [staff.id, *params],
    )

    return [
        {
            "number": r["number"],
            "status": staff.status("writeoff", str(r["status"])),
            "line": {
                "variantId": int(r["variant_id"]),
                "title": r["title"],
                "options": _options(r["options"]),
                "sku": r["sku"],
                "cell": None,
                "quantity": int(r["quantity"]),
            },
            "kind": r["grade"],
            "reason": r["reason"],
            "rejectReason": r["reject_reason"],
            "author": {"name": r["author"] or "—"},
            "createdAt": _when(r["created_at"]),
            "decidedAt": _when(r["decided_at"]),
        }
        for r in found
    ]


@_get(STOCK_ABILITY, "warehouse")
def warehouse_writeoffs(request: HttpRequest, staff: _Staff) -> HttpResponse:
    """GET warehouse/writeoffs — заявки на списание своего склада (решает администратор)."""
    return _json({"writeoffs": _writeoffs(staff, "true", [])})


@_post(STOCK_ABILITY, "warehouse")
def warehouse_writeoff_create(
    request: HttpRequest, staff: _Staff, data: Mapping[str, Any]
) -> HttpResponse:
    """
    POST warehouse/writeoffs/create {variantId, quantity, reason, kind?:
    good | defect} — заявка на списание; остаток не трогает, пока её не
    подтвердил администратор (не автор).
    """
    variant_id = warehouse._count(data.get("variantId"))
    quantity = warehouse._count(data.get("quantity"))
    grade = str(data.get("kind") or "good")

    if variant_id is None or variant_id <= 0:
        return staff.field("variantId", "err.no_variant")

    if quantity is None:
        return staff.field("quantity", "err.quantity", max=warehouse.MAX_SUPPLY_QUANTITY)

    writeoff_id, number = warehouse.request_writeoff(
        staff.id,
        variant_id,
        grade,
        quantity,
        str(data.get("reason") or ""),
        actor_user_id=staff.admin.id,
    )
    _record(
        request,
        staff,
        "market_stock",
        "created",
        "Writeoff",
        writeoff_id,
        number,
        str(data.get("reason") or "").strip()[:500],
    )

    return _json(
        {
            "message": staff.t("staff.done.writeoff_requested", number=number),
            "writeoff": next(iter(_writeoffs(staff, "w.id = %s", [writeoff_id]))),
        },
        201,
    )


# ── Склад: вывоз продавцам ──────────────────────────────────────────


def _removal(staff: _Staff, number: str) -> dict[str, Any] | None:
    return one(
        "select id, number, status from market_removals where number = %s and warehouse_id = %s",
        [_number(number), staff.id],
    )


@_get(STOCK_ABILITY, "warehouse")
def warehouse_removals(request: HttpRequest, staff: _Staff) -> HttpResponse:
    """GET warehouse/removals — заявки продавцов на вывоз со своего склада."""
    return _json({"removals": warehouse.removals("r.warehouse_id = %s", [staff.id], staff.locale)})


def _removal_step(request: HttpRequest, staff: _Staff, number: str, step: str) -> HttpResponse:
    removal = _removal(staff, number)

    if removal is None:
        return staff.say("removal_not_found", 404)

    if step == "ready":
        warehouse.removal_ready(int(removal["id"]), actor_user_id=staff.admin.id)
    else:
        warehouse.removal_done(int(removal["id"]), actor_user_id=staff.admin.id)

    _record(
        request,
        staff,
        "market_stock",
        "status_changed",
        "Removal",
        int(removal["id"]),
        str(removal["number"]),
        step,
    )

    return _json(
        {
            "message": staff.t(f"staff.done.removal_{step}", number=removal["number"]),
            "removal": next(
                iter(warehouse.removals("r.id = %s", [int(removal["id"])], staff.locale))
            ),
        }
    )


@_post(STOCK_ABILITY, "warehouse")
def warehouse_removal_ready(
    request: HttpRequest, staff: _Staff, data: Mapping[str, Any], number: str
) -> HttpResponse:
    """POST warehouse/removals/<номер>/ready — собран: товар уходит из остатка."""
    return _removal_step(request, staff, number, "ready")


@_post(STOCK_ABILITY, "warehouse")
def warehouse_removal_done(
    request: HttpRequest, staff: _Staff, data: Mapping[str, Any], number: str
) -> HttpResponse:
    """POST warehouse/removals/<номер>/done — отдан продавцу."""
    return _removal_step(request, staff, number, "done")


# ── Пункт выдачи ────────────────────────────────────────────────────

_CLOSED = (orders.CANCELLED, orders.REFUND_PENDING, orders.REFUNDED)


@_get(PICKUP_ABILITY, "point")
def point_me(request: HttpRequest, staff: _Staff) -> HttpResponse:
    """GET point/me — свой пункт, сотрудник и сколько ждёт работы."""
    counts = one(
        "select "
        "(select count(*) from market_shipments where pickup_point_id = %s "
        " and direction = 'to_point' and status = 'in_transit') as batches, "
        "(select count(*) from market_orders where pickup_point_id = %s and status = %s) as issue, "
        "(select count(*) from market_orders o where o.pickup_point_id = %s "
        " and o.status = any(%s) and o.ready_at is not null and o.issued_at is null "
        " and not exists (select from market_shipment_orders so where so.order_id = o.id "
        "  and so.direction = 'to_warehouse')) as unclaimed",
        [staff.id, staff.id, orders.READY, staff.id, list(_CLOSED)],
    )

    return _json(
        {
            "point": {
                "code": staff.place["code"],
                "name": staff.place["name"],
                "address": staff.place["address"],
                "hours": staff.place["hours"],
            },
            "staff": {"name": staff.admin.name},
            "counts": {key: int(value) for key, value in (counts or {}).items()},
        }
    )


@_get(PICKUP_ABILITY, "point")
def point_batches(request: HttpRequest, staff: _Staff) -> HttpResponse:
    """GET point/batches — партии со склада в свой пункт: в пути и принятые."""
    return _json(
        {
            "batches": _batches(
                staff,
                "s.pickup_point_id = %s and s.direction = 'to_point' "
                "and s.status in ('in_transit', 'delivered')",
                [staff.id],
            )
        }
    )


@_post(PICKUP_ABILITY, "point")
def point_batch_accept(
    request: HttpRequest, staff: _Staff, data: Mapping[str, Any], number: str
) -> HttpResponse:
    """
    POST point/batches/<номер>/accept {problems?: [{order, note}]} — партия
    принята: заказы «можно забрать», кроме проблемных (остаются «в пути»,
    текст проблемы — у заказа в партии; решает администратор).
    """
    shipment = _own_shipment(staff, number, "to_point", "point")

    if shipment is None:
        return staff.say("batch_not_found", 404)

    ids = {str(o["number"]): int(o["id"]) for o in warehouse.shipment_orders(int(shipment["id"]))}
    problems: dict[int, str] = {}
    raw = data.get("problems")

    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, Mapping):
            continue

        order_id = ids.get(_number(item.get("order")))

        if order_id is None:
            return staff.field("problems", "err.not_in_batch")

        problems[order_id] = str(item.get("note") or "").strip()[:300]

    count = warehouse.shipment_deliver(
        int(shipment["id"]), actor_user_id=staff.admin.id, problems=problems
    )
    _record(
        request,
        staff,
        "market_pickup",
        "delivered",
        "Shipment",
        int(shipment["id"]),
        str(shipment["number"]),
        f"проблемных: {len(problems)}" if problems else None,
    )
    message = staff.t("staff.done.batch_accepted", number=shipment["number"], count=count)

    if problems:
        message += " " + staff.t("staff.done.batch_problems", count=len(problems))

    return _json(
        {
            "message": message,
            "batch": next(iter(_batches(staff, "s.id = %s", [int(shipment["id"])]))),
        }
    )


def _point_order(staff: _Staff, number: str) -> dict[str, Any] | None:
    """Заказ своего пункта по номеру с наклейки — чужой и несуществующий одинаково None."""
    return one(
        "select id, number, status, payment_method, total, places, ready_at, issued_at, "
        "pickup_code_attempts, pickup_code_locked_until from market_orders "
        "where number = %s and pickup_point_id = %s",
        [_number(number), staff.id],
    )


def _point_view(staff: _Staff, order: Mapping[str, Any]) -> dict[str, Any]:
    """Заказ для пункта: без имени, телефона и кода; сумма — только «при получении»."""
    locked = warehouse.code_locked(order)
    ready = order["status"] == orders.READY
    until = warehouse.pickup_until(order)

    return {
        "number": order["number"],
        "status": staff.status("order", str(order["status"])),
        "places": order["places"],
        "toPay": som(int(order["total"]))
        if order["payment_method"] == "cash"
        and order["status"] in (orders.IN_TRANSIT, orders.READY)
        else None,
        "until": _when(until) if until is not None else None,
        "lockedUntil": _when(order["pickup_code_locked_until"]) if locked else None,
        "attemptsLeft": max(0, warehouse.CODE_ATTEMPTS - int(order["pickup_code_attempts"] or 0)),
        "canIssue": ready and not locked,
        "canRefuse": ready,
    }


@_get(PICKUP_ABILITY, "point")
def point_order(request: HttpRequest, staff: _Staff, number: str) -> HttpResponse:
    """GET point/orders/<номер> — заказ своего пункта перед вводом кода."""
    order = _point_order(staff, number)

    if order is None:
        return staff.say("order_not_found_point", 404)

    return _json({"order": _point_view(staff, order)})


@_post(PICKUP_ABILITY, "point")
def point_order_issue(
    request: HttpRequest, staff: _Staff, data: Mapping[str, Any], number: str
) -> HttpResponse:
    """
    POST point/orders/<номер>/issue {code} → {result: issued | wrong |
    locked | staff_limit, attemptsLeft, lockedUntil, message}; неудача —
    тоже 200 (экран показывает её у поля кода). Заказ уже не ждёт выдачи —
    409.
    """
    order = _point_order(staff, number)

    if order is None:
        return staff.say("order_not_found_point", 404)

    try:
        result = warehouse.issue(
            int(order["id"]),
            str(data.get("code") or ""),
            actor_user_id=staff.admin.id,
            ip=audit.client_ip(request),
        )
    except orders.WriteOffError:
        return staff.say("no_stock", 409)

    if result == "changed":
        return staff.say("err.changed", 409)

    fresh = _point_order(staff, number)
    assert fresh is not None
    view = _point_view(staff, fresh)

    if result == "issued":
        _record(
            request,
            staff,
            "market_pickup",
            "status_changed",
            "Order",
            int(order["id"]),
            str(order["number"]),
            changes={"before": {"status": orders.READY}, "after": {"status": orders.ISSUED}},
        )

    return _json(
        {
            "result": result,
            "attemptsLeft": view["attemptsLeft"],
            "lockedUntil": view["lockedUntil"],
            "message": staff.t(
                f"staff.issue.{result}",
                number=order["number"],
                minutes=warehouse.CODE_LOCK_MINUTES,
            ),
            "order": view,
        }
    )


@_post(PICKUP_ABILITY, "point")
def point_order_refuse(
    request: HttpRequest, staff: _Staff, data: Mapping[str, Any], number: str
) -> HttpResponse:
    """POST point/orders/<номер>/refuse {reason} — отказ при получении, целиком, с причиной."""
    order = _point_order(staff, number)

    if order is None:
        return staff.say("order_not_found_point", 404)

    reason = str(data.get("reason") or "").strip()[:300]

    if len(reason) < warehouse.MIN_REASON:
        return staff.field("reason", "err.reason")

    after = warehouse.refuse(int(order["id"]), actor_user_id=staff.admin.id, reason=reason)

    if after is None:
        return staff.say("err.changed", 409)

    _record(
        request,
        staff,
        "market_pickup",
        "cancelled",
        "Order",
        int(order["id"]),
        str(order["number"]),
        f"отказ при получении: {reason}",
        {"before": {"status": orders.READY}, "after": {"status": after}},
    )
    fresh = _point_order(staff, number)
    assert fresh is not None

    return _json(
        {
            "message": staff.t("staff.done.refused", number=order["number"]),
            "order": _point_view(staff, fresh),
        }
    )


@_get(PICKUP_ABILITY, "point")
def point_unclaimed(request: HttpRequest, staff: _Staff) -> HttpResponse:
    """
    GET point/unclaimed — заказы, которые ждут возврата на склад: не забрали
    в срок (``expired``), отказ при получении (``refused``) и отменённые
    администратором уже в пункте (``cancelled``); пока склад не принял их
    обратно. ``returnBatch`` — номер возвратной партии, если уже собрана.
    """
    found = rows(
        "select o.number, o.ready_at, o.places, o.pickup_outcome, "
        "(select s.number from market_shipment_orders so join market_shipments s "
        " on s.id = so.shipment_id where so.order_id = o.id and so.direction = 'to_warehouse') "
        " as batch, "
        "(select s.status from market_shipment_orders so join market_shipments s "
        " on s.id = so.shipment_id where so.order_id = o.id and so.direction = 'to_warehouse') "
        " as batch_status "
        "from market_orders o where o.pickup_point_id = %s and o.status = any(%s) "
        "and o.ready_at is not null and o.issued_at is null and o.returned_at is null "
        "order by o.ready_at, o.id limit 500",
        [staff.id, list(_CLOSED)],
    )

    return _json(
        {
            "orders": [
                {
                    "number": r["number"],
                    "places": r["places"],
                    "reason": {
                        "code": _reason(r),
                        "text": staff.t(f"staff.reason.{_reason(r)}"),
                    },
                    "readyAt": _when(r["ready_at"]),
                    "returnBatch": r["batch"],
                }
                for r in found
                if r["batch_status"] != "delivered"
            ]
        }
    )


@_post(PICKUP_ABILITY, "point")
def point_returns_create(
    request: HttpRequest, staff: _Staff, data: Mapping[str, Any]
) -> HttpResponse:
    """
    POST point/returns/create {orders: [номер]} — возвратная партия на склад
    из выбранных невостребованных и отказов своего пункта; сразу «уехала»
    (её забирает перевозчик). Склад — тот, откуда заказы пришли.
    """
    raw = data.get("orders")
    numbers = [_number(n) for n in raw if isinstance(n, str | int)] if isinstance(raw, list) else []

    if not numbers or len(numbers) > 500:
        return staff.field("orders", "orders_required")

    found = rows(
        "select o.id, o.number, sh.warehouse_id from market_orders o "
        "join market_shipment_orders so on so.order_id = o.id and so.direction = 'to_point' "
        "join market_shipments sh on sh.id = so.shipment_id and sh.status = 'delivered' "
        "where o.number = any(%s) and o.pickup_point_id = %s",
        [numbers, staff.id],
    )

    if len(found) != len(set(numbers)):
        return staff.say("order_not_found_point", 404)

    stores = {int(r["warehouse_id"]) for r in found}

    if len(stores) != 1:
        return staff.field("orders", "mixed_warehouses")

    shipment_id, number, count = warehouse.shipment_create(
        stores.pop(),
        staff.id,
        "to_warehouse",
        actor_user_id=staff.admin.id,
        only=[int(r["id"]) for r in found],
    )
    warehouse.shipment_ship(shipment_id, actor_user_id=staff.admin.id)
    _record(
        request,
        staff,
        "market_pickup",
        "shipped",
        "Shipment",
        shipment_id,
        number,
        f"{warehouse.DIRECTIONS['to_warehouse']}, заказов: {count}",
    )

    return _json(
        {
            "message": staff.t("staff.done.returns_created", number=number, count=count),
            "batch": next(iter(_batches(staff, "s.id = %s", [shipment_id], returns=True))),
        },
        201,
    )


@_get(PICKUP_ABILITY, "point")
def point_cash(request: HttpRequest, staff: _Staff) -> HttpResponse:
    """GET point/cash?date=ГГГГ-ММ-ДД — наличные за день (по Ташкенту) по своему пункту."""
    try:
        day = date.fromisoformat(str(request.GET.get("date") or "")[:10])
    except ValueError:
        day = (datetime.now(UTC) + _TASHKENT).date()

    start = datetime(day.year, day.month, day.day) - _TASHKENT
    found = rows(
        "select o.number, o.total, o.issued_at, u.name as staff from market_orders o "
        "left join users u on u.id = o.issued_by "
        "where o.pickup_point_id = %s and o.payment_method = 'cash' and o.status = %s "
        "and o.issued_at >= %s and o.issued_at < %s order by o.issued_at, o.id",
        [staff.id, orders.ISSUED, start, start + timedelta(days=1)],
    )
    amounts = [int(r["total"]) for r in found]

    return _json(
        {
            "date": day.isoformat(),
            "orders": [
                {
                    "number": r["number"],
                    "amount": som(int(r["total"])),
                    "issuedAt": _when(r["issued_at"]),
                    "staff": r["staff"] or "—",
                }
                for r in found
            ],
            "total": som(sum(amounts)) or 0,
        }
    )


# ── Продавец: «Вывоз» (me/removals…) ────────────────────────────────


def _seller(request: HttpRequest) -> tuple[dict[str, Any] | None, Context, HttpResponse | None]:
    """Подтверждённый продавец — или отказ (гостю 401, не продавцу 403)."""
    ctx = action(request, auth=False, throttle=20, throttle_prefix="market-removal")

    if ctx.user is None:
        return (
            None,
            ctx,
            _json({"message": t("staff.login", ctx.locale), "login": ctx.url("/login")}, 401),
        )

    seller = sellers.approved_of_user(ctx.user)

    if seller is None:
        return None, ctx, _json({"message": t("seller.required", ctx.locale)}, 403)

    return seller, ctx, None


def _seller_refused(ctx: Context, refused: orders.OrderRefused) -> JsonResponse:
    text = t(refused.key, ctx.locale, **refused.replace)
    body: dict[str, Any] = {"message": text}

    if refused.field:
        body["errors"] = {refused.field: [text]}

    return _json(body, refused.status)


@form("GET")
def my_removals(request: HttpRequest) -> HttpResponse:
    """GET me/removals — свои заявки на вывоз со склада."""
    seller, ctx, refused = _seller(request)

    if refused is not None:
        return refused

    assert seller is not None

    return _json({"removals": warehouse.removals("r.seller_id = %s", [seller["id"]], ctx.locale)})


@form("GET")
def my_removals_available(request: HttpRequest) -> HttpResponse:
    """GET me/removals/available — что можно забрать: годное и брак по складам."""
    seller, _, refused = _seller(request)

    if refused is not None:
        return refused

    assert seller is not None

    return _json({"available": warehouse.removal_available(seller)})


@form()
def my_removal_create(request: HttpRequest) -> HttpResponse:
    """POST me/removals/create {warehouse, note?, items: [{variantId, kind, quantity}]}."""
    seller, ctx, refused = _seller(request)

    if refused is not None:
        return refused

    assert seller is not None and ctx.user is not None

    try:
        number = warehouse.removal_create(seller, int(ctx.user["id"]), input_of(request))
    except orders.OrderRefused as refusal:
        return _seller_refused(ctx, refusal)

    return _json(
        {
            "message": t("removal.created", ctx.locale),
            "removal": next(
                iter(
                    warehouse.removals(
                        "r.number = %s and r.seller_id = %s", [number, seller["id"]], ctx.locale
                    )
                )
            ),
        },
        201,
    )


@form()
def my_removal_cancel(request: HttpRequest, number: str) -> HttpResponse:
    """POST me/removals/<номер>/cancel — отозвать, пока склад не собрал."""
    seller, ctx, refused = _seller(request)

    if refused is not None:
        return refused

    assert seller is not None

    if not warehouse.removals(
        "r.number = %s and r.seller_id = %s", [_number(number), seller["id"]]
    ):
        return _json({"message": t("removal.not_found", ctx.locale)}, 404)

    try:
        warehouse.removal_cancel(seller, number)
    except orders.OrderRefused as refusal:
        return _seller_refused(ctx, refusal)

    return _json(
        {
            "message": t("removal.cancelled", ctx.locale),
            "removal": next(
                iter(
                    warehouse.removals(
                        "r.number = %s and r.seller_id = %s",
                        [_number(number), seller["id"]],
                        ctx.locale,
                    )
                )
            ),
        }
    )


# ── Пункт: код входа из Telegram ────────────────────────────────────


@_post(PICKUP_ABILITY, "point", need_code=False)
def point_code_send(request: HttpRequest, staff: _Staff, data: Mapping[str, Any]) -> HttpResponse:
    """
    Прислать код входа в Telegram, привязанный к аккаунту («Настройки →
    Telegram»). Не чаще раза в минуту и не больше пяти в час; в сообщении —
    только код.
    """
    import secrets
    import time

    from savdex.web import messaging, throttle

    assert staff.ctx is not None
    store = _point_store(staff.ctx)

    if store is None:
        return staff.say("code_unavailable", 503)

    user = one(
        "select telegram_chat_id from users where id = %s and deleted_at is null", [staff.admin.id]
    )
    chat = str((user or {}).get("telegram_chat_id") or "").strip()

    if chat == "":
        return _json(
            {
                "message": staff.t("staff.telegram_not_linked"),
                "settings": staff.ctx.url("/cabinet/settings#telegram"),
            },
            409,
        )

    moment = int(time.time())
    current = store.get(_CODE_KEY)

    if isinstance(current, dict) and moment - int(current.get("sent", 0)) < POINT_CODE_RESEND:
        return staff.say("code_wait", 429)

    hour_key = f"market-point-code:{staff.admin.id}"

    # Попытки за час кончились — новый код всё равно не примут: так и говорим
    wrong = warehouse.point_code_wrong_count(staff.admin.id)

    if wrong >= POINT_CODE_TRIES * POINT_CODE_PER_HOUR or throttle.too_many(
        hour_key, POINT_CODE_PER_HOUR
    ):
        return staff.say("code_too_many", 429)

    value = f"{secrets.randbelow(1_000_000):06d}"

    if not messaging.telegram(chat, staff.t("staff.code_message", code=value)):
        return staff.say("code_unavailable", 503)

    throttle.hit(hour_key, 3600)
    store.put(
        _CODE_KEY,
        {"hash": _code_hash(staff.admin.id, value), "sent": moment},
    )

    return _json({"message": staff.t("staff.code_sent"), "ttl": POINT_CODE_TTL})


@_post(PICKUP_ABILITY, "point", need_code=False)
def point_code_verify(request: HttpRequest, staff: _Staff, data: Mapping[str, Any]) -> HttpResponse:
    """
    Проверить код: пять неверных попыток или пять минут — нужен новый код.
    Попытки считает база на сотрудника (warehouse.point_code_attempt), а не
    сессия; в журнале действий — строка без самого кода.
    """
    import hmac
    import time

    assert staff.ctx is not None
    store = _point_store(staff.ctx)
    current = store.get(_CODE_KEY) if store is not None else None

    # Код ни разу не запрашивали — так и сказать, а не «истёк»
    if store is None or not isinstance(current, dict):
        return staff.field("code", "code_not_requested")

    sent = int(current.get("sent", 0))

    # Истёкший или сгоревший код остаётся в сессии пометкой (без отпечатка):
    # следующая попытка — тоже «истёк, запросите новый», а не «не запрашивали»
    if current.get("spent") or int(time.time()) - sent > POINT_CODE_TTL:
        store.put(_CODE_KEY, {"sent": sent, "spent": True})

        return staff.field("code", "code_expired")

    value = "".join(ch for ch in str(data.get("code") or "") if ch.isdigit())[:6]

    result = warehouse.point_code_attempt(
        staff.admin.id,
        sent,
        hmac.compare_digest(str(current.get("hash", "")), _code_hash(staff.admin.id, value)),
        tries=POINT_CODE_TRIES,
        per_hour=POINT_CODE_TRIES * POINT_CODE_PER_HOUR,
        ip=audit.client_ip(request),
    )

    if result == "over":
        store.put(_CODE_KEY, {"sent": sent, "spent": True})

        return staff.field("code", "code_expired")

    if result == "wrong":
        return staff.field("code", "code_wrong")

    store.forget(_CODE_KEY)
    store.put(_CODE_OK_KEY, staff.admin.id)

    return _json({"message": staff.t("staff.code_ok")})
