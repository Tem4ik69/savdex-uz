"""
Разовая чистка старых текстов (manage.py contacts_cleanup): что она
скрывает и что обязана оставить как есть.

Все случаи проходят через саму команду и настоящую базу: строки
записываются разом, команда запускается, каждый случай — своя проверка.

Нужен PostgreSQL (SAVDEX_PARITY_PG_URL).
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from typing import Any

import pytest

from .factories import категория, компания, объявление, отзыв
from .pg_admin import PYTHON, АДРЕС, ОКРУЖЕНИЕ, sql, нужна_база, свежая_база

pytestmark = нужна_база

ТАБЛИЦЫ = ("listings", "listing_attributes", "companies", "reviews", "company_contacts")

#: Обычные данные: чистка не меняет
НАЗВАНИЯ = [
    "Texno.uz LLC",
    "ООО «Stroy.uz»",
    "ООО «Ромашка» ИНН 200123456",
    "Telegram Bot Studio",
]
КАТЕГОРИИ = ["Плитка 300 600 900 1200", "Запчасти Texno.uz", "Signal lamp"]
ЗНАЧЕНИЯ_ПОЛЕЙ = [
    "арт. 901234567",
    "Артикул: 4780012345678",
    "SKU-901234567",
    "1200x2400x18, 1250x2500x18",
    "36 38 40 42 44 46",
    "ИНН 200123456",
    "ГОСТ 10178-85, ТУ 24.20.13.130-001-12345678-2018",
    "2019 2020 2021 2022",
    "1 200 000 - 1 500 000 сум",
    "Texno.uz",
    "901234567 мм",
]
ОПИСАНИЯ = [
    "Работаем с 2019 2020 2021 2022 годов, поставка по всей стране",
    "ИНН 200123456, СТИР: 301234567, р/с 20208000900123456001",
    "Цена 1 200 000 - 1 500 000 сум, оптом 950000000 сум",
    "Телефон 900 000 - 950 000 сум, с чехлом дешевле",
    "Размеры 50 100 20 25 30 40, трубы 90 100 10 20 мм",
    "Автоматы 220/380/660/1000, артикул 901234567",
    "Лицензия № 901234567 от 10.12.2024, действует до 10.12.2029",
    "LED signal lamp, Telegram bot yaratish, Instagram marketing",
]

#: Контакты в связном тексте: текст — что должно остаться
КОНТАКТЫ = [
    ("Звоните +998 90 123-45-67 с утра", "Звоните [•••] с утра"),
    ("Звоните 998901234567 с утра", "Звоните [•••] с утра"),
    ("Звоните 998/90/123/45/67 с утра", "Звоните [•••] с утра"),
    ("Звоните 998_90_123_45_67 с утра", "Звоните [•••] с утра"),
    ("Склад (90) 123 45 67, ворота 2", "Склад [•••], ворота 2"),
    ("Цемент М 400 90 123 45 67 склад", "Цемент М 400 [•••] склад"),
    ("Склад 90 123 45 67 97 765 43 21", "Склад [•••] [•••]"),
    ("Склад 90.123.45.67 у рынка", "Склад [•••] у рынка"),
    ("Склад 901234567/971234567 у рынка", "Склад [•••]/[•••] у рынка"),
    ("Склад 901234567,971234567 у рынка", "Склад [•••],[•••] у рынка"),
    ("Москва 8 (495) 123-45-67 офис", "Москва [•••] офис"),
    ("Алматы +7 701 234 56 78 офис", "Алматы [•••] офис"),
    ("Китай +86 138 0013 8000 офис", "Китай [•••] офис"),
    ("тел. 90-12-345-67 Азиз", "тел. [•••] Азиз"),
    ("ИНН 200123456, звоните 901234567", "ИНН 200123456, звоните [•••]"),
    ("тел: 200123456 Азиз", "тел: [•••] Азиз"),
    ("Пишите sale@baza.uz сразу", "Пишите [•••] сразу"),
    ("Пишите sale(at)baza.uz сразу", "Пишите [•••] сразу"),
    ("Сайт baza.uz и https://baza.uz/a", "Сайт [•••] и [•••]"),
    ("Канал t.me/baza и wa.me/998901234567", "Канал [•••] и [•••]"),
    ("Бот @baza_uz и тг: ivan.petrov", "Бот [•••] и [•••]"),
    ("Наш telegram baza2020 всегда", "Наш [•••] всегда"),
]

#: Контакты в коротких значениях: названии, категории, поле раздела
КОНТАКТЫ_ЗНАЧЕНИЙ = [
    ("База 90 123 45 67", "База [•••]"),
    ("База +998901234567", "База [•••]"),
    ("База sale@baza.uz", "База [•••]"),
    ("База https://baza.uz", "База [•••]"),
    ("База t.me/baza", "База [•••]"),
    ("База @baza_uz", "База [•••]"),
]


def _чистка(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "manage.py", "contacts_cleanup", *args],
        cwd=PYTHON,
        env={**ОКРУЖЕНИЕ, "PYTHONPATH": str(PYTHON)},
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def _прошла(*args: str) -> str:
    итог = _чистка(*args)
    assert итог.returncode == 0, итог.stderr[-3000:]

    return итог.stdout


def _снимок() -> dict[str, list[tuple[Any, ...]]]:
    """Все строки таблиц чистки: ctid меняется и при записи «того же самого»."""
    return {t: sql(f"select ctid::text, t::text from {t} t order by id") for t in ТАБЛИЦЫ}


def _значение(таблица: str, столбец: str, pk: int) -> Any:
    return sql(f"select {столбец} from {таблица} where id = %s", [pk])[0][0]


def _поле(listing_id: int, key: str, value: str) -> int:
    return int(
        sql(
            "insert into listing_attributes (listing_id, key, value, created_at, updated_at) "
            "values (%s, %s, %s, now(), now()) returning id",
            [listing_id, key, value],
        )[0][0]
    )


@pytest.fixture(scope="module")
def старые() -> dict[str, Any]:
    """Старые записи всех видов, подсчёт, запись и второй запуск."""
    свежая_база()
    раздел = категория()
    for key, kind, options in (
        ("note", "text", None),
        ("number", "number", None),
        ("choice", "select", ["Набор 90 123 45 67", "Texno.uz"]),
        ("photo", "image", None),
    ):
        sql(
            "insert into category_fields (category_id, key, label, type, options, created_at, "
            "updated_at) values (%s, %s, %s, %s, %s, now(), now())",
            [раздел, key, key, kind, json.dumps(options) if options else None],
        )

    своя = компания(name="Texno.uz LLC", description="Texno.uz — завод. Сайт baza.uz")
    было: dict[str, Any] = {"своя": своя}
    было["название"] = {т: компания(name=т) for т in НАЗВАНИЯ}
    было["название"] |= {т: компания(name=т) for т, _ in КОНТАКТЫ_ЗНАЧЕНИЙ}
    было["категория"] = {}
    for т in (*КАТЕГОРИИ, *(т for т, _ in КОНТАКТЫ_ЗНАЧЕНИЙ)):
        было["категория"][т] = компания(name="ООО «Чистая»")
        sql(
            "update companies set custom_category = %s where id = %s",
            [т, было["категория"][т]],
        )
    for имя, таблица in (("о себе", "companies"), ("описание", "listings")):
        создать = (
            (lambda т: компания(name="ООО «Чистая»", description=т))
            if таблица == "companies"
            else (lambda т: объявление(company_id=своя, title="Цемент М400", description=т))
        )
        было[имя] = {т: создать(т) for т in (*ОПИСАНИЯ, *(т for т, _ in КОНТАКТЫ))}
    было["ответ"] = {т: отзыв(company_id=своя, reply=т) for т in (*ОПИСАНИЯ, КОНТАКТЫ[0][0])}
    было["поле"] = {
        т: _поле(объявление(company_id=своя, category_id=раздел), "note", т)
        for т in (*ЗНАЧЕНИЯ_ПОЛЕЙ, *(т for т, _ in КОНТАКТЫ_ЗНАЧЕНИЙ))
    }
    разное = объявление(
        company_id=своя,
        category_id=раздел,
        title="Кирпич Texno.uz оптом",
        unit="шт 90 123 45 67",
    )
    sql(
        "update listings set delivery_terms = %s, delivery_terms_i18n = %s, "
        "payment_terms_i18n = %s where id = %s",
        [
            "Звоните 90 123 45 67",
            json.dumps({"en": "Call 90 123 45 67", "uz": "Ikki kunda"}),
            json.dumps({"en": "Prepayment, sale@baza.uz"}),
            разное,
        ],
    )
    было["разное"] = разное
    было["числом"] = _поле(разное, "number", "901234567890")
    было["телефон числом"] = _поле(
        объявление(company_id=своя, category_id=раздел), "number", "998901234567"
    )
    было["вариант"] = _поле(разное, "choice", "Набор 90 123 45 67")
    было["картинка"] = _поле(разное, "photo", "attributes/901234567.webp")
    было["деталь"] = _поле(разное, "spec_brand", "Texno.uz")
    было["деталь с телефоном"] = _поле(разное, "spec_grade", "М400 90 123 45 67")
    было["реквизит в детали"] = _поле(разное, "spec_sizes", "арт. 901234567")

    до = _снимок()
    было["счёт"] = _прошла()
    было["подсчёт ничего не записал"] = _снимок() == до
    было["запись"] = _прошла("--apply")
    после = _снимок()
    было["второй запуск"] = _прошла("--apply")
    было["второй ничего не записал"] = _снимок() == после

    return было


# ── Не портит ────────────────────────────────────────────────────────


@pytest.mark.parametrize("текст", НАЗВАНИЯ)
def test_название_не_портится(старые, текст):
    assert _значение("companies", "name", старые["название"][текст]) == текст


@pytest.mark.parametrize("текст", КАТЕГОРИИ)
def test_своя_категория_не_портится(старые, текст):
    assert _значение("companies", "custom_category", старые["категория"][текст]) == текст


@pytest.mark.parametrize("текст", ЗНАЧЕНИЯ_ПОЛЕЙ)
def test_поле_раздела_не_портится(старые, текст):
    assert _значение("listing_attributes", "value", старые["поле"][текст]) == текст


@pytest.mark.parametrize("текст", ОПИСАНИЯ)
def test_описание_не_портится(старые, текст):
    assert _значение("companies", "description", старые["о себе"][текст]) == текст
    assert _значение("listings", "description", старые["описание"][текст]) == текст
    assert _значение("reviews", "reply", старые["ответ"][текст]) == текст


def test_значения_не_из_свободного_ввода_не_портятся(старые):
    """Вариант из списка, путь картинки, число и артикул в детали — не контакты."""
    for имя, значение in (
        ("числом", "901234567890"),
        ("вариант", "Набор 90 123 45 67"),
        ("картинка", "attributes/901234567.webp"),
        ("деталь", "Texno.uz"),
        ("реквизит в детали", "арт. 901234567"),
    ):
        assert _значение("listing_attributes", "value", старые[имя]) == значение


def test_своё_название_в_тексте_остаётся_а_чужой_сайт_скрыт(старые):
    assert _значение("companies", "description", старые["своя"]) == "Texno.uz — завод. Сайт [•••]"
    assert _значение("listings", "title", старые["разное"]) == "Кирпич Texno.uz оптом"


# ── Скрывает ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(("текст", "итог"), КОНТАКТЫ)
def test_контакт_в_описании_скрыт(старые, текст, итог):
    assert _значение("companies", "description", старые["о себе"][текст]) == итог
    assert _значение("listings", "description", старые["описание"][текст]) == итог


@pytest.mark.parametrize(("текст", "итог"), КОНТАКТЫ_ЗНАЧЕНИЙ)
def test_контакт_в_коротком_значении_скрыт(старые, текст, итог):
    assert _значение("companies", "name", старые["название"][текст]) == итог
    assert _значение("companies", "custom_category", старые["категория"][текст]) == итог
    assert _значение("listing_attributes", "value", старые["поле"][текст]) == итог


def test_контакт_в_остальных_полях_скрыт(старые):
    """Единица, условия, их переводы, число, деталь товара, ответ на отзыв."""
    [(unit, delivery, delivery_i18n, payment_i18n)] = sql(
        "select unit, delivery_terms, delivery_terms_i18n, payment_terms_i18n from listings "
        "where id = %s",
        [старые["разное"]],
    )
    assert (unit, delivery) == ("шт [•••]", "Звоните [•••]")
    assert delivery_i18n == {"en": "Call [•••]", "uz": "Ikki kunda"}
    assert payment_i18n == {"en": "Prepayment, [•••]"}
    assert _значение("listing_attributes", "value", старые["телефон числом"]) == "[•••]"
    assert _значение("listing_attributes", "value", старые["деталь с телефоном"]) == "М400 [•••]"
    текст, итог = КОНТАКТЫ[0]
    assert _значение("reviews", "reply", старые["ответ"][текст]) == итог


def test_поиск_не_находит_скрытое(старые):
    текст, _ = КОНТАКТЫ_ЗНАЧЕНИЙ[0]
    assert "90 123" not in _значение("companies", "search_text", старые["название"][текст])
    текст, _ = КОНТАКТЫ[0]
    assert "90 123" not in _значение("listings", "search_text", старые["описание"][текст])


# ── Запуск ───────────────────────────────────────────────────────────


def test_подсчёт_ничего_не_пишет(старые):
    assert старые["подсчёт ничего не записал"]


def test_второй_запуск_ничего_не_меняет(старые):
    assert старые["второй ничего не записал"]
    строки = [s for s in старые["второй запуск"].splitlines() if s.startswith("Изменено")]
    assert len(строки) == 5
    assert all(s.endswith("— 0") for s in строки)


def test_вывод_числа_по_полям_без_самих_текстов(старые):
    счёт = старые["счёт"]
    assert f"  custom_category — {len(КОНТАКТЫ_ЗНАЧЕНИЙ)}\n" in счёт
    assert "  delivery_terms_i18n — 1\n" in счёт
    assert "посмотреть вручную" in счёт
    # Подсчёт обещает ровно то, что потом записано
    обещано = [s.partition("— ")[2] for s in счёт.splitlines() if s.startswith("Изменится")]
    записано = [
        s.rpartition("— ")[2] for s in старые["запись"].splitlines() if s.startswith("Изменено")
    ]
    assert [s.rpartition("— ")[2] for s in обещано] == записано
    for вывод in (счёт, старые["запись"], старые["второй запуск"]):
        assert not any(
            кусок in вывод.lower() for кусок in ("90 123", "901234567", "@", "baza", "texno", "998")
        )


def test_маска_длиннее_контакта_не_срывает_запись():
    """«[•••]» длиннее «t.me»: в столбце на 80 знаков запись не должна падать."""
    свежая_база()
    pk = компания(name="ООО «База»")
    sql("update companies set custom_category = %s", ["я" * 75 + " t.me"])
    _прошла("--apply")
    assert _значение("companies", "custom_category", pk) == "я" * 75 + " [•••"
    assert "Изменится: компаний (название, описание, своя категория) — 0" in _прошла()


def test_номера_записей_по_просьбе():
    свежая_база()
    грязная = компания(name="ООО «База»", description="Звоните 90 123 45 67")
    спорная = компания(name="Texno.uz LLC")
    assert "компании: " not in _прошла()
    вывод = _прошла("--ids")
    assert f"  компании: {грязная}\n" in вывод
    assert f"  компании: {спорная}\n" in вывод
    assert "90 123" not in вывод
    assert "Texno" not in вывод


def test_прерванная_чистка_оставляет_записи_целыми():
    """Сбой на второй записи: первая готова, вторая не тронута, повтор доделывает."""
    свежая_база()
    своя = компания(name="ООО «База»")
    первое, второе = (
        объявление(
            company_id=своя,
            title=f"Цемент {n} 90 123 45 67",
            description="Почта sale@baza.uz",
        )
        for n in (1, 2)
    )
    до = sql("select t::text from listings t where id = %s", [второе])
    sql(
        "create function stop_it() returns trigger language plpgsql as "
        "$$ begin raise exception 'stop'; end $$"
    )
    sql(
        "create trigger stop_it after update on listings for each row "
        f"when (new.id = {второе}) execute function stop_it()"
    )

    assert _чистка("--apply").returncode != 0
    [(title, description, search)] = sql(
        "select title, description, search_text from listings where id = %s", [первое]
    )
    assert (title, description) == ("Цемент 1 [•••]", "Почта [•••]")
    assert "90 123" not in search
    assert sql("select t::text from listings t where id = %s", [второе]) == до

    sql("drop trigger stop_it on listings")
    assert "Изменено: объявлений (текст и переводы) — 1" in _прошла("--apply")
    assert _значение("listings", "title", второе) == "Цемент 2 [•••]"


def test_правка_владельца_во_время_чистки_не_теряется():
    """Владелец сохраняет текст, пока команда ждёт его строку: остаётся новый текст."""
    import psycopg

    свежая_база()
    pk = компания(name="ООО «База»", description="Старое, 90 123 45 67")

    with psycopg.connect(АДРЕС) as владелец:
        владелец.execute("update companies set description = 'Новое, 91 765 43 21'")
        команда = subprocess.Popen(
            [sys.executable, "manage.py", "contacts_cleanup", "--apply"],
            cwd=PYTHON,
            env={**ОКРУЖЕНИЕ, "PYTHONPATH": str(PYTHON)},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        for _ in range(300):
            if sql(
                "select 1 from pg_stat_activity where datname = current_database() "
                "and wait_event_type = 'Lock'"
            ):
                break

            time.sleep(0.1)
        else:
            команда.kill()
            pytest.fail("команда не дошла до строки владельца")

        владелец.commit()

    assert команда.wait(60) == 0
    assert _значение("companies", "description", pk) == "Новое, [•••]"
