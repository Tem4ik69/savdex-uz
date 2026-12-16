"""
Кука входа в админку Django и кто по ней вошёл.

Вход — страница админки (savdex/adminlogin.py) или открытая сессия сайта
(savdex/adminpanel.py). Своих таблиц сессий у админки нет: кука подписана
SECRET_KEY и хранит только номер, отпечаток пароля и время входа. На
каждом запросе пользователь читается из базы заново: блокировка, снятая
роль, смена пароля и удаление действуют сразу, а не когда истечёт вход.

Раньше здесь же проверялся пропуск из админки на Laravel — отсюда имя
модуля. Laravel больше нет, пропуска не принимаются.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from typing import TYPE_CHECKING, Any

from django.conf import settings
from django.core import signing

from savdex import access

if TYPE_CHECKING:
    from django.db.backends.base.base import BaseDatabaseWrapper

#: Адрес Django-админки и куда вести по умолчанию
HOME = "/py/admin/"

#: Кука входа: своя, путь — только разделы Django
COOKIE = "savdex_py_admin"
COOKIE_PATH = "/py/"

#: Сколько живёт вход. Истёк — заново по сессии сайта или на страницу входа
SESSION_TTL = 2 * 60 * 60

_SALT = "savdex.bridge.session"


def enabled() -> bool:
    """
    Вход работает только с настоящими ключами.

    Без APP_KEY подпись куки — известным всем ключом разработчика:
    подделать вход мог бы кто угодно. Лучше отказать.
    """
    from savdex.settings import _app_key

    return bool(settings.SECRET_KEY_IS_REAL) and bool(_app_key())


def safe_next(value: Any) -> str:  # noqa: ANN401
    """Куда вернуть после входа: только адреса Django-админки."""
    text = value if isinstance(value, str) else ""

    if (
        not text.startswith(HOME)
        or "//" in text
        or "\\" in text
        or re.search(r"[\x00-\x1f\x7f]", text)
    ):
        return HOME

    return text


def stamp(
    password_hash: str | None,
    remember_token: str | None = None,
    second_factor: str | None = None,
) -> str:
    """
    Отпечаток пароля, токена «запомнить меня» и подключения второго фактора
    (users.two_factor_confirmed_at, savdex/twofactor.py) для куки входа:
    HMAC, коротко. Сами они в куку не попадают; сменили пароль, закрыли все
    входы (editing.end_everywhere — токен новый) или сбросили 2FA —
    отпечаток другой. «v2» — куки, выданные до второго фактора, не действуют.
    """
    if not password_hash:
        return ""

    key = settings.SECRET_KEY.encode()
    message = f"v2|{password_hash}|{remember_token or ''}|{second_factor or ''}"

    return hmac.new(key, message.encode(), hashlib.sha256).hexdigest()[:16]


def session_cookie(uid: int, stamp: str = "") -> str:
    """Значение куки входа: номер и отпечаток пароля, подписанные SECRET_KEY, со временем."""
    return signing.dumps({"uid": uid, "pw": stamp}, salt=_SALT, compress=False)


def session_data(value: str | None) -> tuple[int, str] | None:
    """Номер и отпечаток пароля из куки входа, если подпись цела и вход не истёк."""
    if not value:
        return None

    try:
        data = signing.loads(value, salt=_SALT, max_age=SESSION_TTL)
    except signing.BadSignature:
        return None

    if not isinstance(data, dict):
        return None

    uid, pw = data.get("uid"), data.get("pw", "")

    if not isinstance(uid, int) or isinstance(uid, bool) or not isinstance(pw, str):
        return None

    return uid, pw


def session_uid(value: str | None) -> int | None:
    """Номер из куки входа, если подпись цела и вход не истёк."""
    data = session_data(value)

    return data[0] if data is not None else None


def twofactor_when(value: Any) -> str | None:  # noqa: ANN401
    """Время подключения 2FA строкой — как его хранит отметка сессии (twofactor)."""
    from savdex import twofactor

    return twofactor._when(value)


def load_admin(connection: BaseDatabaseWrapper, uid: int) -> access.Admin | None:
    """
    Сотрудник, которому можно в админку, — или None.

    Те же условия, что у Laravel: User::canAccessPanel (администратор
    и активен), удалённых поиск не видит, а с невыданным ещё своим
    паролем RequirePasswordChange не пускает дальше смены пароля.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            "select id, name, email, is_admin, admin_role, status, admin_permissions, "
            "must_change_password, password, remember_token, two_factor_confirmed_at from users "
            "where id = %s and deleted_at is null",
            [uid],
        )
        row = cursor.fetchone()

    if row is None:
        return None

    permissions = row[6]

    if isinstance(permissions, str | bytes):
        try:
            permissions = json.loads(permissions)
        except ValueError:
            permissions = None

    admin = access.Admin(
        id=int(row[0]),
        name=str(row[1]),
        email=str(row[2]),
        is_admin=bool(row[3]),
        role=row[4],
        status=str(row[5]),
        permissions=permissions if isinstance(permissions, dict) else {},
        stamp=stamp(row[8], row[9], twofactor_when(row[10])),
    )

    if not admin.is_admin or admin.status != "active" or bool(row[7]):
        return None

    # Служебная учётка (ИИ-помощник Лиана) работает только через свой
    # шлюз: ни панели, ни API склада, ни действий кассы
    if not admin.enters_panel:
        return None

    return admin
