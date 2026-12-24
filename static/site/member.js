if ('serviceWorker' in navigator) {
  navigator.serviceWorker.register('/my/sw.js', {scope:'/my/'}).catch(()=>{});
  const form=document.querySelector('#push');
  if (form) form.addEventListener('submit',async e=>{
    e.preventDefault();
    try {
      const registration=await navigator.serviceWorker.ready;
      if(form.elements.action.value==='push'){
        const sub=await registration.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:form.dataset.key});
        form.elements.subscription.value=JSON.stringify(sub);
      }else{
        const sub=await registration.pushManager.getSubscription();
        if(sub) await sub.unsubscribe();
      }
      form.submit();
    } catch {alert('Проверьте разрешение на уведомления и поддержку push в браузере.');}
  });
}
window.addEventListener('beforeinstallprompt',event=>{
  const button=document.querySelector('#install');
  if(!button) return;
  event.preventDefault();
  button.hidden=false;
  button.onclick=async()=>{await event.prompt();button.hidden=true;};
});
document.addEventListener('click',event=>{
  if(!event.target.closest('#renew-card'))return;
  document.querySelector('#club-card img').src='/my/card/?t='+Date.now();
});
function invitations(){
for (const button of document.querySelectorAll('.invite')) {
  button.onclick=async()=>{
    const text=button.dataset.invite;
    try{
      if(navigator.share) await navigator.share({text});
      else {await navigator.clipboard.writeText(text);button.textContent='Приглашение скопировано';}
    }catch(error){if(error.name!=='AbortError')window.prompt('Скопируйте текст приглашения',text);}
  };
}
}
invitations();
const changed = document.querySelector('#member-update');
if (changed) {
  let last,busy=false,dirty=false;
  document.addEventListener('input',()=>{dirty=true;});
  document.addEventListener('submit',()=>{dirty=true;});
  async function refresh(){
    if (busy) return;
    busy=true;
    try {
      const r=await fetch('/my/updates/',{cache:'no-store'});
      if (r.status===401) {window.location.replace('/my/login/'); return;}
      if (!r.ok) return;
      const {revision}=await r.json();
      if(last && last!==revision){
        changed.hidden=false;
        changed.firstChild.textContent='Изменения в кабинете · ';
        if(!dirty && ['home','orders','bookings','notifications','support','certificates'].includes(document.querySelector('.account')?.dataset.page)
            && document.activeElement===document.body && !document.querySelector('details:not(.side details)[open]') && !document.hidden){
          location.reload();
        }
        document.title='• Новые события · Мой Müller';
        if (document.querySelector('#demo-notices') && sessionStorage.getItem('mh-local-alerts')==='on') showLocalAlert('Статус изменился. Откройте кабинет.');
      }
      last=revision;
    } catch { /* Retry on the next poll. */ } finally {busy=false;}
  }
  refresh();
  setInterval(refresh,15000);
}
async function showLocalAlert(body){
  if (!('Notification' in window) || Notification.permission!=='granted') return;
  if ('serviceWorker' in navigator) {
    const reg=await navigator.serviceWorker.ready;
    await reg.showNotification('Мой Müller',{body,tag:'mh-local'});
  }else new Notification('Мой Müller',{body});
}
const localNotices=document.querySelector('#demo-notices');
if(localNotices){
  const help=document.querySelector('#demo-notice-help');
  const label=()=>localNotices.textContent=sessionStorage.getItem('mh-local-alerts')==='on'?'Выключить уведомления':'Включить уведомления браузера';
  label();
  localNotices.onclick=async()=>{
    if(sessionStorage.getItem('mh-local-alerts')==='on'){
      sessionStorage.removeItem('mh-local-alerts');
      label();
      return;
    }
    try{
      if(!('Notification' in window) || await Notification.requestPermission()!=='granted') throw Error();
      await showLocalAlert('Проверка уведомлений. Оставьте кабинет открытым.');
      sessionStorage.setItem('mh-local-alerts','on');
      label();
    }catch{help.textContent='Уведомления браузера недоступны. Новые события будут показаны в кабинете.';}
  };
}

(() => {
  const account = document.querySelector('.account');
  if (!account) return;
  const edit = document.getElementById('edit-profile');
  const hash = location.hash.slice(1);
  const old = {visits:'bookings',saved:'favorites',alerts:'notifications',history:'bookings/?status=completed',credentials:'settings/#credentials','club-card':'club/#club-card'};
  if (account.dataset.page==='home' && (Object.hasOwn(old,hash) || /^(profile|club|cart|more|visit-\d+)$/.test(hash))) {
    location.replace('/my/'+(old[hash] || (hash.startsWith('visit-')?'bookings/'+hash.slice(6)+'/':hash+'/')));
  }
  const find = document.getElementById('find-link');
  if (find) find.oninput = () => {
    document.querySelectorAll('.directory details').forEach(group=>{
      group.open=true;
      group.querySelectorAll('a').forEach(a=>a.hidden=!a.textContent.toLowerCase().includes(find.value.toLowerCase()));
      group.hidden=!group.querySelector('a:not([hidden])');
    });
  };
  const reveal = () => {
    const target=document.getElementById(location.hash.slice(1));
    if(target instanceof HTMLDetailsElement){
      target.open=true;
      target.scrollIntoView();
    }
  };
  window.addEventListener('hashchange', reveal);
  reveal();
  document.addEventListener('toggle', e => {
    if (e.target.id === 'club-card' && e.target.open) {
      const img = e.target.querySelector('img');
      img.src = img.dataset.src + '?t=' + Date.now();
    }
  }, true);
  if(!edit)return;
  let preview;
  const avatar = document.getElementById('avatar-preview');
  const clear = edit.elements.clear_photo;
  const photo = edit.elements.photo;
  const letter = document.getElementById('avatar-letter');
  const original = !avatar.hidden;
  function showPhoto(show, src, status) {
    avatar.hidden = !show;
    letter.hidden = show;
    avatar.src = src;
    document.getElementById('photo-status').textContent = status;
  }
  const warn = event => {
    event.preventDefault();
    event.returnValue = '';
  };
  edit.addEventListener('submit', () => window.removeEventListener('beforeunload', warn));
  edit.addEventListener('input', () => {
    window.addEventListener('beforeunload', warn);
    document.getElementById('edit-state').textContent = 'Есть несохранённые изменения';
  });
  photo.onchange = () => {
    const file = photo.files[0];
    if (preview) URL.revokeObjectURL(preview);
    if (clear) clear.checked = false;
    const oversized = file && file.size > 3000000;
    photo.setCustomValidity(oversized ? 'Выберите фото до 3 МБ.' : '');
    if (oversized) photo.reportValidity();
    if (file && !oversized) showPhoto(true, preview = URL.createObjectURL(file), file.name);
    else showPhoto(original, '/my/avatar/', oversized ? 'Фото больше 3 МБ' : '');
  };
  if (clear) clear.onchange = () => {
    if (clear.checked) {
      photo.value = '';
      photo.setCustomValidity('');
    }
    showPhoto(!clear.checked, '/my/avatar/', '');
  };
  if (account.hasAttribute('data-invalid')) edit.querySelector('[aria-invalid=true]')?.focus();
})();
