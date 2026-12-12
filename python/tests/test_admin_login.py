"""
Шаг 67: вход в админку на Django (savdex/adminlogin.py) вместо Filament.

Настоящая база PostgreSQL, Django в отдельном процессе со своей сессией
Laravel. Проверяется:

- сотрудник входит почтой в любом регистре и попадает туда, куда шёл;
  вход пишет сессию Laravel — он вошёл и на сайт;
- неверный пароль, не сотрудник, заблокированный — «неверная почта или
  пароль», сессии нет;
- с выданным паролем — на его смену (RequirePasswordChange);
- вошедший на сайт сотрудник проходит в админку без повторного входа;
  не сотруднику — 403;
- служебную учётку (ИИ-помощник Лиана) не пускают ни паролем, ни
  сессией сайта;
- выход — из админки и с сайта разом;
- больше пяти попыток в минуту — 429.

Нужен PostgreSQL (SAVDEX_PARITY_PG_URL); общая часть — в pg_admin.py.
"""

from __future__ import annotations

import itertools
import json
import subprocess
import sys
import time
from typing import Any

import pytest

from .pg_admin import PYTHON, ОКРУЖЕНИЕ, sql, нужна_база, свежая_база
from .web_site import адрес

pytestmark = нужна_база

ПАРОЛЬ = "Tashkent-2026!"

#: Django с чистым браузером: шаги — (метод, адрес, данные); у POST на
#: страницу входа токен сессии подставляется со страницы входа
ПРОБА = """
import json, re, sys
import django
django.setup()
from django.test import Client
from savdex import bridge

steps = json.loads(sys.argv[1])
client = Client(HTTP_X_FORWARDED_FOR=sys.argv[2])
out = []
token = ""

for method, url, data in steps:
    if method == "sql-revoke":
        # Права снимает владелец базы: у роли Django на users их нет
        import os, psycopg
        with psycopg.connect(os.environ["DB_URL"], autocommit=True) as db:
            db.execute("update users set is_admin = false where email = 'buyer@savdex.uz'")
        out.append({})
        continue
    if method == "sql-reset":
        # Пароль сбросили по ссылке с другого устройства: новый хэш, сессии закрыты
        import os, psycopg
        with psycopg.connect(os.environ["DB_URL"], autocommit=True) as db:
            db.execute("update users set password = %s where email = %s", [data, url])
            db.execute(
                "delete from sessions where user_id = (select id from users where email = %s)",
                [url],
            )
        out.append({})
        continue
    if method == "sql-role":
        # Роль сменили в панели, пока человек был на сайте
        import os, psycopg
        with psycopg.connect(os.environ["DB_URL"], autocommit=True) as db:
            db.execute("update users set admin_role = %s where email = %s", [data, url])
        out.append({})
        continue
    if method == "drop-admin-cookie":
        client.cookies.pop(bridge.COOKIE, None)
        out.append({})
        continue
    if method == "post" and url.startswith("/py/admin/login/"):
        data = {"_token": token, **(data or {})}
    r = client.get(url) if method == "get" else client.post(url, data or {})
    body = r.content.decode(errors="replace")
    found = re.search(r'name="_token" value="([^"]+)"', body)
    if found:
        token = found.group(1)
    out.append({
        "status": r.status_code,
        "location": r.get("Location"),
        "body": body,
        "admin_cookie": bool(r.cookies.get(bridge.COOKIE) and r.cookies[bridge.COOKIE].value),
    })

print(json.dumps(out, ensure_ascii=False))
"""


@pytest.fixture(scope="module")
def люди() -> dict[str, int]:
    свежая_база()
    import bcrypt

    hashed = bcrypt.hashpw(ПАРОЛЬ.encode(), bcrypt.gensalt(4)).decode().replace("$2b$", "$2y$")
    ids: dict[str, int] = {}

    for name, is_admin, role, status, must_change in (
        ("admin", True, "content_manager", "active", False),
        ("fresh", True, "support", "active", True),
        ("blocked", True, "support", "blocked", False),
        ("buyer", False, None, "active", False),
        ("liana", True, "liana", "active", False),
    ):
        [(uid,)] = sql(
            "insert into users (name, email, password, is_admin, admin_role, status, "
            "must_change_password, email_verified_at, created_at, updated_at) values "
            "(%s, %s, %s, %s, %s, %s, %s, now(), now(), now()) returning id",
            [name, f"{name}@savdex.uz", hashed, is_admin, role, status, must_change],
        )
        ids[name] = int(uid)

    return ids


