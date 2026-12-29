/* Gruppierte Methodenauswahl; ohne JavaScript bleiben sämtliche Gruppen sichtbar. */
(() => {
  const area = document.getElementById('opt-methods');
  if (!area) return;
  const bar = area.querySelector('.opt-method-tabs');
  const tabs = [...area.querySelectorAll('[data-method-tab]')];
  const panels = [...area.querySelectorAll('[data-method-panel]')];
  const current = document.getElementById('opt-current-method');

  function activate(key, focus = false) {
    const panel = panels.find(item => item.dataset.methodPanel === key);
    if (!panel) return;
    const choices = [...panel.querySelectorAll('input[name="method"]')];
    const choice = choices.find(item => item.checked) || choices.find(item => item.value === panel.dataset.lastMethod) || choices[0];
    if (!choice) return;
    choice.checked = true;
    panel.dataset.lastMethod = choice.value;
    current.textContent = choice.nextElementSibling.textContent;
    panels.forEach(item => { item.hidden = item !== panel; });
    tabs.forEach(tab => {
      const active = tab.dataset.methodTab === key;
      tab.setAttribute('aria-selected', String(active));
      tab.tabIndex = active ? 0 : -1;
      tab.classList.toggle('is-active', active);
      if (active && focus) {
        tab.focus({preventScroll: true});
        tab.scrollIntoView({block: 'nearest', inline: 'nearest'});
      }
    });
    area.dataset.activeGroup = key;
  }

  bar.setAttribute('role', 'tablist');
  tabs.forEach((tab, index) => {
    tab.setAttribute('role', 'tab');
    tab.addEventListener('click', () => activate(tab.dataset.methodTab));
    tab.addEventListener('keydown', event => {
      let next;
      if (event.key === 'ArrowRight') next = (index + 1) % tabs.length;
      else if (event.key === 'ArrowLeft') next = (index - 1 + tabs.length) % tabs.length;
      else if (event.key === 'Home') next = 0;
      else if (event.key === 'End') next = tabs.length - 1;
      else return;
      event.preventDefault();
      activate(tabs[next].dataset.methodTab, true);
    });
  });
  panels.forEach(panel => {
    panel.setAttribute('role', 'tabpanel');
    panel.setAttribute('aria-labelledby', 'opt-method-tab-' + panel.dataset.methodPanel);
  });
  area.addEventListener('change', event => {
    if (event.target.matches('input[name="method"]')) activate(event.target.closest('[data-method-panel]').dataset.methodPanel);
  });
  const restore = () => {
    const checked = area.querySelector('input[name="method"]:checked');
    activate(checked ? checked.closest('[data-method-panel]').dataset.methodPanel : area.dataset.activeGroup);
  };
  restore();
  bar.hidden = false;
  window.addEventListener('pageshow', restore);
})();
