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
    "OEM 901234567",
    "Каталожный номер 901234567",
    "Каталожный номер: 90 123 45 67",
    "Серийный № 901234567",
    "Лот 901234567",
    "Заказ 901234567",
    "Инвойс 901234567",
    "Накладная 901234567",
    "Shartnoma raqami: 901234567",
    "Mahsulot kodi 901234567",
    "货号 901234567",
    "Артикул: 901234567, 911234568, 931234568",
    "ИНН (STIR): 712345678",
    "ИНН: ИП 612345678",
    "41.2994958, 69.2400734",
    "Размер (мм): 90 120 10 15; 90 120 10 20",
]
ОПИСАНИЯ = [
    "Бюджет проекта 998 500 000 000 сум",
    "Оборот 998 901 234 567 за год",
    "Работаем с 2019 2020 2021 2022 годов, поставка по всей стране",
    "ИНН 200123456, СТИР: 301234567, р/с 20208000900123456001",
    "Цена 1 200 000 - 1 500 000 сум, оптом 950000000 сум",
    "Телефон 900 000 - 950 000 сум, с чехлом дешевле",
    "Размеры 50 100 20 25 30 40, трубы 90 100 10 20 мм",
    "Автоматы 220/380/660/1000, артикул 901234567",
    "Лицензия № 901234567 от 10.12.2024, действует до 10.12.2029",
    "LED signal lamp, Telegram bot yaratish, Instagram marketing",
    "Арматура 63 100 16 25",
    "Матрас 90 200 18 22 в наличии",
    "Мощность 55 110 22 30 кВт",
    "Температура от -40 до +50 60 70 80 90",
    "Давление +100 200 300 400",
    "Телефон 128 256 512 1024",
    "Телефоны 1 200 000 - 1 500 000",
    "Разработка на ASP.NET, сервер Socket.IO",
    "Оплата через Payme.uz, свой сайт не нужен",
    "Color: white.Net weight 25 kg",
    "Доставка по городу.Online оплата",
    "Telegram: marketing, Instagram: target",
    "Telegram: reklama xizmati",
    "Обращаться 901234567",
    "Отопители Webasto.com, оплата Webmoney.ru",
    "Хостинг Siteground.com, Web ASP.NET, Web Socket.IO",
    "Сделаем сайт Tilda.com под ключ",
    "Аккумулятор 75 278 17 19",
    "Подшипники 62 203 62 04",
    "Втулка 55 112 63 48",
    "Шкаф 90 211 45 18",
    "Плитка 33 333 12 14",
    "Флаконы 50 101 12 24 штуки",
    "Швеллер 55-100-20-30",
    "Запчасти по номеру 901234567",
    "Tel 50 112 20 25, TG 50 120 30 40",
    "100 pcs @USD2.50 each",
    "Telegram bot2024, Instagram Reels2024",
    "Заказ 998-шт, код 4780012345678",
]

