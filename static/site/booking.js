(() => {
  'use strict';
  const dialog = document.querySelector('#booking-dialog');
  if (!dialog) return;
  const form = dialog.querySelector('#booking-form');
  const fields = form.elements;
  const panels = [...form.querySelectorAll('.wizard-panel')];
  const steps = [...form.querySelectorAll('.wizard-steps li')];
  const progress = form.querySelector('.wizard-steps');
  const actions = form.querySelector('.wizard-actions');
  const next = form.querySelector('#booking-next');
  const back = form.querySelector('#booking-back');
  const submit = form.querySelector('#booking-submit');
  const close = form.querySelector('.dialog-close');
  const errorBox = form.querySelector('#booking-error');
  const slots = form.querySelector('#booking-slots');
  const message = form.querySelector('#booking-slot-message');
  const retry = form.querySelector('#booking-retry');
  const legend = form.querySelector('#booking-legend');
  const success = form.querySelector('#booking-success');
  const names = { table: 'Ресторан', bowling: 'Боулинг', billiards: 'Бильярд' };
  const labels = { available: 'Свободно по расписанию', review: 'Требует уточнения', unavailable: 'Занято' };
  const retryTracker = window.MullerRequestRetry.createRetryTracker();
  let step = 0, selected = null, controller, sequence = 0, sending = false, completed = false;

  function error(text = '') {
    errorBox.textContent = text;
    errorBox.hidden = !text;
    if (text) errorBox.scrollIntoView({ block: 'nearest' });
  }

  function showStep(index, focus = true) {
    step = index;
    panels.forEach((panel, i) => { panel.hidden = i !== index; });
    steps.forEach((item, i) => {
      if (i === index) item.setAttribute('aria-current', 'step');
      else item.removeAttribute('aria-current');
      item.classList.toggle('is-complete', i < index);
    });
    back.hidden = index === 0;
    next.hidden = index === 2;
    submit.hidden = index !== 2;
    next.disabled = index === 1 && !selected;
    error();
    if (focus) panels[index].querySelector('h4')?.focus({ preventScroll: true });
    dialog.scrollTop = 0;
  }

  function resetSlots() {
    selected = null;
    fields.time.value = '';
    slots.replaceChildren();
    next.disabled = true;
    legend.hidden = true;
    retry.hidden = true;
  }

  function scheduleValid() {
    return [fields.date, fields.people, fields.duration].every(field => field.checkValidity());
  }

  async function loadSlots() {
    const run = ++sequence;
    controller?.abort();
    resetSlots();
    error();
    if (!scheduleValid()) {
      message.textContent = 'Укажите дату, количество гостей (1–30) и продолжительность.';
      return;
    }
    message.textContent = 'Проверяем расписание…';
    slots.setAttribute('aria-busy', 'true');
    controller = new AbortController();
    const query = new URLSearchParams({
      service: fields.service.value,
      date: fields.date.value,
      people: fields.people.value,
      duration: fields.duration.value,
    });
    try {
      const response = await fetch(form.dataset.availabilityUrl + '?' + query, {
        signal: controller.signal, cache: 'no-store', credentials: 'same-origin'
      });
      const data = await response.json();
      if (!response.ok || !Array.isArray(data.slots)) throw new Error(data.error || 'Не удалось получить расписание.');
      if (run !== sequence || step !== 1) return;
      const showAlternatives = () => {
        for (const option of (data.alternatives || [])) {
          const button = document.createElement('button');
          button.type = 'button';
          button.className = 'wizard-slot';
          button.textContent = option.date.split('-').reverse().join('.') + ' · ' + option.time + (option.next_day ? ' (+1 день)' : '');
          button.addEventListener('click', () => { fields.date.value = option.date; loadSlots(); });
          slots.append(button);
        }
      };
      if (!data.slots.length) {
        showAlternatives();
        message.textContent = 'Нет интервалов на выбранную дату и длительность. Измените параметры.';
        return;
      }
      message.textContent = 'Выберите один из интервалов.';
      legend.hidden = false;
      data.slots.forEach(slot => {
        if (!labels[slot.status]) return;
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'wizard-slot';
        button.dataset.status = slot.status;
        button.dataset.time = slot.time;
        button.textContent = slot.time;
        if (slot.next_day) {
          const late = document.createElement('small');
          late.textContent = ' +1';
          button.append(late);
        }
        button.disabled = slot.status === 'unavailable';
        button.setAttribute('aria-label', slot.time + (slot.next_day ? ', следующий день' : '') + ' — ' + labels[slot.status]);
        button.setAttribute('aria-pressed', 'false');
        button.addEventListener('click', () => {
          selected = slot;
          fields.time.value = slot.time;
          slots.querySelectorAll('button').forEach(item => item.setAttribute('aria-pressed', String(item === button)));
          next.disabled = false;
          message.textContent = slot.status === 'review'
            ? slot.time + ' — администратор уточнит наличие мест.'
            : slot.time + ' — свободно по расписанию, требуется подтверждение.';
        });
        slots.append(button);
      });
      showAlternatives();
      if (!data.slots.some(slot => slot.status !== 'unavailable')) {
        message.textContent = 'Все интервалы заняты. Попробуйте другую дату или длительность.';
      }
    } catch (e) {
      if (run !== sequence || e.name === 'AbortError') return;
      message.textContent = e instanceof TypeError ? 'Нет соединения. Попробуйте обновить расписание.' : e.message;
      retry.hidden = false;
    } finally {
      if (run === sequence) slots.removeAttribute('aria-busy');
    }
  }

  function summary() {
    const day = fields.date.value.split('-').reverse().join('.');
    const duration = fields.duration.selectedOptions[0].textContent;
    return names[fields.service.value] + ' · ' + day + ' в ' + fields.time.value +
      (selected?.next_day ? ' (+1 день)' : '') + ' · ' + fields.people.value + ' гост. · ' + duration;
  }

  function openBooking(service) {
    if (completed) {
      form.reset();
      completed = false;
      selected = null;
      success.hidden = true;
      progress.hidden = false;
      actions.hidden = false;
    }
    if (service && names[service]) fields.service.value = service;
    showStep(0, false);
    if (!dialog.open) dialog.showModal();
    panels[0].querySelector('h4').focus({ preventScroll: true });
  }

  document.querySelectorAll('a[href="#booking"]').forEach(trigger => {
    trigger.addEventListener('click', event => {
      event.preventDefault();
      openBooking(trigger.dataset.service);
    });
  });
  if (location.hash === '#booking') {
    openBooking();
    history.replaceState(null, '', location.pathname + location.search);
  }
  close.addEventListener('click', () => { if (!sending) dialog.close(); });
  dialog.addEventListener('cancel', event => { if (sending) event.preventDefault(); });
  dialog.addEventListener('close', () => { ++sequence; controller?.abort(); });
  form.querySelector('.wizard-banquet').addEventListener('click', () => dialog.close());
  form.querySelector('#booking-done').addEventListener('click', () => dialog.close());
  retry.addEventListener('click', loadSlots);
  [fields.date, fields.people, fields.duration].forEach(field => field.addEventListener('change', loadSlots));
  next.addEventListener('click', () => {
    if (step === 0) {
      showStep(1);
      loadSlots();
    } else if (step === 1 && selected && scheduleValid()) {
      form.querySelector('#booking-summary').textContent = summary();
      showStep(2);
    }
  });
  back.addEventListener('click', () => {
    if (step === 2) {
      showStep(1);
      loadSlots();
    } else if (step === 1) {
      ++sequence;
      controller?.abort();
      showStep(0);
    }
  });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (step !== 2 || !selected || sending || completed) return;
    if (![fields.name, fields.phone, fields.comment, fields.consent].every(field => field.reportValidity())) return;
    if (!/^[0-9+()\- ]+$/.test(fields.phone.value) || !/^\d{10,15}$/.test(fields.phone.value.replace(/\D/g, ''))) {
      error('Проверьте номер телефона: необходимо от 10 до 15 цифр.');
      fields.phone.focus();
      return;
    }
    const data = Object.fromEntries(new FormData(form));
    data.mode = 'scheduled';
    const csrf = document.cookie.split('; ').find(row => row.startsWith('csrftoken='));
    sending = true;
    submit.disabled = true;
    close.disabled = true;
    back.disabled = true;
    submit.textContent = 'Отправляем…';
    error();
    try {
      const response = await fetch(form.dataset.submitUrl, {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf ? decodeURIComponent(csrf.slice(10)) : '' },
        body: JSON.stringify(retryTracker.prepare(data))
      });
      const result = await response.json().catch(() => ({}));
      if (response.status === 409 && result.code === 'idempotency_conflict') {
        retryTracker.reset();
        error(result.error);
        return;
      }
      if (response.status === 409) {
        showStep(1);
        await loadSlots();
        error(result.error || 'Интервал больше недоступен. Выберите другое время.');
        return;
      }
      if (!response.ok || !result.ok) throw new Error(result.error || 'Не удалось отправить заявку.');
      retryTracker.reset();
      completed = true;
      panels.forEach(panel => panel.hidden = true);
      progress.hidden = true;
      actions.hidden = true;
      success.hidden = false;
      form.querySelector('#booking-success-summary').textContent = summary();
      const link = form.querySelector('#booking-status-link');
      link.hidden = !result.status_url;
      form.querySelector('#booking-status-note').hidden = !result.status_url;
      if (result.status_url) link.href = result.status_url;
      form.querySelector('#success-title').focus({ preventScroll: true });
      dialog.scrollTop = 0;
    } catch (e) {
      error(e instanceof TypeError ? 'Нет соединения. Проверьте интернет или позвоните нам.' : e.message);
    } finally {
      sending = false;
      submit.disabled = false;
      close.disabled = false;
      back.disabled = false;
      submit.textContent = 'Отправить заявку';
    }
  });
})();
