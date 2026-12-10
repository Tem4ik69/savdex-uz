"""
Заказ маркетплейса, этап 1 (ТЗ, разделы 7 и 8; docs/marketplace-security.md,
разделы 1, 3 и 5).

Оформление: корзина → пункт выдачи (пока только Ташкент) и способ оплаты
(картой на сайте или при получении) → один заказ покупателя с частями по
продавцам: деньги каждого продавца — в своей части.

- **Цена и остаток — только из базы**, в той же транзакции, что создаёт
  заказ. Браузер присылает сумму, которую видел (``expectedTotal``): не
  совпала — 409 и свежая корзина, а не заказ по новой цене. В позицию
  копируются цена, название, выбор, ИКПУ и процент комиссии на момент
  покупки.
- **Резерв** — одним условным обновлением на вариант, по возрастанию
  номера варианта (без взаимных блокировок); не обновилась хоть одна
  строка — откат всего заказа, «товар закончился».
- **Статусы** меняет только ``transition``: ``update … where status =
  ожидаемый``; ноль строк — статус уже сменил кто-то другой. Резерв
  снимается ровно один раз (``reserve_released_at``).
- **Журнал денег** (``market_ledger``) — двойная запись: каждое движение
  — группа строк с суммой ноль (``post``), только дописывается. Оплата
  при получении — начисление сразу при оформлении; картой — ничего, пока
  не пришли деньги (``mark_paid``, этап 2).

Отмена покупателем — только до отгрузки со склада (до ``in_transit``);
оплаченный картой заказ уходит в «ожидает возврата» (``refund_pending``),
сам возврат — этап 2 (``mark_refunded``). Неоплаченный картой заказ старше
N минут (настройка ``market_order_expire_minutes``, по умолчанию 30)
отменяется сам — ``expire`` (manage.py market_expire_orders и расписание);
так же — заказ с оплатой при получении, который за N часов (настройка
``market_cash_order_expire_hours``, по умолчанию 48) не начали собирать.

Резерв не копится: у покупателя не больше ``MAX_OPEN_ORDERS``
незавершённых заказов (ждут оплаты картой или с оплатой при получении,
ещё не собираются), следующее оформление — 409.
"""

from __future__ import annotations

import json
import logging
import secrets
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from django.db import transaction

from savdex.market import notify, products
from savdex.market.cart import MAX_LINES, MAX_QUANTITY
from savdex.market.catalog import VISIBLE
from savdex.market.common import MAX_PRICE_SOM, TIYIN, now, one, rows, som, t, write
from savdex.web.shared import public_url, settings_values

log = logging.getLogger("savdex.market.orders")

# ── Статусы ─────────────────────────────────────────────────────────

CREATED = "created"
PAID = "paid"
CASH_ON_PICKUP = "cash_on_pickup"
ASSEMBLING = "assembling"
#: Собран и упакован, ждёт отгрузки (миграция 2026_12_07_100000): с местами
ASSEMBLED = "assembled"
IN_TRANSIT = "in_transit"
READY = "ready"
ISSUED = "issued"
CANCELLED = "cancelled"
REFUND_PENDING = "refund_pending"
REFUNDED = "refunded"

#: Статусы по-русски — для админки
STATUSES: dict[str, str] = {
    CREATED: "Оформлен, ждёт оплаты",
    PAID: "Оплачен картой",
    CASH_ON_PICKUP: "Оплата при получении",
    ASSEMBLING: "Собирается",
    ASSEMBLED: "Собран, ждёт отгрузки",
    IN_TRANSIT: "В пути в пункт выдачи",
    READY: "Можно забрать",
    ISSUED: "Выдан",
    CANCELLED: "Отменён",
    REFUND_PENDING: "Ждёт возврата денег",
    REFUNDED: "Деньги возвращены",
}

#: Из какого статуса → в какие. Перехода нет в таблице — TransitionError:
#: это ошибка в коде, а не ввод покупателя
TRANSITIONS: dict[str, frozenset[str]] = {
    CREATED: frozenset({PAID, CASH_ON_PICKUP, CANCELLED}),
    PAID: frozenset({ASSEMBLING, REFUND_PENDING}),
    CASH_ON_PICKUP: frozenset({ASSEMBLING, CANCELLED}),
    ASSEMBLING: frozenset({ASSEMBLED, CANCELLED, REFUND_PENDING}),
    ASSEMBLED: frozenset({IN_TRANSIT, CANCELLED, REFUND_PENDING}),
    IN_TRANSIT: frozenset({READY}),
    # Не забрали за N дней — закрывается сам (warehouse.expire_unclaimed):
    # картой — к возврату денег, при получении — отменён
    READY: frozenset({ISSUED, CANCELLED, REFUND_PENDING}),
    ISSUED: frozenset(),
    CANCELLED: frozenset(),
    REFUND_PENDING: frozenset({REFUNDED}),
    REFUNDED: frozenset(),
}

#: Покупатель отменяет сам — только до отгрузки со склада (ТЗ, раздел 7)
CANCELLABLE = frozenset({CREATED, PAID, CASH_ON_PICKUP, ASSEMBLING, ASSEMBLED})

#: Незавершённые заказы покупателя (ждут оплаты картой или с оплатой при
#: получении, ещё не собираются) — держат резерв; их не больше MAX_OPEN_ORDERS
OPEN_STATUSES = (CREATED, CASH_ON_PICKUP)
MAX_OPEN_ORDERS = 5

# Продавцу не показываем неоплаченный картой заказ — ни ждущий оплаты, ни
# отменённый по сроку или покупателем: собирать его было рано
# (seller_orders, условие на paid_at)

#: Способы оплаты: картой на сайте (Uzum, Payme, Click — savdex/market/payments)
#: или при получении
METHODS = ("card", "cash")

#: Кто меняет статус (market_order_events.actor)
ACTORS = ("buyer", "seller", "staff", "system")

# ── Счета журнала денег ─────────────────────────────────────────────

