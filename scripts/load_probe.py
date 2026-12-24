#!/usr/bin/env python3
"""Bounded read-only HTTP smoke load for your own local test instance, not a production benchmark."""
import argparse
import concurrent.futures
import math
import statistics
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    parser.add_argument("--requests", type=int, default=100)
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()
    base = urlsplit(args.base)
    if base.scheme != "http" or base.hostname not in ("127.0.0.1", "localhost", "::1") or base.username or base.password or base.path not in ("", "/") or base.query or base.fragment:
        parser.error("Use an isolated local HTTP instance only.")
    if not 1 <= args.requests <= 300 or not 1 <= args.workers <= 12:
        parser.error("Requests: 1–300; workers: 1–12.")
    origin = args.base.rstrip("/")
    paths = ("/", "/menu/", "/health/live/", "/health/ready/")
    def get(i):
        start = time.monotonic()
        try:
            # Do not follow external redirects or use proxy environment.
            class NoRedirect(urllib.request.HTTPRedirectHandler):
                def redirect_request(self, req, fp, code, msg, headers, newurl):
                    return None
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
            with opener.open(origin+paths[i % len(paths)], timeout=10) as response:
                response.read(2*1024*1024)
                status = response.status
        except urllib.error.HTTPError as error:
            status = error.code
        except (OSError, ValueError):
            status = 0
        return status, (time.monotonic()-start)*1000
    start = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        results = list(pool.map(get, range(args.requests)))
    seconds = time.monotonic()-start
    timings = sorted(t for _,t in results)
    failures = sum(code != 200 for code,_ in results)
    print(f"requests={len(results)} workers={args.workers} errors={failures} elapsed_s={seconds:.2f} "
          f"rps={len(results)/seconds:.1f} p50_ms={statistics.median(timings):.1f} "
          f"p95_ms={timings[math.ceil(0.95*len(timings))-1]:.1f}")
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
