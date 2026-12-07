"""
Проверка безопасности денег маркетплейса (ТЗ, пункт 11.4;
docs/marketplace-security.md, раздел 3): колбэки, двойная оплата, отмена
после оплаты, выплаты — только роль кассы и журнал действий.

Здесь — только то, чего нет в соседних файлах (test_market_payments.py,
test_market_cash.py, test_market_orders.py):

- пустой ключ или пароль на сервере выключает провайдера, пустой пароль
  в запросе с пустым на сервере не совпадает;
- Uzum: чужой пароль — 401 без данных заказа; адрес из белого списка,
  подставленный посетителем слева в X-Forwarded-For, не проходит; после
  неудачных проверок пароля с адреса не пускают и с верным;
- Uzum: подтверждение позже срока — отказ с отметкой для сверки;
- оплаченный (и ждущий возврата) заказ второй раз не оплатить ни тем же,
  ни другим провайдером;
- одинаковые колбэки разом: одна транзакция, одно зачисление, без 500;
  отмена покупателем и подтверждение разом — итог согласован, журнал
  денег сходится в ноль после возврата;
- выплату двигает только касса (и суперадмин — тоже «два человека»), а
  отмена — тоже в журнале действий; касса — ни у одной роли, кроме кассы.

Нужен PostgreSQL (SAVDEX_PARITY_PG_URL); проверки без базы — в начале.
"""

from __future__ import annotations

import base64
import dataclasses
import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any

import pytest

from savdex import access
from savdex.market.payments import base, payme, uzum

from .pg_admin import sql, журнал, нужна_база, свежая_база
from .test_market import _post, _компания, _продавец, _сотрудник, _товар
from .test_market_cash import _выплата, _выплаты, _готовая, _кассир, _создать
from .test_market_orders import _статус
from .test_market_payments import (
    ОПЛАТА,
    ЦЕНА,
    _click,
    _ms,
    _payme,
    _uzum,
    _групп,
    _журнал,
    _заказ,
    _оплаты,
    _отменить,
    _платить,
    _сбросить_счётчики,
)
from .web_site import адрес, открыть

# ── Без базы ────────────────────────────────────────────────────────

#: Без каждого из этих ключей провайдер выключен (колбэки — 404)
ОБЯЗАТЕЛЬНЫЕ = {
    "uzum": (
        "MARKET_UZUM_SERVICE_ID",
        "MARKET_UZUM_CALLBACK_LOGIN",
        "MARKET_UZUM_CALLBACK_PASSWORD",
        "MARKET_UZUM_PAY_URL",
    ),
    "payme": ("MARKET_PAYME_MERCHANT_ID", "MARKET_PAYME_KEY"),
    "click": ("MARKET_CLICK_SERVICE_ID", "MARKET_CLICK_MERCHANT_ID", "MARKET_CLICK_SECRET_KEY"),
}


def test_без_любого_ключа_провайдер_выключен(monkeypatch):
    for name, value in ОПЛАТА.items():
        monkeypatch.setenv(name, value)

    monkeypatch.setenv("APP_ENV", "local")

    for provider, keys in ОБЯЗАТЕЛЬНЫЕ.items():
        assert base.enabled(provider), provider

        for key in keys:
            # Одни пробелы — тоже пусто
            monkeypatch.setenv(key, "   ")
            assert not base.enabled(provider), key
            monkeypatch.setenv(key, ОПЛАТА[key])


def _запрос(user: str, secret: str) -> Any:
    """Запрос колбэка с заголовком Basic — ровно то, что читают проверки пароля."""
    token = base64.b64encode(f"{user}:{secret}".encode()).decode()

    return SimpleNamespace(headers={"Authorization": f"Basic {token}"}, body=b"{}")


def test_пустой_пароль_на_сервере_не_совпадает_с_пустым():
    конфиг = uzum.Config(
        service_id="777001",
        login="uzum-market",
        password="",
        pay_url="https://pay.uzum.example",
        account_field="order",
        confirm_timeout=30,
    )
    assert not uzum._Merchant(_запрос("uzum-market", ""), конфиг).authorized()
    без_логина = dataclasses.replace(конфиг, login="", password="secret")
    assert not uzum._Merchant(_запрос("", "secret"), без_логина).authorized()

    верный = dataclasses.replace(конфиг, password="secret")
    assert uzum._Merchant(_запрос("uzum-market", "secret"), верный).authorized()
    assert not uzum._Merchant(_запрос("uzum-market", "Secret"), верный).authorized()
    assert not uzum._Merchant(_запрос("uzum-market", "secret "), верный).authorized()

    payme_пусто = payme.Config(
        merchant_id="m", key="", checkout_url="https://checkout.example", account_field="order"
    )
    assert not payme._authorized(_запрос("Paycom", ""), payme_пусто)
    payme_ключ = dataclasses.replace(payme_пусто, key="k")
    assert payme._authorized(_запрос("Paycom", "k"), payme_ключ)
    assert not payme._authorized(_запрос("Other", "k"), payme_ключ)


