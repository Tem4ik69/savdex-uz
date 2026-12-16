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
body = ""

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
    if method == "sql-2fa-reset":
        # Мегаадмин сбросил второй фактор (manage.py reset_2fa)
        import os, psycopg
        with psycopg.connect(os.environ["DB_URL"], autocommit=True) as db:
            db.execute(
                "update users set two_factor_secret = null, two_factor_confirmed_at = null "
                "where email = %s",
                [url],
            )
        out.append({})
        continue
    if method == "drop-admin-cookie":
        client.cookies.pop(bridge.COOKIE, None)
        out.append({})
        continue
    if method == "2fa":
        # Код из приложения: секрет — со страницы подключения (QR и ключ) или,
        # если уже подключено, из базы; шаг — следующий за последним принятым
        import time, pyotp
        from savdex import twofactor
        shown = re.search(r'class="sx-2fa-key">([A-Z2-7 ]+)<', body)
        state = twofactor.state(data["uid"])
        secret = shown.group(1).replace(" ", "") if shown else state.secret
        step = max(int(time.time()) // 30, 0 if shown else state.last_step + 1)
        code = data.get("code") or pyotp.TOTP(secret).generate_otp(step)
        method, url = "post", "/py/admin/login/2fa/"
        data = {"code": code, "next": data.get("next", "/py/admin/geo/country/")}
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
    )
    assert вывод.returncode == 0, вывод.stderr[-3000:]

    return list(json.loads(вывод.stdout.splitlines()[-1]))


def вход(email: str, password: str = ПАРОЛЬ, next_: str = "/py/admin/geo/country/") -> list[Any]:
    return ["post", "/py/admin/login/", {"email": email, "password": password, "next": next_}]


def страница_кода(next_: str = "/py/admin/geo/country/") -> list[Any]:
    return ["get", f"/py/admin/login/2fa/?next={next_}", None]


def код(uid: int, next_: str = "/py/admin/geo/country/", code: str | None = None) -> list[Any]:
    """Ввести код второго фактора (ПРОБА считает его сама, если code не задан)."""
    return ["2fa", "", {"uid": uid, "next": next_, **({"code": code} if code else {})}]


def сбросить_2fa(uid: int) -> None:
    sql(
        "update users set two_factor_secret = null, two_factor_confirmed_at = null where id = %s",
        [uid],
    )
    sql("delete from admin_actions where user_id = %s", [uid])


def test_вход_сотрудника_и_сессия_сайта(люди):
    sql("truncate login_attempts")
    сбросить_2fa(люди["admin"])
    без_входа, форма, ответ, подключение, с_кодом, раздел, кто, снова, _, без_куки = браузер(
        ["get", "/py/admin/geo/country/", None],
        ["get", "/py/admin/login/?next=/py/admin/geo/country/", None],
        вход("  Admin@SavdEx.uz "),
        страница_кода(),
        код(люди["admin"]),
        ["get", "/py/admin/", None],
        ["get", "/py/whoami", None],
        ["get", "/py/admin/", None],
        ["drop-admin-cookie", "", None],
        ["get", "/py/admin/", None],
    )

    assert без_входа["status"] == 302
    assert без_входа["location"] == "/py/admin/login/?next=/py/admin/geo/country/"
    assert форма["status"] == 200 and 'name="_token"' in форма["body"]
    # Пароль верный — ещё не вход: на страницу кода, куки админки нет
    assert ответ["status"] == 302
    assert ответ["location"] == "/py/admin/login/2fa/?next=/py/admin/geo/country/"
    assert not ответ["admin_cookie"]
    # Второй фактор не подключён — QR-код и ключ для приложения
    assert подключение["status"] == 200 and "<svg" in подключение["body"]
    assert "sx-2fa-key" in подключение["body"]
    assert с_кодом["status"] == 302 and с_кодом["location"] == "/py/admin/geo/country/"
    assert с_кодом["admin_cookie"]
    [(секрет, когда)] = sql(
        "select two_factor_secret, two_factor_confirmed_at from users where id = %s",
        [люди["admin"]],
    )
    # Секрет в базе — только зашифрованным
    assert секрет and когда is not None
    assert секрет not in подключение["body"].replace(" ", "")
    assert sql(
        "select count(*) from admin_actions where user_id = %s and action = 'two_factor_enabled'",
        [люди["admin"]],
    ) == [(1,)]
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