#: Плюс — дебет, минус — кредит; каждая группа записей в сумме ноль.
#: Тот же список держит ограничение market_ledger_account_check
ACCOUNTS: dict[str, str] = {
    # Покупатель должен заплатить при получении (наличные или карта в ПВЗ)
    "buyer_receivable": "Покупатель должен (оплата при получении)",
    # Деньги картой — у Uzum, Payme или Click, ещё не на нашем счёте
    "gateway_clearing": "Деньги у платёжной системы",
    # Наличные, принятые пунктом выдачи (этап кассы)
    "cash_collected": "Принято при получении",
    # Должны продавцу: сумма его части без комиссии (с seller_id)
    "seller_payable": "Должны продавцу",
    # Комиссия площадки
    "commission_revenue": "Комиссия площадки",
    # Должны вернуть покупателю (отмена оплаченного заказа)
    "refund_payable": "К возврату покупателю",
    # Доставка (delivery_total заказа) — выручка площадки
    "delivery_revenue": "Доставка",
    # Выплачено продавцам с нашего счёта (savdex/market/cash.py, mark_paid):
    # минус — деньги ушли в банк по платёжке; сверка — с выпиской банка
    "payout_clearing": "Выплаты продавцам (банк)",
}

# ── Настройки ───────────────────────────────────────────────────────

#: Процент комиссии площадки — настройка в админке; копируется в позицию
COMMISSION_KEY = "market_commission_percent"
COMMISSION_DEFAULT = Decimal(10)

#: Через сколько минут неоплаченный картой заказ отменяется и резерв снимается
EXPIRE_KEY = "market_order_expire_minutes"
EXPIRE_DEFAULT = 30

#: Через сколько часов заказ с оплатой при получении, который не начали
#: собирать, отменяется и резерв снимается
CASH_EXPIRE_KEY = "market_cash_order_expire_hours"
CASH_EXPIRE_DEFAULT = 48

#: Отменённые самим покупателем за столько часов — тоже в лимите открытых
BUYER_CANCEL_WINDOW_HOURS = 24

#: Сумма заказа сверху: строк в корзине × штук в строке × цена штуки
MAX_TOTAL_SOM = MAX_LINES * MAX_QUANTITY * MAX_PRICE_SOM

#: Номер заказа: 10 знаков без похожих (0/O, 1/I) — около 10¹⁵ вариантов
_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
_NUMBER_LENGTH = 10


class TransitionError(ValueError):
    """Смена статуса, которой нет в TRANSITIONS: ошибка в коде."""


class OrderRefused(Exception):  # noqa: N818 — отказ покупателю, а не сбой
    """
    Отказ с текстом для покупателя: ключ словаря (market.<key>), код ответа,
    поле формы (для 422), нужна ли в ответе свежая корзина (409) и что
    подставить в текст (:max).
    """

    def __init__(
        self,
        key: str,
        status: int,
        *,
        field: str | None = None,
        fresh_cart: bool = False,
        replace: Mapping[str, object] | None = None,
    ) -> None:
        super().__init__(key)
        self.key = key
        self.status = status
        self.field = field
        self.fresh_cart = fresh_cart
        self.replace = dict(replace or {})


def commission_percent() -> Decimal:
    """
    Процент комиссии из настроек (ТЗ, раздел 8), по умолчанию 10. Не число,
    меньше нуля или больше ста — по умолчанию: опечатка в настройке не
    раздаст товары даром и не заберёт у продавца всё.
    """
    value = settings_values().get(COMMISSION_KEY)

    if value is None or isinstance(value, bool):
        return COMMISSION_DEFAULT

    try:
        number = Decimal(str(value).strip().replace(",", "."))
    except InvalidOperation:
        return COMMISSION_DEFAULT

    if not number.is_finite() or number < 0 or number > 100:
        return COMMISSION_DEFAULT

    return number.quantize(Decimal("0.01"))


def expire_minutes() -> int:
    """Сколько минут ждём оплаты картой; не число или меньше 5 — по умолчанию."""
    value = settings_values().get(EXPIRE_KEY)

    try:
        number = int(str(value))
    except (TypeError, ValueError):
        return EXPIRE_DEFAULT

    return number if number >= 5 else EXPIRE_DEFAULT


def cash_expire_hours() -> int:
    """
    Сколько часов заказ с оплатой при получении ждёт сборки; не число или
    меньше часа — по умолчанию.
    """
    value = settings_values().get(CASH_EXPIRE_KEY)

    try:
        number = int(str(value))
    except (TypeError, ValueError):
        return CASH_EXPIRE_DEFAULT

    return number if number >= 1 else CASH_EXPIRE_DEFAULT


def total_tiyin(value: Any) -> int | None:  # noqa: ANN401
    """
    Сумма заказа, которую видел покупатель (expectedTotal, сумы) → тийины.
    Не tiyin() из common: тот режет по пределу цены одной штуки, а сумма
    большой корзины его законно превышает. Не число, минус, бесконечность,
    больше MAX_TOTAL_SOM, больше двух знаков после точки — None.
    """
    if value is None or isinstance(value, bool):
        return None

    text = str(value).replace(" ", "").replace(" ", "").replace(",", ".")

    try:
        amount = Decimal(text)
    except InvalidOperation:
        return None

    if not amount.is_finite() or amount < 0 or amount > MAX_TOTAL_SOM:
        return None

    cents = amount * TIYIN

    if cents != cents.to_integral_value():
        return None

    return int(cents)


def commission_of(line_total: int, percent: Decimal) -> int:
    """Комиссия с суммы позиции — целыми тийинами, половина — вверх."""
    value = (Decimal(line_total) * percent / 100).quantize(Decimal(1), rounding=ROUND_HALF_UP)

    return min(int(value), line_total)


# ── Журнал денег ────────────────────────────────────────────────────


@dataclass(frozen=True)
class Entry:
    """Строка журнала денег: счёт, сумма в тийинах со знаком и к чему она."""

    account: str
    amount: int
    order_id: int | None = None
    part_id: int | None = None
    seller_id: int | None = None
    memo: str | None = None


def post(group: str | None, entries: Sequence[Entry]) -> str:
    """
    Записать движение денег: группа строк с суммой ноль. Возвращает номер
    группы (uuid). Сумма не ноль, пустая строка, неизвестный счёт —
    ValueError до записи; базу держит и триггер market_ledger_balanced
    (проверка в конце транзакции).
    """
    if not entries:
        raise ValueError("market_ledger: пустая группа")

    for entry in entries:
        if entry.account not in ACCOUNTS:
            raise ValueError(f"market_ledger: неизвестный счёт {entry.account}")

        if not isinstance(entry.amount, int) or isinstance(entry.amount, bool) or not entry.amount:
            raise ValueError(f"market_ledger: сумма {entry.amount!r} — нужны целые тийины, не 0")

    if sum(entry.amount for entry in entries) != 0:
        raise ValueError("market_ledger: группа не сходится в ноль")

    number = str(uuid.UUID(group)) if group else str(uuid.uuid4())
    moment = now()

    with transaction.atomic():
        for entry in entries:
            write(
                "insert into market_ledger (entry_group, account, order_id, part_id, seller_id, "
                "amount, memo, created_at) values (%s::uuid, %s, %s, %s, %s, %s, %s, %s)",
                [
                    number,
                    entry.account,
                    entry.order_id,
                    entry.part_id,
                    entry.seller_id,
                    entry.amount,
                    entry.memo,
                    moment,
                ],
            )

    return number


