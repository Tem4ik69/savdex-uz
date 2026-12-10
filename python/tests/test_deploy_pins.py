"""
Чужой код в проверках, сборке и выкладке — закреплён: действия GitHub —
по хешу коммита, образы Docker — по digest. Тег можно переставить на
другой код, хеш — нет.
"""

from __future__ import annotations

import re
from pathlib import Path

КОРЕНЬ = Path(__file__).resolve().parents[2]
WORKFLOWS = sorted((КОРЕНЬ / ".github/workflows").glob("*.yml"))
ВЫКЛАДКА = sorted(
    f for f in (КОРЕНЬ / "deploy").rglob("*") if f.suffix in (".yml", ".sh") and f.is_file()
)
DIGEST = r"@sha256:[0-9a-f]{64}"
#: Образы со стороны, которые запускают workflows и скрипты машин
ЧУЖИЕ = r"(?:postgres|caddy|python|rclone/rclone|grafana/alloy)"


def _строки(файл: Path) -> list[tuple[int, str]]:
    """Строки без комментариев — с номерами."""
    return [
        (номер, строка)
        for номер, строка in enumerate(файл.read_text(encoding="utf-8").splitlines(), 1)
        if not строка.lstrip().startswith("#")
    ]


def test_действия_по_хешу_коммита():
    найдено = 0

    for файл in WORKFLOWS:
        for номер, строка in _строки(файл):
            if (что := re.search(r"\buses: (\S+)(.*)", строка)) is None:
                continue

            if что.group(1).startswith("./"):
                continue

            найдено += 1
            assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", что.group(1)), f"{файл.name}:{номер}"
            # Версия — рядом, для людей: по хешу её не узнать
            assert re.fullmatch(r" # v\d+\.\d+\.\d+", что.group(2)), f"{файл.name}:{номер}"

    assert найдено > 5


def test_образы_по_digest():
    версии: dict[str, set[str]] = {}

    for файл in (*WORKFLOWS, *ВЫКЛАДКА):
        for номер, строка in _строки(файл):
            for образ in re.findall(rf"(?<![\w./-]){ЧУЖИЕ}:\d\S*|{ЧУЖИЕ}:v\d\S*", строка):
                полностью = образ.rstrip('}"')
                assert re.search(rf"{DIGEST}$", полностью), f"{файл.name}:{номер}: {образ}"
                имя, версия = полностью.split(":", 1)
                версии.setdefault(f"{имя}:{версия.split('.')[0]}", set()).add(версия)

    assert {"postgres:18", "caddy:2"} <= set(версии)
    # Одна версия на все машины и скрипты: поднимают — везде сразу
    for имя, разные in версии.items():
        assert len(разные) == 1, f"{имя}: {sorted(разные)}"


def test_образ_сайта_из_закреплённых():
    dockerfile = (КОРЕНЬ / "Dockerfile").read_text(encoding="utf-8")
    откуда = re.findall(r"^FROM (\S+)", dockerfile, re.M)
    откуда += [f for f in re.findall(r"--from=(\S+)", dockerfile) if "/" in f]
    откуда += re.findall(r"^# syntax=(\S+)", dockerfile)

    assert len(откуда) == 4
    for образ in откуда:
        assert re.search(rf"{DIGEST}$", образ), образ
