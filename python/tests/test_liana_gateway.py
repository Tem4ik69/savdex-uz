"""
Шлюз Лианы /py/liana/mcp (savdex/liana) на настоящем PostgreSQL.

- без отпечатка ключа или не в процессе админки адреса нет (404);
  без ключа и с чужим — 401; GET — 405;
- initialize, уведомление (202), tools/list, tools/call — по протоколу MCP;
- узбекские записи: ни имён, ни телефонов, ни почт, ни заметок, ни
  переписки — ни в одной функции; иностранные — целиком;
- поиск по спрятанному имени ничего не находит;
- отозванное право убирает функцию и прячет раздел в карточках;
  заблокированная учётка — 403;
- второй замок задерживает ответ с узбекским телефоном.

Нужен PostgreSQL (SAVDEX_PARITY_PG_URL); общая часть — в pg_admin.py.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import subprocess
import sys
from typing import Any

import pytest

from . import factories
from .pg_admin import PYTHON, ОКРУЖЕНИЕ, sql, нужна_база, свежая_база, страна

pytestmark = нужна_база

КЛЮЧ = "liana-test-key-0123456789abcdef"
ШЛЮЗ = "/py/liana/mcp"
ВКЛЮЧЁН = {
    "SAVDEX_ROLE": "admin",
    "LIANA_MCP_KEY_SHA256": hashlib.sha256(КЛЮЧ.encode()).hexdigest(),
}

#: Django в отдельном процессе: шаги — (метод, тело JSON или None, ключ)
ПРОБА = """
import json, os, sys
import django
django.setup()
from django.test import Client

client = Client(HTTP_X_FORWARDED_FOR=os.environ["ПРОБА_АДРЕС"])
out = []
for method, body, key in json.loads(sys.argv[1]):
    headers = {"HTTP_AUTHORIZATION": f"Bearer {key}"} if key else {}
    if method == "get":
        r = client.get("/py/liana/mcp", **headers)
    else:
        text = body if isinstance(body, str) else json.dumps(body)
        r = client.post("/py/liana/mcp", data=text, content_type="application/json", **headers)
    out.append({"status": r.status_code, "body": r.content.decode(errors="replace")})
