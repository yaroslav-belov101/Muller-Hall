const { createRetryTracker } = require('../static/site/request-retry.js');
const { test } = require('node:test');
const assert = require('node:assert/strict');

test('network retries reuse a key; changes and successful submissions get a new key', () => {
  let n = 0;
  const tracker = createRetryTracker(() => String(++n));
  const original = { mode: 'scheduled', time: '18:00' };
  const first = tracker.prepare(original);
  assert.deepEqual(tracker.prepare({ ...original }), first);
  assert.equal(original.submission_key, undefined);
  const changed = tracker.prepare({ ...original, time: '19:00' });
  assert.notEqual(changed.submission_key, first.submission_key);
  tracker.reset();
  assert.notEqual(tracker.prepare(original).submission_key, changed.submission_key);
});

test('default key is a random UUID v4', () => {
  const tracker = createRetryTracker();
  const first = tracker.prepare({ mode: 'review' }).submission_key;
  assert.match(first, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  tracker.reset();
  assert.notEqual(tracker.prepare({ mode: 'review' }).submission_key, first);
});
