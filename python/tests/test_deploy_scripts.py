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
from django.test import RequestFactory

from savdex import audit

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


# ── Настройки ролей боевых машин ────────────────────────────────────


def _роль(tmp_path: Path, роль: str, **ещё: str) -> tuple[dict[str, str], Path]:
    """prod-app.sh до запуска контейнеров: role.env и каталог настроек."""
    env_dir = tmp_path / "env"
    env_dir.mkdir()
    db = "DB_CONNECTION=pgsql\n"
    if роль == "admin":
        db += "DB_URL=postgresql://savdex:p@10.0.1.30:5432/savdex\n"
    db += "DJANGO_DATABASE_URL=postgresql://savdex_django:p@10.0.1.30:5432/savdex\n"
    (env_dir / "db.env").write_text(db, encoding="utf-8")
    # Прежнее число прокси, оставшееся в app.env
    (env_dir / "app.env").write_text("APP_KEY=x\nSAVDEX_PROXY_HOPS='1'\n", encoding="utf-8")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    # compose — сбой: до настоящего запуска дело не доходит
    docker = '#!/bin/bash\necho "$*" >> "$LOG"\n[ "$1" != compose ]\n'
    ip = '#!/bin/bash\necho "1.1.1.1 via 10.0.1.1 dev eth0 src 10.0.1.16 uid 1000"\n'
    for имя, текст in (("docker", docker), ("ip", ip)):
        (bin_dir / имя).write_text(текст, encoding="utf-8", newline="\n")
        (bin_dir / имя).chmod(0o755)

    итог = _bash(
        'PATH="$(cd "$BIN" && pwd):$PATH" bash "$SCRIPT" abc123 $ARGS < /dev/null',
        BIN=bin_dir.as_posix(),
        SCRIPT=(СЕРВЕР / "prod-app.sh").as_posix(),
        ARGS="--migrate" if роль == "admin" else "",
        SAVDEX_ROLE=роль,
        SAVDEX_HOME=tmp_path.as_posix(),
        DB_IP="10.0.1.30",
        ADMIN_IP="10.0.1.16",
        LOG=(tmp_path / "log").as_posix(),
        **ещё,
    )
    assert "── " in итог.stdout, итог.stderr

    return _переменные(env_dir / "role.env"), env_dir


def _переменные(файл: Path) -> dict[str, str]:
    строки = файл.read_text(encoding="utf-8").splitlines()

    return dict(с.split("=", 1) for с in строки if "=" in с and not с.startswith("#"))


@pytest.mark.parametrize("роль", ["web", "admin"])
def test_адрес_посетителя_за_caddy(tmp_path: Path, monkeypatch, роль):
    """Caddy пишет адрес посетителя, Apache дописывает справа адрес Caddy."""
    настройки, _ = _роль(tmp_path, роль)
    for имя in ("SAVDEX_PROXY_HOPS", "SAVDEX_CLIENT_IP_HEADERS"):
        monkeypatch.setenv(имя, настройки[имя])

    for caddy in ("172.18.0.3", "10.0.1.5"):
        запрос = RequestFactory().get(
            "/", REMOTE_ADDR="127.0.0.1", HTTP_X_FORWARDED_FOR=f"203.0.113.5, {caddy}"
        )
        assert audit.client_ip(запрос) == "203.0.113.5"

    # role.env — последним: перекрывает app.env
    compose = (КОРЕНЬ / "deploy/prod/app/compose.yml").read_text(encoding="utf-8")
    assert re.findall(r"/env/([\w-]+\.env)$", compose, re.M)[-1] == "role.env"


def test_адрес_владельца_базы_только_у_migrate(tmp_path: Path):
    _, env_dir = _роль(tmp_path, "admin")

    # Контейнеру админки — db.env без владельца
    assert set(_переменные(env_dir / "db.env")) == {"DB_CONNECTION", "DJANGO_DATABASE_URL"}
    assert set(_переменные(env_dir / "owner.env")) == {"DB_URL"}

    вызовы = (tmp_path / "log").read_text(encoding="utf-8").splitlines()
    migrate = [в for в in вызовы if в.endswith("app migrate")]
    assert len(migrate) == 1 and "compose.migrate.yml" in migrate[0]
    assert not any("compose.migrate.yml" in в for в in вызовы if в not in migrate)

    файлы = {f.name: f.read_text("utf-8") for f in (КОРЕНЬ / "deploy/prod/app").glob("*.yml")}
    assert [f for f, текст in файлы.items() if "/env/owner.env" in текст] == ["compose.migrate.yml"]


