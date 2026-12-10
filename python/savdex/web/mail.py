"""
Письма площадки со стороны Django — как уведомления Laravel (MailMessage
в оформлении по умолчанию) и почтовик из MAIL_* (этап 5, шаг 45).

Оформление — снимок того, что собирал Laravel, на каждом языке площадки:
mail_templates/<письмо>.<язык>.subject|html|txt (ru, en, uz, tr, zh) с
метками __LANG__, __APP_URL__, __URL__ (в HTML — экранированный,
__URL_HTML__), __CODE__, __YEAR__. Разметка у языков одна, разнится
только текст. Язык письма — язык страницы, где его запросили
(ctx.locale: префикс адреса, затем users.locale, затем сессия);
неизвестный язык или письмо без перевода — русское (locales.DEFAULT).

Почтовик — MAIL_MAILER, как config/mail.php:
- smtp: MAIL_HOST, MAIL_PORT, MAIL_USERNAME, MAIL_PASSWORD; порт 465 или
  MAIL_SCHEME=smtps — сразу TLS, иначе STARTTLS, как у Symfony Mailer;
- log: письмо целиком — в файл MAIL_LOG_PATH (по умолчанию
  storage/logs/python-mail.log), как log-почтовик Laravel;
- прочее (array) — никуда.

У рассылки потенциальным клиентам свой почтовик — те же настройки с
приставкой PROSPECT_MAIL_ (prefix в send и configured), чтобы «холодные»
письма не шли через сервис писем сайта (savdex/crm/prospects.py).

Сбой отправки пишется в журнал и не роняет запрос — как
User::sendEmailVerificationNotification.
"""

from __future__ import annotations

import html
import logging
import os
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from email.utils import formataddr
from pathlib import Path

from django.conf import settings
from django.core.mail import EmailMultiAlternatives, get_connection

from savdex.masking import masked
from savdex.web import locales

log = logging.getLogger("savdex.mail")

_TEMPLATES = Path(__file__).with_name("mail_templates")
_PARTS = ("subject", "html", "txt")
_MARK = re.compile(r"__([A-Z][A-Z_]*[A-Z])__")


def language(*candidates: object) -> str:
    """Первый язык площадки среди кандидатов (язык страницы, users.locale…), иначе ru."""
    for candidate in candidates:
        if locales.supports(candidate):
            return str(candidate)

    return locales.DEFAULT


def _template_language(name: str, lang: str) -> str:
    """Язык, на котором письмо есть целиком; нет перевода — русский."""
    if all((_TEMPLATES / f"{name}.{lang}.{ext}").is_file() for ext in _PARTS):
        return lang

    return locales.DEFAULT


def render(
    name: str,
    *,
    url: str,
    app_url: str,
    lang: str | None,
    code: str = "",
    fields: Mapping[str, str] | None = None,
    html_fields: Mapping[str, str] | None = None,
) -> tuple[str, str, str]:
    """
    Тема, HTML и текст письма на языке lang (неизвестный — русский).

    fields — свои метки письма: __ИМЯ__ в теме и тексте, в HTML —
    экранированное значение (__ИМЯ_HTML__ и __ИМЯ__). html_fields —
    готовая разметка, только для HTML; в тексте и теме — fields с тем же
    именем. Подстановка в один проход: метка внутри подставленного
    значения (текст отзыва «__URL__») так и остаётся текстом.
    """
    lang = _template_language(name, language(lang))
    builtin = {
        "URL": url,
        "URL_HTML": html.escape(url, quote=True),
        "APP_URL": app_url,
        "CODE": code,
        "YEAR": str(datetime.now(UTC).year),
        "LANG": lang,
    }
    plain = {**builtin, **(fields or {})}
    marked = {
        **{key: html.escape(value, quote=True) for key, value in (fields or {}).items()},
        **{f"{key}_HTML": html.escape(value, quote=True) for key, value in (fields or {}).items()},
        **builtin,
        **(html_fields or {}),
    }

    def fill(text: str, values: Mapping[str, str]) -> str:
        return _MARK.sub(lambda m: values.get(m.group(1), m.group(0)), text)

    subject, body_html, body_text = (
        fill(
            (_TEMPLATES / f"{name}.{lang}.{ext}").read_text(encoding="utf-8"),
            marked if ext == "html" else plain,
        )
        for ext in _PARTS
    )

    return subject, body_html, body_text


def _env(prefix: str, name: str) -> str | None:
    """Настройка почтовика: MAIL_HOST или, у своего почтовика, PROSPECT_MAIL_HOST."""
    return os.environ.get(f"{prefix}_{name}") or None


def _sender(prefix: str = "MAIL") -> str:
    address = _env(prefix, "FROM_ADDRESS") or "hello@example.com"
    name = _env(prefix, "FROM_NAME") or os.environ.get("APP_NAME") or "SAVDEX"

    return formataddr((name, address))


def sender_address(prefix: str = "MAIL") -> str:
    """Адрес «От кого» — его человек добавляет в белый список почты."""
    return _env(prefix, "FROM_ADDRESS") or "hello@example.com"


def _log_path(prefix: str = "MAIL") -> Path:
    configured = _env(prefix, "LOG_PATH") or os.environ.get("MAIL_LOG_PATH")

    if configured:
        return Path(configured)

    return Path(settings.LARAVEL_ROOT) / "storage/logs/python-mail.log"


_URL = re.compile(r"https?://[^\s<>\"']+")


