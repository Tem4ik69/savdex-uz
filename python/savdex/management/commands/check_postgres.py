"""
Консольная часть проверки базы.

Здесь только соединение, рисование таблицы и код возврата: сама
проверка живёт в `savdex.checks`, чтобы её можно было прогнать
без запуска консоли.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandParser
from django.db import connections
from django.db.utils import OperationalError

from savdex.checks import Report, inspect, reason
from savdex.console import table

# То, чего из SQL не видно: человек должен различать «проверено»
# и «проверить нечем»
ON_SERVERS = (
    "база слушает только частный адрес своей машины, из интернета закрыта;",
    "резервные копии снимаются и восстанавливаются (docs/backups.md);",
    "у сайта и админки в /opt/savdex/env/db.env — адрес одной и той же базы.",
)


class Command(BaseCommand):
    help = "Проверить базу PostgreSQL: доступность, права, схему и данные"

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--database",
            default="default",
            help="Имя подключения из settings.DATABASES",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        name = str(options["database"])

        self.stdout.write(f"Проверка базы, подключение «{name}».")
        self.stdout.write("")

        report = Report()
        connection = connections[name]

        try:
            connection.ensure_connection()
        except OperationalError as error:
            report.problem("Соединение", "не установлено", reason(str(error)))
        else:
            report.ok("Адрес базы", "задан")
            report = inspect(connection)
            report.rows.insert(0, ("✓", "Адрес базы", "задан"))

        self._print(report)

        if report.blocked:
            self.stderr.write("База к работе не готова — сначала устраните отмеченное.")

            raise SystemExit(1)

        self.stdout.write("База доступна, права понятны, схема и данные читаются.")

    def _print(self, report: Report) -> None:
        for line in table(("", "Что", "Состояние"), report.rows):
            self.stdout.write(line)

        if report.advice:
            self.stdout.write("")

            for line in report.advice:
                self.stdout.write(f"  {line}")

        self.stdout.write("")
        self.stdout.write("Из SQL не видно, это проверьте на машинах (deploy/README.md):")

        for line in ON_SERVERS:
            self.stdout.write(f"  • {line}")

        self.stdout.write("")