def accrual_entries(
    order: Mapping[str, Any], parts: Sequence[Mapping[str, Any]], source: str, memo: str
) -> list[Entry]:
    """
    Начисление по заказу (строка заказа: id, total, delivery_total; части:
    id, seller_id, subtotal, commission): source (кто должен деньги) — плюс
    сумма заказа; каждому продавцу — минус его часть без комиссии,
    площадке — минус комиссия и минус доставка. Сумма заказа — товары плюс
    доставка, поэтому группа сходится в ноль и с доставкой.
    """
    order_id = int(order["id"])
    entries = [Entry(source, int(order["total"]), order_id=order_id, memo=memo)]

    for part in parts:
        payable = int(part["subtotal"]) - int(part["commission"])
        refs = {"order_id": order_id, "part_id": part["id"], "seller_id": part["seller_id"]}

        if payable:
            entries.append(Entry("seller_payable", -payable, memo=memo, **refs))

        if part["commission"]:
            entries.append(Entry("commission_revenue", -int(part["commission"]), memo=memo, **refs))

    if int(order.get("delivery_total") or 0):
        entries.append(
            Entry("delivery_revenue", -int(order["delivery_total"]), order_id=order_id, memo=memo)
        )

    return entries


def reversal_entries(entries: Sequence[Entry], source: str, target: str, memo: str) -> list[Entry]:
    """Обратное начислению: продавцам, комиссии и доставке — назад, сумма заказа — на target."""
    return [
        Entry(
            target if entry.account == source else entry.account,
            -entry.amount,
            order_id=entry.order_id,
            part_id=entry.part_id,
            seller_id=entry.seller_id,
            memo=memo,
        )
        for entry in entries
    ]


def _accrual(order_id: int, source: str, memo: str) -> list[Entry]:
    """Начисление по заказу из базы — accrual_entries."""
    order = one("select id, total, delivery_total from market_orders where id = %s", [order_id])
    assert order is not None
    parts = rows(
        "select id, seller_id, subtotal, commission from market_order_parts "
        "where order_id = %s order by id",
        [order_id],
    )

    return accrual_entries(order, parts, source, memo)


def _reversal(order_id: int, source: str, target: str, memo: str) -> list[Entry]:
    """Обратное начислению из базы — reversal_entries."""
    return reversal_entries(_accrual(order_id, source, memo), source, target, memo)


# ── Переходы статуса и резерв ───────────────────────────────────────


def _event(
    order_id: int,
    before: str | None,
    after: str,
    actor: str,
    actor_user_id: int | None,
    note: str | None,
) -> None:
    write(
        "insert into market_order_events (order_id, from_status, to_status, actor, "
        "actor_user_id, note, created_at) values (%s, %s, %s, %s, %s, %s, %s)",
        [order_id, before, after, actor, actor_user_id, (note or "")[:500] or None, now()],
    )


def transition(
    order_id: int,
    before: str,
    after: str,
    *,
    actor: str,
    actor_user_id: int | None = None,
    note: str | None = None,
) -> bool:
    """
    Единственная смена статуса заказа (и его частей в том же статусе):
    ``update … where id = %s and status = before``. False — статус уже
    сменил кто-то другой (двойной щелчок, колбэк, расписание); ничего не
    записано. Строка истории — в той же транзакции.
    """
    if after not in TRANSITIONS.get(before, frozenset()) or actor not in ACTORS:
        log.error(
            "market.order.transition_refused id=%s %s→%s by %s", order_id, before, after, actor
        )

        raise TransitionError(f"заказ {order_id}: {before} → {after} ({actor}) запрещено")

    moment = now()
    sets = ["status = %s", "updated_at = %s"]
    params: list[Any] = [after, moment]

    if after == PAID:
        sets.append("paid_at = %s")
        params.append(moment)

    if after in (CANCELLED, REFUND_PENDING):
        sets += ["cancelled_at = %s", "cancel_reason = %s"]
        params += [moment, (note or "")[:500] or None]

    if after == ISSUED:
        sets.append("issued_at = %s")
        params.append(moment)

    with transaction.atomic():
        changed = write(
            f"update market_orders set {', '.join(sets)} where id = %s and status = %s",
            [*params, order_id, before],
        )

        if not changed:
            return False

        write(
            "update market_order_parts set status = %s, updated_at = %s "
            "where order_id = %s and status = %s",
            [after, moment, order_id, before],
        )
        _event(order_id, before, after, actor, actor_user_id, note)

    return True


def release_reserve(order_id: int) -> bool:
    """
    Снять резерв остатка заказа — ровно один раз: отметка
    ``reserve_released_at`` ставится условно, второй вызов ничего не делает.
    У выданного заказа (``stock_written_off_at``) резерв уже ушёл вместе с
    остатком — снимать нечего. Сводка остатка товаров (market_products.stock)
    — заново, в той же транзакции.
    """
    with transaction.atomic():
        changed = write(
            "update market_orders set reserve_released_at = %s "
            "where id = %s and reserve_released_at is null and stock_written_off_at is null",
            [now(), order_id],
        )

        if not changed:
            return False

        items = rows(
            "select variant_id, product_id, quantity from market_order_items where order_id = %s "
            "order by variant_id",
            [order_id],
        )
        # Строки товаров — раньше вариантов (порядок блокировок — как в checkout)
        _lock_products(int(item["product_id"]) for item in items)

        for item in items:
            released = write(
                "update market_product_variants set reserved = reserved - %s "
                "where id = %s and reserved >= %s",
                [item["quantity"], item["variant_id"], item["quantity"]],
            )

            if not released:
                # Резерв меньше заказанного — расхождение, но не повод держать заказ
                log.error(
                    "market.order.reserve_mismatch order=%s variant=%s",
                    order_id,
                    item["variant_id"],
                )

        _refresh_products(int(item["product_id"]) for item in items)

    return True


def _lock_products(product_ids: Iterable[int]) -> None:
    """Заблокировать строки товаров по возрастанию номера (до правки вариантов)."""
    ids = sorted(set(product_ids))

    if ids:
        rows(
            "select id from market_products where id = any(%s) order by id for update",
            [ids],
        )


