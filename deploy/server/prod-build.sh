#!/bin/bash
#
# Машина админки (боевая, Uztelecom): собрать образ из кода в
# /opt/savdex/src и отправить его на машину сайта по частной сети.
#
#   WEB_IP=… [SAVDEX_SHA=…] prod-build.sh
#
# SAVDEX_SHA — полный хеш коммита релиза (его выбрал и проверил prod.yml):
# в каталоге кода другой коммит — сборки нет.
#
# Образ собирается здесь всегда, даже если savdex:<версия> на машине уже
# есть: релиз — это то, что собрано из коммита основной ветки на этой
# машине, а не образ, который откуда-то взялся под тем же именем. Тот же
# коммит второй раз собирается из кэша — за секунды.
#
# Собирается здесь, а не на машине сайта: сборка несколько минут занимает
# оба ядра, и сайт бы на это время тормозил. На машине сайта ключ этой
# машины может только загрузить образ (docker load) — так его вписывает
# .github/workflows/prod.yml.
set -euo pipefail

APP_HOME=${SAVDEX_HOME:-/opt/savdex}
SRC=$APP_HOME/src
: "${WEB_IP:?частный адрес машины сайта}"

sha=$(git -C "$SRC" rev-parse HEAD)
tag=${sha:0:12}
if [ -n "${SAVDEX_SHA:-}" ] && [ "$sha" != "$SAVDEX_SHA" ]; then
    echo "ОШИБКА: в $SRC коммит $sha, а релиз — $SAVDEX_SHA. Образ не собран." >&2
    exit 1
fi

# Файлы образа — из самого коммита (git archive), а не из каталога кода: в
# нём могло остаться лишнее. Каталог — открытым на чтение (umask 022):
# образ копирует файлы с их правами, а сайт работает от www-data
umask 022
context=$(mktemp -d)
trap 'rm -rf "$context"' EXIT
git -C "$SRC" archive --format=tar "$sha" | tar -x -C "$context"

echo "── Сборка образа savdex:$tag"
DOCKER_BUILDKIT=1 docker build --pull -t "savdex:$tag" "$context"

echo "── Образ — на машину сайта ($WEB_IP)"
docker save "savdex:$tag" \
    | ssh -i ~/.ssh/ship_to_web -o IdentitiesOnly=yes -o BatchMode=yes \
        -o StrictHostKeyChecking=yes "deploy@$WEB_IP"

docker builder prune -f --filter until=168h > /dev/null 2>&1 || true
echo "── Готово: savdex:$tag на машинах админки и сайта"
