const test = require('node:test');
const assert = require('node:assert/strict');
const { mins, bookingClass } = require('../static/staff/hall-time.js');
const classify = (b, at, opts = {}) => bookingClass(b, at === null ? null : mins(at), 120, opts.today || false, mins(opts.now || '20:00'));
const booking = { status: 'confirmed', time: '18:00', duration: 120 };

test('2-hour reservation ends at 20:00, not 120 hours later', () => {
  assert.equal(classify(booking, '16:59'), '');
  assert.equal(classify(booking, '17:00'), 'is-soon');
  assert.equal(classify(booking, '18:00'), 'is-booked');
  assert.equal(classify(booking, '19:30'), 'is-booked is-ending');
  assert.equal(classify(booking, '20:00'), '');
  assert.equal(classify(booking, '21:00'), '');
});
test('default duration and 30/90/240-minute bookings', () => {
  for (const [duration, end] of [[null, '20:00'], [30, '18:30'], [90, '19:30'], [240, '22:00']]) {
    assert.equal(classify({ ...booking, duration }, end), '');
  }
});
test('midnight and working-date boundary', () => {
  const b = { ...booking, time: '23:30', duration: 120 };
  assert.equal(mins('01:00'), 1500);
  assert.equal(mins('04:00'), 240);
  assert.equal(classify(b, '00:30'), 'is-booked');
  assert.equal(classify(b, '01:00'), 'is-booked is-ending');
  assert.equal(classify(b, '01:30'), '');
});
test('actual seated guests remain occupied after scheduled ending', () => {
  assert.equal(classify({ ...booking, state: 'seated' }, '22:00', { today: true, now: '22:00' }), 'is-seated');
  assert.equal(classify({ ...booking, state: 'bill' }, '22:00', { today: true, now: '22:00' }), 'is-bill');
});
test('closed, pending, unknown time and whole-day views', () => {
  for (const status of ['completed', 'cancelled']) {
    assert.equal(classify({ ...booking, status }, null), '');
  }
  assert.equal(classify({ ...booking, status: 'new' }, '18:30'), 'is-pending');
  assert.equal(classify({ ...booking, time: '' }, '14:00'), 'is-booked');
  assert.equal(classify(booking, null), 'is-booked');
});