def _refresh_products(product_ids: Iterable[int]) -> None:
    """Сводка товаров (остаток за вычетом резерва) — по возрастанию номера."""
    for product_id in sorted(set(product_ids)):
        products.refresh(product_id)


def note(
    order_id: int, text: str, *, actor: str = "system", actor_user_id: int | None = None
) -> None:
    """
    Пометка в истории заказа без смены статуса — например, администратору
    «вернуть деньги в кабинете провайдера» или «сотрудник проверил отказ»
    (savdex/market/payments); actor_user_id — кто (у сотрудника).
    """
    order = one("select status from market_orders where id = %s", [order_id])

    if order is not None:
        _event(order_id, str(order["status"]), str(order["status"]), actor, actor_user_id, text)


# ── Оформление ──────────────────────────────────────────────────────


def _new_number() -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(_NUMBER_LENGTH))


def normalize_number(value: str) -> str:
    return value.strip().upper()


def _cart_lines(user_id: int) -> list[dict[str, Any]]:
    """
    Строки корзины с ценой и остатком из базы, под блокировкой строк
    корзины: второе оформление той же корзины ждёт первое и видит её уже
    пустой.
    """
    return rows(
        "select ci.variant_id, ci.quantity, v.product_id, v.price, v.options, v.is_active, "
        "v.stock - v.reserved as left_now, p.title, p.ikpu, p.seller_id, "
        f"({VISIBLE}) as on_sale "
        "from market_cart_items ci "
        "join market_product_variants v on v.id = ci.variant_id "
        "join market_products p on p.id = v.product_id "
        "join market_sellers s on s.id = p.seller_id "
        "join companies c on c.id = s.company_id "
        "where ci.user_id = %s order by ci.variant_id for update of ci",
        [user_id],
    )


def checkout(user_id: int, data: Mapping[str, Any]) -> str:
    """
    Оформить заказ из корзины: {pickupPoint: код пункта, paymentMethod:
    card | cash, expectedTotal: сумма в сумах, которую видел покупатель}.
    Возвращает номер заказа; отказ — OrderRefused.

    В заказ идёт то же, что корзина считает «можно купить сейчас»: товар в
    продаже, вариант включён, не больше остатка за вычетом резерва.
    Остальные строки остаются в корзине.
    """
    method = str(data.get("paymentMethod") or "")

    if method not in METHODS:
        raise OrderRefused("order.method", 422, field="paymentMethod")

    code = str(data.get("pickupPoint") or "").strip().lower()[:32]
    point = (
        one(
            "select id, name, address from market_pickup_points where code = %s and is_active",
            [code],
        )
        if code
        else None
    )

    if point is None:
        raise OrderRefused("order.pickup_point", 422, field="pickupPoint")

    expected = total_tiyin(data.get("expectedTotal"))

    if expected is None:
        raise OrderRefused("order.expected_total", 422, field="expectedTotal")

    percent = commission_percent()

    with transaction.atomic():
        lines = _cart_lines(user_id)

        if not lines:
            raise OrderRefused("order.cart_empty", 422)

        # У своей компании не покупают: сотрудник продавца накрутил бы
        # продажи и вывел деньги выплатой (docs/marketplace-security.md, раздел 3)
        if one(
            "select 1 as x from users u join market_sellers s on s.company_id = u.company_id "
            "where u.id = %s and s.id = any(%s) limit 1",
            [user_id, sorted({int(line["seller_id"]) for line in lines})],
        ):
            raise OrderRefused("order.own_company", 422)

        # После блокировки корзины: параллельное оформление того же
        # покупателя уже закончилось, его заказ здесь виден. В лимите — и
        # отменённые самим покупателем за последние сутки: цикл «оформить —
        # отменить» иначе держал бы резерв без конца
        open_now = one(
            "select count(*) as n from market_orders o where o.buyer_user_id = %s "
            "and (o.status = any(%s) or (o.cancelled_at >= %s and exists ("
            " select from market_order_events e where e.order_id = o.id "
            " and e.actor = 'buyer' and e.to_status = any(%s))))",
            [
                user_id,
                list(OPEN_STATUSES),
                _cutoff(None, timedelta(hours=BUYER_CANCEL_WINDOW_HOURS)),
                [CANCELLED, REFUND_PENDING],
            ],
        )

        if open_now is not None and int(open_now["n"]) >= MAX_OPEN_ORDERS:
            raise OrderRefused("order.too_many_open", 409, replace={"max": MAX_OPEN_ORDERS})

        buyable: list[dict[str, Any]] = []

        for line in lines:
            on_sale = bool(line["on_sale"]) and bool(line["is_active"])
            take = min(int(line["quantity"]), max(0, int(line["left_now"]))) if on_sale else 0

            if take > 0:
                buyable.append({**line, "take": take})

        if not buyable:
            raise OrderRefused("cart.out_of_stock", 409, fresh_cart=True)

        total = sum(int(line["price"]) * int(line["take"]) for line in buyable)

        if total != expected:
            raise OrderRefused("order.total_changed", 409, fresh_cart=True)

        # Сначала строки товаров (по возрастанию), потом варианты — тот же
        # порядок, что у правки товара продавцом и остатка в админке: без
        # взаимных блокировок, и сводка ниже считается под блокировкой
        _lock_products(int(line["product_id"]) for line in buyable)

        # Резерв — по возрастанию номера варианта, одним условным обновлением
        for line in sorted(buyable, key=lambda item: int(item["variant_id"])):
            reserved = write(
                "update market_product_variants set reserved = reserved + %s "
                "where id = %s and is_active and stock - reserved >= %s returning id",
                [line["take"], line["variant_id"], line["take"]],
            )

            if reserved is None:
                raise OrderRefused("cart.out_of_stock", 409, fresh_cart=True)

        # Остаток в карточке и каталоге — за вычетом нового резерва
        _refresh_products(int(line["product_id"]) for line in buyable)

        parts: dict[int, list[dict[str, Any]]] = {}

        for line in buyable:
            line_total = int(line["price"]) * int(line["take"])
            line["line_total"] = line_total
            line["commission"] = commission_of(line_total, percent)
            parts.setdefault(int(line["seller_id"]), []).append(line)

        commission_total = sum(int(line["commission"]) for line in buyable)
        order_id, number = _insert_order(user_id, method, point, total, commission_total)

        for seller_id, items in parts.items():
            part_id = write(
                "insert into market_order_parts (order_id, seller_id, status, subtotal, "
                "commission, created_at, updated_at) values (%s, %s, %s, %s, %s, %s, %s) "
                "returning id",
                [
                    order_id,
                    seller_id,
                    CREATED,
                    sum(int(item["line_total"]) for item in items),
                    sum(int(item["commission"]) for item in items),
                    now(),
                    now(),
                ],
            )

            for item in items:
                write(
                    "insert into market_order_items (order_id, part_id, product_id, variant_id, "
                    "title, options, ikpu, price, quantity, line_total, commission_percent, "
                    "commission, created_at) "
                    "values (%s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s, %s, %s)",
                    [
                        order_id,
                        part_id,
                        item["product_id"],
                        item["variant_id"],
                        item["title"],
                        _json_text(item["options"]),
                        item["ikpu"],
                        item["price"],
                        item["take"],
                        item["line_total"],
                        percent,
                        item["commission"],
                        now(),
                    ],
                )

        _event(order_id, None, CREATED, "buyer", user_id, None)

        if method == "cash":
            transition(order_id, CREATED, CASH_ON_PICKUP, actor="buyer", actor_user_id=user_id)
            post(None, _accrual(order_id, "buyer_receivable", f"заказ {number}: при получении"))

        # Покупателю и продавцам — после записи (savdex/market/notify.py)
        notify.order_created(order_id, method)

        # Куплено меньше, чем лежало в корзине (остаток кончился) —
        # недостающее остаётся в корзине; купленное целиком — уходит
        whole = [int(line["variant_id"]) for line in buyable if line["take"] >= line["quantity"]]

        for line in buyable:
            if line["take"] < line["quantity"]:
                write(
                    "update market_cart_items set quantity = quantity - %s, updated_at = %s "
                    "where user_id = %s and variant_id = %s and quantity > %s",
                    [line["take"], now(), user_id, line["variant_id"], line["take"]],
                )

        if whole:
            write(
                "delete from market_cart_items where user_id = %s and variant_id = any(%s)",
                [user_id, whole],
            )

    log.info("market.order.created id=%s method=%s parts=%s", order_id, method, len(parts))

    return number


