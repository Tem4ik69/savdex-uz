"""
Адреса экранов склада и пункта выдачи — /market/api/warehouse/… и
/market/api/point/… (экраны Максуда: /market/warehouse, /market/point;
контракт — resources/js/market/staff/contract.ts и docs/marketplace.md,
«Экраны склада и пункта — контракт»). Действия — те же, что в админке
(savdex/market/warehouse_admin.py), через savdex/market/warehouse.py.

Права — в каждом запросе (docs/marketplace.md, «Права»):

1. Роль — право действовать: склад — ``market_stock.moderate``, пункт —
   ``market_pickup.moderate``. Строка «кто где работает» без роли доступа
   не даёт. Нет входа — 401, нет роли или места — 403 с текстом.
2. Своё место: склад или пункт — из ``warehouse.places_of``;
   администратор заказов (``market_orders.moderate``) — любое, выбирает
   его параметром ``?warehouse=код`` / ``?point=код``.
3. Каждый номер в адресе и каждый номер в теле ищется с условием «моё
   место»: чужое — тот же 404, что и несуществующее.
4. Ответ — только перечисленные поля: без имени и телефона покупателя и
   без кода выдачи; сумма — только «к оплате при получении».

Чего пока нет — нужна схема (Нозим): «собран» (picking/<номер>/done),
заявки на списание (writeoffs), вывоз продавцу (removals), учёт брака
(брак в возврате, ``defect`` в остатках). Эти адреса отвечают 404 — экран
на тестовом показывает образец.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Any

from django.db import connection
from django.http import HttpRequest, HttpResponse, JsonResponse

from savdex import audit
from savdex.access import Admin
from savdex.bridge import load_admin
from savdex.market import orders, warehouse
from savdex.market.common import one, rows, som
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
_BATCH_TEXT = {
    "draft": "Собирается",
    "sent": "В пути",
    "delivered": "Принята",
    "received": "Принята складом",
    "cancelled": "Отменена",
}

#: Часовой пояс пункта — «день» для наличных и сроков
_TASHKENT = timedelta(hours=5)


def _json(data: Any, status: int = 200) -> JsonResponse:  # noqa: ANN401
    response = JsonResponse(
        data, status=status, safe=False, json_dumps_params={"ensure_ascii": False}
    )

    for name, value in _HEADERS.items():
        response[name] = value

    return response


def _say(text: str, status: int) -> JsonResponse:
    return _json({"message": text}, status)


def _when(value: Any) -> str | None:  # noqa: ANN401
    return orders._when(value)


def _options(value: Any) -> str:  # noqa: ANN401
    options = value if isinstance(value, dict) else {}

    return ", ".join(str(v) for k, v in options.items() if not str(k).startswith("_"))


# ── Кто спрашивает ──────────────────────────────────────────────────


class _Staff:
    """Сотрудник и его место (склад или пункт) для одного запроса."""

    def __init__(self, admin: Admin, place: dict[str, Any]) -> None:
        self.admin = admin
        self.place = place

    @property
    def id(self) -> int:
        return int(self.place["id"])


def _context(request: HttpRequest) -> Context:
    """Контекст: чтение — без CSRF, запись — с токеном (RefusedError ловит @form)."""
    return action(request, auth=False, throttle=60, throttle_prefix="market-staff")


def _who(
    request: HttpRequest, ability: str, kind: str
) -> tuple[_Staff | None, Context | None, HttpResponse | None]:
    """
    Сотрудник с правом ``ability`` и его место ``kind`` (warehouse | point)
    — или готовый отказ: 401 без входа, 403 без роли или места.
    """
    ctx = _context(request)
    user = ctx.user

    if user is None:
        return None, ctx, _json({"message": "Войдите", "login": ctx.url("/login")}, 401)

    admin = load_admin(connection, int(user["id"]))

    if admin is None or not admin.can(ability):
        return None, ctx, _say("Нет доступа: нужна роль сотрудника склада или пункта.", 403)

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
        return None, ctx, _say("Нет доступа: вы не привязаны к складу или пункту.", 403)

    return _Staff(admin, found[0]), ctx, None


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
    ability: str, kind: str
) -> Callable[[Callable[..., HttpResponse]], Callable[..., HttpResponse]]:
    """Чтение: GET, сотрудник и его место — первым аргументом."""

    def decorate(view: Callable[..., HttpResponse]) -> Callable[..., HttpResponse]:
        @form("GET")
        def wrapped(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
            staff, _, refused = _who(request, ability, kind)

            if refused is not None:
                return refused

            assert staff is not None

            return view(request, staff, *args, **kwargs)

        wrapped.__name__ = view.__name__
        wrapped.__doc__ = view.__doc__

        return wrapped

    return decorate


def _post(
    ability: str, kind: str
) -> Callable[[Callable[..., HttpResponse]], Callable[..., HttpResponse]]:
    """Запись: POST с токеном CSRF; отказ склада — 409 с текстом."""

    def decorate(view: Callable[..., HttpResponse]) -> Callable[..., HttpResponse]:
        @form()
        def wrapped(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
            staff, _, refused = _who(request, ability, kind)

            if refused is not None:
                return refused

            assert staff is not None

            try:
                return view(request, staff, input_of(request), *args, **kwargs)
            except warehouse.WarehouseError as error:
                return _say(str(error), 409)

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
    counts = one(
        "select "
        "(select count(*) from market_supplies where warehouse_id = %s and status = 'submitted') "
        " as supplies, "
        "(select count(*) from market_orders where status = any(%s)) as picking, "
        "(select count(*) from market_shipments where warehouse_id = %s and direction = 'to_point' "
        " and status = 'assembling') as shipments, "
        "(select count(*) from market_shipments where warehouse_id = %s "
        " and direction = 'to_warehouse' and status = 'in_transit') as returns",
        [staff.id, list(_PICKING), staff.id, staff.id],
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


def _supplies(warehouse_id: int, where: str, params: list[Any]) -> list[dict[str, Any]]:
    found = rows(
        "select s.id, s.number, s.status, s.note, s.expected_at, s.submitted_at, s.received_at, "
        "s.reject_reason, c.name as seller from market_supplies s "
        "join market_sellers ms on ms.id = s.seller_id join companies c on c.id = ms.company_id "
        f"where s.warehouse_id = %s and {where} order by s.submitted_at desc nulls last, s.id desc "
        "limit 200",
        [warehouse_id, *params],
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
            "status": {
                "code": r["status"],
                "text": warehouse.SUPPLY_STATUSES.get(r["status"], r["status"]),
            },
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

    return _json({"supplies": _supplies(staff.id, "s.status = %s", [status])})


def _supply_answer(staff: _Staff, supply_id: int, message: str) -> HttpResponse:
    return _json(
        {"message": message, "supply": next(iter(_supplies(staff.id, "s.id = %s", [supply_id])))}
    )


@_post(STOCK_ABILITY, "warehouse")
def warehouse_supply_receive(
    request: HttpRequest, staff: _Staff, data: Mapping[str, Any], number: str
) -> HttpResponse:
    """POST warehouse/supplies/<номер>/receive {items: [{itemId, accepted, defect}]} — по факту."""
    supply = _supply(staff, number)

    if supply is None:
        return _say("Поставка не найдена.", 404)

    raw = data.get("items")
    counts: dict[int, tuple[int, int]] = {}

    if not isinstance(raw, list):
        raw = []

    for item in raw:
        if not isinstance(item, Mapping):
            continue

        item_id = warehouse._count(item.get("itemId"))
        accepted = warehouse._count(item.get("accepted"))
        defect = warehouse._count(item.get("defect") if item.get("defect") is not None else 0)

        if item_id is None or accepted is None or defect is None or item_id in counts:
            return _json(
                {
                    "message": "Укажите принятое и брак целыми числами по каждой строке.",
                    "errors": {"items": ["Укажите принятое и брак по каждой строке."]},
                },
                422,
            )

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

    return _supply_answer(staff, int(supply["id"]), f"Поставка {supply['number']} принята.")


@_post(STOCK_ABILITY, "warehouse")
def warehouse_supply_reject(
    request: HttpRequest, staff: _Staff, data: Mapping[str, Any], number: str
) -> HttpResponse:
    """POST warehouse/supplies/<номер>/reject {reason} — отказ с причиной (её видит продавец)."""
    supply = _supply(staff, number)

    if supply is None:
        return _say("Поставка не найдена.", 404)

    reason = str(data.get("reason") or "").strip()

    if len(reason) < warehouse.MIN_REJECT_REASON:
        text = f"Напишите причину — не короче {warehouse.MIN_REJECT_REASON} знаков."

        return _json({"message": text, "errors": {"reason": [text]}}, 422)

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

    return _supply_answer(staff, int(supply["id"]), f"Поставка {supply['number']}: отказ.")


# ── Склад: остатки ──────────────────────────────────────────────────


@_get(STOCK_ABILITY, "warehouse")
def warehouse_stock(request: HttpRequest, staff: _Staff) -> HttpResponse:
    """
    GET warehouse/stock?q= — остатки своего склада: на полке, в резерве.
    Брак в остаток не идёт и отдельно пока не учитывается (нужна схема) —
    ``defect`` всегда 0; ячеек в схеме нет — ``cell`` пусто.
    """
    query = str(request.GET.get("q") or "").strip()[:100]
    found = rows(
        "select s.variant_id, s.quantity, v.options, v.sku, v.reserved, p.title, "
        "c.name as seller from market_warehouse_stock s "
        "join market_product_variants v on v.id = s.variant_id "
        "join market_products p on p.id = s.product_id "
        "join market_sellers ms on ms.id = p.seller_id join companies c on c.id = ms.company_id "
        "where s.warehouse_id = %s and (s.quantity > 0 or v.reserved > 0) "
        "and (%s = '' or p.title ilike %s or v.sku ilike %s or c.name ilike %s) "
        "order by p.title, v.sort, v.id limit 500",
        [staff.id, query, f"%{query}%", f"%{query}%", f"%{query}%"],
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
                    "defect": 0,
                    "seller": {"name": r["seller"]},
                }
                for r in found
            ]
        }
    )


# ── Склад: сборка ───────────────────────────────────────────────────

#: Заказы к сборке: оплачены картой, «при получении» и уже собираются
_PICKING = (orders.PAID, orders.CASH_ON_PICKUP, orders.ASSEMBLING)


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


def _picking(where: str, params: list[Any]) -> list[dict[str, Any]]:
    found = rows(
        "select o.id, o.number, o.status, o.created_at, p.code, p.name "
        "from market_orders o join market_pickup_points p on p.id = o.pickup_point_id "
        f"where {where} order by p.sort, p.id, o.created_at, o.id limit 500",
        params,
    )
    lines = _order_lines([int(r["id"]) for r in found]) if found else {}

    return [
        {
            "number": r["number"],
            "status": {
                # Контракт экрана: «оплачен» — и картой, и «при получении»
                "code": "assembling" if r["status"] == orders.ASSEMBLING else "paid",
                "text": orders.STATUSES.get(r["status"], r["status"]),
            },
            "pickupPoint": {"code": r["code"], "name": r["name"]},
            "items": lines.get(int(r["id"]), []),
            "createdAt": _when(r["created_at"]),
        }
        for r in found
    ]


@_get(STOCK_ABILITY, "warehouse")
def warehouse_picking(request: HttpRequest, staff: _Staff) -> HttpResponse:
    """GET warehouse/picking — заказы к сборке, по пунктам выдачи (склад пока один)."""
    return _json({"orders": _picking("o.status = any(%s)", [list(_PICKING)])})


@_post(STOCK_ABILITY, "warehouse")
def warehouse_picking_start(
    request: HttpRequest, staff: _Staff, data: Mapping[str, Any], number: str
) -> HttpResponse:
    """POST warehouse/picking/<номер>/start — «собирается»."""
    order = one(
        "select id, number, status from market_orders where number = %s and status = any(%s)",
        [_number(number), list(_PICKING)],
    )

    if order is None:
        return _say("Заказ не найден.", 404)

    if order["status"] == orders.ASSEMBLING:
        return _say("Заказ уже собирается.", 409)

    if not orders.advance(int(order["id"]), str(order["status"]), actor_user_id=staff.admin.id):
        return _say("Статус заказа уже изменился — обновите список.", 409)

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

    return _json(
        {
            "message": f"Заказ {order['number']} — собирается.",
            "order": next(iter(_picking("o.id = %s", [int(order["id"])]))),
        }
    )


# ── Склад: партии в пункты ──────────────────────────────────────────


def _batches(where: str, params: list[Any], *, returns: bool = False) -> list[dict[str, Any]]:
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
            "select so.shipment_id, o.id, o.number, o.status, o.cancel_reason "
            "from market_shipment_orders so join market_orders o on o.id = so.order_id "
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
            "status": {"code": code, "text": _BATCH_TEXT.get(code, code)},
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
                    "reason": o["cancel_reason"] or "",
                    "items": lines.get(int(o["id"]), []),
                }
                for o in members
            ]
        else:
            batch["deliveredAt"] = _when(r["delivered_at"])
            batch["orders"] = [
                {
                    "number": o["number"],
                    # Мест в схеме нет — экран пишет «—»
                    "places": None,
                    # Партию приняли, а заказ остался «в пути» — пункт отметил проблему
                    "problem": "проблема при приёмке"
                    if r["status"] == "delivered" and o["status"] == orders.IN_TRANSIT
                    else None,
                }
                for o in members
            ]

        result.append(batch)

    return result


@_get(STOCK_ABILITY, "warehouse")
def warehouse_shipments_ready(request: HttpRequest, staff: _Staff) -> HttpResponse:
    """GET warehouse/shipments/ready — сколько заказов этого склада ждёт отгрузки, по пунктам."""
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
        text = "Выберите пункт выдачи."

        return _json({"message": text, "errors": {"pickupPoint": [text]}}, 422)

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
            "message": f"Партия {number} в {point['name']}: заказов {count}.",
            "shipment": next(iter(_batches("s.id = %s", [shipment_id]))),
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
        return _say("Партия не найдена.", 404)

    count = warehouse.shipment_ship(int(shipment["id"]), actor_user_id=staff.admin.id)
    _record(
        request, staff, "market_stock", "shipped", "Shipment", int(shipment["id"]), number, "send"
    )

    return _json(
        {
            "message": f"Партия {shipment['number']} уехала: заказов {count}.",
            "shipment": next(iter(_batches("s.id = %s", [int(shipment["id"])]))),
        }
    )


# ── Склад: возвраты из пунктов ──────────────────────────────────────


@_get(STOCK_ABILITY, "warehouse")
def warehouse_returns(request: HttpRequest, staff: _Staff) -> HttpResponse:
    """GET warehouse/returns — возвратные партии из пунктов: в пути и принятые."""
    return _json(
        {
            "returns": _batches(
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
    defect}]} — возврат принят: товар и так в остатке (он наш). Брак при
    возврате учитывать пока нечем (нужна схема) — ``defect`` больше нуля —
    422; заказ не из этой партии — 422.
    """
    shipment = _own_shipment(staff, number, "to_warehouse", "warehouse")

    if shipment is None:
        return _say("Партия не найдена.", 404)

    inside = {str(o["number"]) for o in warehouse.shipment_orders(int(shipment["id"]))}
    raw = data.get("items")

    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, Mapping):
            continue

        if _number(item.get("order")) not in inside:
            text = "Заказ не из этой партии."

            return _json({"message": text, "errors": {"items": [text]}}, 422)

        if (warehouse._count(item.get("defect")) or 0) > 0:
            text = (
                "Брак при возврате пока не учитывается: примите годным и спишите через "
                "администратора."
            )

            return _json({"message": text, "errors": {"items": [text]}}, 422)

    count = warehouse.shipment_deliver(int(shipment["id"]), actor_user_id=staff.admin.id)
    _record(
        request,
        staff,
        "market_stock",
        "delivered",
        "Shipment",
        int(shipment["id"]),
        str(shipment["number"]),
    )

    return _json(
        {
            "message": f"Возврат {shipment['number']} принят: заказов {count}.",
            "batch": next(iter(_batches("s.id = %s", [int(shipment["id"])], returns=True))),
        }
    )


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
    принята: заказы «можно забрать», кроме проблемных (остаются «в пути» с
    пометкой — решает администратор).
    """
    shipment = _own_shipment(staff, number, "to_point", "point")

    if shipment is None:
        return _say("Партия не найдена.", 404)

    ids = {str(o["number"]): int(o["id"]) for o in warehouse.shipment_orders(int(shipment["id"]))}
    problems: dict[int, str] = {}
    raw = data.get("problems")

    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, Mapping):
            continue

        order_id = ids.get(_number(item.get("order")))

        if order_id is None:
            text = "Заказ не из этой партии."

            return _json({"message": text, "errors": {"problems": [text]}}, 422)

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

    return _json(
        {
            "message": f"Партия {shipment['number']} принята: заказов {count}"
            + (f", с проблемой — {len(problems)}." if problems else "."),
            "batch": next(iter(_batches("s.id = %s", [int(shipment["id"])]))),
        }
    )


def _point_order(staff: _Staff, number: str) -> dict[str, Any] | None:
    """Заказ своего пункта по номеру с наклейки — чужой и несуществующий одинаково None."""
    return one(
        "select id, number, status, payment_method, total, ready_at, issued_at, "
        "pickup_code_attempts, pickup_code_locked_until from market_orders "
        "where number = %s and pickup_point_id = %s",
        [_number(number), staff.id],
    )


def _point_view(order: Mapping[str, Any]) -> dict[str, Any]:
    """Заказ для пункта: без имени, телефона и кода; сумма — только «при получении»."""
    locked = warehouse.code_locked(order)
    ready = order["status"] == orders.READY
    until = warehouse.pickup_until(order)

    return {
        "number": order["number"],
        "status": {
            "code": order["status"],
            "text": orders.STATUSES.get(str(order["status"]), str(order["status"])),
        },
        "places": None,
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
        return _say("Заказ не найден в вашем пункте.", 404)

    return _json({"order": _point_view(order)})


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
        return _say("Заказ не найден в вашем пункте.", 404)

    try:
        result = warehouse.issue(
            int(order["id"]),
            str(data.get("code") or ""),
            actor_user_id=staff.admin.id,
            ip=audit.client_ip(request),
        )
    except orders.WriteOffError:
        return _say("Заказ не выдан: на складе нет товара под этот заказ — напишите складу.", 409)

    if result == "changed":
        return _say("Заказ уже не ждёт выдачи — обновите страницу.", 409)

    fresh = _point_order(staff, number)
    assert fresh is not None
    view = _point_view(fresh)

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

    messages = {
        "issued": f"Заказ {order['number']} выдан.",
        "wrong": "Код неверный — проверьте с покупателем.",
        "locked": f"Слишком много неверных кодов: пауза {warehouse.CODE_LOCK_MINUTES} минут.",
        "staff_limit": "Слишком много неверных кодов за час — подождите и проверьте номер заказа.",
    }

    return _json(
        {
            "result": result,
            "attemptsLeft": view["attemptsLeft"],
            "lockedUntil": view["lockedUntil"],
            "message": messages[result],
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
        return _say("Заказ не найден в вашем пункте.", 404)

    reason = str(data.get("reason") or "").strip()[:300]

    if len(reason) < warehouse.MIN_REASON:
        text = "Напишите причину отказа."

        return _json({"message": text, "errors": {"reason": [text]}}, 422)

    after = warehouse.refuse(int(order["id"]), actor_user_id=staff.admin.id, reason=reason)

    if after is None:
        return _say("Заказ уже не ждёт выдачи — обновите страницу.", 409)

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
            "message": f"Заказ {order['number']}: отказ при получении.",
            "order": _point_view(fresh),
        }
    )


@_get(PICKUP_ABILITY, "point")
def point_unclaimed(request: HttpRequest, staff: _Staff) -> HttpResponse:
    """
    GET point/unclaimed — не забрали в срок и отказы: ещё в пункте (не
    приняты складом обратно). ``returnBatch`` — номер возвратной партии,
    если уже собрана.
    """
    found = rows(
        "select o.number, o.ready_at, o.cancel_reason, "
        "(select s.number from market_shipment_orders so join market_shipments s "
        " on s.id = so.shipment_id where so.order_id = o.id and so.direction = 'to_warehouse') "
        " as batch, "
        "(select s.status from market_shipment_orders so join market_shipments s "
        " on s.id = so.shipment_id where so.order_id = o.id and so.direction = 'to_warehouse') "
        " as batch_status "
        "from market_orders o where o.pickup_point_id = %s and o.status = any(%s) "
        "and o.ready_at is not null and o.issued_at is null order by o.ready_at, o.id limit 500",
        [staff.id, list(_CLOSED)],
    )

    return _json(
        {
            "orders": [
                {
                    "number": r["number"],
                    "places": None,
                    "reason": {"code": "refused", "text": "Отказ при получении"}
                    if str(r["cancel_reason"] or "").startswith("отказ при получении")
                    else {"code": "expired", "text": "Не забрали в срок"},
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
        text = "Выберите заказы для возврата."

        return _json({"message": text, "errors": {"orders": [text]}}, 422)

    found = rows(
        "select o.id, o.number, sh.warehouse_id from market_orders o "
        "join market_shipment_orders so on so.order_id = o.id and so.direction = 'to_point' "
        "join market_shipments sh on sh.id = so.shipment_id and sh.status = 'delivered' "
        "where o.number = any(%s) and o.pickup_point_id = %s",
        [numbers, staff.id],
    )

    if len(found) != len(set(numbers)):
        return _say("Заказ не найден в вашем пункте.", 404)

    stores = {int(r["warehouse_id"]) for r in found}

    if len(stores) != 1:
        text = "Заказы пришли с разных складов — соберите отдельные партии."

        return _json({"message": text, "errors": {"orders": [text]}}, 422)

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
            "message": f"Возвратная партия {number} на склад: заказов {count}.",
            "batch": next(iter(_batches("s.id = %s", [shipment_id], returns=True))),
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
