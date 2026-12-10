"""
Скачивание файлов с приватного диска — как Storage::disk('local')
->download() и ->response() у Laravel (этап 5, шаг 44).

Файлы компании (/files/<номер>) и файлы IT-задачи
(/it-services/files/<номер>): доступ проверяется, как в
CompanyFileController::download и ItTaskController::file; тип — как у
Flysystem (finfo по содержимому, а для неопределённого — по
расширению), имя — человеческое, с ASCII-запасом через Str::ascii
(таблица снята с PHP, str_ascii.json) и filename* в UTF-8.

Сверка с настоящим Laravel — tests/test_web_downloads.py.
"""

from __future__ import annotations

import json
import os
import re
from functools import cache
from pathlib import Path
from typing import cast
from urllib.parse import quote

from django.http import FileResponse, HttpRequest, HttpResponse

from savdex.laravel_storage import private_root
from savdex.web import filetype, visibility
from savdex.web.cabinet import _rows
from savdex.web.shared import Context
from savdex.web.throttle import throttled
from savdex.web.views import not_found

#: FinfoMimeTypeDetector: неопределённые ответы finfo — тип по расширению
_INCONCLUSIVE = (
    "application/x-empty",
    "text/plain",
    "text/x-asm",
    "application/octet-stream",
    "inode/x-empty",
)

#: GeneratedExtensionToMimeTypeMap — для расширений, что кладёт площадка
_BY_EXTENSION = {
    "txt": "text/plain",
    "pdf": "application/pdf",
    "doc": "application/msword",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xls": "application/vnd.ms-excel",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "ppt": "application/vnd.ms-powerpoint",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "ppz": "application/vnd.ms-powerpoint",
    "zip": "application/zip",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
}

#: Управляющие знаки и знаки направления письма: в заголовке они — ошибка 500
#: или имя, которое на экране не то, что на деле
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u200e\u200f\u2028-\u202e\u2066-\u2069]+")

_TOKEN = re.compile(r"^[a-z0-9!#$%&'*.^_`|~-]+$", re.IGNORECASE)


@cache
def _ascii_table() -> dict[str, str]:
    table: dict[str, str] = json.loads(
        (Path(__file__).with_name("str_ascii.json")).read_text(encoding="utf-8")
    )

    return table


def str_ascii(value: str) -> str:
    """Str::ascii: знак по таблице, неизвестный не-ASCII — прочь."""
    table = _ascii_table()

    return "".join(ch if ord(ch) < 128 else table.get(ch, "") for ch in value)


def _quote(value: str) -> str:
    """HeaderUtils::quote: токен как есть, иначе в кавычках."""
    if _TOKEN.match(value):
        return value

    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def disposition(kind: str, filename: str) -> str:
    """ResponseHeaderBag::makeDisposition с запасом fallbackName (Str::ascii без «%»)."""
    filename = _CONTROL.sub(" ", filename).strip() or "file"
    fallback = str_ascii(filename).replace("%", "")
    params = [f"filename={_quote(fallback)}"]

    if filename != fallback:
        params.append("filename*=" + _quote("utf-8''" + quote(filename, safe="-_.!~*'()")))

    return kind + "; " + "; ".join(params)


def mime_type(path: Path) -> str | None:
    """Flysystem LocalFilesystemAdapter::mimeType: finfo, затем расширение."""
    found = filetype.mime_type_of(path)

    if found is None or found in _INCONCLUSIVE:
        return _BY_EXTENSION.get(path.suffix.lstrip(".").lower())

    return found


def _file_response(path: Path, kind: str, name: str) -> HttpResponse:
    """
    FilesystemAdapter::response: тип, размер, Content-Disposition. Файл
    уходит потоком, а не читается в память целиком.
    """
    kind_of = mime_type(path) or "application/octet-stream"

    # Response::prepare у Symfony: текстовому типу — кодировка
    if kind_of.startswith("text/") and "charset" not in kind_of:
        kind_of += "; charset=utf-8"

    shown_as = disposition(kind, name)
    file = path.open("rb")
    response = FileResponse(file, content_type=kind_of)
    # Размер — того файла, который открыт
    response["Content-Length"] = str(os.fstat(file.fileno()).st_size)
    response["Content-Disposition"] = shown_as
    response["Cache-Control"] = "no-cache, private"

    # Виды сайта объявлены как HttpResponse; у потокового ответа те же
    # заголовки, нет только content — его у скачивания никто не читает
    return cast(HttpResponse, response)


