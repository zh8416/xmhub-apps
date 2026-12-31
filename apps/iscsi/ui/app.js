/* iSCSI Target 控制台 — 功能实现
 * 外观与交互完全基于上游 HyperGlass 设计系统（styles.css + theme-init.js），
 * 不携带任何自定义组件样式；外壳与视口算法对齐社区插件市场 / WebDAV 文件桥。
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
      realm.XiaomiNasPluginUI['iscsi'] = mountAdapter;
    } catch (_) {}
  }
  if (!document.querySelector('#marketView') && !document.querySelector('#managedPluginView') &&
      document.querySelector('meta[name="xmhub-ui-engine"]') &&
      document.querySelector('[data-workbench-root]')) {
    window.__XMHUB_ACTIVE_STOP__ = runPlugin(document, {});
  }


function runPlugin(mountRoot, ctx) {
const doc = mountRoot || document;
if (ctx && ctx.basePath) window.__XMHUB_BASE_PATH__ = ctx.basePath;
const byId = id => (typeof doc.getElementById === 'function' ? doc.getElementById(id) : doc.querySelector('#' + id));
const VERSION = '1.0.26';
const API_BASE = (() => {
  const raw = (ctx && ctx.basePath) || window.__MICRO_APP_PUBLIC_PATH__;
  if (raw) {
    const clean = String(raw).split(/[?#]/)[0].replace(/\/+$/, '') + '/';
    try { return new URL(clean, document.baseURI || window.location.href).href; }
    catch (_) { return clean; }
  }
  return document.baseURI;
})();

let toastTimer = null, busy = false;
let statusData = null, configData = null, draftTargets = null;
let targetsDirty = false, dirTarget = null, dirPath = '';
let lastAuditCount = 0;

const PAGE_SIZE = { status: 8, sessions: 8, audit: 10, targets: 5, dir: 20 };
const pageState = { status: 1, sessions: 1, audit: 1, targets: 1, dir: 1 };

/* ---------- 上游外壳通道与桌面视口高度算法 ---------- */

// 与上游 wv() 一致：识别桌面 micro-app / 手机 webview / 局域网直连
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

function channelLabel(mode) {
  if (mode === 'desktop_micro_app') return '小米桌面客户端';
  if (mode === 'mobile_app_webview') return '小米手机端';
  return '局域网直连';
}

function parentOf(node) {
  return node.assignedSlot || node.parentElement || (node.getRootNode && node.getRootNode().host) || null;
}

// 与上游 Rv() 一致：把祖先链最小可见边界换算成 --hg-desktop-viewport-height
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
  const schedule = () => {
    if (frame) return;
    frame = window.requestAnimationFrame(() => { frame = 0; apply(); });
  };
  apply();
  if (window.ResizeObserver) {
    const ro = new ResizeObserver(schedule);
    let n = parentOf(shell);
    for (let guard = 0; n && guard < 12; n = parentOf(n), guard++) {
      ro.observe(n);
      n.addEventListener('scroll', schedule, { passive: true });
    }
    ro.observe(shell);
  }
  window.addEventListener('resize', schedule);
  if (window.visualViewport) {
    window.visualViewport.addEventListener('resize', schedule);
    window.visualViewport.addEventListener('scroll', schedule);
  }
  window.setInterval(schedule, 800);
}

function initShellChrome() {
  // 与上游一致：仅非 PC 微应用通道、且市场路径为插件中心根路径时才显示返回按钮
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
  if (typeof initShellChrome === "function") initShellChrome(ctx);
  const shell = byId('iscsiAppShell');
  if (!shell) return;
  const mode = detectChannel();
  shell.setAttribute('data-host-channel', mode);
  // 与上游外壳一致：仅桌面微应用使用 .hg-desktop-scrollport 内部滚动容器；
  // 手机端 / 局域网直连直接把内容放在 .hg-app-shell 下，由页面原生滚动。
  const port = byId('iscsiScrollport');
  if (mode !== 'desktop_micro_app' && port) {
    const anchor = byId('toastHost') || null;
    while (port.firstChild) shell.insertBefore(port.firstChild, anchor);
    port.remove();
  }
  installViewport(shell, mode);
  const strip = byId('stripChannel');
  if (strip) strip.textContent = '通道：' + channelLabel(mode);
}

/* ---------- 通用工具（与上游图标、令牌一致） ---------- */