def test_касса_только_у_роли_кассы():
    """Выплаты и возвраты (market_cash.*) — только касса и суперадмины, у каждой роли."""
    for роль in access.ROLES:
        права = [a for a in access.abilities_for(роль) if a.startswith("market_cash")]

        if роль == "cashier":
            assert set(права) == {
                f"market_cash.{a}" for a in ("view", "create", "edit", "moderate")
            }
        elif роль not in (access.SUPERADMIN, access.MEGAADMIN):
            assert права == [], роль

    # Отметка «проверено у провайдера» — право кассы
    assert base.ACK_ABILITY == "market_cash.moderate"


# ── Данные ──────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def сайт() -> Iterator[str]:
    sql(
        "do $$ begin if not exists (select from pg_roles where rolname = 'savdex_django') "
        "then create role savdex_django; end if; end $$"
    )
    свежая_база()
    sql(
        "insert into market_pickup_points (code, name, address) "
        "values ('chilonzor', 'ПВЗ Чиланзар', 'Ташкент, Чиланзар, 9-й квартал')"
    )

    with адрес() as root:
        yield root


@pytest.fixture(scope="module")
def магазин(сайт) -> dict[str, Any]:
    продавец = _продавец(_компания("Xavfsiz Toys", "xavfsiz-toys"))
    _, кубики = _товар(продавец, "toys", "Кубики деревянные", "cubes", price=90_000, stock=500)

    return {"кубики": кубики}


