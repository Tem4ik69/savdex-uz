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


#: Время подключения второго фактора у сотрудников в проверках
ПОДКЛЮЧЁН = "2026-12-16 10:00:00"


def код_введён(uid: int) -> dict[str, Any]:
    """
    Сессия сотрудника, который уже ввёл код: из Telegram (пункт) и из
    приложения-аутентификатора (склад, savdex/twofactor.py).
    """
    sql(
        "update users set two_factor_secret = 'x', two_factor_confirmed_at = %s where id = %s",
        [ПОДКЛЮЧЁН, uid],
    )

    import time

    return {
        "market_point_code_ok": uid,
        "savdex_2fa": {"uid": uid, "at": ПОДКЛЮЧЁН, "ts": int(time.time())},
    }


def _get_json(сайт: str, path: str, uid: int) -> tuple[int, Any]:  # noqa: F811
    ответ = _get_as(сайт, API + path, uid, код_введён(uid))

    return ответ["status"], _json(ответ) if ответ["body"].startswith(("{", "[")) else None


def _post_json(сайт: str, path: str, uid: int, body: Any = None) -> tuple[int, Any]:  # noqa: F811
    ответ = _post(сайт, API + path, uid, body or {}, код_введён(uid))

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
        "defect": 1,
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

    # «Собирается» в партию не идёт: сначала «собран» с числом мест
    assert _get_json(сайт, "warehouse/shipments/ready", место["кладовщик"])[1]["points"] == []
    status, ответ = _post_json(
        сайт, f"warehouse/picking/{number}/done", место["кладовщик"], {"places": 0}
    )
    assert status == 422 and "places" in ответ["errors"]
    for n, мест in ((number, 2), (второй_номер, 1)):
        status, ответ = _post_json(
            сайт, f"warehouse/picking/{n}/done", место["кладовщик"], {"places": мест}
        )
        assert status == 200 and ответ["order"]["status"]["code"] == "assembled", ответ
        assert ответ["order"]["places"] == мест
    # Чужой склад этих заказов в сборке не видит и не трогает
    assert number not in [
        o["number"]
        for o in _get_json(сайт, "warehouse/picking", место["чужой_кладовщик"])[1]["orders"]
    ]
    assert (
        _post_json(
            сайт, f"warehouse/picking/{number}/done", место["чужой_кладовщик"], {"places": 1}
        )[0]
        == 404
    )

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
    assert проблемы == {number: None, второй_номер: "коробка мокрая"}
    assert sql(
        "select count(*) from market_order_events where order_id = %s and note like %s",
        [второй, "%коробка мокрая%"],
    ) == [(1,)]

    # Заказ в пункте: без имени покупателя и без кода; сумма — к оплате наличными
    status, заказ = _get_json(сайт, f"point/orders/{number}", место["выдающий"])
    assert status == 200
    вид = заказ["order"]
    assert вид["toPay"] == ЦЕНА * 2 and вид["canIssue"] and вид["attemptsLeft"] == 5
    assert вид["until"] and вид["places"] == 2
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
    # Брак больше позиции заказа — 422, партия не принята
    status, _ = _post_json(
        сайт,
        f"warehouse/returns/{партия}/receive",
        место["кладовщик"],
        {"items": [{"order": number, "variantId": данные["вариант"], "good": 0, "defect": 2}]},
    )
    assert status == 422
    # Вернулся браком: годное −1, брак +1 (движение «в брак» по заказу)
    status, принят = _post_json(
        сайт,
        f"warehouse/returns/{партия}/receive",
        место["кладовщик"],
        {"items": [{"order": number, "variantId": данные["вариант"], "good": 0, "defect": 1}]},
    )
    assert status == 200 and принят["batch"]["status"]["code"] == "received"
    assert принят["batch"]["orders"][0]["reason"] == "Отказ при получении"
    assert sql(
        "select returned_at is not null, pickup_outcome from market_orders where number = %s",
        [number],
    ) == [(True, "refused")]
    assert принят["batch"]["receivedAt"]
    # Возвращённый больше не висит в невостребованных пункта
    assert number not in [
        o["number"] for o in _get_json(сайт, "point/unclaimed", место["выдающий"])[1]["orders"]
    ]
    assert _остатки(данные["вариант"]) == (2, 0, 2)
    assert sql(
        "select quantity from market_warehouse_defects where variant_id = %s", [данные["вариант"]]
    ) == [(1,)]
    _склады_сходятся()


