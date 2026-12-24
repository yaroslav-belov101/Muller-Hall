# Установка и проверки

## Поддерживаемое окружение

Python 3.12 используется в CI и для проверенных lock-файлов; основная версия Django — 5.2.x. На Arch Linux допускается установка в виртуальное окружение системного Python, если установленные зависимости совместимы с его версией. Не устанавливайте зависимости проекта в системный Python.

На Arch: команды в [README](../README.md). На macOS установите Python через Homebrew; на Windows создайте окружение `py -m venv .venv` и активируйте `.venv\Scripts\Activate.ps1`. Копируйте `.env.example` в `.env` только если файла ещё нет.

Для проверки с телефона в локальной сети добавьте LAN-адрес компьютера в `DJANGO_ALLOWED_HOSTS` и запустите `python manage.py runserver 0.0.0.0:8000`. Не открывайте этот сервер в интернет.

## Тестирование

```bash
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py collectstatic --noinput
python manage.py test --noinput
node --test tests/*.cjs
```

На Linux для проверки параллельных операций используйте отдельную файловую базу:

```bash
MULLER_TEST_DB="$(mktemp -d)/test.sqlite3" python manage.py test --noinput
```

Без этой переменной некоторые конкурентные сценарии в SQLite могут быть пропущены: база в памяти не воспроизводит режим WAL.

### Chromium / Playwright

```bash
python -m pip install -r requirements-test.lock.txt
python -m playwright install chromium
python manage.py test tests.browser_booking tests.browser_hall tests.browser_menu tests.browser_v23 tests.browser_analytics tests.browser_v33 tests.browser_v34 tests.browser_v35 tests.browser_v36
```

Если Chromium установлен через пакетный менеджер, можно передать путь:

```bash
MULLER_CHROMIUM_PATH=/usr/bin/chromium python manage.py test tests.browser_booking tests.browser_hall tests.browser_menu tests.browser_v23 tests.browser_analytics tests.browser_v33 tests.browser_v34 tests.browser_v35 tests.browser_v36
```

При ручной приёмке проверьте все должности, мобильный режим, смену и передачу назначения в двух соседних вкладках, пересечение броней, отмену и перенос визита, лист ожидания и выбор альтернатив на мобильном экране, включение и восстановление 2FA, раскрытие мобильного меню и помесячную аналитику. Не считать браузерные проверки пройденными без фактического результата.

## Обновление

Порядок обновления с v37, v36, v35, v34, v33, v32 или v31 в [README](../README.md). Никогда не выполняйте тесты на существующей рабочей базе и не переносите файлы из тестового окружения поверх неё.


## Покрытие и аудит зависимостей

```bash
python -m pip install -r requirements-test.lock.txt
MULLER_TEST_DB="$(mktemp -d)/test.sqlite3" python -m coverage run --source=config,operations --omit="*/migrations/*,*/tests.py" manage.py test --noinput
python -m coverage report -m
python -m coverage xml
python -m pip install pip-audit==2.10.1
python -m pip_audit -r requirements-infrastructure.lock.txt --no-deps --disable-pip
```

В CI браузерная проверка запускается при push/pull request и вручную. Отчёт покрытия не означает отсутствие ошибок. Аудит требует доступа к базе уязвимостей, фиксирование версий не заменяет регулярные обновления и проверку сигнатур/хешей.

## Дополнительные проверки инфраструктуры

Вручную на отдельном стенде с установленными PostgreSQL и Redis используйте `requirements-infrastructure.lock.txt` и настройки из .env.example. Workflow «PostgreSQL and Redis integration» поднимает изолированные сервисы и выполняет весь серверный набор на PG, атомарные Redis-счётчики и восстановление PG в отдельную БД. Не задавайте MULLER_TEST_REDIS_URL на рабочий Redis.

Для локальной проверки чтения запустите приложение с DEBUG=True на 127.0.0.1 в отдельном каталоге с тестовой БД, затем:

```bash
python scripts/load_probe.py --base http://127.0.0.1:8000 --requests 120 --workers 8
```

Скрипт не посылает заявки и не тестирует внешние сайты. Это краткая проверка чтения, не измерение предельной или боевой нагрузки.

## Docker Compose

Альтернативный локальный запуск — [DOCKER.md](DOCKER.md). Не переносите рабочую БД в новый том до отдельной проверки восстановления.