def _uzum_raw(
    сайт: str,
    operation: str,
    body: dict[str, Any],
    *,
    auth: tuple[str, str] = ("uzum-market", "uzum-market-pass"),
    env: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    token = base64.b64encode(":".join(auth).encode()).decode()

    return открыть(
        сайт,
        f"/market/api/payments/uzum/{operation}",
        headers={"Authorization": f"Basic {token}", **(headers or {})},
        env={**ОПЛАТА, **(env or {})},
        method="POST",
        body=json.dumps({"serviceId": "777001", "timestamp": 1, **body}),
        content_type="application/json",
    )


# ── Колбэки ─────────────────────────────────────────────────────────


@нужна_база
def test_uzum_пароль_адреса_и_подбор(сайт, магазин):
    _, number, pk = _заказ(сайт, магазин)
    создать = {"transId": "sec-uz-1", "params": {"order": number}, "amount": ЦЕНА}

    # Пустой пароль или логин на сервере — адреса нет, даже с пустым в запросе
    for ключ, auth in (
        ("MARKET_UZUM_CALLBACK_PASSWORD", ("uzum-market", "")),
        ("MARKET_UZUM_CALLBACK_LOGIN", ("", "uzum-market-pass")),
    ):
        assert _uzum_raw(сайт, "create", создать, auth=auth, env={ключ: ""})["status"] == 404

    # Чужой пароль или логин — 401, и в ответе ни заказа, ни суммы
    for operation, auth in (
        ("check", ("uzum-market", "wrong")),
        ("create", ("uzum-market", "")),
        ("status", ("someone", "uzum-market-pass")),
    ):
        ответ = _uzum_raw(сайт, operation, создать, auth=auth)
        assert ответ["status"] == 401, operation
        тело = json.loads(ответ["body"])
        assert тело["errorCode"] == 10001
        assert "data" not in тело and "amount" not in тело
        assert number not in ответ["body"]

    assert _оплаты(pk) == []

    # Белый список: адрес Uzum, подставленный посетителем слева в
    # X-Forwarded-For, не проходит — верим только дописанному справа
    список = {"MARKET_UZUM_CALLBACK_IPS": "203.0.113.5"}
    подмена = _uzum_raw(
        сайт,
        "create",
        создать,
        env=список,
        headers={"X-Forwarded-For": "203.0.113.5, 198.51.100.7"},
    )
    assert подмена["status"] == 401 and json.loads(подмена["body"])["errorCode"] == 10001
    assert _оплаты(pk) == []
    свой = _uzum_raw(
        сайт,
        "check",
        {"params": {"order": number}, "amount": ЦЕНА},
        env=список,
        headers={"X-Forwarded-For": "198.51.100.7, 203.0.113.5"},
    )
    assert свой["status"] == 200 and json.loads(свой["body"])["status"] == "OK"

    # Подбор пароля: после MARKET_CALLBACK_AUTH_FAILS неудачных с адреса не
    # пускают и с верным — транзакция не заводится
    счётчик = {"CACHE_STORE": "file", "MARKET_CALLBACK_AUTH_FAILS": "2"}
    _сбросить_счётчики()

    try:
        for _ in range(2):
            неудача = _uzum_raw(сайт, "create", создать, auth=("uzum-market", "guess"), env=счётчик)
            assert неудача["status"] == 401
        assert _uzum_raw(сайт, "create", создать, env=счётчик)["status"] == 401
        assert _оплаты(pk) == []
    finally:
        _сбросить_счётчики()

    assert _статус(number) == "created"


@нужна_база
def test_uzum_подтверждение_позже_срока(сайт, магазин):
    _, number, pk = _заказ(сайт, магазин)
    _uzum(сайт, "create", {"transId": "sec-uz-late", "params": {"order": number}, "amount": ЦЕНА})
    sql(
        "update market_payments set created_at = created_at - interval '2 hours' "
        "where provider_transaction_id = 'sec-uz-late'"
    )

    статус, ответ = _uzum(сайт, "confirm", {"transId": "sec-uz-late"})
    assert статус == 400 and ответ["errorCode"] == 10015
    assert _статус(number) == "created" and _журнал(pk) == {}
    # Деньги Uzum мог списать — отметка для сверки
    assert sql(
        "select status, rejected_at is not null from market_payments "
        "where provider_transaction_id = 'sec-uz-late'"
    ) == [("cancelled", True)]


# ── Двойная оплата ──────────────────────────────────────────────────


@нужна_база
def test_оплаченный_заказ_второй_раз_не_оплатить(сайт, магазин):
    uid, number, pk = _заказ(сайт, магазин)
    счёт = {"order": number}
    _uzum(сайт, "create", {"transId": "sec-dbl-1", "params": счёт, "amount": ЦЕНА})
    assert _uzum(сайт, "confirm", {"transId": "sec-dbl-1"})[1]["status"] == "CONFIRMED"
    групп = _групп(pk)

    def второй_раз(n: int) -> None:
        for provider in ("uzum", "payme", "click"):
            assert _платить(сайт, number, uid, provider)["status"] == 409, provider

        assert _uzum(сайт, "check", {"params": счёт, "amount": ЦЕНА})[1]["errorCode"] == 10008
        создать = {"transId": f"sec-dbl-{n}", "params": счёт, "amount": ЦЕНА}
        assert _uzum(сайт, "create", создать)[1]["errorCode"] == 10008

        проверка = _payme(сайт, "CheckPerformTransaction", {"amount": ЦЕНА, "account": счёт})
        assert проверка["error"]["code"] == -31052
        payme_создать = {"id": f"sec-dbl-pm-{n}", "time": _ms(), "amount": ЦЕНА, "account": счёт}
        assert _payme(сайт, "CreateTransaction", payme_создать)["error"]["code"] == -31052

        поля = {"click_trans_id": f"7700{n}", "merchant_trans_id": number, "amount": "90000.00"}
        assert _click(сайт, "prepare", поля)["error"] == -4

        assert _оплаты(pk) == [("uzum", "paid")]
        assert _групп(pk) == групп

    второй_раз(2)

    # Отменён после оплаты — ждёт возврата; оплатить снова тоже нельзя
    _отменить(сайт, uid, number)
    assert _статус(number) == "refund_pending"
    групп = _групп(pk)
    второй_раз(3)


@нужна_база
def test_одинаковые_колбэки_uzum_разом(сайт, магазин):
    _, number, pk = _заказ(сайт, магазин)
    счёт = {"order": number}

    def создать(n: int) -> tuple[int, dict[str, Any]]:
        return _uzum(сайт, "create", {"transId": f"sec-par-{n}", "params": счёт, "amount": ЦЕНА})

    with ThreadPoolExecutor(4) as pool:
        созданы = list(pool.map(создать, range(4)))

    успех = [ответ for _, ответ in созданы if ответ.get("status") == "CREATED"]
    assert len(успех) == 1, созданы
    assert [ответ.get("errorCode") for _, ответ in созданы if ответ not in успех] == [10010] * 3
    assert _оплаты(pk) == [("uzum", "pending")]

    trans_id = успех[0]["transId"]

    with ThreadPoolExecutor(4) as pool:
        проведены = list(
            pool.map(lambda _: _uzum(сайт, "confirm", {"transId": trans_id}), range(4))
        )

    итоги = sorted(str(ответ.get("status")) for _, ответ in проведены)
    assert итоги == ["CONFIRMED", "FAILED", "FAILED", "FAILED"], проведены
    assert all(ответ["errorCode"] == 10016 for _, ответ in проведены if ответ["status"] == "FAILED")
    assert _статус(number) == "paid" and _оплаты(pk) == [("uzum", "paid")]
    assert _групп(pk) == 1 and _журнал(pk)["gateway_clearing"] == ЦЕНА


# ── Отмена после оплаты ─────────────────────────────────────────────


@нужна_база
def test_отмена_и_подтверждение_разом(сайт, магазин):
    uid, number, pk = _заказ(сайт, магазин)
    _uzum(сайт, "create", {"transId": "sec-race", "params": {"order": number}, "amount": ЦЕНА})

    with ThreadPoolExecutor(2) as pool:
        отмена = pool.submit(_post, сайт, f"/market/api/orders/{number}/cancel", uid)
        подтверждение = pool.submit(_uzum, сайт, "confirm", {"transId": "sec-race"})
        assert отмена.result()["status"] == 200
        _, ответ = подтверждение.result()

    if _статус(number) == "refund_pending":
        # Оплата успела раньше отмены: деньги — в долг покупателю, продавцу
        # и комиссии — ноль
        assert ответ["status"] == "CONFIRMED" and _оплаты(pk) == [("uzum", "paid")]
        счета = _журнал(pk)
        assert счета["gateway_clearing"] == ЦЕНА and счета["refund_payable"] == -ЦЕНА
        assert all(
            v == 0 for k, v in счета.items() if k not in ("gateway_clearing", "refund_payable")
        )
        _, возврат = _uzum(сайт, "reverse", {"transId": "sec-race"})
        assert возврат["status"] == "REVERSED" and _статус(number) == "refunded"
    else:
        # Отмена успела раньше: подтверждение — отказ, Uzum вернёт деньги
        assert _статус(number) == "cancelled"
        assert ответ["errorCode"] == 10009
        assert _оплаты(pk) == [("uzum", "cancelled")] and _журнал(pk) == {}

    # Возврат — ровно один раз, журнал денег сходится в ноль
    assert _uzum(сайт, "reverse", {"transId": "sec-race"})[1]["errorCode"] == 10018
    assert all(total == 0 for total in _журнал(pk).values()), _журнал(pk)
    [(возвратов,)] = sql(
        "select count(*) from market_ledger where order_id = %s and account = 'refund_payable' "
        "and amount > 0",
        [pk],
    )
    assert возвратов == (1 if _статус(number) == "refunded" else 0)


# ── Выплаты ─────────────────────────────────────────────────────────


@нужна_база
def test_выплату_двигает_только_касса(сайт):
    готовая = _готовая(сайт)
    выплата, продавец = готовая["выплата"], готовая["продавец"]
    _создать(_кассир(1), продавец, 1_000)
    черновик = _выплаты(продавец)[-1][0]

    for роль in ("moderator", "support", "warehouse", "admin", "finance"):
        uid = _сотрудник(роль)
        assert _выплата(uid, черновик, "approve")["status"] == 403, роль
        assert _выплата(uid, выплата, "paid", bank_reference=f"PP-{роль}")["status"] == 403, роль
        отмена = _выплата(uid, выплата, "cancel", reason="не своя роль", not_sent="1")
        assert отмена["status"] == 403, роль

    assert [статус for _, _, статус in _выплаты(продавец)] == ["approved", "draft"]
    assert sql(
        "select count(*) from market_ledger where account = 'payout_clearing' and seller_id = %s",
        [продавец],
    ) == [(0,)]
    assert sql(
        "select count(*) from admin_actions where subject_id = any(%s) "
        "and action in ('payout_approved', 'payout_paid', 'payout_cancelled') "
        "and user_role <> 'cashier'",
        [[выплата, черновик]],
    ) == [(0,)]

    # Суперадмин — тоже «два человека»: свою выплату не подтвердить
    супер = _сотрудник("superadmin")
    _создать(супер, продавец, 1_000)
    своя = _выплаты(продавец)[-1][0]
    assert "Подтверждает другой кассир" in _выплата(супер, своя, "approve")["body"]
    assert _выплаты(продавец)[-1][2] == "draft"

    # Отмена подтверждённой — тоже в журнале действий: кто, сумма, продавец
    отменена = _выплата(_кассир(2), выплата, "cancel", reason="продавец попросил", not_sent="1")
    assert отменена["status"] == 302
    запись = журнал("payout_cancelled")
    assert запись["section"] == "market_cash" and запись["user_role"] == "cashier"
    assert запись["changes"]["before"]["status"] == "approved"
    assert запись["changes"]["after"]["seller_id"] == продавец
    assert запись["changes"]["after"]["amount"] == 1_000_000