def test_тексты_на_узбекском(сайт, место):  # noqa: F811
    """
    Статусы и сообщения — на языке адреса: /uz/market/api/… — по-узбекски.
    Язык запоминается за сотрудником, как на всём сайте, — в конце вернуть
    русский, чтобы не мешать другим проверкам.
    """
    from savdex.market.common import t

    русский = _get_as(
        сайт,
        "/market/api/point/orders/ZZZZZZZZZZ",
        место["выдающий"],
        код_введён(место["выдающий"]),
    )
    assert _json(русский)["message"] == "Заказ не найден в вашем пункте."

    try:
        ответ = _get_as(
            сайт,
            "/uz/market/api/point/orders/ZZZZZZZZZZ",
            место["выдающий"],
            код_введён(место["выдающий"]),
        )
        assert ответ["status"] == 404
        assert _json(ответ)["message"] == "Buyurtma punktingizda topilmadi."

        данные = _продавец_и_товар(stock=1)
        _заказ(сайт, данные["вариант"])
        сборка = _json(
            _get_as(
                сайт,
                "/uz/market/api/warehouse/picking",
                место["кладовщик"],
                код_введён(место["кладовщик"]),
            )
        )
        assert сборка["orders"]

        for o in сборка["orders"]:
            assert o["status"]["text"] in {
                t(f"order.status.{code}", "uz")
                for code in ("paid", "cash_on_pickup", "assembling", "assembled")
            }
    finally:
        sql(
            "update users set locale = 'ru' where id = any(%s)",
            [[место["выдающий"], место["кладовщик"]]],
        )


def test_заявка_на_списание_через_адрес(сайт, место):  # noqa: F811
    данные = _продавец_и_товар(stock=3)
    вариант = данные["вариант"]

    status, ответ = _post_json(
        сайт,
        "warehouse/writeoffs/create",
        место["кладовщик"],
        {"variantId": вариант, "quantity": 9, "reason": "разбили"},
    )
    assert status == 409 and "Столько нет" in ответ["message"]
    status, ответ = _post_json(
        сайт,
        "warehouse/writeoffs/create",
        место["кладовщик"],
        {"variantId": вариант, "quantity": 1, "reason": "разбили при выгрузке"},
    )
    assert status == 201, ответ
    assert ответ["writeoff"]["status"]["code"] == "requested"
    assert ответ["writeoff"]["line"]["variantId"] == вариант
    # Пока не подтвердили — остаток не тронут
    assert _остатки(вариант) == (3, 0, 3)
    status, список = _get_json(сайт, "warehouse/writeoffs", место["кладовщик"])
    assert ответ["writeoff"]["number"] in [w["number"] for w in список["writeoffs"]]
    # Чужой склад заявку не видит
    assert ответ["writeoff"]["number"] not in [
        w["number"]
        for w in _get_json(сайт, "warehouse/writeoffs", место["чужой_кладовщик"])[1]["writeoffs"]
    ]


def test_вывоз_продавцу(сайт, место):  # noqa: F811
    данные = _продавец_и_товар(stock=4)
    вариант = данные["вариант"]
    _, _, _ = _заказ(сайт, вариант)  # одна штука — под заказом
    владелец = данные["владелец"]

    status, доступно = _get_json(сайт, "me/removals/available", владелец)
    assert status == 200
    [место_вывоза] = доступно["available"]
    [строка] = место_вывоза["items"]
    assert (строка["variantId"], строка["good"], строка["defect"]) == (вариант, 3, 0)

    status, ответ = _post_json(
        сайт,
        "me/removals/create",
        владелец,
        {
            "warehouse": "test-sklad",
            "items": [{"variantId": вариант, "kind": "good", "quantity": 4}],
        },
    )
    assert status == 422 and "items" in ответ["errors"]
    status, ответ = _post_json(
        сайт,
        "me/removals/create",
        владелец,
        {
            "warehouse": "test-sklad",
            "items": [{"variantId": вариант, "kind": "good", "quantity": 2}],
        },
    )
    assert status == 201, ответ
    вывоз = ответ["removal"]["number"]
    assert ответ["removal"]["status"]["code"] == "requested" and ответ["removal"]["canCancel"]
    # Заявленное к вывозу больше не «доступно»
    [строка] = _get_json(сайт, "me/removals/available", владелец)[1]["available"][0]["items"]
    assert строка["good"] == 1

    # Чужой склад заявку не видит и не собирает
    assert _post_json(сайт, f"warehouse/removals/{вывоз}/ready", место["чужой_кладовщик"])[0] == 404
    status, собран = _post_json(сайт, f"warehouse/removals/{вывоз}/ready", место["кладовщик"])
    assert status == 200 and собран["removal"]["status"]["code"] == "ready"
    # Товар ушёл из остатка сразу — движением по строке заявки
    assert _остатки(вариант) == (2, 1, 2)
    assert sql(
        "select kind, grade, quantity from market_stock_movements "
        "where variant_id = %s and removal_item_id is not null",
        [вариант],
    ) == [("return_to_seller", "good", -2)]
    # Собранный — уже не отменить
    assert _post_json(сайт, f"me/removals/{вывоз}/cancel", владелец)[0] == 409
    status, отдан = _post_json(сайт, f"warehouse/removals/{вывоз}/done", место["кладовщик"])
    assert status == 200 and отдан["removal"]["status"]["code"] == "done"
    assert [
        r["status"]["code"] for r in _get_json(сайт, "me/removals", владелец)[1]["removals"]
    ] == ["done"]

    # Отменить можно, пока не собрали; чужой продавец — 404
    status, ответ = _post_json(
        сайт,
        "me/removals/create",
        владелец,
        {
            "warehouse": "test-sklad",
            "items": [{"variantId": вариант, "kind": "good", "quantity": 1}],
        },
    )
    второй = ответ["removal"]["number"]
    assert (
        _post_json(сайт, f"me/removals/{второй}/cancel", _продавец_и_товар()["владелец"])[0] == 404
    )
    status, отменён = _post_json(сайт, f"me/removals/{второй}/cancel", владелец)
    assert status == 200 and отменён["removal"]["status"]["code"] == "cancelled"
    _склады_сходятся()


