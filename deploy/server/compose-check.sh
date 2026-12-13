#!/usr/bin/env bash
# Проверка compose-файлов боевых машин до выкладки — в CI
# (.github/workflows/docker.yml).
#
# Настройки контейнера складываются из нескольких env-файлов и дополнений
# к compose.yml, и важен их порядок. Здесь их сливает сам Docker Compose —
# теми же файлами, что prod-app.sh, — на выдуманных значениях:
#
# - адрес владельца базы (DB_URL) есть только у разового migrate, у сайта
#   и админки — нет;
# - дополнение для migrate не теряет остальные настройки;
# - число прокси — из role.env, а не то, что осталось в app.env.
#
# Значения не печатаются — только имена. Нужны docker compose и python3,
# контейнеры не запускаются. Запуск: deploy/server/compose-check.sh
set -euo pipefail

SRC=$(cd "$(dirname "$0")/../.." && pwd)
APP="$SRC/deploy/prod/app"
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
mkdir "$WORK/env"

# Число прокси — та строка, которую пишет сама выкладка
hops=$(sed -n 's/^ *echo "\(SAVDEX_PROXY_HOPS=[0-9]*\)"$/\1/p' "$SRC/deploy/server/prod-app.sh")
if [ -z "$hops" ]; then
    echo "ОШИБКА: SAVDEX_PROXY_HOPS не найден — изменился prod-app.sh?" >&2
    exit 1
fi

echo "DJANGO_DATABASE_URL=postgres://django:x@db.invalid/check" > "$WORK/env/db.env"
echo "DB_URL=postgres://owner:x@db.invalid/check" > "$WORK/env/owner.env"
printf '%s\n' "APP_KEY=check" "SAVDEX_PROXY_HOPS=3" > "$WORK/env/app.env"
echo "MARKET_HC_PING_PAYMENTS=https://ping.invalid/check" > "$WORK/env/signals.env"
echo "LIANA_MCP_KEY_SHA256=$(printf '0%.0s' {1..64})" > "$WORK/env/liana.env"
echo "$hops" > "$WORK/env/role.env"
printf '%s\n' "SAVDEX_HOME=$WORK" "DB_IP=192.0.2.1" "ADMIN_BIND=192.0.2.2" > "$WORK/env/compose.env"

# check <название> <есть|нет: DB_URL> <дополнения к compose.yml>…
check() {
    local name="$1" owner="$2" file files=(-f "$APP/compose.yml")
    shift 2
    for file in "$@"; do files+=(-f "$APP/$file"); done
    echo "── docker compose config: $name"
    SAVDEX_TAG=check docker compose "${files[@]}" --env-file "$WORK/env/compose.env" \
        config --format json > "$WORK/config.json"
    python3 - "$WORK/config.json" "$owner" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as f:
    env = json.load(f)["services"]["app"].get("environment") or {}

errors = [
    f"нет {name}"
    for name in ("DJANGO_DATABASE_URL", "APP_KEY", "MARKET_HC_PING_PAYMENTS", "LIANA_MCP_KEY_SHA256")
    if not env.get(name)
]
if bool(env.get("DB_URL")) != (sys.argv[2] == "есть"):
    errors.append(f"DB_URL: должно быть «{sys.argv[2]}»")
if env.get("SAVDEX_PROXY_HOPS") != "2":
    errors.append("SAVDEX_PROXY_HOPS — не 2")
if errors:
    sys.exit("ОШИБКА: " + "; ".join(errors))
PY
}

check "сайт" нет compose.web.yml
check "админка" нет compose.admin.yml
check "админка, разовый migrate" есть compose.admin.yml compose.migrate.yml
