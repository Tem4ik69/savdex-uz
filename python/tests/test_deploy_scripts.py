"""
Скрипты выкладки (deploy/server) — запуском: что попадает в настройки
превью, из чего собирается образ релиза. Docker и ssh — заглушки.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

КОРЕНЬ = Path(__file__).resolve().parents[2]
СЕРВЕР = КОРЕНЬ / "deploy" / "server"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="нужен bash")


def _bash(текст: str, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", "set -euo pipefail\n" + текст],
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


# ── Превью: почта и SMS ─────────────────────────────────────────────


def _почта_превью(tmp_path: Path, *, отметка: bool) -> dict[str, str]:
    """Кусок preview.sh про почту — на настройках от прежнего запуска."""
    скрипт = (СЕРВЕР / "preview.sh").read_text(encoding="utf-8")
    set_var = re.search(r"^set_var\(\) \{\n.*?^\}\n", скрипт, re.S | re.M)
    кусок = скрипт[скрипт.index("# Почта и SMS:") : скрипт.index("# ── Прежнее превью — долой")]
    assert set_var is not None

    превью, тестовый = tmp_path / "preview", tmp_path / "env"
    (превью / "env").mkdir(parents=True)
    тестовый.mkdir()
    (tmp_path / "demo-data").write_text("")
    (тестовый / "app.env").write_text(
        "APP_KEY=x\nMAIL_MAILER='smtp'\nMAIL_PASSWORD='p'\nTELNYX_API_KEY='k'\n"
    )
    настройки = превью / "env" / "app.env"
    настройки.write_text("APP_KEY=y\nMAIL_MAILER='smtp'\nMAIL_PASSWORD='old'\nTELNYX_API_KEY='o'\n")
    if отметка:
        (превью / "mail-keys").write_text("")

    итог = _bash(
        set_var.group(0) + кусок,
        APP_HOME=tmp_path.as_posix(),
        P=превью.as_posix(),
        ENV_DIR=(превью / "env").as_posix(),
        TOOLING=КОРЕНЬ.as_posix(),
    )
    assert итог.returncode == 0, итог.stderr

    return dict(строка.split("=", 1) for строка in настройки.read_text("utf-8").splitlines())


def test_превью_без_ключей_почты(tmp_path: Path):
    assert _почта_превью(tmp_path, отметка=False) == {"APP_KEY": "y", "MAIL_MAILER": "log"}


def test_превью_с_отметкой_берёт_ключи_тестового(tmp_path: Path):
    настройки = _почта_превью(tmp_path, отметка=True)

    assert настройки["MAIL_PASSWORD"] == "'p'" and настройки["TELNYX_API_KEY"] == "'k'"
    assert настройки["APP_KEY"] == "y"
