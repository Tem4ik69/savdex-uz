"""
Вход в админку Django по её куке (savdex/bridge.py), база PostgreSQL.

Django — в отдельном процессе, с тем же APP_KEY и той же базой, как на
сервере. Пользователи заводятся прямо в базе: сотрудник,
заблокированный, с невыданным ещё паролем, удалённый, не сотрудник.

Нужен PostgreSQL (SAVDEX_PARITY_PG_URL).
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from .pg_admin import свежая_база

PYTHON = Path(__file__).resolve().parents[1]
АДРЕС = os.environ.get("SAVDEX_PARITY_PG_URL", "")
KEY = b"bridge-parity-key-0123456789abcd"
APP_KEY = "base64:" + base64.b64encode(KEY).decode()

pytestmark = pytest.mark.skipif(
    not АДРЕС,
    reason="нет SAVDEX_PARITY_PG_URL — проверка требует PostgreSQL",
)

ОКРУЖЕНИЕ = {
    **os.environ,
    "APP_KEY": APP_KEY,
    "DB_CONNECTION": "pgsql",
    "DB_URL": АДРЕС,
    "DJANGO_DATABASE_URL": АДРЕС,
    "CACHE_STORE": "array",
    "SESSION_DRIVER": "array",
    "QUEUE_CONNECTION": "sync",
}

#: Django в отдельном процессе, как на сервере: входит кукой админки и
#: открывает раздел. Печатает ответы JSON-ом
ПРОБА = """
import json, os, sys
import django
django.setup()
import psycopg
from django.test import Client

steps = json.loads(sys.argv[1])
client = Client()
out = []

for step in steps:
    if step[0] == "login":
        # Кука, как её ставит страница входа: номер и отпечаток пароля
        from django.db import connection
        from savdex import bridge
        with connection.cursor() as cursor:
            cursor.execute("select password, remember_token from users where id = %s", [step[1]])
            password, token = cursor.fetchone()
        cookie = bridge.session_cookie(step[1], bridge.stamp(password, token))
        client.cookies[bridge.COOKIE] = cookie
        out.append(cookie)
        continue
    elif step[0] == "cookie":
        client.cookies["savdex_py_admin"] = step[1]
        out.append(None)
        continue
    elif step[0] == "sql":
        # Отдельным соединением, как правка из другого процесса: из
        # самого Django запись в users не пропустит предохранитель
        with psycopg.connect(os.environ["DJANGO_DATABASE_URL"], autocommit=True) as c:
            c.execute(step[1])
        out.append(None)
        continue
    else:
        r = client.get(step[1])

    out.append({"status": r.status_code, "location": r.get("Location"),
                "body": r.content.decode()})

print(json.dumps(out, ensure_ascii=False))
"""


@pytest.fixture(scope="module", autouse=True)
def база():
    свежая_база()


def _sql(query: str) -> list[tuple[Any, ...]]:
    import psycopg

    with psycopg.connect(АДРЕС, autocommit=True) as соединение:
        курсор = соединение.execute(query)

        return курсор.fetchall() if курсор.description else []


def _сотрудник(email: str, **поля: Any) -> int:
    значения = {
        "name": "Анна",
        "email": email,
        "password": "x",
        "is_admin": True,
        "admin_role": "content_manager",
        "status": "active",
        "must_change_password": False,
    } | поля
    столбцы = ", ".join(значения)
    места = ", ".join(["%s"] * len(значения))

    import psycopg

    with psycopg.connect(АДРЕС, autocommit=True) as соединение:
        соединение.execute("delete from users where email = %s", [email])
        row = соединение.execute(
            f"insert into users ({столбцы}, created_at, updated_at) "
            f"values ({места}, now(), now()) returning id",
            list(значения.values()),
        ).fetchone()

    assert row is not None

    return int(row[0])


def _django(*steps: list[Any], app_key: str = APP_KEY) -> list[Any]:
    вывод = subprocess.run(
        [sys.executable, "-c", ПРОБА, json.dumps(steps)],
        cwd=PYTHON,
        env={
            **ОКРУЖЕНИЕ,
            "APP_KEY": app_key,
            "DJANGO_SETTINGS_MODULE": "savdex.settings",
            "PYTHONPATH": str(PYTHON),
        },
        capture_output=True,
        text=True,
        check=True,
    ).stdout

    return json.loads(вывод)


def test_сотрудник_входит():
    uid = _сотрудник("anna@savdex.uz", admin_permissions=json.dumps({"grant": ["plans.view"]}))

    _, раздел = _django(["login", uid], ["get", "/py/admin/"])

    assert раздел["status"] == 200, раздел
    assert "Анна" in раздел["body"] and "Контент-менеджер" in раздел["body"]
    # Контент-менеджеру справочники выданы — раздел стран виден
    assert "Страны" in раздел["body"]


@pytest.mark.parametrize(
    "поля",
    [
        pytest.param({"status": "blocked"}, id="заблокирован"),
        pytest.param({"must_change_password": True}, id="не сменил выданный пароль"),
        pytest.param({"is_admin": False}, id="не сотрудник"),
        pytest.param({"deleted_at": "2026-01-01 00:00:00"}, id="удалён"),
    ],
)
def test_кому_нельзя_кука_не_помогает(поля):
    uid = _сотрудник("nope@savdex.uz", **поля)

    _, раздел = _django(["login", uid], ["get", "/py/admin/"])

    assert раздел["status"] == 302, раздел
    assert раздел["location"].startswith("/py/admin/login/?next=")


def test_кука_подписанная_другим_ключом():
    uid = _сотрудник("key@savdex.uz")
    [cookie] = _django(["login", uid])

    _, свой = _django(["cookie", cookie], ["get", "/py/admin/"])
    _, чужой = _django(
        ["cookie", cookie],
        ["get", "/py/admin/"],
        app_key="base64:" + base64.b64encode(b"z" * 32).decode(),
    )

    assert свой["status"] == 200
    assert чужой["status"] == 302


def test_закрытые_входы_закрывают_и_админку():
    """Вошёл, потом все входы закрыли (editing.end_everywhere) — кука не годится."""
    uid = _сотрудник("closed@savdex.uz", remember_token="прежний")

    _, до, _, после = _django(
        ["login", uid],
        ["get", "/py/admin/"],
        ["sql", f"update users set remember_token = 'новый' where id = {uid}"],
        ["get", "/py/admin/"],
    )

    assert до["status"] == 200
    assert после["status"] == 302 and после["location"].startswith("/py/admin/login/?next=")


def test_блокировка_действует_сразу():
    """Вошёл, потом заблокировали — следующий же запрос уже не пускает."""
    uid = _сотрудник("later@savdex.uz")

    _, до, _, после = _django(
        ["login", uid],
        ["get", "/py/admin/"],
        ["sql", f"update users set status = 'blocked' where id = {uid}"],
        ["get", "/py/admin/"],
    )

    assert до["status"] == 200
    assert после["status"] == 302 and после["location"].startswith("/py/admin/login/?next=")
