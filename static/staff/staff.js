(() => {
  // Подтверждение опасных действий: <form data-confirm="Текст"> или <button data-confirm="Текст">.
  document.addEventListener('submit', (event) => {
    const submitter = event.submitter;
    const text = submitter?.dataset.confirm || event.target.dataset.confirm;
    if (text && !window.confirm(text)) event.preventDefault();
  });

  // Сообщения исчезают сами.
  document.querySelectorAll('.messages .alert-success').forEach((node) => {
    setTimeout(() => { node.style.transition = 'opacity .4s'; node.style.opacity = '0'; setTimeout(() => node.remove(), 450); }, 5000);
  });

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
    if (nav.scrollWidth <= nav.clientWidth) return;
    const rect = current.getBoundingClientRect();
    const area = nav.getBoundingClientRect();
    if (rect.left < area.left || rect.right > area.right) {
      nav.scrollLeft += rect.left + rect.width / 2 - area.left - area.width / 2;
    }
  };
  showCurrent();
  window.addEventListener('resize', showCurrent);
})();
