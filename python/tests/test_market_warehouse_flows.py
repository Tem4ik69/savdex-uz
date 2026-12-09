"""
Склад маркетплейса, этап 2б — схема (миграция 2026_12_07_100000): что держит
сама база.

- брак — отдельный остаток: приёмка брака — ровно брак строки, один раз;
  перевод в брак убавляет годное и прибавляет брак;
- списание по заявке — только подтверждённой не автором, ровно на её
  количество и один раз; решённую заявку не поменять;
- вывоз продавцу по заявке — только свой товар, у собранной заявки, ровно
  количество строки;
- строку поставки можно удалить, пока поставку не приняли;
- «собран» — с местами и временем; отказ и невыкуп — только у закрытого
  заказа; «вернулся на склад» — только после отказа или невыкупа;
- ночная сверка видит брак мимо движений.

Нужен PostgreSQL (SAVDEX_PARITY_PG_URL).
"""

from __future__ import annotations

from typing import Any

import pytest

from .pg_admin import sql, нужна_база
from .test_market import _id
from .test_market_warehouse import (
    _движение,
    _заказ,
    _остатки,
    _отказ,
    _поставка,
    _сайт,
    подготовить_склад,
)

pytestmark = нужна_база


@pytest.fixture(scope="module")
def склад() -> dict[str, Any]:
    return подготовить_склад()


_номер = iter(range(1, 10_000))


def _брак(с: dict[str, Any]) -> int:
    rows = sql(
        "select coalesce(sum(quantity), 0) from market_warehouse_defects where variant_id = %s",
        [с["вариант"]],
    )
    return int(rows[0][0])


def _сотрудник(name: str) -> int:
    n = next(_номер)
    return _id(
        "insert into users (name, email, password, status, created_at, updated_at) "
        "values (%s, %s, 'x', 'active', now(), now()) returning id",
        [name, f"staff{n}@savdex.uz"],
    )


def _заявка_на_списание(с: dict[str, Any], quantity: int, grade: str = "good") -> int:
    return _id(
        "insert into market_writeoffs (number, warehouse_id, variant_id, product_id, grade, "
        "quantity, reason, requested_by) values (%s, %s, %s, %s, %s, %s, 'разбит', %s) "
        "returning id",
        [
            f"WO{next(_номер):08d}",
            с["склад"],
            с["вариант"],
            с["товар"],
            grade,
            quantity,
            с["сотрудник"],
        ],
    )


def test_брак_отдельно_от_годного(склад):
    строка = _поставка(склад, 10, принято=7, брак=3)
    до = _остатки(склад)

    _движение(склад, "receipt", 7, supply_item_id=строка)
    _движение(склад, "receipt", 3, supply_item_id=строка, grade="defect")

    # Брак к продаже не идёт: годное и остаток варианта — +7, брак — 3
    assert _остатки(склад) == (до[0] + 7, до[1] + 7)
    assert _брак(склад) == 3

    вставка = (
        "insert into market_stock_movements (warehouse_id, variant_id, product_id, kind, "
        "quantity, supply_item_id, grade) values (%s, %s, %s, 'receipt', %s, %s, 'defect')"
    )
    общие = [склад["склад"], склад["вариант"], склад["товар"]]
    # Брак второй раз — нельзя; брак не на число брака строки — нельзя
    _отказ(вставка, [*общие, 3, строка], "market_stock_movements_receipt_unique")
    другая = _поставка(склад, 4, принято=2, брак=2)
    _отказ(вставка, [*общие, 3, другая], "приёмка не совпадает", сайт=True)


