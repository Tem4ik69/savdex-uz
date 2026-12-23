"""
Настройки Django принимают окружение Laravel как есть.

На сервере остались переменные, заведённые для Laravel (app.env).
Переменные с общими именами обязаны прочитаться, даже если у Laravel
для них другие соглашения.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

КОРЕНЬ = Path(__file__).resolve().parent.parent


def запуск(**env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", "import django; django.setup(); print('ok')"],
        cwd=КОРЕНЬ,
        env={
            **os.environ,
            "DJANGO_SETTINGS_MODULE": "savdex.settings",
            "DATABASE_URL": "sqlite://:memory:",
            "PYTHONPATH": str(КОРЕНЬ),
            **env,
        },
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize(
    "level", ["debug", "info", "notice", "warning", "error", "critical", "alert", "emergency"]
)
def test_уровни_журнала_laravel_не_роняют_django(level):
    """
    LOG_LEVEL=debug из .env Laravel ронял Django ещё на старте.

    Laravel пишет уровни строчными и знает восемь уровней PSR-3,
    журнал Python — пять и прописными.
    """
    result = запуск(LOG_LEVEL=level)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_незнакомый_уровень_не_роняет():
    assert запуск(LOG_LEVEL="verbose").returncode == 0


АДРЕС_БАЗЫ = (
    "import django; django.setup(); from django.conf import settings; "
    "print(settings.DATABASES['default']['USER'])"
)


def _пользователь_базы(**env: str) -> str:
    окружение = {k: v for k, v in os.environ.items() if not k.endswith("DATABASE_URL")}

    return subprocess.run(
        [sys.executable, "-c", АДРЕС_БАЗЫ],
        cwd=КОРЕНЬ,
        env={
            **окружение,
            "DJANGO_SETTINGS_MODULE": "savdex.settings",
            "PYTHONPATH": str(КОРЕНЬ),
            **env,
        },
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def test_своя_роль_python_важнее_общего_адреса():
    """
    В окружении может быть общий DATABASE_URL — с другой ролью.
    Своя роль Python с узкими правами обязана его перебить, иначе
    ограничение прав молча не действовало бы.
    """
    assert (
        _пользователь_базы(
            DJANGO_DATABASE_URL="postgres://savdex_django:x@db/savdex",
            DATABASE_URL="postgres://laravel:x@db/savdex",
        )
        == "savdex_django"
    )


def test_без_своей_роли_общий_адрес():
    assert _пользователь_базы(DATABASE_URL="postgres://laravel:x@db/savdex") == "laravel"


def test_httpx_не_пишет_адреса_запросов():
    """Токен бота Telegram — в адресе запроса: INFO httpx его бы записал."""
    код = (
        "import django, logging; django.setup(); "
        "print(*(logging.getLogger(n).getEffectiveLevel() for n in ('httpx', 'httpcore')))"
    )
    итог = subprocess.run(
        [sys.executable, "-c", код],
        cwd=КОРЕНЬ,
        env={
            **os.environ,
            "DJANGO_SETTINGS_MODULE": "savdex.settings",
            "DATABASE_URL": "sqlite://:memory:",
            "PYTHONPATH": str(КОРЕНЬ),
            "LOG_LEVEL": "debug",
        },
        capture_output=True,
        text=True,
    )
    assert итог.returncode == 0, итог.stderr
    assert итог.stdout.split() == ["30", "30"]


@pytest.mark.parametrize(
    ("app_env", "debug"),
    [
        (None, "False"),
        ("", "False"),
        ("production", "False"),
        ("staging", "False"),
        ("prod", "False"),
        ("local", "True"),
        ("testing", "True"),
        (" Local ", "True"),
    ],
)
def test_отладка_только_с_явным_local_или_testing(app_env, debug):
    """
    Пропавший APP_ENV — боевой режим, а не DEBUG со страницей ошибок
    (проверка 16.12, №4). Ключ задан: без него боевой режим не запускается.
    """
    окружение = {k: v for k, v in os.environ.items() if k != "APP_ENV"}

    if app_env is not None:
        окружение["APP_ENV"] = app_env

    итог = subprocess.run(
        [
            sys.executable,
            "-c",
            "import django; django.setup(); from django.conf import settings; "
            "print(settings.DEBUG)",
        ],
        cwd=КОРЕНЬ,
        env={
            **окружение,
            "DJANGO_SETTINGS_MODULE": "savdex.settings",
            "DATABASE_URL": "sqlite://:memory:",
            "DJANGO_SECRET_KEY": "проверка-ключ-" + "x" * 40,
            "PYTHONPATH": str(КОРЕНЬ),
        },
        capture_output=True,
        text=True,
    )

    assert итог.returncode == 0, итог.stderr
    assert итог.stdout.strip() == debug