const __timers = new Set();
let __alive = true;
function timer(callback, delay) {
  if (!__alive) return 0;
  const h = window.setTimeout(() => { __timers.delete(h); if (__alive) callback(); }, delay);
  __timers.add(h);
  return h;
}
function clearTimer(handle) {
  if (handle) { window.clearTimeout(handle); __timers.delete(handle); }
}
function randomSuffix() {
  const bytes = new Uint8Array(4);
  if (window.crypto && window.crypto.getRandomValues) window.crypto.getRandomValues(bytes);
  else for (let i = 0; i < bytes.length; i++) bytes[i] = Math.floor(Math.random() * 256);
  return Array.prototype.map.call(bytes, b => ('0' + b.toString(16)).slice(-2)).join('');
}
function esc(text) {
  return String(text == null ? '' : text).replace(/[&<>"']/g, c => (
    {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
const ICONS = {
  folder: '<path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"></path>',
  server: '<rect x="2" y="3" width="20" height="7" rx="2"></rect><rect x="2" y="14" width="20" height="7" rx="2"></rect><line x1="6" y1="6.5" x2="6.01" y2="6.5"></line><line x1="6" y1="17.5" x2="6.01" y2="17.5"></line>',
  check: '<polyline points="20 6 9 17 4 12"></polyline>',
  clock: '<circle cx="12" cy="12" r="10"></circle><polyline points="12 6 12 12 16 14"></polyline>',
  alert: '<path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"></path><line x1="12" y1="9" x2="12" y2="13"></line><line x1="12" y1="17" x2="12.01" y2="17"></line>',
  link: '<path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"></path><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"></path>',
  disk: '<circle cx="12" cy="12" r="10"></circle><circle cx="12" cy="12" r="3"></circle>',
  trash: '<polyline points="3 6 5 6 21 6"></polyline><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path>',
  plus: '<line x1="12" y1="5" x2="12" y2="19"></line><line x1="5" y1="12" x2="19" y2="12"></line>',
  chevron: '<polyline points="15 18 9 12 15 6"></polyline>',
  unlock: '<rect x="3" y="11" width="18" height="11" rx="2" ry="2"></rect><path d="M7 11V7a5 5 0 0 1 9.9-1"></path>',
};
function icon(name, size) {
  return '<svg width="' + (size || 15) + '" height="' + (size || 15) +
    '" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
    (ICONS[name] || ICONS.disk) + '</svg>';
}
function pill(text, tone) {
  const cls = tone === 'ok' ? 'hg-pill-ok'
    : tone === 'warn' ? 'hg-pill-warn'
    : tone === 'danger' ? 'hg-pill-danger'
    : tone === 'system' ? 'hg-pill-system' : 'hg-pill-neutral';
  return '<span class="hg-dm-status-pill ' + cls + '">' + esc(text) + '</span>';
}
function infoRow(label, value) {
  return '<div class="hg-plugin-info-row"><span>' + esc(label) + '</span><span>' + value + '</span></div>';
}
function pagerHtml(key, total) {
  const size = PAGE_SIZE[key] || 10;
  const pages = Math.max(1, Math.ceil(total / size));
  if (pageState[key] > pages) pageState[key] = pages;
  const cur = pageState[key];
  return '<div class="hg-wb-toolbar" data-pager="' + key + '"><span class="hg-field-hint hg-tabular-nums">第 ' +
    cur + ' / ' + pages + ' 页 · 共 ' + total + ' 条</span><div class="hg-wb-actions">' +
    '<button type="button" class="hg-btn hg-btn-glass hg-btn-sm pager-prev"' + (cur <= 1 ? ' disabled' : '') + '>上一页</button>' +
    '<button type="button" class="hg-btn hg-btn-glass hg-btn-sm pager-next"' + (cur >= pages ? ' disabled' : '') + '>下一页</button>' +
    '</div></div>';
}
function pageSlice(key, items) {
  const size = PAGE_SIZE[key] || 10;
  const pages = Math.max(1, Math.ceil(items.length / size));
  if (pageState[key] > pages) pageState[key] = pages;
  if (pageState[key] < 1) pageState[key] = 1;
  const start = (pageState[key] - 1) * size;
  return items.slice(start, start + size);
}

async function api(action, data) {
  const controller = new AbortController();
  const guard = timer(() => controller.abort(), 60000);
  try {
    const options = { method: 'POST', credentials: 'include', cache: 'no-store',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data || {}),
      signal: controller.signal };
    const response = await fetch(new URL('api/' + action, API_BASE), options);
    const raw = await response.text();
    let result;
    try { result = JSON.parse(raw); }
    catch (_) { throw new Error(raw.trim().startsWith('<')
      ? '接口返回了网页，请重新打开插件刷新客户端授权。'
      : '设备返回的数据格式异常，请稍后刷新。'); }
    if (!response.ok || !result.ok) throw new Error(result.error || '操作失败');
    return result;
  } finally { clearTimer(guard); }
}

function notify(message, error) {
  clearTimer(toastTimer);
  const host = byId('toastHost');
  const toast = byId('toast');
  toast.querySelector('.hg-toast-text').textContent = message;
  toast.className = 'hg-toast-banner ' + (error ? 'hg-modal-warn-box is-entering' : 'hg-modal-info-box is-entering');
  host.hidden = false;
  toastTimer = timer(() => { host.hidden = true; }, error ? 12000 : 6000);
}
function showError(message, target) {
  const box = byId(target || 'error');
  if (box) { box.textContent = message; box.hidden = false; }
  notify(message, true);
}
function clearError() {
  byId('error').hidden = true;
  const te = byId('targetError');
  if (te) te.hidden = true;
}
function setBusy(on) {
  busy = on;
  doc.querySelectorAll('button').forEach(b => { b.disabled = on; });
}
function field(label, input, hint) {
  return '<div><label class="hg-field-label">' + esc(label) + '</label>' + input +
    (hint ? '<div class="hg-field-hint">' + esc(hint) + '</div>' : '') + '</div>';
}
function switchRow(label, hint, className, checked) {
  return '<label class="hg-check-label">' +
    '<input type="checkbox" class="hg-check-input ' + className + '"' + (checked ? ' checked' : '') + '>' +
    '<span class="hg-check-box" aria-hidden="true"></span>' +
    '<span class="hg-check-copy"><strong>' + esc(label) + '</strong>' +
    (hint ? '<div class="hg-field-hint">' + esc(hint) + '</div>' : '') + '</span></label>';
}
function scroller() {
  return doc.querySelector('.hg-desktop-scrollport');
}
function resetScroll() {
  const box = scroller();
  if (box) box.scrollTop = 0;
  else if (window.scrollTo) window.scrollTo(0, 0);
}

/* ---------- 状态页 ---------- */

function renderStatus() {
  const state = statusData && statusData.state;
  const limits = (statusData && statusData.limits) || {};
  const svc = (state && state.service) || {};
  const targets = (state && state.targets) || [];
  const luncount = targets.reduce((n, t) => n + ((t.luns || []).length), 0);
  const sess = targets.reduce((n, t) => n + (t.sessions || 0), 0);
  const enabled = !!(configData && configData.global && configData.global.enabled);

  byId('stGlobal').className = 'hg-dm-status-pill ' + (enabled ? 'hg-pill-ok' : 'hg-pill-neutral');
  byId('stGlobal').textContent = enabled ? '已启用' : '已关闭';
  byId('stripPort').textContent = '连接端口：' + (limits.port || 3260);
  byId('stripState').textContent = '状态：' + (svc.active ? '运行中' : '已停止');

  const metrics = [
    ['iSCSI 服务', pill(svc.active ? '运行中' : '已停止', svc.active ? 'ok' : 'warn')],
    ['服务端口（固定）', '<span class="hg-tabular-nums">' + esc(limits.port || 3260) + '</span>'],
    ['IO 线程', '<span class="hg-tabular-nums">' + (svc.ioThreads != null ? esc(svc.ioThreads) : '—') + '</span>'],
    ['Target 数', '<span class="hg-tabular-nums">' + targets.length + '</span>'],
    ['LUN 数', '<span class="hg-tabular-nums">' + luncount + '</span>'],
    ['在线会话', '<span class="hg-tabular-nums">' + sess + '</span>'],
    ['生效配置版本', '<span class="hg-tabular-nums">' + esc(state ? state.appliedRevision : '—') + '</span>'],
    ['上次应用', esc(state ? (state.appliedAt || '—') : '—')],
  ];
  byId('stMetrics').innerHTML = metrics.map(m => infoRow(m[0], m[1])).join('');

  const rows = pageSlice('status', targets).map(t =>
    '<div class="hg-plugin-info-row"><div class="hg-plugin-head-meta"><strong>' + esc(t.name) + '</strong>' +
    '<div class="hg-plugin-kicker hg-tabular-nums">TID ' + esc(t.tid) + ' · ' + esc(t.iqn) + '</div></div>' +
    '<div class="hg-wb-actions">' + pill(t.enabled ? '启用' : '停用', !!t.enabled) +
    '<span class="hg-field-hint hg-tabular-nums">' + (t.luns || []).length + ' LUN · ' + (t.sessions || 0) + ' 会话</span></div></div>');
  byId('stTargetRows').innerHTML = rows.length
    ? rows.join('') : '<p class="hg-field-hint">暂无 Target，请在「Target 管理」添加</p>';
  byId('stTargetPager').innerHTML = targets.length > PAGE_SIZE.status ? pagerHtml('status', targets.length) : '';

  const pending = byId('pending');
  if (statusData && statusData.pending) {
    pending.textContent = '已保存，正在生效…';
    pending.hidden = false;
  } else pending.hidden = true;
  if (statusData && statusData.errors && statusData.errors.length) {
    showError('应用错误：' + statusData.errors.join('；'));
  }
  if (configData) {
    byId('cfgEnabled').checked = !!configData.global.enabled;
    byId('cfgThreads').value = configData.global.ioThreads || 4;
    const cp = byId('cfgGlobalPill');
    cp.className = 'hg-dm-status-pill ' + (enabled ? 'hg-pill-ok' : 'hg-pill-neutral');
    cp.textContent = enabled ? '已启用' : '已关闭';
  }
}

function renderSessions() {
  const state = statusData && statusData.state;
  const nexus = (state && state.nexus) || [];
  if (!nexus.length) {
    byId('sessionRows').innerHTML = '<p class="hg-field-hint">当前没有电脑连接</p>';
    return;
  }
  const targets = (state && state.targets) || [];
  const nameOf = iqn => {
    const hit = targets.filter(t => t.iqn === iqn)[0];
    return hit ? hit.name : '—';
  };
  const rows = pageSlice('sessions', nexus).map(n => {
    const canKick = Number.isInteger(n.tid) && Number.isInteger(n.sid);
    return '<div class="hg-plugin-info-row"><div class="hg-plugin-head-meta"><strong>' + esc(nameOf(n.target)) + '</strong>' +
      '<div class="hg-plugin-kicker">' + esc(n.initiator) + '</div></div><div class="hg-wb-actions">' +
      '<span class="hg-field-hint hg-tabular-nums">' + esc(n.ip) + ' · SID ' + (canKick ? esc(n.sid) : '—') + '</span>' +
      (canKick ? '<button type="button" class="hg-btn hg-btn-glass hg-btn-sm session-kick" data-tid="' + n.tid +
        '" data-sid="' + n.sid + '">' + icon('unlock', 14) + '断开会话</button>' : '') +
      '</div></div>';
  });
  byId('sessionRows').innerHTML = rows.join('') +
    (nexus.length > PAGE_SIZE.sessions ? pagerHtml('sessions', nexus.length) : '');
}

async function disconnectSession(tid, sid) {
  if (!window.confirm('确定断开这个会话？这台电脑会立即失去磁盘连接，未写入数据可能丢失。')) return;
  const requestId = 'kick-' + Date.now() + '-' + Math.floor(Math.random() * 100000);
  try {
    setBusy(true);
    await api('disconnect_session', { tid: tid, sid: sid, requestId: requestId });
    notify('已提交断开请求，请稍候…');
    for (let i = 0; i < 20; i++) {
      await new Promise(resolve => timer(resolve, 1500));
      statusData = await api('status');
      const result = statusData.state && statusData.state.commandResult;
      if (result && result.requestId === requestId) {
        notify(result.message, !result.ok);
        renderStatus(); renderSessions();
        return;
      }
    }
    notify('已提交，但暂未确认结果，请稍后点「刷新会话」', true);
  } catch (e) { showError(e.message); }
  finally { setBusy(false); }
}

/* ---------- Target 管理 ---------- */

function lunCardHtml(lun, li) {
  const pool = (configData && configData.defaultPool) || lun.pool || 'pool0';
  return '<section class="hg-dm-panel wd-lun" data-lun="' + li + '">' +
    '<div class="hg-dm-panel-head"><div class="hg-dm-panel-title-wrap">' +
    '<span class="hg-dm-section-icon">' + icon('disk', 18) + '</span>' +
    '<div><h3 class="hg-dm-panel-title">LUN ' + (li + 1) + '</h3><p class="hg-plugin-kicker">磁盘镜像</p></div></div>' +
    '<button type="button" class="hg-btn hg-btn-glass hg-btn-sm lun-remove">' + icon('trash', 14) + '移除</button></div>' +
    '<div class="hg-wb-grid-2">' +
      field('硬盘名称', '<input type="text" class="hg-input lun-name" value="' + esc(lun.name || '') + '" placeholder="如 disk01" maxlength="32">') +
      field('容量（GB）', '<input type="number" class="hg-input hg-tabular-nums lun-size" min="1" max="16384" step="1" value="' + esc(lun.sizeGB || 10) + '">') +
      field('存储池', '<input type="text" class="hg-input lun-pool" value="' + esc(pool) + '" readonly aria-readonly="true">', '本机固定为 pool0') +
      '<div><label class="hg-field-label">磁盘目录</label><div class="hg-folder-new-row">' +
        '<input type="text" class="hg-input lun-dir" value="' + esc(lun.dir || 'data/ISCSI') + '" maxlength="255" readonly aria-readonly="true">' +
        '<button type="button" class="hg-btn hg-btn-glass dir-pick">' + icon('folder', 14) + '浏览…</button>' +
      '</div><div class="hg-field-hint">在你自己的数据盘中选择文件夹</div></div>' +
    '</div></section>';
}

function targetCardHtml(t, idx) {
  const chap = !!t.chapEnabled;
  const acl = t.aclMode === 'custom';
  const luns = (t.luns || []).map((l, li) => lunCardHtml(l, li)).join('');
  return '<section class="hg-dm-panel target-card" data-idx="' + idx + '">' +
    '<div class="hg-dm-panel-head"><div class="hg-dm-panel-title-wrap">' +
    '<span class="hg-dm-section-icon">' + icon('server', 18) + '</span>' +
    '<div><h2 class="hg-dm-panel-title">Target #' + (idx + 1) + '</h2>' +
    '<p class="hg-plugin-kicker">一个 Target 可挂载多个 LUN，供客户端独立发现与连接</p></div></div>' +
    '<button type="button" class="hg-btn hg-btn-glass hg-btn-sm target-remove">' + icon('trash', 14) + '删除此 Target</button></div>' +
    '<div class="hg-wb-grid-2">' +
      field('名称', '<input type="text" class="hg-input t-name" value="' + esc(t.name || '') + '" maxlength="32" placeholder="如 storage">') +
      field('编号（1-64，不可重复）', '<input type="number" class="hg-input hg-tabular-nums t-tid" min="1" max="64" step="1" value="' + esc(t.tid || (idx + 1)) + '">') +
      '<div style="grid-column:1/-1">' +
        field('识别码（IQN）', '<input type="text" class="hg-input t-iqn" value="' + esc(t.iqn || '') + '" placeholder="iqn.YYYY-MM.local.<主机名>:<账号>:<名称>-<随机后缀>">') +
      '</div>' +
    '</div>' +
    '<div class="hg-plugin-info-list">' +
      switchRow('启用这块网络硬盘', '停用后电脑将无法连接，硬盘里的文件会保留。', 't-enabled', t.enabled !== false) +
      switchRow('连接时要求输入密码', '开启后，电脑连接时需要填写用户名和密码（12-16 位字母或数字）。', 't-chap', chap) +
      '<div class="chap-fields"' + (chap ? '' : ' hidden') + '><div class="hg-wb-grid-2">' +
        field('用户名', '<input type="text" class="hg-input t-chapuser" value="' + esc(t.chapUser || '') + '" maxlength="32">') +
        field('密码（12-16 位字母或数字）', '<input type="text" class="hg-input t-chapsecret" value="' + esc(t.chapSecret || '') + '" maxlength="16" autocomplete="off">') +
      '</div></div>' +
    '</div>' +
    '<div class="hg-wb-grid-2">' +
      '<div><label class="hg-field-label">允许范围</label>' +
        '<select class="hg-input t-aclmode"><option value="all"' + (!acl ? ' selected' : '') + '>允许所有主机</option>' +
        '<option value="custom"' + (acl ? ' selected' : '') + '>仅允许的 Initiator</option></select>' +
        '<div class="hg-field-hint">决定哪些客户端可以连接此 Target</div></div>' +
      '<div class="acl-fields"' + (acl ? '' : ' hidden') + '>' +
        field('允许连接的电脑标识（每行一个）',
          '<textarea class="hg-textarea t-acl" rows="3" placeholder="iqn.1991-05.com.microsoft:pc1">' + esc((t.acl || []).join('\n')) + '</textarea>') +
      '</div>' +
    '</div>' +
    '<div class="hg-wb-toolbar"><div class="hg-plugin-kicker">LUN 列表 · 每个 LUN 是一块独立磁盘镜像</div>' +
      '<button type="button" class="hg-btn hg-btn-glass hg-btn-sm lun-add">' + icon('plus', 14) + '添加 LUN</button></div>' +
    '<div class="hg-workbench-stack wd-luns">' + (luns || '<p class="hg-field-hint lun-empty">尚无 LUN</p>') + '</div>' +
  '</section>';
}

function collectCard(card) {
  const luns = [];
  card.querySelectorAll('.wd-lun').forEach((lun, i) => {
    luns.push({
      lun: i + 1,
      name: lun.querySelector('.lun-name').value.trim(),
      sizeGB: parseInt(lun.querySelector('.lun-size').value, 10),
      pool: lun.querySelector('.lun-pool').value.trim() || 'pool0',
      dir: lun.querySelector('.lun-dir').value.trim() || 'data/ISCSI',
    });
  });
  const chap = card.querySelector('.t-chap').checked;
  return {
    tid: parseInt(card.querySelector('.t-tid').value, 10),
    name: card.querySelector('.t-name').value.trim(),
    iqn: card.querySelector('.t-iqn').value.trim(),
    enabled: card.querySelector('.t-enabled').checked,
    chapEnabled: chap,
    chapUser: chap ? card.querySelector('.t-chapuser').value.trim() : '',
    chapSecret: chap ? card.querySelector('.t-chapsecret').value.trim() : '',
    aclMode: card.querySelector('.t-aclmode').value,
    acl: card.querySelector('.t-acl').value.split('\n').map(s => s.trim()).filter(Boolean),
    luns: luns,
  };
}
function syncDraftFromDom() {
  if (!Array.isArray(draftTargets)) return;
  doc.querySelectorAll('#targetEditor .target-card').forEach(card => {
    const idx = parseInt(card.dataset.idx, 10);
    if (Number.isInteger(idx) && draftTargets[idx]) draftTargets[idx] = collectCard(card);
  });
}
function collectTargets() {
  syncDraftFromDom();
  return Array.isArray(draftTargets) ? draftTargets : [];
}

function renderTargets() {
  const editor = byId('targetEditor');
  const all = Array.isArray(draftTargets) ? draftTargets : [];
  if (!all.length) {
    editor.innerHTML = '<section class="hg-state-panel">还没有网络硬盘。点击上方「+ 添加 Target」开始。</section>';
    return;
  }
  const size = PAGE_SIZE.targets;
  const start = (pageState.targets - 1) * size;
  const slice = all.slice(start, start + size);
  editor.innerHTML = slice.map((t, i) => targetCardHtml(t, start + i)).join('') +
    (all.length > size ? pagerHtml('targets', all.length) : '');
  editor.querySelectorAll('.target-card').forEach(card => {
    const idx = parseInt(card.dataset.idx, 10);
    const touch = () => { targetsDirty = true; syncDraftFromDom(); };
    const chap = card.querySelector('.t-chap');
    chap.addEventListener('change', () => { card.querySelector('.chap-fields').hidden = !chap.checked; touch(); });
    const aclMode = card.querySelector('.t-aclmode');
    aclMode.addEventListener('change', () => { card.querySelector('.acl-fields').hidden = aclMode.value !== 'custom'; touch(); });
    card.querySelectorAll('input, select, textarea').forEach(el => {
      el.addEventListener('input', touch);
      el.addEventListener('change', touch);
    });
    card.querySelector('.t-name').addEventListener('change', () => {
      const name = card.querySelector('.t-name').value.trim();
      const iqnField = card.querySelector('.t-iqn');
      const suggest = (configData && configData.suggestIqn) || 'iqn.local.nas:target';
      if (name && (!iqnField.value || iqnField.dataset.auto !== '0')) {
        const safeName = name.replace(/[^A-Za-z0-9_-]/g, '') || 'target';
        iqnField.value = suggest + ':' + safeName + '-' + randomSuffix();
        iqnField.dataset.auto = '1';
        touch();
      }
    });
    card.querySelector('.target-remove').addEventListener('click', () => {
      syncDraftFromDom();
      if (Number.isInteger(idx) && draftTargets[idx]) draftTargets.splice(idx, 1);
      targetsDirty = true;
      renderTargets();
    });
    card.querySelector('.lun-add').addEventListener('click', () => {
      syncDraftFromDom();
      const t = draftTargets[idx];
      if (!t) return;
      if (!Array.isArray(t.luns)) t.luns = [];
      t.luns.push({ lun: t.luns.length + 1, name: '', sizeGB: 10,
        pool: (configData && configData.defaultPool) || 'pool0', dir: 'data/ISCSI' });
      targetsDirty = true;
      renderTargets();
    });
    card.querySelectorAll('.lun-remove').forEach(button => {
      button.addEventListener('click', () => {
        syncDraftFromDom();
        const t = draftTargets[idx];
        if (!t) return;
        const lunEl = button.closest('.wd-lun');
        const box = lunEl && lunEl.parentNode;
        const li = box ? Array.prototype.indexOf.call(box.querySelectorAll('.wd-lun'), lunEl) : -1;
        if (Array.isArray(t.luns) && li >= 0) t.luns.splice(li, 1);
        targetsDirty = true;
        renderTargets();
      });
    });
    card.querySelectorAll('.dir-pick').forEach(button => {
      button.addEventListener('click', () => openDirPicker(button.parentNode.querySelector('.lun-dir')));
    });
  });
}

/* ---------- 数据加载与保存 ---------- */

async function loadAll() {
  setBusy(true);
  try {
    statusData = await api('status');
    const cfg = await api('get_config');
    configData = cfg.config || {};
    configData.suggestIqn = cfg.suggestIqn;
    configData.defaultPool = cfg.defaultPool;
    draftTargets = JSON.parse(JSON.stringify(configData.targets || []));
    pageState.targets = 1;
    targetsDirty = false;
    renderStatus();
    renderTargets();
    renderSessions();
    clearError();
  } catch (e) { showError('加载失败：' + e.message); }
  finally { setBusy(false); }
}

async function saveTargets() {
  const te = byId('targetError');
  try {
    clearError();
    setBusy(true);
    const payload = {
      global: { enabled: byId('cfgEnabled').checked, ioThreads: parseInt(byId('cfgThreads').value, 10) || 4 },
      targets: collectTargets(),
    };
    const r = await api('save_config', payload);
    const box = byId('targetSaveResult');
    box.textContent = r.message || '已保存';
    box.hidden = false;
    notify(r.message || '已保存并生效');
    await loadAll();
  } catch (e) { showError(e.message, 'targetError'); }
  finally { setBusy(false); }
}

async function saveSettings() {
  try {
    clearError();
    setBusy(true);
    const payload = {
      global: { enabled: byId('cfgEnabled').checked, ioThreads: parseInt(byId('cfgThreads').value, 10) || 4 },
      targets: collectTargets(),
    };
    const r = await api('save_config', payload);
    notify(r.message || '已保存');
    await loadAll();
  } catch (e) { showError(e.message); }
  finally { setBusy(false); }
}

async function resetConfig() {
  if (!window.confirm('确定恢复默认？将停用全部 Target（LUN 文件保留）。')) return;
  try {
    setBusy(true);
    const r = await api('reset_config');
    notify(r.message || '已恢复默认');
    await loadAll();
  } catch (e) { showError(e.message); }
  finally { setBusy(false); }
}

async function loadAudit() {
  try {
    const r = await api('audit');
    const items = r.entries || [];
    lastAuditCount = items.length;
    byId('auditRows').innerHTML = items.length
      ? pageSlice('audit', items).map(e => {
          const ok = /^(ok|已提交|成功|完成)$/i.test(String(e.result || '').trim());
          return '<div class="hg-plugin-info-row"><span class="hg-field-hint hg-tabular-nums">' + esc(e.at) + '</span>' +
            '<span>' + esc(e.action) + ' · ' + esc(e.summary) + '</span>' +
            pill(e.result, ok ? 'ok' : 'warn') + '</div>';
        }).join('') +
          (items.length > PAGE_SIZE.audit ? pagerHtml('audit', items.length) : '')
      : '<p class="hg-field-hint">暂无操作记录</p>';
  } catch (e) { showError(e.message); }
}

async function showCapabilities() {
  try {
    const r = await api('capabilities');
    const l = r.limits || {};
    const rows = [
      ['连接端口', (l.port || 3260) + (l.portFixed ? '（固定）' : '')],
      ['性能档位范围', (l.ioThreadsRange || []).join(' - ')],
      ['编号范围', (l.tidRange || []).join(' - ')],
      ['单块硬盘最大容量', (l.sizeRangeGB || []).join(' - ') + ' GB'],
    ];
    byId('capResult').innerHTML = rows.map(x => infoRow(x[0], esc(x[1]))).join('') +
      '<p class="hg-field-hint">以上为当前设备支持的范围；保存设置后会立即生效。</p>';
  } catch (e) { showError(e.message); }
}

/* ---------- 目录选择弹窗 ---------- */

function openDialog(el) { el.hidden = false; }
function closeDialog(el) { el.hidden = true; }

async function loadDirPicker() {
  const dialog = byId('dirPicker');
  try {
    const result = await api('browse_dir', { path: dirPath });
    dirPath = result.path || '';
    byId('dirCurrent').textContent = dirPath
      ? '/nas/' + ((configData && configData.defaultPool) || 'pool0') + '/' +
        ((statusData && statusData.account) || '') + '/' + dirPath
      : '数据目录（根）';
    byId('dirUp').disabled = !dirPath;
    byId('dirSelect').disabled = !dirPath;
    const entries = result.entries || [];
    byId('dirEntries').innerHTML = entries.length
      ? pageSlice('dir', entries).map(e =>
          '<button type="button" class="hg-folder-tree-item wd-dir-entry" data-path="' + esc(e.path) + '">' +
          '<span class="hg-folder-tree-main">' + icon('folder', 16) + esc(e.name) + '</span>' +
          '<span class="hg-picker-chevron">' + icon('chevron', 15) + '</span></button>').join('') +
          (entries.length > PAGE_SIZE.dir ? pagerHtml('dir', entries.length) : '')
      : '<p class="hg-field-hint">该目录暂时没有可选的子文件夹，可直接选中当前目录或新建一个。</p>';
  } catch (e) { showError(e.message); }
}
function openDirPicker(input) {
  dirTarget = input;
  dirPath = input.value || '';
  openDialog(byId('dirPicker'));
  loadDirPicker();
}
function bindDirPicker() {
  const dialog = byId('dirPicker');
  byId('dirCancel').addEventListener('click', () => closeDialog(dialog));
  dialog.querySelector('[data-dir-close]').addEventListener('click', () => closeDialog(dialog));
  dialog.addEventListener('click', event => { if (event.target === dialog) closeDialog(dialog); });
  byId('dirUp').addEventListener('click', () => {
    dirPath = dirPath.includes('/') ? dirPath.slice(0, dirPath.lastIndexOf('/')) : '';
    pageState.dir = 1;
    loadDirPicker();
  });
  byId('dirEntries').addEventListener('click', event => {
    const item = event.target && event.target.closest && event.target.closest('.wd-dir-entry');
    if (item) { dirPath = item.dataset.path || ''; pageState.dir = 1; loadDirPicker(); }
  });
  byId('dirSelect').addEventListener('click', () => {
    if (!dirTarget) return;
    dirTarget.value = dirPath;
    targetsDirty = true;
    closeDialog(dialog);
    notify('已选择目录：' + (dirPath || '数据目录（根）'));
  });
  byId('dirMkdir').addEventListener('click', async () => {
    const fieldEl = byId('dirNewName');
    const name = fieldEl.value.trim();
    if (!name) { notify('请先填写文件夹名称', true); return; }
    try {
      const result = await api('mkdir_dir', { path: dirPath, name: name });
      fieldEl.value = '';
      notify(result.message || '文件夹已创建');
      await loadDirPicker();
    } catch (e) { showError(e.message); }
  });
}

/* ---------- 页签与分页 ---------- */

function switchPage(page) {
  syncDraftFromDom();
  doc.querySelectorAll('.hg-segmented-btn').forEach(t => {
    const active = t.dataset.page === page;
    t.classList.toggle('is-active', active);
    if (active) t.setAttribute('aria-current', 'page'); else t.removeAttribute('aria-current');
  });
  doc.querySelectorAll('.page').forEach(p => {
    const active = p.id === 'page-' + page;
    p.classList.toggle('is-active', active);
    p.hidden = !active;
  });
  resetScroll();
  if (page === 'sessions') renderSessions();
  if (page === 'audit') loadAudit();
  if (page === 'about') showCapabilities();
}

function bindPagers() {
  doc.addEventListener('click', event => {
    const btn = event.target && event.target.closest && event.target.closest('.pager-prev, .pager-next');
    if (!btn || btn.disabled) return;
    const toolbar = btn.closest('.hg-wb-toolbar');
    const key = toolbar && toolbar.dataset.pager;
    if (!key || !PAGE_SIZE[key]) return;
    const total = key === 'status' ? ((statusData && statusData.state && statusData.state.targets) || []).length
      : key === 'sessions' ? ((statusData && statusData.state && statusData.state.nexus) || []).length
      : key === 'audit' ? (lastAuditCount || 0)
      : key === 'targets' ? (draftTargets || []).length
      : 0;
    const pages = Math.max(1, Math.ceil(total / PAGE_SIZE[key]));
    const delta = btn.classList.contains('pager-prev') ? -1 : 1;
    const next = Math.min(pages, Math.max(1, (pageState[key] || 1) + delta));
    if (next === pageState[key]) return;
    if (key === 'targets') syncDraftFromDom();
    pageState[key] = next;
    if (key === 'status') renderStatus();
    else if (key === 'sessions') renderSessions();
    else if (key === 'audit') loadAudit();
    else if (key === 'targets') renderTargets();
    else if (key === 'dir') loadDirPicker();
  });
}

function bind() {
  byId('refresh').addEventListener('click', loadAll);
  doc.querySelectorAll('.hg-segmented-btn').forEach(t => t.addEventListener('click', () => switchPage(t.dataset.page)));
  bindPagers();
  byId('addTarget').addEventListener('click', () => {
    syncDraftFromDom();
    const list = Array.isArray(draftTargets) ? draftTargets : [];
    const used = list.map(t => t.tid);
    let tid = 1; while (used.indexOf(tid) >= 0) tid++;
    const cfg = configData || {};
    const t = { tid: tid, name: 'target' + tid,
      iqn: (cfg.suggestIqn || 'iqn.local.nas:target') + ':target' + tid + '-' + randomSuffix(),
      enabled: true, chapEnabled: false, chapUser: '', chapSecret: '',
      aclMode: 'all', acl: [],
      luns: [{ lun: 1, name: 'disk' + tid, sizeGB: 10, pool: cfg.defaultPool || 'pool0', dir: 'data/ISCSI' }] };
    draftTargets = list.concat([t]);
    pageState.targets = Math.ceil(draftTargets.length / PAGE_SIZE.targets);
    renderTargets();
    targetsDirty = true;
    notify('已添加 Target，请检查 IQN 与 LUN 后保存');
  });
  byId('reloadTargets').addEventListener('click', loadAll);
  byId('saveTargets').addEventListener('click', saveTargets);
  byId('saveSettings').addEventListener('click', saveSettings);
  byId('resetConfig').addEventListener('click', resetConfig);
  byId('loadAudit').addEventListener('click', loadAudit);
  byId('showCapabilities').addEventListener('click', showCapabilities);
  byId('refreshSessions').addEventListener('click', async () => {
    try { statusData = await api('status'); renderSessions(); }
    catch (e) { showError(e.message); }
  });
  byId('sessionRows').addEventListener('click', event => {
    const button = event.target && event.target.closest && event.target.closest('.session-kick');
    if (button) disconnectSession(parseInt(button.dataset.tid, 10), parseInt(button.dataset.sid, 10));
  });
  byId('pluginVersion').textContent = '插件版本 ' + VERSION + ' · iSCSI Target 控制台';
}

initShell();
bind();
bindDirPicker();
loadAll();

  return function unmountPlugin() {
    __alive = false;
    __timers.forEach(h => window.clearTimeout(h));
    __timers.clear();
    try { clearTimer(toastTimer); } catch (_) {}
    try { if (typeof pollTimer !== 'undefined') clearTimer(pollTimer); } catch (_) {}
    try { if (typeof previewPollTimer !== 'undefined') clearTimer(previewPollTimer); } catch (_) {}
    try { if (typeof stopPlugin === 'function') stopPlugin(); } catch (_) {}
  };
}

})();
