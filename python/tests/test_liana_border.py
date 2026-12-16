"""
Граница Узбекистана в шлюзе Лианы (savdex/liana/border.py) — без базы.

- запись иностранная, только если есть явный иностранный признак и нет
  ни одного узбекского; признаков нет — узбекская;
- в свободном тексте узбекской записи контакты и известные имена
  прячутся;
- второй замок находит узбекский телефон, почту на .uz и ПИНФЛ в любом
  строковом поле ответа, кроме сайта и ИНН юрлица, и не путает их с
  датами, суммами и иностранными номерами.
"""

from __future__ import annotations

import pytest

from savdex.liana import border


@pytest.mark.parametrize(
    ("номер", "признак"),
    [
        ("+998 90 123-45-67", "uz"),
        ("998901234567", "uz"),
        ("90 123 45 67", "uz"),
        ("8 (90) 123-45-67", "uz"),
        ("00998 90 1234567", "uz"),
        ("+7 916 123-45-67", "foreign"),
        ("0086 138 0013 8000", "foreign"),
        # Два номера: хоть один узбекский — узбекский
        ("+7 916 123-45-67, +998 90 123 45 67", "uz"),
        ("", None),
        (None, None),
        ("нет", None),
    ],
)
def test_телефон(номер, признак):
    assert border.phone_sign(номер) == признак


def test_почта_сайт_инн_страна():
    assert border.email_sign("info@firma.uz") == "uz"
    assert border.email_sign("a@gmail.com, b@mail.UZ") == "uz"
    assert border.email_sign("info@firma.cn") is None
    assert border.website_sign("https://firma.uz/about") == "uz"
    assert border.website_sign("firma.com") is None
    assert border.tin_sign("301 234 567") == "uz"
    assert border.tin_sign("12345678901234") == "uz"
    assert border.tin_sign("91310000MA1FL0000X") is None
    assert border.country_sign("uz") == "uz"
    assert border.country_sign("CN") == "foreign"
    assert border.country_sign(None) is None


@pytest.mark.parametrize(
    ("поля", "иностранная"),
    [
        ({}, False),
        ({"phones": ["90 123 45 67"]}, False),
        ({"emails": ["a@gmail.com"]}, False),
        ({"phones": ["+7 916 123-45-67"]}, True),
        ({"countries": ["CN"]}, True),
        ({"countries": ["CN"], "tins": ["301234567"]}, False),
        ({"countries": ["CN"], "phones": ["+998 90 123 45 67"]}, False),
        ({"countries": ["CN"], "websites": ["firma.uz"]}, False),
        ({"countries": ["UZ"], "phones": ["+7 916 123-45-67"]}, False),
    ],
)
def test_чья_запись(поля, иностранная):
    assert border.signs(**поля).is_foreign is иностранная


def test_чистка_текста():
    текст = "Позвонить Алишеру Каримову: +998 90 123 45 67, alisher@firma.uz"
    чисто = border.scrub(текст, ["Алишер Каримов", None, "ab"])

    assert "Алишер" not in чисто and "Каримов" not in чисто
    assert "998" not in чисто and "@" not in чисто
    assert чисто.startswith("Позвонить [имя]у [имя]у")
    assert border.scrub(None, ["Алишер"]) is None


def test_словарь_имён():
    """Человек не привязан к записи, но известен CRM — его имя тоже прячется."""
    известные = border.name_words(["Нодира Юсупова", "ООО Менеджер", None, "Ли", "Ким"])

    assert {"нодира", "нодир", "юсупова", "юсупов", "ким"} <= известные
    assert not {"ооо", "менеджер", "ли", "ки"} & известные
    assert (
        border.scrub("Передать Нодире прайс, Юсуповой — счёт, Киму — звонок", known=известные)
        == "Передать [имя] прайс, [имя] — счёт, [имя] — звонок"
    )
    # Слово длиннее основы имени на четыре буквы и больше — уже не имя
    assert border.scrub("Нодирабегим, Кимёгар", known=известные) == "Нодирабегим, Кимёгар"


def test_замок_находит():
    assert border.leaks({"title": "Звонок +998 90 123 45 67"}) == {"телефон Узбекистана"}
    assert border.leaks({"note": ["тел. 90 123 45 67"]}) == {"телефон Узбекистана"}
    assert border.leaks({"a": {"b": "пишите на sales@firma.uz"}}) == {"почта .uz"}
    assert border.leaks({"text": "ПИНФЛ 31234567890123"}) == {"ПИНФЛ"}
    assert border.leaks({"tin": "31234567890123"}) == {"ПИНФЛ"}
    assert border.leaks({"link": "t.me/+998901234567"}) == {"телефон Узбекистана"}


def test_замок_не_путает():
    ответ = {
        "id": 150000000,
        "amount": 150000000,
        "created": "2026-12-12T10:00",
        "expected_close": "2026-12-31",
        "website": "https://firma.uz",
        "tin": "301234567",
        "phone": "+7 916 123-45-67",
        "email": "wang@firma.cn",
        "title": "Поставка 20 т цемента, [•••]",
        "foreign": True,
        "nothing": None,
    }

    assert border.leaks(ответ) == set()
