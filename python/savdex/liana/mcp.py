"""
/py/liana/mcp — шлюз Лианы: удалённый MCP-сервер (Streamable HTTP).

Claude обращается сюда из облака Anthropic: POST с JSON-RPC, ответ —
JSON. Поток событий (GET, SSE) и сеансы не нужны — функций без ожидания
хватает.

Что проверяется на каждом запросе:

1. Шлюз включён: процесс админки (SAVDEX_ROLE=admin) и задан отпечаток
   ключа LIANA_MCP_KEY_SHA256. Иначе — 404, как будто адреса нет.
2. Ключ — `Authorization: Bearer …`; сравнивается sha256 ключа, сам ключ
   на сервере не хранится. Неверных попыток — не больше 10 в минуту с
   одной сети.
3. Учётка Лианы — ровно одна действующая с ролью «ИИ-помощник Лиана».
   Заблокировали или отключили доступ — 403 сразу.
4. Частота — 120 запросов в минуту.
5. Ответ функции проходит второй замок (border.leaks): похожее на
   узбекские персональные данные не уходит, в журнал пишется только вид
   находки.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from collections.abc import Mapping
from typing import Any

from django.conf import settings
from django.db import connection
from django.http import HttpRequest, HttpResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt

from savdex import access
from savdex.audit import client_network
from savdex.liana import border, tools
from savdex.web import throttle

log = logging.getLogger("savdex.liana")

#: Версии протокола, которые шлюз понимает; первая — предлагаемая
VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
PER_MINUTE = 120
BAD_KEYS_PER_MINUTE = 10
MAX_BODY = 64 * 1024
#: Ответ инструмента у Claude — до ~150 000 знаков
MAX_TEXT = 140_000

INSTRUCTIONS = (
    "Шлюз к CRM SavdEx (savdex.uz), только чтение. Данные лежат в Узбекистане, "
    "и по закону персональные данные граждан Узбекистана за границу не передаются: "
    "у узбекских клиентов вместо имён, телефонов, почт, заметок и переписки — "
    "«контакт №…», «[имя]», «[•••]» или пометка «не передаётся». Это не ошибка и "
    "не пробел в данных — не пытайтесь их восстановить или угадать, работайте с "
    "компанией, этапом, задачами и суммами. Поле foreign: true — запись "
    "иностранная, у неё видно всё. Писать клиентам и менять CRM через шлюз пока "
    "нельзя."
)


def _json(payload: Any, status: int = 200) -> HttpResponse:  # noqa: ANN401
    response = HttpResponse(
        json.dumps(payload, ensure_ascii=False),
        status=status,
        content_type="application/json; charset=utf-8",
    )
    response["Cache-Control"] = "no-store"

    return response


def _error(code: int, message: str, message_id: Any = None) -> dict[str, Any]:  # noqa: ANN401
    return {"jsonrpc": "2.0", "id": message_id, "error": {"code": code, "message": message}}


def _key_ok(request: HttpRequest) -> bool:
    header = request.headers.get("Authorization", "")
    scheme, _, key = header.partition(" ")

    if scheme.lower() != "bearer" or not key.strip():
        return False

    digest = hashlib.sha256(key.strip().encode()).hexdigest()

    return hmac.compare_digest(digest, settings.LIANA_MCP_KEY_SHA256)


def liana() -> access.Admin | None:
    """Служебная учётка Лианы — одна; две и больше — шлюз не угадывает."""
    with connection.cursor() as cursor:
        cursor.execute(
            "select id, name, email, admin_role, status, admin_permissions from users "
            "where admin_role = %s and is_admin and deleted_at is null order by id",
            ["liana"],
        )
        rows = cursor.fetchall()

    if len(rows) != 1:
        if rows:
            log.warning("liana: учёток с ролью liana — %d, шлюз выключен", len(rows))

        return None

    uid, name, email, role, status, permissions = rows[0]

    if isinstance(permissions, str | bytes):
        try:
            permissions = json.loads(permissions)
        except ValueError:
            permissions = None

    admin = access.Admin(
        id=int(uid),
        name=str(name),
        email=str(email),
        is_admin=True,
        role=role,
        status=str(status),
        permissions=permissions if isinstance(permissions, dict) else {},
    )

    return admin if admin.status == "active" else None


def _call(admin: access.Admin, params: Mapping[str, Any]) -> dict[str, Any] | str:
    """Результат tools/call или текст ошибки протокола (неизвестная функция)."""
    name = params.get("name")
    arguments = params.get("arguments") or {}
    tool = tools.TOOLS.get(name) if isinstance(name, str) else None

    if tool is None:
        return f"Нет такой функции: {str(name)[:80]}"

    if not isinstance(arguments, Mapping):
        return "arguments — объект"

    def failed(text: str) -> dict[str, Any]:
        return {"content": [{"type": "text", "text": text}], "isError": True}

    if not admin.can(tool.ability):
        section, _, action = tool.ability.partition(".")
        return failed(
            f"Нет права «{access.SECTIONS.get(section, section)} · "
            f"{access.ACTIONS.get(action, action)}» — его отозвали в «Роли и права»."
        )

    started = time.monotonic()

    try:
        payload = tool.run(tools.Records(admin), arguments)
    except tools.ToolError as error:
        return failed(str(error))
    except Exception as error:
        # Текст ошибки базы может содержать значения из строки — только вид
        log.error("liana: %s упала: %s", tool.name, type(error).__name__)

        return failed("Внутренняя ошибка шлюза SavdEx. Попробуйте позже.")

    found = border.leaks(payload)

    if found:
        log.warning("liana: ответ %s задержан замком: %s", tool.name, ", ".join(sorted(found)))

        return failed(
            "Ответ задержан проверкой границы: в нём нашлось похожее на персональные "
            "данные гражданина Узбекистана. Сообщите администратору SavdEx."
        )

    text = json.dumps(payload, ensure_ascii=False, default=str)

    if len(text) > MAX_TEXT:
        return failed("Ответ слишком большой — уменьшите limit.")

    log.info(
        "liana: %s — %d знаков за %d мс",
        tool.name,
        len(text),
        int((time.monotonic() - started) * 1000),
    )

    return {"content": [{"type": "text", "text": text}], "isError": False}


def _handle(admin: access.Admin, message: Any) -> dict[str, Any] | None:  # noqa: ANN401
    """Ответ на одно сообщение JSON-RPC; на уведомление — None."""
    if not isinstance(message, Mapping) or message.get("jsonrpc") != "2.0":
        return _error(-32600, "Invalid Request")

    method = message.get("method")
    message_id = message.get("id")

    if not isinstance(method, str):
        # Ответ клиента на наш запрос — шлюз запросов не шлёт
        return None

    if "id" not in message:
        return None

    params = message.get("params") or {}

    if not isinstance(params, Mapping):
        return _error(-32602, "params — объект", message_id)

    result: dict[str, Any]

    if method == "initialize":
        asked = params.get("protocolVersion")
        result = {
            "protocolVersion": asked if asked in VERSIONS else VERSIONS[0],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "savdex-liana", "title": "SavdEx CRM", "version": "1"},
            "instructions": INSTRUCTIONS,
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {
            "tools": [tool.schema() for tool in tools.TOOLS.values() if admin.can(tool.ability)]
        }
    elif method == "tools/call":
        called = _call(admin, params)

        if isinstance(called, str):
            return _error(-32602, called, message_id)

        result = called
    else:
        return _error(-32601, "Method not found", message_id)

    return {"jsonrpc": "2.0", "id": message_id, "result": result}


@csrf_exempt
@never_cache
def endpoint(request: HttpRequest) -> HttpResponse:
    if settings.SAVDEX_ROLE != "admin" or not settings.LIANA_MCP_KEY_SHA256:
        return HttpResponse(status=404)

    if request.method != "POST":
        response = HttpResponse(status=405)
        response["Allow"] = "POST"

        return response

    if not _key_ok(request):
        # Считаются только неверные ключи, и верный ключ этот счётчик не
        # останавливает: к шлюзу ходят все клиенты Anthropic из одних и тех же
        # сетей, и чужой коннектор с неверным ключом иначе закрыл бы его Лиане
        network = client_network(request) or ""
        bad_key = f"liana-mcp-bad:{hashlib.sha1(network.encode()).hexdigest()}"

        if not throttle.take(bad_key, BAD_KEYS_PER_MINUTE):
            return _json({"error": "too_many_attempts"}, 429)

        response = _json({"error": "unauthorized"}, 401)
        response["WWW-Authenticate"] = 'Bearer realm="savdex-liana"'

        return response

    if not throttle.take("liana-mcp", PER_MINUTE):
        return _json({"error": "too_many_requests"}, 429)

    admin = liana()

    if admin is None:
        return _json({"error": "Лиана выключена в SavdEx"}, 403)

    if len(request.body) > MAX_BODY:
        return _json(_error(-32600, "Запрос слишком большой"), 413)

    if request.content_type != "application/json":
        return _json(_error(-32700, "Нужен application/json"), 415)

    try:
        message = json.loads(request.body)
    except ValueError:
        return _json(_error(-32700, "Parse error"), 400)

    if isinstance(message, list):
        replies = [reply for item in message[:20] if (reply := _handle(admin, item))]

        return _json(replies) if replies else HttpResponse(status=202)

    reply = _handle(admin, message)

    return _json(reply) if reply is not None else HttpResponse(status=202)
