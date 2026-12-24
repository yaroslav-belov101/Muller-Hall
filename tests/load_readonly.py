"""Run only against an authorized staging instance. No writes."""
import argparse
import concurrent.futures
import statistics
import time
import urllib.request


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('url')
    p.add_argument('--requests', type=int, default=100, choices=range(1, 1001), metavar='1..1000')
    p.add_argument('--workers', type=int, default=5, choices=range(1, 21), metavar='1..20')
    args = p.parse_args()
    def request(_):
        start = time.monotonic()
        try:
            with urllib.request.urlopen(args.url, timeout=10) as response:
                response.read(1024 * 1024)
                ok = response.status == 200
        except OSError:
            ok = False
        return time.monotonic() - start, ok
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        results = list(pool.map(request, range(args.requests)))
    times = sorted(t for t, _ in results)
    errors = sum(not ok for _, ok in results)
    print(f'errors={errors}/{len(times)} median={statistics.median(times):.3f}s p95={times[(95*len(times)+99)//100-1]:.3f}s')
    return int(bool(errors))


if __name__ == '__main__':
    raise SystemExit(main())