@pytest.mark.parametrize("captcha", ["true", "false"])
def test_перебор_с_разных_адресов_запирает_вход_в_админку(люди, captcha):
    """
    Проверка 16.12, №1: десять неудач по учётке с чужих адресов за 15 минут
    — вход в админку закрыт и с верным паролем, включена капча или нет;
    попытка не засчитывается.
    """
    sql("truncate login_attempts")

    for n in range(10):
        sql(
            "insert into login_attempts (email, ip, successful, created_at) "
            "values ('admin@savdex.uz', %s, false, now() - interval '1 minute')",
            [f"198.51.100.{n + 1}"],
        )

    _, ответ, кто = браузер(
        ["get", "/py/admin/login/", None],
        вход("admin@savdex.uz"),
        ["get", "/py/whoami", None],
        env={"CAPTCHA_ENABLED": captcha},
    )

    assert ответ["status"] == 429 and "Слишком много неудачных попыток" in ответ["body"]
    assert not ответ["admin_cookie"]
    assert json.loads(кто["body"])["authenticated"] is False
    assert sql("select count(*) from login_attempts")[0][0] == 10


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
        _, ответ, _, с_кодом, раздел, _, после = браузер(
            ["get", "/py/admin/login/", None],
            вход("admin@savdex.uz"),
            страница_кода(),
            код(люди["admin"]),
            ["get", "/py/admin/", None],
            ["sql-reset", "admin@savdex.uz", новый],
            ["get", "/py/admin/", None],
        )
    finally:
        sql("update users set password = %s where id = %s", [прежний, люди["admin"]])

    assert ответ["status"] == 302 and с_кодом["admin_cookie"] and раздел["status"] == 200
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


# ── Второй фактор (проверка 16.12, №1) ──────────────────────────────


def test_сессия_сайта_без_кода_в_админку_не_пускает(люди):
    """Вошёл паролем (здесь или на сайте) — разделы ведут на страницу кода."""
    sql("truncate login_attempts")
    _, ответ, раздел, без_пароля = браузер(
        ["get", "/py/admin/login/", None],
        вход("admin@savdex.uz"),
        ["get", "/py/admin/geo/country/", None],
        ["get", "/py/whoami", None],
    )

    assert ответ["status"] == 302 and not ответ["admin_cookie"]
    assert раздел["status"] == 302
    assert раздел["location"] == "/py/admin/login/2fa/?next=/py/admin/geo/country/"
    assert not раздел["admin_cookie"]
    # На сайт пароль пускает, как и раньше
    assert json.loads(без_пароля["body"])["user_id"] == люди["admin"]


def test_страница_кода_без_входа_ведёт_на_пароль(люди):
    [ответ] = браузер(страница_кода())

    assert ответ["status"] == 302
    assert ответ["location"] == "/py/admin/login/?next=/py/admin/geo/country/"


def test_неверный_код_и_предел(люди):
    """Неверный код — 422 и строка журнала; пятый — дальше и верный не принимается."""
    sql("truncate login_attempts")
    сбросить_2fa(люди["admin"])
    шаги = [
        ["get", "/py/admin/login/", None],
        вход("admin@savdex.uz"),
        страница_кода(),
        *[код(люди["admin"], code="000000") for _ in range(5)],
        код(люди["admin"]),
        ["get", "/py/admin/", None],
    ]
    ответы = браузер(*шаги)
    неверные, верный, раздел = ответы[3:8], ответы[8], ответы[9]

    assert [r["status"] for r in неверные] == [422] * 5
    assert "Неверный код" in неверные[0]["body"]
    assert верный["status"] == 429 and "Слишком много неверных кодов" in верный["body"]
    assert not верный["admin_cookie"]
    assert раздел["status"] == 302 and раздел["location"].startswith("/py/admin/login/2fa/")
    assert sql(
        "select count(*) from admin_actions where user_id = %s and action = 'two_factor_failed'",
        [люди["admin"]],
    ) == [(5,)]
    # Подключение не состоялось
    assert sql("select two_factor_confirmed_at from users where id = %s", [люди["admin"]]) == [
        (None,)
    ]


