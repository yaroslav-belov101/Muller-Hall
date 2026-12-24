(() => {
  const $ = sel => document.querySelector(sel);
  const pass = $('.password-toggle');
  if (pass) {
    const field = $('#id_password');
    if (!field) return;
    pass.hidden=false;
    pass.addEventListener('click',()=>{
      field.type=field.type==='password'?'text':'password';
      pass.textContent=field.type==='password'?'Показать пароль':'Скрыть пароль';
    });
  }
  const nav=$('#staff-navigation');
  if(!nav) return;
  const links=[...nav.querySelectorAll('a')];
  const mobile=matchMedia('(max-width:720px)');
  const area=$('.section-search'), field=$('#find-section');
  const current=links.find(a=>a.pathname===location.pathname) ||
    links.filter(a=>location.pathname.startsWith(a.pathname)).sort((a,b)=>b.pathname.length-a.pathname.length)[0] ||
    nav.querySelector('.active');
  if(current){
    for(const a of links){
      a.classList.toggle('active',a===current);
      if(a===current) a.setAttribute('aria-current','page');
      else a.removeAttribute('aria-current');
    }
    $('.section-trail strong').textContent=current.querySelector('span').childNodes[0].textContent.trim();
    if(!mobile.matches) nav.scrollTop=Math.max(0,current.offsetTop-nav.offsetTop-nav.clientHeight/2);
  }
  const clean = s=>s.trim().toLocaleLowerCase('ru').replaceAll('ё','е');
  function filter(){
    const tokens=clean(field.value).split(/\s+/);
    links.forEach(a=>a.hidden=!tokens.every(q=>clean(a.textContent).includes(q)));
    area.querySelector('small').hidden=links.some(a=>!a.hidden);
  }
  function reset(){
    field.value='';filter();
    area.hidden=mobile.matches || links.length<6;
  }
  reset();mobile.addEventListener('change',reset);
  field.addEventListener('input',filter);
  field.addEventListener('keydown',e=>{
    if(e.key==='Escape'){reset();field.blur();}
    if(e.key==='Enter'){e.preventDefault();links.find(a=>!a.hidden)?.click();}
  });
  document.addEventListener('keydown',e=>{
    if(!area.hidden && (e.ctrlKey||e.metaKey) && e.code==='KeyK'){
      e.preventDefault();field.focus();field.select();
    }
  });
  const up=$('.return-top');
  if(up){
    const show=()=>up.hidden=window.scrollY<Math.max(innerHeight,650);
    show();addEventListener('scroll',show,{passive:true});
  }
  for(const a of document.querySelectorAll('.desk-links a')){
    a.addEventListener('click',()=>{
      const section=$(a.hash);
      if(section?.tagName==='DETAILS') section.open=true;
    });
  }
  const main=$('#main-content');
  const headings=[...main.querySelectorAll('h2')].filter(el=>!el.closest('details, article, .staff-day, .hall-layout, .work-queue') && el.textContent.trim().length<75);
  if(headings.length>=3 && !$('.desk,.venue-columns,.work-hero,.hall-head')){
    const intro=main.querySelector('.page-intro,.work-page-head');
    if(intro){
      const label=document.createElement('label');
      label.className='page-jump';
      const select=document.createElement('select');
      select.setAttribute('aria-label','Перейти к разделу страницы');
      select.add(new Option('На странице…',''));
      headings.forEach((h,i)=>select.add(new Option(h.textContent.trim(),String(i))));
      select.onchange=()=>{
        if(!select.value) return;
        const h=headings[Number(select.value)];
        h.tabIndex=-1;h.focus({preventScroll:true});h.scrollIntoView({block:'start'});
        select.value='';
      };
      label.append(select);intro.append(label);
    }
  }
  for(const wrap of document.querySelectorAll('.table-wrap,.analytics-table-scroll,.analytics-chart-scroll')){
    if(wrap.scrollWidth>wrap.clientWidth){
      wrap.tabIndex=0;
      if(!wrap.hasAttribute('aria-label'))wrap.setAttribute('aria-label','Таблица с прокруткой по горизонтали');
    }
  }
})();

// Быстрые переходы формируются только из доступных сотруднику разделов.
(() => {
  const links = [...document.querySelectorAll('#staff-navigation a')];
  const names = {workspace:'Главная',hall:'Зал',requests:'Брони',orders:'Заказы',menu:'Меню',guests:'Гости','my-notices':'События',schedule:'График'};
  const priority = document.querySelector('.user-chip small')?.textContent.includes('Бармен')
    ? ['workspace','orders','menu','hall','guests'] : Object.keys(names);
  let count = 0;
  for (const key of priority) {
    const link = links.find(a => a.pathname === '/staff/'+key+'/');
    if (!link || count === 4) continue;
    link.dataset.short = names[key];
    link.style.setProperty('--rank',count++);
  }
  if (count) document.querySelector('#staff-navigation').classList.add('quick-nav');
  document.querySelectorAll('.metric-fold').forEach(fold=>{
    const desktop = matchMedia('(min-width: 961px)');
    fold.open = desktop.matches;
    desktop.addEventListener('change',()=>fold.open=desktop.matches);
  });
})();
