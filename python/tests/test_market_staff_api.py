"""
Адреса экранов склада и пункта выдачи — /market/api/warehouse/… и
/market/api/point/… (savdex/market/staff_api.py; контракт —
resources/js/market/staff/contract.ts, права — docs/marketplace.md,
«Экраны склада и пункта — контракт»):

- без входа — 401, без роли — 403, роль склада не открывает пункт и
  наоборот; строка «кто где работает» без роли доступа не даёт;
- чужой склад или пункт: чужой номер — тот же 404, что несуществующий;
  номер из тела, не входящий в партию или поставку, — 422;
- путь заказа целиком через адреса: сборка → партия → «уехала» → принята в
  пункте (проблемный заказ остаётся «в пути») → выдача по коду → наличные
  за день;
- ответ пункту — без имени покупателя и без кода; неверный код — 200 с
  ``result``; предел сотрудника считается по журналу действий в базе;
- отказ — только с причиной; невостребованные — возвратной партией на
  склад; брак при возврате пока не принимается (нужна схема).

Нужен PostgreSQL (SAVDEX_PARITY_PG_URL).
"""

from __future__ import annotations

from typing import Any

from savdex.market import warehouse

from .pg_admin import sql, журнал, нужна_база
from .test_market import _get, _get_as, _json, _post
from .test_market_orders import _статус
from .test_market_stock import (
    ЦЕНА,
    _staff,
    _заказ,
    _остатки,
    _продавец_и_товар,
    _склады_сходятся,
    место,  # noqa: F401 — фикстура модуля
    сайт,  # noqa: F401 — фикстура модуля
)

pytestmark = нужна_база

API = "/market/api/"


def _get_json(сайт: str, path: str, uid: int) -> tuple[int, Any]:  # noqa: F811
    ответ = _get_as(сайт, API + path, uid)

    return ответ["status"], _json(ответ) if ответ["body"].startswith(("{", "[")) else None


def _post_json(сайт: str, path: str, uid: int, body: Any = None) -> tuple[int, Any]:  # noqa: F811
    ответ = _post(сайт, API + path, uid, body or {})

    return ответ["status"], _json(ответ) if ответ["body"].startswith(("{", "[")) else None


def test_права(сайт, место):  # noqa: F811
    # Гость — 401 с адресом входа
    гость = _get(сайт, API + "warehouse/me")
    assert гость["status"] == 401 and "login" in _json(гость)

    # Покупатель без роли — 403; склад не открывает пункт, пункт — склад
    from .test_market_orders import _покупатель

    assert _get_json(сайт, "warehouse/me", _покупатель())[0] == 403
    assert _get_json(сайт, "point/me", место["кладовщик"])[0] == 403
    assert _get_json(сайт, "warehouse/me", место["выдающий"])[0] == 403

    # Роль есть, а места нет — 403; место есть, а роли нет — тоже 403
    без_места = _staff("warehouse", "warehouse-nowhere@savdex.uz")
    assert _get_json(сайт, "warehouse/me", без_места)[0] == 403
    уволенный = _staff("support", "ex-stock@savdex.uz")
    sql(
        "insert into market_warehouse_staff (warehouse_id, user_id) values (%s, %s)",
        [место["склад"], уволенный],
    )
    assert _get_json(сайт, "warehouse/me", уволенный)[0] == 403

    status, мой = _get_json(сайт, "warehouse/me", место["кладовщик"])
    assert status == 200 and мой["warehouse"]["code"] == "test-sklad"
    status, пункт = _get_json(сайт, "point/me", место["выдающий"])
    assert status == 200 and пункт["point"]["code"] == "chilonzor"
    assert пункт["point"]["hours"] == "Пн–Сб 9:00–20:00"


