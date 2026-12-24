(() => {
  const $ = id => document.getElementById('live-'+id);
  if(!$('open')) return;
  const key='muller:alerts:'+ $('open').dataset.user;
  const topics={service:'Вызовы и счёт',kitchen:'Приготовление',ready:'Готовые блюда',booking:'Брони',stock:'Остатки',review:'Отзывы',shift:'Моя смена',system:'Система'};
  let prefs={}, audio, last=null, busy=false, timer, replay=new Map(), history=[];
  try{prefs=JSON.parse(localStorage.getItem(key)) || {};}catch{}
  const controls={toast:$('toast'), sound:$('sound'),volume:$('volume')};
  function enableAudio(){
    try{
      audio ||= new AudioContext();
      if(audio.state==='suspended') audio.resume().catch(()=>{});
    }catch{ $('status').textContent='Звук недоступен'; }
  }
  function beep(kind){
    if(!audio) return;
    const oscillator=audio.createOscillator(), gain=audio.createGain(), now=audio.currentTime;
    oscillator.frequency.value=400+Object.keys(topics).indexOf(kind)*95;
    gain.gain.setValueAtTime(Number($('volume').value)*0.0015,now);
    gain.gain.linearRampToValueAtTime(0,now+0.38);
    oscillator.connect(gain).connect(audio.destination);
    oscillator.start();oscillator.stop(now+0.4);
  }
  for(const [name,title] of Object.entries(topics)){
    const label=document.createElement('label'), box=document.createElement('input');
    box.type='checkbox';box.checked=true;
    controls[name]=box;label.append(box,' '+title);$('types').append(label);
  }
  for(const [name,box] of Object.entries(controls)){
    const prop=name==='volume'?'value':'checked';
    box[prop]=prefs[name]??box[prop];
    box.onchange=()=>{
      prefs[name]=box[prop];
      try{localStorage.setItem(key,JSON.stringify(prefs));}catch{}
      if(name==='sound' && box.checked){enableAudio();beep('service');}
    };
  }
  document.addEventListener('pointerdown',()=>{if(controls.sound.checked) enableAudio();},{passive:true});
  $('test').onclick=()=>{enableAudio();beep('ready');};
  $('open').onclick=()=>$('panel').showModal();
  $('close').onclick=()=>$('panel').close();
  $('pop').querySelector('button').onclick=()=>$('pop').hidden=true;
  function paint(node,rows){
    const fragment=document.createDocumentFragment();
    for(const e of rows){
      const a=document.createElement('a');
      a.href=e.url;a.className='live-item';a.dataset.priority=e.priority;
      a.textContent=e.label;fragment.append(a);
    }
    if(!rows.length)fragment.append('Пока нет событий');
    if(!node.contains(document.activeElement))node.replaceChildren(fragment);
  }
  function notify(e,more){
    if(controls.sound.checked)beep(e.kind);
    if(!controls.toast.checked)return;
    const a=$('pop').querySelector('a');
    a.textContent=e.label+(more?' · ещё '+more:'');a.href=e.url;
    $('pop').hidden=false;
    clearTimeout(timer);timer=setTimeout(()=>$('pop').hidden=true,8500);
  }
  const work=$('work');
  let listVersion;
  async function updateList(data){
    const jobs=document.querySelector('.order-queue-grid');
    const target=jobs || document.querySelector('.desk .service-grid');
    if(!target)return;
    const version=JSON.stringify(jobs ? data.queue : data.events.filter(e=>e.kind==='service').map(e=>e.id));
    if(listVersion===undefined){listVersion=version;return;}
    if(version===listVersion || target.contains(document.activeElement))return;
    const r=await fetch(location.href,{cache:'no-store'});
    if(!r.ok||r.redirected)return;
    const page=new DOMParser().parseFromString(await r.text(),'text/html');
    if(page.querySelector('#live-open')?.dataset.user!==$('open').dataset.user)return;
    const incoming=page.querySelector(jobs?'.order-queue-grid':'.desk .service-grid');
    if(!incoming||target.contains(document.activeElement))return;
    target.replaceChildren(...incoming.children);
    if(!jobs){
      const label=document.querySelector('.desk-links a[href="#calls"]');

      const copy=page.querySelector('.desk-links a[href="#calls"]');
      if(label && copy)label.textContent=copy.textContent;
    }
    listVersion=version;
    timers();
  }
  function receive(data){
    const {events,counts}=data;
    const now=Date.now(), next=new Set(), fresh=[];
    for(const e of events){
      next.add(e.id);
      if(last && (!last.has(e.id) || (e.repeat && now-(replay.get(e.id)||0)>=120000))){
        if(controls[e.kind]?.checked)fresh.push(e);
        replay.set(e.id,now);
      }
    }
    for(const id of replay.keys())if(!next.has(id))replay.delete(id);
    const stamp=new Date().toLocaleTimeString('ru-RU');
    const changed=events.filter(e=>!last?.has(e.id)).map(e=>({...e,label:stamp+' · '+e.label}));
    history=[...changed,...history].slice(0,50);
    if(fresh.length)notify(fresh[0],fresh.length-1);
    last=next;
    $('status').textContent='Обновлено в '+stamp;
    $('count').textContent=events.length || '';
    paint($('events'),events);paint($('log'),history);
    window.mullerService=data.tables;
    window.dispatchEvent(new Event('servicechange'));
    if(work){
      work.hidden=false;
      work.querySelector('p').textContent='Мест обслуживания · '+counts.tables+'   /   В работе · '+counts.waiting+'   /   Готово · '+counts.ready+'   /   Вызовы · '+counts.calls+'   /   Дольше 3 мин · '+counts.delayed;
      paint(work.lastElementChild,events.slice(0,4));
    }
  }
  async function poll(){
    if(busy)return;
    busy=true;
    try{
      const response=await fetch('/staff/live/',{cache:'no-store'});
      if(response.redirected || [401,403].includes(response.status)){
        location.replace('/staff/login/');return;
      }
      if(!response.ok)throw Error();
      const data=await response.json();
      if(String(data.owner)!==$('open').dataset.user){location.reload();return;}
      receive(data);
      await updateList(data);
    }catch{$('status').textContent='Связь прервана. Показаны последние данные.';}
    finally{busy=false;}
  }
  function timers(){
    for(const n of document.querySelectorAll('[data-sent]')){
      const m=Math.max(0,Math.floor((Date.now()/1000-Number(n.dataset.sent))/60));
      n.textContent=m+' мин';n.style.color=m>=15?'#ffbf7e':'';
    }
  }
  poll();timers();
  setInterval(()=>{poll();timers();},12000);
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)poll();});
})();