#: Контакты в связном тексте: текст — что должно остаться
КОНТАКТЫ = [
    ("Звоните +998 90 123-45-67 с утра", "Звоните [•••] с утра"),
    ("Звоните 998901234567 с утра", "Звоните [•••] с утра"),
    ("Звоните 998/90/123/45/67 с утра", "Звоните [•••] с утра"),
    ("Звоните 998_90_123_45_67 с утра", "Звоните [•••] с утра"),
    ("Склад (90) 123 45 67, ворота 2", "Склад [•••], ворота 2"),
    ("Цемент М 400 90 123-45-67 склад", "Цемент М 400 [•••] склад"),
    ("Тел. 90 123 45 67 97 765 43 21", "Тел. [•••] [•••]"),
    ("Тел. 90.123.45.67 у рынка", "Тел. [•••] у рынка"),
    ("Тел. 901234567/971234567 у рынка", "Тел. [•••]/[•••] у рынка"),
    ("Тел. 901234567, 971234567 у рынка", "Тел. [•••], [•••] у рынка"),
    ("Склад 90-123-45-67 у рынка", "Склад [•••] у рынка"),
    ("Звоните по номеру 901234567", "Звоните по номеру [•••]"),
    ("Пишите по номеру 90 123 45 67", "Пишите по номеру [•••]"),
    ("Азиз +998–90–123–45–67", "Азиз [•••]"),
    ("Азиз +998 90‑123‑45‑67", "Азиз [•••]"),
    ("Website: baza.uz", "Website: [•••]"),
    ("官网baza.uz欢迎", "官网[•••]欢迎"),
    ("Тел.:901234567г.Ташкент", "Тел.:[•••]г.Ташкент"),
    ("Мурожаат учун: 90 123 45 67", "Мурожаат учун: [•••]"),
    ("Цена 5000, 998901234567 сум", "Цена 5000, [•••] сум"),
    ("Размер 5, +998 90 123 45 67 см", "Размер 5, [•••] см"),
    ("998901234567ga qo'ng'iroq qiling", "[•••]ga qo'ng'iroq qiling"),
    ("请致电998901234567", "请致电[•••]"),
    ("水泥M400请致电90 123 45 67", "水泥M400请致电[•••]"),
    (
        "请访问我们的网站www.baza.uz获取更多信息，我们生产水泥",
        "请访问我们的网站[•••]获取更多信息，我们生产水泥",
    ),
    (
        "我们公司生产高质量水泥请发邮件到sale@baza.uz",
        "我们公司生产高质量水泥请发邮件到[•••]",
    ),
    ("Канал t.me/baza,цемент,кирпич", "Канал [•••],цемент,кирпич"),
    ("Наш сайт (https://baza.uz) и цены", "Наш сайт ([•••]) и цены"),
    ("Звоните @baza.uz", "Звоните [•••]"),
    ("Инстаграм instagram.com/baza, фото", "Инстаграм [•••], фото"),
    ("Москва 8 (495) 123-45-67 офис", "Москва [•••] офис"),
    ("Алматы +7 701 234 56 78 офис", "Алматы [•••] офис"),
    ("Китай +86 138 0013 8000 офис", "Китай [•••] офис"),
    ("тел. 90-12-345-67 Азиз", "тел. [•••] Азиз"),
    ("ИНН 200123456, звоните 901234567", "ИНН 200123456, звоните [•••]"),
    ("тел: 200123456 Азиз", "тел: [•••] Азиз"),
    ("Пишите sale@baza.uz сразу", "Пишите [•••] сразу"),
    ("Пишите sale(at)baza.uz сразу", "Пишите [•••] сразу"),
    ("Сайт: baza.uz и https://baza.uz/a", "Сайт: [•••] и [•••]"),
    ("Канал t.me/baza и wa.me/998901234567", "Канал [•••] и [•••]"),
    ("Бот @baza_uz и тг: ivan_petrov", "Бот [•••] и [•••]"),
    ("Наш telegram: baza2020 всегда", "Наш [•••] всегда"),
]