def _json_text(value: Any) -> str:  # noqa: ANN401
    return json.dumps(value if isinstance(value, dict) else {}, ensure_ascii=False)


def _insert_order(
    user_id: int, method: str, point: dict[str, Any], total: int, commission_total: int
) -> tuple[int, str]:
    """Строка заказа со случайным номером; совпал с чужим — другой номер."""
    moment = now()

    for _ in range(5):
        number = _new_number()
        order_id = write(
            "insert into market_orders (number, buyer_user_id, status, payment_method, "
            "pickup_point_id, pickup_point_name, pickup_point_address, items_total, "
            "delivery_total, total, commission_total, created_at, updated_at) "
            "values (%s, %s, %s, %s, %s, %s, %s, %s, 0, %s, %s, %s, %s) "
            "on conflict (number) do nothing returning id",
            [
                number,
                user_id,
                CREATED,
                method,
                point["id"],
                point["name"],
                point["address"],
                total,
                total,
                commission_total,
                moment,
                moment,
            ],
        )

        if order_id is not None:
            return int(order_id), number

    raise RuntimeError("market_orders: не удалось выбрать свободный номер")


# ── Отмена и истечение ──────────────────────────────────────────────


def _close(
    order: Mapping[str, Any],
    target: str,
    *,
    actor: str,
    actor_user_id: int | None = None,
    note: str,
) -> bool:
    """
    Общий путь отмены (покупатель, сотрудник, истечение): условный переход в target,
    резерв — снять ровно один раз, начисление — обратной группой
    (оплаченный картой — в долг покупателю, при получении — снять долг
    покупателя). Вызывать в транзакции. False — статус уже сменил кто-то
    другой; ничего не записано.
    """
    order_id = int(order["id"])

    if not transition(
        order_id,
        str(order["status"]),
        target,
        actor=actor,
        actor_user_id=actor_user_id,
        note=note,
    ):
        return False

    release_reserve(order_id)
    memo = f"заказ {order['number']}: отмена"
    # Продавцу заказ был виден, если он при получении или уже оплачен картой
    notify.order_cancelled(
        order_id,
        seller_saw=order["paid_at"] is not None or order["payment_method"] == "cash",
        refund=target == REFUND_PENDING,
        actor=actor,
    )

    if order["paid_at"] is not None:
        post(None, _reversal(order_id, "gateway_clearing", "refund_payable", memo))
    elif order["payment_method"] == "cash":
        post(None, _reversal(order_id, "buyer_receivable", "buyer_receivable", memo))

    return True


_CLOSE_FIELDS = "id, number, status, payment_method, paid_at"


def cancel(user_id: int, number: str, reason: str | None = None) -> str:
    """
    Отмена покупателем — только своего заказа и только до отгрузки со
    склада. Оплаченный картой — в «ожидает возврата», остальные — в
    «отменён»; резерв снимается, начисление продавцам — назад. Возвращает
    новый статус; отказ — OrderRefused (чужой или нет — 404).
    """
    with transaction.atomic():
        order = one(
            f"select {_CLOSE_FIELDS} from market_orders "
            "where number = %s and buyer_user_id = %s for update",
            [normalize_number(number), user_id],
        )

        if order is None:
            raise OrderRefused("order.not_found", 404)

        if str(order["status"]) not in CANCELLABLE:
            raise OrderRefused("order.cannot_cancel", 409)

        target = REFUND_PENDING if order["paid_at"] is not None else CANCELLED
        note = (reason or "").strip()[:500] or "отменён покупателем"

        if not _close(order, target, actor="buyer", actor_user_id=user_id, note=note):
            raise OrderRefused("order.changed", 409)

    log.info("market.order.cancelled id=%s to=%s", order["id"], target)

    return target


def _cutoff(moment: datetime | None, wait: timedelta) -> str:
    return ((moment or datetime.now(UTC)) - wait).strftime("%Y-%m-%d %H:%M:%S")


def _paying(order_id: int, since: str) -> bool:
    """По заказу идёт оплата: транзакция провайдера заведена не раньше since."""
    return (
        one(
            "select 1 as found from market_payments where order_id = %s and status = 'pending' "
            "and created_at >= %s limit 1",
            [order_id, since],
        )
        is not None
    )


