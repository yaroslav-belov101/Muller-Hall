const test = require('node:test');
const assert = require('node:assert/strict');
const {overview,elapsed,zoomValue,retryDelay} = require('../static/staff/hall-experience.js');
const b = (id,start,end,extra={}) => ({id,start,end,status:'confirmed',day_offset:0,...extra});
test('nearest upcoming booking is ordered, even with earlier closed bookings', () => {
  const x = overview([b(4,900,960),b(1,600,700,{status:'completed'}),b(3,800,860),b(2,740,780)],720,true,720);
  assert.equal(x.next.id,2); assert.equal(x.key,'is-soon');
});
test('overdue seated guest stays occupied now, future is uncertain not guaranteed free', () => {
  const bookings=[b(1,600,660,{state:'seated'})];
  assert.equal(overview(bookings,720,true,720).key,'is-seated');
  assert.equal(overview(bookings,840,true,720).key,'is-unknown');
  assert.equal(overview(bookings,720,false,720).actual,null);
});
test('early seating is not marked free during planned continuation', () => {
  assert.equal(overview([b(1,900,1020,{state:'bill'})],840,true,800).key,'is-booked');
});
test('unknown-time and whole day never imply confirmed free interval', () => {
  assert.equal(overview([b(1,null,null)],800,true,720).key,'is-unknown');
  assert.equal(overview([b(1,600,660)],null,true,720).count,1);
  assert.equal(overview([b(1,600,660,{status:'cancelled'})],null,true,720).key,'is-free');
});
test('current booking is distinguished from next and actual', () => {
  const x=overview([b(1,600,800),b(2,900,1000)],700,true,700);
  assert.equal(x.current.id,1); assert.equal(x.next.id,2); assert.equal(x.actual,null);
});
test('timer uses actual server timestamps, including midnight and timezone offsets', () => {
  assert.equal(elapsed('2030-01-01T23:50:00+03:00','2030-01-02T00:05:00+03:00',60000),16);
  assert.equal(elapsed(null,'2030-01-02T00:05:00+03:00'),null);
  assert.equal(elapsed('2030-01-02T00:06:00+03:00','2030-01-02T00:05:00+03:00'),null);
});
test('zoom is bounded and retry backoff is capped', () => {
  assert.equal(zoomValue(12),50); assert.equal(zoomValue(300),200); assert.equal(zoomValue(87),85);
  assert.equal(retryDelay(0),5000); assert.equal(retryDelay(1),10000); assert.equal(retryDelay(40),60000);
});
