/* Fuyao Gateway admin console - vanilla JS, no build step. */
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));

function csrfToken() {
  return document.querySelector('meta[name="csrf-token"]')?.content
    || getCookie('fuyao_csrf') || '';
}
function getCookie(n) {
  const m = document.cookie.match(new RegExp('(^|; )' + n + '=([^;]*)'));
  return m ? decodeURIComponent(m[2]) : '';
}

async function api(path, { method = 'GET', body } = {}) {
  const opts = {
    method,
    headers: { 'Accept': 'application/json' },
    credentials: 'same-origin',
  };
  if (method !== 'GET') {
    opts.headers['Content-Type'] = 'application/json';
    opts.headers['X-CSRF-Token'] = csrfToken();
    if (body !== undefined) opts.body = JSON.stringify(body);
  }
  const res = await fetch('/admin' + path, opts);
  let data = null;
  try { data = await res.json(); } catch { /* redirects/empty */ }
  if (res.status === 401 || res.redirected) { window.location = '/admin/login'; throw new Error('unauth'); }
  return { status: res.status, body: data };
}

function toast(msg, kind = '', detail = '') {
  const el = $('#toast');
  el.className = 'toast ' + kind;
  el.innerHTML = msg + (detail ? `<code>${escapeHtml(detail)}</code>` : '');
  el.hidden = false;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => { el.hidden = true; }, 5000);
}
function escapeHtml(s) {
  return String(s ?? '').replace(/[&<>"']/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
function statusBadge(state) {
  const map = { UP: 'up', DEGRADED: 'degraded', DOWN: 'down', UNKNOWN: 'unknown' };
  const cls = map[state] || 'unknown';
  return `<span class="badge ${cls}"><span class="dot"></span>${escapeHtml(state)}</span>`;
}
function copyText(text, el) {
  navigator.clipboard.writeText(text).then(() => {
    if (el) { const old = el.textContent; el.textContent = '已复制'; setTimeout(() => el.textContent = old, 1200); }
  });
}
function fmtTime(s) { return s ? s.replace('T', ' ').replace(/\.\d+.*$/, '') : '—'; }
function confirm2(msg) { return window.confirm(msg); }

/* Mark active nav */
document.addEventListener('DOMContentLoaded', () => {
  const page = document.body.dataset.page;
  $$('.mainnav a').forEach(a => { if (a.dataset.nav === page) a.classList.add('active'); });
});
