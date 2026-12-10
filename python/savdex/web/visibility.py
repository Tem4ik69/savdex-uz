"""
Одна проверка «компания жива и видима» для всех страниц площадки.

Раньше она была своей в каждом модуле и разъехалась: мини-сайт пускал
скрытую компанию (смотрел только «не заблокирована»), тендеры
заблокированной компании оставались с контактами. Теперь правило одно:

- компания видна посетителям, если она активна (status = 'active') и не
  удалена — не заблокирована, не скрыта, не на проверке;
- её объявления, задачи, отзывы и мини-сайт — только у видимой компании;
- закупка — пока виден её автор: не заблокирован, не удалён, а его
  компания (если есть) видима. Закупки администратора без компании и
  загруженные из Excel без автора видны как есть.

SQL — условия для where; Python — для строки, уже прочитанной из базы.
Себя компания видит всегда — это решает вызывающий (owner), не здесь.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

ACTIVE = "active"


def company_sql(alias: str = "c") -> str:
    """Условие where «компания alias видна»."""
    return f"({alias}.status = '{ACTIVE}' and {alias}.deleted_at is null)"


def live_company(table: str, column: str = "company_id") -> str:
    """Условие where «у строки table видимая компания» (exists, без join)."""
    return (
        f"exists (select 1 from companies co where co.id = {table}.{column} "
        f"and {company_sql('co')})"
    )


def author_visible(alias: str = "t") -> str:
    """Условие where для закупки alias: её автор и его компания видны."""
    return (
        "not exists (select 1 from users au left join companies ac on ac.id = au.company_id "
        f"where au.id = {alias}.author_id and (au.status = 'blocked' "
        "or au.deleted_at is not null or ac.deleted_at is not null "
        f"or (ac.id is not null and ac.status <> '{ACTIVE}')))"
    )


def listing_live_sql(alias: str = "l") -> str:
    """
    Условие where «срок объявления alias не вышел». Статус «Истёк» ставит
    задача расписания (раз в час); до неё истёкшее по сроку уже не
    показывается в каталоге и на своей странице. expires_at — UTC без пояса.
    """
    return f"({alias}.expires_at is null or {alias}.expires_at > (now() at time zone 'UTC'))"


def listing_live(row: dict[str, Any], now: datetime) -> bool:
    """Строка listings: срок не вышел (now — UTC без пояса)."""
    expires = row.get("expires_at")

    return expires is None or expires > now


def company_visible(company: dict[str, Any] | None) -> bool:
    """Строка companies: видна ли компания посетителям."""
    return (
        company is not None
        and company.get("status") == ACTIVE
        and company.get("deleted_at") is None
    )


def unlock_open_sql(alias: str = "") -> str:
    """
    Условие where «раскрытие контакта действует». Принятая жалоба
    (complaint_status = 'accepted') возвращает списанное и закрывает
    контакт: строка остаётся для истории, но контакты по ней не видны
    (решение Тимура, 10.12). Открыть снова — новым раскрытием.
    """
    column = f"{alias}.complaint_status" if alias else "complaint_status"

    return f"({column} is distinct from 'accepted')"


def unlock_open(unlock: dict[str, Any]) -> bool:
    """То же для строки contact_unlocks, уже прочитанной из базы."""
    return unlock.get("complaint_status") != "accepted"
