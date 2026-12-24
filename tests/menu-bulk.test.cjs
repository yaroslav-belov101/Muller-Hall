const { test } = require('node:test');
const assert = require('node:assert/strict');
const { selectionInfo } = require('../static/staff/menu-bulk.js');
test('selection counts accurately on an empty or partially selected page', () => {
  assert.deepEqual(selectionInfo([]), {total:0,count:0,all:false});
  assert.deepEqual(selectionInfo([true,false,true]), {total:3,count:2,all:false});
});
test('all selected and cleared are distinct', () => {
  assert.deepEqual(selectionInfo([true,true]), {total:2,count:2,all:true});
  assert.deepEqual(selectionInfo([false,false]), {total:2,count:0,all:false});
});