def test_поставка_через_адреса(сайт, место):  # noqa: F811
    данные = _продавец_и_товар()
    создана = _post(
        сайт,
        API + "me/supplies/create",
        данные["владелец"],
        {
            "warehouse": "test-sklad",
            "items": [{"variantId": данные["вариант"], "quantity": 6}],
            "submit": True,
        },
    )
    assert создана["status"] == 201, создана["body"]
    number = _json(создана)["supply"]["number"]

    status, список = _get_json(сайт, "warehouse/supplies", место["кладовщик"])
    assert status == 200
    поставка = next(s for s in список["supplies"] if s["number"] == number)
    assert поставка["status"]["code"] == "submitted" and поставка["seller"]["name"]
    [строка] = поставка["items"]

    # Чужой склад этой поставки не видит: тот же 404
    assert _get_json(сайт, "warehouse/supplies", место["чужой_кладовщик"])[1]["supplies"] == []
    assert (
        _post_json(
            сайт,
            f"warehouse/supplies/{number}/receive",
            место["чужой_кладовщик"],
            {"items": [{"itemId": строка["itemId"], "accepted": 6, "defect": 0}]},
        )[0]
        == 404
    )
    # Строка не этой поставки — отказ, ничего не записано
    status, ответ = _post_json(
        сайт,
        f"warehouse/supplies/{number}/receive",
        место["кладовщик"],
        {"items": [{"itemId": строка["itemId"] + 100000, "accepted": 6, "defect": 0}]},
    )
    assert status == 409 and "по каждой строке" in ответ["message"]
    assert _остатки(данные["вариант"]) == (0, 0, 0)

    status, ответ = _post_json(
        сайт,
        f"warehouse/supplies/{number}/receive",
        место["кладовщик"],
        {"items": [{"itemId": строка["itemId"], "accepted": 5, "defect": 1}]},
    )
    assert status == 200, ответ
    assert ответ["supply"]["status"]["code"] == "received"
    assert ответ["supply"]["items"][0] | {"title": None} == {
        "itemId": строка["itemId"],
        "variantId": данные["вариант"],
        "title": None,
        "options": "",
        "declared": 6,
        "accepted": 5,
        "defect": 1,
    }
    assert _остатки(данные["вариант"]) == (5, 0, 5)
    assert журнал("received")["subject_label"] == number

    status, остатки = _get_json(сайт, "warehouse/stock?q=Робот", место["кладовщик"])
    assert status == 200
    assert {
        "variantId": данные["вариант"],
        "quantity": 5,
        "reserved": 0,
        "defect": 0,
        "cell": None,
    }.items() <= next(r for r in остатки["stock"] if r["variantId"] == данные["вариант"]).items()
    _склады_сходятся()


