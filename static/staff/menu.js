(() => {
  const form = document.querySelector('.menu-admin-filters');
  if (!form) return;
  const group = form.elements.group;
  const section = form.elements.section;
  if (!group || !section) return;
  function filterSections(reset) {
    for (const option of section.options) {
      const match = !group.value || !option.value || option.dataset.group === group.value;
      option.hidden = !match;
      option.disabled = !match;
    }
    if (reset && section.selectedOptions[0]?.disabled) section.value = '';
  }
  group.addEventListener('change', () => filterSections(true));
  filterSections(false);
})();
