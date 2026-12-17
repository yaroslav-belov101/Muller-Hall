/* Чистая логика времени: минуты рабочего дня (00:00–03:59 относятся к предыдущему вечеру). */
(function (root) {
  'use strict';
  function mins(hhmm) {
    const [h, m] = hhmm.split(':').map(Number);
    const value = h * 60 + m;
    return value < 240 ? value + 1440 : value;
  }

  function bookingClass(b, at, defaultDuration, isToday, now) {
    if (b.status === 'completed' || b.status === 'cancelled') return '';
    const busy = b.state === 'bill' ? 'is-bill' : b.state === 'seated' ? 'is-seated' : b.status === 'new' ? 'is-pending' : 'is-booked';
    if (at === null || !b.time) return busy;
    const start = Number.isFinite(b.start) ? b.start : mins(b.time);
    // И координаты времени, и продолжительность уже в минутах.
    const end = Number.isFinite(b.end) ? b.end : start + Number(b.duration || defaultDuration || 120);
    if (b.state && isToday && at >= Math.min(start, now - 2) && at <= Math.max(end, now)) return busy;
    if (at >= start && at < end) return end - at <= 30 ? `${busy} is-ending` : busy;
    return start > at && start - at <= 60 ? 'is-soon' : '';
  }

  const api = { mins, bookingClass };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.HallTime = api;
})(typeof window !== 'undefined' ? window : globalThis);
