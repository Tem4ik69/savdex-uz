"""
Проверка безопасности корзины и заказа (ТЗ «Маркетплейс», п. 11.4;
docs/marketplace-security.md, разделы 1, 3 и 5) — то, чего нет в
test_market_orders.py, test_market.py, test_market_stock.py и
test_market_staff_api.py:

- цена: количество — только целое от 1 до 99 и не больше остатка; лишние
  поля оформления (доставка, скидка, комиссия, позиции) не действуют;
  снятый с продажи, не прошедший модерацию, выключенный вариант,
  заблокированный продавец и удалённая компания — не покупаются, даже
  если уже лежат в корзине;
- гонка: два оформления последней штуки одновременно — проходит одно;
  две отмены одновременно — резерв снят ровно один раз;
- чужой заказ: детали, отмена и оплата чужого — тот же ответ, что у
  несуществующего; продавец заказ покупателя по номеру не открывает;
- код выдачи: сверка за постоянное время; пять неверных (от разных
  сотрудников) — пауза 30 минут, в паузу и верный код не проходит, после
  неё — проходит; кода нет в журналах и в списке заказов; предел
  сотрудника держится и при одновременных попытках.

Гонки — по-настоящему параллельно: отдельные процессы (manage.py shell),
а чтобы они гарантированно встретились, строку держит замок из теста,
пока все процессы не встанут в очередь к нему.

Нужен PostgreSQL (SAVDEX_PARITY_PG_URL).
"""

from __future__ import annotations

import inspect
import re
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from decimal import Decimal
from typing import Any

import pytest

from savdex.market import warehouse

from .pg_admin import АДРЕС, sql, нужна_база
from .test_market import _get_as, _json, _post
from .test_market_orders import _python, _в_корзину, _до_выдачи, _оформить, _покупатель, _статус
from .test_market_stock import (
    ЦЕНА,
    _staff,
    _заказ,
    _остатки,
    _продавец_и_товар,
    место,  # noqa: F401 — фикстура модуля
    сайт,  # noqa: F401 — фикстура модуля
)

API = "/market/api/"

# ── Без базы ────────────────────────────────────────────────────────


def test_код_сверяется_за_постоянное_время():
    """Отпечаток введённого кода сравнивается hmac.compare_digest, а не «==»."""
    исходник = inspect.getsource(warehouse.issue)

    assert "hmac.compare_digest(" in исходник


# ── Помощники ───────────────────────────────────────────────────────


def _post_json(сайт: str, path: str, uid: int, body: Any = None) -> tuple[int, Any]:  # noqa: F811
    ответ = _post(сайт, API + path, uid, body or {}, {"market_point_code_ok": uid})

    return ответ["status"], _json(ответ) if ответ["body"].startswith(("{", "[")) else None


@contextmanager
def _под_замком(query: str, params: list[Any]) -> Iterator[None]:
    """Держать строку (select … for update) своей транзакцией, пока идёт блок."""
    import psycopg

    соединение = psycopg.connect(АДРЕС)

    try:
        соединение.execute(query, params)

        yield
    finally:
        соединение.rollback()
        соединение.close()


def _ждут(сколько: int) -> None:
    """Дождаться, пока столько процессов встанут в очередь к замку."""
    срок = time.monotonic() + 180

    while time.monotonic() < срок:
        [(n,)] = sql(
            "select count(*) from pg_stat_activity "
            "where datname = current_database() and wait_event_type = 'Lock'"
        )

        if n >= сколько:
            return

        time.sleep(0.2)

    pytest.fail(f"к замку за 3 минуты не подошли {сколько} процесса")


def _разом(коды: list[str], замок: str, params: list[Any]) -> list[str]:
    """
    Запустить код в нескольких процессах одновременно: все встают в очередь к
    строке, которую держит тест, — и только потом замок снимается. Итоги —
    по порядку строк.
    """
    with ThreadPoolExecutor(len(коды)) as pool:
        with _под_замком(замок, params):
            итоги = [pool.submit(_python, код) for код in коды]
            _ждут(len(коды))

        return sorted(f.result() for f in итоги)