#: Контакты в коротких значениях: названии, категории, поле раздела
КОНТАКТЫ_ЗНАЧЕНИЙ = [
    ("База 90 123-45-67", "База [•••]"),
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

    своя = компания(name="Texno.uz LLC", description="Texno.uz — завод. Сайт: baza.uz")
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
        unit="шт 90 123-45-67",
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
    было["прежнее поле"] = _поле(разное, "old_field", "+998 90 123 45 67")
    было["прежнее чистое"] = _поле(разное, "old_brand", "Texno.uz")
    было["вариант"] = _поле(разное, "choice", "Набор 90 123 45 67")
    было["картинка"] = _поле(разное, "photo", "attributes/901234567.webp")
    было["деталь"] = _поле(разное, "spec_brand", "Texno.uz")
    было["деталь с телефоном"] = _поле(разное, "spec_grade", "М400 90 123-45-67")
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


def test_название_с_доменом_в_тексте_остаётся_а_названный_сайт_скрыт(старые):
    assert _значение("companies", "description", старые["своя"]) == "Texno.uz — завод. Сайт: [•••]"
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


def test_поле_которого_в_разделе_уже_нет(старые):
    """Карточка показывает и его — чистится так же."""
    assert _значение("listing_attributes", "value", старые["прежнее поле"]) == "[•••]"
    assert _значение("listing_attributes", "value", старые["прежнее чистое"]) == "Texno.uz"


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
    """«[•••]» длиннее «a.uz»: в столбце на 80 знаков запись не должна падать."""
    свежая_база()
    pk = компания(name="ООО «База»")
    sql("update companies set custom_category = %s", ["я" * 70 + " сайт:a.uz"])
    _прошла("--apply")
    assert _значение("companies", "custom_category", pk) == "я" * 70 + " сайт:[•••"
    assert "Изменится: компаний (название, описание, своя категория) — 0" in _прошла()


def _переводы(pk: int) -> tuple[Any, Any]:
    return sql("select title_i18n, description_i18n from listings where id = %s", [pk])[0]


def test_перевод_с_оставшимся_контактом_делается_заново():
    """Язык, где похожего на контакт больше, чем в оригинале, удаляется; другие — остаются."""
    свежая_база()
    цена = "1 200 000 - 1 500 000"
    переводы = {
        "title": "Цемент, звоните 90 123 45 67",
        "title_i18n": {
            "en": "Cement, call 90 123 45 67",
            "uz": "Sement, 901234567ga qo'ng'iroq qiling",
            "zh": "水泥",
            "kk": "Цемент, 901234567",
        },
        "description": f"ASP.NET, цена {цена} сум, звоните +998 90 123 45 67",
        "description_i18n": {
            "en": f"ASP.NET, price {цена} UZS, call +998 90 123 45 67",
            "uz": f"ASP.NET, narxi {цена} so'm, aloqa 901234567, 911234567",
            "tr": f"ASP.NET, {цена}, Azize 901234567",
            "ru": f"ASP.NET, {цена}, Азизу 901234567",
        },
    }
    своя = компания(name="ООО «База»")
    машинный = объявление(company_id=своя, **переводы)
    из_книги = объявление(company_id=своя, **переводы)
    sql("update listings set source = 'import' where id = %s", [из_книги])
    счёт = _прошла("--ids")
    assert f"(внесённый вручную не отличить) — 1\n  объявления: {машинный} (tr, uz)\n" in счёт
    _прошла("--apply")

    # kk и ru описания фоновый перевод не вернёт — они остаются; tr вернёт
    assert _переводы(машинный) == (
        {"en": "Cement, call [•••]", "zh": "水泥", "kk": "Цемент, 901234567"},
        {
            "en": f"ASP.NET, price {цена} UZS, call [•••]",
            "uz": f"ASP.NET, narxi {цена} so'm, aloqa [•••], [•••]",
            "ru": f"ASP.NET, {цена}, Азизу 901234567",
        },
    )
    # Писал человек: вычищено однозначное, ничего не удалено
    assert set(_переводы(из_книги)[0]) == {"en", "uz", "zh", "kk"}
    assert set(_переводы(из_книги)[1]) == {"en", "uz", "tr", "ru"}
    # Удалённые языки фоновый перевод видит и доберёт
    код = (
        "import django; django.setup();"
        "from savdex import translation_jobs as j; print(j.lacking('listings'))\n"
        "class T:\n    def translate(self, text, to): return to + ' ' + text\n"
        f"j.translate_listing({машинный}, T())"
    )
    итог = subprocess.run(
        [sys.executable, "-c", код],
        cwd=PYTHON,
        env={
            **ОКРУЖЕНИЕ,
            "PYTHONPATH": str(PYTHON),
            "DJANGO_SETTINGS_MODULE": "savdex.settings",
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert итог.returncode == 0, итог.stderr[-2000:]
    assert str(машинный) in итог.stdout
    assert _переводы(машинный)[0]["uz"] == "uz Цемент, звоните [•••]"
    assert "Изменится: объявлений (текст и переводы) — 0" in _прошла()


def test_вернувшийся_перевод_старого_текста_снова_убирается():
    """Фоновый перевод, начатый до чистки, записал контакт: второй запуск его убирает."""
    свежая_база()
    pk = объявление(
        title="Цемент, звоните [•••]",
        title_i18n={"uz": "Sement, 901234567ga qo'ng'iroq qiling", "en": "Cement, call [•••]"},
    )
    _прошла("--apply")
    assert _переводы(pk)[0] == {"en": "Cement, call [•••]"}


def test_перевод_выключен_языки_не_удаляются(monkeypatch):
    """Вернуть язык некому: остаётся и попадает в спорные."""
    свежая_база()
    pk = объявление(
        title="Цемент, звоните 90 123 45 67",
        title_i18n={"uz": "Sement, 901234567ga qo'ng'iroq qiling"},
    )
    monkeypatch.setitem(ОКРУЖЕНИЕ, "MACHINE_TRANSLATION_ENABLED", "false")
    вывод = _прошла("--apply", "--ids")
    assert _переводы(pk)[0] == {"uz": "Sement, 901234567ga qo'ng'iroq qiling"}
    assert "без перевода" not in вывод
    assert f"посмотреть вручную — 1\n  объявления: {pk}\n" in вывод


def test_половинка_символа_в_переводе_не_роняет_проход():
    свежая_база()
    битое, следом = (объявление(title="Труба, звоните 90 123 45 67") for _ in range(2))
    sql(
        "update listings set title_i18n = %s where id = %s",
        ['{"en": "Pipe \\ud83d \\u0000 call 90 123 45 67"}', битое],
    )
    _прошла("--apply")
    assert _значение("listings", "title", битое) == "Труба, звоните [•••]"
    assert "call [•••]" in _значение("listings", "title_i18n::text", битое)
    assert _значение("listings", "title", следом) == "Труба, звоните [•••]"


@pytest.mark.parametrize(
    "текст",
    [
        "Азиз 901234567",
        "Аккумулятор 75 278 17 19",
        "Сделаем сайт Tilda.com под ключ",
        "Азиз 90–123–45–67",
        "Азиз 90‑123‑45‑67",
        "Наш телеграмм-канал texno_market",
        "Телега: baza_uz",
        "ig: baza_uz",
        "inst: baza_uz",
        "wechat: baza88",
        "tiktok: baza_uz",
        "Завод baza.cn",
        "Завод база.рф",
        "Telegram: marketing",
    ],
)
def test_спорное_остаётся_и_попадает_в_ручную_проверку(текст):
    свежая_база()
    pk = компания(name="ООО «Чистая»", description=текст)
    вывод = _прошла("--apply", "--ids")
    assert _значение("companies", "description", pk) == текст
    assert f"посмотреть вручную — 1\n  компании: {pk}\n" in вывод


@pytest.mark.parametrize(
    "вид", ["[]", "null", "{}", '["a 90 123 45 67"]', '{"en": null, "uz": 5}', '"90 123 45 67"']
)
def test_переводы_неожиданного_вида_не_роняют_проход(вид):
    свежая_база()
    pk = объявление(title="Цемент, звоните 90 123 45 67")
    sql("update listings set title_i18n = %s where id = %s", [вид, pk])
    _прошла("--apply")
    assert _значение("listings", "title", pk) == "Цемент, звоните [•••]"
    assert _значение("listings", "title_i18n::text", pk) == вид


def test_адрес_страницы_с_номером_только_в_счёте():
    """Сайт при правке названия адрес не меняет — чистка тоже, но говорит о нём."""
    свежая_база()
    pk = объявление(title="Цемент, звоните 90 123 45 67")
    sql("update listings set slug = 'cement-zvonite-90-123-45-67-1' where id = %s", [pk])
    вывод = _прошла("--apply", "--ids")
    assert f"похоже на телефон (адрес не меняется) — 1\n  объявления: {pk}\n" in вывод
    assert _значение("listings", "slug", pk) == "cement-zvonite-90-123-45-67-1"


def test_справка_о_переводе_и_неохваченном():
    справка = " ".join(_прошла("--help").split())
    assert "повторить подсчёт" in справка
    assert "messages.body" in справка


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
    """База отказала на второй записи: первая готова, вторая цела, в выводе — только номер."""
    свежая_база()
    своя = компания(name="ООО «База»")
    первое, второе = (
        объявление(
            company_id=своя,
            title=f"Цемент {n} 90-123-45-67",
            description="Почта sale@baza.uz",
        )
        for n in (1, 2)
    )
    до = sql("select t::text from listings t where id = %s", [второе])
    sql(
        "create function stop_it() returns trigger language plpgsql as "
        "$$ begin raise exception 'stop %%', new.title; end $$"
    )
    sql(
        "create trigger stop_it after update on listings for each row "
        f"when (new.id = {второе}) execute function stop_it()"
    )

    сбой = _чистка("--apply")
    assert сбой.returncode != 0
    assert f"listings: id {второе}" in сбой.stderr
    assert "Traceback" not in сбой.stderr
    assert not any(к in сбой.stderr + сбой.stdout for к in ("90-123", "Цемент", "baza", "stop"))
    [(title, description, search)] = sql(
        "select title, description, search_text from listings where id = %s", [первое]
    )
    assert (title, description) == ("Цемент 1 [•••]", "Почта [•••]")
    assert "90-123" not in search
    assert sql("select t::text from listings t where id = %s", [второе]) == до

    sql("drop trigger stop_it on listings")
    assert "Изменено: объявлений (текст и переводы) — 1" in _прошла("--apply")
    assert _значение("listings", "title", второе) == "Цемент 2 [•••]"


def test_правка_владельца_во_время_чистки_не_теряется():
    """Владелец сохраняет текст, пока команда ждёт его строку: остаётся новый текст."""
    import psycopg

    свежая_база()
    pk = компания(name="ООО «База»", description="Старое, 90 123-45-67")

    with psycopg.connect(АДРЕС) as владелец:
        владелец.execute("update companies set description = 'Новое, 91 765-43-21'")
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
