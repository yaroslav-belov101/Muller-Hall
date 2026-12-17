(() => {
  const tools = document.querySelector('#menu-tools');
  if (!tools) return;
  const search = document.querySelector('#menu-search');
  const available = document.querySelector('#menu-available');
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
    let count = 0;
    for (const item of items) {
      item.hidden = (available.checked && item.dataset.stopped === 'true') ||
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
  tools.hidden = false;
  search.addEventListener('input', update);
  available.addEventListener('change', update);
  update();
})();
