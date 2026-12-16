"""
Проверка 16.12, №16: переход по адресу из ответа сервера — только через
resources/js/lib/safeRedirect.ts (https: и пути этого сайта).

Проверка по тексту: своих проверок фронтенда (vitest и т. п.) в проекте
нет, а держать надо одно — чтобы новый window.location.assign с адресом
из JSON не появился в обход помощника.
"""

from __future__ import annotations

import re
from pathlib import Path

JS = Path(__file__).resolve().parents[2] / "resources" / "js"
HELPER = JS / "lib" / "safeRedirect.ts"


def test_переходы_только_через_помощника():
    найдено = []

    for файл in JS.rglob("*.ts*"):
        if файл == HELPER:
            continue

        текст = файл.read_text(encoding="utf-8")

        if re.search(r"location\.(assign|replace)\(|location\.href\s*=", текст):
            найдено.append(str(файл.relative_to(JS)))

    assert найдено == []


def test_помощник_пускает_только_https_и_свои_пути():
    текст = HELPER.read_text(encoding="utf-8")

    assert "url.protocol === 'https:'" in текст
    # «//хост» — чужой адрес, обратная косая черта и управляющие символы — отказ
    assert "text.startsWith('//') ? null : text" in текст
    assert "[\\u0000-\\u001f\\u007f\\\\]" in текст