def test_отменённый_администратором_в_пункте(сайт, место):  # noqa: F811
    """Заказ, отменённый уже в пункте, — «отменён администратором», а не «не забрали в срок»."""
    from .test_market_orders import _python, _до_выдачи

    данные = _продавец_и_товар(stock=1)
    _, number, pk = _заказ(сайт, данные["вариант"])
    _до_выдачи(pk, место["кладовщик"], выдать=False)
    assert (
        _python(
            "from savdex.market import orders\n"
            "from savdex.market.common import one\n"
            "o = one(f'select {orders._CLOSE_FIELDS} from market_orders where id = %s', "
            f"[{pk}])\n"
            "print(orders._close(o, orders.CANCELLED, actor='staff', note='ошибка в заказе'))"
        )
        == "True"
    )

    невостребованные = _get_json(сайт, "point/unclaimed", место["выдающий"])[1]["orders"]
    строка = next(o for o in невостребованные if o["number"] == number)
    assert строка["reason"] == {"code": "cancelled", "text": "Отменён администратором"}


def test_короткая_сессия_пункта(сайт, место):  # noqa: F811
    """
    Сотрудник пункта: 30 минут без действий или 12 часов от первого действия
    — выход (401, войти снова). Свежая сессия продлевается; администратора
    правило не касается.
    """
    import time

    from savdex.market import staff_api

    from .pg_admin import сотрудник
    from .test_market import JSON
    from .test_web_forms import отправить

    def пункт(uid: int, данные: dict[str, Any]) -> dict[str, Any]:
        return отправить(
            сайт,
            API + "point/me",
            lambda: None,
            uid=uid,
            данные={**код_введён(uid), **данные},
            method="GET",
            headers=JSON,
        )

    сейчас = int(time.time())

    # Только что работал — пускает и отмечает «был сейчас»
    свежая = пункт(место["выдающий"], {"market_point_seen": сейчас - 60})
    assert свежая["ответ"]["status"] == 200
    assert свежая["сессия"] is not None

    # Простой 31 минута — выход: старой сессии больше нет, вход — заново
    простой = пункт(
        место["выдающий"],
        {"market_point_seen": сейчас - staff_api.POINT_IDLE_SECONDS - 60},
    )
    assert простой["ответ"]["status"] == 401
    assert _json(простой["ответ"])["message"] == "Сессия закончилась — войдите снова."
    assert простой["сессия"] is None

    # Смена дольше 12 часов — тоже выход, даже если только что работал
    смена = пункт(
        место["выдающий"],
        {
            "market_point_seen": сейчас - 60,
            "market_point_since": сейчас - staff_api.POINT_SHIFT_SECONDS - 60,
        },
    )
    assert смена["ответ"]["status"] == 401

    # Суперадмин (видит все пункты) на экране пункта — без короткой сессии
    суперадмин = сотрудник("superadmin")
    админ = отправить(
        сайт,
        API + "point/me?point=chilonzor",
        lambda: None,
        uid=суперадмин,
        данные={
            # Кода Telegram ему не нужно, а второй фактор (TOTP) — нужен
            "savdex_2fa": код_введён(суперадмин)["savdex_2fa"],
            "market_point_seen": сейчас - staff_api.POINT_IDLE_SECONDS - 60,
        },
        method="GET",
        headers=JSON,
    )
    assert админ["ответ"]["status"] == 200


