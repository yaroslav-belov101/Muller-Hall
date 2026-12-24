/* Presentation-only authorization. Every operation is still checked on the server. */
(function (root) {
  'use strict';
  function isAssigned(snapshot, tableId) {
    return Array.isArray(snapshot.myTableIds) && snapshot.myTableIds.includes(tableId);
  }
  function canShowShift(snapshot, booking) {
    if (!snapshot.canServe || !booking.table_id || ['completed', 'cancelled'].includes(booking.status)) return false;
    // Managers may also join/split future reservations, but cannot seat them before the shift.
    if (snapshot.canAssign) return true;
    if (!snapshot.isToday || booking.day_offset !== 0) return false;
    if (!(booking.status === 'confirmed' || (booking.status === 'in_progress' && ['seated', 'bill'].includes(booking.state)))) return false;
    return [booking.table_id, ...(booking.tables || [])].every(id => isAssigned(snapshot, id));
  }
  const api = { isAssigned, canShowShift };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.HallAccess = api;
})(typeof window !== 'undefined' ? window : globalThis);
