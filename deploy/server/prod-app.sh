#!/bin/bash
#
# Сайт или админка (боевые, Uztelecom): запустить версию образа,
# дождаться /up; не поднялась — вернуть предыдущую и выйти с ошибкой.
#
#   SAVDEX_ROLE=web|admin DB_IP=… ADMIN_IP=… SITE_DOMAIN=… \
#       prod-app.sh <версия> [--migrate] [--password-stdin]
#
# --migrate (машина админки) — до перезапуска разовый запуск migrate:
#   схема, справочники, администратор — владельцем базы; больше нигде его
#   адреса (DB_URL) нет. Сайт и админка сами схему не
#   трогают (SAVDEX_MIGRATE=0), поэтому изменения базы должны быть
#   совместимы с предыдущей версией кода: какое-то время она работает
#   на машине сайта с новой схемой.
# --password-stdin (машина сайта) — первая строка ввода: пароль на весь
#   сайт (логин savdex), на время репетиции переезда; пустая — без пароля.
# LIANA_MCP_DOMAIN=… (машина сайта) — адрес шлюза ИИ-помощника Лианы
#   (docs/liana.md): Caddy пускает к нему только адреса Anthropic и
#   передаёт запрос на машину админки. Пусто — шлюза нет.
#
# Образ savdex:<версия> уже должен быть на машине: его собирает
# prod-build.sh на машине админки и присылает на машину сайта. Адрес
# базы (/opt/savdex/env/db.env) кладёт .github/workflows/prod.yml, а
# настройки приложения (app.env рядом) вписаны на самой машине
# (env-merge.sh, deploy/README.md).
set -euo pipefail

TAG=${1:?версия образа}
shift
ROLE=${SAVDEX_ROLE:?роль машины: web или admin}
APP_HOME=${SAVDEX_HOME:-/opt/savdex}
SRC=$APP_HOME/src
ENV_DIR=$APP_HOME/env
SITE_DOMAIN=${SITE_DOMAIN:-savdex.uz}
: "${DB_IP:?частный адрес машины базы}" "${ADMIN_IP:?частный адрес машины админки}"
AUTH_USER=savdex
KEEP_IMAGES=3
LIANA_MCP_DOMAIN=${LIANA_MCP_DOMAIN:-}
# С этих адресов Claude обращается к коннекторам — из облака Anthropic, а
# не с компьютера, где открыт (platform.claude.com/docs/en/api/ip-addresses,
# «Outbound IP addresses»; «без предупреждения не меняются»). Сменятся —
# поправить здесь
ANTHROPIC_IPS="160.79.104.0/21 153.61.208.0/20"

migrate=0
password_stdin=0
for arg in "$@"; do
    case "$arg" in
        --migrate) migrate=1 ;;
        --password-stdin) password_stdin=1 ;;
        *) echo "Неизвестный параметр: $arg" >&2; exit 1 ;;
    esac
done

# Адрес шлюза Лианы попадает в Caddyfile как есть — только имя хоста
if [ -n "$LIANA_MCP_DOMAIN" ]; then
    if ! [[ $LIANA_MCP_DOMAIN =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$ ]] \
        || [ "$LIANA_MCP_DOMAIN" = "$SITE_DOMAIN" ]; then
        echo "ОШИБКА: адрес шлюза Лианы (LIANA_MCP_DOMAIN) — не имя хоста или совпадает с адресом сайта." >&2
        exit 1
    fi
fi

case "$ROLE" in
    web) overlay=compose.web.yml ;;
    admin) overlay=compose.admin.yml ;;
    *) echo "Роль — web или admin, а не $ROLE" >&2; exit 1 ;;
esac

umask 077
mkdir -p "$ENV_DIR"

# Сигналы Healthchecks приложения (signals.env, compose.yml) — не
# обязательны: нет файла — пустой, иначе compose не поднимет контейнер
if [ ! -e "$ENV_DIR/signals.env" ]; then
    : > "$ENV_DIR/signals.env"
