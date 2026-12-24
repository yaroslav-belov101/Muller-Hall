#!/bin/sh
set -eu
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
    python3 -m venv .venv
fi
if ! .venv/bin/python -c 'import django, qrcode, whitenoise, PIL, cryptography, gunicorn; assert django.VERSION[:2] == (5,2)' >/dev/null 2>&1; then
    .venv/bin/python -m pip install -r requirements.txt
fi
exec .venv/bin/python local_demo.py "$@"
