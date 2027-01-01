/* SSH 终端 —— 多会话终端界面（GPL-3.0-or-later）
 * 外观与交互沿用上游 HyperGlass 设计系统。
 */
(function () {
'use strict';
  // 与上游 devicemanager.js 的 $y() 一致：遍历所有可能的 realm 注册适配器，
  // 覆盖 PC 微应用沙箱下 globalThis / window / rawWindow / proxyWindow 不一致的情况。
  const mountAdapter = {
    mount(root, context) {
      const ctx = context || {};
      if (typeof window.__XMHUB_ACTIVE_STOP__ === 'function') {
        try { window.__XMHUB_ACTIVE_STOP__(); } catch (_) {}
        window.__XMHUB_ACTIVE_STOP__ = null;
      }
      const stop = runPlugin(root, ctx);
      window.__XMHUB_ACTIVE_STOP__ = stop;
      return stop;
    }
  };
  const realms = [];
  if (typeof globalThis !== 'undefined') realms.push(globalThis);
  if (typeof window !== 'undefined') {
    realms.push(window);
    try {
      if (window.rawWindow) realms.push(window.rawWindow);
      if (window.proxyWindow) realms.push(window.proxyWindow);
    } catch (_) {}
  }
  try {
    if (globalThis.rawWindow) realms.push(globalThis.rawWindow);
    if (globalThis.proxyWindow) realms.push(globalThis.proxyWindow);
  } catch (_) {}
  const seenRealms = new Set();
  for (const realm of realms) {
    if (!realm || seenRealms.has(realm)) continue;
    seenRealms.add(realm);
    try {
      realm.XiaomiNasPluginUI = realm.XiaomiNasPluginUI || {};
      realm.XiaomiNasPluginUI['sshterm'] = mountAdapter;
    } catch (_) {}
  }
  if (!document.querySelector('#marketView') && !document.querySelector('#managedPluginView') &&
      document.querySelector('meta[name="xmhub-ui-engine"]') &&
      document.querySelector('[data-workbench-root]')) {
    window.__XMHUB_ACTIVE_STOP__ = runPlugin(document, {});
  }

function runPlugin(mountRoot, ctx) {
const doc = mountRoot || document;
const win = doc.defaultView || window;
if (ctx && ctx.basePath) window.__XMHUB_BASE_PATH__ = ctx.basePath;
const byId = id => (typeof doc.getElementById === 'function' ? doc.getElementById(id) : doc.querySelector('#' + id));
const API_BASE = (() => {
  const raw = (ctx && ctx.basePath) || window.__MICRO_APP_PUBLIC_PATH__;
  if (raw) {
    const clean = String(raw).split(/[?#]/)[0].replace(/\/+$/, '') + '/';
    try { return new URL(clean, document.baseURI || window.location.href).href; }
    catch (_) { return clean; }
  }
  return document.baseURI;
})();

let toastTimer = null;
let __alive = true;
const __timers = new Set();
const timer = (fn, ms) => {
  if (!__alive) return 0;
  const h = window.setTimeout(() => { __timers.delete(h); if (__alive) fn(); }, ms);
  __timers.add(h);
  return h;
};
const clearTimer = id => { if (id) { window.clearTimeout(id); __timers.delete(id); } };

// ---------------------------------------------------------------------
// 外壳（顶栏返回、通知中心、视口适配）—— 与其它插件保持一致
// ---------------------------------------------------------------------
function detectChannel() {
  const path = (window.location && window.location.pathname) || '';
  const proto = ((window.location && window.location.protocol) || '').toLowerCase();
  const base = (document.querySelector('meta[name="plugin-base-path"]') || {}).content || (window.__XMHUB_BASE_PATH__ || '');
  if (window.__MICRO_APP_ENVIRONMENT__ || window.__MICRO_APP_PUBLIC_PATH__ ||
      proto === 'file:' || /^\/[A-Za-z]:\/plugin\//.test(path) || /^\/[A-Za-z]:\/plugin\//.test(base)) {
    return 'desktop_micro_app';
  }
  if (/(\/plugin\/[^/]+\/pluginhub)(?:\/|$)/.test(path) ||
      /^\/plugin\/u?\d+\/xmhub[a-z0-9]+(?:\/|$)/.test(path) || base.startsWith('/plugin/')) {
    return 'mobile_app_webview';
  }
  return 'lan_browser';
}
function parentOf(node) {
  return node.assignedSlot || node.parentElement || (node.getRootNode && node.getRootNode().host) || null;
}
function installViewport(shell, mode) {
  const apply = () => {
    if (mode !== 'desktop_micro_app') {
      shell.style.removeProperty('--hg-desktop-viewport-height');
      return;
    }
    const ancestors = [];
    for (let n = parentOf(shell); n; n = parentOf(n)) ancestors.push(n);
    const vv = window.visualViewport;
    const rect = shell.getBoundingClientRect();
    const top = (vv && vv.offsetTop) || 0;
    let bottom = top + ((vv && vv.height) || window.innerHeight);
    for (const node of ancestors) {
      const cs = window.getComputedStyle(node);
      if (cs.overflowY === 'visible' || !node.offsetHeight) continue;
      const r = node.getBoundingClientRect();
      const scale = r.height / node.offsetHeight;
      bottom = Math.min(bottom, r.top + (node.clientTop + node.clientHeight) * scale);
    }
    const scale = shell.offsetHeight ? rect.height / shell.offsetHeight : 1;
    const height = Math.max(0, Math.floor((bottom - Math.max(top, rect.top)) / (scale || 1)));
    shell.style.setProperty('--hg-desktop-viewport-height', height + 'px');
  };
  let frame = 0;
  const schedule = () => { if (frame) return; frame = window.requestAnimationFrame(() => { frame = 0; apply(); }); };
  window.addEventListener('resize', schedule);
  if (window.visualViewport) window.visualViewport.addEventListener('resize', schedule);
  schedule();
}
function initShellChrome() {
  const brandLogo = doc.querySelector('.hg-brand-logo');
  if (brandLogo && ctx && ctx.basePath) {
    try { brandLogo.src = new URL('icon.png', API_BASE).href; }
    catch (_) { brandLogo.src = String(ctx.basePath).replace(/[?#].*$/, '').replace(/\/+$/, '') + '/icon.png'; }
  }
  const marketMeta = document.querySelector('meta[name="plugin-market-path"]');
  const marketPath = (ctx && ctx.marketPath) || (marketMeta && marketMeta.content || '').trim();
  const isDesktop = typeof detectChannel === 'function' && detectChannel() === 'desktop_micro_app';
  const showReturn = isDesktop
    ? (typeof ctx.onReturn === 'function')
    : /^\/(?:plugin\/u?\d+\/pluginhub\/)?$/.test(marketPath);
  const goMarket = () => {
    if (ctx && typeof ctx.onReturn === 'function') {
      try { ctx.onReturn(); return; } catch (_) {}
    }
    if (window.parent && window.parent !== window) {
      try {
        window.parent.postMessage({ type: 'xiaomi-nas-return-to-market' }, location.origin);
        return;
      } catch (_) {}
    }
    if (marketPath) location.assign(marketPath);
  };
  const returnBtn = byId('returnToMarket');
  if (returnBtn) {
    returnBtn.hidden = !showReturn;
    if (showReturn) returnBtn.addEventListener('click', goMarket);
  }

  const bell = byId('notifBell');
  const pop = byId('notifPopover');
  const list = byId('notifList');
  const count = byId('notifCount');
  const badge = byId('notifBadge');
  if (!bell || !pop || !list) return;
  const notifHead = pop.querySelector('.hg-notif-popover-head');
  let clearFinishedBtn = byId('notifClearFinished');
  if (!clearFinishedBtn && notifHead) {
    clearFinishedBtn = (pop.ownerDocument || document).createElement('button');
    clearFinishedBtn.id = 'notifClearFinished';
    clearFinishedBtn.type = 'button';
    clearFinishedBtn.className = 'hg-btn hg-btn-glass hg-btn-sm hg-notification-clear-all-btn';
    clearFinishedBtn.setAttribute('data-testid', 'hg-notification-clear-all-btn');
    clearFinishedBtn.textContent = '清空已结束';
    clearFinishedBtn.hidden = true;
    notifHead.appendChild(clearFinishedBtn);
  }
  const setOpen = open => {
    pop.hidden = !open;
    bell.setAttribute('aria-expanded', open ? 'true' : 'false');
  };
  const NOTIF_STATUS = {
    queued: { label: '排队中', pill: 'hg-pill-system', active: true, icon: '↻' },
    running: { label: '进行中', pill: 'hg-pill-system', active: true, icon: '↻' },
    succeeded: { label: '已完成', pill: 'hg-pill-ok', active: false, icon: '✓' },
    failed: { label: '已失败', pill: 'hg-pill-danger', active: false, icon: '!' },
    interrupted: { label: '重启中断', pill: 'hg-pill-warn', active: false, icon: '!' }
  };
  let notifBusy = false;
  let lastNotifs = [];
  const renderNotifs = items => {
    const arr = Array.isArray(items) ? items : [];
    const activeCount = arr.filter(n => NOTIF_STATUS[n.status] && NOTIF_STATUS[n.status].active).length;
    const finishedCount = arr.filter(n => !(NOTIF_STATUS[n.status] && NOTIF_STATUS[n.status].active)).length;
    const hasError = arr.some(n => n.status === 'failed' || n.status === 'interrupted');
    if (count) count.textContent = activeCount > 0 ? activeCount + ' 项进行中' : (arr.length ? arr.length + ' 条' : '');
    if (badge) {
      badge.textContent = arr.length > 99 ? '99+' : String(arr.length);
      badge.hidden = !arr.length;
      badge.className = 'hg-notif-badge ' + (hasError ? 'is-danger' : 'is-primary');
    }
    if (clearFinishedBtn) {
      clearFinishedBtn.hidden = finishedCount === 0;
      clearFinishedBtn.disabled = notifBusy;
    }
    bell.classList.toggle('is-active', activeCount > 0);
    bell.setAttribute('aria-label', arr.length ? '通知中心（' + arr.length + ' 条通知）' : '通知中心');
    if (!arr.length) {
      list.innerHTML = '<div class="hg-notif-empty" data-testid="hg-notification-empty">暂无通知</div>';
      return;
    }
    list.innerHTML = arr.slice(0, 30).map(n => {
      const st = NOTIF_STATUS[n.status] || { label: n.status || '', pill: 'hg-pill-neutral', active: false, icon: '•' };
      const title = esc(n.title || '通知');
      const owner = esc(n.ownerLabel || '');
      const detail = esc(n.detail || n.error || n.stage || '');
      const finished = !st.active;
      const clearBtn = finished && n.id
        ? '<div class="hg-notif-item-actions"><button type="button" class="hg-btn hg-btn-glass hg-btn-sm" data-notif-dismiss="' + esc(n.id) + '" data-testid="hg-notification-clear-btn-' + esc(n.id) + '"' + (notifBusy ? ' disabled' : '') + '>清除</button></div>'
        : '';
      const meta = finished
        ? '<div class="hg-notif-item-meta-row"><div class="hg-op-progress-meta">' + detail + '</div>' + clearBtn + '</div>'
        : (detail ? '<div class="hg-op-progress-meta">' + detail + '</div>' : '');
      return '<div class="hg-op-progress-card hg-notif-item is-' + esc(n.status || 'queued') + '" data-notif-id="' + esc(n.id || '') + '" role="status" aria-live="polite">' +
        '<div class="hg-op-progress-head"><div class="hg-op-progress-title-row">' +
        '<span aria-hidden="true">' + st.icon + '</span><strong class="hg-op-progress-title">' + title + '</strong></div>' +
        '<div class="hg-notif-item-badges">' + (owner ? '<span class="hg-notif-owner-chip">' + owner + '</span>' : '') +
        '<span class="hg-dm-status-pill ' + st.pill + '">' + esc(st.label) + '</span></div></div>' +
        meta + '</div>';
    }).join('');
  };
  const cleanPrefix = s => String(s || '').trim().replace(/^\/[A-Za-z]:(?=\/|$)/, '');
  const validPrefix = s => s.startsWith('/') && !s.startsWith('//') && !s.includes('\\') &&
    !s.split(/[?#]/)[0].split('/').includes('..') && !/^__[A-Z0-9_]+__$/.test(s);
  const hubBasePrefix = (() => {
    const mp = cleanPrefix(marketPath);
    if (validPrefix(mp)) return mp.replace(/\/+$/, '') || '/';
    const p = cleanPrefix(API_BASE);
    const pathname = /^https?:/i.test(p) ? (() => { try { return new URL(p).pathname; } catch (_) { return ''; } })() : p;
    const m = pathname.match(/^(\/plugin\/[^/]+)\//);
    return m ? m[1] + '/pluginhub' : '';
  })();
  const prefixKey = hubBasePrefix.replace(/\/+$/, '') || '/';
  const notifUrl = (hubBasePrefix && hubBasePrefix !== '/' ? hubBasePrefix.replace(/\/+$/, '') : '') + '/api/notifications';
  const storedToken = name => {
    try {
      if (!window.sessionStorage) return '';
      const direct = window.sessionStorage.getItem('hg_' + name + ':' + prefixKey);
      if (direct && direct.trim() && !/^__[A-Z0-9_]+__$/.test(direct.trim())) return direct.trim();
      for (let i = 0; i < window.sessionStorage.length; i++) {
        const k = window.sessionStorage.key(i);
        if (k && k.startsWith('hg_' + name + ':')) {
          const v = (window.sessionStorage.getItem(k) || '').trim();
          if (v && !/^__[A-Z0-9_]+__$/.test(v)) return v;
        }
      }
    } catch (_) {}
    return '';
  };
  const metaToken = name => {
    const m = document.querySelector('meta[name="' + name + '-token"]');
    const v = m && m.content ? m.content.trim() : '';
    return v && !/^__[A-Z0-9_]+__$/.test(v) ? v : '';
  };
  const notifHeaders = () => {
    const headers = { Accept: 'application/json', 'Content-Type': 'application/json' };
    const sess = storedToken('session') || metaToken('session');
    const csrf = storedToken('csrf') || metaToken('csrf');
    if (sess) headers['X-Hub-Session'] = sess;
    if (csrf) headers['X-CSRF-Token'] = csrf;
    return headers;
  };
  const loadNotifs = async () => {
    try {
      const res = await fetch(notifUrl, { credentials: 'same-origin', cache: 'no-store', headers: notifHeaders() });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      const data = await res.json();
      if (data && data.sessionToken) { try { window.sessionStorage.setItem('hg_session:' + prefixKey, data.sessionToken); } catch (_) {} }
      if (data && data.csrfToken) { try { window.sessionStorage.setItem('hg_csrf:' + prefixKey, data.csrfToken); } catch (_) {} }
      lastNotifs = data && data.ok && Array.isArray(data.notifications) ? data.notifications : [];
      renderNotifs(lastNotifs);
    } catch (_) {
      lastNotifs = [];
      renderNotifs([]);
    }
  };
  const dismissNotifs = async payload => {
    if (notifBusy) return;
    notifBusy = true;
    renderNotifs(lastNotifs);
    try {
      const res = await fetch(notifUrl + '/dismiss', {
        method: 'POST', credentials: 'same-origin', cache: 'no-store',
        headers: notifHeaders(), body: JSON.stringify(payload || {}),
      });
      const data = await res.json().catch(() => ({}));
      if (data && data.csrfToken) { try { window.sessionStorage.setItem('hg_csrf:' + prefixKey, data.csrfToken); } catch (_) {} }
      if (!res.ok || !data || !data.ok) throw new Error((data && data.error) || ('HTTP ' + res.status));
      if (Array.isArray(data.notifications)) {
        lastNotifs = data.notifications;
        renderNotifs(lastNotifs);
      } else {
        await loadNotifs();
      }
    } catch (exc) {
      try { notify((exc && exc.message) || '清除通知失败', true); } catch (_) {}
      await loadNotifs();
    } finally {
      notifBusy = false;
      renderNotifs(lastNotifs);
    }
  };
  bell.addEventListener('click', () => {
    const open = pop.hidden;
    setOpen(open);
    if (open) loadNotifs();
  });
  if (clearFinishedBtn) {
    clearFinishedBtn.addEventListener('click', () => dismissNotifs({ clearFinished: true }));
  }
  pop.addEventListener('click', ev => {
    const btn = ev.target && ev.target.closest ? ev.target.closest('[data-notif-dismiss]') : null;
    if (!btn) return;
    const nid = btn.getAttribute('data-notif-dismiss');
    if (nid) dismissNotifs({ id: nid });
  });
  const wrap = bell.closest('.hg-notif-wrap');
  const ownerDoc = (wrap && wrap.ownerDocument) || doc;
  ownerDoc.addEventListener('pointerdown', ev => {
    if (pop.hidden) return;
    const path = typeof ev.composedPath === 'function' ? ev.composedPath() : [];
    if ((wrap && !path.includes(wrap) && !wrap.contains(ev.target)) || (!wrap && !pop.contains(ev.target) && !bell.contains(ev.target))) setOpen(false);
  }, true);
  ownerDoc.addEventListener('keydown', ev => {
    if (ev.key === 'Escape' && !pop.hidden) setOpen(false);
  }, true);
}

function initShell() {
  if (typeof initShellChrome === 'function') initShellChrome(ctx);
  const shell = byId('sshAppShell');
  if (!shell) return;
  const mode = detectChannel();
  shell.setAttribute('data-host-channel', mode);
  const port = byId('sshScrollport');
  if (mode !== 'desktop_micro_app' && port) {
    const anchor = byId('toastHost');
    if (anchor && anchor.parentNode) shell.appendChild(anchor);
    while (port.firstChild) shell.insertBefore(port.firstChild, anchor);
    port.remove();
  }
  installViewport(shell, mode);
}

function esc(text) {
  return String(text == null ? '' : text).replace(/[&<>"']/g, c => (
    {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function pill(text, tone) {
  const cls = tone === 'ok' ? 'hg-pill-ok'
    : tone === 'warn' ? 'hg-pill-warn'
    : tone === 'danger' ? 'hg-pill-danger' : 'hg-pill-neutral';
  return '<span class="hg-dm-status-pill ' + cls + '">' + esc(text) + '</span>';
}
function fmtTime(sec) {
  if (!sec) return '—';
  const d = new Date(Number(sec) * 1000);
  return isNaN(d.getTime()) ? '—' : d.toLocaleString('zh-CN', { hour12: false });
}
function notify(message, error) {
  clearTimer(toastTimer);
  const host = byId('toastHost');
  const toast = byId('toast');
  if (!host || !toast) return;
  toast.querySelector('.hg-toast-text').textContent = message;
  toast.className = 'hg-toast-banner ' + (error ? 'hg-modal-warn-box is-entering' : 'hg-modal-info-box is-entering');
  host.hidden = false;
  toastTimer = timer(() => { host.hidden = true; }, error ? 10000 : 5000);
}
function showError(text) {
  const box = byId('error');
  if (!box) return;
  box.textContent = text || '';
  box.hidden = !text;
}
function setPending(text) {
  const box = byId('pending');
  if (!box) return;
  box.textContent = text || '';
  box.hidden = !text;
}
function switchPage(page) {
  if (termFullscreen && page !== 'terminal') setFullscreen(false);
  doc.querySelectorAll('[data-page]').forEach(btn => {
    const active = btn.getAttribute('data-page') === page;
    btn.classList.toggle('is-active', active);
    if (active) btn.setAttribute('aria-current', 'page'); else btn.removeAttribute('aria-current');
  });
  doc.querySelectorAll('.page').forEach(sec => {
    const active = sec.id === 'page-' + page;
    sec.classList.toggle('is-active', active);
    sec.hidden = !active;
  });
  if (page === 'keys') renderKeys();
  if (page === 'presets') renderPresets();
  if (page === 'settings') renderSettings();
  if (page === 'sessions') renderSessions();
  if (page === 'terminal') {
    const t = activeTab();
    if (t) { fitTab(t); scheduleResize(t); }
  }
}

// ---------------------------------------------------------------------
// 状态
// ---------------------------------------------------------------------
const TOKEN_KEY = 'sshterm_token';
const FONT_KEY = 'sshterm_font_size';
const FONT_MIN = 10, FONT_MAX = 24;
let token = '';
let unlocked = false;
let sessionsList = [];
let keysList = [];
let presetsList = [];
let cfg = {};
let tabs = [];
let activeSid = '';
let editingSessionId = '';
let presetEditingId = '';
let lastActivity = Date.now();
let keybarShown = false;
let termFontSize = loadTermFontSize();
let termFullscreen = false;
let copyGuardUntil = 0;
const armedMods = { ctrl: false, alt: false, shift: false };

function loadTermFontSize() {
  try {
    const n = parseInt(window.localStorage.getItem(FONT_KEY) || '', 10);
    if (Number.isFinite(n) && n >= FONT_MIN && n <= FONT_MAX) return n;
  } catch (_) {}
  return 14;
}

function storeToken(value) {
  try { if (value) window.sessionStorage.setItem(TOKEN_KEY, value); else window.sessionStorage.removeItem(TOKEN_KEY); } catch (_) {}
}
function loadToken() {
  try { return window.sessionStorage.getItem(TOKEN_KEY) || ''; } catch (_) { return ''; }
}
function b64enc(str) {
  const bytes = new TextEncoder().encode(str);
  let binary = '';
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
  }
  return btoa(binary);
}
function bytesToB64(bytes) {
  let binary = '';
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
  }
  return btoa(binary);
}
function b64decToBytes(b64) {
  const binary = atob(b64 || '');
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  return bytes;
}

async function api(action, data, opts) {
  opts = opts || {};
  const body = data ? Object.assign({}, data) : {};
  if (action !== 'auth_unlock' && token) body.token = token;
  const controller = new AbortController();
  const guard = timer(() => controller.abort(), opts.timeout || 30000);
  try {
    const response = await fetch(new URL('api/' + action, API_BASE), {
      method: 'POST', credentials: 'include', cache: 'no-store',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body), signal: controller.signal,
    });
    const raw = await response.text();
    let result;
    try { result = JSON.parse(raw); }
    catch (_) { throw new Error(raw.trim().startsWith('<')
      ? '接口返回了网页，请重新打开插件刷新客户端授权。'
      : '设备返回的数据格式异常，请稍后刷新。'); }
    if (result && result.locked && !opts.keepLocked) {
      onLocked();
      const err = new Error(result.error || '已锁定，请重新解锁');
      err.locked = true;
      throw err;
    }
    if (!response.ok || !result.ok) throw new Error((result && result.error) || '操作失败');
    return result;
  } catch (exc) {
    if (exc.name === 'AbortError') throw new Error('请求超时，请稍后重试');
    throw exc;
  } finally { clearTimer(guard); }
}

// ---------------------------------------------------------------------
// 锁定 / 解锁
// ---------------------------------------------------------------------
function showLockGate() {
  const gate = byId('lockGate');
  if (gate) gate.hidden = false;
  const input = byId('lockPassword');
  if (input) { try { input.focus(); } catch (_) {} }
}
function hideLockGate() {
  const gate = byId('lockGate');
  if (gate) gate.hidden = true;
  const err = byId('lockError');
  if (err) { err.hidden = true; err.textContent = ''; }
}
function onLocked() {
  if (!unlocked && !token) { showLockGate(); updateStrip(); return; }
  token = '';
  unlocked = false;
  storeToken('');
  if (termFullscreen) setFullscreen(false);
  tabs.slice().forEach(t => closeTab(t.sid, true));
  showLockGate();
  updateStrip();
}
function markActivity() {
  lastActivity = Date.now();
}
async function doUnlock() {
  const input = byId('lockPassword');
  const errBox = byId('lockError');
  const password = input ? input.value : '';
  if (!password) {
    if (errBox) { errBox.textContent = '请输入局域网管理密码'; errBox.hidden = false; }
    return;
  }
  if (errBox) errBox.hidden = true;
  const btn = byId('btnUnlock');
  if (btn) btn.disabled = true;
  try {
    const res = await api('auth_unlock', { password });
    token = res.token || '';
    storeToken(token);
    unlocked = true;
    if (input) input.value = '';
    lastActivity = Date.now();
    hideLockGate();
    await refreshAll();
    notify('已解锁');
  } catch (exc) {
    if (errBox) { errBox.textContent = exc.message || '解锁失败'; errBox.hidden = false; }
  } finally {
    if (btn) btn.disabled = false;
  }
}
async function lockNow() {
  if (!unlocked) { showLockGate(); return; }
  try { await api('auth_lock', {}, { keepLocked: true }); } catch (_) {}
  onLocked();
}
function lockCheck() {
  if (!unlocked) return;
  const minutes = Number(cfg.idleLockMinutes) || 15;
  if (Date.now() - lastActivity > minutes * 60 * 1000) lockNow();
}
function updateStrip() {
  const mode = byId('stripMode');
  const connEl = byId('stripConn');
  const idleEl = byId('stripIdle');
  if (mode) mode.textContent = unlocked ? '状态：已解锁' : '状态：未解锁';
  if (connEl) {
    const active = tabs.filter(t => t.alive && !t.closed).length;
    const max = Number(cfg.maxSessions) || 8;
    connEl.textContent = '连接：' + active + ' / ' + max;
  }
  if (idleEl) {
    if (!unlocked) { idleEl.textContent = '自动锁定：—'; return; }
    const limit = (Number(cfg.idleLockMinutes) || 15) * 60 * 1000;
    const left = Math.max(0, limit - (Date.now() - lastActivity));
    const mm = Math.floor(left / 60000);
    const ss = Math.floor((left % 60000) / 1000);
    idleEl.textContent = '自动锁定：' + (mm < 10 ? '0' : '') + mm + ':' + (ss < 10 ? '0' : '') + ss;
  }
}

// ---------------------------------------------------------------------
// 刷新数据
// ---------------------------------------------------------------------
async function refreshAll() {
  if (!unlocked) return;
  try {
    const [ss, kk, cc, pp] = await Promise.all([
      api('sessions'), api('keys'), api('settings'), api('presets'),
    ]);
    sessionsList = ss.sessions || [];
    keysList = kk.keys || [];
    cfg = cc.config || {};
    presetsList = pp.presets || [];
    renderSessions();
    renderKeys();
    renderPresets();
    renderSettings();
    updateStrip();
  } catch (exc) {
    if (!exc.locked) showError(exc.message || '读取数据失败');
  }
}

// ---------------------------------------------------------------------
// 会话管理
// ---------------------------------------------------------------------
const AUTH_LABEL = { password: '密码', key: '私钥', none: '无需认证' };

function renderSessions() {
  const listEl = byId('sessionList');
  if (!listEl) return;
  const q = ((byId('sessionSearch') && byId('sessionSearch').value) || '').trim().toLowerCase();
  const items = sessionsList.filter(s => !q ||
    (s.name || '').toLowerCase().includes(q) || (s.host || '').toLowerCase().includes(q) ||
    (s.user || '').toLowerCase().includes(q) || (s.group || '').toLowerCase().includes(q));
  if (!items.length) {
    listEl.innerHTML = '<p class="hg-field-hint">' + (sessionsList.length ? '没有匹配的会话。' : '还没有会话，点击右上角「新建会话」。') + '</p>';
    return;
  }
  listEl.innerHTML = items.map(s => {
    const badges = [];
    if (s.builtin) badges.push('<span class="ssh-badge ssh-badge-ok">内置</span>');
    if (s.group) badges.push('<span class="ssh-badge">' + esc(s.group) + '</span>');
    badges.push('<span class="ssh-badge">' + esc(AUTH_LABEL[s.auth] || s.auth) + '</span>');
    if (s.auth === 'password' && s.passwordSet) badges.push('<span class="ssh-badge ssh-badge-ok">已存密码</span>');
    const connecting = tabs.some(t => t.sessionId === s.id && !t.closed);
    return '<div class="ssh-card' + (connecting ? ' is-connected' : '') + '">' +
      '<div class="ssh-card-main">' +
        '<div class="ssh-card-title">' + esc(s.name) + ' ' + badges.join(' ') + '</div>' +
        '<div class="ssh-card-sub ssh-mono">' + esc(s.user) + '@' + esc(s.host) + ':' + esc(s.port) + '</div>' +
        (s.note ? '<div class="ssh-card-extra">' + esc(s.note) + '</div>' : '') +
      '</div>' +
      '<div class="ssh-card-actions">' +
        '<button class="hg-btn ' + (connecting ? 'hg-btn-glass' : 'hg-btn-primary') + ' hg-btn-sm" type="button" data-connect="' + esc(s.id) + '">' + (connecting ? '切换到终端' : '连接') + '</button>' +
        '<button class="hg-btn hg-btn-glass hg-btn-sm" type="button" data-edit="' + esc(s.id) + '">编辑</button>' +
        (s.builtin ? '' : '<button class="hg-btn hg-btn-danger-subtle hg-btn-sm" type="button" data-del="' + esc(s.id) + '">删除</button>') +
      '</div>' +
    '</div>';
  }).join('');
}

function renderKeyOptions(selected) {
  const sel = byId('sfKey');
  if (!sel) return;
  if (!keysList.length) {
    sel.innerHTML = '<option value="">（暂无可用私钥，请先到「密钥」页导入）</option>';
    return;
  }
  sel.innerHTML = keysList.map(k => '<option value="' + esc(k.id) + '"' + (k.id === selected ? ' selected' : '') + '>' +
    esc(k.name) + '（' + esc(k.algo) + '）</option>').join('');
}

function syncSessionForm() {
  const auth = byId('sfAuth').value;
  byId('sfPasswordRow').hidden = auth !== 'password';
  byId('sfKeyRow').hidden = auth !== 'key';
}

function openSessionModal(id) {
  const s = id ? sessionsList.find(x => x.id === id) : null;
  editingSessionId = s ? s.id : '';
  byId('sessionModalTitle').textContent = s ? '编辑会话' : '新建会话';
  byId('sfId').value = s ? s.id : '';
  byId('sfName').value = s ? s.name : '';
  byId('sfGroup').value = s ? (s.group || '') : '';
  byId('sfHost').value = s ? s.host : '';
  byId('sfPort').value = s ? String(s.port) : '22';
  byId('sfUser').value = s ? s.user : 'root';
  byId('sfAuth').value = s ? s.auth : 'password';
  byId('sfPassword').value = '';
  byId('sfPassword').placeholder = (s && s.passwordSet) ? '已保存密码，留空保持不变' : '请输入登录密码';
  byId('sfClearPassword').checked = false;
  byId('sfInitial').value = s ? (s.initialCommand || '') : '';
  byId('sfNote').value = s ? (s.note || '') : '';
  renderKeyOptions(s ? (s.keyId || '') : '');
  syncSessionForm();
  byId('sessionModal').hidden = false;
  if (!s) timer(() => { try { byId('sfName').focus(); } catch (_) {} }, 60);
}
function closeSessionModal() {
  byId('sessionModal').hidden = true;
}
async function saveSessionForm() {
  const id = byId('sfId').value;
  const payload = {
    id: id || '',
    name: byId('sfName').value.trim(),
    group: byId('sfGroup').value.trim(),
    host: byId('sfHost').value.trim(),
    port: Number(byId('sfPort').value || 22),
    user: byId('sfUser').value.trim(),
    auth: byId('sfAuth').value,
    keyId: byId('sfKey').value || '',
    password: byId('sfPassword').value,
    clearPassword: byId('sfClearPassword').checked,
    initialCommand: byId('sfInitial').value.trim(),
    note: byId('sfNote').value.trim(),
  };
  const btn = byId('btnSessionSave');
  if (btn) btn.disabled = true;
  try {
    await api('save_session', { session: payload });
    closeSessionModal();
    await refreshAll();
    notify('会话已保存');
  } catch (exc) {
    notify(exc.message || '保存失败', true);
  } finally {
    if (btn) btn.disabled = false;
  }
}
async function deleteSession(id) {
  const s = sessionsList.find(x => x.id === id);
  if (!s) return;
  if (typeof window.confirm === 'function' && !window.confirm('确定删除会话「' + s.name + '」吗？')) return;
  try {
    await api('delete_session', { id });
    sessionsList = sessionsList.filter(x => x.id !== id);
    renderSessions();
    notify('会话已删除');
  } catch (exc) {
    notify(exc.message || '删除失败', true);
  }
}

// ---------------------------------------------------------------------
// 密钥管理
// ---------------------------------------------------------------------
function renderKeys() {
  const listEl = byId('keyList');
  if (!listEl) return;
  if (!keysList.length) {
    listEl.innerHTML = '<p class="hg-field-hint">还没有密钥。可在下方导入私钥，或点击「生成新密钥」。</p>';
    return;
  }
  listEl.innerHTML = keysList.map(k =>
    '<div class="ssh-card">' +
      '<div class="ssh-card-main">' +
        '<div class="ssh-card-title">' + esc(k.name) + ' <span class="ssh-badge">' + esc(k.algo || '密钥') + '</span></div>' +
        '<div class="ssh-card-sub ssh-mono">' + esc(k.fingerprint || '—') + '</div>' +
        '<div class="ssh-key-pub ssh-mono">' + esc(k.publicKey || '') + '</div>' +
      '</div>' +
      '<div class="ssh-card-actions">' +
        '<button class="hg-btn hg-btn-glass hg-btn-sm" type="button" data-key-pub="' + esc(k.id) + '">复制公钥</button>' +
        '<button class="hg-btn hg-btn-danger-subtle hg-btn-sm" type="button" data-key-del="' + esc(k.id) + '">删除</button>' +
      '</div>' +
    '</div>').join('');
}
async function copyText(text, okMessage) {
  let ok = false;
  try {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.style.position = 'fixed';
    ta.style.top = '-1000px';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    ta.setSelectionRange(0, text.length);
    ok = document.execCommand('copy');
    ta.remove();
  } catch (_) { ok = false; }
  if (!ok) {
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
        ok = true;
      }
    } catch (_) { ok = false; }
  }
  notify(ok ? (okMessage || '已复制') : '复制失败，请手动选择文本复制', !ok);
}
async function importKey() {
  const name = byId('kiName').value.trim();
  const content = byId('kiContent').value.trim();
  const passphrase = '';
  if (!name) { notify('请输入密钥名称', true); return; }
  if (!content) { notify('请粘贴私钥内容或选择密钥文件', true); return; }
  const encoding = content.indexOf('-----BEGIN') >= 0 ? 'text' : 'base64';
  const btn = byId('btnImportKey');
  if (btn) btn.disabled = true;
  setPending('正在导入私钥…');
  try {
    const res = await api('import_key', { name, content, passphrase, encoding }, { timeout: 45000 });
    byId('kiName').value = '';
    byId('kiContent').value = '';
    byId('kiFile').value = '';
    await refreshAll();
    notify('已导入私钥「' + res.key.name + '」');
  } catch (exc) {
    notify(exc.message || '导入失败', true);
  } finally {
    if (btn) btn.disabled = false;
    setPending('');
  }
}
async function generateKey() {
  const name = byId('kiName').value.trim() || '新密钥';
  try {
    const res = await api('generate_key', { name }, { timeout: 45000 });
    await refreshAll();
    notify('已生成新密钥「' + res.key.name + '」');
  } catch (exc) {
    notify(exc.message || '生成失败', true);
  }
}
async function deleteKey(id) {
  const k = keysList.find(x => x.id === id);
  if (!k) return;
  if (typeof window.confirm === 'function' && !window.confirm('确定删除密钥「' + k.name + '」吗？')) return;
  try {
    await api('delete_key', { id });
    await refreshAll();
    notify('密钥已删除');
  } catch (exc) {
    notify(exc.message || '删除失败', true);
  }
}

// ---------------------------------------------------------------------
// 预设命令按钮（SecureCRT 风格）
// ---------------------------------------------------------------------
const PRESET_ESC = {
  r: '\r', n: '\n', t: '\t', e: '\x1b', c: '\x03', d: '\x04', z: '\x1a', l: '\x0c',
};
function expandPreset(text) {
  const src = String(text || '');
  let out = '';
  for (let i = 0; i < src.length; i++) {
    const ch = src[i];
    const next = src[i + 1];
    if (ch === '\\' && next) {
      if (next === '\\') { out += '\\'; i++; continue; }
      if (PRESET_ESC[next]) { out += PRESET_ESC[next]; i++; continue; }
      out += ch;
      continue;
    }
    if (ch === '/' && next && PRESET_ESC[next]) {
      const after = src[i + 2] || '';
      // 仅在后面不是字母/数字/路径字符时按转义处理，避免把 /etc、/home 之类路径误转义
      if (!after || (/[^A-Za-z0-9_.\-/]/.test(after)) || after === '/') {
        out += PRESET_ESC[next];
        i++;
        continue;
      }
    }
    out += ch;
  }
  return out;
}
function renderPresetBar() {
  const bar = byId('presetBar');
  if (!bar) return;
  if (!presetsList.length) {
    bar.hidden = true;
    bar.innerHTML = '';
    return;
  }
  bar.hidden = false;
  bar.innerHTML = presetsList.map(p =>
    '<button type="button" class="ssh-preset-btn" data-preset-run="' + esc(p.id) + '" title="' + esc(p.command || '') + '">' + esc(p.name) + '</button>'
  ).join('');
}
function renderPresets() {
  renderPresetBar();
  const listEl = byId('presetList');
  if (!listEl) return;
  if (!presetsList.length) {
    listEl.innerHTML = '<p class="hg-field-hint">还没有预设命令按钮，点击右上角「新建按钮」添加。</p>';
    return;
  }
  listEl.innerHTML = presetsList.map((p, idx) => {
    const preview = String(p.command || '').replace(/\r/g, '\\r').replace(/\n/g, '\\n');
    return '<div class="ssh-card">' +
      '<div class="ssh-card-main">' +
        '<div class="ssh-card-title">' + esc(p.name) + '</div>' +
        '<div class="ssh-card-sub ssh-mono">' + esc(preview || '（空命令）') + '</div>' +
      '</div>' +
      '<div class="ssh-card-actions">' +
        '<button class="hg-btn hg-btn-glass hg-btn-sm" type="button" data-preset-edit="' + esc(p.id) + '">编辑</button>' +
        '<button class="hg-btn hg-btn-glass hg-btn-sm" type="button" data-preset-up="' + esc(p.id) + '"' + (idx === 0 ? ' disabled' : '') + '>上移</button>' +
        '<button class="hg-btn hg-btn-glass hg-btn-sm" type="button" data-preset-down="' + esc(p.id) + '"' + (idx === presetsList.length - 1 ? ' disabled' : '') + '>下移</button>' +
        '<button class="hg-btn hg-btn-danger-subtle hg-btn-sm" type="button" data-preset-del="' + esc(p.id) + '">删除</button>' +
      '</div>' +
    '</div>';
  }).join('');
}
function resetPresetForm() {
  presetEditingId = '';
  if (byId('pfId')) byId('pfId').value = '';
  if (byId('pfName')) byId('pfName').value = '';
  if (byId('pfCommand')) byId('pfCommand').value = '';
  if (byId('presetFormTitle')) byId('presetFormTitle').textContent = '新建命令按钮';
  if (byId('btnCancelPreset')) byId('btnCancelPreset').hidden = true;
}
function openPresetForm(id) {
  const preset = id ? presetsList.find(p => p.id === id) : null;
  if (id && !preset) return;
  presetEditingId = preset ? preset.id : '';
  if (byId('pfId')) byId('pfId').value = preset ? preset.id : '';
  if (byId('pfName')) byId('pfName').value = preset ? preset.name : '';
  if (byId('pfCommand')) byId('pfCommand').value = preset ? preset.command : '';
  if (byId('presetFormTitle')) byId('presetFormTitle').textContent = preset ? '编辑命令按钮' : '新建命令按钮';
  if (byId('btnCancelPreset')) byId('btnCancelPreset').hidden = !preset;
  switchPage('presets');
  if (!preset) { try { byId('pfName').focus(); } catch (_) {} }
}
async function savePreset() {
  const name = byId('pfName').value.trim();
  const command = byId('pfCommand').value;
  if (!name) { notify('请输入按钮名称', true); return; }
  if (!command.trim()) { notify('请输入命令内容', true); return; }
  const next = presetsList.slice();
  const wasEditing = Boolean(presetEditingId);
  if (wasEditing) {
    const idx = next.findIndex(p => p.id === presetEditingId);
    if (idx < 0) { notify('该按钮已不存在，请刷新后重试', true); return; }
    next[idx] = { id: presetEditingId, name, command };
  } else {
    next.push({ id: '', name, command });
  }
  try {
    const res = await api('save_presets', { presets: next });
    presetsList = res.presets || next;
    resetPresetForm();
    renderPresets();
    notify(wasEditing ? '已更新预设命令' : '已保存预设命令「' + name + '」');
  } catch (exc) {
    notify(exc.message || '保存失败', true);
  }
}
async function deletePreset(id) {
  const preset = presetsList.find(p => p.id === id);
  if (!preset) return;
  if (typeof window.confirm === 'function' && !window.confirm('确定删除预设命令「' + preset.name + '」吗？')) return;
  const next = presetsList.filter(p => p.id !== id);
  try {
    const res = await api('save_presets', { presets: next });
    presetsList = res.presets || next;
    if (presetEditingId === id) resetPresetForm();
    renderPresets();
    notify('已删除预设命令「' + preset.name + '」');
  } catch (exc) {
    notify(exc.message || '删除失败', true);
  }
}
async function movePreset(id, delta) {
  const idx = presetsList.findIndex(p => p.id === id);
  if (idx < 0) return;
  const target = idx + delta;
  if (target < 0 || target >= presetsList.length) return;
  const next = presetsList.slice();
  const item = next.splice(idx, 1)[0];
  next.splice(target, 0, item);
  try {
    const res = await api('save_presets', { presets: next });
    presetsList = res.presets || next;
    renderPresets();
  } catch (exc) {
    notify(exc.message || '排序保存失败', true);
  }
}
function runPreset(id) {
  const preset = presetsList.find(p => p.id === id);
  if (!preset) return;
  const tab = activeTab();
  if (!tab || !tab.alive || tab.closed) { notify('请先连接一个会话', true); return; }
  const payload = expandPreset(preset.command || '');
  if (!payload) { notify('该预设按钮没有配置命令', true); return; }
  queueInput(tab, payload);
  try { tab.term.focus(); } catch (_) {}
}

// ---------------------------------------------------------------------
// 设置
// ---------------------------------------------------------------------
function renderSettings() {
  if (!byId('cfgCidrs')) return;
  byId('cfgCidrs').value = (cfg.allowedCidrs || []).join('\n');
  byId('cfgAllowDomain').value = cfg.allowDomain ? 'on' : 'off';
  byId('cfgIdleLock').value = cfg.idleLockMinutes || 15;
  byId('cfgIdleDisconnect').value = cfg.idleDisconnectMinutes || 10;
  byId('cfgMaxSessions').value = cfg.maxSessions || 8;
  byId('cfgMaxUnlocked').value = cfg.maxUnlockedDevices || 5;
  byId('cfgKeepAlive').value = cfg.keepAliveSec || 0;
}
async function saveSettings() {
  const config = {
    allowedCidrs: byId('cfgCidrs').value.split(/\r?\n/).map(s => s.trim()).filter(Boolean),
    allowDomain: byId('cfgAllowDomain').value === 'on',
    idleLockMinutes: Number(byId('cfgIdleLock').value || 15),
    idleDisconnectMinutes: Number(byId('cfgIdleDisconnect').value || 10),
    maxSessions: Number(byId('cfgMaxSessions').value || 8),
    maxUnlockedDevices: Number(byId('cfgMaxUnlocked').value || 5),
    keepAliveSec: Number(byId('cfgKeepAlive').value || 0),
  };
  try {
    const res = await api('save_settings', { config });
    cfg = res.config || config;
    renderSettings();
    updateStrip();
    notify('设置已保存');
  } catch (exc) {
    notify(exc.message || '保存失败', true);
  }
}

// ---------------------------------------------------------------------
// 终端
// ---------------------------------------------------------------------
const TERM_THEME = {
  background: '#0B1220', foreground: '#E5E7EB', cursor: '#60A5FA', cursorAccent: '#0B1220',
  selectionBackground: 'rgba(96,165,250,0.32)',
  black: '#0B1220', red: '#F87171', green: '#34D399', yellow: '#FBBF24',
  blue: '#60A5FA', magenta: '#C084FC', cyan: '#22D3EE', white: '#E5E7EB',
  brightBlack: '#64748B', brightRed: '#FCA5A5', brightGreen: '#6EE7B7', brightYellow: '#FDE68A',
  brightBlue: '#93C5FD', brightMagenta: '#D8B4FE', brightCyan: '#67E8F9', brightWhite: '#FFFFFF'
};
const TERM_FONT = '"Cascadia Mono", "Consolas", "Menlo", "DejaVu Sans Mono", "Noto Sans Mono CJK SC", monospace';
const KEY_SEQ = {
  esc: '\x1b', tab: '\t', enter: '\r', backspace: '\x7f',
  up: '\x1b[A', down: '\x1b[B', right: '\x1b[C', left: '\x1b[D',
  home: '\x1b[H', end: '\x1b[F',
  ctrlc: '\x03', ctrld: '\x04', ctrlz: '\x1a', ctrll: '\x0c',
  f1: '\x1bOP', f2: '\x1bOQ', f3: '\x1bOR', f4: '\x1bOS', f5: '\x1b[15~', f6: '\x1b[17~',
  f7: '\x1b[18~', f8: '\x1b[19~', f9: '\x1b[20~', f10: '\x1b[21~', f11: '\x1b[23~', f12: '\x1b[24~'
};

function activeTab() {
  return tabs.find(t => t.sid === activeSid) || null;
}
function newTerminal() {
  if (!window.Terminal) throw new Error('终端组件未加载，请刷新页面重试');
  const term = new window.Terminal({
    cursorBlink: true, fontSize: termFontSize, lineHeight: 1.2, fontFamily: TERM_FONT,
    scrollback: 5000, theme: TERM_THEME, allowProposedApi: true,
    convertEol: false,
  });
  if (window.FitAddon && window.FitAddon.FitAddon) {
    const fit = new window.FitAddon.FitAddon();
    term.loadAddon(fit);
    return { term, fit };
  }
  return { term, fit: null };
}
function fitTab(tab) {
  if (!tab || !tab.fit || tab.closed || !tab.alive) return;
  try {
    if (tab.pane.offsetWidth < 20 || tab.pane.offsetHeight < 20) return;
    tab.fit.fit();
  } catch (_) {}
}
function scheduleResize(tab) {
  if (!tab || !tab.alive || tab.closed) return;
  if (tab.resizeTimer) return;
  tab.resizeTimer = timer(() => {
    tab.resizeTimer = 0;
    if (!tab.alive || tab.closed) return;
    fitTab(tab);
    try { api('resize', { sid: tab.sid, cols: tab.term.cols, rows: tab.term.rows }).catch(() => {}); }
    catch (_) {}
  }, 160);
}
function queueInput(tab, data) {
  if (!tab || !tab.alive || tab.closed || !data) return;
  tab.inputBuf += data;
  if (tab.inputTimer) return;
  tab.inputTimer = timer(() => {
    tab.inputTimer = 0;
    flushInput(tab);
  }, 8);
}
async function flushInput(tab) {
  if (!tab || !tab.inputBuf) return;
  const chunk = tab.inputBuf;
  tab.inputBuf = '';
  try {
    await api('input', { sid: tab.sid, data: b64enc(chunk), encoding: 'base64' }, { timeout: 15000 });
  } catch (exc) {
    if (!tab.closed && !exc.locked) notify(exc.message || '发送失败', true);
  }
}
async function pollLoop(tab) {
  let seq = 0;
  while (tab.alive) {
    let res;
    try {
      res = await api('poll', { sid: tab.sid, seq: seq, timeout: 10 }, { timeout: 20000 });
    } catch (exc) {
      if (!tab.alive || (exc && exc.locked)) return;
      await new Promise(resolve => window.setTimeout(resolve, 800));
      continue;
    }
    if (!tab.alive) return;
    if (res.data) {
      try { tab.term.write(b64decToBytes(res.data)); } catch (_) {}
    }
    seq = res.seq || 0;
    if (res.closed) {
      tab.closed = true;
      tab.exitCode = res.exit;
      renderTabs();
      updateTermStatus();
      renderSessions();
      updateStrip();
      return;
    }
  }
}
function consumeSticky(text, multi) {
  const mods = [];
  if (armedMods.ctrl) mods.push('ctrl');
  if (armedMods.alt) mods.push('alt');
  if (armedMods.shift) mods.push('shift');
  if (!mods.length) return text;
  clearArmedMods();
  if (multi) return text;
  let out = text;
  if (mods.indexOf('ctrl') >= 0) out = ctrlChar(out);
  if (mods.indexOf('alt') >= 0) out = '\x1b' + out;
  if (mods.indexOf('shift') >= 0) out = out.toUpperCase();
  return out;
}
function ctrlChar(ch) {
  if (!ch || ch.length !== 1) return ch;
  if (ch === '?') return '\x7f';
  const code = ch.toUpperCase().charCodeAt(0);
  if (code >= 64 && code <= 95) return String.fromCharCode(code - 64);
  if (code === 32) return '\x00';
  return ch;
}
function clearArmedMods() {
  armedMods.ctrl = false; armedMods.alt = false; armedMods.shift = false;
  updateKeybarArmed();
}
function updateKeybarArmed() {
  doc.querySelectorAll('.ssh-key-mod').forEach(btn => {
    const mod = btn.getAttribute('data-mod');
    btn.classList.toggle('is-armed', !!armedMods[mod]);
    btn.setAttribute('aria-pressed', armedMods[mod] ? 'true' : 'false');
  });
}
function onTermData(tab, data) {
  if (!tab.alive || tab.closed) return;
  const out = consumeSticky(data, data.length !== 1);
  queueInput(tab, out);
}
function sendToTerminal(text, multi) {
  const tab = activeTab();
  if (!tab || tab.closed) { notify('请先连接一个会话', true); return; }
  queueInput(tab, consumeSticky(text, !!multi));
}

function createTab(res) {
  const made = newTerminal();
  const term = made.term;
  const pane = document.createElement('div');
  pane.className = 'ssh-term-pane';
  pane.setAttribute('data-sid', res.sid);
  byId('termHost').appendChild(pane);
  term.open(pane);
  const tab = {
    sid: res.sid, sessionId: res.sessionId || '', name: res.name || 'SSH',
    host: res.host || '', port: res.port || 22, user: res.user || '',
    term: term, fit: made.fit, pane: pane, alive: true, closed: false, exitCode: null,
    inputBuf: '', inputTimer: 0, resizeTimer: 0,
  };
  tabs.push(tab);
  term.onData(data => onTermData(tab, data));
  if (typeof term.onKey === 'function') { /* onData 已覆盖键盘输入 */ }
  activateTab(tab.sid);
  fitTab(tab);
  scheduleResize(tab);
  pollLoop(tab);
  updateStrip();
  renderSessions();
  return tab;
}

async function connectSession(sessionId) {
  if (!unlocked) { showLockGate(); return; }
  const existing = tabs.find(t => t.sessionId === sessionId && !t.closed && t.alive);
  if (existing) {
    switchPage('terminal');
    activateTab(existing.sid);
    notify('已切换到会话「' + existing.name + '」');
    return;
  }
  setPending('正在连接…');
  try {
    const res = await api('connect', { sessionId }, { timeout: 30000 });
    res.sessionId = sessionId;
    switchPage('terminal');
    createTab(res);
    notify('已连接 ' + res.name + '（' + res.user + '@' + res.host + ':' + res.port + '）');
  } catch (exc) {
    if (!exc.locked) notify(exc.message || '连接失败', true);
  } finally {
    setPending('');
  }
}
function updateTermEmpty() {
  const empty = byId('termEmpty');
  if (empty) empty.hidden = tabs.length > 0;
}
function updateTermStatus() {
  const el = byId('termStatusText');
  if (!el) return;
  const t = activeTab();
  if (!t) { el.textContent = '未连接'; return; }
  const target = t.user + '@' + t.host + ':' + t.port;
  if (t.closed) {
    el.textContent = '已断开 · ' + t.name + '（' + target + '）' +
      (t.exitCode != null ? ' · 退出码 ' + t.exitCode : '');
  } else {
    el.textContent = '已连接 · ' + t.name + '（' + target + '）';
  }
}
function renderTabs() {
  const box = byId('termTabs');
  if (!box) return;
  if (!tabs.length) {
    box.innerHTML = '<span id="termTabsEmpty" class="ssh-tabbar-empty">暂无打开的会话</span>';
    return;
  }
  box.innerHTML = tabs.map(t => {
    const cls = 'ssh-tab' + (t.sid === activeSid ? ' is-active' : '') + (t.closed ? ' is-closed' : '');
    return '<div class="' + cls + '" data-tab="' + esc(t.sid) + '" role="tab" aria-selected="' + (t.sid === activeSid ? 'true' : 'false') + '" tabindex="0">' +
      '<span class="ssh-tab-dot" aria-hidden="true"></span>' +
      '<span class="ssh-tab-name">' + esc(t.name) + '</span>' +
      '<span class="ssh-tab-close" data-tab-close="' + esc(t.sid) + '" role="button" aria-label="关闭会话" title="关闭会话">×</span>' +
    '</div>';
  }).join('');
}
function activateTab(sid) {
  activeSid = sid || '';
  tabs.forEach(t => { try { t.pane.classList.toggle('is-active', t.sid === activeSid); } catch (_) {} });
  renderTabs();
  updateTermEmpty();
  updateTermStatus();
  const t = activeTab();
  if (t) { fitTab(t); scheduleResize(t); }
}
function closeTab(sid, localOnly) {
  const idx = tabs.findIndex(t => t.sid === sid);
  if (idx < 0) return;
  const tab = tabs[idx];
  tab.alive = false;
  if (!localOnly && !tab.closed) {
    try { api('disconnect', { sid: sid }, { timeout: 8000, keepLocked: true }).catch(() => {}); } catch (_) {}
  }
  try { tab.term.dispose(); } catch (_) {}
  try { tab.pane.remove(); } catch (_) {}
  tabs.splice(idx, 1);
  if (activeSid === sid) {
    activateTab(tabs.length ? tabs[Math.min(idx, tabs.length - 1)].sid : '');
  } else {
    renderTabs();
    updateTermEmpty();
  }
  updateStrip();
  renderSessions();
}
function refreshActiveFit() {
  const t = activeTab();
  if (t) { fitTab(t); scheduleResize(t); }
}
function updateFontButtons() {
  const dec = byId('btnFontDec');
  const inc = byId('btnFontInc');
  if (dec) {
    dec.disabled = termFontSize <= FONT_MIN;
    dec.title = '减小字体（当前 ' + termFontSize + 'px）';
  }
  if (inc) {
    inc.disabled = termFontSize >= FONT_MAX;
    inc.title = '增大字体（当前 ' + termFontSize + 'px）';
  }
}
function applyFontSize(size, persist) {
  termFontSize = Math.max(FONT_MIN, Math.min(FONT_MAX, Math.round(Number(size) || 14)));
  if (persist !== false) {
    try { window.localStorage.setItem(FONT_KEY, String(termFontSize)); } catch (_) {}
  }
  tabs.forEach(t => {
    if (!t || !t.alive || t.closed || !t.term) return;
    try { t.term.options.fontSize = termFontSize; } catch (_) {}
    fitTab(t);
    scheduleResize(t);
  });
  updateFontButtons();
}
function changeFontSize(delta) {
  applyFontSize(termFontSize + delta, true);
}

// ---------------------------------------------------------------------
// 终端全屏
// ---------------------------------------------------------------------
function setFullscreen(on) {
  const want = !!on;
  const shell = byId('sshAppShell');
  const panel = shell ? shell.querySelector('.ssh-term-panel') : null;
  if (!panel) return;
  if (want) switchPage('terminal');
  termFullscreen = want;
  panel.classList.toggle('is-fullscreen', want);
  if (shell) shell.classList.toggle('is-term-fullscreen', want);
  const btn = byId('btnFullscreen');
  if (btn) {
    btn.classList.toggle('is-active', want);
    btn.setAttribute('aria-pressed', want ? 'true' : 'false');
    btn.title = want ? '退出全屏' : '全屏终端';
    btn.setAttribute('aria-label', want ? '退出全屏' : '全屏终端');
  }
  const exitBtn = byId('btnFullscreenExit');
  if (exitBtn) exitBtn.hidden = !want;
  timer(() => refreshActiveFit(), 60);
  timer(() => refreshActiveFit(), 260);
}

// ---------------------------------------------------------------------
// 文本选择与复制（兼容安卓长按无法在 xterm 画布中选择的问题）
// ---------------------------------------------------------------------
function terminalBufferText(tab) {
  if (!tab || !tab.term) return '';
  try {
    const buf = tab.term.buffer.active;
    const lines = [];
    for (let i = 0; i < buf.length; i++) {
      const line = buf.getLine(i);
      lines.push(line ? line.translateToString(true) : '');
    }
    let start = 0;
    while (start < lines.length - 1 && !lines[start].trim()) start++;
    let end = lines.length;
    while (end > start && !lines[end - 1].trim()) end--;
    return lines.slice(start, end).join('\n');
  } catch (_) { return ''; }
}
function openCopyModal() {
  const tab = activeTab();
  if (!tab || !tab.alive) { notify('请先连接一个会话', true); return; }
  const ta = byId('copyText');
  if (ta) ta.value = terminalBufferText(tab) || '（当前终端没有可复制的文本）';
  copyGuardUntil = Date.now() + 450;
  try { tab.term.blur(); } catch (_) {}
  const modal = byId('copyModal');
  if (modal) modal.hidden = false;
}
function closeCopyModal() {
  const modal = byId('copyModal');
  if (modal) modal.hidden = true;
}
function copySelectedText() {
  const ta = byId('copyText');
  if (!ta) return;
  const start = ta.selectionStart || 0;
  const end = ta.selectionEnd || 0;
  if (end <= start) { notify('请先长按文本框选择要复制的内容', true); return; }
  copyText(ta.value.slice(start, end), '已复制选中文本');
}

// ---------------------------------------------------------------------
// 快捷键条
// ---------------------------------------------------------------------
function toggleKeybar(force) {
  keybarShown = typeof force === 'boolean' ? force : !keybarShown;
  const bar = byId('keybar');
  if (bar) bar.hidden = !keybarShown;
  const shell = byId('sshAppShell');
  const panel = shell ? shell.querySelector('.ssh-term-panel') : null;
  if (panel) panel.classList.toggle('keybar-open', keybarShown);
  const btn = byId('btnKeybar');
  if (btn) {
    btn.classList.toggle('is-active', keybarShown);
    btn.setAttribute('aria-pressed', keybarShown ? 'true' : 'false');
  }
  timer(() => refreshActiveFit(), 60);
}
function handleKeyButton(btn) {
  const mod = btn.getAttribute('data-mod');
  if (mod) {
    armedMods[mod] = !armedMods[mod];
    updateKeybarArmed();
    return;
  }
  const key = btn.getAttribute('data-key');
  if (key === 'fn') {
    const fnRow = byId('keybarFn');
    if (fnRow) fnRow.hidden = !fnRow.hidden;
    timer(() => refreshActiveFit(), 60);
    return;
  }
  if (key) {
    const seq = KEY_SEQ[key];
    if (seq == null) return;
    const isFunc = !(key === 'tab' || key === 'enter' || key === 'backspace');
    sendToTerminal(isFunc ? seq : consumeSticky(seq, false), isFunc);
    return;
  }
  const ch = btn.getAttribute('data-char');
  if (ch != null) sendToTerminal(ch, false);
}

// ---------------------------------------------------------------------
// 事件绑定
// ---------------------------------------------------------------------
function bindEvents() {
  doc.addEventListener('click', async ev => {
    const target = ev.target;
    if (!target || !target.closest) return;
    const tabBtn = target.closest('[data-page]');
    if (tabBtn) { switchPage(tabBtn.getAttribute('data-page')); return; }

    const tabClose = target.closest('[data-tab-close]');
    if (tabClose) { closeTab(tabClose.getAttribute('data-tab-close')); return; }
    const tabEl = target.closest('[data-tab]');
    if (tabEl) { activateTab(tabEl.getAttribute('data-tab')); return; }

    const keyBtn = target.closest('.ssh-key');
    if (keyBtn) { handleKeyButton(keyBtn); return; }

    const presetRun = target.closest('[data-preset-run]');
    if (presetRun) { runPreset(presetRun.getAttribute('data-preset-run')); return; }
    const presetEdit = target.closest('[data-preset-edit]');
    if (presetEdit) { openPresetForm(presetEdit.getAttribute('data-preset-edit')); return; }
    const presetDel = target.closest('[data-preset-del]');
    if (presetDel) { await deletePreset(presetDel.getAttribute('data-preset-del')); return; }
    const presetUp = target.closest('[data-preset-up]');
    if (presetUp) { await movePreset(presetUp.getAttribute('data-preset-up'), -1); return; }
    const presetDown = target.closest('[data-preset-down]');
    if (presetDown) { await movePreset(presetDown.getAttribute('data-preset-down'), 1); return; }

    const connectBtn = target.closest('[data-connect]');
    if (connectBtn) { await connectSession(connectBtn.getAttribute('data-connect')); return; }

    const editBtn = target.closest('[data-edit]');
    if (editBtn) { openSessionModal(editBtn.getAttribute('data-edit')); return; }

    const delBtn = target.closest('[data-del]');
    if (delBtn) { await deleteSession(delBtn.getAttribute('data-del')); return; }

    const keyPub = target.closest('[data-key-pub]');
    if (keyPub) {
      const k = keysList.find(x => x.id === keyPub.getAttribute('data-key-pub'));
      if (k) await copyText(k.publicKey || '', '公钥已复制，可粘贴到目标设备的 authorized_keys');
      return;
    }
    const keyDel = target.closest('[data-key-del]');
    if (keyDel) { await deleteKey(keyDel.getAttribute('data-key-del')); return; }
  });

  doc.addEventListener('keydown', ev => {
    if (ev.key === 'Escape' && byId('copyModal') && !byId('copyModal').hidden) { closeCopyModal(); return; }
    if (ev.key === 'Escape' && byId('sessionModal') && !byId('sessionModal').hidden) { closeSessionModal(); return; }
    if (ev.key === 'Escape' && termFullscreen) {
      const inTerm = ev.target && ev.target.closest ? ev.target.closest('.xterm') : null;
      if (!inTerm) { setFullscreen(false); return; }
    }
    const tabEl = ev.target && ev.target.closest ? ev.target.closest('[data-tab]') : null;
    if (tabEl && (ev.key === 'Enter' || ev.key === ' ')) { ev.preventDefault(); activateTab(tabEl.getAttribute('data-tab')); }
  });

  const bind = (id, fn) => { const el = byId(id); if (el) el.addEventListener('click', fn); };
  bind('refresh', () => { if (unlocked) refreshAll(); });
  bind('btnLock', () => lockNow());
  bind('btnUnlock', () => doUnlock());
  bind('btnNewSession', () => openSessionModal(null));
  bind('btnFontDec', () => changeFontSize(-1));
  bind('btnFontInc', () => changeFontSize(1));
  bind('btnFullscreen', () => setFullscreen(!termFullscreen));
  bind('btnFullscreenExit', () => setFullscreen(false));
  bind('btnCopyText', () => openCopyModal());
  bind('btnCopyClose', () => closeCopyModal());
  bind('btnCopyAll', () => {
    const ta = byId('copyText');
    if (ta) copyText(ta.value, '已复制全部终端文本');
  });
  bind('btnCopySel', () => copySelectedText());
  bind('btnNewPreset', () => openPresetForm(null));
  bind('btnSavePreset', () => savePreset());
  bind('btnCancelPreset', () => openPresetForm(null));
  bind('btnSessionClose', () => closeSessionModal());
  bind('btnSessionCancel', () => closeSessionModal());
  bind('btnSessionSave', () => saveSessionForm());
  bind('btnSaveSettings', () => saveSettings());
  bind('btnImportKey', () => importKey());
  bind('btnGenKey', () => generateKey());
  bind('btnKeybar', () => toggleKeybar());
  bind('btnQuickLocal', () => connectSession('local'));
  bind('btnGoSessions', () => switchPage('sessions'));

  const pwInput = byId('lockPassword');
  if (pwInput) {
    pwInput.addEventListener('keydown', ev => { if (ev.key === 'Enter') { ev.preventDefault(); doUnlock(); } });
  }
  const search = byId('sessionSearch');
  if (search) search.addEventListener('input', () => renderSessions());
  const authSel = byId('sfAuth');
  if (authSel) authSel.addEventListener('change', syncSessionForm);
  const modal = byId('sessionModal');
  if (modal) modal.addEventListener('click', ev => { if (ev.target === modal) closeSessionModal(); });
  const copyModal = byId('copyModal');
  if (copyModal) copyModal.addEventListener('click', ev => {
    if (ev.target === copyModal && Date.now() >= copyGuardUntil) closeCopyModal();
  });
  const termHost = byId('termHost');
  if (termHost) {
    let lpTimer = 0, lpStart = null;
    const cancelLp = () => {
      if (lpTimer) { window.clearTimeout(lpTimer); lpTimer = 0; }
      lpStart = null;
    };
    termHost.addEventListener('touchstart', ev => {
      if (ev.touches.length !== 1) { cancelLp(); return; }
      const t = ev.touches[0];
      lpStart = { x: t.clientX, y: t.clientY };
      if (lpTimer) window.clearTimeout(lpTimer);
      lpTimer = window.setTimeout(() => {
        lpTimer = 0;
        if (lpStart) openCopyModal();
      }, 600);
    }, { passive: true });
    termHost.addEventListener('touchmove', ev => {
      if (!lpStart || !ev.touches.length) return;
      const t = ev.touches[0];
      if (Math.abs(t.clientX - lpStart.x) > 10 || Math.abs(t.clientY - lpStart.y) > 10) cancelLp();
    }, { passive: true });
    termHost.addEventListener('touchend', cancelLp, { passive: true });
    termHost.addEventListener('touchcancel', cancelLp, { passive: true });
    termHost.addEventListener('contextmenu', ev => {
      ev.preventDefault();
      openCopyModal();
    });
  }

  const fileInput = byId('kiFile');
  if (fileInput) {
    fileInput.addEventListener('change', () => {
      const file = fileInput.files && fileInput.files[0];
      if (!file) return;
      const reader = new FileReader();
      reader.onload = () => {
        const bytes = new Uint8Array(reader.result);
        let text = '';
        try { text = new TextDecoder('utf-8', { fatal: false }).decode(bytes); } catch (_) {}
        if (text.indexOf('-----BEGIN') >= 0) byId('kiContent').value = text;
        else byId('kiContent').value = bytesToB64(bytes);
        if (!byId('kiName').value.trim()) {
          byId('kiName').value = (file.name || '').replace(/\.[^.]+$/, '').slice(0, 48) || '导入的私钥';
        }
        notify('已读取私钥文件，请确认后点击「导入私钥」');
      };
      reader.readAsArrayBuffer(file);
    });
  }

  // 用户活动 → 刷新自动锁定计时
  ['pointerdown', 'keydown', 'touchstart', 'input'].forEach(name => {
    doc.addEventListener(name, markActivity, true);
  });

  // 窗口尺寸变化 → 适配终端
  let resizeTimer = 0;
  const onResize = () => {
    if (resizeTimer) return;
    resizeTimer = timer(() => { resizeTimer = 0; refreshActiveFit(); }, 120);
  };
  window.addEventListener('resize', onResize);
  if (window.visualViewport) window.visualViewport.addEventListener('resize', onResize);
}

// ---------------------------------------------------------------------
// 启动
// ---------------------------------------------------------------------
async function boot() {
  try { initShell(); } catch (exc) { showError('界面初始化异常：' + (exc.message || exc)); }
  try { bindEvents(); } catch (exc) { showError('事件绑定异常：' + (exc.message || exc)); }
  try { updateKeybarArmed(); } catch (_) {}
  try { updateFontButtons(); } catch (_) {}
  try {
    if (window.matchMedia && window.matchMedia('(pointer: coarse)').matches) toggleKeybar(true);
  } catch (_) {}
  token = loadToken();
  if (token) {
    try {
      const st = await api('auth_status', {});
      if (st.unlocked) {
        unlocked = true;
        cfg.idleLockMinutes = st.idleMinutes || 15;
        hideLockGate();
        await refreshAll();
      } else {
        token = '';
        storeToken('');
        showLockGate();
      }
    } catch (_) {
      token = '';
      storeToken('');
      showLockGate();
    }
  } else {
    showLockGate();
  }
  const tick = () => {
    if (!__alive) return;
    lockCheck();
    updateStrip();
    timer(tick, 15000);
  };
  timer(tick, 15000);
}

boot();

  return function unmountPlugin() {
    __alive = false;
    __timers.forEach(h => window.clearTimeout(h));
    __timers.clear();
    try { clearTimer(toastTimer); } catch (_) {}
    try {
      tabs.slice().forEach(t => {
        t.alive = false;
        try { api('disconnect', { sid: t.sid }, { timeout: 5000, keepLocked: true }).catch(() => {}); } catch (_) {}
        try { t.term.dispose(); } catch (_) {}
      });
      tabs = [];
    } catch (_) {}
    try { if (window.__XMHUB_ACTIVE_STOP__ === unmountPlugin) window.__XMHUB_ACTIVE_STOP__ = null; } catch (_) {}
  };
}
})();
