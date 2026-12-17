# Müller Hall v31

**Interface Update — Release Candidate (RC)**

Публичный сайт заведения и закрытая панель сотрудников для управления бронированиями, рассадкой, меню, рабочими сменами и аналитикой.

Стек: Python, Django 5.1–5.x, SQLite, JavaScript, HTML и CSS. PostgreSQL и Redis доступны как экспериментальные дополнительные варианты инфраструктуры.

> Версия не является Stable: серверные, браузерные и нагрузочные проверки необходимо выполнить перед эксплуатацией.

## Быстрый запуск — Arch Linux

Команды рассчитаны на Bash и архив `Muller-Hall-v31.zip` в каталоге `~/Загрузки`.

```bash
sudo pacman -S --needed python python-pip unzip
cd ~/Загрузки
unzip Muller-Hall-v31.zip -d Muller-v31
cd Muller-v31/Muller-main
python -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
cp -n .env.example .env
python manage.py migrate
python manage.py createsuperuser
python manage.py check
python manage.py runserver 127.0.0.1:8000
```

Используйте новый каталог для распаковки. `createsuperuser` требуется только при первоначальной настройке. Для локальной разработки шаблон `.env.example` включает режим отладки.

### Повторный запуск

```bash
cd ~/Загрузки/Muller-v31/Muller-main
source .venv/bin/activate
python manage.py runserver 127.0.0.1:8000
```

Остановка сервера: `Ctrl+C`.

### Windows (PowerShell)

Из каталога распакованного проекта:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
if (!(Test-Path .env)) { Copy-Item .env.example .env }
python manage.py migrate
python manage.py createsuperuser
python manage.py check
python manage.py runserver
```

На macOS и других Linux используйте команды Arch Linux начиная с создания виртуального окружения, предварительно установив Python и распаковав архив.

## Адреса

| Раздел | URL |
| --- | --- |
| Публичный сайт | http://127.0.0.1:8000/ |
| Меню | http://127.0.0.1:8000/menu/ |
| Рабочее место | http://127.0.0.1:8000/staff/ |
| Вход сотрудников | http://127.0.0.1:8000/staff/login/ |
| Схема зала | http://127.0.0.1:8000/staff/hall/ |
| Аналитика | http://127.0.0.1:8000/staff/analytics/ |
| Системная админка | http://127.0.0.1:8000/django-admin/ |

Доступ зависит от должности. Для проверки с телефона в доверенной локальной сети добавьте IP компьютера в `DJANGO_ALLOWED_HOSTS` и запустите `python manage.py runserver 0.0.0.0:8000`. Не открывайте этот сервер в интернет.

## Возможности

- Клиентское бронирование, электронное меню, подписанные ссылки для отмены и переноса визита, альтернативные интервалы и экспорт события в календарь.
- Обработка заявок, CRM, уведомления сотрудников, журнал изменений.
- Интерактивная схема зала, календарь занятости, объединение столов, обслуживание гостей без брони.
- Рабочие смены и закрепление столов за официантами.
- Настройки графика, исключений, онлайн-бронирования и уведомлений.
- Аналитика посещений и загрузки, отдельный экспорт архивных агрегатов.

### Должности

| Должность | Рабочие функции |
| --- | --- |
| Главный администратор | Персонал, настройки, заявки, схема и её редактор, меню, аналитика |
| Администратор | Заявки, CRM, рассадка, назначения официантов, стоп-лист |
| Бармен | Меню и стоп-лист |
| Официант | Обезличенная схема, собственная смена, обслуживание закреплённых столов, просмотр меню |

Системный суперпользователь управляет Django Admin. Каждому сотруднику назначается одна должность.

## Изменения v31

- Обновлены рабочие места и карточки столов; предусмотрена обработка пустых значений.
- Масштаб схемы по умолчанию — 85%, доступна регулировка.
- Навигация сотрудников поддерживает прокрутку.
- Миграция 0028 удаляет столы 61–65 без связей, скрывает столы с историей и снимает активные назначения официантам.

## Обновление существующей установки

1. Остановите приложение. В старой версии, в активном окружении, выполните `python manage.py backup_db` (для SQLite).
2. Сохраните базу, `.env`, резервные копии и локальные настройки. Проверьте действующие брони столов 61–65 и переназначьте их до миграции.
3. Распакуйте новую версию отдельно и перенесите сохранённые данные. Создайте или активируйте виртуальное окружение в новом каталоге.
4. Выполните:

```bash
python -m pip install -r requirements.txt
python manage.py migrate
python manage.py collectstatic --noinput
python manage.py check
python manage.py test --noinput
python manage.py runserver 127.0.0.1:8000
```

Не создавайте нового суперпользователя при наличии старого. Обновите вкладки браузера через `Ctrl+Shift+R`. При откате используйте резервную копию, соответствующую старой версии кода.

## Тестирование

```bash
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test --noinput
node --test tests/*.test.cjs
```

Для JavaScript на Arch Linux: `sudo pacman -S --needed nodejs`.

Конкурентные тесты SQLite с отдельным файлом БД:

```bash
MULLER_TEST_DB="$(mktemp -d)/test.sqlite3" python manage.py test --noinput
```

Браузерные проверки (дополнительные зависимости):

```bash
python -m pip install playwright
python -m playwright install chromium
python manage.py test tests.browser_booking tests.browser_hall tests.browser_menu tests.browser_v23 tests.browser_analytics
```

При использовании системного Chromium можно указать `MULLER_CHROMIUM_PATH=/usr/bin/chromium`.

## Резервное копирование и обслуживание

Для SQLite:

```bash
python manage.py backup_db
python manage.py verify_backup /path/to/backup.sqlite3.gz
python manage.py purge_requests --days 365 --dry-run
python manage.py archive_report > archived-statistics.csv
```

Замените путь к копии на реальный. Проверка копии выполняется во временной базе. Срок очистки согласуйте с политикой хранения данных. Не запускайте очистку параллельно. Храните защищённые копии вне основного сервера.

## Развёртывание

Перед публикацией настройте уникальный `DJANGO_SECRET_KEY`, `DJANGO_DEBUG=False`, разрешённые хосты, HTTPS и доверенные CSRF origins. Используйте Gunicorn за nginx/Caddy, а не `runserver`. Настройте SMTP, мониторинг, резервное копирование и реквизиты оператора персональных данных.

```bash
python manage.py collectstatic --noinput
python manage.py check --deploy
```

PostgreSQL и Redis требуют отдельных зависимостей (`requirements-infrastructure.txt`) и интеграционных испытаний. Автоматический перенос данных SQLite в PostgreSQL не предусмотрен.

## Документация

- [Настройки заведения — v27](docs/v27.md)
- [Клиентский сервис — v28](docs/v28.md)
- [Инфраструктура — v29](docs/v29.md)
- [Инструкция сотрудникам и архивная аналитика — v30](docs/v30.md)
- [История версий и прежняя техническая документация](CHANGELOG.md)

## Ограничения RC

Не завершены двухфакторная аутентификация, лист ожидания, серверные напоминания гостям и интеграция архивных агрегатов в экран аналитики. Требуются проверка миграций, прав всех должностей, конкурентных бронирований, PostgreSQL/Redis, восстановления копий, интерфейсов и опытная эксплуатация.
