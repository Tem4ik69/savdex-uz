"""
Книга Excel не съедает память машины админки (Н35, savdex/data/xlsx_limits.py).

Заголовок листа с размером A1:XFD1048576, ячейка в столбце XFD или в
строке 1 048 576, части архива, раздутые после распаковки, — всё это
раньше разбиралось целиком: файл в 15 КБ занимал сотни мегабайт.
"""

from __future__ import annotations

import io
import re
import tracemalloc
import zipfile

import pytest
from openpyxl import Workbook

from savdex.data import xlsx_limits


def _книга(строк: int, *, размер: str | None = None, ячейки: tuple[str, ...] = ()) -> bytes:
    """Книга: столбец A на строк строк, по желанию — размер в заголовке и лишние ячейки."""
    wb = Workbook()
    ws = wb.active
    ws.append(["Название", "Заказчик", "Срок"])

    for r in range(строк):
        ws.append([f"Тендер {r}", "ООО Ромашка", "2026-12-31"])

    for адрес in ячейки:
        ws[адрес] = "x"

    buffer = io.BytesIO()
    wb.save(buffer)

    if размер is None:
        return buffer.getvalue()

    # Заголовок листа с чужим размером — как у файла, собранного не Excel
    source = zipfile.ZipFile(io.BytesIO(buffer.getvalue()))
    out = io.BytesIO()

    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for part in source.infolist():
            data = source.read(part.filename)

            if part.filename == "xl/worksheets/sheet1.xml":
                новое = f'<dimension ref="{размер}"/>'.encode()
                data = re.sub(rb'<dimension ref="[^"]+" ?/>', новое, data)

            target.writestr(part.filename, data)

    return out.getvalue()


def _пик_памяти(действие) -> int:
    tracemalloc.start()

    try:
        действие()

        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def test_размер_из_заголовка_не_раздувает_строки():
    """2 000 строк при «размере» A1:XFD1048576 — не 16 384 значения в каждой."""
    from savdex.tenders.importer import read_table

    content = _книга(2000, размер="A1:XFD1048576")
    таблица: list = []
    пик = _пик_памяти(lambda: таблица.extend(read_table("t.xlsx", content)))

    assert len(таблица) == 2000
    assert set(таблица[0]) == {"Название", "Заказчик", "Срок"}
    # Раньше — около 250 МБ
    assert пик < 40 * 1024 * 1024


def test_ячейка_в_последней_строке_листа_отказ():
    """Одна ячейка в строке 1 048 576 — не миллион пустых строк, а понятный отказ."""
    from savdex.tenders.importer import read_table, unreadable

    content = _книга(3, ячейки=("A1048576",))

    with pytest.raises(xlsx_limits.TooLargeError) as error:
        read_table("t.xlsx", content)

    assert "разбейте" in unreadable(error.value)


def test_ячейка_в_столбце_xfd_не_растягивает_строку():
    from savdex.tenders.importer import read_table

    таблица = read_table("t.xlsx", _книга(3, ячейки=("XFD2",)))

    assert len(таблица) == 3
    assert set(таблица[0]) == {"Название", "Заказчик", "Срок"}


def test_раздутая_после_распаковки_книга_отклоняется_до_разбора(monkeypatch):
    monkeypatch.setattr(xlsx_limits, "MAX_UNPACKED", 1024 * 1024)
    out = io.BytesIO()

    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        target.writestr("xl/worksheets/sheet1.xml", b"\0" * (2 * 1024 * 1024))

    # Сжатый файл маленький, распакованный — больше предела
    assert len(out.getvalue()) < 100 * 1024

    with pytest.raises(xlsx_limits.TooLargeError):
        xlsx_limits.check(out.getvalue())


def test_книга_объявлений_с_ячейкой_в_последней_строке():
    """Загрузка объявлений: тот же отказ, с понятной причиной, а не «не удалось прочитать»."""
    from savdex.data.workbook import UnreadableWorkbookError, import_workbook

    with pytest.raises(UnreadableWorkbookError) as error:
        import_workbook(_книга(3, ячейки=("A1048576",)), author_id=1)

    assert "разбейте" in str(error.value)


# ── Картинки ─────────────────────────────────────────────────────────