def expire(
    minutes: int | None = None, moment: datetime | None = None, *, hours: int | None = None
) -> int:
    """
    Отменить и снять резерв:

    - неоплаченные картой заказы старше N минут (``minutes``, по умолчанию
      настройка market_order_expire_minutes);
    - заказы с оплатой при получении, которые за N часов (``hours``, по
      умолчанию настройка market_cash_order_expire_hours) не начали
      собирать, — иначе покупатель держал бы резерв без конца.

    Каждый — своей транзакцией, под блокировкой строки и условным
    переходом (тот же путь, что отмена покупателем): оплата или сборка,
    пришедшие одновременно, побеждают или проигрывают целиком. Возвращает,
    сколько отменено.

    Неоплаченный картой заказ, по которому провайдер уже завёл транзакцию
    (market_payments, pending), ждёт ещё — отсрочка: максимум из срока
    ожидания оплаты и срока pending у провайдеров
    (payments/base.py, max_pending_minutes): покупатель как раз вводит код
    из СМС, и отмена под ним вернула бы ему деньги вместо заказа. Условие
    перепроверяется под блокировкой заказа: провайдер заводит транзакцию,
    тоже взяв заказ «for update» (base.open_transaction), так что между
    проверкой и отменой новой транзакции не появится.
    """
    from savdex.market.payments.base import max_pending_minutes

    wait = minutes if minutes is not None else expire_minutes()
    grace = _cutoff(moment, timedelta(minutes=max(wait, max_pending_minutes())))
    cash_wait = hours if hours is not None else cash_expire_hours()
    queues = (
        (CREATED, "card", _cutoff(moment, timedelta(minutes=wait)), f"не оплачен за {wait} мин."),
        (
            CASH_ON_PICKUP,
            "cash",
            _cutoff(moment, timedelta(hours=cash_wait)),
            f"не собран за {cash_wait} ч.",
        ),
    )
    done = 0

    for status, method, cutoff, note in queues:
        for found in rows(
            "select o.id from market_orders o where o.status = %s and o.payment_method = %s "
            "and o.created_at < %s order by o.id limit 1000",
            [status, method, cutoff],
        ):
            with transaction.atomic():
                order = one(
                    f"select {_CLOSE_FIELDS} from market_orders "
                    "where id = %s and status = %s for update",
                    [found["id"], status],
                )

                if order is None or _paying(int(order["id"]), grace):
                    continue

                if _close(order, CANCELLED, actor="system", note=note):
                    done += 1

    if done:
        log.info("market.order.expired count=%s", done)

    return done


# ── Сотрудник: сборка, отгрузка, выдача ───────────────────────────

#: Следующий шаг заказа, который двигает сотрудник кнопкой в админке
#: заказов: только «в сборку»; «собран» — с числом мест (assemble). Дальше
#: — отгрузкой (уехала → «в пути», принята в пункте → «можно забрать») и
#: выдачей по коду в пункте (savdex/market/warehouse.py)
STAFF_STEPS: dict[str, str] = {
    PAID: ASSEMBLING,
    CASH_ON_PICKUP: ASSEMBLING,
}

#: Сотрудник отменяет заказ до отгрузки со склада: при получении — из
#: «оплата при получении» и «собирается», оплаченный картой — из «оплачен» и
#: «собирается» (деньги — к возврату, refund_pending)
STAFF_CANCELLABLE: dict[str, frozenset[str]] = {
    "cash": frozenset({CASH_ON_PICKUP, ASSEMBLING, ASSEMBLED}),
    "card": frozenset({PAID, ASSEMBLING, ASSEMBLED}),
}


class WriteOffError(RuntimeError):
    """Остаток или резерв варианта меньше выдаваемого: выдача откатывается."""


def staff_can_cancel(status: str, payment_method: str) -> bool:
    return status in STAFF_CANCELLABLE.get(payment_method, frozenset())


def _write_off(order_id: int, warehouse_id: int, actor_user_id: int | None) -> bool:
    """
    Выдача: списать остаток — ровно один раз (``stock_written_off_at``,
    условно). По каждой позиции: сначала снять её резерв, потом движение
    ``issue`` со склада, откуда заказ приехал (остаток склада и варианта
    двигает триггер базы — savdex/market/warehouse.py, move). У товара
    растут продажи, сводка — заново. Не хватило остатка или резерва —
    WriteOffError, вся транзакция (и переход в «выдан») откатывается.
    False — уже списано.
    """
    from savdex.market import warehouse

    state = one(
        "select reserve_released_at, stock_written_off_at from market_orders "
        "where id = %s for update",
        [order_id],
    )

    if state is None or state["stock_written_off_at"] is not None:
        return False

    # Резерв уже снят (отмена, истечение) — выдавать без списания нельзя:
    # откат перехода, а не «выдан» с нетронутым остатком
    if state["reserve_released_at"] is not None:
        raise WriteOffError(f"заказ {order_id}: резерв уже снят")

    write(
        "update market_orders set stock_written_off_at = %s "
        "where id = %s and stock_written_off_at is null",
        [now(), order_id],
    )

    items = rows(
        "select variant_id, product_id, quantity from market_order_items where order_id = %s "
        "order by variant_id",
        [order_id],
    )
    _lock_products(int(item["product_id"]) for item in items)
    sold: dict[int, int] = {}

    for item in items:
        quantity = int(item["quantity"])

        # Резерв — раньше движения: база не даст остатку варианта стать
        # меньше резерва
        if not write(
            "update market_product_variants set reserved = reserved - %s "
            "where id = %s and reserved >= %s",
            [quantity, item["variant_id"], quantity],
        ):
            log.error(
                "market.order.write_off_mismatch order=%s variant=%s", order_id, item["variant_id"]
            )

            raise WriteOffError(f"заказ {order_id}: резерв варианта {item['variant_id']}")

        try:
            warehouse.move(
                warehouse_id,
                int(item["variant_id"]),
                "issue",
                -quantity,
                actor_user_id=actor_user_id,
                order_id=order_id,
            )
        except warehouse.WarehouseError as error:
            log.error(
                "market.order.write_off_mismatch order=%s variant=%s", order_id, item["variant_id"]
            )

            raise WriteOffError(
                f"заказ {order_id}: остаток варианта {item['variant_id']}"
            ) from error

        sold[int(item["product_id"])] = sold.get(int(item["product_id"]), 0) + quantity

    for product_id, quantity in sorted(sold.items()):
        write(
            "update market_products set sold_count = sold_count + %s where id = %s",
            [quantity, product_id],
        )

    _refresh_products(sold)

    return True


