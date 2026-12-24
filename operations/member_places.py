from datetime import time
from django.http import JsonResponse
from django.views.decorators.http import require_GET
from .public_booking import Availability, parse_search
from .ratelimit import hit
from .request_common import client_ip


def choices(search, clock):
    snapshot = Availability(search)
    state, _ = snapshot.check_time(clock)
    tables = snapshot.tables
    for table in tables:
        snapshot.tables = [table]
        available = state == "available" and snapshot.check_time(clock)[0] == "available"
        yield table, available


@require_GET
def places(request):
    if hit(f"places:{client_ip(request)}", 60) > 60:
        return JsonResponse({}, status=429)
    q = request.GET
    try:
        search = parse_search(q.get("service"), q.get("date"), q.get("people"), q.get("duration"))
        return JsonResponse({"places": [dict(label=t.label, x=t.x, y=t.y, seats=t.seats, free=free)
            for t, free in choices(search, time.fromisoformat(q.get("time", "")))]})
    except ValueError:
        return JsonResponse({}, status=400)
