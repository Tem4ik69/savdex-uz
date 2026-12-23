"""
Второй фактор входа сотрудников — код TOTP из приложения-аутентификатора
(Google Authenticator, Microsoft Authenticator, Aegis…). Проверка 16.12, №1.

Кому: всем, кто входит в админку (is_admin, bridge.load_admin), и
сотрудникам склада на экране /market/warehouse (staff_api). У сотрудника
пункта выдачи второй фактор — код из Telegram (staff_api, решение Тимура
7.12); администратор заказов на экране пункта (без кода Telegram) — тоже
TOTP.

Как:
- секрет — в users.two_factor_secret (столбец остался от Laravel Fortify,
  varchar(255)), зашифрован Fernet ключом, выведенным из APP_KEY (шифр
  Laravel в 255 знаков не помещается); там же — номер последнего
  принятого 30-секундного шага: тот же код второй раз не примут.
  users.two_factor_confirmed_at — когда подключили;
- подключение — при первом входе после выкладки: пароль → страница
  /py/admin/login/2fa/ с QR-кодом → первый верный код. Без кода дальше
  пароля не пускает, никого не запирает: каждый подключает сам;
- прошёл — в сессии сайта (Laravel) отметка SESSION_OK: номер и время
  подключения. Сбросили 2FA (manage.py reset_2fa) — время другое, отметка
  не действует; кука админки (bridge.stamp) тоже привязана к этому времени;
- неверный код — строка two_factor_failed в журнале действий; пять за
  15 минут — код не принимается до конца окна (по учётке, со всех адресов
  и сессий). Пароль у входа в админку считается отдельно
  (ADMIN_ACCOUNT_MAX_ATTEMPTS, adminlogin.py).
"""

from __future__ import annotations

import hmac
import json
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from django.db import connection, transaction

from savdex.guards import allowed_writes

if TYPE_CHECKING:
    from savdex.access import Admin

#: Название в приложении-аутентификаторе
ISSUER = "SavdEx"

#: Страница второго шага входа (savdex/adminlogin.py)
PAGE = "/py/admin/login/2fa/"

#: Отметка «код введён» в сессии сайта: {"uid": номер, "at": время подключения}
SESSION_OK = "savdex_2fa"
#: Секрет, который сотрудник подключает прямо сейчас (зашифрован)
SESSION_SETUP = "savdex_2fa_setup"

#: Шаг TOTP и допуск часов телефона: ±1 шаг (полминуты)
STEP_SECONDS = 30
DRIFT_STEPS = 1

#: Сколько действует введённый код в сессии сайта — потом ввести заново
MARKER_TTL = 12 * 60 * 60

#: Неверных кодов по учётке за окно — дальше код не принимается
TRIES = 5
TRIES_WINDOW = timedelta(minutes=15)

#: Неверных паролей у входа в админку по учётке со всех адресов за 15
#: минут — дальше вход в админку закрыт до конца окна, есть капча на
#: сайте или нет (adminlogin.py)
ADMIN_ACCOUNT_MAX_ATTEMPTS = 10

_BASE32 = re.compile(r"[A-Z2-7]{16,128}")
_LOCK = "savdex.twofactor"


@dataclass(frozen=True)
class State:
    """Второй фактор учётки: секрет, последний принятый шаг, когда подключён."""

    secret: str | None
    last_step: int
    confirmed_at: str | None

    @property
    def enrolled(self) -> bool:
        return self.secret is not None and self.confirmed_at is not None


# ── Хранение секрета ────────────────────────────────────────────────


def _key_list() -> list[bytes]:
    from savdex import laravel_session

    return laravel_session.keys()


def _fernet(key: bytes) -> Any:  # noqa: ANN401
    """Свой ключ Fernet из APP_KEY: тот же ключ для других целей не годится."""
    import base64
    import hashlib

    from cryptography.fernet import Fernet

    derived = hmac.new(key, b"savdex.twofactor.v1", hashlib.sha256).digest()

    return Fernet(base64.urlsafe_b64encode(derived))


def seal(secret: str, step: int = 0) -> str:
    """Секрет и последний шаг — зашифрованной строкой для two_factor_secret."""
    keys = _key_list()

    if not keys:
        raise RuntimeError("нет APP_KEY — секрет 2FA зашифровать нечем")

    plain = json.dumps({"s": secret, "t": step}, separators=(",", ":"))

    return str(_fernet(keys[0]).encrypt(plain.encode()).decode())


