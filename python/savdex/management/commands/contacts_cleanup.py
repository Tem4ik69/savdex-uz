"""
Разовая чистка контактов в старых текстах (Н21) — savdex/data/contacts_cleanup.py.

  manage.py contacts_cleanup            посчитать, что изменится
  manage.py contacts_cleanup --ids      то же и номера записей — открыть и проверить
  manage.py contacts_cleanup --apply    записать

Самих текстов и контактов в выводе нет. На боевом — только после релиза с
Н21 и свежей копии базы.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandParser

from savdex.data import contacts_cleanup

_NAMES = {
    "listings": "объявлений (текст и переводы)",
    "attributes": "значений полей раздела и деталей товара",
    "companies": "компаний (название, описание, своя категория)",
    "replies": "ответов на отзывы",
    "websites": "контактов «Сайт» не с адресом сайта — скрыть",
}

#: Чьи номера печатает --ids
_WHOSE = {
    "listings": "объявления",
    "attributes": "объявления",
    "companies": "компании",
    "replies": "отзывы",
    "websites": "компании",
}


class Command(BaseCommand):
    help = "Н21: контакты в старых текстах — «[•••]», «Сайт» не с адресом сайта — скрыть"

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--apply", action="store_true", help="Записать (иначе только счёт)")
        parser.add_argument("--ids", action="store_true", help="Показать номера записей")

    def handle(self, *args: Any, **options: Any) -> None:
        apply, ids = bool(options["apply"]), bool(options["ids"])
        reports = contacts_cleanup.run(apply=apply)
        prefix = "Изменено" if apply else "Изменится"

        for key, report in reports.items():
            self.stdout.write(f"{prefix}: {_NAMES[key]} — {len(report.changed)}")

            for column, count in sorted(report.fields.items()):
                self.stdout.write(f"  {column} — {count}")

            if ids and report.changed:
                self.stdout.write(f"  {_WHOSE[key]}: {_numbers(report.changed)}")

            if report.doubtful:
                self.stdout.write(
                    f"  оставлено как есть, посмотреть вручную — {len(report.doubtful)}"
                )

                if ids:
                    self.stdout.write(f"  {_WHOSE[key]}: {_numbers(report.doubtful)}")

        if not apply:
            self.stdout.write("Это подсчёт, в базе ничего не изменено. Записать — --apply")


def _numbers(ids: list[int]) -> str:
    return ", ".join(str(i) for i in dict.fromkeys(ids))