def paragraphs(text: str) -> str:
    """Текст письма → абзацы HTML: экранирование, ссылки, переносы строк."""
    blocks = [b.strip() for b in re.split(r"\n\s*\n", text.replace("\r\n", "\n")) if b.strip()]
    out = []

    for block in blocks:
        escaped = html.escape(block)
        linked = _URL.sub(lambda m: f'<a href="{m.group(0)}">{m.group(0)}</a>', escaped)
        out.append(
            '<p style="margin:0 0 14px;font-size:15px;line-height:1.55;color:#1f2937;">'
            + linked.replace("\n", "<br>")
            + "</p>"
        )

    return "".join(out)


def mailer(prefix: str = "MAIL") -> str:
    """smtp, log или прочее (никуда); не задан — log, как у Laravel."""
    return _env(prefix, "MAILER") or "log"


def configured(prefix: str = "MAIL") -> bool:
    """Письма уходят по-настоящему: почтовик — SMTP, а не файл журнала."""
    return mailer(prefix) == "smtp"


#: Китайские почтовые ящики (ТЗ: китайцы не проходят регистрацию). Gmail в
#: Китае закрыт, там почта на qq.com, 163.com и т. п., а они жёстко режут
#: письма из-за рубежа. Если задан свой почтовик CN_MAIL_* (сервис с
#: хорошей доставкой в Китай), письма на эти адреса идут через него
CN_DOMAINS = frozenset(
    {
        "qq.com", "vip.qq.com", "foxmail.com", "163.com", "126.com", "yeah.net",
        "vip.163.com", "vip.126.com", "188.com", "sina.com", "sina.cn", "sohu.com",
        "aliyun.com", "139.com", "189.cn", "wo.cn", "tom.com", "21cn.com",
    }
)  # fmt: skip


def is_chinese_mailbox(address: str) -> bool:
    """Ящик у китайского почтовика: qq.com, 163.com, 126.com…"""
    return address.rsplit("@", 1)[-1].strip().lower() in CN_DOMAINS


#: Зоны, писем в которые не бывает (RFC 2606): демо-учётки тестового
#: сервера (savdex/demo.py — demo.savdex.test)
UNDELIVERABLE_ZONES = (".test", ".example", ".invalid", ".localhost")


def undeliverable(address: str) -> bool:
    """Адрес в зоне, куда почта не доходит никогда."""
    domain = address.rsplit("@", 1)[-1].strip().lower().rstrip(".")

    return ("." + domain).endswith(UNDELIVERABLE_ZONES)


def _routes(to: str, prefix: str) -> list[str]:
    """
    Через чьи почтовики слать: на китайский ящик — сначала CN_MAIL_* (если
    задан), затем обычный; не дошло через первый — пробуем второй.
    """
    if prefix == "MAIL" and is_chinese_mailbox(to) and configured("CN_MAIL"):
        return ["CN_MAIL", "MAIL"]

    return [prefix]


def send(
    to: str,
    subject: str,
    body_html: str,
    body_text: str,
    *,
    reply_to: str | None = None,
    headers: Mapping[str, str] | None = None,
    prefix: str = "MAIL",
    sender: str | None = None,
) -> bool:
    """
    Отправить письмо (текст и HTML); сбой — в журнал, False. reply_to —
    куда уходит ответ (рассылка отдела продаж — на почту сотрудника),
    headers — свои заголовки (List-Unsubscribe). prefix — чей почтовик:
    MAIL_* — письма сайта, PROSPECT_MAIL_* — рассылка потенциальным
    клиентам со своего ящика (savdex/crm/prospects.py). sender — свой
    «От кого» («Поддержка <support@…>»), иначе — из настроек почтовика.

    Адрес, куда почта не доходит (undeliverable), через SMTP не шлётся:
    почтовик вернул бы письмо недоставленным, а частые отказы портят
    репутацию отправителя. Считается отправленным — иначе рассылка
    повторяла бы его каждый проход.
    """
    if undeliverable(to) and mailer(prefix) == "smtp":
        log.info("Письмо на %s не отправляется: адрес-заглушка", masked(to))

        return True

    return any(
        _send_via(route, to, subject, body_html, body_text, reply_to, headers, sender)
        for route in _routes(to, prefix)
    )


def _send_via(
    prefix: str,
    to: str,
    subject: str,
    body_html: str,
    body_text: str,
    reply_to: str | None,
    headers: Mapping[str, str] | None,
    sender: str | None,
) -> bool:
    """Одна попытка через почтовик prefix; сбой — в журнал, False."""
    message = EmailMultiAlternatives(
        subject,
        body_text,
        sender or _sender(prefix),
        [to],
        reply_to=[reply_to] if reply_to else None,
        headers=dict(headers or {}),
    )
    message.attach_alternative(body_html, "text/html")
    kind = mailer(prefix)

    try:
        if kind == "smtp":
            port = int(_env(prefix, "PORT") or 587)
            implicit = _env(prefix, "SCHEME") == "smtps" or port == 465
            connection = get_connection(
                "django.core.mail.backends.smtp.EmailBackend",
                host=_env(prefix, "HOST") or "127.0.0.1",
                port=port,
                username=_env(prefix, "USERNAME"),
                password=_env(prefix, "PASSWORD"),
                use_ssl=implicit,
                use_tls=not implicit,
                timeout=int(_env(prefix, "TIMEOUT") or 30),
            )
            connection.send_messages([message])
        elif kind == "log":
            path = _log_path(prefix)
            path.parent.mkdir(parents=True, exist_ok=True)

            with path.open("a", encoding="utf-8") as handle:
                handle.write(message.message().as_string() + "\n")
    except Exception as error:
        # Без трассировки: почтовик повторяет в тексте ошибки адрес получателя
        log.error(
            "Письмо на %s не отправлено (%s): %s: %s",
            masked(to),
            prefix,
            type(error).__name__,
            masked(error),
        )

        return False

    return True