def advance(order_id: int, before: str, *, actor_user_id: int, note: str | None = None) -> bool:
    """
    Сотрудник переводит заказ на следующий шаг (STAFF_STEPS — «в сборку»)
    из статуса, который видел (before). False — шага нет или статус уже
    сменил кто-то другой (повторный щелчок); ничего не записано.
    """
    after = STAFF_STEPS.get(before)

    if after is None:
        return False

    return transition(
        order_id, before, after, actor="staff", actor_user_id=actor_user_id, note=note
    )


#: Мест (коробок) у собранного заказа — как у проверки базы
MAX_PLACES = 99


def assemble(order_id: int, places: int, *, actor_user_id: int) -> bool:
    """
    «Собран»: из «собирается» — с числом мест (1–MAX_PLACES), кто и когда.
    False — статус уже другой (повторный щелчок, отмена покупателем).
    ValueError — мест вне пределов (ошибка ввода, а не статуса).
    """
    if isinstance(places, bool) or not isinstance(places, int) or not 1 <= places <= MAX_PLACES:
        raise ValueError(f"мест — от 1 до {MAX_PLACES}")

    with transaction.atomic():
        # Места и время — до смены статуса: «собран» без них база не примет
        if not write(
            "update market_orders set places = %s, assembled_at = %s, assembled_by = %s "
            "where id = %s and status = %s",
            [places, now(), actor_user_id, order_id, ASSEMBLING],
        ):
            return False

        if not transition(
            order_id,
            ASSEMBLING,
            ASSEMBLED,
            actor="staff",
            actor_user_id=actor_user_id,
            note=f"мест: {places}",
        ):
            transaction.set_rollback(True)

            return False

    return True


def issue(order_id: int, warehouse_id: int, *, actor_user_id: int) -> bool:
    """
    Выдача в пункте (код уже проверен — savdex/market/warehouse.py, issue):
    «можно забрать» → «выдан», кто выдал, остаток — движением ``issue``
    (_write_off), наличные при получении — в журнал денег. Вызывать в
    транзакции. False — статус уже другой; WriteOffError — остатка не
    хватило, всё откатано.
    """
    with transaction.atomic():
        if not transition(order_id, READY, ISSUED, actor="staff", actor_user_id=actor_user_id):
            return False

        write(
            "update market_orders set issued_by = %s, pickup_code_attempts = 0, "
            "pickup_code_locked_until = null where id = %s",
            [actor_user_id, order_id],
        )
        _write_off(order_id, warehouse_id, actor_user_id)
        # Один раз: переход в «выдан» условный, повтор сюда не дойдёт
        _collect_cash(order_id)

    return True


def _collect_cash(order_id: int) -> None:
    """
    Заказ с оплатой при получении выдан — пункт принял деньги: долг
    покупателя (buyer_receivable) закрыт наличными (cash_collected). Сверка
    с отчётом BTS — по счёту cash_collected. Картой оплаченный — ничего.
    """
    order = one(
        "select id, number, total, payment_method from market_orders where id = %s", [order_id]
    )

    if order is None or order["payment_method"] != "cash":
        return

    memo = f"заказ {order['number']}: принято при получении"
    post(
        None,
        [
            Entry("cash_collected", int(order["total"]), order_id=order_id, memo=memo),
            Entry("buyer_receivable", -int(order["total"]), order_id=order_id, memo=memo),
        ],
    )


def staff_cancel(order_id: int, before: str, *, actor_user_id: int, note: str) -> str | None:
    """
    Сотрудник отменяет заказ до отгрузки — тем же путём, что покупатель:
    резерв снят один раз, начисление — назад; оплаченный картой — в
    «ожидает возврата». Возвращает новый статус; None — статус уже не тот,
    что видел сотрудник, или отменять так нельзя.
    """
    with transaction.atomic():
        order = one(
            f"select {_CLOSE_FIELDS} from market_orders where id = %s and status = %s for update",
            [order_id, before],
        )

        if order is None or not staff_can_cancel(str(order["status"]), order["payment_method"]):
            return None

        target = REFUND_PENDING if order["paid_at"] is not None else CANCELLED

        if not _close(order, target, actor="staff", actor_user_id=actor_user_id, note=note):
            return None

    log.info("market.order.staff_cancelled id=%s to=%s", order_id, target)

    return target


# ── Деньги — зовёт оплата (savdex/market/payments) ──────────────────


def mark_paid(order_id: int, amount: int, *, note: str | None = None) -> bool:
    """
    Оплата картой пришла (колбэк Uzum, Payme или Click —
    savdex/market/payments/base.py, complete): created → paid и начисление
    продавцам и комиссии. Сумма сверяется с заказом — не совпала, заказ не
    картой, уже оплачен или отменён по сроку — False, ничего не записано
    (колбэк отвечает провайдеру ошибкой, и тот возвращает деньги).
    """
    with transaction.atomic():
        order = one(
            "select id, number, status, payment_method, total, reserve_released_at "
            "from market_orders where id = %s for update",
            [order_id],
        )

        if (
            order is None
            or order["payment_method"] != "card"
            or order["status"] != CREATED
            or order["reserve_released_at"] is not None
            or int(amount) != int(order["total"])
        ):
            return False

        if not transition(order_id, CREATED, PAID, actor="system", note=note):
            return False

        post(None, _accrual(order_id, "gateway_clearing", f"заказ {order['number']}: оплата"))
        notify.order_paid(order_id)

    return True


def mark_refunded(order_id: int, *, note: str | None = None) -> bool:
    """
    Деньги вернули покупателю (savdex/market/payments/base.py,
    refund_payment — возврат через API или отмена провайдером):
    refund_pending → refunded, долг покупателю закрыт деньгами платёжной
    системы. False — статус уже другой.
    """
    with transaction.atomic():
        order = one(
            "select id, number, total from market_orders where id = %s for update", [order_id]
        )

        if order is None or not transition(
            order_id, REFUND_PENDING, REFUNDED, actor="system", note=note
        ):
            return False

        memo = f"заказ {order['number']}: возврат"
        post(
            None,
            [
                Entry("refund_payable", int(order["total"]), order_id=order_id, memo=memo),
                Entry("gateway_clearing", -int(order["total"]), order_id=order_id, memo=memo),
            ],
        )

    return True


# ── Чтение ──────────────────────────────────────────────────────────


def _when(value: Any) -> str | None:  # noqa: ANN401
    if value is None:
        return None

    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%dT%H:%M:%SZ")

    return str(value)


