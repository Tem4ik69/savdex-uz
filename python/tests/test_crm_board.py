"""
Доски лидов и сделок и этапы воронки (savdex/crm/board.py, stages.py).

- доска вместо списка: колонки — этапы по порядку, закрытые — за неделю,
  старше — в архиве (список всех записей с отбором по итогу);
- продавец видит свои и ничьи лиды, модератор — все, но не двигает;
- перевод на этап спрашивает поля, выбранные для этапа: ответственный,
  комментарий (в заметку), следующий шаг (задача), причина отказа;
  строка журнала «изменено» с пометкой «Этап: «A» → «B»»;
- лид в «Стал сделкой» — только кнопкой «В сделку»;
- назначить ответственного может тот, кто видит раздел целиком;
- этапы правят суперадмин и администратор: добавить, переименовать,
  сдвинуть, удалить пустой несистемный — всё в журнале;
- дней на этапе дольше нормы — карточка красная.

Нужен PostgreSQL (SAVDEX_PARITY_PG_URL); общая часть — в pg_admin.py.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from .pg_admin import django, sql, журнал, нужна_база, свежая_база, сотрудник

pytestmark = нужна_база

LEADS = "/py/admin/crm/lead/"
DEALS = "/py/admin/crm/deal/"
STAGES = "/py/admin/crm/stage/"

#: Этапы, с которыми заводится воронка (миграция crm_stages)
ИСХОДНЫЕ = {
    ("leads", "new"): "Новый",
    ("leads", "working"): "В работе",
    ("leads", "qualified"): "Квалифицирован",
    ("leads", "converted"): "Стал сделкой",
    ("leads", "lost"): "Отказ",
    ("deals", "new"): "Новая",
    ("deals", "negotiation"): "Переговоры",
    ("deals", "proposal"): "Предложение отправлено",
    ("deals", "won"): "Выиграна",
    ("deals", "lost"): "Проиграна",
}


@pytest.fixture(scope="module")
def люди() -> dict[str, int]:
    свежая_база()
    люди = {
        role: сотрудник(role) for role in ("superadmin", "admin", "sales", "moderator", "support")
    }
    [(other,)] = sql(
        "insert into users (name, email, password, is_admin, admin_role, status, "
        "created_at, updated_at) values ('Другой продавец', 'sales2@savdex.uz', 'x', true, "
        "'sales', 'active', now(), now()) returning id"
    )
    люди["sales2"] = int(other)

    return люди


@pytest.fixture(autouse=True)
def чисто() -> None:
    sql("delete from crm_tasks")
    sql("delete from crm_deals")
    sql("delete from crm_leads")
    sql("delete from admin_actions")
    sql("delete from crm_stages where code like 's%%'")

    for (pipeline, code), name in ИСХОДНЫЕ.items():
        sql(
            "update crm_stages set name = %s where pipeline = %s and code = %s",
            [name, pipeline, code],
        )


def _лид(title: str, owner: int | None, status: str = "new", days: int = 0, **поля: Any) -> int:
    columns = ["title", "owner_id", "status", *поля]
    [(pk,)] = sql(
        f"insert into crm_leads ({', '.join(columns)}, created_at, updated_at, "
        f"stage_changed_at) values ({', '.join(['%s'] * len(columns))}, now(), now(), "
        # Столбец до секунды округляет, бывает и вверх: «10 дней назад» на
        # полсекунды позже — это 9 дней, если доска ответила быстро
        "date_trunc('second', now()) - make_interval(days => %s)) returning id",
        [title, owner, status, *поля.values(), days],
    )

    return int(pk)


def _сделка(title: str, owner: int, stage: str = "new", **поля: Any) -> int:
    columns = ["title", "owner_id", "stage", *поля]
    [(pk,)] = sql(
        f"insert into crm_deals ({', '.join(columns)}, created_at, updated_at, "
        f"stage_changed_at) values ({', '.join(['%s'] * len(columns))}, now(), now(), now()) "
        "returning id",
        [title, owner, stage, *поля.values()],
    )

    return int(pk)


def _перевести(uid: int, pk: int, stage: str, url: str = LEADS, **поля: Any) -> dict[str, Any]:
    _, ответ, доска = django(
        uid,
        ("post", f"{url}{pk}/move/", {"stage": stage, "next": url, **поля}),
        ("get", url, None),
    )
    ответ["доска"] = доска["body"]

    return ответ


def _этап_лида(pk: int) -> str:
    [(status,)] = sql("select status from crm_leads where id = %s", [pk])

    return str(status)


# ── Доска ───────────────────────────────────────────────────────────


def test_доска_вместо_списка(люди):
    _лид("Цемент М400", люди["sales"])
    _лид("Кирпич", None, "working")
    _лид("Свежий отказ", None, "lost", days=2, lost_reason="Дорого")
    _лид("Старый отказ", None, "lost", days=30, lost_reason="Дорого")

    _, доска, архив = django(
        люди["superadmin"], ("get", LEADS, None), ("get", LEADS + "archive/", None)
    )
    body = доска["body"]

    assert доска["status"] == 200
    колонки = ["Новый", "В работе", "Квалифицирован", "Стал сделкой", "Отказ"]
    места = [body.index(f"<h2>{name}</h2>") for name in колонки]
    assert места == sorted(места), "колонки — в порядке этапов"
    assert "Цемент М400" in body and "Кирпич" in body and "Свежий отказ" in body
    assert "Старый отказ" not in body, "закрытое старше недели — только в архиве"
    assert "ещё 1 —" in body
    assert "Старый отказ" in архив["body"] and "Архив лидов" in архив["body"]


def test_продавец_свои_и_ничьи_модератор_все_и_не_двигает(люди):
    _лид("Мой лид", люди["sales"])
    _лид("Ничей лид", None)
    _лид("Чужой лид", люди["sales2"])

    _, продавец = django(люди["sales"], ("get", LEADS, None))
    _, модератор = django(люди["moderator"], ("get", LEADS, None))
    _, поддержка = django(люди["support"], ("get", LEADS, None))

    assert "Мой лид" in продавец["body"] and "Ничей лид" in продавец["body"]
    assert "Чужой лид" not in продавец["body"]
    assert "data-movable" in продавец["body"]

    for title in ("Мой лид", "Ничей лид", "Чужой лид"):
        assert title in модератор["body"]
    assert "data-movable" not in модератор["body"]
    assert "data-droppable" not in модератор["body"]
    assert 'id="sx-move"' not in модератор["body"]

    assert поддержка["status"] == 403


def _стройбаза() -> int:
    sql("delete from companies where slug = 'stroybaza'")
    [(company,)] = sql(
        "insert into companies (name, slug, status, created_at, updated_at) "
        "values ('Стройбаза', 'stroybaza', 'active', now(), now()) returning id"
    )

    return int(company)


def test_модератор_видит_лида_без_контактов(люди):
    pk = _лид(
        "Цемент М400",
        люди["sales"],
        source="call",
        company_id=_стройбаза(),
        contact_name="Иван Петров",
        contact_phone="+998901112233",
        contact_email="ivan@stroybaza.uz",
        note="Ждёт скидку от объёма",
    )

    _, доска, архив, лид, поиск = django(
        люди["moderator"],
        ("get", LEADS, None),
        ("get", LEADS + "archive/", None),
        ("get", f"{LEADS}{pk}/change/", None),
        ("get", LEADS + "?q=901112233", None),
    )

    for ответ in (доска, архив, лид):
        assert ответ["status"] == 200
        assert "Цемент М400" in ответ["body"] and "Стройбаза" in ответ["body"]
        assert "Иван Петров" in ответ["body"]
        assert "901112233" not in ответ["body"] and "ivan@stroybaza.uz" not in ответ["body"]
        assert "Ждёт скидку" not in ответ["body"]
    assert "Звонок" in архив["body"] and "Звонок" in лид["body"], "откуда лид — видно"
    assert "Цемент М400" not in поиск["body"], "по телефону не ищет: выдал бы, чей номер"

    _, доска, лид, поиск = django(
        люди["admin"],
        ("get", LEADS, None),
        ("get", f"{LEADS}{pk}/change/", None),
        ("get", LEADS + "?q=901112233", None),
    )

    assert "901112233" in доска["body"]
    assert "ivan@stroybaza.uz" in лид["body"] and "Ждёт скидку" in лид["body"]
    assert "Цемент М400" in поиск["body"]


def test_модератор_видит_сделку_без_суммы(люди):
    pk = _сделка(
        "Поставка арматуры",
        люди["sales"],
        company_id=_стройбаза(),
        amount=46386000,
        note="Скидка по договору",
    )

    _, доска, архив, сделка = django(
        люди["moderator"],
        ("get", DEALS, None),
        ("get", DEALS + "archive/", None),
        ("get", f"{DEALS}{pk}/change/", None),
    )

    for ответ in (доска, архив, сделка):
        assert ответ["status"] == 200
        assert "Поставка арматуры" in ответ["body"] and "Стройбаза" in ответ["body"]
        assert "46 386 000" not in ответ["body"] and "46386000" not in ответ["body"]
        assert "Скидка по договору" not in ответ["body"]
    assert "Итого" not in архив["body"]

    _, доска, архив = django(люди["admin"], ("get", DEALS, None), ("get", DEALS + "archive/", None))

    assert "46 386 000" in доска["body"]
    assert "Итого" in архив["body"] and "46 386 000" in архив["body"]


def test_отбор_архива_только_по_видимым_полям(люди):
    """Архив: модератор по скрытым полям не отбирает; администратор — как раньше."""
    компания = _стройбаза()
    _лид(
        "Цемент М400",
        люди["sales"],
        company_id=компания,
        contact_phone="+998901112233",
        contact_email="ivan@stroybaza.uz",
        note="Ждёт скидку от объёма",
        lost_reason="Дорого",
    )
    _сделка("Поставка арматуры", люди["sales"], company_id=компания, amount=46386000)

    лиды = [
        "contact_phone__contains=901112233",
        "contact_phone__startswith=%2B99890",
        "contact_email__startswith=ivan",
        "note__icontains=%D1%81%D0%BA%D0%B8%D0%B4%D0%BA%D1%83",
        "lost_reason__exact=%D0%94%D0%BE%D1%80%D0%BE%D0%B3%D0%BE",
    ]
    сделки = ["amount__gte=46386000", "amount__lte=46386000", "amount=46386000"]

    ответы = django(
        люди["moderator"],
        *[("get", f"{LEADS}archive/?{q}", None) for q in лиды],
        *[("get", f"{DEALS}archive/?{q}", None) for q in сделки],
    )[1:]

    for q, ответ in zip(лиды + сделки, ответы, strict=True):
        assert "Цемент М400" not in ответ["body"], q
        assert "Поставка арматуры" not in ответ["body"], q

    _, лид, мимо, сделка = django(
        люди["admin"],
        ("get", f"{LEADS}archive/?contact_phone__contains=901112233", None),
        ("get", f"{LEADS}archive/?contact_phone__contains=900000000", None),
        ("get", f"{DEALS}archive/?amount__gte=46386000", None),
    )

    assert лид["status"] == 200 and "Цемент М400" in лид["body"]
    assert мимо["status"] == 200 and "Цемент М400" not in мимо["body"]
    assert сделка["status"] == 200 and "Поставка арматуры" in сделка["body"]


def test_архив_без_подробностей_поиск_порядок_и_связи(люди, monkeypatch):
    """
    Роль без подробностей: скрытых полей нет ни в поиске, ни в порядке, ни в
    отборе через связанные записи.
    """
    from savdex.adminsite import site
    from savdex.crm.models import Deal, Lead

    for модель in (Lead, Deal):
        раздел = site._registry[модель]
        monkeypatch.setattr(раздел, "sees_details", lambda request: False)
        порядок = {
            getattr(getattr(раздел, столбец, None), "admin_order_field", столбец)
            for столбец in раздел.get_list_display(None)
        }
        assert not set(раздел.detail_fields) & порядок
        assert not set(раздел.detail_fields) & {f.lstrip("^=@") for f in раздел.search_fields}
        assert not set(раздел.detail_fields) & {f.lstrip("-") for f in раздел.ordering}

    компания = _стройбаза()
    [(контакт,)] = sql(
        "insert into crm_contacts (company_id, name, phone, created_at, updated_at) "
        "values (%s, 'Скрытый Контакт', '+998907770011', now(), now()) returning id",
        [компания],
    )
    _лид("Связанный лид", люди["sales"], contact_id=контакт, contact_phone="+998907770022")

    ответы = django(
        люди["moderator"],
        ("get", f"{LEADS}archive/?contact__phone__contains=7770011", None),
        ("get", f"{LEADS}archive/?q=7770022", None),
    )[1:]

    for ответ in ответы:
        assert "Связанный лид" not in ответ["body"]


def test_окно_спрашивает_поля_этапа(люди):
    _лид("Лид", люди["sales"])

    _, доска = django(люди["sales"], ("get", LEADS, None))
    body = доска["body"]

    # «В работе» по умолчанию спрашивает ответственного (обязательно)
    # и комментарий; «Стал сделкой» в окне нет — только кнопкой
    окно = body[
        body.index('id="sx-fields-working"') : body.index(
            "</template>", body.index('id="sx-fields-working"')
        )
    ]
    assert 'name="owner"' in окно and "required" in окно
    assert 'name="comment"' in окно
    assert 'id="sx-fields-converted"' not in body
    assert '<option value="converted">' not in body


# ── Перевод ─────────────────────────────────────────────────────────


def test_продавец_не_отдаёт_лид_коллеге_окном_этапа(люди):
    """Окно этапа предлагает продавцу только его самого: коллеге — нельзя (Ж9)."""
    pk = _лид("Арматура 12 мм", люди["sales"])

    ответ = _перевести(люди["sales"], pk, "working", owner=str(люди["sales2"]))

    assert ответ["status"] == 302 and "не переведена" in ответ["доска"]
    assert sql("select status, owner_id from crm_leads where id = %s", [pk]) == [
        ("new", люди["sales"])
    ]

    # Администратор, который видит раздел целиком, — может
    _перевести(люди["admin"], pk, "working", owner=str(люди["sales2"]))
    assert sql("select owner_id from crm_leads where id = %s", [pk]) == [(люди["sales2"],)]


def test_перевод_с_ответственным_и_комментарием(люди):
    pk = _лид("Арматура 12 мм", None, days=5)

    без_ответственного = _перевести(люди["sales"], pk, "working")
    assert _этап_лида(pk) == "new"
    assert "не переведена" in без_ответственного["доска"]

    ответ = _перевести(
        люди["sales"], pk, "working", owner=str(люди["sales"]), comment="Ждёт КП до пятницы"
    )

    assert ответ["status"] == 302
    [(status, owner, note, fresh)] = sql(
        "select status, owner_id, note, stage_changed_at > now() - interval '1 minute' "
        "from crm_leads where id = %s",
        [pk],
    )
    assert (status, owner, fresh) == ("working", люди["sales"], True)
    assert note.endswith("Сотрудник sales: Ждёт КП до пятницы")
    строка = журнал("updated")
    assert строка["section"] == "leads" and строка["subject_label"] == "Арматура 12 мм"
    [(note_,)] = sql("select note from admin_actions where action = 'updated'")
    assert note_ == "Этап: «Новый» → «В работе»"
    assert "stage_changed_at" not in json.dumps(строка["changes"])


def test_следующий_шаг_становится_задачей(люди):
    pk = _лид("Плитка", люди["sales"], "working")

    _перевести(
        люди["sales"],
        pk,
        "qualified",
        task_title="Отправить КП",
        task_due="2026-12-01T10:00",
    )

    assert _этап_лида(pk) == "qualified"
    [(title, assignee, subject_type, subject_id)] = sql(
        "select title, assignee_id, subject_type, subject_id from crm_tasks"
    )
    assert (title, assignee, subject_id) == ("Отправить КП", люди["sales"], pk)
    assert subject_type == "App\\Models\\Crm\\Lead"
    assert журнал("created")["section"] == "tasks"


def test_отказ_только_с_причиной_и_назад_можно(люди):
    pk = _лид("Песок", люди["sales"], "working")

    _перевести(люди["sales"], pk, "lost")
    assert _этап_лида(pk) == "working"

    _перевести(люди["sales"], pk, "lost", lost_reason="Купили у конкурента")
    assert sql("select status, lost_reason from crm_leads where id = %s", [pk]) == [
        ("lost", "Купили у конкурента")
    ]

    # Назад из отказа — тоже перевод
    _перевести(люди["sales"], pk, "new")
    assert _этап_лида(pk) == "new"


def test_в_стал_сделкой_только_кнопкой(люди):
    pk = _лид("Лид", люди["sales"], "working")

    ответ = _перевести(люди["sales"], pk, "converted")

    assert _этап_лида(pk) == "working"
    assert "кнопкой «В сделку»" in ответ["доска"]

    _, кнопка = django(люди["sales"], ("post", f"{LEADS}{pk}/convert/", {}))
    assert кнопка["status"] == 302
    assert _этап_лида(pk) == "converted"
    assert sql("select count(*) from crm_deals where lead_id = %s", [pk]) == [(1,)]


def test_двойной_щелчок_в_сделку_одна_сделка(люди):
    """
    Н36: два «В сделку» разом (двойной щелчок, две вкладки). Раньше оба
    запроса видели лид открытым и делали две сделки. Здесь первый запрос
    — поток теста: держит лид под замком и переводит его в «Стал
    сделкой»; второй (сайт) ждёт и сделку уже не создаёт.
    """
    import threading
    import time

    import psycopg

    from .pg_admin import АДРЕС

    pk = _лид("Лид", люди["sales"], "working")
    взял = threading.Event()

    def первый() -> None:
        with psycopg.connect(АДРЕС) as соединение:
            соединение.execute("select 1 from crm_leads where id = %s for update", [pk])
            взял.set()
            time.sleep(1.5)
            соединение.execute("update crm_leads set status = 'converted' where id = %s", [pk])
            соединение.commit()

    поток = threading.Thread(target=первый)
    поток.start()
    взял.wait(5)
    _, кнопка = django(люди["sales"], ("post", f"{LEADS}{pk}/convert/", {}))
    поток.join()

    assert кнопка["status"] == 302
    assert sql("select count(*) from crm_deals where lead_id = %s", [pk]) == [(0,)]


def test_чужое_и_без_права_не_двигается(люди):
    чужой = _лид("Чужой", люди["sales2"])
    ничей = _лид("Ничей", None)

    продавец = _перевести(люди["sales"], чужой, "working", owner=str(люди["sales"]))
    модератор = _перевести(люди["moderator"], ничей, "working", owner=str(люди["sales"]))
    _, get = django(люди["admin"], ("get", f"{LEADS}{ничей}/move/", None))

    assert продавец["status"] == 403 and модератор["status"] == 403
    assert get["status"] == 403
    assert _этап_лида(чужой) == "new" and _этап_лида(ничей) == "new"


def test_взять_себе_с_доски_возвращает_на_доску(люди):
    pk = _лид("Ничей", None)

    _, ответ = django(
        люди["sales"], ("post", f"{LEADS}{pk}/claim/", {"next": LEADS + "?owner=none"})
    )

    assert ответ["status"] == 302 and ответ["location"] == LEADS + "?owner=none"
    assert sql("select owner_id, status from crm_leads where id = %s", [pk]) == [
        (люди["sales"], "working")
    ]


def test_назначить_ответственного(люди):
    pk = _лид("Ничей", None)

    _, админ = django(
        люди["admin"], ("post", f"{LEADS}{pk}/assign/", {"owner": str(люди["sales2"])})
    )
    _, продавец = django(люди["sales"], ("post", f"{LEADS}{pk}/assign/", {"owner": ""}))
    _, модератор_в_список = django(
        люди["admin"], ("post", f"{LEADS}{pk}/assign/", {"owner": str(люди["moderator"])})
    )

    assert админ["status"] == 302
    assert продавец["status"] == 403, "продавец видит только своё — распределяет администратор"
    assert sql("select owner_id from crm_leads where id = %s", [pk]) == [(люди["sales2"],)]
    assert модератор_в_список["status"] == 302, "ошибка — сообщением, не 500"
    assert sql("select owner_id from crm_leads where id = %s", [pk]) == [(люди["sales2"],)]
    assert журнал("updated")["section"] == "leads"

    # Снять — лид снова ничей
    django(люди["admin"], ("post", f"{LEADS}{pk}/assign/", {"owner": ""}))
    assert sql("select owner_id from crm_leads where id = %s", [pk]) == [(None,)]


def test_сделка_выиграна_и_обратно(люди):
    pk = _сделка("Бетон М300", люди["sales"], "proposal", amount=1000)

    без_суммы = _перевести(люди["sales"], pk, "won", url=DEALS, amount="")
    assert sql("select stage from crm_deals where id = %s", [pk]) == [("proposal",)]
    assert "не переведена" in без_суммы["доска"]

    _перевести(люди["sales"], pk, "won", url=DEALS, amount="120000000", currency="UZS")
    assert sql(
        "select stage, amount, closed_at is not null from crm_deals where id = %s", [pk]
    ) == [("won", 120000000, True)]

    _перевести(люди["sales"], pk, "negotiation", url=DEALS)
    assert sql("select stage, closed_at from crm_deals where id = %s", [pk]) == [
        ("negotiation", None)
    ]


def test_долго_на_этапе_красная(люди):
    _лид("Залежался", люди["sales"], "working", days=10)
    _лид("Свежий", люди["sales"], "working", days=1)

    _, доска = django(люди["sales"], ("get", LEADS, None))
    body = доска["body"]

    залежался = body[: body.index("Залежался")].rsplit("<article", 1)[1]
    свежий = body[: body.index("Свежий")].rsplit("<article", 1)[1]
    assert "is-late" in залежался and "10 дней" in body
    assert "is-late" not in свежий


# ── Этапы воронки ───────────────────────────────────────────────────


def _форма_этапа(**поля: str) -> dict[str, str]:
    return {"name": "Встреча назначена", "limit_days": "3", **поля}


def test_этапы_правят_только_администраторы(люди):
    _, админ = django(люди["admin"], ("get", STAGES, None))
    _, продавец = django(люди["sales"], ("get", STAGES, None))
    _, модератор = django(люди["moderator"], ("get", STAGES, None))
    _, доска = django(люди["sales"], ("get", LEADS, None))

    assert админ["status"] == 200 and "Предложение отправлено" in админ["body"]
    assert продавец["status"] == 403 and модератор["status"] == 403
    assert "Этапы воронки</a>" not in доска["body"]


def test_новый_этап_в_журнале_и_на_доске(люди):
    _, ответ = django(
        люди["admin"],
        (
            "post",
            STAGES + "add/?pipeline=leads",
            {**_форма_этапа(f_owner="required", f_task="optional"), "pipeline": "leads"},
        ),
    )

    assert ответ["status"] == 302, ответ["body"][:2000]
    [(code, kind, position, fields)] = sql(
        "select code, kind, position, fields from crm_stages where name = 'Встреча назначена'"
    )
    assert code.startswith("s") and kind == "open" and position == 4
    assert fields == {"owner": "required", "task": "optional"}
    строка = журнал("created")
    assert строка["section"] == "pipelines" and строка["subject_label"] == "Встреча назначена"

    _, доска = django(люди["sales"], ("get", LEADS, None))
    body = доска["body"]
    assert body.index("<h2>Квалифицирован</h2>") < body.index("<h2>Встреча назначена</h2>")
    assert body.index("<h2>Встреча назначена</h2>") < body.index("<h2>Стал сделкой</h2>")


def test_переименовать_и_сдвинуть(люди):
    [(pk,)] = sql("select id from crm_stages where pipeline = 'deals' and code = 'won'")
    [(proposal,)] = sql("select id from crm_stages where pipeline = 'deals' and code = 'proposal'")

    django(
        люди["superadmin"],
        (
            "post",
            f"{STAGES}{pk}/change/",
            {"name": "Оплачена", "limit_days": "", "f_amount": "required"},
        ),
        ("post", f"{STAGES}{proposal}/up/", {}),
    )

    assert sql("select name from crm_stages where id = %s", [pk]) == [("Оплачена",)]
    assert sql(
        "select code from crm_stages where pipeline = 'deals' and kind = 'open' order by position"
    ) == [("new",), ("proposal",), ("negotiation",)]
    строки = sql("select action, subject_label, changes::text from admin_actions order by id")
    assert строки[0][:2] == ("updated", "Оплачена")
    assert {label for _, label, _ in строки[1:]} == {"Предложение отправлено", "Переговоры"}


def test_удалить_только_пустой_несистемный(люди):
    django(
        люди["admin"],
        ("post", STAGES + "add/?pipeline=leads", {**_форма_этапа(), "pipeline": "leads"}),
    )
    [(pk, code)] = sql("select id, code from crm_stages where code like 's%%'")
    лид = _лид("На этапе", люди["sales"], code)
    [(system,)] = sql("select id from crm_stages where pipeline = 'leads' and code = 'new'")

    _, занятый, системный = django(
        люди["admin"],
        ("post", f"{STAGES}{pk}/delete/", {"post": "yes"}),
        ("post", f"{STAGES}{system}/delete/", {"post": "yes"}),
    )
    assert занятый["status"] == 403 and системный["status"] == 403

    _, перенос, удалить = django(
        люди["admin"],
        ("post", f"{STAGES}{pk}/move-all/", {"target": "working"}),
        ("post", f"{STAGES}{pk}/delete/", {"post": "yes"}),
    )

    assert перенос["status"] == 302 and удалить["status"] == 302
    assert _этап_лида(лид) == "working"
    assert sql("select count(*) from crm_stages where id = %s", [pk]) == [(0,)]
    assert журнал("deleted")["section"] == "pipelines"
    [(note,)] = sql("select note from admin_actions where section = 'leads'")
    assert note == "Этап: «Встреча назначена» → «В работе»"
