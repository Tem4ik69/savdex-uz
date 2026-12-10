"""
Кошелёк компании заводится один раз и под гонкой: два запроса разом (раскрытие
контакта и продвижение в соседних вкладках) оба видели «кошелька нет», и
второй падал на wallets_company_id_unique — ошибка 500 (проверка безопасности
10.12, savdex/web/wallet.py).
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from . import factories
from .pg_admin import АДРЕС, sql, нужна_база, свежая_база
from .test_market_orders import _python

pytestmark = нужна_база


@pytest.fixture(scope="module", autouse=True)
def база():
    свежая_база()


def _ждёт_замка() -> None:
    срок = time.monotonic() + 120

    while time.monotonic() < срок:
        [(n,)] = sql(
            "select count(*) from pg_stat_activity "
            "where datname = current_database() and wait_event_type = 'Lock'"
        )

        if n >= 1:
            return

        time.sleep(0.2)

    pytest.fail("второй запрос так и не встал в очередь к кошельку")


def test_кошелёк_заводится_один_раз_под_гонкой():
    import psycopg

    company = factories.компания()
    код = f"from savdex.web import wallet\nprint('ok', wallet.ensure({company})['company_id'])\n"

    # Первый запрос уже вставил кошелёк, но ещё не закончил транзакцию:
    # второй видит «кошелька нет» и вставляет свой — ждёт первого
    первый = psycopg.connect(АДРЕС)

    try:
        первый.execute(
            "insert into wallets (company_id, period_resets_at, created_at, updated_at) "
            "values (%s, now() + interval '30 days', now(), now())",
            [company],
        )

        with ThreadPoolExecutor(1) as pool:
            второй = pool.submit(_python, код)
            _ждёт_замка()
            первый.commit()

            assert второй.result() == f"ok {company}"
    finally:
        первый.close()

    assert sql("select count(*) from wallets where company_id = %s", [company]) == [(1,)]