def _open(value: str) -> str | None:
    """Расшифровать: свой Fernet (любым из ключей) или шифр Laravel Fortify."""
    from cryptography.fernet import InvalidToken

    from savdex import laravel_session

    keys = _key_list()

    for key in keys:
        try:
            return str(_fernet(key).decrypt(value.encode()).decode())
        except (InvalidToken, ValueError):
            continue

    return laravel_session.decrypt(value, keys)


def unseal(value: str | None) -> tuple[str | None, int]:
    """
    Секрет и последний шаг из two_factor_secret. Понимает и запись Laravel
    Fortify (encrypt() с сериализацией PHP: s:32:"…";). Не расшифровалось —
    (None, 0): подключать заново.
    """
    if not value:
        return None, 0

    plain = _open(value)

    if plain is None:
        return None, 0

    secret: Any = None
    step: Any = 0

    try:
        data = json.loads(plain)
    except ValueError:
        data = None

    if isinstance(data, dict):
        secret, step = data.get("s"), data.get("t", 0)
    else:
        php = re.fullmatch(r's:\d+:"([A-Z2-7=]+)";', plain.strip())
        secret = php.group(1) if php else plain.strip()

    if not isinstance(secret, str):
        return None, 0

    secret = secret.rstrip("=")

    if not _BASE32.fullmatch(secret):
        return None, 0

    return secret, step if isinstance(step, int) and not isinstance(step, bool) else 0


def _when(value: Any) -> str | None:  # noqa: ANN401
    if value is None:
        return None

    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")

    return str(value)[:19]


def state(uid: int, *, lock: bool = False) -> State:
    with connection.cursor() as cursor:
        cursor.execute(
            "select two_factor_secret, two_factor_confirmed_at from users where id = %s"
            + (" for update" if lock else ""),
            [uid],
        )
        row = cursor.fetchone()

    if row is None:
        return State(None, 0, None)

    secret, step = unseal(row[0])

    return State(secret, step, _when(row[1]))


# ── Код ─────────────────────────────────────────────────────────────


def new_secret() -> str:
    """Новый секрет: 32 знака base32 — 160 бит, как советует RFC 4226."""
    import pyotp

    return pyotp.random_base32()


def provisioning_uri(secret: str, account: str) -> str:
    """Адрес otpauth:// для QR-кода: приложение заводит запись по нему."""
    import pyotp

    return pyotp.TOTP(secret).provisioning_uri(name=account, issuer_name=ISSUER)


def qr_svg(uri: str) -> str:
    """QR-код адреса otpauth:// — SVG для страницы (без сторонних сервисов)."""
    import segno

    return str(segno.make(uri, error="m").svg_inline(scale=5, border=2))


def grouped(secret: str) -> str:
    """Ключ для ручного ввода — группами по четыре знака."""
    return " ".join(secret[i : i + 4] for i in range(0, len(secret), 4))


def clean_code(value: Any) -> str:  # noqa: ANN401
    """Код из формы: только цифры, пробелы и дефисы между ними — прочь."""
    return re.sub(r"[\s-]", "", str(value or ""))[:12]


def matching_step(secret: str, code: str, now: float | None = None) -> int | None:
    """Шаг, на котором код верен (с допуском ±DRIFT_STEPS), — или None."""
    import pyotp

    if not re.fullmatch(r"\d{6}", code):
        return None

    totp = pyotp.TOTP(secret)
    current = int(time.time() if now is None else now) // STEP_SECONDS

    for step in range(current - DRIFT_STEPS, current + DRIFT_STEPS + 1):
        if hmac.compare_digest(totp.generate_otp(step), code):
            return step

    return None


# ── Попытка ─────────────────────────────────────────────────────────


def _now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0, tzinfo=None)


def failures(uid: int) -> int:
    """Неверных кодов по учётке за окно TRIES_WINDOW — по журналу действий."""
    with connection.cursor() as cursor:
        cursor.execute(
            "select count(*) from admin_actions where user_id = %s "
            "and action = 'two_factor_failed' and created_at >= %s",
            [uid, (_now() - TRIES_WINDOW).strftime("%Y-%m-%d %H:%M:%S")],
        )
        row = cursor.fetchone()

    return int(row[0]) if row else 0


def _journal(admin: Admin, action: str, ip: str | None, note: str | None = None) -> None:
    """Строка журнала — прямо в транзакции попытки: по ней считается предел."""
    with allowed_writes("admin_actions"), connection.cursor() as cursor:
        cursor.execute(
            "insert into admin_actions (user_id, user_name, user_role, action, section, "
            "subject_type, subject_id, subject_label, note, ip, created_at) "
            "values (%s, %s, %s, %s, 'users', 'App\\Models\\User', %s, %s, %s, %s, %s)",
            [
                admin.id,
                admin.name[:120],
                admin.role,
                action,
                admin.id,
                admin.name[:200],
                note,
                ip,
                _now().strftime("%Y-%m-%d %H:%M:%S"),
            ],
        )


