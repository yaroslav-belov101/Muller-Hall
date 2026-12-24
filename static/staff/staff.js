(() => {
  // Подтверждение опасных действий: <form data-confirm="Текст"> или <button data-confirm="Текст">.
  document.addEventListener('submit', (event) => {
    const submitter = event.submitter;
    const text = submitter?.dataset.confirm || event.target.dataset.confirm;
    if (text && !window.confirm(text)) event.preventDefault();
  });

  // Сохраняем подтверждения до следующего перехода, чтобы их можно было прочитать.

  // Быстрый поиск: клавиша «/» ставит курсор в поле поиска.
  document.addEventListener('keydown', (event) => {
    const search = document.querySelector('input[type="search"]');
    if (event.key === '/' && search && !/^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName)) {
      event.preventDefault();
      search.focus();
    }
  });
})();

// Защита от двойной отправки
document.addEventListener('submit', (e) => {
  if (e.defaultPrevented || e.target.method !== 'post') return;
  setTimeout(() => e.target.querySelectorAll('button').forEach((b) => { b.disabled = true; }));
});
window.addEventListener('pageshow', (e) => { if (e.persisted) location.reload(); });

// Live unread counts only for employees permitted to access notices.
(() => {
  const count = document.querySelector('#notice-count');
  const requests = document.querySelector('#new-request-count');
  if (!count) return;
  const refresh = async () => {
    if (document.hidden) return;
    try {
      const response = await fetch('/staff/new-count/', {headers: {Accept: 'application/json'}, cache: 'no-store'});
      if (!response.ok) return;
      const data = await response.json();
      count.textContent = data.notices;
      count.hidden = !data.notices;
      if (requests) { requests.textContent = data.new; requests.hidden = !data.new; }
    } catch (e) { /* повтор при следующей проверке */ }
  };
  setInterval(refresh, 30000);
  document.addEventListener('visibilitychange', refresh);
})();

document.querySelectorAll('[data-copy]').forEach(button => button.addEventListener('click', async () => {
  const input = document.getElementById(button.dataset.copy);
  if (!input) return;
  try {
    await navigator.clipboard.writeText(input.value);
    button.textContent = 'Скопировано';
  } catch (e) { input.focus(); input.select(); button.textContent = 'Скопируйте выделенную ссылку'; }
}));

document.querySelector('.filters-toggle')?.addEventListener('click', (e) => {
  e.target.setAttribute('aria-expanded', e.target.closest('form').classList.toggle('open'));
});

// На узком экране открытый раздел должен быть видим даже в длинной панели должности.
(() => {
  const nav = document.querySelector('.side-nav');
  const current = nav?.querySelector('a.active');
  if (!nav || !current) return;
  const showCurrent = () => {
    const rect = current.getBoundingClientRect();
    const area = nav.getBoundingClientRect();
    if (nav.scrollWidth > nav.clientWidth && (rect.left < area.left || rect.right > area.right)) {
      nav.scrollLeft += rect.left + rect.width / 2 - area.left - area.width / 2;
    }
    const sidebar = nav.closest('.sidebar');
    if (window.matchMedia('(min-width: 721px)').matches && sidebar && sidebar.scrollHeight > sidebar.clientHeight) {
      const bounds = sidebar.getBoundingClientRect();
      if (rect.top < bounds.top || rect.bottom > bounds.bottom) {
        sidebar.scrollTop += rect.top + rect.height / 2 - bounds.top - bounds.height / 2;
      }
    }
  };
  showCurrent();
  window.addEventListener('resize', showCurrent);
})();

// Personal operational notifications. This never refreshes or resets an active form.
(() => {
  const count = document.querySelector('#personal-notice-count[data-count-url]');
  if (!count) return;
  let busy = false;
  const refresh = async () => {
    if (busy || document.hidden) return;
    busy = true;
    try {
      const response = await fetch(count.dataset.countUrl, {credentials: 'same-origin', headers: {Accept: 'application/json'}, cache: 'no-store'});
      if (!response.ok || response.redirected) return;
      const data = await response.json();
      if (!Number.isInteger(data.unread) || data.unread < 0) return;
      count.textContent = data.unread;
      count.hidden = data.unread === 0;
    } catch (e) { /* retry on next visible interval */ }
    finally { busy = false; }
  };
  setInterval(refresh, 30000);
  document.addEventListener('visibilitychange', refresh);
})();

// Explicit role-filtered section picker on mobile. Horizontal strip works without JS.
(() => {
  const sidebar = document.querySelector('.sidebar');
  const toggle = sidebar?.querySelector('.mobile-sections-toggle');
  const nav = sidebar?.querySelector('.side-nav');
  if (!toggle || !nav) return;
  toggle.hidden = false;
  document.body.classList.add('has-mobile-sections');
  const mobile = window.matchMedia('(max-width: 720px)');
  const setOpen = (open) => {
    sidebar.classList.toggle('nav-expanded', open);
    toggle.setAttribute('aria-expanded', String(open));
    toggle.querySelector('span').textContent = open ? 'Свернуть разделы' : 'Все разделы';
    if (!open && mobile.matches) {
      // Reveal the current tab again after switching back to a horizontal strip.
      const current = nav.querySelector('a.active');
      if (current) nav.scrollLeft = Math.max(0, current.offsetLeft - nav.clientWidth / 2 + current.offsetWidth / 2);
    }
  };
  toggle.addEventListener('click', () => setOpen(toggle.getAttribute('aria-expanded') !== 'true'));
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && toggle.getAttribute('aria-expanded') === 'true') {
      setOpen(false);
      toggle.focus();
    }
  });
  document.addEventListener('click', (event) => {
    if (toggle.getAttribute('aria-expanded') === 'true' && !sidebar.contains(event.target)) setOpen(false);
  });
  mobile.addEventListener('change', () => setOpen(false));
})();

(() => {
  const count = document.querySelector('#guest-call-count');
  if (!count) return;
  async function checkCalls() {
    if (document.hidden) return;
    try {
      const res = await fetch('/staff/guests/?count=1',{cache:'no-store'});
      if (!res.ok || res.redirected) return;
      const data = await res.json();
      count.textContent = data.count ? '(' + data.count + ')' : '';
    } catch { /* Leave the last successful count visible. */ }
  }
  checkCalls();
  setInterval(checkCalls,20000);
})();
