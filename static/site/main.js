/* =========================================================
   MULLER HALL — navigation, booking dialog and demo forms
   ========================================================= */
(() => {
  const menuButton = document.querySelector('.menu-toggle');
  const navigation = document.querySelector('.main-nav');
  const toast = document.querySelector('.toast');
  let toastTimer;
  const retryTracker = window.MullerRequestRetry?.createRetryTracker();

  // Mobile navigation
  menuButton?.addEventListener('click', () => {
    const isOpen = navigation.classList.toggle('is-open');
    menuButton.setAttribute('aria-expanded', String(isOpen));
  });

  navigation?.querySelectorAll('a').forEach((link) => {
    link.addEventListener('click', () => {
      navigation.classList.remove('is-open');
      menuButton?.setAttribute('aria-expanded', 'false');
    });
  });

  // Ошибка показывается внутри формы: всплывашка не видна поверх модального окна.
  function showError(form, message) {
    let box = form.querySelector('.form-error');
    if (!box) {
      box = document.createElement('p');
      box.className = 'form-error';
      box.setAttribute('role', 'alert');
      form.querySelector('button[type="submit"]').before(box);
    }
    box.textContent = message;
    box.hidden = !message;
    if (message) box.scrollIntoView({ block: 'nearest' });
  }

  function showMessage(message) {
    toast.textContent = message;
    toast.classList.add('is-visible');
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => toast.classList.remove('is-visible'), 5200);
  }

  // Send public website forms to the Django backend.
  function getCookie(name) {
    const cookie = document.cookie.split('; ').find((row) => row.startsWith(`${name}=`));
    return cookie ? decodeURIComponent(cookie.split('=').slice(1).join('=')) : '';
  }

  async function submitRequest(event) {
    event.preventDefault();
    const form = event.currentTarget;
    if (!form.reportValidity()) return;
    const submitButton = form.querySelector('button[type="submit"]');
    if (submitButton?.disabled) return;

    const data = Object.fromEntries(new FormData(form).entries());
    if (form.id === 'banquet-form') data.service = 'banquet';
    data.mode = 'review';

    if (submitButton) submitButton.disabled = true;
    showError(form, '');
    try {
      const response = await fetch('/api/requests/', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRFToken': getCookie('csrftoken'),
        },
        body: JSON.stringify(retryTracker.prepare(data)),
      });
      const result = await response.json().catch(() => ({}));
      if (result.code === 'idempotency_conflict') retryTracker.reset();
      if (!response.ok || !result.ok) throw new Error(result.error || 'Не удалось отправить заявку.');
      showMessage(result.message || 'Заявка отправлена. Администратор свяжется с вами.');
      retryTracker.reset();
      form.reset();
      let link = form.querySelector('.banquet-status');
      if (result.status_url) {
        if (!link) {
          link = document.createElement('a');
          link.className = 'text-link banquet-status';
          form.append(link);
        }
        link.href = result.status_url;
        link.textContent = 'Заявка отправлена — проверить статус';
      }
    } catch (error) {
      showError(form, error instanceof TypeError ? 'Нет соединения. Попробуйте ещё раз или позвоните нам.' : error.message);
    } finally {
      if (submitButton) submitButton.disabled = false;
    }
  }

  document.querySelector('#banquet-form')?.addEventListener('submit', submitRequest);
})();
