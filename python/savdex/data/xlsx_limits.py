"""
Пределы книги Excel до и во время разбора (Н35).

xlsx — zip: файл в 10 МБ распаковывается в сотни мегабайт XML, а openpyxl
в режиме read_only всё равно держит общие строки (sharedStrings.xml)
целиком. Ширину строк он берёт из заголовка листа или из самой дальней
ячейки: одна ячейка в столбце XFD растягивает строку до 16 384 значений,
а одна ячейка в строке 1 048 576 — до миллиона пустых строк перед ней.
Файл в 15 КБ так занимал 250 МБ памяти.

Поэтому:
- check — до разбора: число частей и их размер после распаковки (zipfile
  не распакует больше объявленного размера, так что объявленному можно
  верить);
- картинки (xl/media) — своим пределом: каждая и все вместе; сколько их
  на листе — MAX_PICTURES, при раскладке по строкам (workbook.py);
- MAX_COLS и MAX_ROWS — при чтении: шире и длиннее не читаем.
"""

from __future__ import annotations

import io
import zipfile

#: Частей в архиве — у настоящей книги их десятки
MAX_PARTS = 1000

#: Всё, кроме картинок, после распаковки
MAX_UNPACKED = 100 * 1024 * 1024

#: Одна картинка и все картинки книги после распаковки. Фотографии уже
#: сжаты, в книге до 50 МБ (data/admin.py) им хватает с запасом
MAX_MEDIA_FILE = 30 * 1024 * 1024
MAX_MEDIA = 200 * 1024 * 1024

#: Картинок на листе, считая одну и ту же в разных строках
MAX_PICTURES = 2000

#: Служебная часть книги, которую разбираем сами: список листов, связи, рисунки
MAX_XML_PART = 10 * 1024 * 1024

#: Общие строки openpyxl держит в памяти целиком
MAX_SHARED_STRINGS = 30 * 1024 * 1024

#: Столбцов на листе — в шаблонах площадки их меньше сорока
MAX_COLS = 200

#: Строк на листе вместе с пустыми
MAX_ROWS = 10_000


class TooLargeError(ValueError):
    """Книга больше пределов — сообщение для человека."""


def check(content: bytes) -> None:
    """Книга не больше пределов после распаковки; не zip — решит openpyxl."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile:
        return

    with archive:
        parts = archive.infolist()

        if len(parts) > MAX_PARTS:
            raise TooLargeError("В книге слишком много частей — сохраните её заново в Excel.")

        media = [p.file_size for p in parts if p.filename.startswith("xl/media/")]

        if max(media, default=0) > MAX_MEDIA_FILE:
            raise TooLargeError("В книге есть картинка больше 30 МБ — уменьшите её.")

        if sum(media) > MAX_MEDIA:
            raise TooLargeError(
                "Картинки в книге занимают больше 200 МБ — разбейте её на несколько файлов."
            )

        unpacked = sum(p.file_size for p in parts) - sum(media)

        if unpacked > MAX_UNPACKED:
            raise TooLargeError(
                "Книга после распаковки больше 100 МБ — разбейте её на несколько файлов."
            )

        shared = sum(p.file_size for p in parts if p.filename.endswith("sharedStrings.xml"))

        if shared > MAX_SHARED_STRINGS:
            raise TooLargeError("В книге слишком много текста — разбейте её на несколько файлов.")


def read_part(archive: zipfile.ZipFile, part: str, limit: int) -> bytes:
    """Часть архива не длиннее предела: длиннее — TooLargeError, в память не попадает."""
    with archive.open(part) as source:
        content = source.read(limit + 1)

    if len(content) > limit:
        raise TooLargeError("В книге слишком большая часть — сохраните её заново в Excel.")

    return content


def too_many_pictures() -> TooLargeError:
    return TooLargeError(
        f"На листе больше {MAX_PICTURES:,} картинок".replace(",", " ")
        + " — разбейте книгу на несколько файлов."
    )


def too_many_rows() -> TooLargeError:
    return TooLargeError(
        f"На листе больше {MAX_ROWS:,} строк".replace(",", " ")
        + " — разбейте книгу на несколько файлов."
    )
