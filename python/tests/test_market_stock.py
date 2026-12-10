"""
Склад и пункты выдачи маркетплейса — код (savdex/market/warehouse.py,
warehouse_admin.py; схема — test_market_warehouse.py):

- поставка: продавец заводит и отправляет только свои товары; склад
  принимает (принято и брак по строке) или отказывает с причиной; принятое
  — в остаток движением «receipt», брак — нет; чужой склад поставку не видит;
- заказ дальше «в сборку» — только отгрузкой: склад отправляет, пункт
  принимает — «можно забрать», время прихода, код выдачи, уведомление;
- код: в базе — только отпечаток; покупатель видит код в своём заказе;
  неверный — счётчик, после пяти подряд ввод закрыт; выдача — резерв снят,
  движение «issue», кто выдал; остаток склада и варианта сходятся;
- не забрали за N дней — закрыт сам (картой — к возврату, при получении —
  отменён), резерв снят; товар едет обратно на склад отгрузкой;
- списание, вывоз и инвентаризация — движением с причиной, не в минус и
  не ниже резерва; правки остатка в карточке товара нет;
- роль «Пункт выдачи» видит только свой пункт; склад и пункт не заходят в
  разделы друг друга.

Нужен PostgreSQL (SAVDEX_PARITY_PG_URL); проверки без базы — в начале.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import datetime, timedelta
from itertools import count
from typing import Any

import pytest

from savdex import access
from savdex.market import orders, warehouse

from .pg_admin import django, sql, журнал, нужна_база, свежая_база, сотрудник
from .test_market import (
    СКЛАД,
    _get_as,
    _json,
    _post,
    _компания,
    _продавец,
    _склад,
    _товар,
    _человек,
)
from .test_market_orders import (
    _id,
    _manage,
    _python,
    _в_корзину,
    _до_выдачи,
    _оформить,
    _покупатель,
    _статус,
)
from .web_site import адрес

# ── Без базы ────────────────────────────────────────────────────────


def test_шаги_заказа_после_сборки_только_складом():
    # Кнопкой в карточке заказа — только «в сборку»
    assert orders.STAFF_STEPS == {
        orders.PAID: orders.ASSEMBLING,
        orders.CASH_ON_PICKUP: orders.ASSEMBLING,
    }
    # Из пункта: выдан или закрыт как невостребованный
    assert orders.TRANSITIONS[orders.READY] == {
        orders.ISSUED,
        orders.CANCELLED,
        orders.REFUND_PENDING,
    }
    # Покупатель сам заказ из пункта не отменяет
    assert orders.READY not in orders.CANCELLABLE


def test_код_выдачи():
    момент = "2026-11-23 10:00:00"
    код = warehouse.pickup_code(7, момент)

    assert re.fullmatch(r"[0-9]{6}", код)
    # Тот же код из времени прихода, прочитанного из базы
    assert warehouse.pickup_code(7, datetime(2026, 11, 23, 10, 0, 0)) == код
    # Отпечаток зависит от заказа: чужой код к чужому заказу не подойдёт
    assert warehouse._code_hash(7, код) != warehouse._code_hash(8, код)
    assert код not in warehouse._code_hash(7, код)
    # Покупатель видит код только пока заказ ждёт в пункте
    заказ = {"id": 7, "status": orders.READY, "ready_at": момент}
    assert warehouse.code_of(заказ) == код
    assert warehouse.code_of({**заказ, "status": orders.ISSUED}) is None
    assert warehouse.code_of({**заказ, "ready_at": None}) is None


def test_заберите_до(monkeypatch):
    # Дни ожидания — настройка из базы; здесь — без базы
    monkeypatch.setattr(warehouse, "unclaimed_days", lambda: 7)
    пришёл = datetime(2026, 11, 23, 10, 0, 0)
    заказ = {"id": 7, "status": orders.READY, "ready_at": пришёл}

    # Срок — время прихода плюс дни ожидания; только пока заказ в пункте
    assert warehouse.pickup_until(заказ) == пришёл + timedelta(days=warehouse.unclaimed_days())
    assert warehouse.pickup_until({**заказ, "status": orders.ISSUED}) is None
    assert warehouse.pickup_until({**заказ, "ready_at": None}) is None
    # В уведомлении — день по Ташкенту (UTC+5): 23.11 10:00 UTC — срок
    # 30.11 15:00 там, заказ ждёт до ночной задачи 01.12 00:30
    assert warehouse._until_text(datetime(2026, 11, 23, 10, 0, 0)) == "30.11"
    # 23.11 20:00 UTC — срок 01.12 01:00 по Ташкенту: закроется 02.12 00:30
    assert warehouse._until_text(datetime(2026, 11, 23, 20, 0, 0)) == "01.12"
    # 23.11 19:10 UTC — срок 01.12 00:10: задача закроет его в ту же ночь
    # в 00:30, последний день — 30.11
    assert warehouse._until_text(datetime(2026, 11, 23, 19, 10, 0)) == "30.11"


def test_ручные_движения_до_базы():
    for kind, amount, why in (
        ("receipt", 1, "приёмка руками"),
        ("issue", 1, "выдача руками"),
        ("writeoff", 1, ""),
        ("writeoff", -1, "разбили при выгрузке"),
        ("adjust", 0, "инвентаризация"),
    ):
        with pytest.raises(warehouse.WarehouseError):
            warehouse.manual_move(1, 1, kind, amount, why, actor_user_id=1)


def test_нет_товара_под_заказ_понятный_отказ(monkeypatch):
    """Остатка на складе не хватило при выдаче — сотруднику пункта текст, а не 500."""
    from types import SimpleNamespace

    from savdex.adminsite import site
    from savdex.market import warehouse_admin
    from savdex.market.models import PointOrder

    раздел = site._registry[PointOrder]

    def нехватка(*a: Any, **k: Any) -> str:
        raise orders.WriteOffError("нет остатка")

    monkeypatch.setattr(warehouse_admin, "_admin_of", lambda request: SimpleNamespace(id=1))
    monkeypatch.setattr(warehouse_admin.warehouse, "issue", нехватка)
    запрос: Any = SimpleNamespace(POST={"code": "123456"}, META={})

    with pytest.raises(warehouse.WarehouseError, match="нет товара"):
        раздел.act(запрос, SimpleNamespace(pk=1, number="ABCDEFGH23"), "issue")


def test_роль_пункта_выдачи():
    assert set(access.abilities_for("pickup_point")) == {
        f"market_pickup.{a}" for a in ("view", "create", "edit", "moderate")
    }
    склад = set(access.abilities_for("warehouse"))
    assert not {a for a in склад if a.startswith("market_pickup.")}


# ── Данные ──────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def сайт() -> Iterator[str]:
    sql(
        "do $$ begin if not exists (select from pg_roles where rolname = 'savdex_django') "
        "then create role savdex_django; end if; end $$"
    )
    свежая_база()

    with адрес() as root:
        yield root


_номер = count(1)

ЦЕНА = 50_000


def _staff(role: str, email: str) -> int:
    return _id_sql(
        "insert into users (name, email, password, is_admin, admin_role, status, "
        "created_at, updated_at) values (%s, %s, 'x', true, %s, 'active', now(), now()) "
        "returning id",
        [f"Сотрудник {email}", email, role],
    )


def _id_sql(query: str, params: list[Any]) -> int:
    [(pk,)] = sql(query, params)

    return int(pk)


@pytest.fixture(scope="module")
def место(сайт) -> dict[str, Any]:
    """Склад и пункт со своими сотрудниками, чужой склад и чужой пункт."""
    склад = _склад()
    чужой_склад = _id_sql(
        "insert into market_warehouses (code, name, address) "
        "values ('other-sklad', 'Другой склад', 'Самарканд') returning id",
        [],
    )
    пункт = _id_sql(
        "insert into market_pickup_points (code, name, address, hours) "
        "values ('chilonzor', 'ПВЗ Чиланзар', 'Ташкент, Чиланзар', 'Пн–Сб 9:00–20:00') "
        "returning id",
        [],
    )
    чужой_пункт = _id_sql(
        "insert into market_pickup_points (code, name, address) "
        "values ('yunusobod', 'ПВЗ Юнусобод', 'Ташкент, Юнусобод') returning id",
        [],
    )
    кладовщик = сотрудник("warehouse")
    чужой_кладовщик = _staff("warehouse", "warehouse-other@savdex.uz")
    выдающий = сотрудник("pickup_point")
    чужой_выдающий = _staff("pickup_point", "pickup-other@savdex.uz")
    sql(
        "insert into market_warehouse_staff (warehouse_id, user_id) values (%s, %s), (%s, %s)",
        [склад, кладовщик, чужой_склад, чужой_кладовщик],
    )
    sql(
        "insert into market_pickup_point_staff (pickup_point_id, user_id) "
        "values (%s, %s), (%s, %s)",
        [пункт, выдающий, чужой_пункт, чужой_выдающий],
    )

    return {
        "склад": склад,
        "чужой_склад": чужой_склад,
        "пункт": пункт,
        "чужой_пункт": чужой_пункт,
        "кладовщик": кладовщик,
        "чужой_кладовщик": чужой_кладовщик,
        "выдающий": выдающий,
        "чужой_выдающий": чужой_выдающий,
        "админ": сотрудник("admin"),
        # Раздел пункта из администраторов открыт только суперадмину
        "старший": _staff("superadmin", "superadmin-point@savdex.uz"),
    }


def _продавец_и_товар(stock: int = 0) -> dict[str, Any]:
    n = next(_номер)
    компания = _компания(f"Склад Тест {n}", f"stock-test-{n}")
    продавец = _продавец(компания)
    товар, вариант = _товар(продавец, "toys", f"Робот {n}", f"robot-{n}", price=ЦЕНА, stock=stock)

    return {
        "продавец": продавец,
        "товар": товар,
        "вариант": вариант,
        "владелец": _человек(f"owner{n}@stock.example", компания),
    }


def _остатки(вариант: int) -> tuple[int, int, int]:
    """(остаток варианта, резерв, на складах)."""
    [(stock, reserved, на_складах)] = sql(
        "select v.stock, v.reserved, coalesce((select sum(s.quantity) from "
        "market_warehouse_stock s where s.variant_id = v.id), 0) "
        "from market_product_variants v where v.id = %s",
        [вариант],
    )

    return int(stock), int(reserved), int(на_складах)


def _склады_сходятся() -> None:
    """Для каждого варианта: сумма по складам = stock варианта (проверка Нозима)."""
    assert sql(
        "select count(*) from market_product_variants v where v.stock <> coalesce(("
        "select sum(s.quantity) from market_warehouse_stock s where s.variant_id = v.id), 0)"
    ) == [(0,)]


def _действие(uid: int, адрес_записи: str, **поля: Any) -> dict[str, Any]:
    """POST действия в карточке (…/act/) и карточка после него."""
    _, ответ, страница = django(
        uid,
        ("post", адрес_записи + "act/", {k: str(v) for k, v in поля.items()}),
        ("get", адрес_записи + "change/", None),
    )

    return {"status": ответ["status"], "body": страница["body"], "page": страница["status"]}


# ── Поставки ────────────────────────────────────────────────────────


@нужна_база
def test_поставка_приёмка_и_отказ(сайт, место):
    мой = _продавец_и_товар()
    чужой = _продавец_и_товар()
    создать = "/market/api/me/supplies/create"

    # Чужой товар и неизвестный склад — 422, ничего не заведено
    for тело, поле in (
        ({"warehouse": СКЛАД, "items": [{"variantId": чужой["вариант"], "quantity": 5}]}, "items"),
        (
            {"warehouse": "net-sklada", "items": [{"variantId": мой["вариант"], "quantity": 5}]},
            "warehouse",
        ),
        ({"warehouse": СКЛАД, "items": [{"variantId": мой["вариант"], "quantity": 0}]}, "items"),
        ({"warehouse": СКЛАД, "items": []}, "items"),
    ):
        ответ = _post(сайт, создать, мой["владелец"], тело)
        assert ответ["status"] == 422, ответ["body"]
        assert поле in _json(ответ)["errors"]

    assert sql("select count(*) from market_supplies where seller_id = %s", [мой["продавец"]]) == [
        (0,)
    ]

    ответ = _post(
        сайт,
        создать,
        мой["владелец"],
        {
            "warehouse": СКЛАД,
            "note": "Привезём утром",
            "items": [{"variantId": мой["вариант"], "quantity": 10}],
            "submit": True,
        },
    )
    assert ответ["status"] == 201, ответ["body"]
    поставка = _json(ответ)["supply"]
    assert поставка["status"]["code"] == "submitted" and поставка["canCancel"]
    number = поставка["number"]
    [(pk,)] = sql("select id from market_supplies where number = %s", [number])

    # Чужому продавцу её не видно
    assert _get_as(сайт, f"/market/api/me/supplies/{number}", чужой["владелец"])["status"] == 404
    assert _json(_get_as(сайт, "/market/api/me/supplies", чужой["владелец"]))["supplies"] == []

    карточка = f"/py/admin/market/supply/{pk}/"
    # Чужой склад поставку не видит и принять не может
    _, чужая = django(место["чужой_кладовщик"], ("get", карточка + "change/", None))
    assert "Принять поставку" not in чужая["body"]
    _, мимо = django(место["чужой_кладовщик"], ("post", карточка + "act/", {"do": "receive"}))
    assert мимо["status"] == 403

    _, своя = django(место["кладовщик"], ("get", карточка + "change/", None))
    assert своя["status"] == 200 and "Принять поставку" in своя["body"]
    [(строка,)] = sql("select id from market_supply_items where supply_id = %s", [pk])

    # Меньше нуля — отказ, ничего не записано
    минус = _действие(
        место["кладовщик"],
        карточка,
        do="receive",
        **{f"accepted_{строка}": -1, f"defect_{строка}": 0},
    )
    assert "не меньше нуля" in минус["body"]
    assert _остатки(мой["вариант"]) == (0, 0, 0)

    # Пришло больше заявленного — принимаем факт (решение 23.11, №2)
    принято = _действие(
        место["кладовщик"],
        карточка,
        do="receive",
        **{f"accepted_{строка}": 11, f"defect_{строка}": 2},
    )
    assert "принята: 11 шт." in принято["body"]
    assert _остатки(мой["вариант"]) == (11, 0, 11)
    assert sql(
        "select kind, grade, quantity, actor_user_id from market_stock_movements "
        "where supply_item_id = %s order by id",
        [строка],
    ) == [("receipt", "good", 11, место["кладовщик"]), ("receipt", "defect", 2, место["кладовщик"])]
    # Брак — отдельным остатком, к продаже не идёт
    assert sql(
        "select quantity from market_warehouse_defects where variant_id = %s", [мой["вариант"]]
    ) == [(2,)]
    assert журнал("received")["subject_label"] == number
    # Второй раз — «уже недоступно», остаток тот же
    повтор = _действие(
        место["кладовщик"],
        карточка,
        do="receive",
        **{f"accepted_{строка}": 8, f"defect_{строка}": 0},
    )
    assert "уже недоступно" in повтор["body"] and _остатки(мой["вариант"]) == (11, 0, 11)

    # Принятую продавец уже не отменит
    assert _post(сайт, f"/market/api/me/supplies/{number}/cancel", мой["владелец"])["status"] == 409
    итог = _json(_get_as(сайт, f"/market/api/me/supplies/{number}", мой["владелец"]))["supply"]
    assert итог["items"][0] | {"title": None, "options": None} == {
        "variantId": мой["вариант"],
        "title": None,
        "options": None,
        "declared": 10,
        "accepted": 11,
        "defect": 2,
    }

    # Черновик: отменить можно; отправленную — отказ складом с причиной
    черновик = _json(
        _post(
            сайт,
            создать,
            мой["владелец"],
            {"warehouse": СКЛАД, "items": [{"variantId": мой["вариант"], "quantity": 3}]},
        )
    )["supply"]["number"]
    assert (
        _post(сайт, f"/market/api/me/supplies/{черновик}/cancel", мой["владелец"])["status"] == 200
    )
    assert (
        _post(сайт, f"/market/api/me/supplies/{черновик}/submit", мой["владелец"])["status"] == 409
    )

    второй = _json(
        _post(
            сайт,
            создать,
            мой["владелец"],
            {"warehouse": СКЛАД, "items": [{"variantId": мой["вариант"], "quantity": 3}]},
        )
    )["supply"]["number"]
    # До приёмки поставку можно изменить: количество и новые строки; убрать строку — нет
    _, другой_вариант = _товар(
        мой["продавец"], "toys", "Робот-2", f"robot-2-{второй.lower()}", price=ЦЕНА, stock=0
    )
    правка = f"/market/api/me/supplies/{второй}"
    изменена = _post(
        сайт,
        правка,
        мой["владелец"],
        {
            "note": "Две коробки",
            "items": [
                {"variantId": мой["вариант"], "quantity": 4},
                {"variantId": другой_вариант, "quantity": 2},
            ],
        },
    )
    assert изменена["status"] == 200, изменена["body"]
    assert [(i["variantId"], i["declared"]) for i in _json(изменена)["supply"]["items"]] == [
        (мой["вариант"], 4),
        (другой_вариант, 2),
    ]
    # Строку, которой нет в списке, правка до приёмки удаляет (схема, этап 2б)
    убрана = _post(
        сайт, правка, мой["владелец"], {"items": [{"variantId": другой_вариант, "quantity": 2}]}
    )
    assert убрана["status"] == 200, убрана["body"]
    assert [i["variantId"] for i in _json(убрана)["supply"]["items"]] == [другой_вариант]
    assert _post(сайт, f"/market/api/me/supplies/{второй}/submit", мой["владелец"])["status"] == 200
    [(второй_pk,)] = sql("select id from market_supplies where number = %s", [второй])
    коротко = _действие(
        место["кладовщик"], f"/py/admin/market/supply/{второй_pk}/", do="reject", reason="брак"
    )
    assert "не короче" in коротко["body"]
    _действие(
        место["кладовщик"],
        f"/py/admin/market/supply/{второй_pk}/",
        do="reject",
        reason="Нет маркировки на коробках",
    )
    отказ = _json(_get_as(сайт, f"/market/api/me/supplies/{второй}", мой["владелец"]))["supply"]
    assert отказ["status"]["code"] == "rejected"
    assert отказ["rejectReason"] == "Нет маркировки на коробках"
    assert _остатки(мой["вариант"]) == (11, 0, 11)
    _склады_сходятся()


# ── Отгрузка и выдача по коду ───────────────────────────────────────


def _заказ(сайт: str, вариант: int, штук: int = 1, method: str = "cash") -> tuple[int, str, int]:
    покупатель = _покупатель()
    _в_корзину(покупатель, вариант, штук)
    ответ = _оформить(сайт, покупатель, ЦЕНА * штук, method=method)
    assert ответ["status"] == 201, ответ["body"]
    number = _json(ответ)["order"]["number"]

    return покупатель, number, _id(number)


@нужна_база
def test_отгрузка_и_выдача_по_коду(сайт, место):
    данные = _продавец_и_товар(stock=10)
    покупатель, number, pk = _заказ(сайт, данные["вариант"], 2)
    assert _остатки(данные["вариант"]) == (10, 2, 10)

    # Отгрузить можно только собранный заказ
    _, добавить, _ = django(
        место["кладовщик"],
        (
            "post",
            "/py/admin/market/shipment/add/",
            {"warehouse": str(место["склад"]), "pickup_point": str(место["пункт"])},
        ),
        ("get", "/py/admin/market/shipment/", None),
    )
    assert добавить["status"] == 200 and "Отправлять нечего" in добавить["body"]

    _, в_сборку = django(
        место["кладовщик"],
        (
            "post",
            f"/py/admin/market/order/{pk}/decide/",
            {"decision": "to:cash_on_pickup:assembling"},
        ),
    )
    assert в_сборку["status"] == 302 and _статус(number) == "assembling"
    # «Собирается» в партию не идёт — только «собран» с числом мест
    _, рано = django(
        место["кладовщик"],
        (
            "post",
            "/py/admin/market/shipment/add/",
            {"warehouse": str(место["склад"]), "pickup_point": str(место["пункт"])},
        ),
    )
    assert рано["status"] == 200 and "Отправлять нечего" in рано["body"]
    _, собран = django(
        место["кладовщик"],
        (
            "post",
            f"/py/admin/market/order/{pk}/decide/",
            {"decision": "assemble:assembling:assembled", "note": "2 коробки"},
        ),
    )
    assert собран["status"] == 302 and _статус(number) == "assembled"
    assert sql("select places, assembled_by from market_orders where id = %s", [pk]) == [
        (2, место["кладовщик"])
    ]

    _, создана = django(
        место["кладовщик"],
        (
            "post",
            "/py/admin/market/shipment/add/",
            {"warehouse": str(место["склад"]), "pickup_point": str(место["пункт"])},
        ),
    )
    assert создана["status"] == 302, создана["body"][:2000]
    [(отгрузка, отгрузка_номер)] = sql(
        "select s.id, s.number from market_shipments s join market_shipment_orders so "
        "on so.shipment_id = s.id where so.order_id = %s",
        [pk],
    )
    склад_отгрузки = f"/py/admin/market/shipment/{отгрузка}/"
    пункт_отгрузки = f"/py/admin/market/pointshipment/{отгрузка}/"
    assert журнал("created")["subject_label"] == отгрузка_номер

    # Принять в пункте до отправки нельзя; отправляет склад, не пункт. Действия
    # пункта в админке — у суперадмина: сотруднику пункта здесь только
    # просмотр (test_сотрудник_пункта_в_админке_только_смотрит)
    assert "уже недоступно" in _действие(место["старший"], пункт_отгрузки, do="deliver")["body"]
    assert "уже недоступно" in _действие(место["старший"], пункт_отгрузки, do="ship")["body"]
    assert "уехала: заказов 1" in _действие(место["кладовщик"], склад_отгрузки, do="ship")["body"]
    assert _статус(number) == "in_transit"
    # Склад сам у себя приёмку в пункте не отмечает; чужой пункт отгрузку не видит
    assert "уже недоступно" in _действие(место["кладовщик"], склад_отгрузки, do="deliver")["body"]
    _, чужой = django(место["чужой_выдающий"], ("post", пункт_отгрузки + "act/", {"do": "deliver"}))
    assert чужой["status"] == 403 and _статус(number) == "in_transit"

    принята = _действие(место["старший"], пункт_отгрузки, do="deliver")
    assert "принята: заказов 1" in принята["body"]
    assert _статус(number) == "ready"
    # Остаток не тронут: товар наш, просто в пункте
    assert _остатки(данные["вариант"]) == (10, 2, 10)

    # Покупателю — уведомление без кода; код — в его заказе
    [(заголовок, текст)] = sql(
        "select title, body from user_notifications where user_id = %s and type = 'market' "
        "and title like %s",
        [покупатель, "%можно забрать%"],
    )
    assert number in заголовок and "ПВЗ Чиланзар" in текст and "Пн–Сб 9:00–20:00" in текст
    заказ = _json(_get_as(сайт, f"/market/api/orders/{number}", покупатель))["order"]
    код = заказ["pickupCode"]
    assert re.fullmatch(r"[0-9]{6}", код) and код not in текст
    assert заказ["pickupPoint"]["hours"] == "Пн–Сб 9:00–20:00" and заказ["readyAt"]
    # «Заберите до» — в заказе, в списке заказов и в уведомлении
    assert заказ["pickupUntil"] and заказ["pickupUntil"] > заказ["readyAt"]
    [в_списке] = [
        z
        for z in _json(_get_as(сайт, "/market/api/orders", покупатель))["orders"]
        if z["number"] == number
    ]
    assert в_списке["pickupUntil"] == заказ["pickupUntil"]
    assert "Заберите до" in текст
    # В базе — только отпечаток кода
    [(отпечаток,)] = sql("select pickup_code_hash from market_orders where id = %s", [pk])
    assert отпечаток and код not in отпечаток
    # Чужому заказ не виден, код — тоже
    assert _get_as(сайт, f"/market/api/orders/{number}", _покупатель())["status"] == 404

    карточка = f"/py/admin/market/pointorder/{pk}/"
    _, страница = django(место["старший"], ("get", карточка + "change/", None))
    assert "Выдать заказ" in страница["body"] and "100 000 сум" in страница["body"]
    # Имени покупателя пункт не видит
    [(имя,)] = sql("select name from users where id = %s", [покупатель])
    assert имя not in страница["body"]
    assert код not in страница["body"]
    # Чужой пункт заказ не видит
    _, мимо = django(место["чужой_выдающий"], ("post", карточка + "act/", {"do": "issue"}))
    assert мимо["status"] == 403

    неверный = "000000" if код != "000000" else "111111"

    for попытка in range(1, warehouse.CODE_ATTEMPTS):
        ответ = _действие(место["старший"], карточка, do="issue", code=неверный)
        assert "Код неверный" in ответ["body"]
        assert sql(
            "select status, pickup_code_attempts from market_orders where id = %s", [pk]
        ) == [("ready", попытка)]

    закрыт = _действие(место["старший"], карточка, do="issue", code=неверный)
    assert "на паузе" in закрыт["body"]
    # Пока закрыто — и верный код не проходит; каждая неудача — в журнале
    assert "на паузе" in _действие(место["старший"], карточка, do="issue", code=код)["body"]
    assert _статус(number) == "ready"
    assert sql(
        "select count(*) from admin_actions where action = 'pickup_code_failed' "
        "and subject_label = %s",
        [number],
    ) == [(warehouse.CODE_ATTEMPTS + 1,)]
    assert код not in str(sql("select note, changes from admin_actions"))

    # Раньше конца паузы открывает администратор — с причиной; склад и пункт — нет
    заказ_в_админке = f"/py/admin/market/order/{pk}/"
    _, у_склада = django(место["кладовщик"], ("get", заказ_в_админке + "change/", None))
    assert "Открыть ввод кода" not in у_склада["body"]
    _, без_причины, открыт = django(
        место["админ"],
        ("post", заказ_в_админке + "decide/", {"decision": "unlock:ready", "note": "ок"}),
        (
            "post",
            заказ_в_админке + "decide/",
            {
                "decision": "unlock:ready",
                "note": "Позвонили покупателю, код подтвердил",
            },
        ),
    )
    assert без_причины["status"] == открыт["status"] == 302
    assert sql(
        "select pickup_code_attempts, pickup_code_locked_until from market_orders where id = %s",
        [pk],
    ) == [(0, None)]
    assert журнал("unblocked")["subject_label"] == number

    выдан = _действие(место["старший"], карточка, do="issue", code=f" {код[:3]} {код[3:]} ")
    assert f"Заказ {number} выдан" in выдан["body"]
    assert sql(
        "select status, issued_by, pickup_code_attempts, pickup_code_locked_until "
        "from market_orders where id = %s",
        [pk],
    ) == [("issued", место["старший"], 0, None)]
    # Резерв снят, остаток — движением «issue» со склада отгрузки
    assert _остатки(данные["вариант"]) == (8, 0, 8)
    assert sql(
        "select warehouse_id, kind, quantity, actor_user_id from market_stock_movements "
        "where order_id = %s",
        [pk],
    ) == [(место["склад"], "issue", -2, место["старший"])]
    assert sql("select sold_count from market_products where id = %s", [данные["товар"]]) == [(2,)]
    assert sql(
        "select sum(amount) from market_ledger where order_id = %s and account = 'cash_collected'",
        [pk],
    ) == [(ЦЕНА * 2 * 100,)]
    assert журнал("status_changed")["section"] == "market_pickup"
    # Повтор — «уже недоступно», второй раз не списывает
    assert "уже недоступно" in _действие(место["старший"], карточка, do="issue", code=код)["body"]
    assert _остатки(данные["вариант"]) == (8, 0, 8)
    _склады_сходятся()


@нужна_база
def test_склад_ведёт_в_админке_только_свои_заказы(сайт, место):
    """Шаги сборки в админке — по тому же условию, что на экране склада: свой склад."""
    данные = _продавец_и_товар(stock=3)
    _, number, pk = _заказ(сайт, данные["вариант"])
    карточка = f"/py/admin/market/order/{pk}/"

    def шаг(uid: int, решение: str) -> tuple[str, str]:
        """Карточка до шага и статус после него."""
        _, страница, ответ = django(
            uid,
            ("get", карточка + "change/", None),
            ("post", карточка + "decide/", {"decision": решение}),
        )
        assert (страница["status"], ответ["status"]) == (200, 302)

        return страница["body"], _статус(number)

    # Товар — на складе кладовщика: у чужого кнопки нет, шаг не проходит
    страница, статус = шаг(место["чужой_кладовщик"], "to:cash_on_pickup:assembling")
    assert "В сборку" not in страница and статус == "cash_on_pickup"
    страница, статус = шаг(место["кладовщик"], "to:cash_on_pickup:assembling")
    assert "В сборку" in страница and статус == "assembling"

    # Собирает тот склад, который начал
    страница, статус = шаг(место["чужой_кладовщик"], "assemble:assembling:assembled")
    assert "Собран (мест" not in страница and статус == "assembling"
    assert шаг(место["кладовщик"], "assemble:assembling:assembled")[1] == "assembled"

    # Администратору — любой заказ; заодно собранный не уедет в чужой проверке
    assert шаг(место["админ"], "cancel:assembled")[1] == "cancelled"


@нужна_база
def test_отменённый_в_сборке_не_уезжает(сайт, место):
    данные = _продавец_и_товар(stock=5)
    покупатель, number, pk = _заказ(сайт, данные["вариант"])
    _, второй_number, второй = _заказ(сайт, данные["вариант"])

    for заказ in (pk, второй):
        assert (
            _python(
                "from savdex.market import orders\n"
                f"print(orders.advance({заказ}, 'cash_on_pickup', "
                f"actor_user_id={место['кладовщик']}) and orders.assemble({заказ}, 1, "
                f"actor_user_id={место['кладовщик']}))"
            )
            == "True"
        )

    shipment = _python(
        "from savdex.market import warehouse\n"
        f"print(warehouse.shipment_create({место['склад']}, {место['пункт']}, 'to_point', "
        f"actor_user_id={место['кладовщик']})[0])"
    )
    # Покупатель отменил, пока собирали
    assert _post(сайт, f"/market/api/orders/{number}/cancel", покупатель)["status"] == 200
    уехала = _действие(место["кладовщик"], f"/py/admin/market/shipment/{shipment}/", do="ship")
    assert "уехала: заказов 1" in уехала["body"]
    assert _статус(number) == "cancelled" and _статус(второй_number) == "in_transit"
    assert sql(
        "select order_id from market_shipment_orders where shipment_id = %s", [int(shipment)]
    ) == [(второй,)]


# ── Невостребованные ────────────────────────────────────────────────


@нужна_база
def test_невостребованные_закрываются_и_едут_на_склад(сайт, место):
    данные = _продавец_и_товар(stock=5)
    _, наличными, при_получении = _заказ(сайт, данные["вариант"])
    _, картой_номер, картой = _заказ(сайт, данные["вариант"], method="card")
    assert (
        _python(
            f"from savdex.market import orders\nprint(orders.mark_paid({картой}, {ЦЕНА * 100}))"
        )
        == "True"
    )
    свежий_покупатель, свежий_номер, свежий = _заказ(сайт, данные["вариант"])

    for заказ in (при_получении, картой, свежий):
        _до_выдачи(заказ, место["кладовщик"], выдать=False)

    assert _остатки(данные["вариант"]) == (5, 3, 5)
    sql(
        "update market_orders set ready_at = ready_at - interval '8 days' where id = any(%s)",
        [[при_получении, картой]],
    )

    итог = _manage("market_unclaimed_orders")
    assert итог.returncode == 0, итог.stderr[-3000:]
    assert "заказов: 2." in итог.stdout
    assert _статус(наличными) == "cancelled" and _статус(картой_номер) == "refund_pending"
    assert _статус(свежий_номер) == "ready"
    # Резерв снят, остаток — на месте (товар в пункте, он наш)
    assert _остатки(данные["вариант"]) == (5, 1, 5)
    # Начисление продавцу — назад: по каждому счёту ноль, кроме долга покупателю картой
    assert sql(
        "select order_id, account, sum(amount) from market_ledger where order_id = any(%s) "
        "group by order_id, account having sum(amount) <> 0 order by order_id, account",
        [[при_получении, картой]],
    ) == [
        (картой, "gateway_clearing", ЦЕНА * 100),
        (картой, "refund_payable", -ЦЕНА * 100),
    ]
    [(причина,)] = sql("select cancel_reason from market_orders where id = %s", [при_получении])
    assert причина == "не забран за 7 дн."
    assert "заказов: 0." in _manage("market_unclaimed_orders").stdout

    # Обратно на склад: собирает и отправляет за пункт суперадмин (сотрудник
    # пункта — на своём экране), принимает склад
    _, создана = django(
        место["старший"],
        (
            "post",
            "/py/admin/market/pointshipment/add/",
            {"warehouse": str(место["склад"]), "pickup_point": str(место["пункт"])},
        ),
    )
    assert создана["status"] == 302, создана["body"][:2000]
    [(обратно,)] = sql(
        "select id from market_shipments where direction = 'to_warehouse' and pickup_point_id = %s",
        [место["пункт"]],
    )
    assert sorted(
        r[0]
        for r in sql(
            "select order_id from market_shipment_orders where shipment_id = %s", [обратно]
        )
    ) == sorted([при_получении, картой])
    assert (
        "уехала"
        in _действие(место["старший"], f"/py/admin/market/pointshipment/{обратно}/", do="ship")[
            "body"
        ]
    )
    assert (
        "принята"
        in _действие(место["кладовщик"], f"/py/admin/market/shipment/{обратно}/", do="deliver")[
            "body"
        ]
    )
    assert sql(
        "select count(*) from market_order_events where order_id = %s and note like %s",
        [при_получении, "%вернулся на склад%"],
    ) == [(1,)]
    assert _остатки(данные["вариант"]) == (5, 1, 5)
    # Свежий заказ по-прежнему выдаётся
    код = _json(_get_as(сайт, f"/market/api/orders/{свежий_номер}", свежий_покупатель))["order"][
        "pickupCode"
    ]
    assert (
        "выдан"
        in _действие(
            место["старший"], f"/py/admin/market/pointorder/{свежий}/", do="issue", code=код
        )["body"]
    )
    assert _остатки(данные["вариант"]) == (4, 0, 4)
    _склады_сходятся()


# ── Ручные движения и карточка товара ───────────────────────────────


@нужна_база
def test_списание_и_инвентаризация(сайт, место):
    данные = _продавец_и_товар(stock=4)
    _заказ(сайт, данные["вариант"])
    вариант = данные["вариант"]
    добавить = "/py/admin/market/stockmovement/add/"

    def движение(
        uid: int, kind: str, amount: int, why: str, store: int | None = None
    ) -> dict[str, Any]:
        _, ответ = django(
            uid,
            (
                "post",
                добавить,
                {
                    "warehouse": str(store or место["склад"]),
                    "variant_number": str(вариант),
                    "manual_kind": kind,
                    "amount": str(amount),
                    "why": why,
                },
            ),
        )

        return dict(ответ)

    # Руками — только инвентаризация и «в брак»; списание и вывоз — заявкой
    for вид in ("writeoff", "return_to_seller"):
        руками = движение(место["кладовщик"], вид, 1, "разбили при выгрузке")
        assert руками["status"] == 200 and _остатки(вариант) == (4, 1, 4)

    # Одна штука — под заказом: в брак — не больше трёх
    много = движение(место["кладовщик"], "to_defect", 4, "помяли при выгрузке")
    assert много["status"] == 200 and "Столько не списать" in много["body"]
    без_причины = движение(место["кладовщик"], "adjust", 1, " ")
    assert без_причины["status"] == 200
    # Чужой склад сотруднику не выбрать
    чужой = движение(место["чужой_кладовщик"], "adjust", 1, "нашли при пересчёте")
    assert чужой["status"] == 200 and _остатки(вариант) == (4, 1, 4)

    assert движение(место["кладовщик"], "adjust", 3, "нашли при пересчёте")["status"] == 302
    assert движение(место["кладовщик"], "adjust", -2, "недостача при пересчёте")["status"] == 302
    assert движение(место["кладовщик"], "to_defect", 1, "помяли при выгрузке")["status"] == 302
    assert _остатки(вариант) == (4, 1, 4)
    assert sql(
        "select quantity from market_warehouse_defects where variant_id = %s", [вариант]
    ) == [(1,)]

    # Списание — заявкой: склад подаёт, администратор (не автор) подтверждает
    _, подана = django(
        место["кладовщик"],
        (
            "post",
            "/py/admin/market/writeoff/add/",
            {
                "warehouse": str(место["склад"]),
                "variant_number": str(вариант),
                "grade_choice": "defect",
                "amount": "1",
                "why": "брак: разбит корпус",
            },
        ),
    )
    assert подана["status"] == 302, подана["body"][:2000]
    [(заявка,)] = sql("select id from market_writeoffs where variant_id = %s", [вариант])
    карточка_заявки = f"/py/admin/market/writeoff/{заявка}/"
    # Автор сам не подтверждает — ни кнопкой, ни в обход
    assert "уже недоступно" in _действие(место["кладовщик"], карточка_заявки, do="approve")["body"]
    assert sql("select status from market_writeoffs where id = %s", [заявка]) == [("requested",)]
    _, страница = django(место["админ"], ("get", карточка_заявки + "change/", None))
    assert "Подтвердить списание" in страница["body"]
    assert "списано" in _действие(место["админ"], карточка_заявки, do="approve")["body"]
    assert sql("select status, decided_by from market_writeoffs where id = %s", [заявка]) == [
        ("approved", место["админ"])
    ]
    # Брак списан, годное не тронуто
    assert sql(
        "select quantity from market_warehouse_defects where variant_id = %s", [вариант]
    ) == [(0,)]
    assert _остатки(вариант) == (4, 1, 4)
    assert sql(
        "select kind, grade, quantity, reason from market_stock_movements where variant_id = %s "
        "and kind <> 'receipt' order by id",
        [вариант],
    ) == [
        ("adjust", "good", 3, "нашли при пересчёте"),
        ("adjust", "good", -2, "недостача при пересчёте"),
        ("to_defect", "defect", 1, "помяли при выгрузке"),
        ("writeoff", "defect", -1, None),
    ]
    assert журнал("approved")["subject_type"] == "Savdex\\Market\\Writeoff"
    _склады_сходятся()

    # В карточке товара остаток — только смотреть: POST его не меняет
    _, карточка = django(
        _сотрудник_market(), ("get", f"/py/admin/market/product/{данные['товар']}/change/", None)
    )
    assert карточка["status"] == 200 and 'name="variants-0-stock"' not in карточка["body"]


def _сотрудник_market() -> int:
    from .test_market import _сотрудник

    return _сотрудник("moderator")


# ── Разделы ролей ───────────────────────────────────────────────────


@нужна_база
def test_склад_и_пункт_в_своих_разделах(сайт, место):
    for uid, закрыто in (
        (
            место["выдающий"],
            (
                "/py/admin/market/order/",
                "/py/admin/market/supply/",
                "/py/admin/market/shipment/",
                "/py/admin/market/stockmovement/",
            ),
        ),
        (место["кладовщик"], ("/py/admin/market/pointorder/", "/py/admin/market/pointshipment/")),
    ):
        ответы = django(uid, *(("get", путь, None) for путь in закрыто))[1:]
        assert [о["status"] for о in ответы] == [403] * len(закрыто)

    ответы = django(
        место["выдающий"],
        ("get", "/py/admin/market/pointorder/", None),
        ("get", "/py/admin/market/pointshipment/", None),
    )[1:]
    assert [о["status"] for о in ответы] == [200, 200]


def _пункт_заказа(pk: int) -> int:
    [(номер,)] = sql("select pickup_point_id from market_orders where id = %s", [pk])

    return int(номер)


@нужна_база
def test_отбор_только_по_видимым_полям(сайт, место):
    """Чего роль не видит в списке и карточке, по тому в адресе списка не отбирают."""
    данные = _продавец_и_товар(stock=3)
    _, number, pk = _заказ(сайт, данные["вариант"])
    _до_выдачи(pk, место["кладовщик"], выдать=False)
    заказы = "/py/admin/market/order/"
    пункт = "/py/admin/market/pointorder/"
    суммы = ("total__gte=1", "items_total__gte=1", "delivery_total=0", "commission_total__gte=0")

    for uid, раздел, отборы in (
        (сотрудник("support"), заказы, суммы),
        (место["кладовщик"], заказы, суммы),
        (
            место["выдающий"],
            пункт,
            (
                *суммы,
                "buyer_user_id__gte=1",
                "paid_at__isnull=True",
                "cancel_reason__isnull=True",
                "cash_reconciled_ref__isnull=True",
                "cash_reconciled_by__isnull=True",
                "pickup_code_attempts=0",
                "created_at__gte=2020-01-01",
            ),
        ),
    ):
        открыто, по_номеру, *закрыто = django(
            uid,
            ("get", раздел, None),
            ("get", f"{раздел}?number={number}", None),
            *(("get", f"{раздел}?{отбор}", None) for отбор in отборы),
        )[1:]
        assert number in открыто["body"] and number in по_номеру["body"]

        for отбор, ответ in zip(отборы, закрыто, strict=True):
            assert number not in ответ["body"], (раздел, отбор)

    # По видимому пункт отбирает: номер, статус, пункт, оплата, даты
    for ответ in django(
        место["выдающий"],
        *(
            ("get", f"{пункт}?{отбор}&number={number}", None)
            for отбор in (
                "status=ready",
                "pickup_point__id__exact=" + str(_пункт_заказа(pk)),
                "ready_at__isnull=False",
                "issued_at__isnull=True",
                "issued_by__isnull=True",
            )
        ),
    )[1:]:
        assert number in ответ["body"]

    # Администратор суммы видит — и отбирает по ним как раньше
    есть, нет = django(
        место["админ"],
        ("get", f"{заказы}?total__gte=1&number={number}", None),
        ("get", f"{заказы}?total__lt=1&number={number}", None),
    )[1:]
    assert есть["status"] == 200 and f"/{pk}/change/" in есть["body"]
    assert нет["status"] == 200 and f"/{pk}/change/" not in нет["body"]


@нужна_база
def test_сотрудник_пункта_в_админке_только_смотрит(сайт, место):
    """
    Действия сотрудника пункта — только на экране пункта; в админке своё он
    видит, но кнопок нет, а отправленная форма ничего не меняет: подсказка с
    адресом экрана. Суперадмину, который видит все места, кнопки остаются.
    """
    данные = _продавец_и_товар(stock=3)
    _, едет_номер, едет = _заказ(сайт, данные["вариант"])
    покупатель, ждёт_номер, ждёт = _заказ(сайт, данные["вариант"])
    _до_выдачи(ждёт, место["кладовщик"], выдать=False)
    assert (
        _python(
            "from savdex.market import orders, warehouse\n"
            f"pk, uid = {едет}, {место['кладовщик']}\n"
            "assert orders.advance(pk, 'cash_on_pickup', actor_user_id=uid)\n"
            "assert orders.assemble(pk, 1, actor_user_id=uid)\n"
            f"sid, _, _ = warehouse.shipment_create({место['склад']}, {место['пункт']}, "
            "'to_point', actor_user_id=uid, only=[pk])\n"
            "warehouse.shipment_ship(sid, actor_user_id=uid)\n"
            "print('ok')"
        )
        == "ok"
    )
    [(отгрузка,)] = sql(
        "select shipment_id from market_shipment_orders where order_id = %s", [едет]
    )
    код = _json(_get_as(сайт, f"/market/api/orders/{ждёт_номер}", покупатель))["order"][
        "pickupCode"
    ]
    заказ, партия = (
        f"/py/admin/market/pointorder/{ждёт}/",
        f"/py/admin/market/pointshipment/{отгрузка}/",
    )
    действий = sql("select count(*) from admin_actions")

    # Смотреть — можно, кнопок нет, адрес экрана — на карточке и в списке
    страницы = django(
        место["выдающий"],
        ("get", заказ + "change/", None),
        ("get", партия + "change/", None),
        ("get", "/py/admin/market/pointorder/", None),
        ("get", "/py/admin/market/pointshipment/", None),
    )[1:]

    for страница in страницы:
        assert страница["status"] == 200
        assert "только просмотр" in страница["body"] and "/market/point" in страница["body"]
        assert 'name="do"' not in страница["body"]

    # Отправленная форма ничего не делает
    for адрес_записи, поля in (
        (заказ, {"do": "issue", "code": код}),
        (заказ, {"do": "refuse"}),
        (партия, {"do": "deliver"}),
    ):
        ответ = _действие(место["выдающий"], адрес_записи, **поля)
        assert ответ["status"] == 302 and "только просмотр" in ответ["body"]

    _, новая_форма, новая = django(
        место["выдающий"],
        ("get", "/py/admin/market/pointshipment/add/", None),
        (
            "post",
            "/py/admin/market/pointshipment/add/",
            {"warehouse": str(место["склад"]), "pickup_point": str(место["пункт"])},
        ),
    )
    assert новая_форма["status"] == новая["status"] == 403
    assert (_статус(едет_номер), _статус(ждёт_номер)) == ("in_transit", "ready")
    assert sql("select count(*) from admin_actions") == действий

    # Суперадмин, который видит все места, — как раньше
    _, у_админа, партия_у_админа = django(
        место["старший"], ("get", заказ + "change/", None), ("get", партия + "change/", None)
    )
    assert "Выдать заказ" in у_админа["body"] and "только просмотр" not in у_админа["body"]
    assert "Отгрузку приняли" in партия_у_админа["body"]


@нужна_база
def test_отказ_при_получении(сайт, место):
    данные = _продавец_и_товар(stock=3)
    _, number, pk = _заказ(сайт, данные["вариант"])
    _до_выдачи(pk, место["кладовщик"], выдать=False)
    карточка = f"/py/admin/market/pointorder/{pk}/"

    отказ = _действие(место["старший"], карточка, do="refuse")
    assert "отказ при получении" in отказ["body"]
    assert _статус(number) == "cancelled"
    assert sql("select cancel_reason from market_orders where id = %s", [pk]) == [
        ("отказ при получении",)
    ]
    # Резерв снят, остаток — на месте: товар поедет на склад с невостребованными
    assert _остатки(данные["вариант"]) == (3, 0, 3)
    assert журнал("cancelled")["section"] == "market_pickup"
    assert "уже недоступно" in _действие(место["старший"], карточка, do="refuse")["body"]