def attempt(
    admin: Admin,
    code: str,
    *,
    setup_secret: str | None = None,
    ip: str | None = None,
    now: float | None = None,
) -> tuple[Literal["ok", "wrong", "over"], State]:
    """
    Проверить код: ok, wrong или over (неверных кодов за окно — предел).
    setup_secret — подключение: код проверяется по новому секрету, и
    верный код сохраняет его. Попытки одной учётки — по очереди, под
    замком; принятый шаг записывается — второй раз тот же код не пройдёт.
    """
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(
                "select pg_advisory_xact_lock(hashtextextended(%s, %s))", [_LOCK, admin.id]
            )

        if failures(admin.id) >= TRIES:
            return "over", state(admin.id)

        current = state(admin.id, lock=True)

        if setup_secret is not None and current.confirmed_at is not None:
            # Уже подключён (в другой вкладке или секрет не читается): новый
            # секрет не подменяет старый — подключить заново можно только
            # после сброса (reset_2fa)
            setup_secret = None

        secret = setup_secret if setup_secret is not None else current.secret
        last = 0 if setup_secret is not None else current.last_step
        step = matching_step(secret, code, now) if secret is not None else None

        if step is None or step <= last:
            _journal(admin, "two_factor_failed", ip)

            return "wrong", current

        assert secret is not None
        confirmed = current.confirmed_at if setup_secret is None else None
        confirmed = confirmed or _now().strftime("%Y-%m-%d %H:%M:%S")

        with allowed_writes("users"), connection.cursor() as cursor:
            cursor.execute(
                "update users set two_factor_secret = %s, two_factor_confirmed_at = %s "
                "where id = %s",
                [seal(secret, step), confirmed, admin.id],
            )

        if setup_secret is not None:
            _journal(admin, "two_factor_enabled", ip, "Подключён вход с кодом из приложения")

        return "ok", State(secret, step, confirmed)


def reset(uid: int) -> bool:
    """Снять второй фактор (потерян телефон): при входе — подключать заново."""
    with allowed_writes("users"), connection.cursor() as cursor:
        cursor.execute(
            "update users set two_factor_secret = null, two_factor_confirmed_at = null "
            "where id = %s and deleted_at is null",
            [uid],
        )

        return bool(cursor.rowcount)


# ── Отметка в сессии ────────────────────────────────────────────────


def marker(uid: int, confirmed_at: str, now: float | None = None) -> dict[str, Any]:
    """Значение SESSION_OK: кто ввёл код, к какому подключению и когда."""
    return {"uid": uid, "at": confirmed_at, "ts": int(time.time() if now is None else now)}


def passed(session: Mapping[str, Any] | None, uid: int) -> bool:
    """В этой сессии код уже введён — этим сотрудником и для нынешнего подключения."""
    value = (session or {}).get(SESSION_OK)

    if not isinstance(value, Mapping) or value.get("uid") != uid:
        return False

    # Код — не навсегда: долгая сессия сайта («запомнить меня») раз в
    # MARKER_TTL просит его снова
    issued = value.get("ts")

    if (
        not isinstance(issued, int)
        or isinstance(issued, bool)
        or not 0 <= time.time() - issued < MARKER_TTL
    ):
        return False

    with connection.cursor() as cursor:
        cursor.execute("select two_factor_confirmed_at from users where id = %s", [uid])
        row = cursor.fetchone()

    confirmed = _when(row[0]) if row is not None else None

    # Сброс (reset) обнуляет время подключения — отметка больше не годится
    return confirmed is not None and hmac.compare_digest(str(value.get("at") or ""), confirmed)


# ── Куда вернуться ──────────────────────────────────────────────────

#: Экран склада и пункта (с языком и без) — после кода туда можно вернуться
_STAFF_SCREEN = re.compile(r"/(?:(?:uz|en|zh|tr)/)?market/(?:warehouse|point)(?:[/?#].*)?")


def safe_next(value: Any) -> str:  # noqa: ANN401
    """Куда после кода: разделы админки (bridge.safe_next) или экран склада и пункта."""
    from savdex import bridge

    text = value if isinstance(value, str) else ""

    if (
        _STAFF_SCREEN.fullmatch(text)
        and "//" not in text
        and "\\" not in text
        and not re.search(r"[\x00-\x1f\x7f]", text)
    ):
        return text

    return bridge.safe_next(text)
