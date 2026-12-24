(() => {
  const data = JSON.parse(document.getElementById('hall-data').textContent);
  const PW = data.plan.w, PH = data.plan.h, GRID = 5;
  const canvas = document.getElementById('hall-canvas');
  const woodTexture = canvas.dataset.tableWood || '';
  if (woodTexture) canvas.style.setProperty('--hall-table-wood', `url("${woodTexture}")`);
  const side = document.getElementById('hall-side');
  const zoom = document.getElementById('hall-zoom');
  const experience = window.HallExperience;
  try { zoom.value = experience.zoomValue(localStorage.getItem('hallZoom') || 85); } catch (e) { /* без памяти */ }
  function updateZoom() {
    canvas.style.setProperty('--plan-zoom', `${zoom.value}%`);
    document.getElementById('hall-zoom-value').textContent = `${zoom.value}%`;
    try { localStorage.setItem('hallZoom', zoom.value); } catch (e) { /* без памяти */ }
  }
  zoom.addEventListener('input', updateZoom);
  document.getElementById('hall-zoom-reset').addEventListener('click', () => { zoom.value = 100; updateZoom(); });
  document.getElementById('hall-zoom-out').addEventListener('click', () => { zoom.value = experience.zoomValue(Number(zoom.value)-10); updateZoom(); });
  document.getElementById('hall-zoom-in').addEventListener('click', () => { zoom.value = experience.zoomValue(Number(zoom.value)+10); updateZoom(); });
  document.getElementById('hall-zoom-fit').addEventListener('click', () => { zoom.value = 100; updateZoom(); canvas.parentElement.scrollLeft = 0; canvas.parentElement.scrollTop = 0; });
  updateZoom();
  const actions = document.getElementById('hall-actions');
  const errorBox = document.getElementById('hall-error');
  const liveStatus = document.getElementById('hall-live-status');
  const refreshButton = document.getElementById('hall-refresh');
  const timeline = window.HallSchedule;
  const hint = document.getElementById('hall-hint');
  const csrf = document.querySelector('#csrf-holder input[name="csrfmiddlewaretoken"]').value;
  const labels = (list) => Object.fromEntries(list);
  const KIND = labels(data.kinds), SHAPE = labels(data.shapes);

  let tables = data.tables.map((t) => ({ ...t }));
  let deleted = [];
  let editMode = false, dirty = false, tmpId = 0;
  let selected = Number(new URLSearchParams(location.search).get('table')) || null;

  // ---------- DOM-хелперы (весь пользовательский текст — только через textContent) ----------
  function el(tag, props = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) {
      if (key === 'class') node.className = value;
      else if (key === 'text') node.textContent = cleanText(value);
      else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
      else if (value === true) node.setAttribute(key, '');
      else if (value !== false && value != null) node.setAttribute(key, value);
    }
    children.flat().forEach((child) => child != null && node.append(child));
    return node;
  }
  const mine = (id) => window.HallAccess.isAssigned(data, id);
  const byId = (id) => tables.find((t) => t.id === id);
  const bookingsOf = (id) => data.bookings[id] || [];
  const allBookingsOf = (id) => [...bookingsOf(id), ...(data.adjacent[id] || [])];
  const visibleBookingsOf = (id) => allBookingsOf(id).filter(b =>
    b.day_offset === 0 || (b.start !== null && b.end > timeline.WORK_START && b.start < timeline.WORK_END));
  // Не показываем пользователю технические значения из API и пустые поля.
  const cleanText = (value, fallback = '') => {
    if (value === null || value === undefined) return fallback;
    const text = String(value).trim();
    if (!text || /^(null|undefined|none|nan|n\/a|\[object object\])$/i.test(text)) return fallback;
    return text;
  };
  const hasText = (value) => cleanText(value) !== '';
  const clamp = (v, lo, hi) => Math.min(Math.max(v, lo), hi);
  const snap = (v) => Math.round(v / GRID) * GRID;
  function seatNodes(table) {
    const count = Math.min(Number(table.seats) || 0, 16);
    if (!count) return [];
    if (table.shape === 'circle') {
      return Array.from({ length: count }, (_, i) => {
        const node = el('span', { class: 'hall-seat', 'aria-hidden': 'true' });
        const angle = (Math.PI * 2 * i / count) - Math.PI / 2;
        node.style.left = `${50 + Math.cos(angle) * 50}%`;
        node.style.top = `${50 + Math.sin(angle) * 50}%`;
        return node;
      });
    }
    const sides = [Math.ceil(count / 4), Math.floor(count / 4), Math.floor(count / 4), count - Math.ceil(count / 4) - 2 * Math.floor(count / 4)];
    const result = [];
    let index = 0;
    sides.forEach((amount, sideIndex) => {
      for (let i = 0; i < amount; i += 1) {
        const node = el('span', { class: 'hall-seat', 'aria-hidden': 'true' });
        const pct = (i + 1) / (amount + 1) * 100;
        if (sideIndex === 0) { node.style.left = `${pct}%`; node.style.top = '0'; }
        if (sideIndex === 1) { node.style.right = '0'; node.style.top = `${pct}%`; }
        if (sideIndex === 2) { node.style.left = `${100 - pct}%`; node.style.bottom = '0'; }
        if (sideIndex === 3) { node.style.left = '0'; node.style.top = `${100 - pct}%`; }
        result.push(node);
        index += 1;
      }
    });
    return result;
  }

  // ---------- Время и состояния ----------
  const { mins } = window.HallTime;
  let loaded = Date.now();
  const nowMins = () => Math.min(timeline.WORK_END - 1, mins(data.now) + Math.floor((Date.now() - loaded) / 60000));
  const hhmm = timeline.clock;
  let followNow = data.isToday;
  let at = data.isToday ? nowMins() : null; // null — весь день
  let need = 0, duration = data.defaultDuration, searching = false;
  let showTime = () => {};
  let updateFit = () => {};
  let scrollToInterval = false;
  let filterText = '', filterState = '', onlyMine = false, expandedTimeline = false;
  let syncBlocked = false;
  const overviewOf = t => experience.overview(visibleBookingsOf(t.id), at, data.isToday, nowMins());
  const stateLabel = (t, info = overviewOf(t)) => !t.bookable ? 'Служебная зона' :
    at === null ? (info.count ? `Броней: ${info.count}${info.unknown ? ' · без времени: ' + info.unknown : ''}` : 'Нет открытых броней') :
    STATES[info.key] || 'Свободен по расписанию';
  function matches(t) {
    if (editMode) return true;
    return (!filterText || cleanText(t.label).toLocaleLowerCase('ru').includes(filterText)) &&
      (!filterState || (t.bookable && overviewOf(t).key === filterState)) && (!onlyMine || mine(t.id));
  }
  function liveLabel(info) {
    if (!info.actual) return '';
    const minutes = experience.elapsed(info.actual.serviceStartedAt, data.serverNow, syncBlocked ? 0 : Date.now()-loaded);
    return (syncBlocked ? 'На момент снимка: ' : 'Сейчас: ') + (info.actual.state === 'bill' ? 'ожидают расчёт' : 'гости за столом') +
      (minutes === null ? ' · начало не зафиксировано' : ` · ${minutes} мин`);
  }
  function nextLabel(info) {
    if (!info.next) return '';
    const wait = info.next.start - (at === null ? (data.isToday ? nowMins() : 240) : at);
    return `Следующая: ${timeline.timeLabel(info.next.start)}${data.isToday && followNow && wait <= 60 ? ' · через ' + Math.ceil(wait) + ' мин' : ''}`;
  }
  function applyFilters() {
    if (selected && byId(selected) && !matches(byId(selected))) {
      selected = null;
      const url = new URL(location.href);
      url.searchParams.delete('table'); history.replaceState(null, '', url);
      renderSide();
    }
    renderCanvas();
  }
  function infoNodes(t) {
    const info = overviewOf(t);
    return [info.actual ? el('span', { class: 'hall-actual', text: liveLabel(info) }) : null,
      info.current && info.current !== info.actual ? el('span', { text: `По плану: ${cleanText(info.current.name, 'Гость')} · ${timeline.timeLabel(info.current.start)}` }) : null,
      info.next ? el('span', { class: 'hall-next'+(data.isToday && followNow && info.actual && info.next.start-nowMins()<=30 ? ' imminent-visit' : ''), text: nextLabel(info) }) : null,
      info.unknown ? el('span', { class: 'hall-uncertain', text: `Без времени: ${info.unknown}` }) : null];
  }
  let view = null;
  try { view = localStorage.getItem('hallView'); } catch (e) { /* без памяти */ }
  view = ['plan', 'list', 'timeline'].includes(view) ? view : (window.matchMedia('(max-width: 720px)').matches ? 'list' : 'plan');

  function fitOf(t) {
    return timeline.availability(t, allBookingsOf(t.id), at, duration, need, data.isToday, nowMins());
  }
  function fitClass(t) {
    if (!searching || editMode) return '';
    const match = fitOf(t);
    return match === 'free' ? 'is-fit' : ['unknown', 'capacity'].includes(match) ? 'is-check' : 'is-dim';
  }
  function fitText(t) {
    return { free: 'Подходит', capacity: 'Уточните вместимость', unknown: 'Уточните занятость', small: 'Мало мест', busy: 'Интервал занят', unavailable: 'Недоступен' }[fitOf(t)];
  }
  function stateClass(t) {
    if (t.kind === 'bar' || t.kind === 'service') return 'is-other';
    const main = overviewOf(t).key;
    const fit = fitClass(t);
    return `${main} ${fit}`;
  }

  // ---------- Холст ----------
  const STATES = { 'is-bill': 'Счёт', 'is-seated': 'Гости за столом', 'is-pending': 'Новая заявка', 'is-booked': 'Бронь', 'is-soon': 'Бронь скоро', 'is-unknown': 'Уточнить занятость' };

  function renderCards() {
    canvas.replaceChildren();
    canvas.classList.remove('timeline');
    canvas.classList.add('cards');
    canvas.setAttribute('aria-label', 'Список столов');
    [['table', 'Столы'], ['zone', 'Дорожки и залы']].forEach(([kind, title]) => {
      const group = tables.filter((t) => t.kind === kind && t.is_active && matches(t))
        .sort((a, b) => a.label.localeCompare(b.label, 'ru', { numeric: true }));
      if (!group.length) return;
      canvas.append(el('h4', { class: 'hall-group', text: title }));
      group.forEach((t) => {
        const state = stateClass(t);

        canvas.append(el('button', {
          type: 'button', class: `hall-card ${state} ${mine(t.id) ? 'my-table' : ''} ${t.id === selected ? 'selected' : ''}`,
          'aria-pressed': t.id === selected ? 'true' : 'false', 'data-id': t.id, 'data-focus-key': `table-${t.id}`, onclick: () => select(t.id),
        }, el('b', { text: t.label }), mine(t.id) ? el('span', { class: 'hall-my-label', text: 'Мой стол' }) : null, el('span', { text: t.seats ? `${t.seats} мест` : '' }),
        el('em', { text: stateLabel(t) }), ...infoNodes(t), searching ? el('strong', { class: 'hall-fit-label', text: fitText(t) }) : null));
      });
    });
    if (!canvas.querySelector('.hall-card')) canvas.append(el('p', { class: 'hall-no-results', text: 'Нет столов по выбранным фильтрам' }));
  }

  const stateKey = (t) => Object.keys(STATES).find((k) => stateClass(t).split(' ').includes(k)) || 'is-free';
  const nextBooking = t => overviewOf(t).current || overviewOf(t).next;

  function renderSummary() {
    const box = document.getElementById('hall-summary');
    document.getElementById('hall-summary-context').textContent = at === null ? 'Все столы · весь рабочий день' : `Все столы · ${timeline.timeLabel(at)}${followNow ? ' · сейчас' : ' · выбранное время'}`;
    const real = tables.filter((t) => t.bookable && t.is_active);
    const items = [['is-free', at === null ? 'Без открытых броней' : 'Свободно по плану'], ['is-soon', 'Скоро бронь'], ['is-booked', 'Бронь'], ['is-pending', 'Новая заявка'], ['is-seated', 'Гости за столом'], ['is-bill', 'Счёт'], ['is-unknown', 'Уточнить']];
    if (at === null) items[2][1] = 'Есть брони';
    box.replaceChildren(...items.map(([key, text]) => el('li', { class: key },
      el('i'), el('span', { text }), el('b', { text: String(real.filter((t) => stateKey(t) === key).length) }))));
  }

  function selectTime(value, id) {
    at = value; followNow = false; showTime();
    select(id, true);
  }

  function timelineTone(b) {
    if (b.status === 'completed') return 'is-completed';
    return b.state === 'bill' ? 'is-bill' : b.state === 'seated' ? 'is-seated' : b.status === 'new' ? 'is-pending' : 'is-booked';
  }

  function renderTimeline() {
    const scroll = canvas.parentElement, oldScroll = scroll.scrollLeft;
    canvas.replaceChildren();
    canvas.classList.remove('cards');
    canvas.classList.add('timeline');
    canvas.setAttribute('aria-label', 'Календарь бронирований');
    const real = tables.filter(t => t.bookable && t.is_active && matches(t))
      .sort((a, b) => a.kind.localeCompare(b.kind) || a.label.localeCompare(b.label, 'ru', { numeric: true }));
    const events = real.flatMap(t => visibleBookingsOf(t.id));
    const [first, last] = timeline.bounds(events, at, searching ? duration : 30);
    const span = last - first, percent = value => (value - first) / span * 100;
    canvas.style.setProperty('--timeline-width', `${Math.max(14, span / 60) * (expandedTimeline ? 112 : 64)}px`);
    canvas.style.setProperty('--hour-width', `${60 / span * 100}%`);
    const caption = el('div', { class: 'timeline-caption' },
      el('span', { text: 'Рабочий день · +1 — после полуночи' }),
      el('span', { text: 'Выберите время на дорожке или нажмите на бронь' }));
    caption.style.maxWidth = `${scroll.clientWidth}px`;
    canvas.append(caption);
    const grid = el('div', { class: 'timeline-grid' });
    const tickTrack = el('div', { class: 'timeline-ticks' });
    for (let minute = first; minute <= last; minute += 60) {
      tickTrack.append(el('span', { style: `left:${percent(minute)}%`, class: minute === last ? 'last' : '', text: timeline.timeLabel(minute) }));
    }
    grid.append(el('div', { class: 'timeline-header' }, el('b', { class: 'timeline-label', text: 'Стол / зона' }), tickTrack));
    for (const t of real) {
      const bookings = visibleBookingsOf(t.id);
      const { blocks, lanes } = timeline.layout(bookings, first, last);
      const unknown = bookings.filter(b => b.start == null && !['completed', 'cancelled'].includes(b.status));
      const row = el('div', { class: `timeline-row ${selected === t.id ? 'selected' : ''} ${fitClass(t)}` });
      const label = el('button', { type: 'button', class: 'timeline-label timeline-table', 'aria-pressed': String(selected === t.id), 'data-focus-key': `table-${t.id}`, onclick: () => select(t.id, true) },
        el('b', { text: t.label }), el('small', { text: t.seats ? `${t.seats} мест` : 'Места не указаны' }),
        overviewOf(t).actual ? el('small', { class: 'hall-actual', text: liveLabel(overviewOf(t)) }) : null,
        searching ? el('small', { class: 'hall-fit-label', text: fitText(t) }) : null,
        unknown.length ? el('small', { class: 'timeline-unknown', text: `Без времени: ${unknown.length}` }) : null);
      const track = el('div', { class: 'timeline-track', style: `min-height:${Math.max(54, lanes * 37 + 8)}px`, title: 'Выбрать время на этом столе' });
      track.addEventListener('click', event => {
        if (event.target.closest('button')) return;
        const rect = track.getBoundingClientRect();
        selectTime(timeline.slotAt((event.clientX - rect.left) / rect.width, first, last), t.id);
      });
      if (at !== null) {
        const selectionStart = Math.max(first, at), selectionEnd = Math.min(last, at + (searching ? duration : 15));
        if (selectionEnd > selectionStart) track.append(el('div', { class: 'timeline-selection', 'aria-hidden': 'true', style: `left:${percent(selectionStart)}%;width:${(selectionEnd - selectionStart) / span * 100}%` }));
      }
      for (const {booking: b, start, end, lane} of blocks) {
        const when = `${timeline.timeLabel(b.start)}–${timeline.timeLabel(b.end)}`;
        const desc = `${when} · ${cleanText(b.name, 'Гость')} · ${Number(b.guests) > 0 ? b.guests + ' гостей' : 'Гости не указаны'} · ${cleanText(b.status_label, 'Статус не указан')}`;
        track.append(el('button', { type: 'button', class: `timeline-booking ${timelineTone(b)}`,
          style: `left:${percent(start)}%;width:${(end - start) / span * 100}%;top:${lane * 37 + 4}px`,
          title: desc, 'aria-label': desc, 'data-focus-key': `booking-${t.id}-${b.id}`, onclick: () => selectTime(Math.max(timeline.WORK_START, Math.min(timeline.WORK_END - 1, b.start)), t.id) },
          el('b', { text: cleanText(b.name, 'Гость') }), el('small', { text: when })));
      }
      if (data.isToday && nowMins() >= first && nowMins() <= last) track.append(el('div', { class: 'timeline-now', 'aria-hidden': 'true', style: `left:${percent(nowMins())}%` }));
      row.append(label, track); grid.append(row);
    }
    if (!real.length) grid.append(el('p', { class: 'muted', text: 'Нет доступных столов или зон.' }));
    canvas.append(grid);
    if (scrollToInterval && at !== null) {
      const track = grid.querySelector('.timeline-track');
      const label = grid.querySelector('.timeline-label');
      if (track && label) {
        const usable = Math.max(0, scroll.clientWidth - label.getBoundingClientRect().width);
        scroll.scrollLeft = Math.max(0, percent(at) / 100 * track.getBoundingClientRect().width - usable * 0.2);
      }
    } else scroll.scrollLeft = oldScroll;
    scrollToInterval = false;
  }

  // The scroll surface remains native for one-finger scrolling and for the editor.
  const planScroll = canvas.parentElement;
  const gestureAllowed = () => !editMode && view === 'plan';
  function zoomAt(value, x, y) {
    const before = canvas.getBoundingClientRect();
    const fx = (x - before.left) / Math.max(before.width, 1);
    const fy = (y - before.top) / Math.max(before.height, 1);
    zoom.value = experience.zoomValue(value); updateZoom();
    const after = canvas.getBoundingClientRect();
    planScroll.scrollLeft += after.left + fx * after.width - x;
    planScroll.scrollTop += after.top + fy * after.height - y;
  }
  planScroll.addEventListener('wheel', event => {
    if (!gestureAllowed() || !event.ctrlKey) return;
    event.preventDefault();
    zoomAt(Number(zoom.value) + (event.deltaY < 0 ? 10 : -10), event.clientX, event.clientY);
  }, {passive:false});
  let pinch = null;
  const distance = touches => Math.hypot(touches[0].clientX-touches[1].clientX,touches[0].clientY-touches[1].clientY);
  planScroll.addEventListener('touchstart', event => {
    if (!gestureAllowed() || event.touches.length !== 2) return;
    pinch = {distance:distance(event.touches), zoom:Number(zoom.value)};
    if (event.cancelable) event.preventDefault();
  }, {passive:false});
  planScroll.addEventListener('touchmove', event => {
    if (!pinch || !gestureAllowed() || event.touches.length !== 2 || !pinch.distance) return;
    if (event.cancelable) event.preventDefault();
    const [a,b] = event.touches;
    zoomAt(pinch.zoom * distance(event.touches)/pinch.distance, (a.clientX+b.clientX)/2,(a.clientY+b.clientY)/2);
  }, {passive:false});
  const endPinch = () => { pinch = null; };
  planScroll.addEventListener('touchend',endPinch);
  planScroll.addEventListener('touchcancel',endPinch);

  function showService(){
    const snapshot = window.mullerService || {};
    for(const node of canvas.querySelectorAll('[data-id]')){
      const row = data.isToday && !editMode && followNow && snapshot[node.dataset.id];
      node.querySelector('.table-alert')?.remove();
      if(!row) continue;
      const text = [...row.calls, row.ready ? 'Готово · '+row.ready : '', row.total ? row.total+' ₽' : ''].filter(Boolean).join(' · ');
      if(text) node.append(el('span',{class:'table-alert',text,title:text}));
    }
  }
  window.addEventListener('servicechange',showService);
  function renderCanvas(){
    drawCanvas();
    showService();
  }
  function drawCanvas() {
    renderSummary();
    updateFit();
    document.getElementById('hall-view-options').hidden = editMode;
    document.getElementById('hall-timeline-scale').hidden = view !== 'timeline';
    canvas.parentElement.classList.toggle('timeline-scroll', !editMode && view === 'timeline');
    canvas.parentElement.classList.toggle('plan-scroll', editMode || view === 'plan');
    document.querySelector('.hall-zoom').hidden = !editMode && (view === 'timeline' || view === 'list');
    if (!editMode && view === 'timeline') { renderTimeline(); return; }
    if (view === 'list' && !editMode) { renderCards(); return; }
    canvas.replaceChildren();
    canvas.classList.remove('cards', 'timeline');
    canvas.setAttribute('aria-label', 'План зала');
    tables.forEach((t) => {
      if (!editMode && (!t.is_active || !matches(t))) return;
      const count = visibleBookingsOf(t.id).length;
      const info = t.bookable ? overviewOf(t) : null;
      const next = t.bookable ? nextBooking(t) : null;
      const timing = info?.actual && followNow ? experience.elapsed(info.actual.serviceStartedAt, data.serverNow, syncBlocked ? 0 : Date.now()-loaded) : null;
      const node = el('button', {
        type: 'button',
        class: `hall-table shape-${t.shape} kind-${t.kind} ${mine(t.id) ? 'my-table' : ''} ${stateClass(t)} ${t.id === selected ? 'selected' : ''} ${t.is_active ? '' : 'inactive'} ${editMode ? 'editable' : ''}`,
        style: `left:${t.x / PW * 100}%;top:${t.y / PH * 100}%;width:${t.w / PW * 100}%;height:${t.h / PH * 100}%`,
        'aria-label': `${t.label === 'Д/К' ? 'Детская комната' : t.label}${count ? `, броней: ${count}` : ''}, ${stateLabel(t)}${mine(t.id) ? ', мой стол' : ''}`,
        title: [t.label, stateLabel(t), liveLabel(overviewOf(t)), nextLabel(overviewOf(t)), searching && t.bookable ? fitText(t) : ''].filter(Boolean).join(' · '),
        'aria-pressed': t.id === selected ? 'true' : 'false',
        'data-id': t.id, 'data-focus-key': `table-${t.id}`,
      },
        ...seatNodes(t),
        el('span', { class: 'hall-table-surface' }, el('span', { class: 'hall-table-label' }, el('b', { text: t.label.replace(/^(Шар) /, '$1\n') }), t.seats ? el('i', { text: `${t.seats} мест` }) : null, timing !== null ? el('small', {text: `${timing} мин`}) : next && next.time ? el('small', { text: `${info.current ? '' : '→ '}${timeline.timeLabel(next.start)}` }) : null)));
      node.addEventListener('click', () => { if (!node.dataset.dragged) select(t.id); node.dataset.dragged = ''; });
      node.addEventListener('pointerdown', (event) => startDrag(event, t, node));
      node.addEventListener('keydown', (event) => nudge(event, t));
      canvas.append(node);
    });
    if (!canvas.querySelector('.hall-table')) canvas.append(el('p', {class:'hall-no-results', text:'Нет объектов по выбранным фильтрам'}));
  }

  function select(id, force = false) {
    selected = selected === id && !editMode && !force ? null : id;
    const url = new URL(location.href);
    if (typeof selected === 'number') url.searchParams.set('table', selected); else url.searchParams.delete('table');
    history.replaceState(null, '', url);
    renderCanvas();
    renderSide();

  }

  // ---------- Перетаскивание (режим редактирования) ----------
  function startDrag(event, t, node) {
    if (!editMode || event.button > 0) return;
    const rect = canvas.getBoundingClientRect();
    const scale = PW / rect.width;
    const start = { px: event.clientX, py: event.clientY, x: t.x, y: t.y };
    let moved = false;
    node.setPointerCapture(event.pointerId);
    const move = (e) => {
      const dx = (e.clientX - start.px) * scale, dy = (e.clientY - start.py) * scale;
      if (!moved && Math.hypot(dx, dy) < 4) return;
      moved = true;
      t.x = clamp(snap(start.x + dx), 0, PW - t.w);
      t.y = clamp(snap(start.y + dy), 0, PH - t.h);
      node.style.left = `${t.x / PW * 100}%`;
      node.style.top = `${t.y / PH * 100}%`;
    };
    const up = () => {
      node.removeEventListener('pointermove', move);
      node.removeEventListener('pointerup', up);
      node.removeEventListener('pointercancel', up);
      if (moved) { node.dataset.dragged = '1'; markDirty(); selected = t.id; renderCanvas(); renderSide(); }
    };
    node.addEventListener('pointermove', move);
    node.addEventListener('pointerup', up);
    node.addEventListener('pointercancel', up);
  }

  function nudge(event, t) {
    if (!editMode) return;
    const step = event.shiftKey ? GRID * 4 : GRID;
    const delta = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }[event.key];
    if (!delta) return;
    event.preventDefault();
    t.x = clamp(t.x + delta[0], 0, PW - t.w);
    t.y = clamp(t.y + delta[1], 0, PH - t.h);
    markDirty(); selected = t.id; renderCanvas(); renderSide();
    canvas.querySelector(`[data-id="${t.id}"]`)?.focus();
  }

  // ---------- Боковая панель ----------
  let posting = false;
  function postForm(url, fields) {
    if (posting || syncBlocked) { if (syncBlocked) showError('Обновите данные перед выполнением действия.'); return; }
    posting = true;
    const form = el('form', { method: 'post', action: url, hidden: true },
      el('input', { type: 'hidden', name: 'csrfmiddlewaretoken', value: csrf }),
      Object.entries(fields).map(([name, value]) => el('input', { type: 'hidden', name, value })));
    document.body.append(form);
    form.submit();
  }

  function bookingRow(b, table) {
    const duration = Number(b.duration || data.defaultDuration || 120);
    const timeValue = cleanText(b.time);
    const endTime = timeValue ? hhmm(mins(timeValue) + duration) : '';
    const durationLabel = cleanText(b.duration_label, `${duration} мин`);
    const guestCount = Number(b.guests);
    const guestLabel = Number.isFinite(guestCount) && guestCount > 0
      ? `${guestCount} ${guestWord(guestCount)}` : 'Количество гостей не указано';
    const guestName = cleanText(b.name, 'Гость');
    const statusLabel = cleanText(b.status_label, 'Статус не указан');
    const statusCode = cleanText(b.status, 'new').toLowerCase();
    const stateLabels = { seated: 'Гости уже за столом', bill: 'Ожидают расчёт' };
    const stateTone = b.state === 'seated' ? 'seated' : b.state === 'bill' ? 'bill' : 'waiting';
    const statusTone = `status-${statusCode}`;
    const facts = el('div', { class: 'booking-facts' },
      el('span', { class: 'booking-fact' }, el('i', { text: '♙' }), el('b', { text: guestLabel })),
      el('span', { class: 'booking-fact' }, el('i', { text: '◷' }), el('b', { text: durationLabel })),
      hasText(b.service) ? el('span', { class: 'booking-fact' }, el('i', { text: '◇' }), el('b', { text: cleanText(b.service) })) : null);
    const header = el('div', { class: 'booking-card-head' },
      el('div', { class: 'booking-guest' },
        el('span', { class: 'booking-avatar', text: guestName.slice(0, 1).toUpperCase() }),
        el('div', {}, el('b', { class: 'booking-guest-name', text: guestName }),
          el('small', { text: b.walkin ? 'Гость без предварительной брони' : (hasText(b.id) ? `Заявка №${cleanText(b.id)}` : 'Бронирование') }))),
      el('span', { class: `status ${statusTone}`, text: statusLabel }));
    const time = el('div', { class: 'booking-time-block' },
      el('span', { class: 'booking-time-icon', text: '◷' }),
      el('div', {}, el('b', { text: timeValue ? `${timeValue}${endTime ? ` – ${endTime}` : ''}` : 'Время не указано' }),
        el('small', { text: timeValue ? `Начало · ${durationLabel}` : 'Время можно уточнить у гостя' })));
    const phone = cleanText(b.phone);
    const assigned = cleanText(b.assigned_to);
    const details = el('div', { class: 'booking-detail-list' },
      phone ? el('a', { class: 'booking-detail-link', href: `tel:${phone.replace(/[^+\d]/g, '')}` }, el('i', { text: '☎' }), el('span', { text: phone }), el('small', { text: 'Позвонить' })) : null,
      hasText(b.event_type) ? el('div', { class: 'booking-detail-line' }, el('i', { text: '✦' }), el('span', { text: cleanText(b.event_type) })) : null,
      el('div', { class: `booking-detail-line${assigned ? '' : ' is-muted'}` }, el('i', { text: '♙' }), el('span', { text: assigned ? `Ответственный: ${assigned}` : 'Сотрудник пока не назначен' })));
    const notes = el('div', { class: 'booking-notes' },
      hasText(b.comment) ? el('div', { class: 'booking-note guest-note' }, el('b', { text: 'Пожелание гостя' }), el('p', { text: cleanText(b.comment) })) : null,
      hasText(b.staff_note) ? el('div', { class: 'booking-note staff-note' }, el('b', { text: 'Заметка команды' }), el('p', { text: cleanText(b.staff_note) })) : null);
    const state = el('div', { class: `booking-live-state ${stateTone}` },
      el('i'), el('span', { text: stateLabels[b.state] || (statusCode === 'new' ? 'Ожидает подтверждения' : 'Бронирование в расписании') }));
    const actions = el('div', { class: 'booking-card-actions' },
      data.canAssign && hasText(b.url) ? el('a', { class: 'btn btn-primary btn-sm', href: `${b.url}#booking-edit` }, 'Изменить бронь') : null,
      b.url ? el('a', { class: 'btn btn-light btn-sm', href: b.url }, 'Все сведения') : null,
      b.order_url ? el('a', { class: 'btn btn-primary btn-sm', href: b.order_url }, 'Заказ') : null,
      table && data.canAssign && !b.order_open ? el('button', { class: 'btn btn-quiet btn-sm', type: 'button', title: 'Снять заявку со стола', onclick: () => {
        if (window.confirm(`Снять бронь гостя ${guestName} со стола ${cleanText(table.label, 'выбранного стола')}?`)) postForm(b.assign_url, { table: '', version: b.version });
      } }, 'Снять со стола') : null);
    return el('li', { class: 'hall-booking booking-card' }, header, time, facts, details,
      b.state || statusCode !== 'completed' ? state : null,
      notes.childNodes.length ? notes : null,
      b.order_open ? el('p', { class: 'muted', text: 'Есть открытый заказ. Завершите его перед освобождением или перемещением стола.' }) : null,
      actions);
  }

  function guestWord(value) {
    const n = Math.abs(value) % 100;
    const last = n % 10;
    if (n > 10 && n < 20) return 'гостей';
    if (last === 1) return 'гость';
    if (last > 1 && last < 5) return 'гостя';
    return 'гостей';
  }

  const act = (action, fields) => postForm(data.seatUrl, { action, ...fields });
  const button = (text, onclick, primary) => el('button', { class: `btn btn-sm ${primary ? 'btn-primary' : 'btn-light'}`, type: 'button', onclick }, text);

  function conflictControl() {
    const input = el('input', { type: 'checkbox' });
    return { input, label: el('label', { class: 'conflict-confirm' }, input, ' Разрешить пересечение (после проверки)') };
  }
  const overrideValue = control => control.input.checked ? '1' : '';

  function shiftBlock(b, table) {
    if (!window.HallAccess.canShowShift(data, b)) return null;
    const names = [b.table_id, ...b.tables].map((id) => byId(id)?.label).filter(Boolean);
    const others = tables.filter((t) => t.bookable && t.is_active && t.id !== b.table_id);
    const pick = el('select', { 'aria-label': 'Стол для объединения' },
      others.map((t) => el('option', { value: t.id, text: `${b.tables.includes(t.id) ? 'Отсоединить' : 'Присоединить'} ${t.label}` })));
    const override = conflictControl();
    return el('li', { class: 'hall-shift' },
      el('small', { text: `${cleanText(b.name, 'Гость')}: столы ${names.join(' + ')}` }),
      data.isToday ? el('div', { class: 'hall-tools' }, [['wait', 'Ждём'], ['seated', 'Пришли'], ['bill', 'Счёт'], ['free', 'Свободен']]
        .filter(([key]) => (!b.order_open || !['wait', 'free'].includes(key)) && (data.canAssign || key === 'seated' || ['seated', 'bill'].includes(b.state)))
        .map(([key, text]) => button(text, () => act(key, { request: b.id, version: b.version }), (b.state || 'wait') === key))) : null,
      data.canAssign && !b.order_open ? el('div', { class: 'hall-tools' }, pick, button('Применить', () => act('join', { request: b.id, table: pick.value, version: b.version, confirm_conflict: overrideValue(override) })), override.label) : null);
  }

  function walkinBlock(table) {
    if (!data.canAssign || !data.isToday || !table.bookable) return null;
    if (bookingsOf(table.id).some((b) => b.state && b.status !== 'completed')) return null;
    const guests = el('input', { type: 'number', min: 1, max: 300, value: need || 2, 'aria-label': 'Число гостей' });
    const override = conflictControl();
    return el('div', { class: 'hall-assign' }, el('h4', { text: 'Гости без брони' }),
      el('div', { class: 'hall-tools' }, guests, button('Посадить сейчас', () => act('walkin', { table: table.id, guests: guests.value, confirm_conflict: overrideValue(override) }), true)), override.label);
  }

  function renderTimebar() {
    const bar = el('div', { class: 'hall-timebar' });
    const output = el('b');
    const range = el('input', { type: 'range', min: timeline.WORK_START, max: timeline.WORK_END - 1, step: 1, 'aria-label': 'Время просмотра' });
    const timeInput = el('input', { type: 'time', 'aria-label': 'Начало интервала', value: at === null ? '18:00' : hhmm(at) });
    const guests = el('input', { type: 'number', min: 1, max: 300, placeholder: 'Любое', 'aria-label': 'Число гостей' });
    const length = el('select', { 'aria-label': 'Продолжительность' },
      data.durations.map(([value, name]) => el('option', { value, text: name, selected: value === duration })));
    const result = el('p', { class: 'hall-fit-result', role: 'status' });
    const current = button('Сейчас', () => { followNow = data.isToday; at = nowMins(); scrollToInterval = true; showTime(); renderCanvas(); renderSide(); });
    const wholeDay = button('Весь день', () => { at = null; followNow = false; searching = false; showTime(); renderCanvas(); renderSide(); });
    showTime = () => {
      output.textContent = at === null ? 'Весь день' : timeline.timeLabel(at);
      if (at !== null) { range.value = at; timeInput.value = hhmm(at); }
      current.hidden = !data.isToday;
      output.title = followNow ? 'Текущее время рабочего дня' : 'Выбранный интервал';
    };
    const setTime = value => { at = value; followNow = false; scrollToInterval = true; showTime(); renderCanvas(); renderSide(); };
    range.addEventListener('input', () => setTime(Number(range.value)));
    timeInput.addEventListener('change', () => { if (timeInput.value) setTime(mins(timeInput.value)); });
    const search = button('Подобрать стол', () => {
      if (!guests.reportValidity() || !timeInput.reportValidity() || !timeInput.value) return;
      need = Number(guests.value || 0); duration = Number(length.value);
      at = mins(timeInput.value); followNow = false; searching = true; scrollToInterval = true;
      showTime(); renderCanvas(); renderSide();
    }, true);
    const reset = button('Сбросить', () => {
      need = 0; guests.value = ''; searching = false; duration = data.defaultDuration; length.value = duration;
      renderCanvas(); renderSide();
    });
    updateFit = () => {
      reset.hidden = !searching;
      const candidates = tables.filter(t => t.bookable && t.is_active).map(fitOf);
      const free = candidates.filter(v => v === 'free').length, uncertain = candidates.filter(v => ['unknown', 'capacity'].includes(v)).length;
      result.hidden = !searching;
      result.textContent = searching ? `${timeline.timeLabel(at)}–${timeline.timeLabel(at + duration)} · Подходит: ${free} · Требуется уточнение: ${uncertain}` : '';
    };
    const switcher = el('div', { class: 'hall-switch', 'aria-label': 'Вид схемы' });
    const draw = () => switcher.replaceChildren(...[['plan', 'План'], ['list', 'Список'], ['timeline', 'Календарь']].map(([key, text]) =>
      el('button', { type: 'button', 'aria-pressed': String(view === key), onclick: () => { view = key; if (key === 'timeline') scrollToInterval = true; try { localStorage.setItem('hallView', key); } catch (e) { /* без памяти */ } draw(); renderCanvas(); } }, text)));
    draw();
    bar.append(output, range, current, wholeDay, switcher);
    const filters = el('div', { class: 'hall-search' },
      el('label', {}, 'Начало', timeInput), el('label', {}, 'Длительность', length), el('label', {}, 'Гостей', guests),
      el('div', { class: 'hall-search-actions' }, search, reset), result);
    showTime();
    document.getElementById('hall-timeslot').append(bar,
      el('details', {class:'hall-fold'}, el('summary',{},'Поиск и подбор стола'),document.getElementById('hall-view-options'),filters));
    const searchLabel = el('input', { type:'search', placeholder:'Номер или название', 'aria-label':'Поиск стола' });
    searchLabel.addEventListener('input', () => { filterText = searchLabel.value.trim().toLocaleLowerCase('ru'); applyFilters(); });
    const statusPick = el('select', {'aria-label':'Фильтр состояния'}, el('option', {value:'',text:'Все состояния'}),
      ...[['is-free','Свободные по плану'], ...Object.entries(STATES)].map(([value,text]) => el('option',{value,text})));
    statusPick.addEventListener('change', () => { filterState = statusPick.value; applyFilters(); });
    const minePick = el('input', { type:'checkbox' });
    minePick.addEventListener('change', () => { onlyMine = minePick.checked; applyFilters(); });
    const own = el('label', { id:'hall-own-filter', hidden: !(data.canServe && !data.canAssign) }, minePick, ' Только мои столы');
    const scale = el('button', { type:'button', id:'hall-timeline-scale', class:'btn btn-light btn-sm', 'aria-pressed':'false', onclick: () => {
      expandedTimeline = !expandedTimeline; scale.setAttribute('aria-pressed',String(expandedTimeline)); scale.textContent = expandedTimeline ? 'Сжать шкалу' : 'Развернуть шкалу'; scrollToInterval = at !== null; renderCanvas();
    } }, 'Развернуть шкалу');
    document.getElementById('hall-view-options').append(searchLabel, statusPick, own, scale);

  }

  function assignBlock(table) {
    if (!data.canAssign || !table.bookable || !data.unassigned.length) return null;
    const select = el('select', { 'aria-label': 'Заявка без стола' },
      data.unassigned.map((b) => el('option', { value: b.assign_url, text: `${cleanText(b.time, 'Без времени')} · ${cleanText(b.name, 'Гость')} · ${Number(b.guests) > 0 ? `${b.guests} гостей` : 'гости не указаны'}` })));
    const override = conflictControl();
    return el('div', { class: 'hall-assign' },
      el('h4', { text: 'Посадить гостя за этот стол' }), select, override.label,
      el('button', { class: 'btn btn-primary btn-sm', type: 'button', onclick: () => postForm(select.value, { table: table.id, version: data.unassigned.find((b) => b.assign_url === select.value)?.version, confirm_conflict: overrideValue(override) }) }, 'Посадить сюда'));
  }

  function renderDayPanel() {
    const all = new Map();
    Object.values(data.bookings).flat().forEach((b) => all.set(b.id, b));
    const open = [...all.values()].filter((b) => b.status !== 'completed')
      .sort((a, b) => (a.time ? mins(a.time) : 9999) - (b.time ? mins(b.time) : 9999));
    if (data.unassigned.length) side.append(
      el('h3', { text: `Без стола: ${data.unassigned.length}` }),
      el('ul', { class: 'hall-bookings' }, data.unassigned.map((b) => bookingRow(b, null))));
    side.append(el('h3', { text: 'Брони на день' }));
    if (!open.length) { side.append(el('p', { class: 'muted', text: data.canAssign ? 'Пока никого. Выберите стол, чтобы создать бронь.' : 'На выбранный день нет назначенных броней.' })); return; }
    side.append(el('ul', { class: 'hall-agenda' }, open.map((b) => {
      const names = [b.table_id, ...b.tables].map((id) => byId(id)?.label).filter(Boolean).join(' + ');
      return el('li', {}, el('button', { type: 'button', onclick: () => select(b.table_id) },
        el('b', { text: cleanText(b.time, '—') }),
        el('span', {}, cleanText(b.name, 'Гость'), el('small', { text: Number(b.guests) > 0 ? `${b.guests} ${guestWord(Number(b.guests))}` : 'Гости не указаны' })),
        el('em', { text: names })));
    })));
  }

  function renderViewPanel() {
    const t = byId(selected);
    side.replaceChildren();
    if (!t) { renderDayPanel(); return; }
    const list = visibleBookingsOf(t.id);
    const parts = [
      el('div', { class: 'hall-selected-heading' }, el('div', {}, el('span', { class: 'hall-object-kicker', text: t.kind === 'table' ? 'СТОЛ' : 'ОБЪЕКТ ЗАЛА' }), el('h3', { text: cleanText(t.label, 'Без названия') }),
        el('p', { class: 'muted', text: [t.seats ? `Мест: ${t.seats}` : '', cleanText(t.note)].filter(Boolean).join(' · ') })),
        el('span', { class: `hall-availability ${stateKey(t)}`, text: stateLabel(t) })),
      t.bookable ? el('div', { class:'hall-inspector-facts' }, ...infoNodes(t)) : null,
      !data.canAssign && data.canServe && t.bookable ? el('p', { class: mine(t.id) ? 'hall-my-info' : 'muted', text: mine(t.id) ? 'Закреплён за вашей сменой' : 'Стол не закреплён за вашей сменой' }) : null,
      !list.length && t.bookable ? el('p', { class: 'hall-empty-bookings', text: 'На выбранный день нет бронирований' }) : null,
      searching && t.bookable ? el('p', { class: `hall-fit-label ${fitClass(t)}`, text: fitText(t) }) : null,
      ...[list.length ? el('ul', { class: 'hall-bookings' }, list.flatMap((b) => [
        b.day_offset !== 0 ? el('li', { class: 'timeline-unknown', text: `Бронь на рабочую дату ${b.visit_date}` }) : null,
        bookingRow(b, b.day_offset === 0 && b.table_id === t.id ? t : null),
        b.day_offset !== 0 || b.status === 'completed' ? null : shiftBlock(b, t)])) : null,
        walkinBlock(t), assignBlock(t)].filter(Boolean)];
    side.append(...parts.filter(Boolean));
    side.append(el('div', { class: 'hall-tools hall-side-actions' },
      data.canAssign && t.bookable && t.is_active ? el('button', { class: 'btn btn-primary btn-sm', type: 'button', onclick: () => {
        const params = new URLSearchParams({ table: String(t.id), date: data.date });
        if (at !== null) params.set('time', hhmm(at));
        if (at !== null) {
          params.set('duration', String(duration));
          if (searching && need) params.set('guests', String(need));
          if (fitOf(t) === 'free' || fitOf(t) === 'capacity') params.set('free', '1');
          else if (searching && !window.confirm('Стол не подходит по текущему подбору. Открыть обычную форму брони?')) return;
        }
        location.href = `${data.newUrl}?${params.toString()}`;
      } }, '+ Создать бронь') : null,
      data.canEdit ? el('button', { class: 'btn btn-light btn-sm', type: 'button', onclick: () => { const id = t.id; setEditMode(true); select(id); } }, 'Изменить стол') : null,
      el('button', { class: 'btn btn-light btn-sm', type: 'button', onclick: () => select(t.id) }, 'Закрыть')));
  }

  function field(label, input) { return el('label', {}, el('span', { text: label }), input); }
  function bind(t, key, input, parse = (v) => v) {
    input.addEventListener('input', () => {
      t[key] = input.type === 'checkbox' ? input.checked : parse(input.value);
      markDirty(); renderCanvas();
    });
    return input;
  }

  function renderEditPanel() {
    const t = byId(selected);
    side.replaceChildren();
    if (!t) {
      side.append(el('p', { class: 'eyebrow', text: 'РЕДАКТИРОВАНИЕ СХЕМЫ' }), el('h3', { text: 'Выберите объект' }),
        el('p', { class: 'muted', text: 'Перетаскивайте столы мышью или стрелками. Выберите стол, чтобы изменить номер, тип, форму, вместимость, размеры и положение.' }),
        el('div', { class: 'hall-editor-empty' }, el('b', { text: 'Настройки объекта' }), el('span', { text: 'Появятся здесь после выбора стола на схеме.' }))); 
      return;
    }
    const num = (v) => (v === '' ? null : Number(v));
    const kind = el('select', {}, Object.entries(KIND).map(([v, l]) => el('option', { value: v, text: l, selected: t.kind === v })));
    const shape = el('select', {}, Object.entries(SHAPE).map(([v, l]) => el('option', { value: v, text: l, selected: t.shape === v })));
    const online = el('select', {}, data.onlineServices.map(([v, l]) => el('option', { value: v, text: l, selected: (t.online_service || '') === v })));
    side.append(
      el('p', { class: 'eyebrow', text: 'НАСТРОЙКИ ОБЪЕКТА' }), el('h3', { text: t.label || 'Новый объект' }),
      el('p', { class: 'muted hall-editor-help', text: 'Изменения пока не сохранены. После настройки нажмите «Сохранить схему».' }),
      toolPad(t),
      el('div', { class: 'stack-form hall-form' },
        field('Номер / название', bind(t, 'label', el('input', { type: 'text', maxlength: 40, value: t.label }))),
        field('Тип', bind(t, 'kind', kind)),
        field('Форма', bind(t, 'shape', shape)),
        field('Услуга онлайн-подбора', bind(t, 'online_service', online)),
        el('small', { class: 'muted', text: 'Укажите услугу и число мест для проверки доступности на сайте.' }),
        field('Мест', bind(t, 'seats', el('input', { type: 'number', min: 1, max: 500, value: t.seats ?? '' }), num)),
        el('div', { class: 'hall-form-row' },
          field('Ширина', bind(t, 'w', el('input', { type: 'number', min: 20, max: 600, step: GRID, value: t.w }), Number)),
          field('Высота', bind(t, 'h', el('input', { type: 'number', min: 20, max: 600, step: GRID, value: t.h }), Number))),
        el('div', { class: 'hall-form-row' },
          field('X', bind(t, 'x', el('input', { type: 'number', min: 0, max: PW, step: GRID, value: t.x }), Number)),
          field('Y', bind(t, 'y', el('input', { type: 'number', min: 0, max: PH, step: GRID, value: t.y }), Number))),
        field('Заметка', bind(t, 'note', el('input', { type: 'text', maxlength: 120, value: t.note }))),
        el('label', { class: 'hall-check' }, bind(t, 'is_active', el('input', { type: 'checkbox', checked: t.is_active })), el('span', { text: 'Показывать на схеме' })),
        el('button', { class: 'btn btn-danger btn-sm', type: 'button', onclick: () => removeTable(t) }, 'Удалить объект')));
  }

  // ---------- Кнопки редактора ----------
  function change(t, patch) {
    Object.assign(t, patch);
    t.w = clamp(t.w, 20, 600); t.h = clamp(t.h, 20, 600);
    t.x = clamp(t.x, 0, PW - t.w); t.y = clamp(t.y, 0, PH - t.h);
    markDirty(); renderCanvas(); renderSide();
  }

  function toolPad(t) {
    const tool = (text, title, onclick) => el('button', { class: 'btn btn-light btn-sm', type: 'button', title, 'aria-label': title, onclick }, text);
    return el('div', { class: 'hall-pad' },
      el('div', { class: 'hall-tools' },
        tool('←', 'Сдвинуть влево', () => change(t, { x: t.x - GRID })),
        tool('↑', 'Сдвинуть вверх', () => change(t, { y: t.y - GRID })),
        tool('↓', 'Сдвинуть вниз', () => change(t, { y: t.y + GRID })),
        tool('→', 'Сдвинуть вправо', () => change(t, { x: t.x + GRID }))),
      el('div', { class: 'hall-tools' },
        tool('Больше', 'Увеличить', () => change(t, { w: t.w + GRID, h: t.h + GRID })),
        tool('Меньше', 'Уменьшить', () => change(t, { w: t.w - GRID, h: t.h - GRID })),
        tool('Повернуть', 'Поменять ширину и высоту', () => change(t, { w: t.h, h: t.w })),
        tool(t.shape === 'diamond' ? 'Квадрат' : 'Ромб', 'Сменить форму', () => change(t, { shape: t.shape === 'diamond' ? 'rect' : 'diamond' })),
        tool('Копировать', 'Сделать копию объекта', () => duplicate(t))));
  }

  function duplicate(t) {
    let n = 2, label = `${t.label} (копия)`;
    while (tables.some((x) => x.label === label)) label = `${t.label} (копия ${n++})`;
    const copy = { ...t, id: `new-${++tmpId}`, label: label.slice(0, 40), x: clamp(t.x + 20, 0, PW - t.w), y: clamp(t.y + 20, 0, PH - t.h) };
    tables.push(copy); selected = copy.id; markDirty(); renderCanvas(); renderSide();
  }

  function restoreDrawing() {
    if (!window.confirm('Вернуть объекты на места, как на рисунке? Новые объекты не удаляются. Изменения применятся после сохранения.')) return;
    tables.forEach((t) => {
      const place = data.drawing[t.label];
      if (!place) return;
      const [x, y, w, h, shape] = place;
      Object.assign(t, { x, y, w, h, shape });
    });
    markDirty(); renderCanvas(); renderSide();
  }

  const compact = matchMedia('(max-width:1100px)');
  const layout = side.parentElement;
  const sheet = el('dialog', { class:'table-sheet', 'aria-label':'Карточка стола' });
  const dismiss = el('button', { type:'button', class:'btn btn-light', onclick:()=>select(selected) }, 'Вернуться к залу');
  sheet.append(dismiss);
  document.body.append(sheet);
  sheet.addEventListener('cancel', event => { event.preventDefault(); select(selected); });
  let lastTable;
  function placeCard() {
    if (compact.matches && selected && !editMode) {
      lastTable = selected;
      if (!sheet.open) { sheet.append(side); sheet.showModal(); sheet.scrollTop = 0; }
    } else if (sheet.open) {
      sheet.close();
      layout.append(side);
      if (!editMode) canvas.querySelector('[data-id="' + lastTable + '"]')?.focus({preventScroll:true});
    }
  }
  compact.addEventListener('change', placeCard);
  function renderSide() {
    editMode ? renderEditPanel() : renderViewPanel();
    placeCard();
  }

  // ---------- Действия ----------
  function markDirty() { dirty = true; }
  function showError(message) { errorBox.textContent = message; errorBox.hidden = !message; }

  function addTable() {
    const numbers = tables.map((t) => Number(t.label)).filter(Number.isFinite);
    const t = { id: `new-${++tmpId}`, label: String(numbers.length ? Math.max(...numbers) + 1 : 1), kind: 'table', shape: 'rect',
      x: 40, y: 40, w: 70, h: 70, seats: null, online_service: '', note: '', is_active: true, bookable: true };
    tables.push(t); selected = t.id; markDirty(); renderCanvas(); renderSide();
  }

  function removeTable(t) {
    if (bookingsOf(t.id).length && !window.confirm(`На «${t.label}» есть брони на выбранную дату. Всё равно удалить?`)) return;
    if (typeof t.id === 'number') deleted.push(t.id);
    tables = tables.filter((x) => x !== t);
    selected = null; markDirty(); renderCanvas(); renderSide();
  }

  async function save(button) {
    showError('');
    button.disabled = true;
    try {
      const response = await fetch(data.saveUrl, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf },
        body: JSON.stringify({
          version: data.layoutVersion,
          deleted,
          tables: tables.map((t) => ({ id: typeof t.id === 'number' ? t.id : null, label: t.label, kind: t.kind, shape: t.shape,
            x: t.x, y: t.y, w: t.w, h: t.h, seats: t.seats, online_service: t.online_service || '', note: t.note, is_active: t.is_active })),
        }),
      });
      const result = await response.json().catch(() => ({}));
      if (!response.ok || !result.ok) throw new Error(result.error || 'Не удалось сохранить схему.');
      dirty = false;
      location.href = `${location.pathname}?date=${data.date}`;
    } catch (error) {
      showError(error.message);
      button.disabled = false;
    }
  }

  function setEditMode(on) {
    editMode = on; selected = null; showError(''); hint.hidden = !on;
    hint.textContent = on ? 'Режим редактирования: перетаскивайте объекты. Изменения применятся после нажатия «Сохранить схему».'
      : '';
    renderActions(); renderCanvas(); renderSide();
  }

  function renderActions() {
    actions.replaceChildren();
    const tools = actions.closest('details');
    if (tools) tools.open = editMode;
    if (!data.canEdit) {
      actions.append(el('span', { class: 'hall-permission-note', text: 'Редактирование схемы доступно главному администратору' }), el('button', { class: 'btn btn-light btn-sm', type: 'button', onclick: () => window.print() }, 'Распечатать'));
      return;
    }
    if (!editMode) {
      actions.append(
        el('button', { class: 'btn btn-primary btn-sm', type: 'button', onclick: () => setEditMode(true) }, 'Редактировать схему'),
        el('button', { class: 'btn btn-light btn-sm', type: 'button', onclick: () => window.print() }, 'Распечатать'));
      return;
    }
    const saveButton = el('button', { class: 'btn btn-primary btn-sm', type: 'button', onclick: () => save(saveButton) }, 'Сохранить схему');
    actions.append(
      el('button', { class: 'btn btn-light btn-sm', type: 'button', onclick: addTable }, '+ Добавить объект'),
      saveButton,
      el('button', { class: 'btn btn-light btn-sm', type: 'button', onclick: restoreDrawing }, 'Как на рисунке'),
      el('button', { class: 'btn btn-light btn-sm', type: 'button', onclick: () => { if (!dirty || window.confirm('Отменить несохранённые изменения?')) { dirty = false; location.reload(); } } }, 'Отмена'));
  }

  window.addEventListener('beforeunload', (event) => { if (dirty) { event.preventDefault(); event.returnValue = ''; } });
  if (selected && !byId(selected)) selected = null;
  renderTimebar(); renderActions(); renderCanvas(); renderSide();

  document.querySelector('.hall-date input').addEventListener('change', (e) => { if (e.target.value) e.target.form.submit(); });
  // Защищённый снимок обновляется без перезагрузки. Редактор и незавершённый ввод не перезаписываются.
  let refreshing = false, pendingRefresh = false, failures = 0, refreshTimer;
  const controlActive = () => (side.contains(document.activeElement) || document.getElementById('hall-timeslot').contains(document.activeElement)) &&
    ['INPUT', 'SELECT', 'TEXTAREA'].includes(document.activeElement.tagName);
  const paused = () => editMode || dirty || posting || controlActive();
  const status = (text, tone = 'ok') => {
    if (liveStatus.textContent !== text) liveStatus.textContent = text;
    liveStatus.dataset.sync = tone;
    canvas.classList.toggle('snapshot-stale', tone === 'stale' || (tone === 'paused' && syncBlocked));
  };
  function scheduleRefresh() {
    clearTimeout(refreshTimer);
    if (!document.hidden) refreshTimer = setTimeout(refreshHall, failures ? experience.retryDelay(failures) : (data.isToday ? 5000 : 15000));
  }
  const fingerprint = snapshot => JSON.stringify([snapshot.tables, snapshot.bookings, snapshot.adjacent, snapshot.unassigned,
    snapshot.layoutVersion, snapshot.canEdit, snapshot.canAssign, snapshot.canServe, snapshot.myTableIds, snapshot.isToday]);
  async function refreshHall(manual = false) {
    if (refreshing) return;
    if (paused()) {
      pendingRefresh = true;
      status(syncBlocked ? 'Данные устарели · закончите ввод для обновления' : 'Обновление приостановлено до окончания ввода', 'paused');
      scheduleRefresh();
      return;
    }
    if (document.hidden && !manual) return;
    refreshing = true;
    refreshButton.disabled = true;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 12000);
    try {
      const url = new URL(data.snapshotUrl, location.origin);
      url.searchParams.set('date', data.date);
      const response = await fetch(url, { credentials: 'same-origin', cache: 'no-store', headers: { Accept: 'application/json' }, signal: controller.signal });
      if (response.redirected || response.status === 401 || response.status === 403) {
        syncBlocked = true;
        canvas.replaceChildren(); side.replaceChildren(); actions.replaceChildren();
        status('Доступ изменился. Обновляем страницу…', 'stale');
        location.reload();
        return;
      }
      if (!response.ok) throw new Error('Не удалось получить данные');
      const snapshot = await response.json();
      if (snapshot.date !== data.date) throw new Error('Не удалось обновить выбранную дату');
      if (paused()) { pendingRefresh = true; return; }
      if (['canEdit','canAssign','canServe'].some(key => snapshot[key] !== data[key])) {
        syncBlocked = true; canvas.replaceChildren(); side.replaceChildren(); actions.replaceChildren(); location.reload(); return;
      }
      const recovered = syncBlocked;
      syncBlocked = false;
      const changed = fingerprint(data) !== fingerprint(snapshot);
      const minuteChanged = data.now !== snapshot.now;
      const sideFocused = side.contains(document.activeElement);
      const focusKey = canvas.contains(document.activeElement) ? document.activeElement.dataset.focusKey : null;
      const wasToday = data.isToday;
      Object.assign(data, snapshot);
      loaded = Date.now();
      if (followNow && data.isToday) at = nowMins();
      else if (followNow && !data.isToday) { at = null; followNow = false; }
      if (changed) {
        tables = data.tables.map(t => ({ ...t }));
        if (selected && !byId(selected)) selected = null;
        renderActions();
      }
      // Never replace an interactive side panel for a clock tick while a button has focus.
      if (changed || recovered || (minuteChanged && !sideFocused)) renderSide();
      else if (minuteChanged && sideFocused && byId(selected)) {
        const t = byId(selected), facts = side.querySelector('.hall-inspector-facts');
        if (facts) facts.replaceChildren(...infoNodes(t).filter(Boolean));
        const badge = side.querySelector('.hall-availability');
        if (badge) { badge.textContent = stateLabel(t); badge.className = `hall-availability ${stateKey(t)}`; }
      }
      showTime(); if (changed || recovered || minuteChanged) renderCanvas();
      if (focusKey) [...canvas.querySelectorAll('[data-focus-key]')].find(node => node.dataset.focusKey === focusKey)?.focus({ preventScroll: true });
      const todayLink = document.getElementById('hall-today');
      todayLink.hidden = data.isToday;
      status(wasToday && !data.isToday ? 'Рабочий день сменился — выберите «Сегодня»' : `Обновлено в ${data.now}`);
      pendingRefresh = false; failures = 0; syncBlocked = false;
    } catch (error) {
      pendingRefresh = true;
      failures += 1; syncBlocked = true;
      status(`Данные устарели · последнее обновление ${data.now}. ${error.name === 'AbortError' ? 'Сервер не ответил вовремя' : 'Нет связи с сервером'}`, 'stale');
    } finally {
      clearTimeout(timeout);
      refreshing = false;
      refreshButton.disabled = false;
      scheduleRefresh();
    }
  }
  refreshButton.addEventListener('click', () => refreshHall(true));
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refreshHall(); else clearTimeout(refreshTimer); });
  window.addEventListener('online', () => refreshHall(true));
  window.addEventListener('offline', () => { syncBlocked = true; status(`Нет сети · данные на ${data.now}`, 'stale'); });
  window.addEventListener('focus', () => refreshHall());
  for (const zone of [side, document.getElementById('hall-timeslot')]) {
    zone.addEventListener('focusout', () => { if (pendingRefresh) setTimeout(() => refreshHall(), 0); });
  }
  window.addEventListener('pageshow', event => { if (event.persisted) { posting = false; refreshHall(); } });
  status(`Обновлено в ${data.now}`);
  scheduleRefresh();
})();
