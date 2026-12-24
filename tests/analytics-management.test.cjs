const test = require('node:test');
const assert = require('node:assert/strict');
const {seriesData}=require('../static/staff/analytics-management.js');
test('series switches use independent scales with no over-100 bars',()=>{
  const rows=[{label:'01.01',bookings:10,completed:5,cancelled:4,no_show:2,guests:40},
              {label:'02.01',bookings:5,completed:5,cancelled:2,no_show:0,guests:4}];
  assert.deepEqual(seriesData(rows,'visits').rows[0].bars.map(x=>x.height),[100,50]);
  assert.deepEqual(seriesData(rows,'cancellations').rows[0].bars.map(x=>x.height),[100,50]);
  assert.deepEqual(seriesData(rows,'guests').rows[1].bars.map(x=>x.height),[10]);
});
test('empty, zero and malformed values draw no misleading bars',()=>{
  assert.equal(seriesData([],'visits').rows.length,0);
  assert.deepEqual(seriesData([{label:'A',bookings:-5,completed:null}],'other').rows[0].bars.map(x=>x.height),[0,0]);
});