fi
# Отпечаток ключа шлюза Лианы (liana.env, compose.yml) — пишет prod.yml на
# машине админки из секрета; нет файла — пустой: шлюза нет (404)
if [ ! -e "$ENV_DIR/liana.env" ]; then
    : > "$ENV_DIR/liana.env"
fi

for file in db.env app.env; do
    if [ ! -s "$ENV_DIR/$file" ]; then
        echo "ОШИБКА: нет $ENV_DIR/$file — db.env присылает релиз (prod.yml), app.env — настройки приложения — заполняется на машине (deploy/README.md, «Боевые машины»)." >&2
        exit 1
    fi
done

# Машина сайта — без пароля владельца базы: он суперпользователь, а у
# сайта единственный внешний адрес. Схему меняет migrate на машине
# админки; сайту хватает роли Django (web-db.env, prod-db.sh)
if [ "$ROLE" = web ]; then
    if [ "$migrate" = 1 ]; then
        echo "ОШИБКА: --migrate — только на машине админки: у машины сайта нет пароля владельца базы." >&2
        exit 1
    fi
    # Адрес владельца бывает под тремя именами (settings.py)
    for file in db.env app.env; do
        if grep -q -E '^(DB_URL|DATABASE_URL|TARGET_DB_URL)=' "$ENV_DIR/$file"; then
            echo "ОШИБКА: в $ENV_DIR/$file на машине сайта — адрес базы с паролем владельца (DB_URL, DATABASE_URL или TARGET_DB_URL). Сайту — только web-db.env с машины базы (prod.yml)." >&2
            exit 1
        fi
    done
fi

# Машина админки: адрес владельца базы (DB_URL) — отдельным файлом, только
# разовому запуску migrate (compose.migrate.yml). Самой админке и фоновым
# задачам он не нужен: схему они не трогают (SAVDEX_MIGRATE=0) и работают
# ролью Django. db.env приходит с машины базы с обоими адресами при каждом
# релизе (prod.yml) и здесь делится
if [ "$ROLE" = admin ]; then
    if grep -q '^DB_URL=' "$ENV_DIR/db.env"; then
        grep '^DB_URL=' "$ENV_DIR/db.env" > "$ENV_DIR/owner.env"
        sed -i '/^DB_URL=/d' "$ENV_DIR/db.env"
    fi
    if [ "$migrate" = 1 ] && [ ! -s "$ENV_DIR/owner.env" ]; then
        echo "ОШИБКА: нет адреса владельца базы (DB_URL) — схему менять нечем. Его присылает prod.yml с машины базы." >&2
        exit 1
    fi
fi

if ! docker image inspect "savdex:$TAG" > /dev/null 2>&1; then
    echo "ОШИБКА: на машине нет образа savdex:$TAG — его присылает prod-build.sh с машины админки." >&2
    exit 1
fi

# Частный адрес этой машины
MY_IP=$(ip -4 route get 1.1.1.1 | awk '{for (i = 1; i < NF; i++) if ($i == "src") { print $(i + 1); exit }}')
if [ "$ROLE" = admin ] && [ "$MY_IP" != "$ADMIN_IP" ]; then
    echo "ОШИБКА: у машины админки адрес $MY_IP, а в GitHub (PROD_ADMIN_IP) — $ADMIN_IP: Caddy машины сайта её не найдёт." >&2
    exit 1
fi

# ── Переменные роли ────────────────────────────────────────────────
{
    echo "SAVDEX_HOME=$APP_HOME"
    echo "DB_IP=$DB_IP"
    echo "ADMIN_BIND=$MY_IP"
} > "$ENV_DIR/compose.env"

