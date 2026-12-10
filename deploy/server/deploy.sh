#!/bin/bash
#
# Выкладка на тестовый сервер: собрать образ из кода, который лежит в
# /opt/savdex/src (его заранее переключает на нужный коммит
# .github/workflows/staging.yml), запустить, дождаться /up.
# Не поднялся — вернуть предыдущую версию и выйти с ошибкой.
#
#   deploy.sh [--password-stdin]
#
# Переменные:
#   SITE_DOMAIN — адрес тестового сайта (по умолчанию staging.savdex.uz);
#   MARKET_DOMAIN — адрес маркетплейса на нём (по умолчанию market.<SITE_DOMAIN>);
#   с --password-stdin первая строка ввода — пароль на сайт (логин savdex).
#
# Запускается от пользователя deploy (группа docker). Пароли базы и
# APP_KEY создаются здесь при первой выкладке и с машины не уходят:
# /opt/savdex/env, права 700/600.
set -euo pipefail

APP_HOME=${SAVDEX_HOME:-/opt/savdex}
SRC=$APP_HOME/src
ENV_DIR=$APP_HOME/env
COMPOSE_FILE=$SRC/deploy/staging/compose.yml
SITE_DOMAIN=${SITE_DOMAIN:-staging.savdex.uz}
MARKET_DOMAIN=${MARKET_DOMAIN:-market.$SITE_DOMAIN}
AUTH_USER=savdex
KEEP_IMAGES=3

umask 077
mkdir -p "$ENV_DIR"

# KEY=VALUE в файле: заменить строку или дописать
set_var() {
    local file="$1" key="$2" value="$3"
    if grep -q "^${key}=" "$file" 2>/dev/null; then
        sed -i "s|^${key}=.*|${key}=${value}|" "$file"
    else
        printf '%s=%s\n' "$key" "$value" >> "$file"
    fi
}

secret() { openssl rand -hex 24; }

# Журнал Actions публичный: из строк журнала убираются пароли в адресах
# (postgresql://user:pass@), значения ключей и токенов, длинные секреты,
# почты и телефоны (база может быть копией боевой)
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

# ── Ключи и пароли: создаются один раз ─────────────────────────────
if [ ! -s "$ENV_DIR/compose.env" ]; then
    {
        echo "# Создано deploy.sh $(date -Iseconds). Пароли — только на этой машине."
        echo "SAVDEX_HOME=$APP_HOME"
        echo "POSTGRES_PASSWORD=$(secret)"
        echo "DJANGO_DB_PASSWORD=$(secret)"
    } > "$ENV_DIR/compose.env"
fi
set_var "$ENV_DIR/compose.env" SITE_DOMAIN "$SITE_DOMAIN"
set_var "$ENV_DIR/compose.env" MARKET_DOMAIN "$MARKET_DOMAIN"

# shellcheck disable=SC1091
. "$ENV_DIR/compose.env"

if [ ! -s "$ENV_DIR/app.env" ]; then
    {
        echo "# Создано deploy.sh $(date -Iseconds). Переменные приложения тестового сервера."
        echo "APP_ENV=staging"
        echo "APP_KEY=base64:$(openssl rand -base64 32)"
        echo "DB_CONNECTION=pgsql"
        # Владелец базы — для схемы при запуске (docker/entrypoint.sh),
        # роль Django — для самого сайта
        echo "DB_URL=postgresql://savdex:${POSTGRES_PASSWORD}@db:5432/savdex"
        echo "DJANGO_DATABASE_URL=postgresql://savdex_django:${DJANGO_DB_PASSWORD}@db:5432/savdex"
        echo "CACHE_STORE=file"
        echo "LOG_CHANNEL=stderr"
        # Письма не уходят наружу, а пишутся в журнал
        echo "MAIL_MAILER=log"
    } > "$ENV_DIR/app.env"
fi
set_var "$ENV_DIR/app.env" APP_URL "https://$SITE_DOMAIN"
set_var "$ENV_DIR/app.env" DJANGO_ALLOWED_HOSTS "$SITE_DOMAIN,$MARKET_DOMAIN,127.0.0.1,localhost"
# Маркетплейс (ТЗ 18.11): по этому адресу сайт узнаёт поддомен маркетплейса
set_var "$ENV_DIR/app.env" MARKET_DOMAIN "$MARKET_DOMAIN"
# Cloudflare перед тестовым нет: адрес посетителя — только из
# X-Forwarded-For, который Caddy пишет сам (python/savdex/audit.py)
set_var "$ENV_DIR/app.env" SAVDEX_CLIENT_IP_HEADERS ""

