/* Чистые функции календаря и подбора. Рабочий день: 04:00–04:00 следующего дня. */
(function (root) {
  'use strict';
  const WORK_START = 240, WORK_END = 1680;
  const closed = b => ['completed', 'cancelled'].includes(b.status);
  const overlap = (a, b, c, d) => a < d && c < b;
  function clock(minute) {
    const m = ((Math.floor(minute) % 1440) + 1440) % 1440;
    return `${String(Math.floor(m / 60)).padStart(2, '0')}:${String(m % 60).padStart(2, '0')}`;
  }
  function timeLabel(minute) {
    return clock(minute) + (minute >= 1440 ? ' +1' : '');
  }
  function validInterval(start, duration) {
    return Number.isFinite(start) && start >= WORK_START && start < WORK_END &&
      Number.isInteger(duration) && duration >= 30 && duration <= 480 && duration % 30 === 0;
  }
  // "unknown" никогда не считается гарантированно подходящим местом.
  function availability(table, bookings, start, duration, guests, today, now) {
    if (!table.bookable || !table.is_active || !validInterval(start, duration)) return 'unavailable';
    if (guests > 0 && table.seats != null && Number(table.seats) < guests) return 'small';
    const end = start + duration;
    let uncertain = false;
    for (const b of bookings) {
      if (closed(b)) continue;
      const live = today && b.day_offset === 0 && ['seated', 'bill'].includes(b.state);
      if (live && start <= now && end > now) return 'busy';
      if (b.start == null || b.end == null) {
        const offset = Number(b.day_offset || 0);
        if (overlap(start, end, WORK_START + offset, WORK_END + offset)) uncertain = true;
        continue;
      }
      const from = live ? Math.min(b.start, now) : b.start;
      const to = live ? Math.max(b.end, now + 1) : b.end;
      if (overlap(start, end, from, to)) return 'busy';
      // Гости ещё не ушли, хотя расчётный срок уже закончился.
      if (live && b.end <= now && start > now) uncertain = true;
    }
    if (uncertain) return 'unknown';
    if (guests > 0 && !(Number(table.seats) > 0)) return 'capacity';
    return 'free';
  }

  function bounds(bookings, start = null, duration = 120) {
    let first = 720, last = 1560;
    for (const b of bookings) {
      if (b.start == null || b.end == null || b.end <= WORK_START || b.start >= WORK_END) continue;
      first = Math.min(first, Math.floor(Math.max(WORK_START, b.start) / 60) * 60);
      last = Math.max(last, Math.ceil(Math.min(WORK_END, b.end) / 60) * 60);
    }
    if (start !== null && validInterval(start, duration)) {
      first = Math.min(first, Math.floor(start / 60) * 60);
      last = Math.max(last, Math.ceil(Math.min(WORK_END, start + duration) / 60) * 60);
    }
    return [first, last];
  }
  function layout(bookings, first, last) {
    const blocks = bookings.filter(b => b.start != null && b.end != null && !['cancelled'].includes(b.status) && overlap(b.start, b.end, first, last))
      .map(b => ({ booking: b, start: Math.max(b.start, first), end: Math.min(b.end, last) }))
      .sort((a, b) => a.start - b.start || b.end - a.end || a.booking.id - b.booking.id);
    const laneEnds = [];
    for (const block of blocks) {
      let lane = laneEnds.findIndex(end => end <= block.start);
      if (lane === -1) lane = laneEnds.length;
      laneEnds[lane] = block.end;
      block.lane = lane;
    }
    return { blocks, lanes: Math.max(1, laneEnds.length) };
  }
  // Координата щелчка преобразуется в получасовой интервал рабочего дня.
  function slotAt(fraction, first, last) {
    const raw = first + Math.min(Math.max(fraction, 0), 0.999999) * (last - first);
    return Math.max(WORK_START, Math.min(WORK_END - 30, Math.floor(raw / 30) * 30));
  }
  const api = { WORK_START, WORK_END, clock, timeLabel, validInterval, overlap, availability, bounds, layout, slotAt };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.HallSchedule = api;
})(typeof window !== 'undefined' ? window : globalThis);