def _оформление(uid: int, total: int) -> str:
    return (
        "from savdex.market import orders\n"
        "try:\n"
        f"    print('ok', orders.checkout({uid}, {{'pickupPoint': 'chilonzor', "
        f"'paymentMethod': 'cash', 'expectedTotal': {total}}}))\n"
        "except orders.OrderRefused as e:\n"
        "    print('refused', e.key, e.status)\n"
    )


def _отмена(uid: int, number: str) -> str:
    return (
        "from savdex.market import orders\n"
        "try:\n"
        f"    print('ok', orders.cancel({uid}, {number!r}))\n"
        "except orders.OrderRefused as e:\n"
        "    print('refused', e.key, e.status)\n"
    )


def _в_пункте(сайт: str, место: dict[str, Any], stock: int = 2) -> tuple[int, str, int, str]:  # noqa: F811
    """Заказ, который ждёт в пункте: (покупатель, номер, id, код из заказа покупателя)."""
    данные = _продавец_и_товар(stock=stock)
    покупатель, number, pk = _заказ(сайт, данные["вариант"])
    _до_выдачи(pk, место["кладовщик"], выдать=False)
    assert _статус(number) == "ready"
    код = _json(_get_as(сайт, f"{API}orders/{number}", покупатель))["order"]["pickupCode"]

    return покупатель, number, pk, код


def _в_пункт(email: str, пункт: int) -> int:
    сотрудник = _staff("pickup_point", email)
    sql(
        "insert into market_pickup_point_staff (pickup_point_id, user_id) values (%s, %s)",
        [пункт, сотрудник],
    )

    return сотрудник


# ── Подмена цены и количества ───────────────────────────────────────


@нужна_база
def test_количество_только_целое_в_пределах(сайт, место):  # noqa: F811
    данные = _продавец_и_товар(stock=5)
    вариант = данные["вариант"]
    покупатель = _покупатель()

    for плохое in (0, -1, 100, 10**12, "1.5", "1e2", "abc", True, [2]):
        ответ = _post(
            сайт, API + "cart/add", покупатель, {"variantId": вариант, "quantity": плохое}
        )
        assert ответ["status"] in (404, 422), (плохое, ответ["body"])

    assert sql("select count(*) from market_cart_items where user_id = %s", [покупатель]) == [(0,)]

    # Больше остатка — нельзя ни сразу, ни правкой строки
    assert (
        _post(сайт, API + "cart/add", покупатель, {"variantId": вариант, "quantity": 6})["status"]
        == 422
    )
    assert _post(сайт, API + "cart/add", покупатель, {"variantId": вариант})["status"] == 200

    for плохое in (6, 100, -1, "2.5", "abc"):
        ответ = _post(сайт, f"{API}cart/{вариант}", покупатель, {"quantity": плохое})
        assert ответ["status"] == 422, (плохое, ответ["body"])

    assert sql("select quantity from market_cart_items where user_id = %s", [покупатель]) == [(1,)]


@нужна_база
def test_лишние_поля_оформления_не_действуют(сайт, место):  # noqa: F811
    данные = _продавец_и_товар(stock=5)
    вариант = данные["вариант"]
    покупатель = _покупатель()
    _в_корзину(покупатель, вариант)

    ответ = _post(
        сайт,
        API + "checkout",
        покупатель,
        {
            "pickupPoint": "chilonzor",
            "paymentMethod": "cash",
            "expectedTotal": ЦЕНА,
            "price": 1,
            "total": 1,
            "delivery": -ЦЕНА,
            "deliveryTotal": -ЦЕНА,
            "discount": ЦЕНА,
            "commission": 0,
            "commissionPercent": 0,
            "items": [{"variantId": вариант, "quantity": 5, "price": 1}],
        },
    )
    assert ответ["status"] == 201, ответ["body"]
    заказ = _json(ответ)["order"]
    assert заказ["total"] == ЦЕНА and заказ["delivery"] == 0

    [(items_total, delivery_total, total, commission_total)] = sql(
        "select items_total, delivery_total, total, commission_total from market_orders "
        "where number = %s",
        [заказ["number"]],
    )
    assert (items_total, delivery_total, total) == (ЦЕНА * 100, 0, ЦЕНА * 100)
    assert sql(
        "select price, quantity, line_total, commission_percent, commission "
        "from market_order_items i join market_orders o on o.id = i.order_id where o.number = %s",
        [заказ["number"]],
    ) == [(ЦЕНА * 100, 1, ЦЕНА * 100, Decimal("10.00"), commission_total)]
    assert commission_total == ЦЕНА * 10
    assert _остатки(вариант)[1] == 1