def test_путь_заказа_через_адреса(сайт, место):  # noqa: F811
    данные = _продавец_и_товар(stock=5)
    покупатель, number, _ = _заказ(сайт, данные["вариант"], 2)
    _, второй_номер, второй = _заказ(сайт, данные["вариант"])

    # Сборка
    status, сборка = _get_json(сайт, "warehouse/picking", место["кладовщик"])
    assert status == 200 and number in [o["number"] for o in сборка["orders"]]
    for n in (number, второй_номер):
        status, ответ = _post_json(сайт, f"warehouse/picking/{n}/start", место["кладовщик"])
        assert status == 200 and ответ["order"]["status"]["code"] == "assembling"
    assert _post_json(сайт, f"warehouse/picking/{number}/start", место["кладовщик"])[0] == 409

    # Партия в пункт и отправка
    status, готово = _get_json(сайт, "warehouse/shipments/ready", место["кладовщик"])
    assert {"code": "chilonzor", "name": "ПВЗ Чиланзар", "orders": 2} in готово["points"]
    status, создана = _post_json(
        сайт, "warehouse/shipments/create", место["кладовщик"], {"pickupPoint": "chilonzor"}
    )
    assert status == 201, создана
    партия = создана["shipment"]["number"]
    assert создана["shipment"]["status"]["code"] == "draft"
    assert sorted(o["number"] for o in создана["shipment"]["orders"]) == sorted(
        [number, второй_номер]
    )
    # Чужой склад партию не отправит
    assert (
        _post_json(сайт, f"warehouse/shipments/{партия}/send", место["чужой_кладовщик"])[0] == 404
    )
    status, уехала = _post_json(сайт, f"warehouse/shipments/{партия}/send", место["кладовщик"])
    assert status == 200 and уехала["shipment"]["status"]["code"] == "sent"
    assert _статус(number) == "in_transit"

    # Пункт: чужой пункт партию не видит; проблемный заказ — только из партии
    assert _get_json(сайт, "point/batches", место["чужой_выдающий"])[1]["batches"] == []
    assert _post_json(сайт, f"point/batches/{партия}/accept", место["чужой_выдающий"])[0] == 404
    status, _ = _post_json(
        сайт,
        f"point/batches/{партия}/accept",
        место["выдающий"],
        {"problems": [{"order": "ZZZZZZZZZZ", "note": "нет"}]},
    )
    assert status == 422
    status, принята = _post_json(
        сайт,
        f"point/batches/{партия}/accept",
        место["выдающий"],
        {"problems": [{"order": второй_номер, "note": "коробка мокрая"}]},
    )
    assert status == 200, принята
    assert _статус(number) == "ready" and _статус(второй_номер) == "in_transit"
    проблемы = {o["number"]: o["problem"] for o in принята["batch"]["orders"]}
    assert проблемы == {number: None, второй_номер: "проблема при приёмке"}
    assert sql(
        "select count(*) from market_order_events where order_id = %s and note like %s",
        [второй, "%коробка мокрая%"],
    ) == [(1,)]

    # Заказ в пункте: без имени покупателя и без кода; сумма — к оплате наличными
    status, заказ = _get_json(сайт, f"point/orders/{number}", место["выдающий"])
    assert status == 200
    вид = заказ["order"]
    assert вид["toPay"] == ЦЕНА * 2 and вид["canIssue"] and вид["attemptsLeft"] == 5
    assert вид["until"] and вид["places"] is None
    [(имя,)] = sql("select name from users where id = %s", [покупатель])
    код = _json(_get_as(сайт, f"/market/api/orders/{number}", покупатель))["order"]["pickupCode"]
    тело = str(заказ)
    assert имя not in тело and код not in тело and "pickupCode" not in тело
    # Чужой пункт — 404, как несуществующий
    assert _get_json(сайт, f"point/orders/{number}", место["чужой_выдающий"])[0] == 404

    неверный = "000000" if код != "000000" else "111111"
    status, ответ = _post_json(
        сайт, f"point/orders/{number}/issue", место["выдающий"], {"code": неверный}
    )
    assert status == 200 and ответ["result"] == "wrong" and ответ["attemptsLeft"] == 4
    status, ответ = _post_json(
        сайт, f"point/orders/{number}/issue", место["выдающий"], {"code": код}
    )
    assert status == 200 and ответ["result"] == "issued", ответ
    assert _статус(number) == "issued" and _остатки(данные["вариант"]) == (3, 1, 3)
    assert (
        _post_json(сайт, f"point/orders/{number}/issue", место["выдающий"], {"code": код})[0] == 409
    )

    # Наличные за день
    status, касса = _get_json(сайт, "point/cash", место["выдающий"])
    assert status == 200 and касса["total"] == ЦЕНА * 2
    assert [o["number"] for o in касса["orders"]] == [number]
    _склады_сходятся()