# ── Пароль на сайт ─────────────────────────────────────────────────
if [ "${1:-}" = "--password-stdin" ]; then
    IFS= read -r password || true
    # Остальным командам ввод не нужен — и случайно не достанется
    exec </dev/null
    if [ -n "$password" ]; then
        hash=$(printf '%s\n' "$password" | docker run --rm -i caddy:2.11.9@sha256:05d7be1eb161002c57802c6e55758fb833decec4de0ad085a91306d42c7dba41 caddy hash-password)
        printf 'basic_auth {\n\t%s %s\n}\n' "$AUTH_USER" "$hash" > "$ENV_DIR/auth.caddy"
    fi
    unset password
fi
if [ ! -s "$ENV_DIR/auth.caddy" ]; then
    echo "ОШИБКА: нет пароля на тестовый сайт — задайте секрет STAGING_PASSWORD в GitHub." >&2
    exit 1
fi
# Caddy в контейнере читает файл не от deploy
chmod 644 "$ENV_DIR/auth.caddy"
# Сайт превью ветки — сюда его кладёт preview.sh. Каталог — до запуска
# Caddy: иначе Docker создаст его сам, от root, и deploy писать не сможет
mkdir -p "$ENV_DIR/sites"

# Caddyfile тестового — копия из кода, переписанная на месте. Файл, а не
# каталог, Docker подключает в контейнер по самому файлу: git при
# переключении коммита кладёт на его место новый, а Caddy в контейнере так
# и видел бы старый (`up -d` его не пересоздаёт) — правки Caddyfile не
# доезжали. Здесь файл тот же, меняется только содержимое; Caddy
# перечитывает его ниже (caddy reload), без остановки — как на боевом
# (prod-app.sh). До `up -d`: иначе Docker создаст на этом месте каталог
cat "$SRC/deploy/staging/Caddyfile" > "$ENV_DIR/Caddyfile"
chmod 644 "$ENV_DIR/Caddyfile"

# ── Сборка ─────────────────────────────────────────────────────────
sha=$(git -C "$SRC" rev-parse HEAD)
tag=${sha:0:12}
echo "── Сборка образа savdex:$tag"
# Одна сборка за раз: превью ветки (preview.sh) собирается на этой же
# машине, а две сборки сразу не помещаются в память
flock "$APP_HOME/build.lock" env DOCKER_BUILDKIT=1 docker build --pull -t "savdex:$tag" "$SRC"

compose() {
    SAVDEX_TAG="$1" docker compose -f "$COMPOSE_FILE" --env-file "$ENV_DIR/compose.env" "${@:2}"
}

wait_healthy() {
    local container status
    container=$(compose "$1" ps -q app)
    for _ in $(seq 1 "${DEPLOY_WAIT_TRIES:-60}"); do
        status=$(docker inspect -f '{{.State.Health.Status}}' "$container" 2>/dev/null || echo missing)
        case "$status" in
            healthy) return 0 ;;
            unhealthy|missing) return 1 ;;
        esac
        sleep 10
    done
    return 1
}

previous=$(cat "$APP_HOME/current-tag" 2>/dev/null || true)

echo "── Запуск savdex:$tag"
compose "$tag" up -d --remove-orphans

if wait_healthy "$tag"; then
    echo "$tag" > "$APP_HOME/current-tag"
    echo "$(date -Iseconds) $tag $sha" >> "$APP_HOME/releases.log"
    # Новый Caddyfile — в работающий Caddy. Не принял — остаётся прежний,
    # сайт работает; выкладка красная, чтобы это заметили
    if ! out=$(compose "$tag" exec -T caddy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile 2>&1); then
        printf '%s\n' "$out" >&2
        echo "ОШИБКА: Caddy не принял новый Caddyfile — работает прежний" >&2
        exit 1
    fi
    echo "── Готово: https://$SITE_DOMAIN работает на $tag"
else
    echo "ОШИБКА: savdex:$tag не поднялся. Последние строки журнала:" >&2
    compose "$tag" logs --tail 80 app 2>&1 | redact >&2 || true
    if [ -n "$previous" ] && [ "$previous" != "$tag" ]; then
        echo "── Возврат на $previous" >&2
        compose "$previous" up -d --remove-orphans
        wait_healthy "$previous" || echo "ВНИМАНИЕ: и предыдущая версия не поднялась" >&2
    fi
    exit 1
fi

# ── Уборка: текущая, предыдущая и ещё одна версия; кэш сборки — неделя ──
# docker image ls — от новых к старым
docker image ls savdex --format '{{.Tag}}' \
    | grep -v -x -e "$tag" -e "${previous:-$tag}" \
    | tail -n +"$((KEEP_IMAGES - 1))" \
    | xargs -r -I{} docker image rm "savdex:{}" >/dev/null 2>&1 || true
docker builder prune -f --filter until=168h >/dev/null 2>&1 || true