def _status(code: str, locale: str) -> dict[str, str]:
    return {"code": code, "text": t(f"order.status.{code}", locale)}


def pickup_points() -> list[dict[str, Any]]:
    """Пункты выдачи для оформления: только включённые."""
    return [
        {"code": r["code"], "name": r["name"], "address": r["address"], "city": r["city"]}
        for r in rows(
            "select code, name, address, city from market_pickup_points where is_active "
            "order by sort, name"
        )
    ]


def mine(user_id: int, locale: str) -> list[dict[str, Any]]:
    """Заказы покупателя — только свои, новые сверху."""
    from savdex.market import warehouse

    return [
        {
            "number": r["number"],
            "status": _status(r["status"], locale),
            "paymentMethod": r["payment_method"],
            "total": som(r["total"]),
            "count": int(r["count"] or 0),
            "pickupPoint": {"name": r["pickup_point_name"], "address": r["pickup_point_address"]},
            "createdAt": _when(r["created_at"]),
            "pickupUntil": _when(warehouse.pickup_until(r)),
        }
        for r in rows(
            "select o.number, o.status, o.payment_method, o.total, o.pickup_point_name, "
            "o.pickup_point_address, o.created_at, o.ready_at, "
            "(select sum(i.quantity) from market_order_items i where i.order_id = o.id) as count "
            "from market_orders o where o.buyer_user_id = %s "
            "order by o.created_at desc, o.id desc limit 200",
            [user_id],
        )
    ]


def _items(where: str, params: list[Any], money: bool = True) -> dict[int, list[dict[str, Any]]]:
    """Позиции по частям заказа: part_id → строки."""
    found: dict[int, list[dict[str, Any]]] = {}

    for r in rows(
        "select i.part_id, i.variant_id, i.title, i.options, i.price, i.quantity, i.line_total, "
        "p.slug, (select coalesce(m.thumb_path, m.path) from market_product_images m "
        " where m.product_id = i.product_id and (m.variant_id is null or m.variant_id = "
        " i.variant_id) order by m.variant_id is null, m.sort, m.id limit 1) as cover "
        "from market_order_items i join market_products p on p.id = i.product_id "
        f"where {where} order by i.id",
        params,
    ):
        item: dict[str, Any] = {
            "variantId": r["variant_id"],
            "title": r["title"],
            "slug": r["slug"],
            "image": public_url(r["cover"]) if r["cover"] else None,
            "options": {k: v for k, v in (r["options"] or {}).items() if not k.startswith("_")},
            "quantity": int(r["quantity"]),
        }

        if money:
            item["price"] = som(r["price"])
            item["total"] = som(r["line_total"])

        found.setdefault(int(r["part_id"]), []).append(item)

    return found


def detail(user_id: int, number: str, locale: str) -> dict[str, Any] | None:
    """Заказ покупателя по номеру — только свой: чужой и несуществующий — None."""
    order = one(
        "select o.id, o.number, o.status, o.payment_method, o.items_total, o.delivery_total, "
        "o.total, o.pickup_point_name, o.pickup_point_address, o.created_at, o.paid_at, "
        "o.cancelled_at, o.issued_at, o.ready_at, p.hours "
        "from market_orders o join market_pickup_points p on p.id = o.pickup_point_id "
        "where o.number = %s and o.buyer_user_id = %s",
        [normalize_number(number), user_id],
    )

    if order is None:
        return None

    from savdex.market import warehouse

    items = _items("i.order_id = %s", [order["id"]])
    parts = [
        {
            "seller": {"slug": p["slug"], "name": p["name"]},
            "status": _status(p["status"], locale),
            "total": som(p["subtotal"]),
            "items": items.get(int(p["id"]), []),
        }
        for p in rows(
            "select mp.id, mp.status, mp.subtotal, c.slug, c.name from market_order_parts mp "
            "join market_sellers s on s.id = mp.seller_id join companies c on c.id = s.company_id "
            "where mp.order_id = %s order by mp.id",
            [order["id"]],
        )
    ]

    return {
        "number": order["number"],
        "status": _status(order["status"], locale),
        "paymentMethod": order["payment_method"],
        "pickupPoint": {
            "name": order["pickup_point_name"],
            "address": order["pickup_point_address"],
            "hours": order["hours"],
        },
        # Код выдачи — только самому покупателю и только пока заказ ждёт в пункте
        "pickupCode": warehouse.code_of(order),
        # «Заберите до»: только пока заказ ждёт в пункте
        "pickupUntil": _when(warehouse.pickup_until(order)),
        "itemsTotal": som(order["items_total"]),
        "delivery": som(order["delivery_total"]),
        "total": som(order["total"]),
        "parts": parts,
        "canCancel": order["status"] in CANCELLABLE,
        "createdAt": _when(order["created_at"]),
        "paidAt": _when(order["paid_at"]),
        "cancelledAt": _when(order["cancelled_at"]),
        "issuedAt": _when(order["issued_at"]),
        "readyAt": _when(order["ready_at"]),
    }


def seller_orders(seller_id: int, locale: str) -> list[dict[str, Any]]:
    """
    Заказы продавца — только его части. О покупателе — имя и номер заказа;
    телефона, почты и адреса нет (ТЗ, раздел 10): заказ выдаёт пункт
    выдачи. Отдельный набор полей, а не «весь заказ».
    """
    found = rows(
        "select mp.id, mp.status, mp.subtotal, mp.commission, mp.created_at, o.number, "
        "o.pickup_point_name, u.name as buyer_name "
        "from market_order_parts mp "
        "join market_orders o on o.id = mp.order_id "
        "join users u on u.id = o.buyer_user_id "
        # Картой и не оплачен (ждёт оплаты, отменён по сроку или
        # покупателем до оплаты) — продавцу не показываем
        "where mp.seller_id = %s and (o.payment_method <> 'card' or o.paid_at is not null) "
        "order by mp.created_at desc, mp.id desc limit 200",
        [seller_id],
    )

    if not found:
        return []

    items = _items("i.part_id = any(%s)", [[int(r["id"]) for r in found]])

    return [
        {
            "number": r["number"],
            "status": _status(r["status"], locale),
            "buyer": {"name": r["buyer_name"]},
            "pickupPoint": {"name": r["pickup_point_name"]},
            "total": som(r["subtotal"]),
            "commission": som(r["commission"]),
            "payout": som(int(r["subtotal"]) - int(r["commission"])),
            "items": items.get(int(r["id"]), []),
            "createdAt": _when(r["created_at"]),
        }
        for r in found
    ]
