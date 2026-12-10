# Резервные копии

## Что копируется и где лежит

Копии снимает машина базы ([deploy/server/backup.sh](../deploy/server/backup.sh),
cron, [deploy/README.md](../deploy/README.md)) и кладёт в хранилище S3
Uztelecom (Ташкент):

| Что | Где | Сколько хранится |
|---|---|---|
| База — каждую ночь в 03:40 по Ташкенту, `pg_dump` (только чтение, сайт работает как обычно) + gpg паролем `BACKUP_PASSPHRASE` | `uz/db/savdex-ГГГГ-ММ-ДД.dump.gpg`; три последние — ещё и в `/opt/savdex/backup` на машине | 90 дней |
| База — перед каждым релизом на боевые машины, до изменения схемы (`backup.sh db release`) | `uz/db/savdex-ГГГГ-ММ-ДД-ЧЧММ-release.dump.gpg`; ночную копию не заменяет | 90 дней |
| Загруженные файлы — каждый час, только новые и изменённые, зашифрованы rclone crypt тем же паролем | `uz/files/` | всё, что когда-либо было загружено (удалённые с сайта файлы в копии остаются) |

Не снялась копия файлов — тревога в Telegram сразу с причиной (проверка
`savdex-files-backup` в Healthchecks): «хранилище недоступно», «не
принимает ключи», «переполнено», «на машине кончилось место», «файл
менялся, пока копировался» — и сколько свободно на диске. Имён файлов в
сигнале нет: в них бывают данные людей. Весь вывод rclone — в
`/opt/savdex/backup/backup.log` на машине базы. Сбой один раз и
следующий час прошёл — копия догнала сама: она копирует всё, чего ещё
нет в хранилище.

### Проверка восстановления — каждое утро

Копия, из которой ни разу не поднимались, — ещё не копия. Каждое утро в
05:10, после ночной копии, машина базы проверяет её так, как
восстанавливали бы при аварии (`backup.sh check`):

1. **База:** последняя ночная копия — из хранилища (не с диска машины),
   не старше 26 часов; расшифровка паролем `BACKUP_PASSPHRASE`; загрузка
   во временную пустую PostgreSQL 18 — без сети, только на этой машине;
   таблиц не меньше 20, а в `users`, `companies` и `listings` — не
   меньше 90% строк боевой базы. Маркетплейс (`market_products`,
   `market_orders`, `market_ledger`): в копии — все строки, созданные
   раньше копии (с запасом 30 минут); сайт их не удаляет, журнал денег
   только дописывается. Пока на боевом таких строк нет — таблица не
   проверяется.
2. **Файлы:** 20 случайных файлов старше двух часов — из копии,
   расшифровкой, побайтно с оригиналами в общей папке.

Временная база и расшифрованная копия удаляются сразу, при любом исходе:
данные с машины не уходят. Итог — одной строкой в
`/opt/savdex/backup/backup.log` и в Healthchecks (проверка
`savdex-restore-check`, [docs/monitoring.md](monitoring.md)): что не так —
тревога в Telegram с причиной: «копия не расшифровывается», «снята 48 ч
назад», «в таблице users 83% строк боевой» и т. п. В итоге — только
проценты, без данных и чисел строк.

Проверить сейчас, не дожидаясь утра: Actions → prod → Run workflow с
галочкой «проверить восстановление» — после релиза; итог — в сводке
запуска.

Как вернуть базу — раздел «Восстановление» ниже: `gpg --decrypt` и
`pg_restore`. Файлы — rclone с тем же паролем (`rclone obscure` превращает
пароль в вид, который ждёт rclone):

```sh
export RCLONE_CONFIG_S3_TYPE=s3 RCLONE_CONFIG_S3_PROVIDER=Other \
  RCLONE_CONFIG_S3_ENDPOINT=https://s3.uzcstorage.uz \
  RCLONE_CONFIG_S3_ACCESS_KEY_ID=… RCLONE_CONFIG_S3_SECRET_ACCESS_KEY=… \
  RCLONE_CONFIG_FILES_TYPE=crypt RCLONE_CONFIG_FILES_REMOTE=s3:savdex/uz/files
read -rsp 'Пароль BACKUP_PASSPHRASE: ' pass && echo
export RCLONE_CONFIG_FILES_PASSWORD="$(rclone obscure "$pass")"
rclone copy files: ./storage
```

## Настройка (один раз)

В GitHub: **Settings → Environments → `production` → Add environment
secret** — не в общие секреты репозитория. Берёт их релиз (prod.yml) и
кладёт на машину базы (`/opt/savdex/env/backup.env`).

1. `BACKUP_PASSPHRASE` — пароль шифрования, не короче 20 знаков. Придумать
   самому и **сохранить отдельно** (менеджер паролей, бумага в сейфе): без
   него ни одну копию не открыть, а из GitHub секрет прочитать нельзя.

2. Хранилище Uztelecom (UzCloud → Object Storage → `savdex`, значок с
   глазом — адрес и ключи):
   - секрет `S3_ACCESS_KEY` — Access Key;
   - секрет `S3_SECRET_KEY` — Secret Key;
   - переменная (вкладка **Variables**) `S3_ENDPOINT` — `https://s3.uzcstorage.uz`.

   Без них и без пароля копии с машины базы не идут: релиз об этом
   предупреждает. В артефакты GitHub копия не выкладывается никогда:
   репозиторий публичный, их может скачать кто угодно.

Проверить: сигналы `savdex-db-backup` и `savdex-files-backup` в
Healthchecks.io ([docs/monitoring.md](monitoring.md)) и журнал
`/opt/savdex/backup/backup.log` на машине базы.

## Восстановление

1. Скачать из хранилища Uztelecom: `aws --endpoint-url
   https://s3.uzcstorage.uz s3 cp s3://savdex/uz/db/savdex-ГГГГ-ММ-ДД.dump.gpg .`
   (ключи — те же, что в секретах `S3_ACCESS_KEY` и `S3_SECRET_KEY`).
   Три последние ночные копии лежат и на машине базы, в
   `/opt/savdex/backup`. Копия — данные людей: восстанавливать только на
   машинах в Ташкенте.
2. Расшифровать (спросит пароль `BACKUP_PASSPHRASE`):

   ```sh
   gpg --decrypt savdex-ГГГГ-ММ-ДД.dump.gpg > savdex.dump
   ```

3. Сначала — в новую пустую базу, чтобы проверить, что это нужная копия:

   ```sh
   createdb restore_check
   pg_restore --no-owner --no-acl --dbname=restore_check savdex.dump
   ```

4. Вернуть в боевую базу — только при аварии и в окно обслуживания:

   ```sh
   pg_restore --no-owner --no-acl --clean --if-exists --dbname="$DATABASE_URL" savdex.dump
   ```

   `--clean` удаляет всё, что есть в базе сейчас, и заменяет копией.
   Перед этим снять копию текущего состояния — на машине базы, от
   `deploy` (отдельный файл, ночную копию не заменяет):

   ```sh
   bash /opt/savdex/src/deploy/server/backup.sh db pered-vosstanovleniem
   ```

`pg_restore` — не старше версии, которой снята копия (сейчас PostgreSQL 18):
`docker run --rm -v "$PWD:/w" -w /w postgres:18 pg_restore …`.

## Дальше

Следующий шаг — непрерывная копия журнала изменений базы (восстановление
на любую секунду), [backlog.md](backlog.md), раздел 2.1.
