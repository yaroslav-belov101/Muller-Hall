(() => {
  'use strict';
  const form = document.querySelector('#move-form');
  if (!form) return;
  const details = document.querySelector('#move-details');
  const date = form.elements.date;
  const time = form.elements.time;
  const box = form.querySelector('#move-options-box');
  const grid = form.querySelector('#move-options');
  const alternatives = form.querySelector('#move-alternatives');
  const message = form.querySelector('#move-message');
  const submit = form.querySelector('button[type=submit]');
  let controller, serial = 0, loaded = false;
  function select(slot, button) {
    time.value = slot.time;
    grid.querySelectorAll('button').forEach(item => item.setAttribute('aria-pressed', String(item === button)));
    submit.disabled = false;
    message.textContent = 'Выбрано ' + slot.time + (slot.next_day ? ' (+1 день)' : '') + '.';
  }
  async function load(preferred = '') {
    loaded = true;
    const run = ++serial;
    controller?.abort();
    grid.replaceChildren();
    alternatives.replaceChildren();
    time.value = '';
    submit.disabled = true;
    box.hidden = false;
    message.textContent = 'Проверяем расписание…';
    if (!date.checkValidity()) { message.textContent = 'Выберите дату в доступном диапазоне.'; return; }
    controller = new AbortController();
    const params = new URLSearchParams({date: date.value});
    if (preferred) params.set('preferred', preferred);
    try {
      const response = await fetch(form.dataset.optionsUrl + '?' + params, {cache:'no-store', credentials:'same-origin', signal:controller.signal});
      const data = await response.json();
      if (run !== serial) return;
      if (!response.ok || !Array.isArray(data.slots)) throw new Error(data.error || 'Расписание недоступно.');
      const free = data.slots.filter(slot => slot.status === 'available');
      message.textContent = free.length ? 'Выберите свободное время.' : 'Нет свободных интервалов. Проверьте альтернативы или другую дату.';
      for (const slot of free) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'wizard-slot';
        button.textContent = slot.time + (slot.next_day ? ' +1' : '');
        button.setAttribute('aria-pressed', 'false');
        button.addEventListener('click', () => select(slot, button));
        grid.append(button);
        if (preferred === slot.time) select(slot, button);
      }
      for (const alt of data.alternatives || []) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'wizard-alternative';
        button.textContent = alt.date.split('-').reverse().join('.') + ' · ' + alt.time + (alt.next_day ? ' +1' : '');
        button.addEventListener('click', () => { date.value = alt.date; load(alt.time); });
        alternatives.append(button);
      }
    } catch (error) {
      if (run !== serial || error.name === 'AbortError') return;
      message.textContent = 'Не удалось получить расписание. Измените дату или укажите время вручную.';
      submit.disabled = false;  // manual fallback still receives server validation
    }
  }
  details.addEventListener('toggle', () => { if (details.open && !loaded) load(); });
  date.addEventListener('change', () => load());
  time.addEventListener('input', () => {
    grid.querySelectorAll('button').forEach(item => item.setAttribute('aria-pressed', 'false'));
    submit.disabled = !time.checkValidity();
  });
})();