def test_перевод_в_брак(склад):
    _движение(склад, "adjust", 5, reason="инвентаризация")
    до, брак = _остатки(склад), _брак(склад)

    _движение(склад, "to_defect", 2, reason="коробка размокла", grade="defect")
    assert _остатки(склад) == (до[0] - 2, до[1] - 2)
    assert _брак(склад) == брак + 2

    вставка = (
        "insert into market_stock_movements (warehouse_id, variant_id, product_id, kind, "
        "quantity, grade, reason) values (%s, %s, %s, 'to_defect', %s, %s, %s)"
    )
    общие = [склад["склад"], склад["вариант"], склад["товар"]]
    # Без основания; сорт «годное»; минус
    _отказ(вставка, [*общие, 1, "defect", None], "market_stock_movements_ref_check")
    _отказ(вставка, [*общие, 1, "good", "?"], "market_stock_movements_grade_check")
    _отказ(вставка, [*общие, -1, "defect", "?"], "market_stock_movements_sign_check")
    # Брака меньше, чем списывается
    _отказ(
        "insert into market_stock_movements (warehouse_id, variant_id, product_id, kind, "
        "quantity, grade, reason) values (%s, %s, %s, 'adjust', %s, 'defect', 'пересчёт')",
        [*общие, -(брак + 3)],
        "market_warehouse_defects_quantity_check",
        сайт=True,
    )
    # Выдача — только годного
    _отказ(
        "insert into market_stock_movements (warehouse_id, variant_id, product_id, kind, "
        "quantity, grade, order_id) values (%s, %s, %s, 'issue', -1, 'defect', 999999)",
        общие,
        "market_stock_movements_grade_check",
    )


def test_списание_двумя_людьми(склад):
    _движение(склад, "adjust", 3, reason="инвентаризация")
    заявка = _заявка_на_списание(склад, 2)
    администратор = _сотрудник("Администратор")
    вставка = (
        "insert into market_stock_movements (warehouse_id, variant_id, product_id, kind, "
        "quantity, writeoff_id) values (%s, %s, %s, 'writeoff', %s, %s)"
    )
    общие = [склад["склад"], склад["вариант"], склад["товар"]]

    # Заявка не подтверждена — списать нельзя
    _отказ(вставка, [*общие, -2, заявка], "без подтверждённой заявки", сайт=True)
    # Подтвердить свою заявку — нельзя
    _отказ(
        "update market_writeoffs set status = 'approved', decided_by = requested_by, "
        "decided_at = now() where id = %s",
        [заявка],
        "market_writeoffs_two_people_check",
        сайт=True,
    )
    _сайт(
        "update market_writeoffs set status = 'approved', decided_by = %s, decided_at = now() "
        "where id = %s",
        [администратор, заявка],
    )
    до = _остатки(склад)

    # Не на количество заявки; не тот вариант — нельзя
    _отказ(вставка, [*общие, -1, заявка], "без подтверждённой заявки", сайт=True)
    _отказ(
        вставка,
        [склад["склад"], склад["чужой_вариант"], склад["чужой_товар"], -2, заявка],
        "market_stock_movements_writeoff_fkey",
    )
    _сайт(вставка, [*общие, -2, заявка])
    assert _остатки(склад) == (до[0] - 2, до[1] - 2)
    # Второй раз по той же заявке — нельзя
    _отказ(вставка, [*общие, -2, заявка], "market_stock_movements_writeoff_unique")

    # Решённая заявка не меняется
    _отказ("update market_writeoffs set quantity = 100 where id = %s", [заявка], "не меняются")
    _отказ(
        "update market_writeoffs set status = 'rejected', reject_reason = 'нет' where id = %s",
        [заявка],
        "уже решена",
    )
    # Отказ — с причиной; удалять заявки сайт не может
    другая = _заявка_на_списание(склад, 1)
    _отказ(
        "update market_writeoffs set status = 'rejected', decided_by = %s, decided_at = now() "
        "where id = %s",
        [администратор, другая],
        "market_writeoffs_decision_check",
    )
    _отказ("delete from market_writeoffs where id = %s", [другая], "permission denied", сайт=True)


