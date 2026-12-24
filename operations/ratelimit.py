"""Fixed-window throttling, shared Redis Lua script or single-host file cache/flock."""
import contextlib
import hashlib
import threading
import time
from functools import lru_cache

from django.conf import settings
from django.core.cache import cache

try:
    import fcntl
except ImportError:
    fcntl = None

_thread_lock = threading.Lock()
# The first increment establishes a fixed TTL. Repair a key with no expiry.
INCREMENT = """
local n = redis.call('INCR', KEYS[1])
if n == 1 or redis.call('PTTL', KEYS[1]) < 0 then
    redis.call('PEXPIRE', KEYS[1], ARGV[1])
end
return n
"""


class RateLimitUnavailable(Exception):
    """The configured shared limiter failed. Do not silently downgrade to a local counter."""


@lru_cache(maxsize=4)
def redis_client(url):
    from redis import Redis
    return Redis.from_url(url, socket_connect_timeout=2, socket_timeout=2)


def redis_url():
    return getattr(settings, "RATELIMIT_REDIS_URL", "")


def redis_key(key):
    prefix = getattr(settings, "RATELIMIT_PREFIX", "muller:v35:limit")
    return prefix + ":" + hashlib.sha256(key.encode("utf-8")).hexdigest()


def redis_call(operation, key, window=None):
    try:
        connection = redis_client(redis_url())
        name = redis_key(key)
        if operation == "hit":
            return int(connection.eval(INCREMENT, 1, name, max(1, int(window * 1000))))
        if operation == "count":
            return int(connection.get(name) or 0)
        return connection.delete(name)
    except Exception as exc:
        # Never put connection URLs or keys in public/log messages.
        raise RateLimitUnavailable("Shared rate limiter unavailable") from exc


@contextlib.contextmanager
def _exclusive():
    with _thread_lock:
        if fcntl is None:
            yield
            return
        with open(settings.RATELIMIT_LOCK_FILE, "a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)


def count(key, window):
    if redis_url():
        return redis_call("count", key)
    value = cache.get(key)
    if value and time.time() - value[1] < window:
        return value[0]
    return 0


def hit(key, window):
    if redis_url():
        return redis_call("hit", key, window)
    with _exclusive():
        now = time.time()
        value = cache.get(key)
        total, started = (value[0], value[1]) if value and now - value[1] < window else (0, now)
        total += 1
        cache.set(key, (total, started), max(1, int(window - (now - started)) + 1))
        return total


def reset(key):
    if redis_url():
        redis_call("reset", key)
        return
    with _exclusive():
        cache.delete(key)
