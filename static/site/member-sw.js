const offlineMenu = '/my/menu-copy/';
async function refreshMenu(){
  const response = await fetch(offlineMenu,{credentials:'omit',cache:'no-store'});
  if (!response.ok || response.redirected) throw Error('Menu unavailable');
  const cache=await caches.open('muller-public-menu-v1');
  await cache.put(offlineMenu,response.clone());
  return response;
}
self.addEventListener('install',e=>e.waitUntil(refreshMenu().catch(()=>{})));
self.addEventListener('fetch',event=>{
  if(event.request.mode!=='navigate' || event.request.method!=='GET')return;
  const path = new URL(event.request.url).pathname;
  const fallback = () => new Response('<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><h1>Мой Müller</h1><p>Нет связи. Проверьте подключение и обновите страницу.</p><a href="/my/">Попробовать снова</a> · <a href="/my/menu-copy/">Сохранённое меню</a>',{headers:{'Content-Type':'text/html;charset=utf-8'}});
  if (path===offlineMenu){
    event.respondWith(refreshMenu().catch(async()=>await caches.match(offlineMenu)||fallback()));
  }else event.respondWith(fetch(event.request).catch(fallback));
});
self.addEventListener('push',e=>e.waitUntil(self.registration.showNotification('Мой Müller',{body:'Статус посещения изменился. Откройте кабинет.',icon:'/static/photos/club-192.png'})));
self.addEventListener('notificationclick',e=>{e.notification.close();e.waitUntil(clients.openWindow('/my/'));});