def test_вывоз_продавцу_по_заявке(склад):
    _движение(склад, "adjust", 4, reason="инвентаризация")
    вывоз = _id(
        "insert into market_removals (number, seller_id, warehouse_id) "
        "values (%s, %s, %s) returning id",
        [f"RM{next(_номер):08d}", склад["продавец"], склад["склад"]],
    )
    строка_вывоза = (
        "insert into market_removal_items (removal_id, seller_id, product_id, variant_id, "
        "grade, quantity) values (%s, %s, %s, %s, 'good', %s) returning id"
    )
    # Чужой товар; от имени другого продавца
    _отказ(
        строка_вывоза,
        [вывоз, склад["продавец"], склад["чужой_товар"], склад["чужой_вариант"], 1],
        "market_removal_items_product_fkey",
    )
    _отказ(
        строка_вывоза,
        [вывоз, склад["чужой"], склад["чужой_товар"], склад["чужой_вариант"], 1],
        "market_removal_items_removal_fkey",
    )
    строка = _id(строка_вывоза, [вывоз, склад["продавец"], склад["товар"], склад["вариант"], 3])

    вставка = (
        "insert into market_stock_movements (warehouse_id, variant_id, product_id, kind, "
        "quantity, removal_item_id) values (%s, %s, %s, 'return_to_seller', %s, %s)"
    )
    общие = [склад["склад"], склад["вариант"], склад["товар"]]
    # Заявку ещё не собрали — нельзя
    _отказ(вставка, [*общие, -3, строка], "вывоз не совпадает", сайт=True)
    # Собрана — со временем и кем
    _отказ(
        "update market_removals set status = 'ready' where id = %s",
        [вывоз],
        "market_removals_status_times_check",
    )
    sql(
        "update market_removals set status = 'ready', ready_at = now(), ready_by = %s "
        "where id = %s",
        [склад["сотрудник"], вывоз],
    )
    до = _остатки(склад)
    _отказ(вставка, [*общие, -2, строка], "вывоз не совпадает", сайт=True)
    _сайт(вставка, [*общие, -3, строка])
    assert _остатки(склад) == (до[0] - 3, до[1] - 3)
    _отказ(вставка, [*общие, -3, строка], "market_stock_movements_removal_item_unique")

    # Строка вывоза — только у вывоза; заявка на списание — только у списания
    _отказ(
        "insert into market_stock_movements (warehouse_id, variant_id, product_id, kind, "
        "quantity, removal_item_id, reason) values (%s, %s, %s, 'writeoff', -1, %s, 'брак')",
        [*общие, строка],
        "market_stock_movements_ref_check",
    )


def test_строка_поставки_удаляется_до_приёмки(склад):
    черновик = _id(
        "insert into market_supplies (number, seller_id, warehouse_id) "
        "values (%s, %s, %s) returning id",
        [f"SUPD{next(_номер):06d}", склад["продавец"], склад["склад"]],
    )
    строка = _id(
        "insert into market_supply_items (supply_id, seller_id, product_id, variant_id, "
        "quantity_declared) values (%s, %s, %s, %s, 2) returning id",
        [черновик, склад["продавец"], склад["товар"], склад["вариант"]],
    )
    _сайт("delete from market_supply_items where id = %s", [строка])
    assert sql("select count(*) from market_supply_items where id = %s", [строка]) == [(0,)]

    принятая = _поставка(склад, 3, принято=3, брак=0)
    _отказ(
        "delete from market_supply_items where id = %s",
        [принятая],
        "строку не удалить",
        сайт=True,
    )


