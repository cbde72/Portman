/* V10-374: Seite bleibt beim Auswählen und Anklicken stehen.
   Links und Formulare, die dieselbe Seite neu laden, merken sich die Position; nach dem Laden wird sie vor dem ersten Zeichnen
   wiederhergestellt. Bezug ist der angeklickte Bereich, damit neue Hinweise darüber nichts verschieben.
   Ausnahme je Link oder Formular: data-scroll-top. */
(function () {
  'use strict';
  const KEY = 'v10-position', MAX_AGE = 60000;
  const areas = () => [...document.querySelectorAll('[id]')].filter((item) => item.scrollTop > 0 || item.scrollLeft > 0).slice(0, 20);

  let remembered = 0;
  function remember(element, path, reload) {
    if (!reload) remembered = Date.now();
    let anchor = element && element.closest('[id]');
    if (anchor && (anchor.id === 'app-main' || /-view$/.test(anchor.id))) anchor = null;
    try {
      sessionStorage.setItem(KEY, JSON.stringify({
        path, reload: Boolean(reload), time: Date.now(), y: window.scrollY, x: window.scrollX,
        anchor: anchor ? [anchor.id, anchor.getBoundingClientRect().top] : null,
        areas: areas().map((item) => [item.id, item.scrollTop, item.scrollLeft]),
        open: [...document.querySelectorAll('details[id][open]:not(.db-period-options):not(.db-performance-options)')].map((item) => item.id),
      }));
    } catch (_) {}
  }

  document.addEventListener('click', (event) => {
    const link = event.target.closest && event.target.closest('a[href]');
    if (!link || event.defaultPrevented || event.button || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    if ((link.target && link.target !== '_self') || link.hasAttribute('download') || link.closest('[data-scroll-top], .rail, .app-sidebar')) return;
    const url = new URL(link.href, location.href);
    if (url.origin !== location.origin || url.pathname !== location.pathname) return;
    if (url.hash && url.search === location.search) return;  // Sprungmarke auf derselben Seite: gewollt
    remember(link, url.pathname);
  });
  document.addEventListener('submit', (event) => {
    const form = event.target;
    if (event.defaultPrevented || form.closest('[data-scroll-top]')) return;
    const post = (form.getAttribute('method') || 'get').toLowerCase() === 'post';
    const path = new URL(form.getAttribute('action') || location.href, location.href).pathname;
    // Speichern führt meist auf dieselbe Seite zurück; landet es woanders, passt der Pfad nicht und nichts geschieht.
    if (post || path === location.pathname) remember(event.submitter || form, location.pathname);
  });

  // Seiten, die sich während einer Berechnung selbst neu laden, verlieren sonst die Position innerer Bereiche.
  window.addEventListener('pagehide', () => { if (Date.now() - remembered > 10000) remember(null, location.pathname, true); });

  let saved = null;
  try {
    saved = JSON.parse(sessionStorage.getItem(KEY));
    sessionStorage.removeItem(KEY);
  } catch (_) {}
  if (!saved || saved.path !== location.pathname || Date.now() - saved.time > MAX_AGE) return;
  const navigation = performance.getEntriesByType('navigation')[0];
  if (saved.reload && !(navigation && navigation.type === 'reload')) return;

  const root = document.documentElement;
  if (location.hash) history.replaceState(history.state, '', location.pathname + location.search);  // sonst springt der Browser zur Marke
  root.style.visibility = 'hidden';  // der Browser zeigt so lange die bisherige Seite
  const show = () => { root.style.visibility = ''; };
  const fallback = setTimeout(show, 1500);
  let moved = false;
  function restore() {
    if (moved) return;
    (saved.open || []).forEach((id) => { const item = document.getElementById(id); if (item && item.tagName === 'DETAILS') item.open = true; });
    (saved.areas || []).forEach(([id, top, left]) => { const item = document.getElementById(id); if (item) { item.scrollTop = top; item.scrollLeft = left; } });
    window.scrollTo({ left: saved.x, top: saved.y, behavior: 'instant' });
    const anchor = saved.anchor && document.getElementById(saved.anchor[0]);
    if (!anchor) return;
    let box = anchor.parentElement;
    while (box && !(box.scrollHeight > box.clientHeight && /auto|scroll/.test(getComputedStyle(box).overflowY))) box = box.parentElement;
    (box || document.scrollingElement).scrollTop += anchor.getBoundingClientRect().top - saved.anchor[1];
  }
  ['wheel', 'touchstart', 'keydown', 'pointerdown'].forEach((name) => window.addEventListener(name, () => { moved = true; }, { passive: true, once: true }));
  document.addEventListener('DOMContentLoaded', () => { restore(); clearTimeout(fallback); show(); });
  window.addEventListener('load', restore);
  // Nachgeladene Teile können die Höhe ändern: nur kurz und nur ohne eigene Bewegung nachführen.
  const until = Date.now() + 5000;
  document.addEventListener('htmx:afterSettle', () => { if (Date.now() < until) restore(); });
})();
