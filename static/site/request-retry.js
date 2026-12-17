/* One cryptographically random key per unchanged form submission (including network retries).
   Stored in memory only, never in URLs or localStorage. */
(function (root) {
  function randomKey() {
    const bytes = root.crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 15) | 64;
    bytes[8] = (bytes[8] & 63) | 128;
    const hex = Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('');
    return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-');
  }

  function createRetryTracker(generateKey = randomKey) {
    let lastPayload = null, key = null;
    return {
      prepare(data) {
        const payload = JSON.stringify(data);
        if (!key || payload !== lastPayload) {
          key = generateKey();
          lastPayload = payload;
        }
        return { ...data, submission_key: key };
      },
      reset() { lastPayload = null; key = null; },
    };
  }

  if (typeof module !== 'undefined' && module.exports) module.exports = { createRetryTracker };
  else root.MullerRequestRetry = { createRetryTracker };
})(globalThis);
