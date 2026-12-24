const test = require('node:test');
const assert = require('node:assert/strict');
const {isAssigned, canShowShift} = require('../static/staff/hall-access.js');
const waiter = { canServe: true, canAssign: false, isToday: true, myTableIds: [1,2] };
const b = { table_id: 1, tables: [], status: 'confirmed', state: '', day_offset: 0 };
test('официант видит действия только для своей полной группы столов', () => {
  assert.equal(isAssigned(waiter, 1), true);
  assert.equal(isAssigned(waiter, 3), false);
  assert.equal(canShowShift(waiter,b), true);
  assert.equal(canShowShift(waiter,{...b,tables:[2]}), true);
  assert.equal(canShowShift(waiter,{...b,tables:[3]}), false);
  assert.equal(canShowShift({...waiter,myTableIds:[]},b), false);
});
test('официант обслуживает только разрешённую бронь текущего рабочего дня', () => {
  for (const patch of [{status:'new'}, {status:'completed'}, {status:'cancelled'}, {day_offset:1}, {status:'in_progress'}]) {
    assert.equal(canShowShift(waiter,{...b,...patch}), false);
  }
  assert.equal(canShowShift({...waiter,isToday:false},b), false);
  assert.equal(canShowShift(waiter,{...b,status:'in_progress',state:'bill'}), true);
});
test('администратор не ограничен назначениями, но без права обслуживания кнопок нет', () => {
  assert.equal(canShowShift({canServe:true,canAssign:true},b), true);
  assert.equal(canShowShift({canServe:false,canAssign:true},b), false);
  assert.equal(canShowShift({canServe:true,canAssign:true},{...b,status:'cancelled'}), false);
});