def test_собран_и_путь_после_пункта(склад):
    заказ = _заказ(склад, склад["пункт"])

    # «Собран» — с местами и временем
    _отказ(
        "update market_orders set status = 'assembled' where id = %s",
        [заказ],
        "market_orders_assembled_check",
    )
    _отказ(
        "update market_orders set places = 0 where id = %s", [заказ], "market_orders_places_check"
    )
    _сайт(
        "update market_orders set status = 'assembled', places = 2, assembled_at = now(), "
        "assembled_by = %s where id = %s",
        [склад["сотрудник"], заказ],
    )
    _сайт("update market_order_parts set status = 'assembled' where order_id = %s", [заказ])

    # Отказ и невыкуп — только у закрытого заказа, со временем
    _отказ(
        "update market_orders set pickup_outcome = 'refused', pickup_outcome_at = now() "
        "where id = %s",
        [заказ],
        "market_orders_pickup_outcome_check",
    )
    sql(
        "update market_orders set status = 'cancelled', cancelled_at = now() where id = %s", [заказ]
    )
    _отказ(
        "update market_orders set pickup_outcome = 'refused' where id = %s",
        [заказ],
        "market_orders_pickup_outcome_check",
    )
    _отказ(
        "update market_orders set returned_at = now() where id = %s",
        [заказ],
        "market_orders_pickup_outcome_check",
    )
    _отказ(
        "update market_orders set pickup_outcome = 'lost', pickup_outcome_at = now() where id = %s",
        [заказ],
        "market_orders_pickup_outcome_check",
    )
    _сайт(
        "update market_orders set pickup_outcome = 'unclaimed', pickup_outcome_at = now(), "
        "returned_at = now() where id = %s",
        [заказ],
    )


def test_права_сайта_на_новые_таблицы(склад):
    assert sql(
        "select has_table_privilege('savdex_django', 'market_warehouse_defects', 'select'), "
        "has_table_privilege('savdex_django', 'market_warehouse_defects', 'insert'), "
        "has_table_privilege('savdex_django', 'market_writeoffs', 'delete'), "
        "has_table_privilege('savdex_django', 'market_removals', 'delete'), "
        "has_table_privilege('savdex_django', 'market_removal_items', 'delete'), "
        "has_table_privilege('savdex_django', 'market_supply_items', 'delete')"
    ) == [(True, False, False, False, True, True)]


def test_ночная_сверка_видит_брак_мимо_движений(склад):
    from .test_market_orders import _manage

    def сверка() -> str:
        [(сегодня,)] = sql("select ((now() at time zone 'utc')::date)::text")
        итог = _manage("market_reconcile_payments", "--day", сегодня)
        assert итог.returncode in (0, 1), итог.stderr[-3000:]
        return итог.stdout

    _движение(склад, "adjust", 3, reason="инвентаризация")
    _движение(склад, "to_defect", 1, reason="порвана упаковка", grade="defect")
    вывод = сверка()
    assert "склад: расхождений 0" in вывод, вывод

    sql(
        "update market_warehouse_defects set quantity = quantity + 2 where variant_id = %s",
        [склад["вариант"]],
    )
    try:
        вывод = сверка()
        assert "склад: расхождений 1" in вывод, вывод
        assert f"вариант {склад['вариант']}: брак" in вывод
    finally:
        sql(
            "update market_warehouse_defects set quantity = quantity - 2 where variant_id = %s",
            [склад["вариант"]],
        )

    assert "склад: расхождений 0" in сверка()


@pytest.mark.parametrize(
    ("kind", "quantity", "поля", "причина"),
    [
        ("writeoff", -1, {}, "market_stock_movements_ref_check"),
        ("return_to_seller", -1, {}, "market_stock_movements_ref_check"),
        # Миграция 2026_12_08_100000: «по одной причине», без заявки, — нельзя
        ("writeoff", -1, {"reason": "разбит"}, "market_stock_movements_ref_check"),
        ("return_to_seller", -1, {"reason": "продавец забрал"}, "market_stock_movements_ref_check"),
        ("writeoff", -1, {"grade": "defect", "reason": "брак"}, "market_stock_movements_ref_check"),
        ("adjust", 1, {"writeoff_id": 999_999, "reason": "?"}, "market_stock_movements_ref_check"),
        ("adjust", 1, {"grade": "broken", "reason": "?"}, "market_stock_movements_grade_check"),
    ],
)
def test_основание_и_сорт_движения(склад, kind, quantity, поля, причина):
    columns = {
        "warehouse_id": склад["склад"],
        "variant_id": склад["вариант"],
        "product_id": склад["товар"],
        "kind": kind,
        "quantity": quantity,
        **поля,
    }
    _отказ(
        f"insert into market_stock_movements ({', '.join(columns)}) "
        f"values ({', '.join(['%s'] * len(columns))})",
        list(columns.values()),
        причина,
    )