def test_код_входа_пункта_в_telegram(сайт, место, tmp_path):  # noqa: F811
    """
    Сотрудник пункта после пароля вводит код из Telegram (решение Тимура
    7.12): без кода — 401 needCode; без привязанного Telegram — 409 со
    ссылкой на настройки; код — только в сообщении, без имени; неверный —
    отказ, пять неверных — код сгорает; верный — экран открыт. Склад кода не
    просит.
    """
    import json
    import re

    from savdex.market import staff_api

    from .test_market import JSON, xsrf
    from .test_web_forms import отправить

    сотрудник = _staff("pickup_point", "pickup-code@savdex.uz")
    sql(
        "insert into market_pickup_point_staff (pickup_point_id, user_id) values (%s, %s)",
        [место["пункт"], сотрудник],
    )
    журнал_бота = tmp_path / "telegram.log"
    окружение = {
        "TELEGRAM_BOT_TOKEN": "123:abc",
        "TELEGRAM_BOT_USERNAME": "savdex_test_bot",
        "TELEGRAM_TRANSPORT": "log",
        "TELEGRAM_LOG_PATH": str(журнал_бота),
    }

    def запрос(
        path: str, сессия: dict[str, Any], body: Any = None, method: str = "POST"
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        итог = отправить(
            сайт,
            API + path,
            lambda: None,
            uid=сотрудник,
            данные=сессия,
            body=body if body is not None else {},
            method=method,
            headers={**JSON, "X-XSRF-TOKEN": xsrf()} if method == "POST" else JSON,
            env=окружение,
        )
        после = json.loads(итог["сессия"]["payload"]) if итог["сессия"] else {}
        после.pop("_token", None)

        return итог["ответ"], после

    # Без кода — экран закрыт, фронт показывает ввод кода
    ответ, _ = запрос("point/me", {}, method="GET")
    assert ответ["status"] == 401 and _json(ответ)["needCode"] is True

    # Telegram не привязан — 409 и куда идти
    ответ, _ = запрос("point/code/send", {})
    assert ответ["status"] == 409 and "/cabinet/settings#telegram" in _json(ответ)["settings"]

    # Код ни разу не запрашивали — «сначала запросите», а не «истёк»
    ответ, _ = запрос("point/code/verify", {}, {"code": "123456"})
    assert ответ["status"] == 422
    assert _json(ответ)["errors"]["code"] == ["Сначала запросите код."]

    # Привязан — код уходит в бота; в сообщении только код
    sql("update users set telegram_chat_id = '555' where id = %s", [сотрудник])
    ответ, сессия = запрос("point/code/send", {})
    assert ответ["status"] == 200, ответ["body"][:300]
    [сообщение] = [json.loads(s) for s in журнал_бота.read_text(encoding="utf-8").splitlines()]
    assert сообщение["chat_id"] == "555"
    код = re.search(r"\b(\d{6})\b", сообщение["text"]).group(1)
    assert "pickup-code" not in сообщение["text"]
    отправлен = dict(сессия)
    # В сессии — не сам код, а его отпечаток
    assert код not in json.dumps(сессия)

    # Сразу второй код — нельзя (раз в минуту)
    ответ, _ = запрос("point/code/send", сессия)
    assert ответ["status"] == 429

    # Неверный код — отказ, экран всё ещё закрыт
    неверный = "000000" if код != "000000" else "111111"
    ответ, сессия = запрос("point/code/verify", сессия, {"code": неверный})
    assert ответ["status"] == 422 and _json(ответ)["errors"]["code"] == ["Неверный код."]
    ответ, _ = запрос("point/me", сессия, method="GET")
    assert ответ["status"] == 401

    # Верный — экран открыт
    ответ, сессия = запрос("point/code/verify", сессия, {"code": код})
    assert ответ["status"] == 200
    ответ, _ = запрос("point/me", сессия, method="GET")
    assert ответ["status"] == 200

    # Пять неверных попыток — код сгорает, даже верный уже не подходит.
    # Считает база на сотрудника, а не сессия: каждый запрос здесь — с той
    # же сессией, какой она была сразу после отправки кода
    sql("delete from admin_actions where user_id = %s", [сотрудник])
    for _ in range(staff_api.POINT_CODE_TRIES):
        ответ, _ = запрос("point/code/verify", отправлен, {"code": неверный})
        assert _json(ответ)["errors"]["code"] == ["Неверный код."]

    ответ, после = запрос("point/code/verify", отправлен, {"code": код})
    assert _json(ответ)["errors"]["code"] == ["Код истёк — запросите новый."]
    assert "market_point_code_ok" not in после
    # И дальше с этой сессией — «истёк», а не «не запрашивали»; отпечатка в ней уже нет
    assert "hash" not in после["market_point_code"]
    ответ, _ = запрос("point/code/verify", после, {"code": код})
    assert _json(ответ)["errors"]["code"] == ["Код истёк — запросите новый."]

    # Пять минут прошли — код истёк
    старый = {**отправлен, "market_point_code": {**отправлен["market_point_code"], "sent": 1}}
    ответ, после = запрос("point/code/verify", старый, {"code": код})
    assert _json(ответ)["errors"]["code"] == ["Код истёк — запросите новый."]
    assert после["market_point_code"] == {"sent": 1, "spent": True}
    # В журнале — сотрудник и что было, без самого кода
    assert (
        sql(
            "select user_id, section, note, changes, subject_label from admin_actions "
            "where action = 'point_code_failed'"
        )
        == [(сотрудник, "market_pickup", None, None, None)] * staff_api.POINT_CODE_TRIES
    )

    # Предел неудач за час исчерпан — новый код не шлём: его всё равно не примут
    предел = staff_api.POINT_CODE_TRIES * staff_api.POINT_CODE_PER_HOUR
    sql(
        "insert into admin_actions (user_id, user_name, action, section, note, created_at) "
        "select %s, 'x', 'point_code_failed', 'market_pickup', 'предел', "
        "now() at time zone 'utc' from generate_series(1, %s)",
        [сотрудник, предел - staff_api.POINT_CODE_TRIES],
    )
    сообщений = len(журнал_бота.read_text(encoding="utf-8").splitlines())
    ответ, _ = запрос("point/code/send", {})
    assert ответ["status"] == 429
    assert _json(ответ)["message"] == "Слишком много кодов за час — попробуйте позже."
    assert len(журнал_бота.read_text(encoding="utf-8").splitlines()) == сообщений
    sql("delete from admin_actions where note = 'предел'")

    # Новый код (отправлен позже неудач) — снова со своими попытками
    sql(
        "update admin_actions set created_at = created_at - interval '10 minutes' "
        "where user_id = %s",
        [сотрудник],
    )
    ответ, после = запрос("point/code/verify", отправлен, {"code": код})
    assert ответ["status"] == 200, ответ["body"]
    assert после["market_point_code_ok"] == сотрудник

    # Склад кода из Telegram не просит — у него свой второй фактор (TOTP)
    assert (
        _get_as(сайт, API + "warehouse/me", место["кладовщик"], код_введён(место["кладовщик"]))[
            "status"
        ]
        == 200
    )


def test_склад_без_второго_фактора_на_страницу_кода(сайт, место):  # noqa: F811
    """
    Проверка 16.12, №1: вошёл паролем, но кода из приложения в этой сессии
    не вводил — 401 с адресом страницы кода, а оттуда — обратно на экран.
    Отметка чужого сотрудника или старого подключения не годится.
    """
    import time

    кладовщик = место["кладовщик"]
    код_введён(кладовщик)

    for данные in (
        {},
        {"savdex_2fa": {"uid": кладовщик, "at": "2020-01-01 00:00:00", "ts": int(time.time())}},
        {"savdex_2fa": {"uid": место["чужой_кладовщик"], "at": ПОДКЛЮЧЁН, "ts": int(time.time())}},
        # Код вводили больше 12 часов назад
        {"savdex_2fa": {"uid": кладовщик, "at": ПОДКЛЮЧЁН, "ts": int(time.time()) - 13 * 3600}},
    ):
        ответ = _get_as(сайт, API + "warehouse/me", кладовщик, данные)
        assert ответ["status"] == 401
        assert _json(ответ)["login"] == "/py/admin/login/2fa/?next=/market/warehouse"

    узбекский = _get_as(сайт, "/uz" + API + "warehouse/me", кладовщик, {})
    assert _json(узбекский)["login"] == "/py/admin/login/2fa/?next=/uz/market/warehouse"
    assert _json(узбекский)["message"] == (
        "Kirishni autentifikator ilovasidagi kod bilan tasdiqlang."
    )