@нужна_база
def test_снятое_с_продажи_из_корзины_не_купить(сайт, место):  # noqa: F811
    данные = _продавец_и_товар(stock=5)
    товар, вариант = данные["товар"], данные["вариант"]
    [(компания,)] = sql("select company_id from market_sellers where id = %s", [данные["продавец"]])
    покупатель = _покупатель()
    _в_корзину(покупатель, вариант)

    случаи = [
        ("update market_products set status = %s where id = %s", ["hidden", товар], ["active"]),
        ("update market_products set status = %s where id = %s", ["pending", товар], ["active"]),
        ("update market_products set status = %s where id = %s", ["rejected", товар], ["active"]),
        (
            "update market_product_variants set is_active = %s where id = %s",
            [False, вариант],
            [True],
        ),
        (
            "update market_sellers set status = %s where id = %s",
            ["blocked", данные["продавец"]],
            ["approved"],
        ),
        (
            "update companies set deleted_at = %s where id = %s",
            ["2026-12-01 00:00:00", компания],
            [None],
        ),
    ]

    for запрос, снять, вернуть in случаи:
        sql(запрос, снять)

        try:
            ответ = _оформить(сайт, покупатель, ЦЕНА)
            assert ответ["status"] == 409, (снять, ответ["body"])
            assert _json(ответ)["message"] == "Товар закончился"
            assert sql(
                "select count(*) from market_orders where buyer_user_id = %s", [покупатель]
            ) == [(0,)]
            assert _остатки(вариант)[1] == 0
        finally:
            sql(запрос, [*вернуть, снять[1]])

    # Вернули в продажу — покупается: отказы выше были из-за снятия
    assert _оформить(сайт, покупатель, ЦЕНА)["status"] == 201
    assert _остатки(вариант)[1] == 1


# ── Гонка за последнюю штуку и резерв ───────────────────────────────


@нужна_база
def test_последняя_штука_одному_при_одновременном_оформлении(сайт, место):  # noqa: F811
    данные = _продавец_и_товар(stock=1)
    вариант = данные["вариант"]
    первый, второй = _покупатель(), _покупатель()
    _в_корзину(первый, вариант)
    _в_корзину(второй, вариант)

    итоги = _разом(
        [_оформление(первый, ЦЕНА), _оформление(второй, ЦЕНА)],
        "select id from market_products where id = %s for update",
        [данные["товар"]],
    )

    assert [итог.split()[0] for итог in итоги] == ["ok", "refused"], итоги
    assert итоги[1] == "refused cart.out_of_stock 409"
    assert _остатки(вариант) == (1, 1, 1)
    assert sql(
        "select count(*), coalesce(sum(quantity), 0) from market_order_items where variant_id = %s",
        [вариант],
    ) == [(1, 1)]


