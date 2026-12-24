/* v39: состояние выбранного интервала, фактическое обслуживание и управление просмотром. */
(function (root) {
  'use strict';
  const open = b => !['completed', 'cancelled'].includes(b.status);
  const timed = b => Number.isFinite(b.start) && Number.isFinite(b.end);
  const live = b => b.day_offset === 0 && ['seated', 'bill'].includes(b.state);
  const tone = b => b.status === 'new' ? 'is-pending' : 'is-booked';
  const order = (a,b) => a.start-b.start || a.id-b.id;
  function overview(bookings, at, today, now) {
    const active = bookings.filter(open);
    const actual = today ? active.filter(live).sort((a,b) => Number(b.state === 'bill')-Number(a.state === 'bill') || a.id-b.id) : [];
    const reference = at === null ? (today ? now : 240) : at;
    const planned = active.filter(timed).sort(order);
    const unknown = active.filter(b => !timed(b));
    const current = at === null ? [] : planned.filter(b => (b.start <= at && at < b.end) || (today && at > now && actual.includes(b) && at < b.end));
    const next = planned.find(b => b.start > reference && !actual.includes(b)) || null;
    const actualNow = today && at !== null && Math.abs(at-now) <= 1;
    let key = 'is-free';
    if (actualNow && actual.length) key = actual[0].state === 'bill' ? 'is-bill' : 'is-seated';
    else if (at === null && active.length) key = unknown.length ? 'is-unknown' : active.some(b => b.status === 'new') ? 'is-pending' : 'is-booked';
    else if (current.length) key = tone(current.find(b => b.status === 'new') || current[0]);
    else if (unknown.length || (today && at > now && actual.some(b => !timed(b) || b.end <= now))) key = 'is-unknown';
    else if (next && next.start-reference <= 60) key = 'is-soon';
    return { key, actual: actual[0] || null, next, current: current[0] || null, unknown: unknown.length, count: active.length };
  }
  function elapsed(start, serverNow, elapsedMs = 0) {
    if (!start || !serverNow) return null;
    const delta = Date.parse(serverNow) + Math.max(0, elapsedMs) - Date.parse(start);
    return Number.isFinite(delta) && delta >= 0 ? Math.floor(delta/60000) : null;
  }
  function zoomValue(value) { return Math.max(50, Math.min(200, Math.round(Number(value) / 5) * 5 || 100)); }
  function retryDelay(failures) { return Math.min(60000, 5000 * 2 ** Math.min(4, Math.max(0, failures))); }
  const api = { overview, elapsed, zoomValue, retryDelay };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.HallExperience = api;
})(typeof window !== 'undefined' ? window : globalThis);
