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
  const alternatives = form.querySelector('#booking-alternatives');
  const alternativeSlots = form.querySelector('#booking-alternative-slots');
  const waitlist = form.querySelector('#booking-waitlist');
  const waitTime = form.querySelector('#booking-wait-time');
  const names = { table: 'Ресторан', bowling: 'Боулинг', billiards: 'Бильярд' };
  const labels = { available: 'Свободно по расписанию', review: 'Требует уточнения', unavailable: 'Занято' };
  const retryTracker = window.MullerRequestRetry.createRetryTracker();
  let step = 0, selected = null, controller, sequence = 0, sending = false, completed = false;
  const submitLabel = () => selected?.waitlist ? 'Встать в лист ожидания' : 'Отправить заявку';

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
    submit.textContent = submitLabel();
    next.textContent = selected?.waitlist && index === 1 ? 'В лист ожидания →' : 'Продолжить →';
    next.disabled = index === 1 && !selected;
    error();
    if (focus) panels[index].querySelector('h4')?.focus({ preventScroll: true });
    dialog.scrollTop = 0;
  }

  function resetSlots() {
    selected = null;
    fields.time.value = '';
    slots.replaceChildren();
    slots.removeAttribute('aria-busy');
    alternativeSlots.replaceChildren();
    alternatives.hidden = true;
    waitlist.hidden = true;
    waitTime.replaceChildren(new Option('Выберите занятое время', ''));
    next.textContent = 'Продолжить →';
    next.disabled = true;
    legend.hidden = true;
    retry.hidden = true;
  }

  function scheduleValid() {
    return [fields.date, fields.people, fields.duration].every(field => field.checkValidity());
  }

  async function loadSlots(preferred = '', selectionMode = '') {
    if (typeof preferred !== 'string') preferred = '';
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
    if (preferred) query.set('preferred', preferred);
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
          button.className = 'wizard-alternative';
          button.textContent = option.date.split('-').reverse().join('.') + ' · ' + option.time + (option.next_day ? ' (+1 день)' : '');
          button.addEventListener('click', () => { fields.date.value = option.date; loadSlots(option.time, 'normal'); });
          alternativeSlots.append(button);
        }
        alternatives.hidden = !alternativeSlots.children.length;
      };
      const select = (slot, button, waiting = false) => {
        selected = { ...slot, waitlist: waiting };
        fields.time.value = slot.time;
        slots.querySelectorAll('button').forEach(item => item.setAttribute('aria-pressed', String(item === button)));
        if (!waiting) waitTime.value = '';
        next.disabled = false;
        next.textContent = waiting ? 'В лист ожидания →' : 'Продолжить →';
        message.textContent = waiting ? slot.time + ' — лист ожидания, без бронирования.' :
          slot.status === 'review' ? slot.time + ' — администратор уточнит наличие мест.' :
          slot.time + ' — свободно по расписанию, требуется подтверждение.';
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
        button.addEventListener('click', () => select(slot, button));
        if (slot.status === 'unavailable') {
          waitTime.add(new Option(slot.time + (slot.next_day ? ' (+1 день)' : ''), slot.time));
          waitlist.hidden = false;
        }
        slots.append(button);
      });
      showAlternatives();
      const desired = data.slots.find(slot => slot.time === preferred);
      if (desired && selectionMode === 'waitlist' && desired.status === 'unavailable') {
        waitTime.value = desired.time;
        select(desired, null, true);
      } else if (desired && selectionMode && desired.status !== 'unavailable') {
        select(desired, [...slots.querySelectorAll('button')].find(b => b.dataset.time === desired.time));
      }
      if (!selected && !data.slots.some(slot => slot.status !== 'unavailable')) {
        message.textContent = 'Все интервалы заняты. Выберите альтернативу или лист ожидания.';
      }
    } catch (e) {
      if (run !== sequence || e.name === 'AbortError') return;
      message.textContent = e instanceof TypeError ? 'Нет соединения. Попробуйте обновить расписание.' : e.message;
      retry.hidden = false;
    } finally {
      if (run === sequence) slots.removeAttribute('aria-busy');
    }
  }

  let comboSeq = 0;
  const combo = form.querySelector('#combo');
  if (combo) fields.extra_service.onchange = async () => {
    const id = ++comboSeq;
    const service = fields.extra_service.value;
    const clock = fields.extra_time;
    clock.disabled = true;
    clock.replaceChildren(new Option(service ? 'Загрузка…' : 'Выберите услугу',''));
    if (!service) return;
    const query = new URLSearchParams({service});
    for (const k of ['date','people','duration']) query.set(k,fields[k].value);
    try {
      const res = await fetch(form.dataset.availabilityUrl+'?'+query);
      const data = await res.json();
      if(id!==comboSeq) return;
      if(!res.ok) throw Error();
      const slots = data.slots.filter(t=>t.status!=='unavailable');
      clock.replaceChildren(new Option(slots.length?'Выберите время':'Нет интервалов',''));
      for (const slot of slots) clock.add(new Option(slot.time+(slot.next_day?' (+1 день)':'')+(slot.status==='review'?' · уточнить':''),slot.time));
      clock.disabled=!slots.length;
    } catch { if(id===comboSeq) clock.replaceChildren(new Option('Выберите услугу повторно','')); }
  };

  let placeRequest = 0;
  async function loadPlaces() {
    const id = ++placeRequest;
    const picker = form.querySelector('#seat-picker');
    const map = form.querySelector('#seat-map');
    const choice = fields.place;
    picker.hidden = true;
    choice.replaceChildren(new Option('Подобрать автоматически', ''));
    map.replaceChildren();
    if (selected.waitlist) return;
    const query = new URLSearchParams();
    for (const k of ['service','date','time','people','duration']) query.set(k, fields[k].value);
    try {
      const res = await fetch('/api/places/?' + query);
      if (!res.ok) return;
      const {places} = await res.json();
      if (id !== placeRequest || !places.length) return;
      choice.onchange = () => [...map.children].forEach(b => b.setAttribute('aria-pressed',String(b.value === choice.value)));
      places.forEach(t => {
        const option = new Option(t.label + (t.seats ? ' · ' + t.seats + ' мест' : '') + (t.free ? '' : ' · недоступно'),t.label);
        option.disabled = !t.free;
        choice.add(option);
        if(t.label === choice.dataset.favorite){
          option.textContent += ' · любимое';
          if(t.free) choice.value = t.label;
        }
        const b = document.createElement('button');
        b.type='button'; b.textContent=t.label; b.value=t.label; b.disabled=!t.free;
        b.style.left=t.x+'px'; b.style.top=t.y+'px';
        b.onclick=()=>{choice.value=t.label;choice.onchange();};
        map.append(b);
      });
      const requested = new URLSearchParams(location.search).get("place");
      if (requested && places.some(t=>t.label===requested && t.free)) choice.value=requested;
      choice.onchange();
      picker.hidden=false;
    } catch { /* Automatic assignment remains available. */ }
  }

  function summary() {
    const day = fields.date.value.split('-').reverse().join('.');
    const duration = fields.duration.selectedOptions[0].textContent;
    return (selected?.waitlist ? 'Лист ожидания · ' : '') + names[fields.service.value] + ' · ' + day + ' в ' + fields.time.value +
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
    const params = new URLSearchParams(location.search);
    if (Object.hasOwn(names,params.get('repeat'))) {
      const count = Number(params.get('people'));
      if (count >= 1 && count <= 30) fields.people.value = count;
      if ([...fields.duration.options].some(o => o.value === params.get('duration'))) fields.duration.value = params.get('duration');
      if(params.get('date')) fields.date.value=params.get('date');
      openBooking(params.get('repeat'));
    } else openBooking();
    history.replaceState(null, '', location.pathname + location.search);
  }
  close.addEventListener('click', () => { if (!sending) dialog.close(); });
  dialog.addEventListener('cancel', event => { if (sending) event.preventDefault(); });
  dialog.addEventListener('close', () => { ++sequence; controller?.abort(); });
  form.querySelector('.wizard-banquet').addEventListener('click', () => dialog.close());
  form.querySelector('#booking-done').addEventListener('click', () => dialog.close());
  retry.addEventListener('click', () => loadSlots());
  waitTime.addEventListener('change', () => {
    if (waitTime.value) loadSlots(waitTime.value, 'waitlist');
    else loadSlots();
  });
  [fields.date, fields.people, fields.duration].forEach(field => field.addEventListener('change', loadSlots));
  next.addEventListener('click', () => {
    if (step === 0) {
      showStep(1);
      const preset = new URLSearchParams(location.search);
      loadSlots(preset.get('time')||'', 'normal');
    } else if (step === 1 && selected && scheduleValid()) {
      form.querySelector('#booking-summary').textContent = summary();
      form.querySelector('#booking-contact-note').textContent = selected.waitlist ? 'Место не резервируется. Сохраните ссылку для проверки доступности.' : 'Администратор свяжется с вами для подтверждения.';
      if (combo) {
        combo.open=false;
        combo.hidden=selected.waitlist;
        fields.extra_service.value='';
        for(const option of fields.extra_service.options) option.disabled=option.value===fields.service.value;
        fields.extra_service.onchange();
      }
      loadPlaces();
      showStep(2);
    }
  });
  back.addEventListener('click', () => {
    if (step === 2) {
      showStep(1);
      const preset = new URLSearchParams(location.search);
      loadSlots(preset.get('time')||'', 'normal');
    } else if (step === 1) {
      ++sequence;
      controller?.abort();
      showStep(0);
    }
  });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (step !== 2 || !selected || sending || completed) return;
    if (![fields.name, fields.phone, fields.comment, fields.consent, fields.reminder_email].filter(Boolean).every(field => field.reportValidity())) return;
    if (!/^[0-9+()\- ]+$/.test(fields.phone.value) || !/^\d{10,15}$/.test(fields.phone.value.replace(/\D/g, ''))) {
      error('Проверьте номер телефона: необходимо от 10 до 15 цифр.');
      fields.phone.focus();
      return;
    }
    const data = Object.fromEntries(new FormData(form));
    if(data.extra_service && !data.extra_time){combo.open=true;error('Выберите время дополнительной услуги.');return;}
    data.mode = selected.waitlist ? 'waitlist' : 'scheduled';
    const csrf = document.cookie.split('; ').find(row => row.startsWith('csrftoken='));
    sending = true;
    submit.disabled = true;
    close.disabled = true;
    back.disabled = true;
    submit.textContent = 'Отправляем…';
    error();
    try {
      const response = await fetch(selected.waitlist ? form.dataset.waitlistUrl : form.dataset.submitUrl, {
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
      form.querySelector('#success-title').textContent = result.waitlist ? 'Вы в листе ожидания' : 'Заявка отправлена';
      form.querySelector('#booking-success-message').textContent = result.waitlist
        ? 'Сохраните ссылку и проверяйте доступность. Когда время освободится, отправьте заявку. Стол пока не зарезервирован.'
        : 'Спасибо! Администратор свяжется с вами. Посещение пока не подтверждено.';
      form.querySelector('#booking-success-summary').textContent = summary();
      if(data.extra_service){
        form.querySelector('#success-title').textContent='Обе заявки отправлены';
        form.querySelector('#booking-success-summary').textContent+=' + '+names[data.extra_service]+' в '+data.extra_time;
        result.status_url='/my/#visits';
      }
      const link = form.querySelector('#booking-status-link');
      link.textContent = data.extra_service ? 'Открыть обе заявки' : result.waitlist ? 'Открыть лист ожидания' : 'Проверить статус заявки';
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
      submit.textContent = submitLabel();
    }
  });
})();
