/* Progressive enhancement: the server still validates every selection and version. */
(function () {
  'use strict';
  function selectionInfo(checked) {
    const total = checked.length;
    const count = checked.filter(Boolean).length;
    return { total, count, all: total > 0 && total === count };
  }
  if (typeof module !== 'undefined' && module.exports) module.exports = { selectionInfo };
  if (typeof document === 'undefined') return;
  const form = document.getElementById('menu-bulk');
  if (!form) return;
  const boxes = Array.from(document.querySelectorAll('input[type="checkbox"][form="menu-bulk"][name="selection"]'));
  const toggle = form.querySelector('[data-select-page]');
  const counter = form.querySelector('[data-selection-count]');
  const submit = form.querySelector('button[type="submit"]');
  const action = form.elements.action;
  const target = form.elements.target_section;
  if (!toggle || !counter || !submit || !action) return;
  const info = () => selectionInfo(boxes.map(box => box.checked));
  function refresh() {
    const state = info();
    counter.textContent = 'Выбрано: ' + state.count + ' из ' + state.total;
    toggle.textContent = state.all ? 'Снять выбор' : 'Выбрать все на странице';
    submit.disabled = state.count === 0;
    if (target) {
      target.disabled = action.value !== 'move';
      target.required = action.value === 'move';
      target.closest('label').hidden = action.value !== 'move';
    }
  }
  toggle.hidden = counter.hidden = false;
  toggle.addEventListener('click', () => {
    const selected = !info().all;
    boxes.forEach(box => { box.checked = selected; });
    refresh();
  });
  boxes.forEach(box => box.addEventListener('change', refresh));
  action.addEventListener('change', refresh);
  window.addEventListener('pageshow', refresh);
  refresh();
})();
