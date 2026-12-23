"""
Настройки Django для SavdEX.

Пока приложение ничего не обслуживает: этап 0 из
`docs/migration-to-python.md` — это каркас, предохранители и проверки,
а не код площадки.

Настройки базы читаются из тех же переменных, что у Laravel. Держать
два набора имён для одной базы значит однажды поменять один и забыть
про другой.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent

#: Корень Laravel: Django живёт в его подпапке python/. Нужен для общих
#: с Laravel файлов — кэша (savdex/laravel_cache.py) и публичного диска
LARAVEL_ROOT = Path(os.environ.get("LARAVEL_ROOT", BASE_DIR.parent))

# ── Секреты и режим ─────────────────────────────────────────────────


def _app_key() -> bytes | None:
    """APP_KEY Laravel байтами — так же, как его читает Encrypter::parseKey."""
    raw = os.environ.get("APP_KEY", "")

    if raw.startswith("base64:"):
        import base64
        import binascii

        try:
            return base64.b64decode(raw[7:], validate=True)
        except (binascii.Error, ValueError):
            return None

    return raw.encode() if raw else None


def _derived(label: str) -> str | None:
    """
    Отдельный ключ под отдельную задачу, выведенный из APP_KEY.

    Не сам APP_KEY: ключ Laravel шифрует его куки, и общий секрет на
    два разных алгоритма — способ однажды разлогинить всех и не понять
    почему. HMAC с меткой даёт независимый ключ, а заводить ещё
    одну секретную переменную не нужно: APP_KEY в настройках уже есть.
    """
    import hashlib
    import hmac

    key = _app_key()

    return hmac.new(key, label.encode(), hashlib.sha256).hexdigest() if key else None


#: Подписывает куку входа в Django-админку. Своя переменная сильнее,
#: иначе — выведенный из APP_KEY; без обоих — ключ разработчика,
#: и тогда вход в админку отключён (savdex/bridge.py): подпись известным
#: всем ключом подделал бы кто угодно
SECRET_KEY = (
    os.environ.get("DJANGO_SECRET_KEY")
    or _derived("savdex-django-secret-key-v1")
    or "небезопасный-ключ-для-разработки"
)
SECRET_KEY_IS_REAL = bool(os.environ.get("DJANGO_SECRET_KEY") or _app_key())

# Отладка — только на машине разработчика: local или testing, заданные
# явно. Любое другое значение (опечатка «prod», «stage») и пустой или
# пропавший APP_ENV — боевой режим, а не страница ошибки с настройками и
# кусками кода у посетителя (проверка 16.12, №4). У разработчика APP_ENV=local
# — в .env (.env.example); проверки задают его сами (tests/settings.py)
DEBUG = (os.environ.get("APP_ENV") or "production").strip().lower() in ("local", "testing")

# Ключ разработчика известен всем: им же подписаны куки сообщений, токены
# отписки и коды Telegram — на боевом их подделал бы кто угодно. Без
# настоящего ключа боевой сайт не запускается (docker/entrypoint.sh создаёт
# APP_KEY сам, если его нет в настройках)
if not DEBUG and not SECRET_KEY_IS_REAL:
    from django.core.exceptions import ImproperlyConfigured

    raise ImproperlyConfigured(
        "Не задан ни DJANGO_SECRET_KEY, ни APP_KEY — боевой сайт без ключа не запускается."
    )


def _allowed_hosts() -> list[str]:
    """
    Свои хосты. Заданы в DJANGO_ALLOWED_HOSTS — они. Иначе «*» только у
    разработчика; на боевом и тестовом — домен из APP_URL, мини-сайты
    (MICROSITE_DOMAIN с поддоменами) и локальные адреса для проверок
    изнутри. Раньше умолчание было «*»: любой Host.
    """
    from urllib.parse import urlsplit

    given = [h.strip() for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "").split(",") if h.strip()]

    if given:
        # Свой адрес маркетплейса — и при явном списке: иначе включённый
        # MARKET_DOMAIN отвечал бы 400, пока его не допишут руками
        if market := (os.environ.get("MARKET_DOMAIN") or "").strip().lower():
            host = urlsplit(market if "//" in market else f"//{market}").hostname
            if host and host not in given:
                given.append(host)

        return given

    if DEBUG:
        return ["*"]

    hosts = ["localhost", "127.0.0.1", "[::1]"]

    if app := urlsplit(os.environ.get("APP_URL", "")).hostname:
        hosts.append(app)

    # Свой адрес маркетплейса (savdex/market/domain.py)
    if market := (os.environ.get("MARKET_DOMAIN") or "").strip().lower():
        hosts.append(urlsplit(market if "//" in market else f"//{market}").hostname or market)

    if microsites := (os.environ.get("MICROSITE_DOMAIN") or "").strip().lower():
        hosts.append("." + microsites)

    return hosts


ALLOWED_HOSTS = _allowed_hosts()

# За Caddy и Apache: HTTPS снимает Caddy, до Django запрос доходит
# по HTTP. Какой был исходный протокол, говорит заголовок
# X-Forwarded-Proto от Caddy — Apache передаёт его как есть. Без этого
# Django считал бы каждый запрос небезопасным и строил ссылки на http://
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

# Защита на боевом (savdex/web/headers.py — то, чего Django не ставит сам):
# - HTTPS принудительно: http:// — 301 на https://. Кроме проверки
#   здоровья контейнера (/up, /py/up): она ходит внутрь по HTTP, и
#   редирект на https:// она сочла бы падением сайта;
# - HSTS на год: браузер сам идёт по HTTPS. Без includeSubDomains и
#   preload — поддомены и мини-сайты не связаны обещанием навсегда;
# - чужим сайтам встраивать страницы площадки нельзя (кликджекинг):
#   X-Frame-Options и frame-ancestors — только свой сайт (предпросмотр
#   мини-сайта в кабинете — iframe того же адреса).
# SAVDEX_FORCE_HTTPS=false выключает HTTPS-часть, если домен ещё без TLS.
# Пустое значение (так в .env.example) — умолчание, а не «выключить»
FORCE_HTTPS = (
    os.environ.get("SAVDEX_FORCE_HTTPS") or ("true" if not DEBUG else "false")
).lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SECURE_SSL_REDIRECT = FORCE_HTTPS
SECURE_REDIRECT_EXEMPT = [r"^up$", r"^py/up$"]
SECURE_HSTS_SECONDS = 31_536_000 if FORCE_HTTPS else 0
SECURE_HSTS_INCLUDE_SUBDOMAINS = False
SECURE_HSTS_PRELOAD = False
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"
SECURE_CROSS_ORIGIN_OPENER_POLICY = "same-origin-allow-popups"
X_FRAME_OPTIONS = "SAMEORIGIN"
SESSION_COOKIE_SECURE = FORCE_HTTPS

# ── База ────────────────────────────────────────────────────────────


def _database() -> dict[str, Any]:
    """
    Подключение к той же базе, с которой работает Laravel.

    DJANGO_DATABASE_URL — собственная роль Python в PostgreSQL (чтение
    всего, запись только того, что заявлено в guards.SHARED_WRITES);
    Laravel эту переменную не читал, поэтому её завели рядом, не трогая
    сайт. DATABASE_URL — адрес, переданный явно. Переменные DB_* — то, что стоит
    в .env у разработчика. Порядок именно такой: чем уже и явнее, тем
    раньше.
    """
    url = (
        os.environ.get("DJANGO_DATABASE_URL")
        or os.environ.get("DATABASE_URL")
        or os.environ.get("TARGET_DB_URL")
    )

    if url:
        import dj_database_url

        return dict(dj_database_url.parse(url, conn_max_age=600))

    return {
        "ENGINE": "django.db.backends.postgresql",
        "HOST": os.environ.get("DB_HOST", "127.0.0.1"),
        "PORT": os.environ.get("DB_PORT", "5432"),
        "NAME": os.environ.get("DB_DATABASE", "savdex"),
        "USER": os.environ.get("DB_USERNAME", "savdex"),
        "PASSWORD": os.environ.get("DB_PASSWORD", ""),
        "CONN_MAX_AGE": 600,
    }


DATABASES = {"default": _database()}

# Процесс админки (SAVDEX_ROLE=admin, docker/entrypoint.sh):
# запрос к базе дольше двух минут обрывает сама база. gunicorn ждёт
# ответа 130 секунд и убивает поток, но запрос в PostgreSQL после этого
# идёт дальше и держит строки и соединение — у сайта та же база.
# SAVDEX_ADMIN_STATEMENT_TIMEOUT — в миллисекундах, 0 выключает
SAVDEX_ROLE = os.environ.get("SAVDEX_ROLE", "")
if SAVDEX_ROLE == "admin":
    _timeout = int(os.environ.get("SAVDEX_ADMIN_STATEMENT_TIMEOUT", "120000"))
    if _timeout > 0:
        _options = DATABASES["default"].setdefault("OPTIONS", {})
        _options["options"] = (
            f"{_options.get('options', '')} -c statement_timeout={_timeout}".strip()
        )

# Шлюз ИИ-помощника Лианы (savdex/liana, /py/liana/mcp): sha256 её ключа,
# 64 знака hex. Пусто — шлюза нет (404). Работает только в процессе
# админки (SAVDEX_ROLE=admin) — машина в частной сети, Caddy пускает к
# нему только адреса Anthropic
LIANA_MCP_KEY_SHA256 = os.environ.get("LIANA_MCP_KEY_SHA256", "").strip().lower()

# Правило 4.2: схему базы меняет только Laravel
DATABASE_ROUTERS = ["savdex.guards.LaravelOwnsSchema"]

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# ── Приложения ──────────────────────────────────────────────────────

# Админка Django (этап 2) — со своими приложениями admin, auth,
# contenttypes и messages, но без их таблиц: таблицы заводит только
# Laravel. Пользователь — тот, кто пришёл по пропуску из Laravel
# (savdex/bridge.py), журнал — admin_actions, а не django_admin_log;
# места, где админка Django полезла бы в свои таблицы, закрыты
# в savdex/adminsite.py. Своих сессий нет: вход — подписанная кука.
INSTALLED_APPS = [
    # Через AppConfig, а не просто "savdex": в его ready() включаются
    # предохранители переноса (см. savdex/apps.py)
    "savdex.apps.SavdexConfig",
    "savdex.geo.apps.GeoConfig",
    "savdex.catalogs.apps.CatalogsConfig",
    "savdex.billing.apps.BillingConfig",
    "savdex.site.apps.SiteConfig",
    "savdex.tenders.apps.TendersConfig",
    "savdex.accounts.apps.AccountsConfig",
    "savdex.crm.apps.CrmConfig",
    "savdex.support.apps.SupportConfig",
    "savdex.journal.apps.JournalConfig",
    "savdex.moderation.apps.ModerationConfig",
    "savdex.data.apps.DataConfig",
    "savdex.system.apps.SystemConfig",
    "savdex.finance.apps.FinanceConfig",
    "savdex.market.apps.MarketConfig",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.messages",
    "django.contrib.staticfiles",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    # Запрос больше предела — 413 до чтения тела (savdex/web/request_limit.py)
    "savdex.web.request_limit.RequestLimitMiddleware",
    # Встраивание в чужие страницы и лишние возможности браузера — нет
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "savdex.web.headers.SecurityHeadersMiddleware",
    # Нулевой байт в пути — 400, а не 500 из базы
    "savdex.web.fallback.NulPathMiddleware",
    # «База отвечает медленно» — полсекунды запросов на странице (как у Laravel)
    "savdex.web.slowdb.SlowDatabaseMiddleware",
    # Чужой Host — 400 сразу, раньше админки и статики
    "savdex.web.fallback.KnownHostMiddleware",
    # Маркетплейс на своём адресе (MARKET_DOMAIN): страницы с корня,
    # прочее — на основной адрес (savdex/market/domain.py)
    "savdex.market.domain.MarketHostMiddleware",
    # POST с _method — PATCH или DELETE, как у Laravel (этап 4, шаг 62)
    "savdex.web.forms.MethodOverrideMiddleware",
    # Стили и скрипты админки — из самого Django, без отдельного сервера
    "whitenoise.middleware.WhiteNoiseMiddleware",
    # CSRF Django — только админка (/py/); у форм сайта свой токен Laravel
    "savdex.csrf.SavdexCsrfMiddleware",
    # Сообщения «сохранено» живут в куке: таблицы сессий нет
    "django.contrib.messages.middleware.MessageMiddleware",
    # Кто открыл раздел админки на Django (вход — пропуском из Laravel)
    "savdex.adminpanel.AdminMiddleware",
    # Кто вошёл на сайт — по сессии Laravel, лениво (этап 3)
    "savdex.visitor.VisitorMiddleware",
    # Сессия Laravel, начатая страницей сайта, — сохранить (этап 5)
    "savdex.web.session.SessionMiddleware",
    # Домен мини-сайтов: сам сайт на поддомене, остальное — 404 (этап 5)
    "savdex.web.microsite.HostMiddleware",
]

MESSAGE_STORAGE = "django.contrib.messages.storage.cookie.CookieStorage"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "savdex" / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

# Проверки админки Django требуют промежуточных слоёв входа и сессий
# Django. Их здесь нет намеренно: вход — пропуском из Laravel, а
# request.user ставит savdex.adminpanel.AdminMiddleware
SILENCED_SYSTEM_CHECKS = ["admin.E408", "admin.E410"]

STATIC_URL = "/py/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

# Кука CSRF — только для адресов Django и со своим именем: у Laravel
# своя (XSRF-TOKEN), делить им нечего
CSRF_COOKIE_NAME = "savdex_py_csrf"
CSRF_COOKIE_PATH = "/py/"
CSRF_COOKIE_HTTPONLY = True
CSRF_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SAMESITE = "Lax"

ROOT_URLCONF = "savdex.urls"
WSGI_APPLICATION = "savdex.wsgi.application"

# ── Язык и время ────────────────────────────────────────────────────

LANGUAGE_CODE = "ru"

# То же, что App\Support\Business::DEFAULT_TIMEZONE. Расхождение
# сдвинуло бы границы суток в отчётах на пять часов
TIME_ZONE = os.environ.get("BUSINESS_TIMEZONE", "Asia/Tashkent")

USE_I18N = True
USE_TZ = True

# ── Пароли ──────────────────────────────────────────────────────────

# Laravel хранит пароли bcrypt (приведение 'password' => 'hashed'
# в App\Models\User, своего config/hashing.php в проекте нет — значит
# работает умолчание фреймворка). Перехешировать нечего: исходных
# паролей мы не знаем. Понадобится на этапе 5.
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.BCryptSHA256PasswordHasher",
    "django.contrib.auth.hashers.BCryptPasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
]

# ── Журнал ──────────────────────────────────────────────────────────


def _log_level() -> str:
    """
    Уровень журнала из LOG_LEVEL — той же переменной, что у Laravel.

    Соглашения у двух половин разные: Laravel пишет уровень строчными
    и знает восемь уровней PSR-3 («debug», «notice», «emergency»), а
    журнал Python — только пять и прописными. «debug» как есть ронял
    Django ещё на старте: «Unable to configure root logger». Нашлось
    первым же запуском Python-выгрузки из PHP, которая передаёт своё
    окружение целиком.
    """
    level = os.environ.get("LOG_LEVEL", "info").strip().lower()

    return {
        "debug": "DEBUG",
        "info": "INFO",
        "notice": "INFO",
        "warning": "WARNING",
        "error": "ERROR",
        "critical": "CRITICAL",
        "alert": "CRITICAL",
        "emergency": "CRITICAL",
    }.get(level, "INFO")


# В stderr (LOG_CHANNEL=stderr): всё — в журнале контейнера (docker logs),
# в одном потоке с Apache, и порядок событий не надо восстанавливать
# по двум разным местам
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"stderr": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["stderr"], "level": _log_level()},
    # httpx на уровне INFO пишет каждый запрос с полным адресом, а у
    # Telegram токен бота — в самом адресе (api.telegram.org/bot<токен>/…):
    # журнал контейнера собирал бы токен. Ошибки и предупреждения — пишутся
    "loggers": {
        "httpx": {"level": "WARNING"},
        "httpcore": {"level": "WARNING"},
    },
}
