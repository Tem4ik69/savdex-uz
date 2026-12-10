"""
Уведомления о заказе маркетплейса (ТЗ 18.11, раздел 11.2: «Уведомления
покупателю и продавцу») — в ленту кабинета, каждому на его языке
(users.locale). «Можно забрать» с адресом и часами пункта — отдельно,
savdex/market/warehouse.py (_notify_ready).

Покупателю:
- «оформлен» — заказ с оплатой при получении (картой — после оплаты);
- «оплачен» — пришла оплата картой;
- «отменён» — с причиной: своей (покупатель), по сроку (не оплачен, не
  собран, не забран за N дней) или общей — «отказ при получении», «отменён
  администратором»: слова сотрудника остаются внутри (cancel_reason,
  история заказа, журнал действий), см. _cancel_reason; оплаченный картой —
  «деньги вернутся на карту».

Продавцу — каждому сотруднику его компании, только его часть:
- «новый заказ» — когда заказ ему виден: при получении — сразу, картой —
  после оплаты (как в кабинете продавца, orders.seller_orders);
- «заказ отменён» — если продавец его уже видел.

Без персональных данных: номер заказа и сумма, без имени и телефона
покупателя. Уходят после записи в базу (transaction.on_commit): откат —
уведомления нет; сбой уведомления — в журнал приложения, заказ не падает.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any

from django.db import transaction

from savdex.market.common import one, rows, som, t

log = logging.getLogger("savdex.market.notify")


def _url(path: str) -> str:
    """Адрес страницы маркетплейса: на своём адресе — с корня, иначе /market/…"""
    from savdex.market import domain

    return (domain.market_url(path) or f"/market{path}")[:255]


def _money(tiyin: int) -> str:
    amount = som(tiyin) or 0

    return f"{amount:,}".replace(",", " ")


def _send(user_id: int, locale: str, title: str, body: str, url: str, tone: str) -> None:
    from savdex.moderation.services import notify_user

    try:
        with transaction.atomic():
            notify_user(user_id, "market", title[:255], tone, url, body)
    except Exception:
        log.exception("market.notify.failed user=%s", user_id)


def _later(job: Callable[[], None]) -> None:
    """После записи в базу; сбой самого уведомления заказ не ломает."""

    def run() -> None:
        try:
            job()
        except Exception:
            log.exception("market.notify.failed")

    transaction.on_commit(run)


def _order(order_id: int) -> dict[str, Any] | None:
    return one(
        "select o.id, o.number, o.status, o.payment_method, o.total, o.paid_at, o.cancel_reason, "
        "o.pickup_outcome, o.buyer_user_id, u.locale from market_orders o "
        "join users u on u.id = o.buyer_user_id "
        "where o.id = %s",
        [order_id],
    )


#: Чью причину отмены покупатель видит дословно: свою и по сроку (её пишет
#: сам сайт — «не забран за 7 дн.»)
_OPEN_REASONS = frozenset({"buyer", "system"})


def _cancel_reason(order: Mapping[str, Any], actor: str, locale: str) -> str:
    """Причина отмены для покупателя; отменил сотрудник — общая, без его слов."""
    if actor in _OPEN_REASONS:
        # Точку ставит само уведомление
        return str(order["cancel_reason"] or "—").rstrip(".")

    code = "refused" if order["pickup_outcome"] == "refused" else "cancelled"
    text = t(f"staff.reason.{code}", locale)

    return text[:1].lower() + text[1:]


def _to_buyer(order_id: int, key: str, tone: str, actor: str = "system") -> None:
    order = _order(order_id)

    if order is None:
        return

    locale = str(order["locale"] or "ru")
    _send(
        int(order["buyer_user_id"]),
        locale,
        t(f"notify.order_{key}_title", locale, number=order["number"]),
        t(
            f"notify.order_{key}_body",
            locale,
            total=_money(int(order["total"])),
            reason=_cancel_reason(order, actor, locale),
        ),
        _url(f"/orders/{order['number']}"),
        tone,
    )


def _to_sellers(order_id: int, key: str, tone: str) -> None:
    """Каждому сотруднику компании каждого продавца заказа — про его часть."""
    order = _order(order_id)

    if order is None:
        return

    for part in rows(
        "select mp.subtotal, mp.commission, s.company_id from market_order_parts mp "
        "join market_sellers s on s.id = mp.seller_id where mp.order_id = %s order by mp.id",
        [order_id],
    ):
        for user in rows(
            "select id, locale from users where company_id = %s and deleted_at is null "
            "and status = 'active' order by id",
            [part["company_id"]],
        ):
            locale = str(user["locale"] or "ru")
            _send(
                int(user["id"]),
                locale,
                t(f"notify.seller_{key}_title", locale, number=order["number"]),
                t(
                    f"notify.seller_{key}_body",
                    locale,
                    total=_money(int(part["subtotal"])),
                    payout=_money(int(part["subtotal"]) - int(part["commission"])),
                ),
                _url("/seller?tab=orders"),
                tone,
            )


def order_created(order_id: int, method: str) -> None:
    """Оформлен: при получении — покупателю «оформлен» и продавцам «новый заказ» сразу."""
    if method != "cash":
        return

    def job() -> None:
        _to_buyer(order_id, "created", "success")
        _to_sellers(order_id, "new", "info")

    _later(job)


def order_paid(order_id: int) -> None:
    """Пришла оплата картой: покупателю «оплачен», продавцам — «новый заказ»."""

    def job() -> None:
        _to_buyer(order_id, "paid", "success")
        _to_sellers(order_id, "new", "info")

    _later(job)


def order_cancelled(order_id: int, seller_saw: bool, refund: bool, actor: str) -> None:
    """
    Отменён (любым путём: покупатель, сотрудник, срок, «не забрал», отказ):
    покупателю — с причиной (``actor`` — кто отменил: _cancel_reason);
    продавцам — если заказ им уже был виден.
    """

    def job() -> None:
        _to_buyer(order_id, "refund" if refund else "cancelled", "warning", actor)

        if seller_saw:
            _to_sellers(order_id, "cancelled", "warning")

    _later(job)
