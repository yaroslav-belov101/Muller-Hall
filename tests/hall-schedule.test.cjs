const test = require('node:test');
const assert = require('node:assert/strict');
const S = require('../static/staff/hall-schedule.js');
const table = { bookable:true, is_active:true, seats:6 };
const b = (start,end,extra={}) => ({ id:1,start,end,status:'confirmed',state:'',day_offset:0,...extra });
const find = (bookings,start=1080,duration=120,guests=4,t=table,today=false,now=1000) => S.availability(t,bookings,start,duration,guests,today,now);

test('подбор проверяет весь интервал, а не только начало', () => {
  assert.equal(find([b(1140,1260)]),'busy');
  assert.equal(find([b(960,1080)]),'free');
  assert.equal(find([b(1200,1260)]),'free');
  assert.equal(find([b(1199,1260)]),'busy');
});
test('места и неизвестная вместимость не считаются свободными автоматически', () => {
  assert.equal(find([],1080,120,7),'small');
  assert.equal(find([],1080,120,4,{...table,seats:null}),'capacity');
  assert.equal(find([],1080,120,0,{...table,seats:null}),'free');
  assert.equal(find([],1080,120,4,{...table,is_active:false}),'unavailable');
  assert.equal(find([],1080,120,4,{...table,bookable:false}),'unavailable');
});
test('отменённые и завершённые брони не мешают подбору', () => {
  assert.equal(find([b(1080,1200,{status:'completed'}),b(1080,1200,{status:'cancelled'})]),'free');
  assert.equal(find([b(1080,1200,{status:'new'})]),'busy');
});
test('неизвестное время и соседние рабочие даты', () => {
  assert.equal(find([b(null,null)]),'unknown');
  assert.equal(find([b(null,null,{day_offset:1440})],1560,180),'unknown');
  assert.equal(find([b(1640,1800,{day_offset:1440})],1560,120),'busy');
  assert.equal(find([b(120,300,{day_offset:-1440})],240,60),'busy');
});
test('реальная занятость: ранняя рассадка и задержка гостей', () => {
  const early=b(1140,1260,{state:'seated'});
  assert.equal(find([early],1080,30,4,table,true,1080),'busy');
  assert.equal(find([b(900,1000,{state:'bill'})],1080,60,4,table,true,1080),'busy');
  assert.equal(find([b(900,1000,{state:'bill'})],1140,60,4,table,true,1080),'unknown');
});
test('полночь и границы рабочего дня', () => {
  assert.equal(S.clock(1500),'01:00');
  assert.equal(S.timeLabel(1500),'01:00 +1');
  assert.equal(S.validInterval(1679,480),true);
  assert.equal(S.validInterval(1680,120),false);
  assert.equal(S.validInterval(720,0),false);
  assert.equal(S.validInterval(720,45),false);
  assert.equal(S.slotAt(0.99999,720,1680),1650);
});
test('пересечения распределены по дорожкам и не накладываются друг на друга', () => {
  const result=S.layout([b(720,840,{id:1}),b(750,780,{id:2}),b(780,840,{id:3}),b(840,900,{id:4})],720,1560);
  assert.equal(result.lanes,2);
  assert.deepEqual(result.blocks.map(x=>x.lane),[0,1,1,0]);
  assert.equal(S.layout([b(700,740)],720,1560).blocks[0].start,720);
  assert.equal(S.layout([b(null,null)],720,1560).blocks.length,0);
});
test('шкала расширяется для ранних, поздних событий и выбранного интервала', () => {
  assert.deepEqual(S.bounds([]),[720,1560]);
  assert.deepEqual(S.bounds([b(330,390),b(1500,1650)]),[300,1680]);
  assert.deepEqual(S.bounds([],660,60),[660,1560]);
});