def test_тот_же_код_второй_раз_не_принимается(люди):
    sql("truncate login_attempts")
    сбросить_2fa(люди["admin"])
    браузер(
        ["get", "/py/admin/login/", None],
        вход("admin@savdex.uz"),
        страница_кода(),
        код(люди["admin"]),
    )

    import pyotp

    [(шифр,)] = sql("select two_factor_secret from users where id = %s", [люди["admin"]])
    # Расшифровать может только Django с APP_KEY — берём код в отдельном процессе
    вывод = subprocess.run(
        [
            sys.executable,
            "-c",
            "import django, sys; django.setup(); from savdex import twofactor; "
            "s, step = twofactor.unseal(sys.argv[1]); print(s, step)",
            шифр,
        ],
        cwd=PYTHON,
        env={**ОКРУЖЕНИЕ, "PYTHONPATH": str(PYTHON), "DJANGO_SETTINGS_MODULE": "savdex.settings"},
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    секрет, шаг = вывод[0], int(вывод[1])
    тот_же = pyotp.TOTP(секрет).generate_otp(шаг)

    _, _, _, повтор = браузер(
        ["get", "/py/admin/login/", None],
        вход("admin@savdex.uz"),
        страница_кода(),
        код(люди["admin"], code=тот_же),
    )

    assert повтор["status"] == 422 and not повтор["admin_cookie"]


def test_сброс_2fa_закрывает_вход_и_просит_подключить_заново(люди):
    sql("truncate login_attempts")
    сбросить_2fa(люди["admin"])
    _, _, _, с_кодом, _, после, страница = браузер(
        ["get", "/py/admin/login/", None],
        вход("admin@savdex.uz"),
        страница_кода(),
        код(люди["admin"]),
        ["sql-2fa-reset", "admin@savdex.uz", None],
        ["get", "/py/admin/", None],
        страница_кода(),
    )

    assert с_кодом["admin_cookie"]
    # Кука и отметка в сессии привязаны к подключению — сброс закрывает их
    assert после["status"] == 302 and после["location"].startswith("/py/admin/login/2fa/")
    assert "sx-2fa-key" in страница["body"]


def test_код_ведёт_обратно_на_экран_склада(люди):
    """После кода — туда, откуда прислали: экран склада, но не чужой сайт."""
    sql("truncate login_attempts")
    сбросить_2fa(люди["admin"])
    *_, склад = браузер(
        ["get", "/py/admin/login/", None],
        вход("admin@savdex.uz"),
        страница_кода("/uz/market/warehouse"),
        код(люди["admin"], next_="/uz/market/warehouse"),
    )
    *_, чужой = браузер(
        ["get", "/py/admin/login/", None],
        вход("admin@savdex.uz"),
        страница_кода("//evil.example/market/warehouse"),
        код(люди["admin"], next_="//evil.example/market/warehouse"),
    )

    assert склад["status"] == 302 and склад["location"] == "/uz/market/warehouse"
    assert чужой["status"] == 302 and чужой["location"] == "/py/admin/"


def test_нечитаемый_секрет_не_даёт_подключить_заново(люди):
    """Подключено, а секрет не расшифровать — QR по одному паролю не показываем."""
    sql("truncate login_attempts")
    сбросить_2fa(люди["admin"])
    sql(
        "update users set two_factor_secret = 'испорчен', two_factor_confirmed_at = now() "
        "where id = %s",
        [люди["admin"]],
    )
    try:
        _, _, страница = браузер(
            ["get", "/py/admin/login/", None],
            вход("admin@savdex.uz"),
            страница_кода(),
        )
    finally:
        сбросить_2fa(люди["admin"])

    assert страница["status"] == 503 and "мегаадмин" in страница["body"]
    assert "sx-2fa-key" not in страница["body"]