def test_предел_сотрудника_по_журналу(сайт, место):  # noqa: F811
    """Предел неверных кодов сотрудника — по журналу действий: работает без файлового кэша."""
    from .test_market_orders import _до_выдачи

    данные = _продавец_и_товар(stock=2)
    _, number, pk = _заказ(сайт, данные["вариант"])
    _до_выдачи(pk, место["кладовщик"], выдать=False)
    сотрудник = _staff("pickup_point", "pickup-limit@savdex.uz")
    sql(
        "insert into market_pickup_point_staff (pickup_point_id, user_id) values (%s, %s)",
        [место["пункт"], сотрудник],
    )
    sql(
        "insert into admin_actions (user_id, user_name, action, section, created_at) "
        "select %s, 'x', 'pickup_code_failed', 'market_pickup', now() at time zone 'utc' "
        "from generate_series(1, %s)",
        [сотрудник, warehouse.STAFF_WRONG_PER_HOUR],
    )

    status, ответ = _post_json(сайт, f"point/orders/{number}/issue", сотрудник, {"code": "123456"})
    assert status == 200 and ответ["result"] == "staff_limit"
    # Попытка по заказу не засчитана, а сама неудача — в журнале
    assert sql("select pickup_code_attempts from market_orders where id = %s", [pk]) == [(0,)]
    assert sql(
        "select count(*) from admin_actions where user_id = %s and action = 'pickup_code_failed'",
        [сотрудник],
    ) == [(warehouse.STAFF_WRONG_PER_HOUR + 1,)]
    # Старые неудачи (больше часа назад) не считаются
    sql(
        "update admin_actions set created_at = created_at - interval '2 hours' where user_id = %s",
        [сотрудник],
    )
    status, ответ = _post_json(сайт, f"point/orders/{number}/issue", сотрудник, {"code": "123456"})
    assert ответ["result"] in ("wrong", "issued")


def test_отказ_и_возврат_на_склад(сайт, место):  # noqa: F811
    from .test_market_orders import _до_выдачи

    данные = _продавец_и_товар(stock=3)
    _, number, pk = _заказ(сайт, данные["вариант"])
    _до_выдачи(pk, место["кладовщик"], выдать=False)

    status, ответ = _post_json(сайт, f"point/orders/{number}/refuse", место["выдающий"], {})
    assert status == 422 and "reason" in ответ["errors"]
    status, ответ = _post_json(
        сайт, f"point/orders/{number}/refuse", место["выдающий"], {"reason": "не подошёл цвет"}
    )
    assert status == 200 and _статус(number) == "cancelled"
    assert ответ["order"]["canIssue"] is False and ответ["order"]["toPay"] is None
    assert sql("select cancel_reason from market_orders where id = %s", [pk]) == [
        ("отказ при получении: не подошёл цвет",)
    ]

    status, невостребованные = _get_json(сайт, "point/unclaimed", место["выдающий"])
    строка = next(o for o in невостребованные["orders"] if o["number"] == number)
    assert строка["reason"]["code"] == "refused" and строка["returnBatch"] is None

    # Чужой пункт возвратную партию из этого заказа не соберёт
    assert (
        _post_json(сайт, "point/returns/create", место["чужой_выдающий"], {"orders": [number]})[0]
        == 404
    )
    status, возврат = _post_json(
        сайт, "point/returns/create", место["выдающий"], {"orders": [number]}
    )
    assert status == 201, возврат
    партия = возврат["batch"]["number"]
    assert возврат["batch"]["status"]["code"] == "sent"

    status, список = _get_json(сайт, "warehouse/returns", место["кладовщик"])
    assert партия in [b["number"] for b in список["returns"]]
    # Брак при возврате пока не учитывается — 422, партия не принята
    status, _ = _post_json(
        сайт,
        f"warehouse/returns/{партия}/receive",
        место["кладовщик"],
        {"items": [{"order": number, "variantId": данные["вариант"], "good": 0, "defect": 1}]},
    )
    assert status == 422
    status, принят = _post_json(сайт, f"warehouse/returns/{партия}/receive", место["кладовщик"])
    assert status == 200 and принят["batch"]["status"]["code"] == "received"
    assert принят["batch"]["receivedAt"]
    # Возвращённый больше не висит в невостребованных пункта
    assert number not in [
        o["number"] for o in _get_json(сайт, "point/unclaimed", место["выдающий"])[1]["orders"]
    ]
    assert _остатки(данные["вариант"]) == (3, 0, 3)
    _склады_сходятся()
