#!/bin/sh
# One worker per deployment. Keep SMTP opt-in; pending claims are recovered by v37 logic.
trap 'exit 0' TERM INT
while :; do
    python manage.py process_guest_jobs --limit 100 || echo "guest_jobs_failed" >&2
    sleep 300 &
    wait "$!"
done
