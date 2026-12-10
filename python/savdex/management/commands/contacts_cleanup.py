"""
Разовая чистка контактов в старых текстах (Н21) — savdex/data/contacts_cleanup.py.

  manage.py contacts_cleanup            посчитать, что изменится
  manage.py contacts_cleanup --ids      то же и номера записей — открыть и проверить
  manage.py contacts_cleanup --apply    записать

Самих текстов и контактов в выводе нет, и при ошибке базы — только таблица
и номер строки. На боевом — только после релиза с Н21 и свежей копии базы:
отмены нет.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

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


#: Напоминание в справке и в конце вывода
_AFTER = (
    "Фоновый перевод, начатый до записи, может вернуть старый текст: через несколько минут "
    "после --apply повторить подсчёт, при ненулевом — и запись."
)
_NOT_COVERED = (
    "Не охвачено: сообщения чата (messages.body), отзывы покупателей (reviews.body), закупки, "
    "заявки ИТ, резюме, страницы мини-сайтов, теги объявлений, адрес и юридическое название "
    "компании, подписи контактов, сохранённые переводы текстов (content_translations)."
)


class Command(BaseCommand):
    help = (
        "Н21: контакты в старых текстах — «[•••]», «Сайт» не с адресом сайта — скрыть. "
        f"Без --apply — только подсчёт. {_AFTER} {_NOT_COVERED}"
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--apply", action="store_true", help="Записать (иначе только счёт)")
        parser.add_argument("--ids", action="store_true", help="Показать номера записей")

    def handle(self, *args: Any, **options: Any) -> None:
        apply, ids = bool(options["apply"]), bool(options["ids"])

        try:
            reports = contacts_cleanup.run(apply=apply)
        except contacts_cleanup.CleanupError as error:
            raise CommandError(str(error)) from None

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

            if report.dropped:
                self.stdout.write(
                    "  без перевода на часть языков, пока его не сделает заново фоновый "
                    f"перевод (внесённый вручную не отличить) — {len(report.dropped)}"
                )

                if ids:
                    languages = (f"{i} ({', '.join(v)})" for i, v in report.dropped.items())
                    self.stdout.write(f"  {_WHOSE[key]}: {', '.join(languages)}")

            if report.slugs:
                self.stdout.write(
                    "  в адресе страницы похоже на телефон (адрес не меняется) — "
                    f"{len(report.slugs)}"
                )

                if ids:
                    self.stdout.write(f"  {_WHOSE[key]}: {_numbers(report.slugs)}")

        self.stdout.write(
            _AFTER if apply else "Это подсчёт, в базе ничего не изменено. Записать — --apply"
        )
        failed = [
            f"{contacts_cleanup.PARTS[key].table}: id {_numbers(report.failed)}"
            for key, report in reports.items()
            if report.failed
        ]

        if failed:
            raise CommandError("База не дала записать — " + "; ".join(failed))


def _numbers(ids: list[int]) -> str:
    return ", ".join(str(i) for i in dict.fromkeys(ids))
