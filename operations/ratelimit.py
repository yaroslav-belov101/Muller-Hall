"""Счётчики для ограничения частоты (заявки с сайта, неудачные входы).

Почему не cache.incr: в файловом кэше он не атомарен (параллельные запросы теряют приращения), а после incr срок
хранения сбрасывается на стандартные 300 секунд, из-за чего окно в 10–15 минут на деле укорачивалось.
Здесь приращение берётся под эксклюзивной блокировкой (flock между процессами gunicorn + Lock между потоками),
а в кэше лежит пара (счётчик, начало окна) — окно фиксированное и не продлевается новыми попытками.
"""
import contextlib
import threading
import time

from django.conf import settings
from django.core.cache import cache

try:
    import fcntl
except ImportError:  # Windows: остаётся блокировка между потоками одного процесса
    fcntl = None

_thread_lock = threading.Lock()


@contextlib.contextmanager
def _exclusive():
    with _thread_lock:
        if fcntl is None:
            yield
            return
        with open(settings.BASE_DIR / ".ratelimit.lock", "a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)


def count(key, window):
    """Сколько событий в текущем окне."""
    value = cache.get(key)
    if value and time.time() - value[1] < window:
        return value[0]
    return 0


def hit(key, window):
    """Регистрирует событие и возвращает число событий в текущем окне, включая это."""
    with _exclusive():
        now = time.time()
        value = cache.get(key)
        total, started = (value[0], value[1]) if value and now - value[1] < window else (0, now)
        total += 1
        cache.set(key, (total, started), max(1, int(window - (now - started)) + 1))
        return total


def reset(key):
    cache.delete(key)
