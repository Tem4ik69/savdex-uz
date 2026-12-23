"""
Сбросить второй фактор сотрудника (потерян телефон, новое приложение):

  manage.py reset_2fa <id пользователя> --admin <id мегаадмина>

При следующем входе сотрудник подключает приложение заново (QR-код на
странице кода). Прежние входы в админку закрываются сразу: кука и отметка
в сессии привязаны ко времени подключения (savdex/twofactor.py). Сбрасывает
только мегаадмин; запись — в журнале действий (two_factor_reset).

Запускать на машине админки, владелец — www-data, как прочие команды.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandParser
from django.db import connection

from savdex import audit, bridge, twofactor


class Command(BaseCommand):
    help = "Сбросить второй фактор (TOTP) сотрудника — подключать заново при входе"

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("user_id", type=int, help="id сотрудника (users.id)")
        parser.add_argument("--admin", type=int, required=True, help="id мегаадмина")

    def handle(self, *args: Any, **options: Any) -> None:
        actor = bridge.load_admin(connection, options["admin"])

        if actor is None or not actor.is_megaadmin:
            self.stderr.write("Сбрасывать второй фактор может только мегаадмин.")

            raise SystemExit(2)

        if not twofactor.reset(options["user_id"]):
            self.stderr.write("Нет такого пользователя.")

            raise SystemExit(1)

        audit.record(
            connection,
            action="two_factor_reset",
            section="users",
            actor=actor,
            subject_type="App\\Models\\User",
            subject_id=options["user_id"],
            note="Второй фактор сброшен: подключить заново при входе",
        )
        self.stdout.write(f"Пользователь {options['user_id']}: второй фактор сброшен.")