@нужна_база
def test_одновременная_отмена_снимает_резерв_один_раз(сайт, место):  # noqa: F811
    данные = _продавец_и_товар(stock=5)
    вариант = данные["вариант"]
    покупатель, number, pk = _заказ(сайт, вариант, 2)
    assert _остатки(вариант)[1] == 2

    итоги = _разом(
        [_отмена(покупатель, number), _отмена(покупатель, number)],
        "select id from market_orders where id = %s for update",
        [pk],
    )

    assert итоги == ["ok cancelled", "refused order.cannot_cancel 409"], итоги
    assert _статус(number) == "cancelled"
    assert _остатки(вариант)[1] == 0
    assert sql(
        "select count(*) from market_order_events where order_id = %s and to_status = 'cancelled'",
        [pk],
    ) == [(1,)]
    assert sql(
        "select count(*) from (select account from market_ledger where order_id = %s "
        "group by account having sum(amount) <> 0) t",
        [pk],
    ) == [(0,)]


# ── Чужой заказ ─────────────────────────────────────────────────────


@нужна_база
def test_чужой_заказ_неотличим_от_несуществующего(сайт, место):  # noqa: F811
    данные = _продавец_и_товар(stock=5)
    _, number, _ = _заказ(сайт, данные["вариант"])
    нет = "ZZZZZZZZZZ"

    # Чужой покупатель и продавец этого же заказа — к покупательским адресам
    for кто in (_покупатель(), данные["владелец"]):
        for путь in (number, number.lower()):
            чужой = _get_as(сайт, f"{API}orders/{путь}", кто)
            несуществующий = _get_as(сайт, f"{API}orders/{нет}", кто)
            assert чужой["status"] == несуществующий["status"] == 404
            assert чужой["body"] == несуществующий["body"]

        отмена = _post(сайт, f"{API}orders/{number}/cancel", кто, {"reason": "x"})
        нет_отмены = _post(сайт, f"{API}orders/{нет}/cancel", кто, {"reason": "x"})
        assert отмена["status"] == нет_отмены["status"] == 404
        assert отмена["body"] == нет_отмены["body"]

        оплата = _post(сайт, f"{API}orders/{number}/pay", кто, {"provider": "payme"})
        нет_оплаты = _post(сайт, f"{API}orders/{нет}/pay", кто, {"provider": "payme"})
        assert оплата["status"] == нет_оплаты["status"]
        assert оплата["body"] == нет_оплаты["body"]

        assert number not in _get_as(сайт, f"{API}orders", кто)["body"]

    assert _статус(number) == "cash_on_pickup"
    assert _остатки(данные["вариант"])[1] == 1


# ── Код выдачи ──────────────────────────────────────────────────────


@нужна_база
def test_пауза_по_заказу_30_минут_для_всех_сотрудников(сайт, место):  # noqa: F811
    покупатель, number, pk, код = _в_пункте(сайт, место)
    неверный = "000000" if код != "000000" else "111111"
    второй = _в_пункт("pickup-second@savdex.uz", место["пункт"])

    # Счётчик — у заказа, а не у сотрудника: смена сотрудника его не сбрасывает
    for попытка, кто in enumerate([место["выдающий"], второй] * 2, start=1):
        status, ответ = _post_json(сайт, f"point/orders/{number}/issue", кто, {"code": неверный})
        assert status == 200 and ответ["result"] == "wrong", ответ
        assert ответ["attemptsLeft"] == warehouse.CODE_ATTEMPTS - попытка

    status, ответ = _post_json(
        сайт, f"point/orders/{number}/issue", место["выдающий"], {"code": неверный}
    )
    assert ответ["result"] == "locked" and ответ["lockedUntil"], ответ
    [(секунд,)] = sql(
        "select extract(epoch from pickup_code_locked_until - (now() at time zone 'utc')) "
        "from market_orders where id = %s",
        [pk],
    )
    assert 29 * 60 < float(секунд) <= 30 * 60 + 5

    # В паузу и верный код не проходит — ни у одного сотрудника
    for кто in (место["выдающий"], второй):
        status, ответ = _post_json(сайт, f"point/orders/{number}/issue", кто, {"code": код})
        assert ответ["result"] == "locked", ответ
    assert _статус(number) == "ready"

    # Кода нет ни в журнале действий, ни в истории заказа, ни в списке заказов
    # Код — шесть цифр: ищем отдельным числом, не частью суммы или id
    без_кода = re.compile(rf"(?<!\d){код}(?!\d)")
    assert not без_кода.search(str(sql("select note, changes from admin_actions")))
    assert not без_кода.search(
        str(sql("select note from market_order_events where order_id = %s", [pk]))
    )
    assert "pickupCode" not in _get_as(сайт, f"{API}orders", покупатель)["body"]

    # Пауза прошла — верный код проходит
    sql(
        "update market_orders set pickup_code_locked_until = "
        "(now() at time zone 'utc') - interval '1 minute' where id = %s",
        [pk],
    )
    status, ответ = _post_json(сайт, f"point/orders/{number}/issue", второй, {"code": код})
    assert status == 200 and ответ["result"] == "issued", ответ
    assert _статус(number) == "issued"


