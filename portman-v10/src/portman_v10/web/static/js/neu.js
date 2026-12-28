// Neue Oberfläche Portman (Anwendungsrahmen, 4. Dezember 2026): nur Bedienkomfort. Ohne dieses Skript bleiben alle
// Funktionen als normale Links und Formulare erreichbar. Keine Rechnung mit Beträgen: Sortierung vergleicht exakte
// Dezimal- und Bruchwerte aus data-sort-value oder dem angezeigten Text ohne Gleitkomma. Werte aus der Seite werden nur als Text eingesetzt.
(() => {
  'use strict';
  const root = document.documentElement;
  const $ = (selector, scope = document) => scope.querySelector(selector);
  const $$ = (selector, scope = document) => [...scope.querySelectorAll(selector)];
  const store = (storage, key, value) => { try { if (value === undefined) return storage.getItem(key); if (value === null) storage.removeItem(key); else storage.setItem(key, value); } catch (_) { return null; } return null; };

  // Hinweis unten in der Mitte
  let toastTimer = 0;
  const toast = (text) => {
    const element = $('#toast');
    if (!element) return;
    element.textContent = text;
    element.classList.add('is-on');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => element.classList.remove('is-on'), 1800);
  };

  // Farbschema: automatisch → hell → dunkel (gemeinsam mit der bisherigen Oberfläche gemerkt)
  const themeToggle = $('#theme-toggle');
  if (themeToggle) {
    const labels = { auto: 'automatisch', light: 'hell', dark: 'dunkel' };
    const show = (mode) => {
      themeToggle.dataset.mode = mode;
      themeToggle.title = `Farbschema: ${labels[mode]} – klicken zum Wechseln`;
      themeToggle.setAttribute('aria-label', themeToggle.title);
    };
    show(root.dataset.theme || 'auto');
    themeToggle.hidden = false;
    themeToggle.addEventListener('click', () => {
      const next = { auto: 'light', light: 'dark', dark: 'auto' }[themeToggle.dataset.mode] || 'auto';
      if (next === 'auto') delete root.dataset.theme; else root.dataset.theme = next;
      store(localStorage, 'v10-theme', next === 'auto' ? null : next);
      show(next);
    });
  }

  // Seitenleiste ein-/ausklappen
  const navToggle = $('#nav-toggle');
  const toggleNav = () => {
    const wide = root.classList.toggle('nav-wide');
    store(localStorage, 'v10-neu-nav', wide ? 'wide' : null);
    if (navToggle) navToggle.querySelector('.label').textContent = wide ? 'Einklappen' : 'Ausklappen';
  };
  if (navToggle) {
    navToggle.hidden = false;
    navToggle.querySelector('.label').textContent = root.classList.contains('nav-wide') ? 'Einklappen' : 'Ausklappen';
    navToggle.addEventListener('click', toggleNav);
  }

  // Zeilendichte kompakt/komfortabel
  const toggleDensity = () => {
    const dense = root.classList.toggle('dense');
    store(localStorage, 'v10-neu-density', dense ? 'compact' : null);
    toast(dense ? 'Kompakte Zeilen' : 'Komfortable Zeilen');
  };

  // Fehlende Logos ausblenden; darunter bleibt das Monogramm. Ladefehler in der Erfassungsphase, damit auch Fehler vor
  // dem Start dieses Skripts und in nachgeladenen Bereichen ankommen.
  document.addEventListener('error', (event) => { if (event.target.matches?.('img.logo')) event.target.hidden = true; }, true);
  const enhanceLogos = (scope) => {
    for (const img of $$('img.logo', scope)) {
      if (img.complete && img.naturalWidth === 0) img.hidden = true;
      else img.addEventListener('error', () => { img.hidden = true; }, { once: true });
    }
  };

  // Spaltensortierung: exakter Dezimalvergleich, Gruppen (Aktien vor ETF/Sonstigen) bleiben, unbekannt am Ende.
  // Die gewählte Sortierung gilt beim Blättern je Tabelle weiter (Sitzungsspeicher).
  const isDecimal = (value) => /^[+-]?\d+(\.\d+)?$/.test(value);
  const isRational = (value) => /^[+-]?\d+\/\d+$/.test(value);
  const asFraction = (value) => {
    if (value.includes('/')) {
      const [numerator, denominator] = value.split('/');
      return { numerator: BigInt(numerator), denominator: BigInt(denominator) };
    }
    const negative = value.startsWith('-');
    const unsigned = value.replace(/^[+-]/, '');
    const [whole, fraction = ''] = unsigned.split('.');
    const denominator = 10n ** BigInt(fraction.length);
    const numerator = BigInt(whole + fraction) * (negative ? -1n : 1n);
    return { numerator, denominator };
  };
  const compareNumeric = (a, b) => {
    const left = asFraction(a), right = asFraction(b);
    const leftProduct = left.numerator * right.denominator;
    const rightProduct = right.numerator * left.denominator;
    return leftProduct === rightProduct ? 0 : (leftProduct < rightProduct ? -1 : 1);
  };
  // Sortierwert einer Zelle: data-sort-value des Servers, sonst der sichtbare Hauptwert (ohne Unterzeilen und Marken) in
  // deutscher Schreibweise. Betrag, Prozent und Datum werden zu exaktem Dezimaltext, unbekannt zu ''.
  const MONTHS = ['januar', 'februar', 'märz', 'april', 'mai', 'juni', 'juli', 'august', 'september', 'oktober', 'november', 'dezember'];
  const SECONDARY = '.sub, .fee-meta, .pill, .chip, .visually-hidden, .fill-link, [aria-hidden="true"], [role="tooltip"], sup, small, form, details, select, button';
  const pad = (value, length = 2) => String(value).padStart(length, '0');
  const parseText = (raw) => {
    const text = raw.replace(/\s+/g, ' ').trim();
    if (['', '–', '-', '…', 'unbekannt', 'keine angabe', 'nicht belegt'].includes(text.toLowerCase())) return '';
    let match = text.match(/^(\d{1,2})\.(\d{1,2})\.(\d{4}|\d{2})(?!\d)(?:,? (\d{2}):(\d{2}))?/);
    if (match) return `${match[3].length === 2 ? '20' + match[3] : match[3]}${pad(match[2])}${pad(match[1])}.${match[4] || '00'}${match[5] || '00'}`;
    match = text.match(/^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2}))?/);
    if (match) return `${match[1]}${match[2]}${match[3]}.${match[4] || '00'}${match[5] || '00'}`;
    match = text.match(/^(?:(\d{1,2})\. )?([A-Za-zä]+)(?: (\d{4}))?$/);
    if (match && MONTHS.includes(match[2].toLowerCase())) return `${match[3] || '0'}${pad(MONTHS.indexOf(match[2].toLowerCase()) + 1)}${pad(match[1] || 0)}`;
    match = text.replace(/^(?:≈|ø|höchstens|mind\.|ca\.)\s*/i, '').replace(/^↓\s*/, '-').replace(/^↑\s*/, '').replace(/^[−–](?=\s?\d)/, '-')
      .match(/^([+-]?)\s?(\d{1,3}(?:\.\d{3})+|\d+)(?:([,.])(\d+))?(?=$|[\s%€$*])/);
    return match ? `${match[1]}${match[2].replaceAll('.', '')}${match[4] ? '.' + match[4] : ''}` : text;
  };
  const sortValue = (cell) => {
    if (cell.dataset.sortValue !== undefined) return cell.dataset.sortValue.trim();
    const input = cell.querySelector('input:not([type="hidden"]):not([type="radio"])');
    if (input) return input.type === 'checkbox' ? (input.checked ? '1' : '0') : parseText(input.value);
    const copy = cell.cloneNode(true);
    $$(SECONDARY, copy).forEach((part) => part.remove());
    if (copy.textContent.trim()) return parseText(copy.textContent);
    return cell.querySelector('form, select, button') ? '' : parseText(cell.textContent);
  };
  const dataRows = (table) => [...table.tBodies[0].rows].filter((row) => row.dataset.groupHead === undefined);
  const sortTable = (table, column, direction) => {
    const body = table.tBodies[0];
    const headers = [...table.tHead.rows[0].cells];
    headers.forEach((other) => { if (other.dataset.sortInitial) other.setAttribute('aria-sort', direction ? 'none' : other.dataset.sortInitial); });
    if (direction) headers[column].setAttribute('aria-sort', direction);
    const rows = dataRows(table).map((row) => ({ row, key: direction ? sortValue(row.cells[column]) : '' }));
    const known = rows.filter((item) => item.key !== '');
    const numeric = known.length > 0 && known.every((item) => isDecimal(item.key) || isRational(item.key));
    const sign = direction === 'descending' ? -1 : 1;
    rows.sort((left, right) => {
      const group = (left.row.dataset.group || '').localeCompare(right.row.dataset.group || '');
      if (group) return group;
      const a = left.key, b = right.key;
      if ((a === '') !== (b === '')) return a === '' ? 1 : -1;
      const result = a === '' ? 0 : (numeric ? compareNumeric(a, b) : a.localeCompare(b, 'de', { numeric: true, sensitivity: 'base' }));
      return sign * result || (left.row.dataset.sortIndex - right.row.dataset.sortIndex);
    });
    for (const item of rows) {
      const head = item.row.dataset.group === undefined ? null : body.querySelector(`tr[data-group-head][data-group="${item.row.dataset.group}"]`);
      body.append(...(head && !head.dataset.placed ? [head] : []), item.row);
      if (head) head.dataset.placed = '1';
    }
    $$('tr[data-group-head]', body).forEach((head) => { delete head.dataset.placed; });
  };
  // Alle Listen mit einfachem Kopf sind sortierbar. Ausgenommen: data-no-sort (Rechenwege, Raster, Kurvenpunkte, seitenweise Listen), verbundene
  // Zellen, mehrere Abschnitte und weniger als zwei Zeilen. Gemerkt wird je Seite und Tabelle die Spaltenüberschrift.
  const isSortable = (table) => {
    if (table.dataset.noSort !== undefined || !table.tHead || table.tHead.rows.length !== 1 || table.tBodies.length !== 1) return false;
    const headers = [...table.tHead.rows[0].cells], rows = dataRows(table);
    return rows.length > 1 && [...headers, ...rows.flatMap((row) => [...row.cells])].every((cell) => cell.colSpan === 1 && cell.rowSpan === 1)
      && rows.every((row) => row.cells.length === headers.length);
  };
  const enhanceTables = (scope) => {
    for (const table of $$('table', scope)) {
      if (table.dataset.sortReady || !isSortable(table)) continue;
      table.dataset.sortReady = '1';
      const rows = dataRows(table);
      rows.forEach((row, index) => { row.dataset.sortIndex = index; });
      const headers = [...table.tHead.rows[0].cells];
      const labels = headers.map((header) => {
        const copy = header.cloneNode(true);
        $$('[aria-hidden="true"], [role="tooltip"], .visually-hidden', copy).forEach((part) => part.remove());
        return copy.textContent.replace(/\s+/g, ' ').trim();
      });
      const key = `v10-neu-sort:${location.pathname}#${table.id || table.getAttribute('aria-label') || labels.join('|')}`;
      headers.forEach((header, column) => {
        if (!labels[column] || header.querySelector('a, button, input, select, details') || rows.every((row) => sortValue(row.cells[column]) === '')) return;
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'sort-header';
        button.title = `${header.title ? header.title + ' – ' : ''}Nach „${labels[column]}“ sortieren`;
        // Überschriften mit eigener Erklärung (Fokusziel) bleiben stehen; der Knopf kommt dahinter.
        if (header.querySelector('[tabindex]')) button.setAttribute('aria-label', button.title);
        else button.append(...header.childNodes);
        header.append(button);
        header.dataset.sortInitial = header.getAttribute('aria-sort') || 'none';
        header.setAttribute('aria-sort', header.dataset.sortInitial);
        button.addEventListener('click', () => {
          // Aufsteigend → absteigend → ursprüngliche Reihenfolge
          const active = table.dataset.sortColumn === String(column) ? header.getAttribute('aria-sort') : '';
          const direction = active === 'ascending' ? 'descending' : active === 'descending' ? null : 'ascending';
          sortTable(table, column, direction);
          if (direction) table.dataset.sortColumn = column; else delete table.dataset.sortColumn;
          store(sessionStorage, key, direction ? JSON.stringify({ label: labels[column], direction }) : null);
        });
      });
      try {
        const saved = JSON.parse(store(sessionStorage, key) || 'null');
        const column = saved ? labels.indexOf(saved.label) : -1;
        if (column >= 0 && headers[column].dataset.sortInitial) {
          sortTable(table, column, saved.direction === 'descending' ? 'descending' : 'ascending');
          table.dataset.sortColumn = column;
        }
      } catch (_) { /* ohne gespeicherte Sortierung: Serverreihenfolge */ }
    }
  };

  // Positionen: Auswahl, Detailbereich
  const rows = () => $$('#nb-holdings-table tr.row');
  const pane = () => $('#detail-pane');
  const paneOpen = () => Boolean(pane() && pane().classList.contains('is-open'));
  const setPos = (id) => {
    const form = $('#nb-form');
    if (form) {
      let input = form.querySelector('input[name="pos"]');
      if (id && !input) { input = document.createElement('input'); input.type = 'hidden'; input.name = 'pos'; form.append(input); }
      if (input) { if (id) input.value = id; else input.remove(); }
    }
    const view = $('#holdings-view');
    if (view) view.dataset.pos = id || '';
    $('.work')?.classList.toggle('has-pane', Boolean(id));
    for (const row of rows()) row.setAttribute('aria-selected', row.dataset.id === id ? 'true' : 'false');
  };
  const selectRow = (row, { open = false, focus = true } = {}) => {
    if (!row) return;
    for (const other of rows()) other.setAttribute('aria-selected', other === row ? 'true' : 'false');
    if (focus) row.focus({ preventScroll: true });
    row.scrollIntoView({ block: 'nearest' });
    if (open) row.querySelector('[data-pane-link]')?.click();
  };
  const currentRow = () => rows().find((row) => row.getAttribute('aria-selected') === 'true');
  const closePane = () => {
    const element = pane();
    if (!element || !paneOpen()) return false;
    const link = element.querySelector('[data-pane-close]');
    element.classList.remove('is-open');
    element.replaceChildren();
    setPos('');
    if (link) history.replaceState(null, '', link.getAttribute('href'));
    currentRow()?.focus({ preventScroll: true });
    return true;
  };

  // Kontextmenü einer Position
  const menu = $('#context-menu');
  const closeMenu = () => { if (menu && !menu.hidden) { menu.hidden = true; menu.replaceChildren(); return true; } return false; };
  const menuEntry = (label, { href, action, key } = {}) => {
    const element = document.createElement(href ? 'a' : 'button');
    element.setAttribute('role', 'menuitem');
    if (href) element.href = href; else { element.type = 'button'; element.addEventListener('click', () => { closeMenu(); action(); }); }
    element.append(document.createTextNode(label));
    if (key) { const kbd = document.createElement('kbd'); kbd.textContent = key; element.append(kbd); }
    return element;
  };
  const openMenu = (row, x, y) => {
    if (!menu) return;
    selectRow(row, { focus: false });
    const entries = [menuEntry('Details anzeigen', { action: () => selectRow(row, { open: true }), key: 'Enter' }),
      menuEntry('Wertpapier öffnen', { href: row.dataset.instrumentUrl }),
      menuEntry('Buchungen zu diesem Wertpapier', { href: row.dataset.transactionsUrl })];
    if (row.dataset.documentUrl) entries.push(menuEntry('Kaufbeleg öffnen', { href: row.dataset.documentUrl }));
    entries.push(document.createElement('hr'));
    if (row.dataset.isin) {
      entries.push(menuEntry('ISIN kopieren', { action: () => {
        const isin = row.dataset.isin;
        if (navigator.clipboard) navigator.clipboard.writeText(isin).then(() => toast(`ISIN kopiert: ${isin}`), () => toast(`ISIN: ${isin}`));
        else toast(`ISIN: ${isin}`);
      } }));
    }
    const classic = $('.classic-link');
    if (classic) entries.push(menuEntry('Bestand in bisheriger Oberfläche', { href: classic.href }));
    menu.replaceChildren(...entries);
    menu.hidden = false;
    menu.style.left = `${Math.max(8, Math.min(x, innerWidth - menu.offsetWidth - 8))}px`;
    menu.style.top = `${Math.max(8, Math.min(y, innerHeight - menu.offsetHeight - 8))}px`;
    menu.querySelector('[role="menuitem"]')?.focus();
  };

  // Befehlspalette: Positionen der Seite, Depots, Seiten der Navigation, Stichtag
  const palette = $('#palette');
  const paletteInput = $('#palette-input');
  const paletteList = $('#palette-list');
  let paletteItems = [], paletteIndex = 0;
  const parseGermanDate = (text) => {
    const match = text.trim().match(/^(\d{1,2})\.(\d{1,2})\.(\d{2}|\d{4})$/);
    if (!match) return null;
    const year = Number(match[3]) + (match[3].length === 2 ? 2000 : 0), month = Number(match[2]), day = Number(match[1]);
    const value = new Date(year, month - 1, day);
    if (value.getMonth() !== month - 1 || value.getDate() !== day) return null;
    return `${String(day).padStart(2, '0')}.${String(month).padStart(2, '0')}.${year}`;
  };
  const submitForm = (changes) => {
    const form = $('#nb-form');
    if (!form) return;
    for (const [name, value] of Object.entries(changes)) { const field = form.elements[name]; if (field) field.value = value; }
    form.requestSubmit();
  };
  const renderPalette = () => {
    const query = paletteInput.value.trim().toLocaleLowerCase('de');
    const items = [];
    const day = parseGermanDate(paletteInput.value);
    if (day && $('#nb-form')) items.push({ label: `Stichtag ${day}`, kind: 'Datum', run: () => submitForm({ date: day }) });
    for (const row of rows()) {
      if (!row.dataset.search.toLocaleLowerCase('de').includes(query)) continue;
      items.push({ label: row.querySelector('.security-name').textContent, kind: row.dataset.isin || 'Position', run: () => selectRow(row, { open: true }) });
    }
    const depot = $('#nb-depot');
    for (const option of depot ? depot.options : []) {
      if (!option.textContent.toLocaleLowerCase('de').includes(query)) continue;
      items.push({ label: option.textContent, kind: 'Depot', run: () => submitForm({ depot: option.value }) });
    }
    for (const link of $$('.rail a.nav-item')) {
      const label = link.querySelector('.label').textContent;
      if (!label.toLocaleLowerCase('de').includes(query)) continue;
      items.push({ label, kind: link.target === '_blank' ? 'Bisherige Oberfläche (neuer Tab)' : 'Seite',
                   run: () => { if (link.target === '_blank') window.open(link.href, '_blank', 'noopener'); else location.href = link.href; } });
    }
    paletteItems = items.slice(0, 14);
    paletteIndex = Math.min(paletteIndex, Math.max(paletteItems.length - 1, 0));
    paletteList.replaceChildren(...paletteItems.map((item, index) => {
      const entry = document.createElement('li');
      entry.setAttribute('role', 'option');
      entry.setAttribute('aria-selected', index === paletteIndex ? 'true' : 'false');
      entry.dataset.index = index;
      const kind = document.createElement('small');
      kind.textContent = item.kind;
      entry.append(document.createTextNode(item.label), kind);
      return entry;
    }));
    if (!paletteItems.length) { const empty = document.createElement('li'); empty.textContent = 'Keine Treffer'; paletteList.append(empty); }
    paletteList.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: 'nearest' });
  };
  const openPalette = () => {
    if (!palette) return;
    palette.hidden = false; paletteInput.value = ''; paletteIndex = 0; renderPalette(); paletteInput.focus();
  };
  const closePalette = () => { if (palette && !palette.hidden) { palette.hidden = true; return true; } return false; };
  const runPalette = (index) => { const item = paletteItems[index]; closePalette(); if (item) item.run(); };
  if (palette) {
    paletteInput.addEventListener('input', () => { paletteIndex = 0; renderPalette(); });
    paletteInput.addEventListener('keydown', (event) => {
      if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault();
        paletteIndex = Math.max(0, Math.min(paletteItems.length - 1, paletteIndex + (event.key === 'ArrowDown' ? 1 : -1)));
        renderPalette();
      } else if (event.key === 'Enter') { event.preventDefault(); runPalette(paletteIndex); }
    });
    paletteList.addEventListener('click', (event) => { const entry = event.target.closest('li[data-index]'); if (entry) runPalette(Number(entry.dataset.index)); });
    palette.addEventListener('click', (event) => { if (event.target === palette) closePalette(); });
  }

  // Ereignisse
  document.addEventListener('click', (event) => {
    if (menu && !menu.hidden && !menu.contains(event.target)) closeMenu();
    const legend = $('details.legend[open]');
    if (legend && !legend.contains(event.target)) legend.open = false;
    if (event.target.closest('[data-open-palette]')) { openPalette(); return; }
    if (event.target.closest('[data-toggle-density]')) { toggleDensity(); return; }
    const close = event.target.closest('[data-pane-close]');
    if (close && !event.ctrlKey && !event.metaKey) { event.preventDefault(); closePane(); return; }
    const row = event.target.closest('#nb-holdings-table tr.row');
    if (row && !event.target.closest('a, button')) selectRow(row, { open: true, focus: true });
  });
  document.addEventListener('contextmenu', (event) => {
    const row = event.target.closest('#nb-holdings-table tr.row');
    if (!row || event.target.closest('a[href]:not([data-pane-link])')) return;
    event.preventDefault();
    openMenu(row, event.clientX, event.clientY);
  });
  // Auswahl ändern = sofort anzeigen (htmx tauscht nur den Inhaltsbereich).
  document.addEventListener('change', (event) => {
    const form = event.target.closest('form[data-auto-submit]');
    if (!form) return;
    if (event.target.matches('select, input[type=radio]')) form.requestSubmit();
    else if (event.target.matches('input[name=date]') && event.target.checkValidity()) form.requestSubmit();
  });
  document.addEventListener('keydown', (event) => {
    const key = event.key;
    const mod = event.ctrlKey || event.metaKey;
    if (mod && !event.altKey && key.toLowerCase() === 'k') { event.preventDefault(); openPalette(); return; }
    if (mod && !event.altKey && key.toLowerCase() === 'b') { event.preventDefault(); toggleNav(); return; }
    if (key === 'Escape') {
      if (closePalette() || closeMenu()) { event.preventDefault(); return; }
      const legend = $('details.legend[open]');
      if (legend) { legend.open = false; event.preventDefault(); return; }
      if (closePane()) event.preventDefault();
      return;
    }
    if (palette && !palette.hidden) return;
    if (event.altKey || mod || event.shiftKey) return;
    if (event.target.closest('input, select, textarea, [contenteditable]')) return;
    if (menu && !menu.hidden && (key === 'ArrowDown' || key === 'ArrowUp')) {
      event.preventDefault();
      const items = $$('[role="menuitem"]', menu), at = items.indexOf(document.activeElement);
      items[(at + (key === 'ArrowDown' ? 1 : -1) + items.length) % items.length]?.focus();
      return;
    }
    if (key === '/') { event.preventDefault(); openPalette(); return; }
    if (key === 'ArrowDown' || key === 'ArrowUp') {
      const list = rows();
      if (!list.length) return;
      event.preventDefault();
      const at = list.indexOf(currentRow());
      const next = at < 0 ? 0 : Math.max(0, Math.min(list.length - 1, at + (key === 'ArrowDown' ? 1 : -1)));
      if (next !== at) selectRow(list[next], { open: paneOpen() });
      return;
    }
    if (key === 'Enter' && event.target.closest('#nb-holdings-table tr.row')) { event.preventDefault(); selectRow(currentRow(), { open: true }); return; }
    if (key === 'ContextMenu' && currentRow()) {
      event.preventDefault();
      const box = currentRow().getBoundingClientRect();
      openMenu(currentRow(), box.left + 40, box.top + box.height / 2);
      return;
    }
    const selector = { ArrowLeft: '[data-key-previous]', ArrowRight: '[data-key-next]' }[key];
    const button = selector && $(selector);
    if (button) { event.preventDefault(); button.click(); }
  });

  // Ladeanzeige in der Statusleiste
  const loadText = $('#load-text');
  document.addEventListener('htmx:beforeRequest', () => { document.body.classList.add('is-loading'); if (loadText) loadText.textContent = 'lädt …'; });
  document.addEventListener('htmx:afterRequest', () => { document.body.classList.remove('is-loading'); if (loadText) loadText.textContent = 'aktuell'; });
  document.addEventListener('htmx:responseError', () => toast('Anfrage fehlgeschlagen; bitte erneut versuchen.'));
  document.addEventListener('htmx:afterSwap', () => {
    enhanceLogos(document);
    enhanceTables(document);
    const element = pane();
    setPos(element ? element.dataset.pos || '' : '');
    if (element && element.classList.contains('is-open') && !currentRow()) element.focus({ preventScroll: true });
  });

  // Fenster „Daten nachtragen“ (10. Dezember 2026): der Server liefert das Formular, hier nur öffnen und Fokus setzen.
  document.addEventListener('htmx:afterSwap', (event) => {
    if (!event.detail || !event.detail.target || event.detail.target.id !== 'nachtragen-body') return;
    const dialog = $('#nachtragen-dialog');
    if (dialog && !dialog.open) dialog.showModal();
    const first = $('input[name="amount"]', dialog);
    if (first) first.focus();
  });

  // Vergleich im Diagramm Performance (24. Dezember 2026): Auswahl erst beim Öffnen laden, danach nur Zeilen filtern.
  const compareAdd = $('#db-compare-add');
  if (compareAdd) {
    const menu = $('#db-compare-menu', compareAdd);
    const load = async () => {
      if (!compareAdd.open) return;
      if (!$('.db-compare-search', menu)) {
        try {
          const response = await fetch(menu.dataset.load, { credentials: 'same-origin' });
          if (!response.ok) throw new Error(String(response.status));
          menu.innerHTML = await response.text();
        } catch (_) { menu.textContent = 'Auswahl konnte nicht geladen werden.'; return; }
      }
      const search = $('.db-compare-search', menu);
      if (search) search.focus({ preventScroll: true });
    };
    compareAdd.addEventListener('toggle', load);
    load();
    menu.addEventListener('input', (event) => {
      if (!event.target.matches('.db-compare-search')) return;
      const words = event.target.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
      let hits = 0;
      $$('.db-compare-group', menu).forEach((group, index) => {
        const rows = $$('li[data-search]', group);
        let shown = 0;
        rows.forEach((row) => { row.hidden = !words.every((word) => row.dataset.search.includes(word)); if (!row.hidden) shown += 1; });
        group.hidden = words.length > 0 && shown === 0;
        group.open = words.length > 0 ? shown > 0 : index === 0;
        hits += shown;
      });
      $('[data-no-hit]', menu).hidden = words.length === 0 || hits > 0;
    });
    document.addEventListener('keydown', (event) => { if (event.key === 'Escape' && compareAdd.open) { compareAdd.open = false; $('summary', compareAdd).focus(); } });
    document.addEventListener('click', (event) => { if (compareAdd.open && !compareAdd.contains(event.target)) compareAdd.open = false; });
  }

  enhanceLogos(document);
  enhanceTables(document);
  const initial = currentRow();
  if (initial) initial.scrollIntoView({ block: 'nearest' });

  // Rebalancing (V10-387): Summe der Ziele beim Eingeben; Ist-Gewichte als Ausgangspunkt. Gerechnet in Hundertstelprozent.
  const driftForm = document.getElementById('an-drift-form');
  if (driftForm) {
    const targets = [...driftForm.querySelectorAll('input[data-ist]')];
    const sum = driftForm.querySelector('#an-drift-sum');
    const fill = driftForm.querySelector('#an-drift-fill');
    const hundredths = (text) => {
      const value = text.trim();
      return /^\d{1,3}([.,]\d+)?$/.test(value) ? Math.round(Number(value.replace(',', '.')) * 100) : NaN;
    };
    const showSum = () => {
      const filled = targets.filter((input) => input.value.trim());
      const total = filled.reduce((all, input) => all + hundredths(input.value), 0);
      sum.hidden = filled.length === 0;
      sum.classList.toggle('chip-warn', total !== 10000);
      if (Number.isNaN(total)) { sum.textContent = 'Ungültige Zahl'; return; }
      const text = (value) => (value / 100).toLocaleString('de-DE', { maximumFractionDigits: 2 });
      sum.textContent = `Summe ${text(total)} %${total === 10000 ? '' : total < 10000 ? `, es fehlen ${text(10000 - total)}` : `, ${text(total - 10000)} zu viel`}`;
    };
    fill.hidden = targets.length === 0;
    fill.addEventListener('click', () => {
      const values = targets.map((input) => hundredths(input.dataset.ist) || 0);
      values[values.indexOf(Math.max(...values))] += 10000 - values.reduce((all, value) => all + value, 0); // Rundungsrest
      targets.forEach((input, index) => { input.value = (values[index] / 100).toFixed(2).replace('.', ','); });
      showSum();
    });
    driftForm.addEventListener('input', showSum);
    showSum();
  }

  // Tranchen (V10-387): Positionen nach Kurswert, Gewinn oder Steuer; ohne Wert ans Ende.
  const lotSort = document.getElementById('an-lot-sort');
  if (lotSort) {
    lotSort.addEventListener('change', () => {
      const list = document.getElementById('an-lots');
      const value = (row) => (row.dataset[lotSort.value] === '' ? -Infinity : Number(row.dataset[lotSort.value]));
      [...list.children].sort((left, right) => value(right) - value(left) || 0).forEach((row) => list.append(row));
    });
  }

  // Zielschema (V10-405): Gruppen und Abschnitte auf- und zuklappen; der Zustand bleibt je Gerät erhalten.
  const scheme = document.getElementById('an-scheme');
  if (scheme) {
    const read = () => { try { return JSON.parse(localStorage.getItem('v10-scheme')) || {}; } catch { return {}; } };
    const state = read();
    const closed = new Set(Array.isArray(state.closed) ? state.closed : []);
    const folds = state.folds && typeof state.folds === 'object' ? state.folds : {};
    const rows = [...scheme.querySelectorAll('tr[data-key]')];
    const parents = Object.fromEntries(rows.map((row) => [row.dataset.key, row.dataset.parent]));
    const toggles = rows.filter((row) => row.querySelector('.scheme-toggle'));
    const all = document.getElementById('an-scheme-all');
    const save = () => store(localStorage, 'v10-scheme', JSON.stringify({ closed: [...closed], folds }));
    const show = () => {
      rows.forEach((row) => {
        let parent = row.dataset.parent;
        while (parent && !closed.has(parent)) parent = parents[parent];
        row.hidden = Boolean(parent);
      });
      toggles.forEach((row) => row.querySelector('.scheme-toggle').setAttribute('aria-expanded', String(!closed.has(row.dataset.key))));
      all.textContent = closed.size ? 'Alle aufklappen' : 'Alle zuklappen';
    };
    toggles.forEach((row) => {
      const button = row.querySelector('.scheme-toggle');
      button.hidden = false;
      button.addEventListener('click', () => {
        if (!closed.delete(row.dataset.key)) closed.add(row.dataset.key);
        show(); save();
      });
    });
    all.hidden = false;
    all.addEventListener('click', () => {
      if (closed.size) closed.clear(); else toggles.forEach((row) => closed.add(row.dataset.key));
      show(); save();
    });
    show();
    const openTarget = () => {
      const target = location.hash && document.getElementById(location.hash.slice(1));
      if (target && target.matches('.scheme-fold')) { target.open = true; target.scrollIntoView(); }
    };
    document.querySelectorAll('.scheme-fold').forEach((fold) => {
      if (typeof folds[fold.dataset.merken] === 'boolean') fold.open = folds[fold.dataset.merken];
      fold.querySelector('summary').addEventListener('click', () => { folds[fold.dataset.merken] = !fold.open; save(); });
    });
    openTarget();
    window.addEventListener('hashchange', openTarget);
  }

  // Ringe im Dashboard (V10-377) und in der Analyse (V10-439): über einem Anteil steht dieser mit Betrag (V10-379) in der Mitte,
  // sonst der Gesamtwert. Am Dokument angemeldet, damit es auch für nachgeladene Ringe gilt.
  const showPart = (ring, part) => {
    const total = ring.querySelector('.donut-total');
    const name = ring.querySelector('.donut-name');
    const amount = ring.querySelector('.donut-amount');
    if (!total || !name || !amount) return;
    if (ring.dataset.gesamt === undefined) { ring.dataset.gesamt = total.textContent; ring.dataset.hoehe = total.getAttribute('y'); }
    total.textContent = part ? part.dataset.anteil : ring.dataset.gesamt;
    total.setAttribute('y', part ? '122' : ring.dataset.hoehe);
    amount.textContent = part ? part.dataset.betrag : '';
    const caption = ring.querySelector('.donut-caption');
    if (caption) caption.style.visibility = part ? 'hidden' : '';
    let text = part ? part.dataset.name : '';
    name.textContent = text;
    while (text.length > 3 && name.getComputedTextLength() > 100) {
      text = text.slice(0, -1).trimEnd();
      name.textContent = `${text}…`;
    }
  };
  const ringOf = (node) => (node instanceof Element ? node.closest('svg.donut') : null);
  document.addEventListener('pointerover', (event) => {
    const ring = ringOf(event.target);
    if (ring) showPart(ring, event.target.closest('path[data-anteil]'));
  });
  document.addEventListener('pointerout', (event) => {
    const ring = ringOf(event.target);
    if (ring && ringOf(event.relatedTarget) !== ring) showPart(ring, null);
  });
})();
