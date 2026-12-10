"""
Н21: контакты не видны бесплатно мимо раскрытия — маска в свободном
тексте и разовая чистка старых текстов (manage.py contacts_cleanup).

Нужен PostgreSQL (SAVDEX_PARITY_PG_URL) для чистки.
"""

from __future__ import annotations

import subprocess
import sys

import pytest

from savdex.contact_mask import mask_contacts, mask_spec
from savdex.web import specs

from .factories import компания, объявление, отзыв
from .pg_admin import PYTHON, ОКРУЖЕНИЕ, sql, нужна_база, свежая_база


@pytest.mark.parametrize(
    ("текст", "итог"),
    [
        # Разделители, которые раньше пропускались
        ("Пишите ivan(at)mail.uz", "Пишите [•••]"),
        ("Пишите ivan [at] mail.uz", "Пишите [•••]"),
        ("сайт savdex.uz/catalog", "сайт [•••]"),
        ("wa.me/998901234567", "[•••]"),
        ("telegram ivan_petrov", "[•••]"),
        ("тг: ivan.petrov", "[•••]"),
        ("звоните 90.123.45.67", "звоните [•••]"),
        ("звоните 998/90/123/45/67", "звоните [•••]"),
        ("звоните 998_90_123_45_67", "звоните [•••]"),
        # Обычный текст не трогается
        ("цена 1 200 000, 1.250.000 сум, 12.03.2024", "цена 1 200 000, 1.250.000 сум, 12.03.2024"),
        ("Цемент М400, т.д., 50 кг", "Цемент М400, т.д., 50 кг"),
        ("Тг каналы есть", "Тг каналы есть"),
    ],
)
def test_маска(текст, итог):
    assert mask_contacts(текст) == итог


@pytest.mark.parametrize(
    "значение",
    [
        "36 38 40 42 44 46",
        "90 100 110 120 130",
        "XS-XXL, 42/44/46/48/50",
        "220 / 380 / 660",
        "220/380/660 В",
        "ТУ 24.20.13.130-001-12345678-2018",
        "ГОСТ 10178-85",
        "ГОСТ 31108-2020, ЦЕМ I 42,5Н",
        "ГОСТ Р 52544-2006, А500С",
        "O'z DSt 2830:2014",
        "EN 10204-2004-3.1",
        "ISO 9001:2015",
        "signal lamp",
        "Signal: red lamp",
        "IMO 9321483",
        "Viber tape",
        "Skype edition",
        "Texno.uz",
        "Texno.uz LLC",
        "At.me",
        "арт. 100-200-300-400",
        "SKU-901234567",
        "AB901234567",
        "SN 1234567890",
        "4780012345678",
        "47800123",
        "9989012345678",
        "06901234567892",
        "ИКПУ 06901001001000000",
        "ОКПД2 24.20.13.130",
        "ТН ВЭД 7214 20 000 0",
        "12Х18Н10Т / AISI 321 / 1.4541",
        "1200x2400x18, 1250x2500x18",
        "-40...+60 °C",
        "0.5/0.7/1.0/1.2/1.5/2.0/2.5",
        "RAL 9003, RAL 9005, RAL 7024",
        "Ø 57, 76, 89, 108, 133, 159",
        "10@200 мм",
    ],
)
def test_детали_товара_не_портятся(значение):
    """Размеры, ГОСТы, артикулы и штрихкоды — не контакты."""
    assert mask_spec(значение) == значение
    assert specs.clean("spec_grade", значение) == значение


@pytest.mark.parametrize(
    ("значение", "итог"),
    [
        ("серый +998 90 123-45-67", "серый [•••]"),
        ("серый, +998901234567.", "серый, [•••]."),
        ("998 90 123 45 67", "[•••]"),
        ("998901234567", "[•••]"),
        ("998-90-123-45-67", "[•••]"),
        ("99 890 123 45 67", "[•••]"),
        ("тел.901234567", "тел.[•••]"),
        ("звоните 90 123 45 67", "звоните [•••]"),
        ("М400 (90) 123-45-67", "М400 [•••]"),
        ("71 200-00-00, 90.123.45.67", "[•••], [•••]"),
        ("8 (901) 234-56-78", "[•••]"),
        ("+7 701 234 56 78", "[•••]"),
        ("+86 138 0013 8000", "[•••]"),
        ("sales@cement.uz", "[•••]"),
        ("sales(at)cement.uz", "[•••]"),
        ("https://cement.uz", "[•••]"),
        ("www.cement.uz", "[•••]"),
        ("cement.uz/contacts", "[•••]"),
        ("t.me/cement_uz", "[•••]"),
        ("cement.t.me", "[•••]"),
        ("wa.me/998901234567", "[•••]"),
        ("Бренд @cement_uz", "Бренд [•••]"),
        ("тг: cement_uz", "[•••]"),
        ("telegram cement_uz", "[•••]"),
    ],
)
def test_контакты_в_деталях_товара(значение, итог):
    assert mask_spec(значение) == итог
    assert "[•••]" in (specs.clean("spec_grade", значение) or "")