@нужна_база
def test_предел_сотрудника_при_одновременных_попытках(сайт, место):  # noqa: F811
    """
    У сотрудника на пределе без одной неудачи три одновременные попытки:
    засчитывается одна неверная, остальные — «предел сотрудника».
    """
    _, _, pk, код = _в_пункте(сайт, место)
    неверный = "000000" if код != "000000" else "111111"
    сотрудник = _в_пункт("pickup-race@savdex.uz", место["пункт"])
    sql(
        "insert into admin_actions (user_id, user_name, action, section, created_at) "
        "select %s, 'x', 'pickup_code_failed', 'market_pickup', now() at time zone 'utc' "
        "from generate_series(1, %s)",
        [сотрудник, warehouse.STAFF_WRONG_PER_HOUR - 1],
    )
    попытка = (
        "from savdex.market import warehouse\n"
        f"print(warehouse.issue({pk}, {неверный!r}, actor_user_id={сотрудник}))\n"
    )

    итоги = _разом([попытка] * 3, "select id from market_orders where id = %s for update", [pk])

    assert итоги == ["staff_limit", "staff_limit", "wrong"], итоги
    assert sql("select status, pickup_code_attempts from market_orders where id = %s", [pk]) == [
        ("ready", 1)
    ]


@нужна_база
def test_код_входа_пункта_при_одновременных_попытках(сайт, место):  # noqa: F811
    """
    У кода входа осталась одна попытка, запросов три сразу: неверная
    засчитывается одна, остальным — «попытки кончились», и верному коду тоже.
    """
    import datetime as dt

    сотрудник = _в_пункт("pickup-code-race@savdex.uz", место["пункт"])
    отправлен = int(time.time()) - 60
    sql(
        "insert into admin_actions (user_id, user_name, action, section, created_at) "
        "select %s, 'x', 'point_code_failed', 'market_pickup', now() at time zone 'utc' "
        "from generate_series(1, 4)",
        [сотрудник],
    )

    def попытка(верный: bool, sent: int = отправлен) -> str:
        return (
            "from savdex.market import warehouse\n"
            f"print(warehouse.point_code_attempt({сотрудник}, {sent}, {верный}, "
            "tries=5, per_hour=25, ip=None))\n"
        )

    итоги = _разом(
        [попытка(False)] * 3,
        "select pg_advisory_xact_lock(hashtextextended(%s, %s))",
        [warehouse._STAFF_LOCK, сотрудник],
    )

    assert итоги == ["over", "over", "wrong"], итоги
    assert _python(попытка(True)) == "over"

    # Код, отправленный после неудач, — со своими попытками, но за час по всем
    # кодам — не больше общего предела
    позже = int((dt.datetime.now(dt.UTC) + dt.timedelta(minutes=1)).timestamp())
    assert _python(попытка(True, позже)) == "ok"
    sql(
        "insert into admin_actions (user_id, user_name, action, section, created_at) "
        "select %s, 'x', 'point_code_failed', 'market_pickup', now() at time zone 'utc' "
        "from generate_series(1, 20)",
        [сотрудник],
    )
    assert _python(попытка(True, позже)) == "over"