{
    echo "# Пишет prod-app.sh при каждой выкладке: роль машины $ROLE"
    echo "APP_URL=https://$SITE_DOMAIN"
    echo "DJANGO_ALLOWED_HOSTS=$SITE_DOMAIN,www.$SITE_DOMAIN,127.0.0.1,localhost"
    # Схему меняет только разовый запуск migrate (--migrate)
    echo "SAVDEX_MIGRATE=0"
    # Кэш — общий для сайта и админки, в общей папке на машине базы:
    # правку настроек в админке сайт видит сразу, курсы ЦБ из расписания —
    # тоже. Кэш в базе не годится: с ним выключены ограничения частоты
    echo "CACHE_STORE=file"
    echo "SAVDEX_CACHE_DIR=/var/data/storage/cache"
    # Адрес посетителя (savdex/audit.py) — из X-Forwarded-For. Присланный
    # посетителем Caddy отбрасывает и пишет свой, с его адресом; Apache в
    # контейнере дописывает справа того, от кого пришёл запрос, — сам Caddy.
    # До Django доходит «посетитель, Caddy»: своих прокси справа — два.
    # Другое число, оставшееся в app.env, эта строка перекрывает. Добавится прокси перед Caddy — поправить здесь
    echo "SAVDEX_PROXY_HOPS=2"
    # Заголовки края сети (CF-Connecting-IP) — не читать: Cloudflare
    # перед сайтом нет
    echo "SAVDEX_CLIENT_IP_HEADERS="
    if [ "$ROLE" = web ]; then
        # Только посетители: фоновые задачи — на машине админки, адреса
        # админки Caddy отдаёт туда же
        echo "SAVDEX_BACKGROUND=0"
        echo "PYTHON_ADMIN_WORKERS=0"
    else
        # Админка и фоновые задачи (расписание, перевод, письма, сверка).
        # Процесс сайта — один и маленький: на него приходят только /up и
        # проверка контейнера
        echo "PYTHON_WORKERS=1"
        echo "PYTHON_THREADS=2"
        echo "PYTHON_ADMIN_WORKERS=3"
        # Репетиция (адрес не savdex.uz): база — копия боевой, а ключи
        # почты, Telegram и ящика поддержки — настоящие. Фоновые задачи
        # разослали бы людям письма второй раз и забрали бы письма
        # поддержки из настоящего ящика — поэтому они выключены
        if [ "$SITE_DOMAIN" != savdex.uz ]; then
            echo "SAVDEX_BACKGROUND=0"
        fi
    fi
} > "$ENV_DIR/role.env"

if [ "$ROLE" = admin ] && [ "$SITE_DOMAIN" != savdex.uz ]; then
    echo "── Репетиция ($SITE_DOMAIN): фоновые задачи выключены"
fi

if [ "$ROLE" = web ]; then
    password=""
    if [ "$password_stdin" = 1 ]; then
        IFS= read -r password || true
    fi
    exec </dev/null
    if [ -n "$password" ]; then
        hash=$(printf '%s\n' "$password" | docker run --rm -i caddy:2.11.9@sha256:05d7be1eb161002c57802c6e55758fb833decec4de0ad085a91306d42c7dba41 caddy hash-password)
        printf 'basic_auth {\n\t%s %s\n}\n' "$AUTH_USER" "$hash" > "$ENV_DIR/auth.caddy"
        echo "── Сайт закрыт паролем (логин $AUTH_USER)"
    else
        : > "$ENV_DIR/auth.caddy"
    fi
    unset password

    # Тот же файл (не новый): Caddy в контейнере видит его через bind
    # mount, а замена файла переименованием осталась бы ему невидимой
    cat > "$ENV_DIR/Caddyfile" <<CADDY
# Пишет deploy/server/prod-app.sh при каждой выкладке — не править руками
{
	# Счётчики запросов и время ответа — для агента мониторинга
	# (deploy/monitoring/alloy/web.alloy)
	metrics
}

