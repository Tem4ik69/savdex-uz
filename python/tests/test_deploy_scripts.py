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


# ── Образ релиза: из коммита, всегда заново ─────────────────────────

DOCKER = """#!/bin/bash
echo "$*" >> "$LOG"
case "$1" in
    image) exit 0 ;;  # «образ уже есть»
    build) (cd "${@: -1}" && find . -type f | sort; cat код.txt) > "$LOG.context" ;;
esac
"""


def _сборка(tmp_path: Path, sha: str | None = None) -> tuple[subprocess.CompletedProcess[str], str]:
    """prod-build.sh на каталоге кода с лишними правками; второе — хеш коммита."""
    код = tmp_path / "home" / "src"
    код.mkdir(parents=True)

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.autocrlf=0", *args],
            cwd=код,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    git("init", "-q")
    (код / "код.txt").write_text("из коммита\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "релиз")
    (код / "код.txt").write_text("правка на машине\n", encoding="utf-8")
    (код / "лишний.txt").write_text("не из коммита\n", encoding="utf-8")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for имя, текст in (("docker", DOCKER), ("ssh", "#!/bin/bash\ncat > /dev/null\n")):
        (bin_dir / имя).write_text(текст, encoding="utf-8", newline="\n")
        (bin_dir / имя).chmod(0o755)

    коммит = git("rev-parse", "HEAD")
    итог = _bash(
        'PATH="$(cd "$BIN" && pwd):$PATH" bash "$SCRIPT"',
        BIN=bin_dir.as_posix(),
        SCRIPT=(СЕРВЕР / "prod-build.sh").as_posix(),
        SAVDEX_HOME=(tmp_path / "home").as_posix(),
        WEB_IP="10.0.1.5",
        SAVDEX_SHA=sha or коммит,
        LOG=(tmp_path / "log").as_posix(),
    )

    return итог, коммит


def test_образ_релиза_собирается_из_коммита(tmp_path: Path):
    итог, коммит = _сборка(tmp_path)
    assert итог.returncode == 0, итог.stderr

    # Образ с этим тегом «уже есть» — собирается всё равно
    вызовы = (tmp_path / "log").read_text(encoding="utf-8")
    assert re.search(rf"^build --pull -t savdex:{коммит[:12]} ", вызовы, re.M)
    assert (tmp_path / "log.context").read_text(encoding="utf-8") == "./код.txt\nиз коммита\n"


def test_чужой_коммит_не_собирается(tmp_path: Path):
    итог, _ = _сборка(tmp_path, sha="0" * 40)

    assert итог.returncode == 1 and "Образ не собран" in итог.stderr
    assert not (tmp_path / "log").exists()


def test_релиз_не_берёт_образ_с_тестового():
    выкладка = (КОРЕНЬ / ".github/workflows/prod.yml").read_text(encoding="utf-8")

    assert "STAGING_HOST" not in выкладка and "ssh staging" not in выкладка
    assert "SAVDEX_SHA='$sha' bash /opt/savdex/src/deploy/server/prod-build.sh" in выкладка