_адреса = itertools.count(10)


def браузер(
    *steps: list[Any], ip: str | None = None, env: dict[str, str] | None = None
) -> list[dict[str, Any]]:
    # Свой адрес на каждый браузер: счётчик частоты считает по IP
    ip = ip or f"203.0.113.{next(_адреса)}"
    вывод = subprocess.run(
        [sys.executable, "-c", ПРОБА, json.dumps(list(steps)), ip],
        cwd=PYTHON,
        env={
            **ОКРУЖЕНИЕ,
            "PYTHONPATH": str(PYTHON),
            "DJANGO_SETTINGS_MODULE": "savdex.settings",
            # Как на боевом: вход пишет сессию Laravel в таблицу sessions,
            # счётчик частоты — в файловый кэш
            "SESSION_DRIVER": "database",
            "CACHE_STORE": "file",
            **(env or {}),
        },
        capture_output=True,
        text=True,
        check=True,
    ).stdout

    return list(json.loads(вывод.splitlines()[-1]))


def вход(email: str, password: str = ПАРОЛЬ, next_: str = "/py/admin/geo/country/") -> list[Any]:
    return ["post", "/py/admin/login/", {"email": email, "password": password, "next": next_}]


def test_вход_сотрудника_и_сессия_сайта(люди):
    sql("truncate login_attempts")
    без_входа, форма, ответ, раздел, кто, снова, _, без_куки = браузер(
        ["get", "/py/admin/geo/country/", None],
        ["get", "/py/admin/login/?next=/py/admin/geo/country/", None],
        вход("  Admin@SavdEx.uz "),
        ["get", "/py/admin/", None],
        ["get", "/py/whoami", None],
        ["get", "/py/admin/", None],
        ["drop-admin-cookie", "", None],
        ["get", "/py/admin/", None],
    )

    assert без_входа["status"] == 302
    assert без_входа["location"] == "/py/admin/login/?next=/py/admin/geo/country/"
    assert форма["status"] == 200 and 'name="_token"' in форма["body"]
    assert ответ["status"] == 302 and ответ["location"] == "/py/admin/geo/country/"
    assert ответ["admin_cookie"]
    assert раздел["status"] == 200 and "admin" in раздел["body"]
    # Вход в админку — вход и на сайт: одна сессия Laravel
    assert json.loads(кто["body"])["user_id"] == люди["admin"]
    assert снова["status"] == 200
    # Кука админки пропала, сессия сайта осталась — пускает и выдаёт куку
    assert без_куки["status"] == 200 and без_куки["admin_cookie"]


@pytest.mark.parametrize(
    ("email", "password"),
    [
        ("admin@savdex.uz", "wrong-password"),
        ("buyer@savdex.uz", ПАРОЛЬ),
        ("blocked@savdex.uz", ПАРОЛЬ),
        ("nobody@savdex.uz", ПАРОЛЬ),
        # Служебная учётка: верный пароль, а ответ — как на неверный
        ("liana@savdex.uz", ПАРОЛЬ),
    ],
)
def test_отказ_без_подсказки(люди, email, password):
    sql("truncate login_attempts")
    _, ответ, кто = браузер(
        ["get", "/py/admin/login/", None],
        вход(email, password),
        ["get", "/py/whoami", None],
    )

    assert ответ["status"] == 422 and "Неверная почта или пароль." in ответ["body"]
    assert not ответ["admin_cookie"]
    assert json.loads(кто["body"])["authenticated"] is False


def test_перебор_с_разных_адресов_отправляет_на_сайт(люди):
    """
    Двадцать неудач по учётке с чужих адресов: капчи у админки нет — даже
    с верным паролем вход только через сайт; попытка не засчитывается.
    """
    sql("truncate login_attempts")

    for n in range(20):
        sql(
            "insert into login_attempts (email, ip, successful, created_at) "
            "values ('admin@savdex.uz', %s, false, now() - interval '1 minute')",
            [f"198.51.100.{n + 1}"],
        )

    _, ответ, кто = браузер(
        ["get", "/py/admin/login/", None],
        вход("admin@savdex.uz"),
        ["get", "/py/whoami", None],
        env={"CAPTCHA_ENABLED": "true"},
    )

    assert ответ["status"] == 422 and "Войдите через" in ответ["body"]
    assert not ответ["admin_cookie"]
    assert json.loads(кто["body"])["authenticated"] is False
    assert sql("select count(*) from login_attempts")[0][0] == 20


