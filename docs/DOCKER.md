# Müller Hall v38 — локальный Docker Compose

Это одноузловой профиль для проверки приложения на Linux с Docker Engine и Docker Compose v2. HTTP-порт привязан к 127.0.0.1. **Не публикуйте его напрямую в Интернет.** Для production нужны HTTPS, реальные домены, корректные cookie, настройки прокси, мониторинг, проверенное хранилище резервных копий и приёмка. Для существующей установки в первую очередь рекомендуется привычное обновление Python-проекта.

## 1. Новая изолированная установка

В каталоге Muller-main:

```bash
umask 077
cp -n .env.docker.example .env.docker
python3 - <<'PY'
from pathlib import Path
import secrets
p = Path(".env.docker")
s = p.read_text()
s = s.replace("replace-this-with-a-long-random-secret", secrets.token_urlsafe(64))
p.write_text(s)
p.chmod(0o600)
PY

docker compose --env-file .env.docker config --quiet
docker compose --env-file .env.docker up -d --build
docker compose --env-file .env.docker ps
docker compose --env-file .env.docker exec web python manage.py createsuperuser
```

Перейдите по адресу http://127.0.0.1:8000/ (вход персонала /staff/login/). При конфликте порта измените MULLER_HTTP_PORT в .env.docker. Не открывайте порт на всех интерфейсах. Секрет должен сохраняться вместе с базой; изменение секретного ключа нарушает ранее выданные подписанные ссылки и может повлиять на 2FA recovery codes.

## 2. Что запускается

- **init** — выполняет миграции и завершается; web не стартует до успешного окончания.
- **web** — Gunicorn, два worker, статические файлы подготовлены в образе. Контроль готовности через /health/ready/.
- **guest-jobs** — один периодический процесс проверки листа ожидания/напоминаний, стартует после готовности web. Почта по умолчанию выключена. Не запускайте параллельно дублирующий systemd-таймер или cron.
- Общий именованный том muller-data, внутри /data/state: SQLite, WAL, кэш, файл межпроцессной блокировки и снимки базы. Используется не-root UID/GID 10001, umask 077, read-only корневая ФС, временным файлам доступен tmpfs /tmp. Используйте локальную файловую систему для SQLite/WAL, не сетевой том.

Docker-образ использует зафиксированные Python-зависимости из requirements.lock.txt; базовый образ Python 3.12-slim и OS-пакет tzdata не закреплены по digest. В профиле нет внешних PostgreSQL и Redis. Для них используйте отдельный инфраструктурный CI и руководство DEPLOYMENT.md.

## 3. Проверка и обслуживание

```bash
docker compose --env-file .env.docker exec web python manage.py check
docker compose --env-file .env.docker exec web python manage.py check_runtime
docker compose --env-file .env.docker exec web python manage.py backup_db
docker compose --env-file .env.docker exec web python manage.py verify_latest_backup
docker compose --env-file .env.docker exec web python manage.py mail_jobs
docker compose --env-file .env.docker logs --tail=100 web guest-jobs
```

Скопируйте проверенную резервную копию за пределы именованного тома и защищайте её независимо. Каталог /data/state/backups находится в том же томе и не является внешним бэкапом. Для обычной остановки:

```bash
docker compose --env-file .env.docker stop
```

Удаление контейнеров без томов не удаляет базу, но **не используйте down -v или volume rm** на рабочем проекте. Обычная переустановка с новым именем Compose-проекта может создать другой том: проверяйте имя и состояние перед запуском. Обновление контейнеров: остановите фоновые процессы, создайте проверенную резервную копию, остановите приложение, сохраните .env.docker, обновите исходники и пересоберите образ. Убедитесь, что init успешно применил миграции, прежде чем возобновлять обслуживание.

## 4. Существующие данные

Новый Docker-профиль не импортирует автоматически локальную db.sqlite3 и .env. Не направляйте настоящее бронирование на пустой том. Перенос выполняйте на отдельном стенде из проверенной резервной копии и при остановленных процессах, с сохранением исходного SECRET_KEY, ключа 2FA и других настроек. Скопируйте восстановленную SQLite в /data/state/db.sqlite3 с правами 0600 владельца UID 10001; не копируйте активную БД без online-backup. Сохраните старый рабочий сервер до завершения приёмки. Не переносите локальную БД одновременно с обновлением настоящего сервера без плана отката.

Для обычной установки без контейнеров при необходимости задайте в .env:

```ini
SQLITE_DB_PATH=/путь/к/db.sqlite3
DJANGO_CACHE_DIR=/путь/к/cache
RATELIMIT_LOCK_FILE=/путь/к/ratelimit.lock
BACKUP_DIR=/путь/к/backups
```

Родительские каталоги должны существовать и быть приватными, доступными пользователю приложения. Все worker одного приложения используют одинаковые пути. По умолчанию остаются пути из прежних версий. НЕ указывайте MULLER_TEST_DB на рабочий файл: приложение проверяет совпадение путей.

## 5. Статус проверки

В v38 Dockerfile/Compose подготовлены, YAML и shell-синтаксис проверены, на хосте проверены приложение, перенос пути базы/кэша/блокировки и резервное копирование. Docker/Podman в среде разработки недоступны: сборка реального образа, проверка тома при пересоздании контейнера и не-root запуск должны пройти новый workflow Container smoke test. До этого не считать контейнерную конфигурацию прошедшей эксплуатационную приёмку.