$SITE_DOMAIN {
	import /etc/caddy/auth.caddy
	encode zstd gzip

	# Предел тела запроса — на входе, до сайта (Т4). Чуть выше предела
	# Django (SAVDEX_MAX_REQUEST_MB, 128 МиБ; самая большая честная
	# загрузка — 5 файлов IT-задачи по 20 МБ). Caddy меряет само тело, а не
	# заявленный Content-Length: запрос «кусками» тоже обрывается — 413
	request_body {
		max_size 130MiB
	}

	# Cloudflare перед сайтом нет: его заголовки с адресом посетителя
	# ставить некому — пришедшие убираются. Адрес — в X-Forwarded-For,
	# его Caddy пишет сам
	request_header -CF-Connecting-IP
	request_header -True-Client-IP

	# Шлюз Лианы — не здесь: у него свой адрес, и пускают к нему только
	# адреса Anthropic (блок ниже, docs/liana.md)
	@liana path /py/liana /py/liana/*
	handle @liana {
		respond 404
	}

	# Админка — на своей машине (частная сеть). Остальное — сайт.
	# Пока приложение перезапускается (выкладка), его порт закрыт: Caddy
	# держит запрос до минуты и повторяет, а не отвечает посетителю 502
	@admin path /py/admin /py/admin/* /py/login /py/logout
	handle @admin {
		reverse_proxy $ADMIN_IP:10000 {
			lb_try_duration 60s
			lb_try_interval 500ms
		}
	}
	handle {
		reverse_proxy app:10000 {
			lb_try_duration 60s
			lb_try_interval 500ms
		}
	}

	log {
		output stdout
		format console
	}
}

# Цифры Caddy — агенту мониторинга этой же машины: порт 9180 опубликован
# только на 127.0.0.1 (compose.web.yml), снаружи его не видно
http://:9180 {
	metrics
}
CADDY
    if [ "$SITE_DOMAIN" = savdex.uz ]; then
        cat >> "$ENV_DIR/Caddyfile" <<'CADDY'

www.savdex.uz {
	redir https://savdex.uz{uri} permanent
}

# Маркетплейс (ТЗ 18.11) — свой адрес. Пока он не запущен на боевом
# (страницы /market отвечают 404), адрес ведёт на главную: иначе по нему
# открылась бы копия сайта, а поисковики увидели бы дубль. Сертификат
# Caddy получает уже сейчас. Запуск — здесь reverse_proxy на сайт, как у
# savdex.uz, адрес — в DJANGO_ALLOWED_HOSTS и MARKET_DOMAIN
market.savdex.uz {
	redir https://savdex.uz{uri} temporary
}
CADDY
    fi
    if [ -n "$LIANA_MCP_DOMAIN" ]; then
        cat >> "$ENV_DIR/Caddyfile" <<CADDY

# Шлюз ИИ-помощника Лианы (docs/liana.md). Пускает только адреса Anthropic
# и только к самому шлюзу, остальным — 403. Ключ проверяет сам шлюз на
# машине админки (отпечаток — liana.env). Хост — адрес сайта: его знает
# Django (DJANGO_ALLOWED_HOSTS)
$LIANA_MCP_DOMAIN {
	request_header -CF-Connecting-IP
	request_header -True-Client-IP

	# Тело запроса — до 64 КиБ, как у самого шлюза
	request_body {
		max_size 64KiB
	}

	@anthropic {
		remote_ip $ANTHROPIC_IPS
		path /py/liana/mcp
	}
	handle @anthropic {
		reverse_proxy $ADMIN_IP:10000 {
			header_up Host $SITE_DOMAIN
			lb_try_duration 60s
			lb_try_interval 500ms
		}
	}
	handle {
		respond 403
	}

	log {
		output stdout
		format console
	}
}
CADDY
    fi
    chmod 644 "$ENV_DIR/Caddyfile" "$ENV_DIR/auth.caddy"
else
    exec </dev/null
fi

compose() {
    SAVDEX_TAG="$1" docker compose -f "$SRC/deploy/prod/app/compose.yml" \
        -f "$SRC/deploy/prod/app/$overlay" --env-file "$ENV_DIR/compose.env" "${@:2}"
}

# То же с адресом владельца базы — только для разового migrate
compose_owner() {
    SAVDEX_TAG="$1" docker compose -f "$SRC/deploy/prod/app/compose.yml" \
        -f "$SRC/deploy/prod/app/$overlay" -f "$SRC/deploy/prod/app/compose.migrate.yml" \
        --env-file "$ENV_DIR/compose.env" "${@:2}"
}

wait_healthy() {
    local container status
    container=$(compose "$1" ps -q app)
    for _ in $(seq 1 "${DEPLOY_WAIT_TRIES:-40}"); do
        status=$(docker inspect -f '{{.State.Health.Status}}' "$container" 2>/dev/null || echo missing)
        case "$status" in
            healthy) return 0 ;;
            unhealthy|missing) return 1 ;;
        esac
        sleep 10
    done
    return 1
}

# Журнал Actions публичный: из строк журнала убираются пароли в адресах
# (postgresql://user:pass@), значения ключей и токенов, длинные секреты,
# почты и телефоны (база может быть копией боевой), строка «Пароль» из
# manage.py admin
redact() {
    sed -E \
        -e 's/(\|[[:space:]]*Пароль[[:space:]]*\|[[:space:]]*)[^|]*[^|[:space:]]/\1[скрыто]/g' \
        -e 's#(://)[^/@[:space:]]+@#\1[скрыто]@#g' \
        -e 's/(Bearer|Basic)[[:space:]]+[[:alnum:]._~+\/=-]+/\1 [скрыто]/g' \
        -e 's/((key|token|secret|passw[a-z]*|pwd|auth[a-z]*|signature|dsn)[[:alnum:]_-]*[\x22\x27]?[[:space:]]*[:=][[:space:]]*[\x22\x27]?)[^[:space:]\x22\x27,;&]+/\1[скрыто]/Ig' \
        -e 's/[0-9]{6,}:[[:alnum:]_-]{30,}/[токен]/g' \
        -e 's/[[:alnum:]+\/_-]{32,}={0,2}/[скрыто]/g' \
        -e 's/[[:alnum:]._%+-]+@[[:alnum:].-]+\.[[:alpha:]]{2,}/[почта]/g' \
        -e 's/\+?[0-9][0-9 ()-]{7,}[0-9]/[номер]/g'
}

previous=$(cat "$APP_HOME/current-tag" 2>/dev/null || true)

if [ "$migrate" = 1 ]; then
    echo "── Схема базы: savdex:$TAG migrate"
    if ! compose_owner "$TAG" run --rm --no-deps -T app migrate 2>&1 | redact; then
        echo "ОШИБКА: миграция не прошла — версия не выкладывается." >&2
        exit 1
    fi
fi

echo "── Запуск savdex:$TAG ($ROLE)"
compose "$TAG" up -d --remove-orphans
if [ "$ROLE" = web ]; then
    compose "$TAG" exec -T caddy caddy reload --config /etc/caddy/Caddyfile > /dev/null
fi

if wait_healthy "$TAG"; then
    echo "$TAG" > "$APP_HOME/current-tag"
    echo "$(date -Iseconds) $TAG" >> "$APP_HOME/releases.log"
    echo "── Готово: $ROLE работает на $TAG"
else
    echo "ОШИБКА: savdex:$TAG не поднялся ($ROLE). Последние строки журнала:" >&2
    compose "$TAG" logs --tail 80 app 2>&1 | redact >&2 || true
    if [ -n "$previous" ] && [ "$previous" != "$TAG" ]; then
        echo "── Возврат на $previous" >&2
        compose "$previous" up -d --remove-orphans
        wait_healthy "$previous" || echo "ВНИМАНИЕ: и предыдущая версия не поднялась" >&2
    fi
    exit 1
fi

# ── Уборка: текущая, предыдущая и ещё одна версия ───────────────────
docker image ls savdex --format '{{.Tag}}' \
    | grep -v -x -e "$TAG" -e "${previous:-$TAG}" \
    | tail -n +"$((KEEP_IMAGES - 1))" \
    | xargs -r -I{} docker image rm "savdex:{}" >/dev/null 2>&1 || true
# Образ того же коммита, собранный раньше, остаётся без имени — его тоже
docker image prune -f > /dev/null 2>&1 || true