# ── Шлюз Лианы (docs/liana.md) ──────────────────────────────────────


def _блок(caddyfile: str, адрес: str) -> str:
    """Блок сайта Caddy с этим адресом — до закрывающей скобки в начале строки."""
    найдено = re.search(rf"^{re.escape(адрес)} \{{\n.*?^\}}\n", caddyfile, re.S | re.M)
    assert найдено is not None, адрес

    return найдено.group(0)


def test_шлюз_лианы_только_для_anthropic(tmp_path: Path):
    _, env_dir = _роль(tmp_path, "web", LIANA_MCP_DOMAIN="mcp.savdex.uz")
    caddyfile = (env_dir / "Caddyfile").read_text(encoding="utf-8")

    # На адресе сайта шлюза нет
    сайт = _блок(caddyfile, "savdex.uz")
    закрыт = r"@liana path /py/liana /py/liana/\*\n\thandle @liana \{\n\t\trespond 404"
    assert re.search(закрыт, сайт)

    # На своём адресе — только исходящие адреса Anthropic и только сам шлюз;
    # к админке — с хостом сайта, остальным — 403
    шлюз = _блок(caddyfile, "mcp.savdex.uz")
    assert "remote_ip 160.79.104.0/21 153.61.208.0/20\n\t\tpath /py/liana/mcp\n" in шлюз
    assert "reverse_proxy 10.0.1.16:10000 {\n\t\t\theader_up Host savdex.uz\n" in шлюз
    assert "max_size 64KiB" in шлюз
    assert re.search(r"\thandle \{\n\t\trespond 403\n", шлюз)
    assert "auth.caddy" not in шлюз


def test_без_адреса_шлюза_блока_нет(tmp_path: Path):
    _, env_dir = _роль(tmp_path, "web")
    caddyfile = (env_dir / "Caddyfile").read_text(encoding="utf-8")

    assert "remote_ip" not in caddyfile and "@liana path" in caddyfile


@pytest.mark.parametrize(
    "адрес", ["savdex.uz", "mcp.savdex.uz {\n}\nevil.uz", "mcp", "-mcp.savdex.uz"]
)
def test_адрес_шлюза_только_имя_хоста(tmp_path: Path, адрес: str):
    (tmp_path / "env").mkdir()
    итог = _bash(
        'bash "$SCRIPT" abc123 < /dev/null',
        SCRIPT=(СЕРВЕР / "prod-app.sh").as_posix(),
        SAVDEX_ROLE="web",
        SAVDEX_HOME=tmp_path.as_posix(),
        DB_IP="10.0.1.30",
        ADMIN_IP="10.0.1.16",
        LIANA_MCP_DOMAIN=адрес,
    )

    assert итог.returncode == 1 and "LIANA_MCP_DOMAIN" in итог.stderr
    assert not (tmp_path / "env" / "Caddyfile").exists()


def test_отпечаток_ключа_только_у_админки(tmp_path: Path):
    _, env_dir = _роль(tmp_path, "admin")

    # Нет секрета — пустой файл: compose поднимет контейнер, шлюза нет
    assert (env_dir / "liana.env").read_text(encoding="utf-8") == ""
    compose = (КОРЕНЬ / "deploy/prod/app/compose.yml").read_text(encoding="utf-8")
    assert "/env/liana.env" in compose

    # Пишет его выкладка только на машину админки — из секрета, через stdin
    выкладка = (КОРЕНЬ / ".github/workflows/prod.yml").read_text(encoding="utf-8")
    assert re.findall(r"\| ssh (\w+) '[^']*/opt/savdex/env/liana\.env'", выкладка) == ["admin"]
    assert "LIANA_MCP_KEY_SHA256: ${{ secrets.LIANA_MCP_KEY_SHA256 }}" in выкладка


def test_без_адреса_владельца_migrate_не_идёт(tmp_path: Path):
    _роль(tmp_path, "admin")
    (tmp_path / "env" / "owner.env").unlink()
    итог = _bash(
        'bash "$SCRIPT" abc123 --migrate < /dev/null',
        SCRIPT=(СЕРВЕР / "prod-app.sh").as_posix(),
        SAVDEX_ROLE="admin",
        SAVDEX_HOME=tmp_path.as_posix(),
        DB_IP="10.0.1.30",
        ADMIN_IP="10.0.1.16",
    )

    assert итог.returncode == 1 and "нет адреса владельца базы" in итог.stderr
