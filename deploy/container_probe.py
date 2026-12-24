"""Loopback HTTP readiness check; do not print configuration or exception contents."""
import os
from urllib.request import Request, build_opener, ProxyHandler

headers = {}
if token := os.getenv("HEALTH_CHECK_TOKEN"):
    headers["Authorization"] = "Bearer " + token
try:
    with build_opener(ProxyHandler({})).open(Request("http://127.0.0.1:8000/health/ready/", headers=headers), timeout=3) as response:
        raise SystemExit(0 if response.status == 200 else 1)
except Exception:
    raise SystemExit(1) from None
