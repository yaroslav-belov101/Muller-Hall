(() => {
  const tools = document.querySelector('#menu-tools');
  if (!tools) return;
  const search = document.querySelector('#menu-search');
  const available = document.querySelector('#menu-available');
  const limit = document.querySelector('#price-limit');
  const favorites = tools.querySelector('#menu-favorites');
  const avoid = document.querySelector('#avoid-food');
  const vegan = document.querySelector('#vegan-only');
  const declared = document.querySelector('#declared-only');
  const results = document.querySelector('#menu-results');
  const empty = document.querySelector('#menu-empty');
  const groups = [...document.querySelectorAll('.menu-group')];
  const items = [...document.querySelectorAll('.menu-item')];
  const nav = document.querySelector('.menu-tabs');
  const links = [...nav.querySelectorAll('a')];
  const normalize = value => value.toLocaleLowerCase('ru').replace(/ё/g, 'е').trim();
  if (!items.length) { nav.hidden = true; return; }
  const texts = new Map(items.map(item => [item, normalize(item.querySelector('.menu-item-copy').textContent)]));
  function update() {
    const words = normalize(search.value).split(/\s+/).filter(Boolean);
    const excludes = avoid.value.split(',').map(normalize).filter(Boolean);
    let count = 0;
    for (const item of items) {
      item.hidden = (limit.value && (!item.dataset.price || Number(item.dataset.price.replace(',','.')) > Number(limit.value))) ||
        (vegan.checked && !item.querySelector('.menu-vegan')) ||
        (declared.checked && !item.dataset.allergens.trim()) ||
        excludes.some(word => texts.get(item).includes(word)) ||
        (available.checked && item.dataset.stopped === 'true') ||
        (favorites?.checked && !item.querySelector('[aria-pressed="true"]')) ||
        !words.every(word => texts.get(item).includes(word));
      if (!item.hidden) count++;
    }
    const visibleAnchors = new Set();
    for (const group of groups) {
      for (const section of group.querySelectorAll('.menu-section')) {
        section.hidden = !section.querySelector('.menu-item:not([hidden])');
        if (!section.hidden) visibleAnchors.add(section.id);
      }
      group.hidden = !group.querySelector('.menu-section:not([hidden])');
      if (!group.hidden) visibleAnchors.add(group.id);
    }
    for (const link of links) link.hidden = !visibleAnchors.has(link.getAttribute('href').slice(1));
    nav.hidden = count === 0;
    empty.hidden = count !== 0;
    results.textContent = 'Найдено: ' + count + ' из ' + items.length;
  }
  const sheet = document.querySelector('#dish-sheet');
  for(const item of items){
    const button=item.querySelector('.dish-info');
    button.hidden=false;
    button.onclick=()=>{
      const body=sheet.querySelector('div');
      body.replaceChildren();
      for(const src of item.querySelectorAll('img,h4,p,.menu-meta,.menu-price,.dish-tools,.guest-menu-stopped')){
        const node=src.cloneNode(true);
        if(node.tagName==='H4')node.id='dish-name';
        body.append(node);
      }
      sheet.showModal();
    };
  }
  sheet.addEventListener('close',()=>sheet.querySelector('div').replaceChildren());
  for(const field of [avoid,vegan,declared])field.addEventListener('input',update);
  function reset(){
    avoid.value='';
    declared.checked=vegan.checked=false;
    search.value = limit.value = '';
    available.checked = false;
    if (favorites) favorites.checked = false;
    update();
  }
  document.querySelectorAll('.menu-picks a').forEach(link=>link.addEventListener('click',reset));
  tools.querySelector('.reset-menu').addEventListener('click',()=>{reset();search.focus();});
  favorites?.addEventListener('change', update);
  tools.hidden = false;
  limit.addEventListener('input', update);
  search.addEventListener('input', update);
  available.addEventListener('change', update);
  update();
})();
