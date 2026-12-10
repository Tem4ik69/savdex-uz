"""
Пароль и почта — проверки Django.

- Смена выданного пароля: проверка, «не тот же, что выдан», флаг снят,
  хеш в сессии — новый, администратору — в панель (409 для Inertia).
- «Забыли пароль»: ответ один при любом исходе, письмо со ссылкой
  (оформление — как у Laravel, язык — страницы, где просили сброс),
  токен брокера в password_reset_tokens, не чаще раза в минуту;
  гостевой маршрут.
- Сброс по токену: проверка, чужой, просроченный и верный токен.
- Подтверждение почты: код из кэша (попытки, одноразовость), письмо
  ещё раз (на языке страницы, без префикса — профиля), подписанная
  ссылка (подпись, отпечаток почты, срок).

Письма — в своём журнале (MAIL_MAILER=log), кэш — файловый.
Нужен PostgreSQL (SAVDEX_PARITY_PG_URL); общая часть — в web_site.py.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import shutil
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import bcrypt
import pytest

from savdex import laravel_cache

from .pg_admin import APP_KEY, КОРЕНЬ, sql, нужна_база, свежая_база
from .test_web_forms import inertia, отправить, учётка
from .test_web_register_actions import _письма, _разбор
from .web_site import ПАРОЛЬ, адрес

pytestmark = нужна_база

ПОЧТА = "account@savdex.uz"
НОВЫЙ = "Cement2027x"
ТОКЕН_СБРОСА = "a" * 64
#: Свой журнал писем: storage/logs — общий с другими проверками
ЖУРНАЛ = Path(КОРЕНЬ) / "storage/logs/python-mail-test-account.log"
КЭШ = Path(КОРЕНЬ) / "storage/framework/cache/data"
ОКРУЖЕНИЕ_DJANGO = {"MAIL_MAILER": "log", "CACHE_STORE": "file", "MAIL_LOG_PATH": str(ЖУРНАЛ)}


@pytest.fixture(scope="module")
def сайт() -> Iterator[str]:
    свежая_база()
    было = os.environ.get("CACHE_STORE")
    os.environ["CACHE_STORE"] = "file"

    with адрес() as root:
        yield root

    if было is None:
        os.environ.pop("CACHE_STORE", None)
    else:
        os.environ["CACHE_STORE"] = было


def _хеш(значение: str) -> str:
    return "$2y$" + bcrypt.hashpw(значение.encode(), bcrypt.gensalt(4)).decode()[4:]


def _проверка(значение: str, хеш: str) -> bool:
    return bcrypt.checkpw(значение.encode(), ("$2b$" + хеш[4:]).encode())


def пользователь(**поля: Any) -> int:
    uid = учётка(
        ПОЧТА,
        **{"status": "active", "email_verified_at": "2026-01-01 00:00:00", **поля},
    )
    sql("update users set remember_token = 'старый' where id = %s", [uid])

    return uid


def подготовка(*шаги: Callable[[], None]) -> Callable[[], None]:
    """Чистые кэш (и счётчики throttle), журналы писем и токены сброса."""

    def run() -> None:
        shutil.rmtree(КЭШ, ignore_errors=True)
        ЖУРНАЛ.parent.mkdir(parents=True, exist_ok=True)
        ЖУРНАЛ.write_text("")
        sql("delete from password_reset_tokens")
        sql("delete from admin_actions")

        for шаг in шаги:
            шаг()

    return run


def _без_изменчивого(текст: str) -> str:
    текст = re.sub(r"\b\d{6}\b", "<код>", текст)
    текст = re.sub(r"expires=\d+", "expires=<срок>", текст)
    текст = re.sub(r"signature=[0-9a-f]{64}", "signature=<подпись>", текст)
    текст = re.sub(r"/reset-password/[0-9a-f]{64}", "/reset-password/<токен>", текст)

    return re.sub(r"https?://127\.0\.0\.1:\d+", "<сайт>", текст)


def _письма_сайта() -> list[dict[str, Any]]:
    return [_разбор(п) for п in _письма(ЖУРНАЛ.read_text())]


def снимок() -> dict[str, Any]:
    uid_rows = sql("select id from users where email = %s", [ПОЧТА])
    uid = uid_rows[0][0] if uid_rows else 0
    письма = _письма_сайта()
    токены = sql("select email, token, created_at is not null from password_reset_tokens")

    # Токен из письма сходится с хешем брокера
    for письмо in письма:
        найдено = re.search(r"/reset-password/([0-9a-f]{64})\?email=", письмо["text"])

        if найдено:
            assert len(токены) == 1 and _проверка(найдено.group(1), токены[0][1])

    код = laravel_cache.get(f"email_verification_code.{uid}")
    # Сессия на другом устройстве (_чужая_сессия): после смены пароля — прочь
    чужие = sql("select count(*) from sessions where id = 'чужая-сессия'")[0][0]

    return {
        "users": sql(
            "select email, password like '$2y$12$%%', password like '$2y$04$%%', "
            "remember_token = 'старый', must_change_password, email_verified_at is not null "
            "from users where email = %s",
            [ПОЧТА],
        ),
        "other_sessions": чужие,
        "tokens": [(e, t.startswith("$2y$"), c) for e, t, c in токены],
        "code": None if not isinstance(код, dict) else {"attempts": код.get("attempts")},
        "mail": [{k: _без_изменчивого(v) for k, v in п.items()} for п in письма],
        "journal": [
            (a, s, label, re.sub(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", "T", ch or ""))
            for a, s, label, ch in sql(
                "select action, section, subject_label, changes::text from admin_actions "
                "order by id"
            )
        ],
    }


def _чужая_сессия() -> None:
    """Пользователь вошёл и на другом устройстве: строка sessions с его номером."""
    [(uid,)] = sql("select id from users where email = %s", [ПОЧТА])
    sql("delete from sessions where id = 'чужая-сессия'")
    sql(
        "insert into sessions (id, user_id, payload, last_activity) "
        "values ('чужая-сессия', %s, 'e30=', extract(epoch from now())::int)",
        [uid],
    )


def _без_хеша(payload: str) -> str:
    """Хеш нового пароля в сессии (соль случайная): только «есть»."""
    return re.sub(r'("password_hash_web":)"[^"]*"', r'\1"<хеш>"', payload)


def форма(сайт: str, path: str, шаг: Callable[[], None], **kwargs: Any) -> dict[str, Any]:
    return отправить(сайт, path, подготовка(шаг), снимок, env=ОКРУЖЕНИЕ_DJANGO, **kwargs)


def сессия(итог: dict[str, Any]) -> dict[str, Any]:
    """Строка сессии после ответа — разобранным JSON, без токена и отметки входа."""
    payload = json.loads(_без_хеша(итог["сессия"]["payload"])) if итог["сессия"] else {}

    return {k: v for k, v in payload.items() if k != "_token" and not k.startswith("login_web")}


def ошибки(итог: dict[str, Any]) -> dict[str, list[str]] | None:
    errors = сессия(итог).get("errors")

    return None if errors is None else dict(errors["default"]["messages"])


def куда(сайт: str, итог: dict[str, Any]) -> tuple[int, str | None]:
    """Статус и адрес перехода (без адреса сайта)."""
    ответ = итог["ответ"]
    location = ответ["headers"].get("location") or ответ["headers"].get("x-inertia-location")

    return ответ["status"], None if location is None else location.removeprefix(сайт)


#: Пользователь в снимке: почта, хеш нового пароля (12 раундов), прежний
#: хеш фабрики (4 раунда), токен «запомнить» прежний, «сменить пароль»,
#: почта подтверждена
БЫЛ = (ПОЧТА, False, True, True)
СБРОСИЛ = (ПОЧТА, True, False, False)

# ── Смена выданного пароля ──────────────────────────────────────────


@pytest.mark.parametrize(
    ("body", "ошибка"),
    [
        ({}, ["Придумайте пароль"]),
        ({"password": НОВЫЙ, "password_confirmation": "другой"}, ["Пароли не совпадают"]),
        (
            {"password": "short1", "password_confirmation": "short1"},
            ["Пароль должен быть не короче 8 символов"],
        ),
        (
            {"password": "onlyletterslong", "password_confirmation": "onlyletterslong"},
            ["Добавьте в пароль хотя бы одну цифру"],
        ),
        (
            {"password": ["x"], "password_confirmation": ["x"]},
            ["Укажите текст.", "Пароль должен быть не короче 8 символов"],
        ),
        # Не тот же, что выдан
        (
            {"password": ПАРОЛЬ, "password_confirmation": ПАРОЛЬ},
            ["Новый пароль совпадает с прежним. Придумайте другой"],
        ),
        ({"password": НОВЫЙ, "password_confirmation": НОВЫЙ}, None),
    ],
)
def test_смена_пароля(сайт, body, ошибка):
    uid = пользователь(must_change_password=True)
    итог = форма(
        сайт,
        "/password/change",
        lambda: (
            пользователь(must_change_password=True, password=_хеш(ПАРОЛЬ)),
            _чужая_сессия(),
        ),
        uid=uid,
        body=body,
    )

    if ошибка is None:
        # Флаг снят, хеш в сессии — новый; токен «запомнить» новый, другие
        # устройства — без входа, текущая сессия жива
        assert куда(сайт, итог) == (302, "/cabinet")
        assert итог["база"]["users"] == [(*СБРОСИЛ, False, True)]
        assert итог["база"]["other_sessions"] == 0
        assert итог["сессия"] is not None
        assert сессия(итог)["success"] == "Пароль изменён"
        assert сессия(итог)["password_hash_web"] == "<хеш>"
    else:
        assert куда(сайт, итог) == (302, "/cabinet/settings")
        assert ошибки(итог) == {"password": ошибка}
        assert итог["база"]["users"] == [(*БЫЛ, True, True)]
        assert итог["база"]["other_sessions"] == 1

    assert итог["база"]["journal"] == []


@pytest.mark.parametrize(
    ("body", "ошибки_"),
    [
        (
            {"current_password": "не-тот", "password": НОВЫЙ, "password_confirmation": НОВЫЙ},
            {"current_password": ["Неверный пароль"]},
        ),
        (
            {"current_password": ПАРОЛЬ, "password": ПАРОЛЬ, "password_confirmation": ПАРОЛЬ},
            {"password": ["Новый пароль совпадает с прежним. Придумайте другой"]},
        ),
        ({"current_password": ПАРОЛЬ, "password": НОВЫЙ, "password_confirmation": НОВЫЙ}, None),
    ],
)
def test_смена_пароля_в_кабинете(сайт, body, ошибки_):
    """
    «Сменить пароль» в настройках: текущий, новый, повтор (Н6). Раньше
    кнопка вела на «Забыли пароль», а вошедшего оттуда — на главную.
    """
    uid = пользователь()
    итог = форма(
        сайт,
        "/cabinet/settings/password",
        lambda: (пользователь(password=_хеш(ПАРОЛЬ)), _чужая_сессия()),
        uid=uid,
        body=body,
    )

    assert куда(сайт, итог) == (302, "/cabinet/settings")

    if ошибки_ is None:
        assert сессия(итог)["success"] == "Пароль изменён"
        assert итог["база"]["other_sessions"] == 0
        [(хеш,)] = sql("select password from users where id = %s", [uid])
        assert _проверка(НОВЫЙ, хеш)
    else:
        assert ошибки(итог) == ошибки_
        assert итог["база"]["other_sessions"] == 1


def _неверных_паролей(сколько: int) -> None:
    from savdex.web import password_check

    [(uid,)] = sql("select id from users where email = %s", [ПОЧТА])
    laravel_cache.put(
        f"password_check.{uid}", {"failures": сколько, "until": int(time.time()) + 600}, 600
    )
    assert password_check.MAX_FAILURES == 10


@pytest.mark.parametrize("было", [9, 10])
@pytest.mark.parametrize(
    ("path", "поле", "body"),
    [
        ("/cabinet/settings/delete", "password", {"password": ПАРОЛЬ}),
        (
            "/cabinet/settings/password",
            "current_password",
            {"current_password": ПАРОЛЬ, "password": НОВЫЙ, "password_confirmation": НОВЫЙ},
        ),
    ],
)
def test_предел_неверных_паролей_в_кабинете(сайт, path, поле, body, было):
    """Десять неверных за час — дальше и верный не принимается, для всех форм сразу."""
    uid = пользователь(deleted_at=None)
    прежний = _хеш(ПАРОЛЬ)
    итог = форма(
        сайт,
        path,
        lambda: (пользователь(password=прежний), _неверных_паролей(было)),
        uid=uid,
        body=body,
    )
    [(удалён, хеш)] = sql("select deleted_at is not null, password from users where id = %s", [uid])
    sql("update users set deleted_at = null where id = %s", [uid])

    if было < 10:
        assert удалён or хеш != прежний
        # Верный пароль — счёт заново
        assert laravel_cache.get(f"password_check.{uid}", any_store=True) is None
    else:
        assert not удалён and хеш == прежний
        assert ошибки(итог) == {
            поле: ["Слишком много неверных попыток. Попробуйте снова через 10 мин."]
        }


def test_предел_неверных_паролей_при_параллельных_запросах(monkeypatch):
    """Тридцать запросов разом — проверены только десять паролей."""
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace

    from savdex.web import guard, password_check

    проверено: list[str] = []

    def долго(password: str, _hash: str) -> bool:
        проверено.append(password)
        time.sleep(0.05)

        return False

    monkeypatch.setattr(guard, "check", долго)
    ctx = SimpleNamespace(t=lambda key, **_: key)
    laravel_cache.forget_file("password_check.0")

    try:
        with ThreadPoolExecutor(30) as пул:
            ответы = list(
                пул.map(
                    lambda n: password_check.problem(ctx, {"id": 0, "password": "x"}, str(n)),
                    range(30),
                )
            )
    finally:
        laravel_cache.forget_file("password_check.0")

    assert len(проверено) == 10
    assert ответы.count("messages.auth.code_locked") == 20


@pytest.mark.parametrize(("заголовки", "status"), [("inertia", 409), ("form", 302)])
def test_смена_пароля_администратора(сайт, заголовки, status):
    """Администратору — в панель: Inertia уходит туда по 409."""
    uid = пользователь(must_change_password=True, is_admin=True)
    headers = (
        inertia()
        if заголовки == "inertia"
        else {"Content-Type": "application/x-www-form-urlencoded"}
    )
    итог = форма(
        сайт,
        "/password/change",
        lambda: пользователь(must_change_password=True, is_admin=True, password=_хеш(ПАРОЛЬ)),
        uid=uid,
        body=f"_token={'t' * 40}&password={НОВЫЙ}&password_confirmation={НОВЫЙ}"
        if заголовки == "form"
        else {"password": НОВЫЙ, "password_confirmation": НОВЫЙ},
        content_type="application/x-www-form-urlencoded"
        if заголовки == "form"
        else "application/json",
        headers=headers,
    )

    assert куда(сайт, итог) == (status, "/admin")
    assert итог["база"]["users"] == [(*СБРОСИЛ, False, True)]
    # Правка администратора — в журнал, пароль скрыт
    [(action, section, label, changes)] = итог["база"]["journal"]
    assert (action, section, label) == ("updated", "users", f"Покупатель {ПОЧТА}")
    assert json.loads(changes) == {
        "before": {"password": "···", "remember_token": "···", "must_change_password": True},
        "after": {"password": "···", "remember_token": "···", "must_change_password": False},
    }


def test_смена_пароля_гостю_нельзя(сайт):
    пользователь(must_change_password=True, password=_хеш(ПАРОЛЬ))
    итог = форма(
        сайт,
        "/password/change",
        lambda: None,
        body={"password": НОВЫЙ, "password_confirmation": НОВЫЙ},
    )

    assert куда(сайт, итог) == (302, "/login")
    assert итог["база"]["users"] == [(*БЫЛ, True, True)]


# ── Забыли пароль ───────────────────────────────────────────────────

ОТВЕТ_СБРОСА = "Если такой адрес зарегистрирован, письмо со ссылкой уже отправлено."


def _свежий_токен() -> None:
    sql(
        "insert into password_reset_tokens (email, token, created_at) values (%s, %s, now())",
        [ПОЧТА, _хеш("прежний")],
    )


@pytest.mark.parametrize(
    ("body", "шаг", "ошибки_", "письмо"),
    [
        ({}, None, {"email": ["Введите почту"]}, False),
        ({"email": "нет"}, None, {"email": ["Проверьте адрес почты"]}, False),
        # Ответ один при любом исходе
        ({"email": "nobody@savdex.uz"}, None, None, False),
        ({"email": ПОЧТА}, None, None, True),
        ({"email": ПОЧТА.upper()}, None, None, True),
        ({"email": ПОЧТА, "channel": "telegram"}, None, None, True),
        ({"email": ПОЧТА, "channel": "pigeon"}, None, None, True),
        # Не чаще раза в минуту: свежий токен — письма нет
        ({"email": ПОЧТА}, _свежий_токен, None, False),
        ({"email": ПОЧТА, "channel": ["mail"]}, None, {"channel": ["Укажите текст."]}, False),
    ],
)
def test_забыли_пароль(сайт, body, шаг, ошибки_, письмо):
    пользователь()

    def готово() -> None:
        пользователь()

        if шаг is not None:
            шаг()

    итог = форма(сайт, "/forgot-password", готово, body=body)
    база = итог["база"]

    assert куда(сайт, итог) == (302, "/cabinet/settings")
    assert ошибки(итог) == ошибки_

    if ошибки_ is None:
        assert сессия(итог)["status"] == ОТВЕТ_СБРОСА

    # Токен брокера — хешем; со ссылкой из письма его сверяет снимок()
    assert база["tokens"] == ([(ПОЧТА, True, True)] if письмо or шаг else [])
    assert len(база["mail"]) == int(письмо)

    if письмо:
        # Страница без префикса — письмо на русском
        [m] = база["mail"]
        assert (m["subject"], m["to"]) == ("Восстановление пароля — SAVDEX", ПОЧТА)
        assert m["from"] == "SAVDEX <hello@example.com>"
        assert (
            "Сбросить пароль: <сайт>/reset-password/<токен>?email=account%40savdex.uz" in m["text"]
        )
        assert "Ссылка для сброса пароля действует 60 минут." in m["text"]
        assert ' lang="ru">' in m["html"]


@pytest.mark.parametrize(
    ("path", "данные", "lang", "тема", "кнопка"),
    [
        ("/en/forgot-password", None, "en", "Reset your password — SAVDEX", "Reset Password"),
        ("/uz/forgot-password", None, "uz", "Parolni tiklash — SAVDEX", "Parolni tiklash"),
        ("/tr/forgot-password", None, "tr", "Şifre sıfırlama — SAVDEX", "Şifreyi sıfırla"),
        # Адрес без префикса — язык страницы из сессии
        ("/forgot-password", {"locale": "zh"}, "zh", "重置密码 — SAVDEX", "重置密码"),
    ],
)
def test_забыли_пароль_на_языке_страницы(сайт, path, данные, lang, тема, кнопка):
    """Письмо — на языке страницы, где просили сброс, а не на языке профиля."""
    итог = форма(сайт, path, пользователь, данные=данные, body={"email": ПОЧТА})

    [m] = итог["база"]["mail"]
    assert (m["subject"], m["to"]) == (тема, ПОЧТА)
    # Ссылка — на языке письма (с префиксом), русская — без
    префикс = "" if lang == "ru" else f"/{lang}"
    assert f"{кнопка}: <сайт>{префикс}/reset-password/<токен>" in m["text"].replace("：", ": ")
    assert f' lang="{lang}">' in m["html"] and f">{кнопка}</a>" in m["html"]
    assert итог["база"]["tokens"] == [(ПОЧТА, True, True)]


def test_забыли_пароль_вошедшему_нельзя(сайт):
    uid = пользователь()
    итог = форма(сайт, "/forgot-password", lambda: None, uid=uid, body={"email": ПОЧТА})

    # Гостевой маршрут: вошедшего — на главную, письма нет
    assert куда(сайт, итог) == (302, "")
    assert итог["база"]["mail"] == [] and итог["база"]["tokens"] == []


# ── Сброс по токену ─────────────────────────────────────────────────


def _токен(
    минут_назад: int = 0, token: str = ТОКЕН_СБРОСА, channel: str = "mail"
) -> Callable[[], None]:
    def run() -> None:
        пользователь(must_change_password=True)
        sql(
            "insert into password_reset_tokens (email, token, created_at, channel) "
            "values (%s, %s, now() - make_interval(mins => %s), %s)",
            [ПОЧТА, _хеш(token), минут_назад, channel],
        )

    return run


ВЕРНЫЙ_СБРОС = {
    "token": ТОКЕН_СБРОСА,
    "email": ПОЧТА,
    "password": НОВЫЙ,
    "password_confirmation": НОВЫЙ,
}
НЕДЕЙСТВИТЕЛЬНА = {
    "email": ["Ссылка недействительна или устарела. Запросите новую — они живут 60 минут."]
}


@pytest.mark.parametrize(
    ("body", "шаг", "ошибки_"),
    [
        (
            {},
            _токен(),
            {
                "token": ["Заполните это поле."],
                "email": ["Введите почту"],
                "password": ["Придумайте пароль"],
            },
        ),
        (
            {**ВЕРНЫЙ_СБРОС, "password_confirmation": "другой"},
            _токен(),
            {"password": ["Пароли не совпадают"]},
        ),
        (
            {**ВЕРНЫЙ_СБРОС, "password": "short", "password_confirmation": "short"},
            _токен(),
            {
                "password": [
                    "Пароль должен быть не короче 8 символов",
                    "Добавьте в пароль хотя бы одну цифру",
                ]
            },
        ),
        ({**ВЕРНЫЙ_СБРОС, "email": "плохо"}, _токен(), {"email": ["Проверьте адрес почты"]}),
        # Чужой токен, чужая почта, просроченный, без токена
        ({**ВЕРНЫЙ_СБРОС, "token": "b" * 64}, _токен(), НЕДЕЙСТВИТЕЛЬНА),
        ({**ВЕРНЫЙ_СБРОС, "email": "nobody@savdex.uz"}, _токен(), НЕДЕЙСТВИТЕЛЬНА),
        (ВЕРНЫЙ_СБРОС, _токен(минут_назад=61), НЕДЕЙСТВИТЕЛЬНА),
        (ВЕРНЫЙ_СБРОС, lambda: пользователь(must_change_password=True), НЕДЕЙСТВИТЕЛЬНА),
        (ВЕРНЫЙ_СБРОС, _токен(), None),
    ],
)
def test_сброс_пароля(сайт, body, шаг, ошибки_):
    пользователь()
    итог = форма(сайт, "/reset-password", шаг, body=body)
    база = итог["база"]

    if ошибки_ is None:
        # Пароль сменён, токен «запомнить» новый, токен сброса израсходован — на вход
        assert куда(сайт, итог) == (302, "/login")
        assert сессия(итог)["status"] == "Пароль изменён. Войдите с новым паролем."
        assert база["users"] == [(*СБРОСИЛ, False, True)]
        assert база["tokens"] == []
    else:
        assert куда(сайт, итог) == (302, "/cabinet/settings")
        assert ошибки(итог) == ошибки_
        assert база["users"] == [(*БЫЛ, True, True)]
        assert база["tokens"] == ([] if шаг.__name__ == "<lambda>" else [(ПОЧТА, True, True)])


def _другое_устройство(шаг: Callable[[], None]) -> Callable[[], None]:
    """Тот же пользователь вошёл ещё и с телефона — своя сессия в базе."""

    def run() -> None:
        шаг()
        sql("delete from sessions where id = 'phone-session'")
        sql(
            "insert into sessions (id, user_id, ip_address, user_agent, payload, last_activity) "
            "select 'phone-session', id, '198.51.100.7', 'phone', '', 0 from users "
            "where email = %s",
            [ПОЧТА],
        )

    return run


def test_сброс_пароля_выходит_на_других_устройствах(сайт):
    пользователь()
    итог = форма(сайт, "/reset-password", _другое_устройство(_токен()), body=ВЕРНЫЙ_СБРОС)

    assert куда(сайт, итог) == (302, "/login")
    # Пароль сбросили — значит, его могли украсть: прежние входы закрыты
    assert sql("select id from sessions where id = 'phone-session'") == []


def test_без_выданного_пароля_смена_только_через_кабинет(сайт):
    """Пароль не выдавали — эта страница его не меняет: в кабинете нужен текущий."""
    uid = пользователь(must_change_password=False)
    итог = форма(
        сайт,
        "/password/change",
        _другое_устройство(lambda: пользователь(must_change_password=False, password=_хеш(ПАРОЛЬ))),
        uid=uid,
        body={"password": НОВЫЙ, "password_confirmation": НОВЫЙ},
    )

    assert куда(сайт, итог) == (302, "/cabinet")
    assert итог["база"]["users"] == [(*БЫЛ, False, True)]
    assert sql("select id from sessions where id = 'phone-session'") == [("phone-session",)]


def test_смена_пароля_выходит_на_других_устройствах(сайт):
    uid = пользователь(must_change_password=True)
    итог = форма(
        сайт,
        "/password/change",
        _другое_устройство(lambda: пользователь(must_change_password=True, password=_хеш(ПАРОЛЬ))),
        uid=uid,
        body={"password": НОВЫЙ, "password_confirmation": НОВЫЙ},
    )

    assert куда(сайт, итог) == (302, "/cabinet")
    assert sql("select id from sessions where id = 'phone-session'") == []
    # Сам браузер, сменивший пароль, остаётся во входе
    assert сессия(итог)["password_hash_web"] == "<хеш>"


# ── Подтверждение почты ─────────────────────────────────────────────


def _код(код: str = "123456", неверных: int = 0) -> Callable[[], None]:
    """Код в кэше; неверных — столько неверных кодов на адрес уже было (code_lock)."""

    def run() -> None:
        from savdex.web import code_lock

        uid = пользователь(email_verified_at=None)
        laravel_cache.put(f"email_verification_code.{uid}", {"hash": _хеш(код), "attempts": 0}, 900)

        for _ in range(неверных):
            code_lock.fail(code_lock.email(ПОЧТА))

    return run


ПОДТВЕРЖДЕНА = "Почта подтверждена — теперь доступна публикация объявлений"
НЕ_ПОДОШЁЛ = {
    "code": ["Код не подошёл или устарел. Отправьте письмо повторно и введите код из него."]
}
ЗАБЛОКИРОВАН = {"code": ["Слишком много неверных попыток. Попробуйте снова через 15 мин."]}


@pytest.mark.parametrize(
    ("body", "шаг", "данные", "итог_"),
    [
        ({}, _код(), None, ({"code": ["Введите код из письма"]}, {"attempts": 0})),
        ({"code": "12345"}, _код(), None, ({"code": ["Код — шесть цифр"]}, {"attempts": 0})),
        ({"code": "12345a"}, _код(), None, ({"code": ["Код — шесть цифр"]}, {"attempts": 0})),
        ({"code": 123456.0}, _код(), None, "/cabinet"),
        # Неверный — код на месте, попытку считает code_lock
        ({"code": "000000"}, _код(), None, (НЕ_ПОДОШЁЛ, {"attempts": 0})),
        # Пятый неверный подряд — 15 минут блокировки
        ({"code": "000000"}, _код(неверных=4), None, (ЗАБЛОКИРОВАН, {"attempts": 0})),
        ({"code": "123456"}, _код(), None, "/cabinet"),
        ({"code": 123456}, _код(), None, "/cabinet"),
        # Заблокирован — и верный код не принимается, код на месте
        ({"code": "123456"}, _код(неверных=5), None, (ЗАБЛОКИРОВАН, {"attempts": 0})),
        (
            {"code": "123456"},
            lambda: пользователь(email_verified_at=None),
            None,
            (НЕ_ПОДОШЁЛ, None),
        ),
        (
            {"code": "123456"},
            _код(),
            {"url": {"intended": "/pricing"}},
            "/pricing",
        ),
        # Чужой адрес — нет: в кабинет (auth_actions.safe_intended)
        ({"code": "123456"}, _код(), {"url": {"intended": "http://evil.example/x"}}, "/cabinet"),
        # Уже подтверждена — в кабинет без сообщения
        ({"code": "000000"}, lambda: пользователь(), None, None),
    ],
)
def test_код_подтверждения(сайт, body, шаг, данные, итог_):
    uid = пользователь()
    итог = форма(сайт, "/verify-email/code", шаг, uid=uid, body=body, данные=данные)
    база = итог["база"]

    if isinstance(итог_, tuple):
        ошибки_, код = итог_
        assert куда(сайт, итог) == (302, "/cabinet/settings")
        assert ошибки(итог) == ошибки_ and база["code"] == код
        assert база["users"][0][5] is False
    else:
        # Подтверждена, код одноразовый — убран
        # Сохранённый адрес — полной загрузкой (409): он может быть не
        # страницей Inertia (счёт, выгрузка), Н16
        assert куда(сайт, итог) == (409 if итог_ == "/pricing" else 302, итог_ or "/cabinet")
        assert сессия(итог).get("success") == (None if итог_ is None else ПОДТВЕРЖДЕНА)
        assert база["users"][0][5] is True and база["code"] is None


@pytest.mark.parametrize("проверена", [False, True])
def test_письмо_ещё_раз(сайт, проверена):
    uid = пользователь()
    итог = форма(
        сайт,
        "/email/verification-notification",
        lambda: пользователь(email_verified_at="2026-01-01 00:00:00" if проверена else None),
        uid=uid,
        body={},
    )
    база = итог["база"]

    if проверена:
        assert куда(сайт, итог) == (302, "/cabinet") and база["mail"] == []
        return

    assert куда(сайт, итог) == (302, "/cabinet/settings")
    assert (
        сессия(итог)["status"] == "Письмо отправлено повторно. Не пришло — проверьте папку «Спам»."
    )
    # Новый код в кэше и письмо с кодом и подписанной ссылкой
    assert база["code"] == {"attempts": 0}
    [m] = база["mail"]
    assert (m["subject"], m["to"]) == ("Код подтверждения <код> — SAVDEX", ПОЧТА)
    assert "Ваш код подтверждения почты на площадке SAVDEX:\n\n# <код>" in m["text"]
    отпечаток = hashlib.sha1(ПОЧТА.encode()).hexdigest()
    assert f"<сайт>/verify-email/{uid}/{отпечаток}?expires=<срок>&signature=<подпись>" in m["text"]


@pytest.mark.parametrize(
    ("path", "профиль", "lang", "тема", "вводная"),
    [
        # Префикс адреса — язык страницы, даже если в профиле другой
        (
            "/en/email/verification-notification",
            "ru",
            "en",
            "Confirmation code <код> — SAVDEX",
            "Your email confirmation code for SAVDEX:",
        ),
        (
            "/tr/email/verification-notification",
            "uz",
            "tr",
            "Doğrulama kodu <код> — SAVDEX",
            "SAVDEX’te e-posta doğrulama kodunuz:",
        ),
        # Без префикса — язык профиля (users.locale)
        (
            "/email/verification-notification",
            "uz",
            "uz",
            "Tasdiqlash kodi <код> — SAVDEX",
            "SAVDEX platformasida elektron pochtani tasdiqlash kodingiz:",
        ),
    ],
)
def test_письмо_ещё_раз_на_языке(сайт, path, профиль, lang, тема, вводная):
    uid = пользователь(locale=профиль)
    итог = форма(
        сайт,
        path,
        lambda: пользователь(email_verified_at=None, locale=профиль),
        uid=uid,
        body={},
    )

    [m] = итог["база"]["mail"]
    assert (m["subject"], m["to"]) == (тема, ПОЧТА)
    assert f"{вводная}\n\n# <код>" in m["text"]
    assert f' lang="{lang}">' in m["html"]
    отпечаток = hashlib.sha1(ПОЧТА.encode()).hexdigest()
    assert f"<сайт>/verify-email/{uid}/{отпечаток}?expires=<срок>&signature=<подпись>" in m["text"]


def _ссылка(сайт: str, uid: int, *, почта: str = ПОЧТА, срок: int = 3600) -> str:
    отпечаток = hashlib.sha1(почта.encode()).hexdigest()
    путь = f"/verify-email/{uid}/{отпечаток}?expires={int(time.time()) + срок}"
    подпись = hmac.new(APP_KEY.encode(), (сайт + путь).encode(), hashlib.sha256).hexdigest()

    return путь + "&signature=" + подпись


def _испорчена(ссылка: str) -> str:
    return ссылка[:-1] + ("1" if ссылка.endswith("0") else "0")


@pytest.mark.parametrize(
    ("вариант", "итог_"),
    [
        ("верно", (302, "/cabinet", ПОДТВЕРЖДЕНА)),
        ("уже", (302, "/cabinet", "Почта уже подтверждена")),
        # Подпись, срок, чужой номер, отпечаток другой почты — 403
        ("подпись", (403, None, None)),
        ("срок", (403, None, None)),
        ("чужой", (403, None, None)),
        ("почта", (403, None, None)),
        ("без_подписи", (403, None, None)),
        ("intended", (302, "/pricing", ПОДТВЕРЖДЕНА)),
    ],
)
def test_ссылка_подтверждения(сайт, вариант, итог_):
    uid = пользователь()
    путь = {
        "верно": _ссылка(сайт, uid),
        "уже": _ссылка(сайт, uid),
        # Последний знак подписи — на другой: подпись сама может кончаться на «0»
        "подпись": _испорчена(_ссылка(сайт, uid)),
        "срок": _ссылка(сайт, uid, срок=-10),
        "чужой": _ссылка(сайт, uid + 1000),
        "почта": _ссылка(сайт, uid, почта="other@savdex.uz"),
        "без_подписи": _ссылка(сайт, uid).split("&signature=")[0],
        "intended": _ссылка(сайт, uid),
    }[вариант]
    итог = форма(
        сайт,
        путь,
        lambda: пользователь(email_verified_at="2026-01-01 00:00:00" if вариант == "уже" else None),
        uid=uid,
        method="GET",
        body="",
        headers={},
        данные={"url": {"intended": сайт + "/pricing"}} if вариант == "intended" else None,
    )
    status, location, success = итог_

    assert куда(сайт, итог) == (status, location)
    assert сессия(итог).get("success") == success
    assert итог["база"]["users"][0][5] is (status == 302)


def test_код_снимает_метку_не_подтверждено(сайт):
    """Код пропущен при регистрации — подтверждение почты снимает «Не подтверждено»."""
    from .factories import компания

    def шаг() -> None:
        _код()()
        cid = компания(email_unconfirmed=True)
        sql(
            "update users set email_code_skipped = true, company_id = %s where email = %s",
            [cid, ПОЧТА],
        )

    uid = пользователь()
    итог = форма(сайт, "/verify-email/code", шаг, uid=uid, body={"code": "123456"})

    assert куда(сайт, итог) == (302, "/cabinet")
    assert sql(
        "select u.email_code_skipped, c.email_unconfirmed from users u "
        "join companies c on c.id = u.company_id where u.email = %s",
        [ПОЧТА],
    ) == [(False, False)]


def test_сброс_возвращает_аккаунт_хозяину_почты(сайт):
    """
    Адрес занят без подтверждения (код пропущен): ссылка сброса приходит
    только письмом, значит сбросивший владеет почтой. Почта подтверждается,
    телефон и Telegram занявшего отвязываются, все входы закрываются.
    """
    from .factories import компания

    def шаг() -> None:
        _токен()()
        cid = компания(email_unconfirmed=True)
        sql(
            "update users set email_verified_at = null, email_code_skipped = true, "
            "phone = '+8613800000000', phone_verified_at = now(), telegram_chat_id = '777', "
            "company_id = %s where email = %s",
            [cid, ПОЧТА],
        )
        sql(
            "insert into sessions (id, user_id, payload, last_activity) "
            "select 'чужая-сессия', id, '', 0 from users where email = %s",
            [ПОЧТА],
        )

    пользователь()
    итог = форма(сайт, "/reset-password", шаг, body=ВЕРНЫЙ_СБРОС)

    assert куда(сайт, итог) == (302, "/login")
    assert sql(
        "select u.email_verified_at is not null, u.phone, u.phone_verified_at, "
        "u.telegram_chat_id, u.email_code_skipped, c.email_unconfirmed from users u "
        "join companies c on c.id = u.company_id where u.email = %s",
        [ПОЧТА],
    ) == [(True, None, None, None, False, False)]
    assert sql(
        "select count(*) from sessions s join users u on u.id = s.user_id where u.email = %s",
        [ПОЧТА],
    ) == [(0,)]


# ── Забыли пароль: код по SMS (Telnyx, заглушка из test_sms) ────────


@pytest.fixture(scope="module")
def telnyx() -> Iterator[str]:
    from .test_sms import заглушка_telnyx

    with заглушка_telnyx() as url:
        yield url


def _смс(telnyx: str) -> dict[str, str]:
    return {
        **ОКРУЖЕНИЕ_DJANGO,
        "TELNYX_API_KEY": "key-1",
        "TELNYX_VERIFY_PROFILE_ID": "profile-1",
        "TELNYX_API_URL": telnyx,
    }


def _по_телефону(подтверждён: bool = True) -> Callable[[], None]:
    """Регистрация по телефону: номер подтверждён, почта — нет."""

    def run() -> None:
        пользователь()
        sql(
            "update users set email_verified_at = null, phone = '+998 90 111-22-33', "
            "phone_verified_at = %s where email = %s",
            ["2026-09-01 10:00:00" if подтверждён else None, ПОЧТА],
        )

    return run


@pytest.mark.parametrize(("подтверждён", "уходит"), [(True, True), (False, False)])
def test_забыли_пароль_по_смс(сайт, telnyx, подтверждён, уходит):
    from .test_sms import ЗАПРОСЫ

    ЗАПРОСЫ.clear()
    итог = отправить(
        сайт,
        "/forgot-password/sms",
        подготовка(_по_телефону(подтверждён)),
        body={"phone": "+998 90 111 22 33"},
        env=_смс(telnyx),
    )

    # Ответ один при любом номере, а SMS — только на подтверждённый
    assert куда(сайт, итог) == (302, "/forgot-password")
    assert сессия(итог)["reset"] == {
        "sms_phone": "+998901112233",
        "sent": True,
        "login": "+998901112233",
    }
    assert сессия(итог)["status"].startswith("Если этот номер подтверждён")
    assert [з["body"]["phone_number"] for з in ЗАПРОСЫ] == (["+998901112233"] if уходит else [])


@pytest.mark.parametrize(("код", "верный"), [("12345", True), ("99999", False)])
def test_код_сброса_из_смс(сайт, telnyx, код, верный):
    uid = учётка(ПОЧТА)
    итог = отправить(
        сайт,
        "/forgot-password/sms/confirm",
        подготовка(_по_телефону()),
        снимок,
        данные={"reset": {"sms_phone": "+998901112233"}},
        body={"sms_code": код},
        env=_смс(telnyx),
    )

    if верный:
        # На страницу нового пароля — тот же токен брокера, что и в письме.
        # Полной загрузкой (409), а не переходом Inertia: на прошлой странице
        # работает Google Analytics и записал бы адрес с токеном и почтой
        статус, location = куда(сайт, итог)
        assert статус == 409
        assert re.fullmatch(
            r"/reset-password/[0-9a-f]{64}\?email=account%40savdex\.uz", location or ""
        )
        assert сессия(итог)["reset"] == {"sms_user": uid}
        assert итог["база"]["tokens"] == [(ПОЧТА, True, True)]
    else:
        assert ошибки(итог) == {
            "sms_code": ["Код не подошёл или устарел. Отправьте SMS ещё раз и введите новый код."]
        }
        assert итог["база"]["tokens"] == []


#: Номер в учётке — и другой, с которым он не совпадает целиком
НЕПОЛНОЕ_СОВПАДЕНИЕ = [
    ("+86 138 1234 5678", "+13812345678"),
    # Записан без кода страны: чей это номер, неизвестно
    ("90 111 22 33", "+901112233"),
]


def _с_номером(номер: str) -> Callable[[], None]:
    def run() -> None:
        _по_телефону()()
        sql("update users set phone = %s where email = %s", [номер, ПОЧТА])

    return run


def test_смс_сброса_на_номер_без_плюса(сайт, telnyx):
    """Полный узбекский номер, вписанный без «+», — тот же номер: код уходит."""
    from .test_sms import ЗАПРОСЫ

    ЗАПРОСЫ.clear()
    отправить(
        сайт,
        "/forgot-password/sms",
        подготовка(_с_номером("998 90 111 22 33")),
        body={"phone": "+998901112233"},
        env=_смс(telnyx),
    )

    assert [з["body"]["phone_number"] for з in ЗАПРОСЫ] == ["+998901112233"]


@pytest.mark.parametrize(("номер", "другой"), НЕПОЛНОЕ_СОВПАДЕНИЕ)
@pytest.mark.parametrize(
    ("путь", "поле"), [("/forgot-password/sms", "phone"), ("/forgot-password/find", "login")]
)
def test_смс_сброса_только_на_номер_учётки(сайт, telnyx, номер, другой, путь, поле):
    """Совпал не весь номер — на введённый код не уходит, ответ обычный."""
    from .test_sms import ЗАПРОСЫ

    ЗАПРОСЫ.clear()
    итог = отправить(
        сайт, путь, подготовка(_с_номером(номер)), body={поле: другой}, env=_смс(telnyx)
    )

    assert куда(сайт, итог) == (302, "/forgot-password")
    assert сессия(итог)["reset"]["sent"] is True and сессия(итог)["status"].startswith("Если")
    assert другой not in [з["body"].get("phone_number") for з in ЗАПРОСЫ]


@pytest.mark.parametrize(("номер", "другой"), НЕПОЛНОЕ_СОВПАДЕНИЕ)
def test_код_сброса_только_для_номера_учётки(сайт, telnyx, номер, другой):
    """Верный код с другого номера пароль этой учётки сменить не даёт."""
    итог = отправить(
        сайт,
        "/forgot-password/sms/confirm",
        подготовка(_с_номером(номер)),
        снимок,
        данные={"reset": {"sms_phone": другой, "sent": True, "login": другой}},
        body={"sms_code": "12345"},
        env=_смс(telnyx),
    )

    assert list(ошибки(итог) or {}) == ["sms_code"]
    assert итог["база"]["tokens"] == []


@pytest.mark.parametrize("номер_есть", [True, False])
def test_блокировка_кода_не_выдаёт_номер(сайт, telnyx, номер_есть):
    """
    Пятый неверный код блокирует ввод одинаково, есть такой номер на сайте
    или нет: иначе по блокировке было бы видно, чей номер зарегистрирован.
    """
    from savdex.web import code_lock

    def шаг() -> None:
        if номер_есть:
            _по_телефону()()
        else:
            пользователь()
            sql("update users set phone = null, phone_verified_at = null")

        for _ in range(code_lock.MAX_FAILURES - 1):
            code_lock.fail(code_lock.phone("+998901112233"))

    итог = отправить(
        сайт,
        "/forgot-password/sms/confirm",
        подготовка(шаг),
        снимок,
        данные={"reset": {"sms_phone": "+998901112233"}},
        body={"sms_code": "99999"},
        env=_смс(telnyx),
    )

    assert ошибки(итог) == {
        "sms_code": ["Слишком много неверных попыток. Попробуйте снова через 15 мин."]
    }


@pytest.mark.parametrize("тот_же_браузер", [True, False])
def test_сброс_по_смс_почту_не_возвращает(сайт, тот_же_браузер):
    """
    Сброс кодом из SMS доказывает номер, а не почту: телефон остаётся,
    почта — неподтверждённой. Все входы закрываются, как и при сбросе письмом.
    Ссылку открыли в другом браузере (метки в сессии нет) — всё равно так:
    канал записан в самом токене.
    """

    def шаг() -> None:
        _токен(channel="sms")()
        _по_телефону()()
        sql(
            "insert into sessions (id, user_id, payload, last_activity) "
            "select 'чужая-сессия', id, '', 0 from users where email = %s",
            [ПОЧТА],
        )

    uid = пользователь()
    данные = {"reset": {"sms_user": uid}} if тот_же_браузер else None
    итог = форма(сайт, "/reset-password", шаг, данные=данные, body=ВЕРНЫЙ_СБРОС)

    assert куда(сайт, итог) == (302, "/login")
    assert "reset" not in сессия(итог) or "sms_user" not in сессия(итог)["reset"]
    assert sql(
        "select email_verified_at is null, phone, phone_verified_at is not null "
        "from users where email = %s",
        [ПОЧТА],
    ) == [(True, "+998 90 111-22-33", True)]
    assert sql(
        "select count(*) from sessions s join users u on u.id = s.user_id where u.email = %s",
        [ПОЧТА],
    ) == [(0,)]


# ── «Забыли пароль»: почта или телефон — способ по аккаунту ─────────


def _аккаунт(почта: bool, телефон: bool) -> Callable[[], None]:
    """Почта и телефон подтверждены или нет; телефон — +998 90 111-22-33."""

    def run() -> None:
        пользователь()
        sql(
            "update users set email_verified_at = %s, phone = '+998 90 111-22-33', "
            "phone_verified_at = %s where email = %s",
            [
                "2026-01-01 00:00:00" if почта else None,
                "2026-09-01 10:00:00" if телефон else None,
                ПОЧТА,
            ],
        )

    return run


def _найти(сайт: str, telnyx: str, login: str, шаг: Callable[[], None]) -> dict[str, Any]:
    from .test_sms import ЗАПРОСЫ

    ЗАПРОСЫ.clear()
    итог = отправить(
        сайт,
        "/forgot-password/find",
        подготовка(шаг),
        снимок,
        body={"login": login},
        env=_смс(telnyx),
    )
    итог["смс"] = [з["body"]["phone_number"] for з in ЗАПРОСЫ if "phone_number" in з["body"]]

    return итог


ОТВЕТ_ПОИСКА = "Если аккаунт с такими данными есть, мы отправили ссылку на почту или код в SMS."


@pytest.mark.parametrize(
    ("login", "почта", "телефон", "куда"),
    [
        # По почте, телефон не подтверждён — ссылка на почту
        (ПОЧТА, True, False, "mail"),
        # Почта не подтверждена (код при регистрации пропущен), телефона нет — тоже почта
        (ПОЧТА, False, False, "mail"),
        # По телефону, почта не подтверждена — только SMS, и по почте, и по номеру
        (ПОЧТА, False, True, "sms"),
        ("+998 90 111 22 33", False, True, "sms"),
        # Подтверждены оба — тем, чем искали
        (ПОЧТА, True, True, "mail"),
        ("90 111 22 33", True, True, "sms"),
        # Номер не подтверждён — по нему не ищем
        ("+998901112233", True, False, None),
        ("nobody@savdex.uz", True, True, None),
    ],
)
def test_забыли_пароль_способ(сайт, telnyx, login, почта, телефон, куда):
    uid = учётка(ПОЧТА)
    итог = _найти(сайт, telnyx, login, _аккаунт(почта, телефон))
    данные = сессия(итог)

    assert итог["ответ"]["headers"]["location"].endswith("/forgot-password")
    assert (len(итог["база"]["mail"]) == 1) is (куда == "mail")
    assert итог["смс"] == (["+998901112233"] if куда == "sms" else [])
    # Ответ один при любом исходе: текст и экран
    assert данные["status"] == ОТВЕТ_ПОИСКА
    assert данные["reset"]["sent"] is True

    if куда is None:
        assert "found" not in данные["reset"]
        assert "sms_phone" not in данные["reset"]
    else:
        assert данные["reset"]["found"] == uid
        assert ("sms_phone" in данные["reset"]) is (куда == "sms")


@pytest.mark.parametrize(
    ("канал", "есть", "уходит"),
    [
        ("mail", True, True),
        ("sms", True, True),
        # Учётки нет или у неё нет такого способа — не уходит, ответ тот же
        ("mail", False, False),
        ("sms", False, False),
    ],
)
def test_забыли_пароль_ещё_раз(сайт, telnyx, канал, есть, уходит):
    from .test_sms import ЗАПРОСЫ

    uid = учётка(ПОЧТА)
    ЗАПРОСЫ.clear()
    reset: dict[str, Any] = {"sent": True, "login": "x@savdex.uz"}

    if есть:
        reset["found"] = uid

    итог = отправить(
        сайт,
        "/forgot-password/send",
        подготовка(_аккаунт(True, True)),
        снимок,
        данные={"reset": reset},
        body={"channel": канал},
        env=_смс(telnyx),
    )

    assert итог["ответ"]["headers"]["location"].endswith("/forgot-password")
    assert сессия(итог)["status"].startswith("Если")
    assert len(итог["база"]["mail"]) == int(уходит and канал == "mail")
    assert len(ЗАПРОСЫ) == int(уходит and канал == "sms")


def test_ссылка_сброса_в_telegram_без_почты(сайт, tmp_path):
    """
    Ссылка сброса уходит в Telegram — в адресе номер учётной записи, а не
    почта: переписка мессенджера хранится за пределами Узбекистана.
    """
    журнал = tmp_path / "telegram.log"

    def с_телеграмом() -> None:
        пользователь(telegram_chat_id="777")

    итог = отправить(
        сайт,
        "/forgot-password",
        подготовка(с_телеграмом),
        снимок,
        body={"email": ПОЧТА, "channel": "telegram"},
        env={
            **ОКРУЖЕНИЕ_DJANGO,
            "TELEGRAM_BOT_TOKEN": "123:abc",
            "TELEGRAM_BOT_USERNAME": "savdex_test_bot",
            "TELEGRAM_TRANSPORT": "log",
            "TELEGRAM_LOG_PATH": str(журнал),
        },
    )
    [uid] = [r[0] for r in sql("select id from users where email = %s", [ПОЧТА])]
    [сообщение] = [json.loads(s) for s in журнал.read_text(encoding="utf-8").splitlines()]

    assert итог["база"]["tokens"] == [(ПОЧТА, True, True)]
    assert re.search(rf"/reset-password/[0-9a-f]{{64}}\?u={uid}\b", сообщение["text"])
    assert ПОЧТА not in сообщение["text"] and "%40" not in сообщение["text"]


@pytest.mark.parametrize(("токен", "почта"), [(ТОКЕН_СБРОСА, ПОЧТА), ("b" * 64, "")])
def test_страница_сброса_по_номеру(сайт, токен, почта):
    """
    Ссылка из мессенджера (?u=номер): почту страница подставляет только при
    верном токене — по одному номеру чужую почту не узнать.
    """
    from .web_site import страница

    uid = пользователь()
    итог = отправить(
        сайт,
        f"/reset-password/{токен}?u={uid}",
        подготовка(_токен()),
        method="GET",
        env=ОКРУЖЕНИЕ_DJANGO,
        headers={"User-Agent": "savdex-parity"},
    )

    assert страница(итог["ответ"]["body"])["props"]["email"] == почта


@pytest.mark.parametrize("есть", [True, False])
def test_забыли_пароль_страница_отправили(сайт, telnyx, есть):
    """Экран после поиска — один и тот же, есть учётка или нет: без адресов."""
    from .web_site import страница

    uid = учётка(ПОЧТА)
    reset: dict[str, Any] = {"sent": True, "login": ПОЧТА}

    if есть:
        reset["found"] = uid

    итог = отправить(
        сайт,
        "/forgot-password",
        подготовка(_аккаунт(True, True)),
        данные={"reset": reset},
        method="GET",
        env=_смс(telnyx),
        headers={"Referer": сайт + "/login", "User-Agent": "savdex-parity"},
    )
    props = страница(итог["ответ"]["body"])["props"]

    assert (props["step"], props["channels"][:2]) == ("sent", ["mail", "sms"])
    assert "savdex.uz" not in json.dumps(props["channels"])


def test_код_без_смс_не_подходит(сайт, telnyx):
    """
    Учётки нет — SMS не уходило, но код вводится так же и так же не
    подходит; неверные считаются на введённое.
    """
    from .test_sms import ЗАПРОСЫ

    ЗАПРОСЫ.clear()
    итог = отправить(
        сайт,
        "/forgot-password/sms/confirm",
        подготовка(),
        снимок,
        данные={"reset": {"sent": True, "login": "nobody@savdex.uz"}},
        body={"sms_code": "12345"},
        env=_смс(telnyx),
    )

    assert ошибки(итог) == {
        "sms_code": ["Код не подошёл или устарел. Отправьте SMS ещё раз и введите новый код."]
    }
    assert ЗАПРОСЫ == []
    assert итог["база"]["tokens"] == []


def test_письмо_не_для_аккаунта_по_телефону(сайт):
    """Зарегистрировался по телефону, почту не подтвердил — ссылка письмом не уходит."""
    итог = форма(сайт, "/forgot-password", _аккаунт(False, True), body={"email": ПОЧТА})

    assert итог["база"]["mail"] == []