def test_выданный_пароль_на_смену(люди):
    sql("truncate login_attempts")
    _, ответ, раздел = браузер(
        ["get", "/py/admin/login/", None],
        вход("fresh@savdex.uz"),
        ["get", "/py/admin/", None],
    )

    assert ответ["status"] == 302 and ответ["location"] == "/password/change"
    assert not ответ["admin_cookie"]
    # Вошёл на сайт, но в админку — только после смены пароля
    assert раздел["status"] == 302 and раздел["location"] == "/password/change"


def test_права_сняли_сессия_сайта_осталась_403(люди):
    sql("truncate login_attempts")
    sql("update users set is_admin = true where id = %s", [люди["buyer"]])
    try:
        _, ответ, _, _, раздел = браузер(
            ["get", "/py/admin/login/", None],
            вход("buyer@savdex.uz"),
            ["sql-revoke", "", None],
            ["drop-admin-cookie", "", None],
            ["get", "/py/admin/", None],
        )
    finally:
        sql("update users set is_admin = false where id = %s", [люди["buyer"]])

    assert ответ["status"] == 302
    # Вошёл на сайт, но сотрудником больше не числится — 403, а не круг входа
    assert раздел["status"] == 403 and "нет доступа к админке" in раздел["body"]


def test_служебной_учётке_панель_закрыта_и_с_сессией_сайта(люди):
    """Роль сменили на служебную — прежняя сессия в панель больше не пускает."""
    sql("truncate login_attempts")
    sql("update users set is_admin = true, admin_role = 'support' where id = %s", [люди["buyer"]])
    try:
        _, ответ, _, _, раздел = браузер(
            ["get", "/py/admin/login/", None],
            вход("buyer@savdex.uz"),
            ["sql-role", "buyer@savdex.uz", "liana"],
            ["drop-admin-cookie", "", None],
            ["get", "/py/admin/", None],
        )
    finally:
        sql(
            "update users set is_admin = false, admin_role = null where id = %s",
            [люди["buyer"]],
        )

    assert ответ["status"] == 302
    assert раздел["status"] == 403 and "нет доступа к админке" in раздел["body"]


def test_выход_из_админки_и_с_сайта(люди):
    sql("truncate login_attempts")
    _, ответ, выход, кто, раздел = браузер(
        ["get", "/py/admin/login/", None],
        вход("admin@savdex.uz"),
        ["post", "/py/admin/logout/", None],
        ["get", "/py/whoami", None],
        ["get", "/py/admin/", None],
    )

    assert ответ["status"] == 302
    assert выход["status"] == 302 and выход["location"] == "/py/admin/login/"
    assert json.loads(кто["body"]).get("user_id") is None
    assert раздел["status"] == 302 and раздел["location"].startswith("/py/admin/login/")


def test_сброс_пароля_закрывает_админку(люди):
    sql("truncate login_attempts")
    import bcrypt

    прежний = sql("select password from users where id = %s", [люди["admin"]])[0][0]
    новый = bcrypt.hashpw(b"Another-2026!", bcrypt.gensalt(4)).decode().replace("$2b$", "$2y$")
    try:
        _, ответ, раздел, _, после = браузер(
            ["get", "/py/admin/login/", None],
            вход("admin@savdex.uz"),
            ["get", "/py/admin/", None],
            ["sql-reset", "admin@savdex.uz", новый],
            ["get", "/py/admin/", None],
        )
    finally:
        sql("update users set password = %s where id = %s", [прежний, люди["admin"]])

    assert ответ["admin_cookie"] and раздел["status"] == 200
    # Кука админки ещё не истекла, но пароль с тех пор другой — снова вход
    assert после["status"] == 302 and после["location"].startswith("/py/admin/login/")


def test_частота_попыток(люди):
    sql("truncate login_attempts")

    # Отказ 429 — страница ошибки с манифестом сборки фронта: без сборки
    # (CI) он подставной
    with адрес():
        ответы = браузер(
            ["get", "/py/admin/login/", None],
            *[вход("admin@savdex.uz", f"wrong-{n}") for n in range(6)],
            # Свой адрес на каждый запуск: счётчик живёт минуту в общем кэше
            ip=f"198.51.100.{int(time.time()) % 250 + 1}",
        )

    assert [r["status"] for r in ответы[1:6]] == [422] * 5
    assert ответы[6]["status"] == 429
