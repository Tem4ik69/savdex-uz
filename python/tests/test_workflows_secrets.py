"""
Секреты выкладки (.github/workflows): боевые ключи — в защищённом
окружении production (одобрение владельца, только основная ветка), а не
на уровне репозитория, где их достаёт любая ветка и код из PR.

Проверка по тексту workflow: PyYAML в зависимостях проекта нет, а
структура, которую надо удержать, видна по отступам.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
MAIN = "refs/heads/main"


def _текст(имя: str) -> str:
    return (WORKFLOWS / имя).read_text(encoding="utf-8")


def _задачи(текст: str) -> dict[str, str]:
    """Задачи workflow: имя → её строки (отступ задачи — два пробела)."""
    после = текст.split("\njobs:\n", 1)[1]
    части = re.split(r"^  ([A-Za-z0-9_-]+):\n", после, flags=re.M)

    return dict(zip(части[1::2], части[2::2], strict=True))


def _окружение(задача: str) -> str | None:
    найдено = re.search(r"^    environment:\n      name: (\S+)", задача, re.M)

    return найдено.group(1) if найдено else None


@pytest.mark.parametrize("имя", ["prod.yml", "alerts.yml"])
def test_секреты_только_нужному_шагу(имя):
    """Секрет — в env шага (отступ 10), не в env всей задачи (отступ 6)."""
    for номер, строка in enumerate(_текст(имя).splitlines(), 1):
        if "${{ secrets." in строка:
            отступ = len(строка) - len(строка.lstrip())
            assert отступ >= 10, f"{имя}:{номер}: секрет на уровне задачи"


@pytest.mark.parametrize("имя", ["prod.yml", "alerts.yml"])
def test_секреты_только_в_окружении_production(имя):
    for название, задача in _задачи(_текст(имя)).items():
        if "${{ secrets." in задача:
            assert _окружение(задача) == "production", f"{имя}: {название}"


def test_prod_только_с_основной_ветки():
    задачи = _задачи(_текст("prod.yml"))

    assert MAIN in задачи["plan"].split("\n    runs-on:", 1)[0]
    assert "needs: plan" in задачи["deploy"]


def test_тревоги_pr_без_секретов():
    """Код из PR проверяет только файл правил; ключи — задаче основной ветки."""
    задачи = _задачи(_текст("alerts.yml"))

    for название, задача in задачи.items():
        if "secrets." in задача or "${{ github.token }}" in задача:
            условие = задача.split("\n    runs-on:", 1)[0]
            assert "github.event_name != 'pull_request'" in условие, название
            assert MAIN in условие, название


# ── Тестовый и превью — отдельно от боевых машин ────────────────────


@pytest.mark.parametrize("имя", ["staging.yml", "preview.yml"])
def test_с_тестового_на_боевые_не_ходят(имя):
    assert "PROD_" not in _текст(имя)


@pytest.mark.parametrize(("имя", "задача"), [("staging.yml", "deploy"), ("preview.yml", "preview")])
def test_ключ_тестового_в_своём_окружении_с_основной_ветки(имя, задача):
    задачи = _задачи(_текст(имя))
    текст = задачи[задача]

    assert _окружение(текст) == "staging"
    # Иначе GitHub сам записал бы «выкладку» staging с чужим коммитом, а по
    # последней такой записи prod.yml выбирает кандидата
    assert "    environment:\n      name: staging\n      deployment: false\n" in текст
    assert f"github.ref == '{MAIN}'" in текст.split("\n    runs-on:", 1)[0]
    # Только свой ключ: ключ боевых машин — даже не запасным (у staging нет
    # одобрения, проверка 16.12, №2)
    assert "SSH_KEY: ${{ secrets.STAGING_SSH_KEY }}" in текст
    assert "DEPLOY_SSH_KEY" not in _текст(имя)
    # Остальным задачам ключ не нужен
    for название, другая in задачи.items():
        assert название == задача or "secrets." not in другая


def test_тестовый_выкладывает_только_слитое():
    текст = _задачи(_текст("staging.yml"))["deploy"]

    assert 0 < текст.index("merge-base --is-ancestor HEAD origin/main") < текст.index("SSH_KEY:")


# ── Владельцы выкладки (CODEOWNERS) ─────────────────────────────────


def test_у_выкладки_и_кода_владельца_базы_есть_владельцы():
    корень = WORKFLOWS.parents[1]
    строки = (корень / ".github/CODEOWNERS").read_text(encoding="utf-8").splitlines()
    владельцы = {s.split()[0]: set(s.split()[1:]) for s in строки if s and s[0] != "#"}

    for путь, кто in владельцы.items():
        assert (корень / путь.lstrip("/")).exists(), f"{путь} — опечатка: такого файла нет"
        assert кто == {"@Tem4ik69", "@nsayfullaev2007-dev"}, путь

    assert {"/.github/workflows/", "/deploy/", "/docker/", "/Dockerfile"} <= set(владельцы)
    # Команды, которые скрипт запуска выполняет владельцем базы
    запуск = (корень / "docker/entrypoint.sh").read_text(encoding="utf-8")
    команды = set(re.findall(r"\bpy_owner ([a-z_]+)", запуск))
    assert команды
    for команда in команды:
        assert f"/python/savdex/management/commands/{команда}.py" in владельцы, команда


# ── Ключи машин и токен checkout (проверка 16.12, №12 и №15) ────────


def test_релиз_без_закреплённых_ключей_машин_не_идёт():
    """Пустая PROD_KNOWN_HOSTS — ошибка, а не ssh-keyscan: снятый по сети ключ не проверен."""
    текст = _текст("prod.yml")

    assert "ssh-keyscan" not in текст.replace("снятый ssh-keyscan", "")
    assert 'if [ -z "$KNOWN_HOSTS" ]; then' in текст
    блок = текст.split('if [ -z "$KNOWN_HOSTS" ]; then', 1)[1].split("fi\n", 1)[0]
    assert "exit 1" in блок


@pytest.mark.parametrize("имя", sorted(p.name for p in WORKFLOWS.glob("*.yml")))
def test_checkout_не_оставляет_токен_в_git(имя):
    """У каждого actions/checkout — persist-credentials: false."""
    строки = _текст(имя).splitlines()

    for номер, строка in enumerate(строки):
        if "uses: actions/checkout@" in строка:
            дальше = "\n".join(строки[номер + 1 : номер + 6])
            assert "persist-credentials: false" in дальше, f"{имя}:{номер + 1}"