def _книга_с_картинками(картинки: dict[str, bytes], якоря: list[str]) -> bytes:
    """Книга, где на листе — картинки якоря (имена из картинки), по одной в строке."""
    drawing = "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"
    main = "http://schemas.openxmlformats.org/drawingml/2006/main"
    doc = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    rels = "http://schemas.openxmlformats.org/package/2006/relationships"
    anchors = "".join(
        f"<x:oneCellAnchor><x:from><x:col>3</x:col><x:row>{i}</x:row></x:from><x:pic><x:blipFill>"
        f'<a:blip r:embed="{name}"/></x:blipFill></x:pic></x:oneCellAnchor>'
        for i, name in enumerate(якоря, 1)
    )
    links = "".join(
        f'<Relationship Id="{name}" Type="{doc}/image" Target="../media/{name}"/>'
        for name in картинки
    )
    out = io.BytesIO(_книга(3))

    with zipfile.ZipFile(out, "a", zipfile.ZIP_DEFLATED) as target:
        target.writestr(
            "xl/worksheets/_rels/sheet1.xml.rels",
            f'<Relationships xmlns="{rels}"><Relationship Id="r1" Type="{doc}/drawing" '
            'Target="../drawings/drawing1.xml"/></Relationships>',
        )
        target.writestr(
            "xl/drawings/_rels/drawing1.xml.rels",
            f'<Relationships xmlns="{rels}">{links}</Relationships>',
        )
        target.writestr(
            "xl/drawings/drawing1.xml",
            f'<x:wsDr xmlns:x="{drawing}" xmlns:a="{main}" xmlns:r="{doc}">{anchors}</x:wsDr>',
        )

        for name, data in картинки.items():
            target.writestr(f"xl/media/{name}", data)

    return out.getvalue()


def test_картинка_больше_предела_отклоняется(monkeypatch):
    monkeypatch.setattr(xlsx_limits, "MAX_MEDIA_FILE", 1024)
    content = _книга_с_картинками({"a.png": b"0" * 2000}, ["a.png"])

    with pytest.raises(xlsx_limits.TooLargeError, match="картинка"):
        xlsx_limits.check(content)


def test_все_картинки_вместе_больше_предела(monkeypatch):
    monkeypatch.setattr(xlsx_limits, "MAX_MEDIA", 3000)
    картинки = {f"{i}.png": b"0" * 1000 for i in range(4)}

    with pytest.raises(xlsx_limits.TooLargeError, match="Картинки"):
        xlsx_limits.check(_книга_с_картинками(картинки, []))


def test_одна_картинка_во_многих_строках_один_файл(tmp_path):
    from savdex.data.workbook import extract_photos

    content = _книга_с_картинками({"a.png": b"A" * 500, "b.png": b"B"}, ["a.png"] * 50 + ["b.png"])
    photos = extract_photos(content, tmp_path)

    assert len(photos) == 51 and all(len(files) == 1 for files in photos.values())
    assert len(list(tmp_path.iterdir())) == 2
    assert photos[2][0].read_bytes() == b"A" * 500 and photos[52][0].read_bytes() == b"B"


def test_слишком_много_картинок_на_листе(monkeypatch):
    """Отказ с понятной причиной — до записи объявлений."""
    from savdex.data import workbook
    from savdex.data.workbook import UnreadableWorkbookError, import_workbook
    from savdex.tenders import importer

    # Справочники не нужны: до строк дело не доходит
    monkeypatch.setattr(importer, "_rows", lambda *_: [])
    monkeypatch.setattr(workbook, "_rows", lambda *_: [])
    monkeypatch.setattr(xlsx_limits, "MAX_PICTURES", 10)

    with pytest.raises(UnreadableWorkbookError, match="картинок"):
        import_workbook(_книга_с_картинками({"a.png": b"A"}, ["a.png"] * 11), author_id=1)


def test_большая_служебная_часть_не_разбирается(monkeypatch, tmp_path):
    from savdex.data.workbook import extract_photos

    content = _книга_с_картинками({"a.png": b"A"}, ["a.png"] * 100)
    monkeypatch.setattr(xlsx_limits, "MAX_XML_PART", 5000)

    with pytest.raises(xlsx_limits.TooLargeError):
        extract_photos(content, tmp_path)
