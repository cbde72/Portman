// Seite „Import“ (V10-389): Dateien nacheinander senden und Sammelentscheidungen je Import. Ohne Skript bleiben es normale
// Formulare. Ob gebucht wird, entscheidet allein der Server; Texte werden nur als Text eingesetzt.
(() => {
  'use strict';
  const view = document.getElementById('import-view');
  if (!view) return;
  const $ = (id) => document.getElementById(id);
  let busy = false;
  window.addEventListener('beforeunload', (event) => { if (busy) event.preventDefault(); });

  const send = async (url, fields) => {
    const body = fields instanceof FormData ? fields : new URLSearchParams(fields);
    body.append('_csrf_token', view.dataset.csrf);
    try {
      const response = await fetch(url, { method: 'POST', body, credentials: 'same-origin', headers: { Accept: 'application/json' } });
      const type = response.headers.get('Content-Type') || '';
      if (type.includes('application/json')) return await response.json();
      return { status: 'fehler', text: response.status === 413 ? 'Die Datei ist größer als 50 MiB.' : `Der Server hat die Anfrage abgelehnt (${response.status}). Bitte die Seite neu laden.` };
    } catch (_) {
      return { status: 'fehler', text: 'Verbindung zum Server fehlgeschlagen.' };
    }
  };

  // --- Importieren ---
  const drop = $('import-drop');
  if (drop) {
    const files = $('import-files'), folder = $('import-folder'), password = $('import-password');
    const result = $('import-result'), bar = $('import-progress'), text = $('import-progress-text');
    const supported = (file) => /\.(pdf|csv)$/i.test(file.name);

    const line = (outcome, path) => {
      const item = document.createElement('li');
      const name = document.createElement('strong');
      name.textContent = path;
      item.append(name, ` ${outcome.text}`);
      if (outcome.url) {
        const link = document.createElement('a');
        link.href = outcome.url;
        link.textContent = 'ansehen';
        item.append(' ', link);
      }
      return item;
    };

    const run = async (selected) => {
      if (busy) return;
      const queue = selected.filter((entry) => supported(entry.file));
      const skipped = selected.length - queue.length;
      const rest = skipped ? ` ${skipped} andere ${skipped === 1 ? 'Datei' : 'Dateien'} übersprungen.` : '';
      result.hidden = false;
      if (!queue.length) { text.textContent = `Keine PDF- oder CSV-Datei gefunden.${rest}`; bar.hidden = true; return; }
      busy = true;
      drop.classList.add('is-busy');
      const outcomes = [];
      const show = () => {
        for (const box of result.querySelectorAll('[data-outcome]')) {
          const count = outcomes.filter((entry) => entry.outcome.status === box.dataset.outcome).length;
          box.querySelector('dd').textContent = count;
          box.classList.toggle('has-items', count > 0);
        }
        const problems = outcomes.filter((entry) => ['klaeren', 'fehler'].includes(entry.outcome.status));
        $('import-problems').replaceChildren(...problems.map((entry) => line(entry.outcome, entry.path)));
        const done = outcomes.filter((entry) => !problems.includes(entry));
        $('import-done').replaceChildren(...done.map((entry) => line(entry.outcome, entry.path)));
        $('import-all').hidden = !done.length;
      };
      bar.hidden = false;
      bar.max = queue.length;
      bar.value = 0;
      $('import-clarify-link').hidden = true;
      show();
      for (const [index, entry] of queue.entries()) {
        text.textContent = `${index + 1} von ${queue.length}: ${entry.path}`;
        const data = new FormData();
        data.append('datei', entry.file, entry.file.name);
        data.append('relative_path', entry.path);
        if (password.value) data.append('pdf_password', password.value);
        outcomes.push({ path: entry.path, outcome: await send(view.dataset.fileUrl, data) });
        bar.value = index + 1;
        show();
      }
      // Ein später gelesener Beleg kann einen früheren klären (z. B. Kontoauszug vor Abrechnung).
      const booked = () => outcomes.some((entry) => entry.outcome.status === 'gebucht');
      if (booked()) {
        for (const entry of outcomes.filter((value) => value.outcome.status === 'klaeren' && value.outcome.open)) {
          text.textContent = `Prüfe noch einmal: ${entry.path}`;
          const again = await send(view.dataset.checkUrl, { import_id: entry.outcome.import_id });
          if (again.status !== 'fehler') { entry.outcome = again; show(); }
        }
      }
      busy = false;
      drop.classList.remove('is-busy');
      password.value = '';
      // Erst nach allen Dateien: Ein später gelesener Auszug kann eine Saldenlücke schließen.
      const gaps = $('statement-gaps');
      try {
        const response = await fetch(gaps.dataset.url, { credentials: 'same-origin' });
        if (response.ok) gaps.innerHTML = await response.text();
      } catch (_) { /* Die Hinweise zeigen die Lücke weiterhin */ }
      const waiting = outcomes.filter((entry) => entry.outcome.status === 'klaeren').length;
      text.textContent = `Fertig: ${queue.length} ${queue.length === 1 ? 'Datei' : 'Dateien'} verarbeitet.${rest}`;
      $('import-clarify-link').hidden = !waiting;
      if (waiting) { const badge = $('import-waiting'); badge.textContent = Math.max(Number(badge.textContent), waiting); badge.classList.add('chip-warn'); }
    };

    const chosen = (input) => {
      const list = [...input.files].map((file) => ({ file, path: file.webkitRelativePath || file.name }));
      input.value = '';
      if (list.length) run(list);
    };
    files.addEventListener('change', () => chosen(files));
    folder.addEventListener('change', () => chosen(folder));
    $('import-form').addEventListener('submit', (event) => event.preventDefault());

    const read = async (transfer) => {
      const entries = [...transfer.items].map((item) => item.webkitGetAsEntry && item.webkitGetAsEntry()).filter(Boolean);
      if (!entries.length) return [...transfer.files].map((file) => ({ file, path: file.name }));
      const found = [];
      const walk = async (entry) => {
        if (entry.isFile) {
          found.push({ file: await new Promise((resolve, reject) => entry.file(resolve, reject)), path: entry.fullPath.replace(/^\/+/, '') });
          return;
        }
        const reader = entry.createReader();
        for (;;) {
          const batch = await new Promise((resolve, reject) => reader.readEntries(resolve, reject));
          if (!batch.length) return;
          for (const child of batch) await walk(child);
        }
      };
      for (const entry of entries) await walk(entry);
      return found;
    };
    for (const type of ['dragenter', 'dragover']) document.addEventListener(type, (event) => { event.preventDefault(); drop.classList.add('is-over'); });
    document.addEventListener('dragleave', (event) => { if (!event.relatedTarget) drop.classList.remove('is-over'); });
    document.addEventListener('drop', async (event) => {
      event.preventDefault();
      drop.classList.remove('is-over');
      if (busy) return;
      try {
        const list = await read(event.dataTransfer);
        if (list.length) run(list);
      } catch (_) {
        result.hidden = false;
        text.textContent = 'Die Dateien konnten nicht gelesen werden. Bitte über „Dateien wählen“ öffnen.';
      }
    });
  }

  // --- Zu klären: je Import eine Anfrage, damit der Fortschritt sichtbar bleibt ---
  const progress = $('clarify-progress');
  const finished = (message) => {
    busy = false;
    try { sessionStorage.setItem('v10-import-meldung', message); } catch (_) { /* Meldung entfällt */ }
    window.location.assign(view.dataset.clarifyUrl);
  };
  const lock = () => {
    busy = true;
    progress.hidden = false;
    for (const button of view.querySelectorAll('button')) button.disabled = true;
  };
  const steps = async (url, requests) => {
    const totals = { decided: 0, booked: 0, changed: 0, errors: new Set() };
    for (const [index, fields] of requests.entries()) {
      progress.textContent = `Wird verarbeitet: ${index + 1} von ${requests.length} …`;
      const value = await send(url, fields);
      totals.decided += value.decided || 0;
      totals.booked += value.booked ?? (value.status === 'gebucht' ? 1 : 0);
      totals.changed += value.changed || 0;
      for (const error of value.errors || (value.status === 'fehler' ? [value.text] : [])) totals.errors.add(error);
    }
    return totals;
  };
  const summary = (totals, first) => [first, `${totals.booked} ${totals.booked === 1 ? 'Import' : 'Importe'} abgeschlossen.`,
    totals.changed ? `${totals.changed} geändert, bitte neu ansehen.` : '', ...[...totals.errors].map((value) => `${value.replace(/\.$/, '')}.`)].filter(Boolean).join(' ');

  if (progress) {
    try {
      const message = sessionStorage.getItem('v10-import-meldung');
      if (message) { progress.textContent = message; progress.hidden = false; sessionStorage.removeItem('v10-import-meldung'); }
    } catch (_) { /* ohne Speicher keine Meldung */ }
  }
  view.addEventListener('change', (event) => {
    if (!event.target.matches('[data-select-all]')) return;
    for (const box of event.target.closest('form').querySelectorAll('[name="vorgang"]')) box.checked = event.target.checked;
  });
  view.addEventListener('submit', async (event) => {
    const form = event.target;
    if (form.matches('[data-clarify]')) {
      event.preventDefault();
      const button = event.submitter;
      if (busy || !button) return;
      const single = button.name === 'einzeln';
      const values = single ? [button.value] : [...form.querySelectorAll('[name="vorgang"]:checked')].map((box) => box.value);
      if (!values.length) { progress.hidden = false; progress.textContent = 'Nichts ausgewählt.'; return; }
      if (button.value === 'ignorieren' && values.length > 1 && !window.confirm(`${values.length} Vorgänge nicht buchen?`)) return;
      const groups = new Map();
      for (const value of values) {
        const id = value.split('|', 1)[0];
        if (!groups.has(id)) groups.set(id, []);
        groups.get(id).push(value);
      }
      lock();
      const requests = [...groups.values()].map((list) => single ? [['einzeln', list[0]]] : [['aktion', button.value], ...list.map((value) => ['vorgang', value])]);
      const totals = await steps(form.action, requests);
      finished(summary(totals, `${totals.decided} ${totals.decided === 1 ? 'Vorgang' : 'Vorgänge'} entschieden.`));
    } else if (form.matches('[data-recheck]')) {
      event.preventDefault();
      if (busy) return;
      const ids = [...form.querySelectorAll('[name="import_id"]')].map((field) => field.value);
      lock();
      finished(summary(await steps(form.action, ids.map((id) => [['import_id', id]])), `${ids.length} geprüft.`));
    }
  });
})();