def _human_name(title: str) -> str:
    """Название без слэшей и точек по краям: Content-Disposition их не принимает."""
    return _CONTROL.sub(" ", re.sub(r"[/\\]+", "-", title)).strip(" .-")


def _viewer_company(ctx: Context) -> int | None:
    user = ctx.user

    return None if user is None else user.get("company_id")


def company_file(request: HttpRequest, document_id: str) -> HttpResponse:
    """CompanyFileController::download (throttle:120,1)."""
    return throttled(request, 120, lambda ctx: _company_file(ctx, int(document_id)))


def _company_file(ctx: Context, document_id: int) -> HttpResponse:
    """
    Своим — всё, прочим — материалы с визитки действующей компании:
    у заблокированной и удалённой визитки нет, нет и файлов. Материал,
    отклонённый модератором, — тоже только своим.

    Документы проверки (свидетельство, лицензии, сертификаты) — только
    своим, даже одобренные: в них ИНН, печати и подписи, компания даёт
    их на проверку, а не для публикации. Модератор открывает их из
    админки (CompanyDocumentAdmin.file_view), на визитке — только тип,
    срок и «проверено».
    """
    rows = _rows(
        "select d.*, c.status as company_status from company_documents d "
        "left join companies c on c.id = d.company_id and c.deleted_at is null "
        "where d.id = %s",
        [document_id],
    )

    if not rows:
        return not_found(ctx)

    document = rows[0]
    own = _viewer_company(ctx) == document["company_id"]
    material = document["type"] in ("presentation", "price_list", "catalog", "other")
    visible = (
        document["company_status"] == "active"
        and document["is_public"]
        and material
        and document["moderation_status"] != "rejected"
    )

    if not own and not visible:
        return not_found(ctx)

    response = document_response(str(document["file_path"] or ""), str(document["title"]))

    return response if response is not None else not_found(ctx)


def document_response(file_path: str, title: str) -> HttpResponse | None:
    """Файл компании с приватного диска; None — файла на диске нет."""
    path = private_root() / file_path

    if not file_path or not path.is_file():
        return None

    extension = path.suffix.lstrip(".")

    # Фотографии — inline: их смотрят на визитке, а не скачивают
    if extension.lower() in ("jpg", "jpeg", "png", "webp"):
        return _file_response(path, "inline", path.name)

    name = _human_name(title)

    return _file_response(path, "attachment", (name or "file") + "." + extension)


def it_task_file(request: HttpRequest, file_id: str) -> HttpResponse:
    """
    ItTaskController::file (auth): активной или завершённой задачи
    действующей компании — всем (как и её страница, it_tasks.show), иначе
    только заказчику. Раньше завершённая задача открывалась, а её файлы — нет.
    """
    from savdex.web.cabinet import page

    ctx = page(request)

    if isinstance(ctx, HttpResponse):
        return ctx

    rows = _rows(
        "select f.*, t.company_id, t.status, c.status as company_status from it_task_files f "
        "join it_tasks t on t.id = f.it_task_id "
        "left join companies c on c.id = t.company_id and c.deleted_at is null "
        "where f.id = %s",
        [int(file_id)],
    )

    if not rows:
        return not_found(ctx)

    file = rows[0]
    own = _viewer_company(ctx) == file["company_id"]

    shown = (
        file["status"] in ("active", "completed") and file["company_status"] == visibility.ACTIVE
    )

    if not shown and not own:
        return not_found(ctx)

    path = private_root() / file["file_path"]

    if not path.is_file():
        return not_found(ctx)

    return _file_response(path, "attachment", _human_name(str(file["title"])) or "file")
