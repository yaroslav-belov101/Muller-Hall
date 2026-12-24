#!/usr/bin/env python3
"""Run local acceptance checks, failing closed if any check cannot run."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--browser', action='store_true', help='Include browser acceptance tests')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='muller-release-') as tmp:
        env = dict(os.environ, DJANGO_DEBUG='True', DB_ENGINE='sqlite', SQLITE_DB_PATH=str(Path(tmp)/'local.sqlite3'), MULLER_TEST_DB=str(Path(tmp)/'test.sqlite3'))
        py = [sys.executable, 'manage.py']
        checks = [py+['check'], py+['makemigrations','--check','--dry-run'], py+['test','--noinput'], ['node','--test', *[str(p.relative_to(ROOT)) for p in sorted((ROOT/'tests').glob('*.cjs'))]]]
        if args.browser:
            checks.append(py+['test', *['tests.'+p.stem for p in sorted((ROOT/'tests').glob('browser_*.py'))], '--noinput'])
        failed = []
        for command in checks:
            print('>>>', ' '.join(command), flush=True)
            try:
                if subprocess.run(command, cwd=ROOT, env=env).returncode:
                    failed.append(command)
            except OSError as exc:
                print(exc, file=sys.stderr)
                failed.append(command)
        if failed:
            print(f'FAILED: {len(failed)} checks', file=sys.stderr)
            return 1
        print('Local checks passed. Production gate and manual acceptance remain mandatory.')
        return 0


if __name__ == '__main__':
    sys.exit(main())