print(json.dumps(out, ensure_ascii=False))
"""

#: Чего не должно быть ни в одном ответе: имена, телефоны, почты,
#: заметки узбекских клиентов
УЗБЕКСКОЕ = (
    "Алишер",
    "Каримов",
    "Нодира",
    "Юсупова",
    "901234567",
    "909998877",
    "alisher@",
    "nodira@",
    "заметка-узбек",
    "переписка-узбек",
    "31234567890123",
)


def шлюз(*steps: tuple[str, Any, str | None], env: dict[str, str] | None = None) -> list[Any]:
    вывод = subprocess.run(
        [sys.executable, "-c", ПРОБА, json.dumps(steps)],
        cwd=PYTHON,
        env={
            **ОКРУЖЕНИЕ,
            "DJANGO_SETTINGS_MODULE": "savdex.settings",
            "PYTHONPATH": str(PYTHON),
            # Счётчик неверных ключей — по сети, а его файл переживает запуск
            # тестов: у каждой пробы сеть своя
            "ПРОБА_АДРЕС": f"2001:db8:{secrets.token_hex(2)}:{secrets.token_hex(2)}::1",
            **ВКЛЮЧЁН,
            **(env if env is not None else {}),
        },
        capture_output=True,
        text=True,
    )
    assert вывод.returncode == 0, вывод.stderr[-3000:]

    return list(json.loads(вывод.stdout.splitlines()[-1]))


def вызов(name: str, arguments: dict[str, Any] | None = None, n: int = 1) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": n,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments or {}},
    }


def результат(ответ: dict[str, Any]) -> tuple[bool, Any]:
    """(ошибка ли, данные): текст результата — JSON."""
    assert ответ["status"] == 200, ответ
    result = json.loads(ответ["body"])["result"]
    text = result["content"][0]["text"]

    return result["isError"], (text if result["isError"] else json.loads(text))


@pytest.fixture(scope="module")
def crm() -> dict[str, int]:
    свежая_база()
    китай = страна("CN", {"ru": "Китай"})
    ids: dict[str, int] = {}

    [(ids["liana"],)] = sql(
        "insert into users (name, email, password, is_admin, admin_role, status, "
        "created_at, updated_at) values ('Лиана', 'liana@savdex.uz', 'x', true, 'liana', "
        "'active', now(), now()) returning id"
    )
    [(ids["manager"],)] = sql(
        "insert into users (name, email, password, is_admin, admin_role, status, "
        "created_at, updated_at) values ('Менеджер Шерзод', 'sales@savdex.uz', 'x', true, "
        "'sales', 'active', now(), now()) returning id"
    )
    ids["uz"] = factories.компания(
        name="ООО «Цемент Сервис»",
        tin="301234567",
        phone="+998 90 999 88 77",
        email="nodira@cement.uz",
        contact_person="Нодира Юсупова",
        website="https://cement.uz",
    )
    ids["ip"] = factories.компания(
        name="ИП Каримов Алишер", legal_form="individual", tin="31234567890123"
    )
    ids["cn"] = factories.компания(
        name="Shanghai Steel Co",
        tin="91310000MA1FL0000X",
        phone="+86 21 5555 0000",
        email="sales@steel.cn",
        contact_person="Wang Wei",
        website="https://steel.cn",
        country_id=китай,
    )

    def вставить(table: str, **поля: Any) -> int:
        колонки = list(поля)
        [(pk,)] = sql(
            f"insert into {table} ({', '.join(колонки)}, created_at, updated_at) "
            f"values ({', '.join(['%s'] * len(колонки))}, now(), now()) returning id",
            list(поля.values()),
        )

        return int(pk)

    ids["contact_uz"] = вставить(
        "crm_contacts",
        company_id=ids["uz"],
        name="Алишер Каримов",
        position="Директор",
        phone="+998 90 123 45 67",
        email="alisher@cement.uz",
        note="заметка-узбек",
    )
    ids["contact_cn"] = вставить(
        "crm_contacts",
        company_id=ids["cn"],
        name="Wang Wei",
        position="Sales",
        phone="+86 138 0013 8000",
        email="wang@steel.cn",
    )
    ids["lead_uz"] = вставить(
        "crm_leads",
        title="Цемент М400 для Алишер Каримов, 90 123 45 67",
        source="site",
        company_id=ids["uz"],
        contact_id=ids["contact_uz"],
        contact_name="Алишер Каримов",
        contact_phone="+998 90 123 45 67",
        contact_email="alisher@cement.uz",
        owner_id=ids["manager"],
        status="new",
        note="заметка-узбек",
    )
    ids["lead_cn"] = вставить(
        "crm_leads",
        title="Steel pipes from Wang Wei",
        source="email",
        company_id=ids["cn"],
        contact_id=ids["contact_cn"],
        contact_name="Wang Wei",
        contact_phone="+86 138 0013 8000",
        owner_id=ids["manager"],
        status="new",
        note="foreign note",
    )
    ids["deal_uz"] = вставить(
        "crm_deals",
        title="Поставка цемента — Каримов",
        company_id=ids["uz"],
        contact_id=ids["contact_uz"],
        lead_id=ids["lead_uz"],
        owner_id=ids["manager"],
        amount=150_000_000,
        currency="UZS",
        stage="negotiation",
        note="заметка-узбек",
    )
    ids["task_uz"] = вставить(
        "crm_tasks",
        title="Позвонить Алишеру",
        description="заметка-узбек",
        assignee_id=ids["manager"],
        due_at="2026-01-01 09:00:00",
        subject_type="App\\Models\\Crm\\Lead",
        subject_id=ids["lead_uz"],
    )
    # Без лида и сделки, а в названии — человек, известный CRM по базе клиентов
    ids["task_free"] = вставить(
        "crm_tasks",
        title="Передать Нодире прайс",
        assignee_id=ids["manager"],
        due_at="2026-01-02 09:00:00",
    )
    ids["talk_uz"] = вставить(
        "crm_communications",
        type="call",
        happened_at="2026-12-10 09:00:00",
        summary="переписка-узбек",
        body="переписка-узбек",
        author_id=ids["manager"],
        contact_id=ids["contact_uz"],
        subject_type="App\\Models\\Crm\\Lead",
        subject_id=ids["lead_uz"],
    )
    ids["talk_cn"] = вставить(
        "crm_communications",
        type="email",
        happened_at="2026-12-11 09:00:00",
        summary="Price list sent",
        body="Wang Wei asked for a discount",
        author_id=ids["manager"],
        contact_id=ids["contact_cn"],
        subject_type="App\\Models\\Crm\\Lead",
        subject_id=ids["lead_cn"],
    )
    ids["prospect_company"] = вставить(
        "crm_prospects",
        kind="company",
        name="ООО «Кирпич Завод»",
        tin="302345678",
        contact_person="Нодира Юсупова",
        phone="90 998 77 66",
        email="nodira@kirpich.uz",
        city="Самарканд",
        industry="Стройматериалы",
        source="Лиана",
        note="заметка-узбек",
    )
    ids["prospect_person"] = вставить(
        "crm_prospects",
        kind="person",
        name="Каримов Алишер",
        phone="+998 90 123 45 67",
        source="Лиана",
    )

    return ids


def _без_узбекского(тело: str) -> None:
    for значение in УЗБЕКСКОЕ:
        assert значение not in тело, значение


def test_выключен_и_чужие(crm):
    без_отпечатка = шлюз(("post", {}, КЛЮЧ), env={"LIANA_MCP_KEY_SHA256": ""})
    не_админка = шлюз(("post", {}, КЛЮЧ), env={"SAVDEX_ROLE": ""})
    без_ключа, чужой, get = шлюз(("post", {}, None), ("post", {}, "чужой"), ("get", None, КЛЮЧ))

    assert без_отпечатка[0]["status"] == 404
    assert не_админка[0]["status"] == 404
    assert без_ключа["status"] == 401 and чужой["status"] == 401
    assert get["status"] == 405


def test_чужие_ключи_не_закрывают_шлюз_лиане(crm):
    """Все клиенты Anthropic — из одних сетей: неверные ключи считаются, верный — проходит."""
    пинг = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    *чужие, лиана = шлюз(
        *[("post", пинг, f"чужой-{n}") for n in range(12)],
        ("post", пинг, КЛЮЧ),
        # Как на боевом: счётчик — в файловом кэше
        env={"CACHE_STORE": "file"},
    )

    assert [о["status"] for о in чужие] == [401] * 10 + [429] * 2
    assert лиана["status"] == 200 and json.loads(лиана["body"])["result"] == {}


def test_протокол(crm):
    начало, уведомление, список, пинг, нет_метода, нет_функции, мусор = шлюз(
        (
            "post",
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "claude", "version": "1"},
                },
            },
            КЛЮЧ,
        ),
        ("post", {"jsonrpc": "2.0", "method": "notifications/initialized"}, КЛЮЧ),
        ("post", {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, КЛЮЧ),
        ("post", {"jsonrpc": "2.0", "id": 3, "method": "ping"}, КЛЮЧ),
        ("post", {"jsonrpc": "2.0", "id": 4, "method": "resources/list"}, КЛЮЧ),
        ("post", вызов("savdex_drop_everything", n=5), КЛЮЧ),
        ("post", "{не json", КЛЮЧ),
    )

    init = json.loads(начало["body"])["result"]
    assert init["protocolVersion"] == "2025-06-18"
    assert init["capabilities"] == {"tools": {"listChanged": False}}
    assert "Узбекистан" in init["instructions"]
    assert уведомление["status"] == 202 and уведомление["body"] == ""
    функции = json.loads(список["body"])["result"]["tools"]
    assert [f["name"] for f in функции] == [
        "savdex_crm_overview",
        "savdex_crm_find",
        "savdex_crm_leads",
        "savdex_crm_lead",
        "savdex_crm_deals",
        "savdex_crm_deal",
        "savdex_crm_tasks",
        "savdex_company",
        "savdex_crm_prospects",
    ]
    assert all(f["annotations"]["readOnlyHint"] for f in функции)
    assert json.loads(пинг["body"])["result"] == {}
    assert json.loads(нет_метода["body"])["error"]["code"] == -32601
    assert json.loads(нет_функции["body"])["error"]["code"] == -32602
    assert мусор["status"] == 400


def test_узбекское_не_уходит_иностранное_целиком(crm):
    ответы = шлюз(
        ("post", вызов("savdex_crm_overview"), КЛЮЧ),
        ("post", вызов("savdex_crm_leads"), КЛЮЧ),
        ("post", вызов("savdex_crm_lead", {"id": crm["lead_uz"]}), КЛЮЧ),
        ("post", вызов("savdex_crm_lead", {"id": crm["lead_cn"]}), КЛЮЧ),
        ("post", вызов("savdex_crm_deals"), КЛЮЧ),
        ("post", вызов("savdex_crm_deal", {"id": crm["deal_uz"]}), КЛЮЧ),
        ("post", вызов("savdex_crm_tasks", {"state": "overdue"}), КЛЮЧ),
        ("post", вызов("savdex_company", {"id": crm["uz"]}), КЛЮЧ),
        ("post", вызов("savdex_company", {"id": crm["ip"]}), КЛЮЧ),
        ("post", вызов("savdex_company", {"id": crm["cn"]}), КЛЮЧ),
        ("post", вызов("savdex_crm_prospects", {"source": "Лиана"}), КЛЮЧ),
    )

    for ответ in ответы:
        ошибка, _ = результат(ответ)
        assert not ошибка, ответ["body"]
        _без_узбекского(ответ["body"])

    (
        обзор,
        лиды,
        лид_уз,
        лид_кн,
        сделки,
        сделка,
        задачи,
        компания_уз,
        ип,
        компания_кн,
        база,
    ) = (результат(ответ)[1] for ответ in ответы)

    assert {s["code"]: s["count"] for s in обзор["leads_by_stage"]} == {"new": 2}
    assert обзор["deals_by_stage"][0]["amount"] == 150_000_000
    assert {lead["id"] for lead in лиды["leads"]} == {crm["lead_uz"], crm["lead_cn"]}

    уз = лид_уз["lead"]
    assert уз["foreign"] is False
    assert уз["title"] == "Цемент М400 для [имя], [•••]"
    assert уз["company"]["name"] == "ООО «Цемент Сервис»" and уз["company"]["tin"] == "301234567"
    assert уз["contact"] == {
        "id": crm["contact_uz"],
        "label": f"контакт №{crm['contact_uz']}",
        "hidden": уз["contact"]["hidden"],
    }
    assert уз["owner"] == {"id": crm["manager"], "role": "Отдел продаж"}
    assert [t["title"] for t in уз["tasks"]] == ["Позвонить [имя]у"]
    assert уз["communications"][0]["type"] == "Звонок"
    assert уз["deals"] == [{"id": crm["deal_uz"], "stage": уз["deals"][0]["stage"]}]

    кн = лид_кн["lead"]
    assert кн["foreign"] is True
    assert кн["contact"]["name"] == "Wang Wei" and кн["contact"]["phone"] == "+86 138 0013 8000"
    assert кн["note"] == "foreign note"
    assert кн["communications"][0]["body"] == "Wang Wei asked for a discount"

    assert сделки["deals"][0]["amount"] == 150_000_000
    assert сделка["deal"]["title"] == "Поставка цемента — [имя]"
    assert [(t["title"], (t["subject"] or {}).get("id")) for t in задачи["tasks"]] == [
        ("Позвонить [имя]у", crm["lead_uz"]),
        ("Передать [имя] прайс", None),
    ]
    assert all(t["overdue"] for t in задачи["tasks"])
    assert компания_уз["company"]["website"] == "https://cement.uz"
    assert "phone" not in компания_уз["company"]
    assert ип["company"]["name"] == f"физлицо №{crm['ip']}" and "tin" not in ип["company"]
    assert компания_кн["company"]["contact_person"] == "Wang Wei"
    assert {p["name"] for p in база["prospects"]} == {
        "ООО «Кирпич Завод»",
        f"запись №{crm['prospect_person']}",
    }


def test_поиск_не_подтверждает_спрятанное(crm):
    по_имени, по_слову, по_инн = шлюз(
        ("post", вызов("savdex_crm_find", {"query": "Каримов"}), КЛЮЧ),
        ("post", вызов("savdex_crm_find", {"query": "цемент"}), КЛЮЧ),
        ("post", вызов("savdex_crm_find", {"query": "301234567"}), КЛЮЧ),
    )

    _, имя = результат(по_имени)
    assert имя["companies"] == [] and имя["leads"] == [] and имя["deals"] == []
    assert имя["prospects"] == []
    _без_узбекского(по_имени["body"])

    _, слово = результат(по_слову)
    assert [lead["id"] for lead in слово["leads"]] == [crm["lead_uz"]]
    assert [deal["id"] for deal in слово["deals"]] == [crm["deal_uz"]]
    assert [c["id"] for c in слово["companies"]] == [crm["uz"]]

    _, инн = результат(по_инн)
    assert [c["id"] for c in инн["companies"]] == [crm["uz"]]


def test_права_и_блокировка(crm):
    sql(
        "update users set admin_permissions = %s where id = %s",
        [json.dumps({"revoke": ["leads.view", "contacts.view"]}), crm["liana"]],
    )
    try:
        список, лиды, сделка = шлюз(
            ("post", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, КЛЮЧ),
            ("post", вызов("savdex_crm_leads"), КЛЮЧ),
            ("post", вызов("savdex_crm_deal", {"id": crm["deal_uz"]}), КЛЮЧ),
        )
    finally:
        sql("update users set admin_permissions = null where id = %s", [crm["liana"]])

    имена = [f["name"] for f in json.loads(список["body"])["result"]["tools"]]
    assert "savdex_crm_leads" not in имена and "savdex_crm_deals" in имена
    ошибка, текст = результат(лиды)
    assert ошибка and "Лиды · Смотреть" in текст
    _, данные = результат(сделка)
    assert данные["deal"]["contact"] == {"id": crm["contact_uz"]}

    sql("update users set status = 'blocked' where id = %s", [crm["liana"]])
    try:
        [заблокирована] = шлюз(("post", вызов("savdex_crm_overview"), КЛЮЧ))
    finally:
        sql("update users set status = 'active' where id = %s", [crm["liana"]])

    assert заблокирована["status"] == 403


def test_замок_задерживает(crm):
    """Иностранная запись с узбекским номером в заметке — ответ не уходит."""
    sql(
        "update crm_leads set note = 'перезвонить +998 90 555 44 33' where id = %s",
        [crm["lead_cn"]],
    )
    try:
        [ответ] = шлюз(("post", вызов("savdex_crm_lead", {"id": crm["lead_cn"]}), КЛЮЧ))
    finally:
        sql("update crm_leads set note = 'foreign note' where id = %s", [crm["lead_cn"]])

    ошибка, текст = результат(ответ)
    assert ошибка and "задержан" in текст
    assert "555" not in ответ["body"]
