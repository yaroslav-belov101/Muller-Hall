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


if os.getenv("MULLER_LOCAL") != "1":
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
    "config.monitoring.RuntimeMonitoringMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "operations.mfa.StaffMFAMiddleware",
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
    "NAME": Path(os.getenv("SQLITE_DB_PATH", BASE_DIR / "db.sqlite3")).expanduser().resolve(),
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
    if test_path == Path(DATABASES["default"]["NAME"]).resolve():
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
        "OPTIONS": {"sslmode": os.getenv("POSTGRES_SSLMODE", "prefer" if DEBUG or TESTING else "verify-full")},
    }
elif os.getenv("DB_ENGINE", "sqlite") != "sqlite":
    raise ImproperlyConfigured("Unknown DB_ENGINE")

# Резервные копии базы: python manage.py backup_db (см. README, раздел «Резервные копии»).
BACKUP_DIR = Path(os.getenv("BACKUP_DIR", BASE_DIR / "backups"))

# Файловый кэш общий для всех процессов gunicorn — на нём держится ограничение частоты заявок.
CACHES = {"default": {
    "BACKEND": "django.core.cache.backends.filebased.FileBasedCache",
    "LOCATION": Path(os.getenv("DJANGO_CACHE_DIR", BASE_DIR / ".django_cache")),
}}
RATELIMIT_LOCK_FILE = Path(os.getenv("RATELIMIT_LOCK_FILE", BASE_DIR / ".ratelimit.lock"))
RATELIMIT_REDIS_URL = os.getenv("REDIS_URL", "") if not TESTING else ""
RATELIMIT_PREFIX = os.getenv("RATELIMIT_PREFIX", "muller:v35:limit")
if RATELIMIT_REDIS_URL:
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.redis.RedisCache",
                          "LOCATION": RATELIMIT_REDIS_URL,
                          "OPTIONS": {"socket_connect_timeout": 2, "socket_timeout": 2}}}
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
STAFF_MFA_REQUIRED = env_bool("STAFF_MFA_REQUIRED", False)
MFA_ENCRYPTION_KEY = os.getenv("MFA_ENCRYPTION_KEY", "").strip()
MFA_ATTEMPT_LIMIT = 8
MFA_ATTEMPT_WINDOW = 300
MFA_ENROLL_TTL = 600
HEALTH_CHECK_TOKEN = os.getenv("HEALTH_CHECK_TOKEN", "").strip()
SLOW_REQUEST_MS = int(os.getenv("SLOW_REQUEST_MS", "1500"))
BACKUP_MAX_AGE_HOURS = int(os.getenv("BACKUP_MAX_AGE_HOURS", "36"))
if STAFF_MFA_REQUIRED:
    try:
        from cryptography.fernet import Fernet
        Fernet(MFA_ENCRYPTION_KEY.encode("ascii"))
    except (ValueError, UnicodeError) as exc:
        raise ImproperlyConfigured("STAFF_MFA_REQUIRED requires a valid MFA_ENCRYPTION_KEY.") from exc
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
# Opt-in guest service mail. No guest emails are sent by default.
GUEST_MAIL_ENABLED = env_bool("GUEST_MAIL_ENABLED", False)
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/")

# Log only server error status, not request URLs or exception payloads.
LOGGING = {
    "version": 1, "disable_existing_loggers": False,
    "formatters": {"runtime": {"fmt": "{asctime} {levelname} {message}", "style": "{"}, "safe": {"()": "config.safe_logging.SafeFormatter", "fmt": "{asctime} {levelname} {name} server error", "style": "{"}},
    "handlers": {"server_errors": {"class": "logging.StreamHandler", "level": "ERROR", "formatter": "safe"},
                 "runtime": {"class": "logging.StreamHandler", "level": "INFO", "formatter": "runtime"}},
    "loggers": {"django.request": {"handlers": ["server_errors"], "level": "ERROR", "propagate": False},
                "muller.runtime": {"handlers": ["runtime"], "level": "INFO", "propagate": False},
                "django.security": {"handlers": ["server_errors"], "level": "ERROR", "propagate": False}},
}

# The local launcher always uses its own SQLite database and loopback server.
MULLER_LOCAL = DEBUG and not TESTING and os.getenv("MULLER_LOCAL") == "1"
if MULLER_LOCAL:
    if DATABASES["default"]["ENGINE"] != "django.db.backends.sqlite3" or Path(DATABASES["default"]["NAME"]).name != "muller-demo.sqlite3":
        raise ImproperlyConfigured("Для локального стенда нужна отдельная БД muller-demo.sqlite3.")
    EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
    GUEST_MAIL_ENABLED = True
    EMAIL_HOST = "local.invalid"
    PUBLIC_BASE_URL = "http://127.0.0.1:8000"
    REQUEST_NOTIFICATION_EMAIL = ""
    ALLOWED_HOSTS = ["localhost", "127.0.0.1"]
    SESSION_COOKIE_NAME = "mh_demo_session"
    CSRF_COOKIE_NAME = "csrftoken"
    EMAIL_TIMEOUT = 3