@pytest.mark.parametrize(
    ("ключ", "значение", "итог"),
    [
        ("spec_weight", "12345678 kg", "12345678 kg"),
        ("spec_weight", "50,5 kg", "50.5 kg"),
        ("spec_weight", "901234567 kg", None),
        ("spec_weight", "90123456.7 kg", None),
        ("spec_dimensions", "1200x2400x1800 mm", "1200x2400x1800 mm"),
        ("spec_dimensions", "901234567xx mm", None),
        ("spec_dimensions", "9012345.67xx mm", None),
    ],
)
def test_длинное_число_в_измерении(ключ, значение, итог):
    assert specs.clean(ключ, значение) == итог


def _чистка(*args: str) -> str:
    вывод = subprocess.run(
        [sys.executable, "manage.py", "contacts_cleanup", *args],
        cwd=PYTHON,
        env={**ОКРУЖЕНИЕ, "PYTHONPATH": str(PYTHON)},
        capture_output=True,
        text=True,
    )
    assert вывод.returncode == 0, вывод.stderr[-3000:]

    return вывод.stdout


@нужна_база
def test_разовая_чистка_старых_текстов():
    свежая_база()
    чистая = компания(name="ООО «Чистая»", description="Цемент оптом")
    грязная = компания(name="ООО «Стройбаза» 90 123-45-67", description="Пишите sale(at)baza.uz")
    объявление(company_id=чистая, title="Цемент М400 Ташкент", description="Со склада")
    грязное = объявление(
        company_id=грязная,
        title="Цемент звоните 90 123 45 67",
        description="Со склада, тг: baza_uz",
        unit="90 123-45-67",
        title_i18n={"en": "Cement call 90 123 45 67"},
    )
    отзыв(company_id=грязная, reply="Спасибо! Наш номер 90 123 45 67")
    sql("update companies set custom_category = 'Смеси 90 123-45-67' where id = %s", [грязная])
    for ключ, значение in (
        ("spec_brand", "90 123-45-67"),
        ("spec_sizes", "36 38 40 42 44 46"),
        ("spec_weight", "50 kg"),
    ):
        sql(
            "insert into listing_attributes (listing_id, key, value, created_at, updated_at) "
            "values (%s, %s, %s, now(), now())",
            [грязное, ключ, значение],
        )
    for вид, значение in (("website", "baza.uz"), ("website", "+998 90 123 45 67")):
        sql(
            "insert into company_contacts (company_id, type, value, is_public, sort_order, "
            "created_at, updated_at) values (%s, %s, %s, true, 0, now(), now())",
            [грязная, вид, значение],
        )
    до = sql("select id, updated_at from listings order by id")

    # Без --apply — только числа, база не меняется
    счёт = _чистка()
    assert "Изменится: объявлений (текст и переводы) — 1" in счёт
    assert "Изменится: компаний (название, описание, своя категория) — 1" in счёт
    assert "Изменится: значений полей раздела и деталей товара — 1" in счёт
    assert "Изменится: ответов на отзывы — 1" in счёт
    assert "Изменится: контактов «Сайт» не с адресом сайта — скрыть — 1" in счёт
    assert sql("select count(*) from listings where title like '%%[•••]%%'") == [(0,)]

    вывод = _чистка("--apply")
    assert "Изменено: объявлений (текст и переводы) — 1" in вывод

    [(title, description, unit, i18n, search)] = sql(
        "select title, description, unit, title_i18n::text, search_text from listings "
        "where id = %s",
        [грязное],
    )
    assert (title, description, unit) == ("Цемент звоните [•••]", "Со склада, [•••]", "[•••]")
    assert "90 123" not in i18n and "90 123" not in search
    assert sql("select name, description from companies where id = %s", [грязная]) == [
        ("ООО «Стройбаза» [•••]", "Пишите [•••]")
    ]
    assert sql("select custom_category from companies where id = %s", [грязная]) == [
        ("Смеси [•••]",)
    ]
    assert sql("select value from listing_attributes where key like 'spec_%%' order by key") == [
        ("[•••]",),
        ("36 38 40 42 44 46",),
        ("50 kg",),
    ]
    assert sql("select reply from reviews") == [("Спасибо! Наш номер [•••]",)]
    assert sql("select value, is_public from company_contacts order by id") == [
        ("baza.uz", True),
        ("+998 90 123 45 67", False),
    ]
    # Чистое не тронуто; updated_at — ни у кого: это не правка владельца
    assert sql("select title from listings where company_id = %s", [чистая]) == [
        ("Цемент М400 Ташкент",)
    ]
    assert sql("select id, updated_at from listings order by id") == до
    # Второй проход — нечего менять
    assert "Изменится: объявлений (текст и переводы) — 0" in _чистка()
