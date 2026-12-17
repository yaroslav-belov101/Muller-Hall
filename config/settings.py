import os
import sys
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_env_file(path):
    """Минимальный загрузчик .env (без внешних зависимостей). Уже заданные переменные окружения не перезаписываются."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def env_bool(name, default):
    raw = os.getenv(name)
    return default if raw is None else raw.strip().lower() in {"1", "true", "yes", "on"}


def env_list(name, default):
    raw = os.getenv(name)
    return [item.strip() for item in raw.split(",") if item.strip()] if raw else default


_load_env_file(BASE_DIR / ".env")

# Безопасный режим по умолчанию: отладка включается только явно (DJANGO_DEBUG=True в .env для разработки).
DEBUG = env_bool("DJANGO_DEBUG", False)
TESTING = len(sys.argv) > 1 and sys.argv[1] == "test"

_DEV_SECRET = "dev-only-change-this-secret-before-deployment"
SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", _DEV_SECRET)
if not DEBUG and not TESTING and (SECRET_KEY == _DEV_SECRET or SECRET_KEY.startswith("replace-this")):
    raise ImproperlyConfigured(
        "Не задан DJANGO_SECRET_KEY. Для разработки скопируйте .env.example в .env (там DJANGO_DEBUG=True); "
        "на сервере задайте длинный случайный DJANGO_SECRET_KEY."
    )

# Дополнительные адреса (например, свой LAN-адрес для проверки с телефона) — через DJANGO_ALLOWED_HOSTS в .env.
ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", ["127.0.0.1", "localhost"])
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS", [])

# True, если приложение стоит за nginx/Caddy, который сам выставляет X-Forwarded-For / X-Forwarded-Proto.
TRUST_PROXY_HEADERS = env_bool("DJANGO_TRUST_PROXY_HEADERS", False)
if TRUST_PROXY_HEADERS:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

INSTALLED_APPS = [
    "django.contrib.admin", "django.contrib.auth", "django.contrib.contenttypes",
    "django.contrib.sessions", "django.contrib.messages", "django.contrib.staticfiles",
    "operations.apps.OperationsConfig",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
ROOT_URLCONF = "config.urls"
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [BASE_DIR / "templates"], "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.debug", "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth", "django.contrib.messages.context_processors.messages",
        "operations.context_processors.staff_context",
    ]},
}]
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"
DATABASES = {"default": {
    "ENGINE": "django.db.backends.sqlite3",
    "NAME": BASE_DIR / "db.sqlite3",
    "OPTIONS": {
        # IMMEDIATE: запись берёт блокировку сразу, поэтому проверка версии заявки и сохранение не перебиваются другим процессом.
        "transaction_mode": "IMMEDIATE",
        "timeout": 20,
        # WAL: чтение не блокируется записью, а резервную копию можно снимать на работающем сервере.
        "init_command": "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;",
    },
}}

# Tests can use a real, separate SQLite file to verify concurrent writers.
if TESTING and os.getenv("MULLER_TEST_DB"):
    test_path = Path(os.environ["MULLER_TEST_DB"]).resolve()
    if test_path == (BASE_DIR / "db.sqlite3").resolve():
        raise ImproperlyConfigured("MULLER_TEST_DB должен отличаться от рабочей базы.")
    DATABASES["default"]["TEST"] = {"NAME": str(test_path)}

# PostgreSQL is opt-in; SQLite remains the default.
if os.getenv("DB_ENGINE", "sqlite") == "postgresql":
    DATABASES["default"] = {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.getenv("POSTGRES_DB", "muller"),
        "USER": os.getenv("POSTGRES_USER", "muller"),
        "PASSWORD": os.getenv("POSTGRES_PASSWORD", ""),
        "HOST": os.getenv("POSTGRES_HOST", "localhost"),
        "PORT": os.getenv("POSTGRES_PORT", "5432"),
        "CONN_MAX_AGE": 0 if TESTING else 60,
        "CONN_HEALTH_CHECKS": True,
        "OPTIONS": {"sslmode": os.getenv("POSTGRES_SSLMODE", "prefer")},
    }
elif os.getenv("DB_ENGINE", "sqlite") != "sqlite":
    raise ImproperlyConfigured("Unknown DB_ENGINE")

# Резервные копии базы: python manage.py backup_db (см. README, раздел «Резервные копии»).
BACKUP_DIR = Path(os.getenv("BACKUP_DIR", BASE_DIR / "backups"))

# Файловый кэш общий для всех процессов gunicorn — на нём держится ограничение частоты заявок.
CACHES = {"default": {
    "BACKEND": "django.core.cache.backends.filebased.FileBasedCache",
    "LOCATION": BASE_DIR / ".django_cache",
}}
if os.getenv("REDIS_URL") and not TESTING:
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.redis.RedisCache",
                          "LOCATION": os.environ["REDIS_URL"]}}
if TESTING:
    # Тесты не должны делить счётчики лимитов с работающим сервером (иначе после тестов форма на сайте блокируется).
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
LANGUAGE_CODE = "ru-ru"
TIME_ZONE = "Europe/Moscow"
USE_I18N = True
USE_TZ = True
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
AUTHENTICATION_BACKENDS = ["operations.role_backend.PositionBackend"]
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "login"

# HTTPS: по умолчанию включается вместе с DJANGO_DEBUG=False. Для теста по http в локальной сети: DJANGO_HTTPS=False.
HTTPS = env_bool("DJANGO_HTTPS", not DEBUG)
# В продакшене HTTPS обязателен, а при локальной разработке HTTP остаётся доступен.
SECURE_SSL_REDIRECT = env_bool("DJANGO_SSL_REDIRECT", HTTPS and not TESTING)
# Начинаем с короткого TTL: увеличивайте после проверки HTTPS и прокси.
SECURE_HSTS_SECONDS = int(os.getenv("DJANGO_HSTS_SECONDS", "3600" if HTTPS and not TESTING else "0"))
SECURE_HSTS_INCLUDE_SUBDOMAINS = env_bool("DJANGO_HSTS_INCLUDE_SUBDOMAINS", False)
SECURE_HSTS_PRELOAD = env_bool("DJANGO_HSTS_PRELOAD", False)
SESSION_COOKIE_SECURE = HTTPS
CSRF_COOKIE_SECURE = HTTPS
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = False  # нужен main.js для заголовка X-CSRFToken
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"

# Публичная форма: не более N заявок с одного IP за окно (секунды).
PUBLIC_REQUEST_LIMIT = 5
PUBLIC_REQUEST_WINDOW = 600

# Защита входа (окно в секундах): LOGIN_FAIL_LIMIT неудач для пары «IP + логин» и LOGIN_FAIL_IP_LIMIT неудач с одного IP.
LOGIN_FAIL_LIMIT = 5
LOGIN_FAIL_IP_LIMIT = 20
LOGIN_FAIL_WINDOW = 900

# Реквизиты оператора персональных данных для страницы /privacy/ (заполняются в .env).
OPERATOR_NAME = os.getenv("OPERATOR_NAME", "")
OPERATOR_ADDRESS = os.getenv("OPERATOR_ADDRESS", "")
OPERATOR_EMAIL = os.getenv("OPERATOR_EMAIL", "")
PRIVACY_RETENTION = os.getenv("PRIVACY_RETENTION", "")

# Уведомления о новых заявках: SMTP включается только после заполнения параметров в .env.
EMAIL_HOST = os.getenv("EMAIL_HOST", "")
EMAIL_PORT = int(os.getenv("EMAIL_PORT", "587"))
EMAIL_TIMEOUT = int(os.getenv("EMAIL_TIMEOUT", "10"))
EMAIL_HOST_USER = os.getenv("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = env_bool("EMAIL_USE_TLS", True)
EMAIL_USE_SSL = env_bool("EMAIL_USE_SSL", False)
DEFAULT_FROM_EMAIL = os.getenv("DEFAULT_FROM_EMAIL", EMAIL_HOST_USER or "noreply@mullerhall.local")
REQUEST_NOTIFICATION_EMAIL = os.getenv("REQUEST_NOTIFICATION_EMAIL", "")

# Log only server error status, not request URLs or exception payloads.
LOGGING = {
    "version": 1, "disable_existing_loggers": False,
    "formatters": {"safe": {"()": "config.safe_logging.SafeFormatter", "fmt": "{asctime} {levelname} {name} server error", "style": "{"}},
    "handlers": {"server_errors": {"class": "logging.StreamHandler", "level": "ERROR", "formatter": "safe"}},
    "loggers": {"django.request": {"handlers": ["server_errors"], "level": "ERROR", "propagate": False}},
}
