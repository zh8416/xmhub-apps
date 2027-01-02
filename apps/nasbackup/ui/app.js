/* 多版本备份 —— 类群晖 Hyper Backup 管理界面（GPL-3.0-or-later）
 * 外观与交互沿用 HyperGlass 设计系统。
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
      realm.XiaomiNasPluginUI['nasbackup'] = mountAdapter;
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
const API_BASE = (() => {
  const raw = (ctx && ctx.basePath) || window.__MICRO_APP_PUBLIC_PATH__;
  if (raw) {
    const clean = String(raw).split(/[?#]/)[0].replace(/\/+$/, '') + '/';
    try { return new URL(clean, document.baseURI || window.location.href).href; }
    catch (_) { return clean; }
  }
  return document.baseURI;
})();
let toastTimer = null, statusData = null, logData = [];
let editingId = '', pickerFieldId = '', pickerRef = 'NAS:/';
let locationMode = 'local', pickerMode = 'local';
const LOCATION_LABEL = { local: '本地', webdav: 'WebDAV', rsync: 'rsync' };
const LOCATION_TONE = { local: 'neutral', webdav: 'ok', rsync: 'system' };
let confirmCallback = null, pollTimer = null;
let browseTask = '', browseVersion = '', browseData = null;
let expanded = new Set(), allDirPaths = [];
let selected = new Set(), restoreWhole = false, restoreTarget = '';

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
  window.addEventListener('resize', schedule, { passive: true });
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
  const shell = byId('nasbackupAppShell');
  if (!shell) return;
  const mode = detectChannel();
  shell.setAttribute('data-host-channel', mode);
  const port = byId('nasbackupScrollport');
  if (mode !== 'desktop_micro_app' && port) {
    const anchor = byId('toastHost');
    if (anchor && anchor.parentNode) shell.appendChild(anchor);
    while (port.firstChild) shell.insertBefore(port.firstChild, anchor);
    port.remove();
  }
  installViewport(shell, mode);
}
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
function esc(value) {
  return String(value == null ? '' : value).replace(/[&<>"']/g, ch => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[ch]));
}
function fmtTime(ts) {
  if (!ts) return '—';
  const d = new Date(Number(ts) > 1e12 ? Number(ts) : Number(ts) * 1000);
  if (isNaN(d.getTime())) return '—';
  const p = n => String(n).padStart(2, '0');
  return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' +
    p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
}
function fmtSize(num) {
  let val = Number(num || 0);
  if (!isFinite(val) || val < 0) return '0 B';
  for (const unit of ['B', 'KB', 'MB', 'GB', 'TB']) {
    if (val < 1024 || unit === 'TB') return (val < 10 ? val.toFixed(1) : Math.round(val)) + ' ' + unit;
    val /= 1024;
  }
  return '0 B';
}
function pill(text, tone) {
  return '<span class="hg-dm-status-pill hg-pill-' + esc(tone || 'neutral') + '">' + esc(text) + '</span>';
}
function tag(text) { return '<span class="nb-tag">' + esc(text) + '</span>'; }
function infoRow(k, v) {
  return '<div class="nb-row"><span class="nb-row-k">' + esc(k) + '</span><span class="nb-row-v">' + v + '</span></div>';
}
function showError(message) {
  const el = byId('error');
  if (!el) return;
  if (message) { el.textContent = message; el.hidden = false; }
  else el.hidden = true;
}
function notify(message, error) {
  clearTimer(toastTimer);
  const host = byId('toastHost');
  const toast = byId('toast');
  toast.querySelector('.hg-toast-text').textContent = message;
  toast.className = 'hg-toast-banner ' + (error ? 'hg-modal-warn-box is-entering' : 'hg-modal-info-box is-entering');
  host.hidden = false;
  toastTimer = timer(() => { host.hidden = true; }, error ? 9000 : 5000);
}
async function api(action, data) {
  const controller = new AbortController();
  const guard = timer(() => controller.abort(), 120000);
  try {
    const response = await fetch(new URL('api/' + action, API_BASE), {
      method: 'POST', credentials: 'include', cache: 'no-store',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data || {}), signal: controller.signal,
    });
    const raw = await response.text();
    let result;
    try { result = JSON.parse(raw); }
    catch (_) { throw new Error(raw.trim().startsWith('<')
      ? '接口返回了网页，请重新打开插件刷新客户端授权。'
      : '设备返回的数据格式异常，请稍后刷新。'); }
    if (!response.ok || !result.ok) throw new Error(result.error || '操作失败');
    return result;
  } catch (exc) {
    if (exc.name === 'AbortError') throw new Error('请求超时，请稍后重试');
    throw exc;
  } finally { clearTimer(guard); }
}
async function apiBinary(action, data) {
  const response = await fetch(new URL('api/' + action, API_BASE), {
    method: 'POST', credentials: 'include', cache: 'no-store',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data || {}),
  });
  if (!response.ok) {
    let msg = '下载失败';
    try { const j = await response.json(); msg = j.error || msg; } catch (_) {}
    throw new Error(msg);
  }
  if ((response.headers.get('Content-Type') || '').indexOf('application/json') >= 0) {
    const j = await response.json();
    throw new Error(j.error || '下载失败');
  }
  const blob = await response.blob();
  const disposition = response.headers.get('Content-Disposition') || '';
  let name = (data && data.path || 'download').split('/').pop();
  const m = /filename\*=UTF-8''([^;]+)/i.exec(disposition);
  if (m) { try { name = decodeURIComponent(m[1]); } catch (_) {} }
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  (doc.body || document.body).appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 5000);
}
function openModal(id) { byId(id).hidden = false; }
function closeModal(id) { byId(id).hidden = true; }
function openConfirm(title, text, callback, yesLabel, noLabel) {
  byId('confirmTitle').textContent = title;
  byId('confirmText').textContent = text;
  byId('btnConfirmOk').textContent = yesLabel || '确定';
  byId('btnConfirmCancel').textContent = noLabel || '取消';
  confirmCallback = callback;
  openModal('confirmModal');
}

const RETENTION_LABEL = { rotate: 'Smart Recycle + 份数', count: '按份数轮换', keep_all: '保留全部' };
const WEEKDAY_LABEL = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];

function schedText(s) {
  if (!s || !s.enabled) return '手动执行';
  return (s.type === 'weekly' ? ('每周' + WEEKDAY_LABEL[Number(s.weekday || 0)]) : '每天') +
    ' ' + (s.time || '03:00');
}
function tasks() { return (statusData && statusData.tasks) || []; }
function taskById(id) { return tasks().find(t => t.id === id) || null; }

function renderOverview() {
  const list = tasks();
  let totalVersions = 0, totalPool = 0, totalSaved = 0;
  list.forEach(t => {
    totalVersions += Number(t.versionCount || 0);
    totalPool += Number(t.poolBytes || 0);
    totalSaved += Number(t.savedBytes || 0);
  });
  byId('stripTasks').textContent = '任务：' + list.length + ' 个';
  byId('stripVersions').textContent = '版本：' + totalVersions + ' 份';
  const rt = (statusData && statusData.runtime) || {};
  byId('stripState').textContent = '状态：' + (rt.running ? '备份进行中' : '空闲');
  byId('repoPill').textContent = list.length && list.every(t => t.readonly) ? '只读保护' : '待初始化';
  byId('ovSummary').innerHTML =
    infoRow('备份任务', String(list.length) + ' 个') +
    infoRow('历史版本合计', String(totalVersions) + ' 份') +
    infoRow('仓库实际占用', esc(fmtSize(totalPool))) +
    infoRow('内容去重节省', esc(fmtSize(totalSaved))) +
    infoRow('备份仓库格式', '开放内容寻址仓库（不展示原目录树）');

  byId('ovTasks').innerHTML = list.length ? list.map(t =>
    '<div style="margin-bottom:10px">' +
    '<div class="nb-task-head"><span class="nb-task-name">' + esc(t.name) + '</span>' +
    pill(t.readonly ? '只读' : '可写', t.readonly ? 'success' : 'neutral') +
    tag(String(t.versionCount || 0) + ' 个版本') + '</div>' +
    '<div class="nb-task-line"><span>源 ' + esc(t.source) + '</span></div>' +
    '<div class="nb-task-line"><span>占用 ' + esc(fmtSize(t.poolBytes)) +
    ' · 去重节省 ' + esc(fmtSize(t.savedBytes)) +
    ' · 上次 ' + esc(fmtTime(t.lastRunAt)) + '</span></div></div>'
  ).join('') : '<p class="hg-field-hint">暂无备份任务，点击右上角「新建任务」开始。</p>';

  byId('stripState').textContent = rt.running ? '状态：执行中' : '状态：空闲';
}

function renderTasks() {
  const list = tasks();
  byId('taskRows').innerHTML = list.length ? list.map(t => {
    const sched = t.schedule || {};
    const rt = statusData && statusData.runtime;
    const run = rt && rt.running && rt.taskId === t.id ? rt : null;
    let progressHtml = '';
    if (run) {
      const pct = run.totalBytes ? Math.min(100, Math.round(run.doneBytes / run.totalBytes * 100)) : 0;
      progressHtml = '<div class="nb-progress"><div style="width:' + pct + '%"></div></div>' +
        '<div class="hg-field-hint" style="margin-top:6px">' + esc(run.message || '正在执行备份') +
        ' · ' + pct + '% · 文件 ' + run.doneFiles + ' / ' + run.totalFiles +
        ' · 数据 ' + fmtSize(run.doneBytes) + ' / ' + fmtSize(run.totalBytes) +
        ' · 新增 ' + fmtSize(run.addedBytes) + ' · 复用 ' + fmtSize(run.reusedBytes) +
        ' · 速度 ' + fmtSize(run.speed || 0) + '/s' +
        (run.eta ? ' · 预计剩余 ' + run.eta + ' 秒' : '') + '</div>';
    }
    return '<div class="nb-card">' +
      '<div class="nb-card-head"><span class="nb-task-name">' + esc(t.name) + '</span>' +
      pill(t.enabled ? '已启用' : '已停用', t.enabled ? 'success' : 'neutral') +
      pill(LOCATION_LABEL[t.location] || '本地', LOCATION_TONE[t.location] || 'neutral') +
      '<span class="nb-spacer"></span>' + tag(RETENTION_LABEL[t.retention] || t.retention) + '</div>' +
      '<div class="nb-task-line"><span>源目录</span><span class="nb-path">' + esc(t.source) + '</span></div>' +
      '<div class="nb-task-line"><span>备份仓库</span><span class="nb-path">' +
      esc(t.location && t.location !== 'local' ? (t.target || t.repo) : t.repo) + '</span></div>' +
      (t.location && t.location !== 'local'
        ? '<div class="nb-task-line"><span>本地缓存</span><span class="nb-path">' + esc(t.repo) + '</span></div>' +
          '<div class="nb-task-line"><span>远程同步</span><span>' +
          (t.remote && t.remote.lastSyncOk === true
            ? '成功 · ' + esc(fmtTime(t.remote.lastSyncAt))
            : (t.remote && t.remote.lastSyncOk === false
              ? '失败 · ' + esc(t.remote.lastSyncError || '请检查远程连接')
              : '尚未同步')) + '</span></div>'
        : '') +
      '<div class="nb-task-line"><span>版本 ' + (t.versionCount || 0) + ' / 上限 ' + (t.maxVersions || 10) +
      ' · 占用 ' + esc(fmtSize(t.poolBytes)) + ' · 去重节省 ' + esc(fmtSize(t.savedBytes)) +
      ' · 数据块 ' + (t.chunks || 0) + '</span></div>' +
      '<div class="nb-task-line"><span>' + esc(schedText(sched)) + ' · 上次备份 ' + esc(fmtTime(t.lastRunAt)) +
      (t.lastVersion ? ' · 最新版本 ' + esc(t.lastVersion.slice(0, 14)) : '') + '</span></div>' +
      '<div class="nb-actions">' +
      '<button class="hg-btn hg-btn-primary hg-btn-sm" type="button" data-run="' + esc(t.id) + '">立即备份</button>' +
      '<button class="hg-btn hg-btn-glass hg-btn-sm" type="button" data-browse="' + esc(t.id) + '">版本浏览器</button>' +
      '<button class="hg-btn hg-btn-glass hg-btn-sm" type="button" data-verify="' + esc(t.id) + '">完整性检查</button>' +
      '<button class="hg-btn hg-btn-glass hg-btn-sm" type="button" data-edit="' + esc(t.id) + '">编辑</button>' +
      '<button class="hg-btn hg-btn-glass hg-btn-sm" type="button" data-toggle="' + esc(t.id) + '" data-enabled="' +
      (t.enabled ? '0' : '1') + '">' + (t.enabled ? '停用' : '启用') + '</button>' +
      '<button class="hg-btn hg-btn-glass hg-btn-sm" type="button" data-delete="' + esc(t.id) + '">删除</button>' +
      '</div>' + progressHtml + '</div>';
  }).join('') : '<p class="hg-field-hint">暂无备份任务。</p>';
}

const LOG_EVENTS = {
  mkdir_dir: '新建文件夹',
  create_task: '创建备份任务',
  update_task: '修改备份任务',
  delete_task: '删除备份任务',
  delete_version: '删除历史版本',
  sync_remote: '远程同步',
  run_task: '执行备份',
  restore: '还原备份',
  verify: '完整性检查'
};
const LOG_FIELDS = {
  name: '任务名称', ref: '路径', version: '版本', ok: '结果',
  fileCount: '文件数', totalSize: '总大小', addedBytes: '新增写入', reusedBytes: '复用数据',
  duration: '耗时', prunedVersions: '轮换清理版本', gcFiles: '回收数据块', versionCount: '版本总数',
  remoteSync: '远程同步', restoredFiles: '还原文件数', restoredBytes: '还原大小',
  skipped: '跳过数', conflict: '同名冲突', target: '还原目标',
  versions: '版本数', checkedChunks: '校验数据块', checkedIndexes: '校验索引',
  errors: '异常', error: '错误', uploaded: '上传数据块', deleted: '清理数据块',
  transferredBytes: '传输大小', message: '说明', status: '状态', host: '主机',
  port: '端口', protocol: '协议', path: '路径'
};
const LOG_BYTES_FIELDS = new Set([
  'totalSize', 'addedBytes', 'reusedBytes', 'restoredBytes', 'transferredBytes'
]);
const LOG_CONFLICTS = { skip: '跳过', rename: '重命名', overwrite: '覆盖' };

function fmtLogValue(key, value) {
  if (value == null || value === '') return '';
  if (typeof value === 'boolean') {
    return key === 'ok' ? (value ? '成功' : '失败') : (value ? '是' : '否');
  }
  if (LOG_BYTES_FIELDS.has(key)) return fmtSize(value);
  if (key === 'duration') return Number(value || 0) + ' 秒';
  if (key === 'conflict') return LOG_CONFLICTS[value] || String(value);
  if (Array.isArray(value)) {
    if (!value.length) return '';
    return value.map(v => (typeof v === 'object' ? JSON.stringify(v) : String(v))).join('、');
  }
  if (typeof value === 'object') {
    const inner = Object.keys(value).map(k => {
      if (k === 'ok') return value[k] ? '成功' : '失败';
      const text = fmtLogValue(k, value[k]);
      return text ? (LOG_FIELDS[k] || k) + '：' + text : '';
    }).filter(Boolean).join('、');
    return inner || JSON.stringify(value);
  }
  return String(value);
}

function renderLogs() {
  byId('logRows').innerHTML = logData.length ? logData.map(item => {
    const parts = [];
    Object.keys(item).forEach(k => {
      if (['at', 'event', 'taskId'].indexOf(k) >= 0) return;
      const text = fmtLogValue(k, item[k]);
      if (!text) return;
      parts.push((LOG_FIELDS[k] || k) + '：' + text);
    });
    return '<div style="margin-bottom:8px"><div class="nb-task-line" style="margin-top:0">' +
      pill(LOG_EVENTS[item.event] || item.event, item.ok === false ? 'warn' : 'success') +
      '<span>' + esc(fmtTime(item.at)) + '</span>' +
      (item.taskId ? tag(item.taskId) : '') + '</div>' +
      (parts.length ? '<div class="nb-log-line">' + esc(parts.join(' · ')) + '</div>' : '') + '</div>';
  }).join('') : '<p class="hg-field-hint">暂无运行记录。</p>';
}

function renderBrowserTaskSelect() {
  const sel = byId('browserTaskSelect');
  const prev = browseTask || sel.value;
  sel.innerHTML = tasks().map(t =>
    '<option value="' + esc(t.id) + '">' + esc(t.name) + '（' + (t.versionCount || 0) + ' 个版本）</option>'
  ).join('');
  if (prev && taskById(prev)) sel.value = prev;
  browseTask = sel.value || '';
  if (!browseTask) {
    byId('browserEmpty').hidden = false;
    byId('browserBody').hidden = true;
  }
}

function collectDirs(node) {
  if (node.type !== 'd') return;
  allDirPaths.push(node.path);
  (node.children || []).forEach(collectDirs);
}
function folderStats(node) {
  let files = 0, size = 0;
  (node.children || []).forEach(c => {
    if (c.type === 'f') { files += 1; size += Number(c.size || 0); }
    else { const s = folderStats(c); files += s.files; size += s.size; }
  });
  return { files, size };
}
function renderNode(node) {
  if (node.type === 'f') {
    return '<div class="nb-node-row">' +
      '<span class="nb-toggle"></span>' +
      '<input type="checkbox" data-sel="' + esc(node.path) + '"' + (selected.has(node.path) ? ' checked' : '') + ' />' +
      '<span class="nb-node-name" title="' + esc(node.path) + '">📄 ' + esc(node.name) + '</span>' +
      '<span class="nb-node-meta">' + esc(fmtSize(node.size)) + ' · ' + node.blocks + ' 块</span>' +
      '<button class="hg-btn hg-btn-glass hg-btn-sm" type="button" data-download="' + esc(node.path) + '">下载</button></div>';
  }
  const isOpen = expanded.has(node.path);
  const st = folderStats(node);
  let html = '<div class="nb-node-row">' +
    '<button type="button" class="nb-toggle" data-toggle-dir="' + esc(node.path) + '" aria-label="' +
    (isOpen ? '折叠' : '展开') + '">' + (isOpen ? '▾' : '▸') + '</button>' +
    '<input type="checkbox" data-sel="' + esc(node.path) + '"' + (selected.has(node.path) ? ' checked' : '') + ' />' +
    '<span class="nb-node-name" data-toggle-dir="' + esc(node.path) + '">📁 ' +
    esc(node.path ? node.name : '根目录') + '</span>' +
    '<span class="nb-node-meta">' + st.files + ' 文件 · ' + esc(fmtSize(st.size)) + '</span></div>';
  if (isOpen) {
    const kids = (node.children || []).map(renderNode).join('');
    html += '<div class="nb-tree-children">' + (kids || '<p class="hg-field-hint">空文件夹</p>') + '</div>';
  }
  return html;
}
function renderTree() {
  const data = browseData;
  if (!data) return;
  byId('versionTree').innerHTML = renderNode(data.tree);
  byId('selectedHint').textContent = selected.size ? ('已勾选 ' + selected.size + ' 项') : '未勾选';
}
async function openVersionModal(version) {
  if (!browseTask || !version) return;
  try {
    const data = await api('version_tree', { taskId: browseTask, version: version });
    browseVersion = version;
    browseData = data;
    selected.clear();
    allDirPaths = [];
    collectDirs(data.tree);
    expanded = new Set(['']);
    allDirPaths.filter(p => p && p.indexOf('/') < 0).forEach(p => expanded.add(p));
    byId('versionModalTitle').textContent = '版本内文件结构';
    byId('versionModalSubtitle').textContent = '备份日期时间：' +
      (data.timeText || fmtTime(data.createdAt)) +
      ' · 来源：' + (data.source || '—') + ' · 版本 ' + version;
    byId('versionMeta').textContent = data.fileCount + ' 个文件 · ' +
      fmtSize(data.totalSize) + ' · 新增 ' + fmtSize(data.addedBytes);
    renderTree();
    openModal('versionModal');
    await loadVersions(true);
  } catch (exc) {
    notify(exc.message || '读取版本文件树失败', true);
  }
}
async function loadVersions(keepSelection) {
  if (!browseTask) {
    byId('browserEmpty').hidden = false;
    byId('browserBody').hidden = true;
    return;
  }
  byId('browserEmpty').hidden = true;
  byId('browserBody').hidden = false;
  try {
    const data = await api('versions', { taskId: browseTask });
    const items = data.items || [];
    if (!keepSelection || !items.some(v => v.version === browseVersion)) {
      browseVersion = '';
      selected.clear();
    }
    byId('versionList').innerHTML = items.length ? items.map(v =>
      '<div class="nb-version-item' + (v.version === browseVersion ? ' is-open' : '') +
      '" data-version="' + esc(v.version) + '">' +
      '<div class="nb-card-head" style="margin-bottom:4px"><span class="nb-card-title">' +
      esc(v.timeText || fmtTime(v.createdAt)) + '</span><span class="nb-spacer"></span>' +
      tag(v.fileCount + ' 文件') + tag(fmtSize(v.totalSize)) + '</div>' +
      '<div class="nb-task-line" style="margin-top:2px"><span>新增 ' + esc(fmtSize(v.addedBytes)) +
      ' · 新增文件 ' + (v.addedFiles || 0) + ' · 修改 ' + (v.modifiedFiles || 0) +
      ' · 版本 ' + esc(v.version) + ' · 点击查看文件结构 ›</span></div></div>'
    ).join('') : '<p class="hg-field-hint">该任务尚未执行备份，请先在「备份任务」中立即备份。</p>';
  } catch (exc) {
    showError(exc.message || '读取版本失败');
  }
}

async function refresh() {
  try {
    statusData = await api('status');
    showError('');
    renderOverview();
    renderTasks();
    renderBrowserTaskSelect();
    await loadVersions(true);
    const logs = await api('operations', { limit: 60 });
    logData = logs.items || [];
    renderLogs();
  } catch (exc) {
    showError(exc.message || '刷新状态失败');
  }
}
function schedulePoll() {
  clearTimer(pollTimer);
  const running = Boolean(statusData && statusData.runtime && statusData.runtime.running);
  pollTimer = timer(() => { refresh().finally(schedulePoll); }, running ? 2000 : 10000);
}

function setLocationMode(mode, resetTarget) {
  locationMode = ['local', 'webdav', 'rsync'].indexOf(mode) >= 0 ? mode : 'local';
  doc.querySelectorAll('#fLocationWrap [data-loc]').forEach(b => {
    b.classList.toggle('is-active', b.dataset.loc === locationMode);
  });
  byId('remoteConfig').hidden = locationMode === 'local';
  if (locationMode !== 'local') {
    byId('fRemotePort').value = locationMode === 'rsync' ? '873' : '5005';
  }
  byId('remoteTestHint').textContent = '';
  if (resetTarget) {
    byId('fTarget').textContent = '点击逐层选择…';
    byId('fTarget').dataset.value = '';
  }
}
function readRemoteForm() {
  const old = editingId ? taskById(editingId) : null;
  const pass = byId('fRemotePass').value;
  return {
    protocol: locationMode === 'local' ? ((old && old.remote && old.remote.protocol) || 'rsync') : locationMode,
    host: byId('fRemoteHost').value.trim(),
    port: Number(byId('fRemotePort').value || 0),
    module: byId('fRemoteModule').value.trim(),
    username: byId('fRemoteUser').value.trim(),
    password: pass,
    keepPassword: Boolean(!pass && old && old.remote && old.remote.hasPassword),
    https: false,
    mirror: true,
  };
}
function remoteRefText() {
  const host = byId('fRemoteHost').value.trim();
  const port = Number(byId('fRemotePort').value || (locationMode === 'rsync' ? 873 : 5005));
  const mod = byId('fRemoteModule').value.trim();
  return locationMode + ':' + host + ':' + port + '/' + mod + (pickerRef ? '/' + pickerRef : '');
}
function normalizeTargetField() {
  if (locationMode === 'local') return;
  const raw = byId('fTarget').dataset.value || '';
  const slash = raw.indexOf('/');
  if (slash < 0 || !/^(rsync|webdav):/.test(raw)) return;
  const rest = raw.slice(slash + 1).split('/').filter(Boolean);
  const mod = byId('fRemoteModule').value.trim();
  if (rest[0] === mod) rest.shift();
  const host = byId('fRemoteHost').value.trim();
  const port = Number(byId('fRemotePort').value || (locationMode === 'rsync' ? 873 : 5005));
  const val = locationMode + ':' + host + ':' + port + '/' + mod + (rest.length ? '/' + rest.join('/') : '');
  byId('fTarget').dataset.value = val;
  byId('fTarget').textContent = val;
}
async function testRemote() {
  normalizeTargetField();
  const hint = byId('remoteTestHint');
  hint.textContent = '正在测试…';
  try {
    const res = await api('test_remote', {
      location: locationMode, remote: readRemoteForm(), taskId: editingId || '',
    });
    hint.textContent = res.ok ? '连接成功' : (res.error || '连接失败');
  } catch (exc) {
    hint.textContent = exc.message || '连接失败';
  }
}

function openTaskModal(id) {
  editingId = id || '';
  const t = id ? taskById(id) : null;
  const loc = t ? (t.location || 'local') : 'local';
  const r = (t && t.remote) || {};
  byId('taskModalTitle').textContent = t ? '编辑备份任务' : '新建备份任务';
  byId('fName').value = t ? t.name : '';
  byId('fSource').textContent = t ? (t.source || '点击逐层选择…') : '点击逐层选择…';
  byId('fSource').dataset.value = t ? t.source : '';
  byId('fRemoteHost').value = t ? (r.host || '') : '192.168.1.10';
  byId('fRemoteModule').value = t ? (r.module || '') : 'BackupShare';
  byId('fRemoteUser').value = t ? (r.username || '') : 'backup';
  byId('fRemotePass').value = '';
  setLocationMode(loc, false);
  byId('fRemotePort').value = t ? (r.port || (loc === 'rsync' ? 873 : 5005)) : '873';
  const targetValue = t && loc !== 'local'
    ? loc + ':' + (r.host || '') + ':' + (r.port || '') + '/' + (r.module || '') + (r.path ? '/' + r.path : '')
    : (t ? (t.target || '') : '');
  byId('fTarget').textContent = targetValue || '点击逐层选择…';
  byId('fTarget').dataset.value = targetValue || '';
  byId('fInclude').value = t ? (t.includeExt || []).join(',') : '';
  byId('fExclude').value = t ? (t.excludeExt || []).join(',') : '';
  byId('fMinSize').value = t ? (t.minSize || 0) : 0;
  byId('fMaxSize').value = t ? (t.maxSize || 0) : 0;
  byId('fHidden').checked = t ? Boolean(t.includeHidden) : false;
  byId('fRetention').value = t ? (t.retention || 'rotate') : 'rotate';
  byId('fMaxVersions').value = t ? (t.maxVersions || 10) : 10;
  byId('fSmart').checked = t ? Boolean(t.smartRecycle) : true;
  const s = (t && t.schedule) || {};
  byId('fSchedEnabled').checked = Boolean(s.enabled);
  byId('fSchedType').value = s.type || 'daily';
  byId('fSchedWeekday').value = String(s.weekday || 0);
  byId('fSchedTime').value = s.time || '03:00';
  openModal('taskModal');
}

async function saveTask() {
  normalizeTargetField();
  const payload = {
    name: byId('fName').value.trim(),
    location: locationMode,
    source: byId('fSource').dataset.value || '',
    target: byId('fTarget').dataset.value || '',
    remote: locationMode === 'local' ? undefined : readRemoteForm(),
    includeExt: byId('fInclude').value,
    excludeExt: byId('fExclude').value,
    minSize: Number(byId('fMinSize').value || 0),
    maxSize: Number(byId('fMaxSize').value || 0),
    includeHidden: byId('fHidden').checked,
    retention: byId('fRetention').value,
    maxVersions: Number(byId('fMaxVersions').value || 10),
    smartRecycle: byId('fSmart').checked,
    schedule: {
      enabled: byId('fSchedEnabled').checked,
      type: byId('fSchedType').value,
      weekday: Number(byId('fSchedWeekday').value || 0),
      time: byId('fSchedTime').value || '03:00',
    },
  };
  if (!payload.name || !payload.source || !payload.target) {
    notify('请填写任务名称并选择源目录与路径', true);
    return;
  }
  if (locationMode !== 'local') {
    const rf = payload.remote || {};
    if (!rf.host || !rf.module || !rf.username || (!rf.password && !rf.keepPassword)) {
      notify('请先填写远程主机、共享文件夹、用户名和密码', true);
      return;
    }
  }
  try {
    const saved = await (editingId
      ? api('update_task', Object.assign({ id: editingId }, payload))
      : api('create_task', payload));
    const savedId = editingId || (saved.task && saved.task.id) || '';
    const prev = editingId ? taskById(editingId) : null;
    const sourceChanged = !editingId || !prev || prev.source !== payload.source;
    closeModal('taskModal');
    notify(editingId ? '任务已更新' : '任务已创建');
    await refresh();
    if (savedId && sourceChanged) {
      timer(() => openConfirm('是否立刻备份',
        '任务「' + payload.name + '」已保存，是否现在立刻执行一次备份？',
        async () => {
          try {
            const res = await api('run_task', { id: savedId });
            if (!res.result || !res.result.ok) throw new Error((res.result && res.result.error) || '备份失败');
            notify('版本 ' + res.result.version + ' 已生成，新增 ' + fmtSize(res.result.addedBytes));
            await refresh();
          } catch (exc) { notify(exc.message || '执行失败', true); }
        }, '是，立刻备份', '否，暂不备份'), 1000);
    }
  } catch (exc) {
    notify(exc.message || '保存任务失败', true);
  }
}

async function openDirPicker(fieldId, title, subtitle) {
  pickerFieldId = fieldId;
  pickerMode = (fieldId === 'fTarget' && locationMode !== 'local') ? locationMode : 'local';
  pickerRef = pickerMode === 'local' ? 'NAS:/' : '';
  byId('dirMkdirBox').hidden = pickerMode !== 'local';
  byId('dirTitle').textContent = title;
  byId('dirSubtitle').textContent = subtitle || '逐层点击进入，可选中当前层作为路径';
  openModal('dirModal');
  await loadDir(pickerRef);
}
async function loadDir(ref) {
  try {
    if (pickerMode !== 'local') {
      const data = await api('browse_remote', {
        location: pickerMode, remote: readRemoteForm(), ref: ref,
      });
      if (!data.ok) throw new Error(data.error || '读取远程目录失败');
      pickerRef = data.ref || '';
      byId('dirCurrent').textContent = pickerRef || '（共享文件夹根目录）';
      const parts = pickerRef.split('/').filter(Boolean);
      let crumb = '<button type="button" data-dirref="">' +
        esc(byId('fRemoteModule').value.trim() || '根目录') + '</button>';
      let acc = '';
      parts.forEach(p => {
        acc = acc ? (acc + '/' + p) : p;
        crumb += ' <span>/</span> <button type="button" data-dirref="' + esc(acc) + '">' + esc(p) + '</button>';
      });
      byId('dirBreadcrumb').innerHTML = crumb;
      byId('dirRows').innerHTML = (data.dirs || []).length ? (data.dirs || []).map(d =>
        '<div class="nb-dir-item" data-dirref="' + esc(d.path) + '">📁 <span class="nb-dir-name">' +
        esc(d.name) + '</span></div>'
      ).join('') : '<p class="hg-field-hint">当前目录没有子目录，可直接选中当前层。</p>';
      return;
    }
    const data = await api('browse_dir', { ref: ref });
    if (!data.ok) throw new Error(data.error || '读取目录失败');
    pickerRef = data.ref;
    byId('dirCurrent').textContent = data.ref;
    const parts = data.ref.replace(/^NAS:\/?/, '').split('/').filter(Boolean);
    let crumb = '<button type="button" data-dirref="NAS:/">机主数据目录</button>';
    let acc = '';
    parts.forEach(p => {
      acc += '/' + p;
      crumb += ' <span>/</span> <button type="button" data-dirref="NAS:' + esc(acc) + '">' + esc(p) + '</button>';
    });
    byId('dirBreadcrumb').innerHTML = crumb;
    byId('dirRows').innerHTML = (data.dirs || []).length ? (data.dirs || []).map(d =>
      '<div class="nb-dir-item" data-dirref="' + esc(d.ref) + '">📁 <span class="nb-dir-name">' +
      esc(d.name) + '</span></div>'
    ).join('') : '<p class="hg-field-hint">当前目录没有子目录，可直接选中当前层。</p>';
  } catch (exc) {
    byId('dirRows').innerHTML = '<p class="hg-modal-warn-box">' + esc(exc.message) + '</p>';
  }
}
function pickCurrentDir() {
  const btn = byId(pickerFieldId);
  if (!btn) return;
  const value = pickerMode === 'local' ? pickerRef : remoteRefText();
  btn.textContent = value;
  btn.dataset.value = value;
  closeModal('dirModal');
  if (pickerFieldId === 'fRestoreTarget') restoreTarget = pickerRef;
}

function openRestoreModal(whole) {
  restoreWhole = Boolean(whole);
  if (!browseTask || !browseVersion) { notify('请先选择一个历史版本', true); return; }
  if (!restoreWhole && !selected.size) { notify('请先勾选要还原的文件或目录', true); return; }
  const t = taskById(browseTask);
  restoreTarget = '';
  byId('fRestoreTarget').textContent = '点击逐层选择…';
  byId('fRestoreTarget').dataset.value = '';
  byId('restoreInfo').textContent = '任务：' + (t ? t.name : browseTask) +
    ' · 版本：' + browseVersion.slice(0, 14) +
    ' · 范围：' + (restoreWhole ? '整个版本' : ('已勾选 ' + selected.size + ' 项'));
  openModal('restoreModal');
}
async function confirmRestore() {
  if (!restoreTarget) { notify('请选择还原目标目录', true); return; }
  try {
    const res = await api('restore', {
      taskId: browseTask, version: browseVersion, target: restoreTarget,
      paths: restoreWhole ? [] : Array.from(selected),
      conflict: byId('fConflict').value,
    });
    closeModal('restoreModal');
    notify('还原完成：' + res.restoredFiles + ' 个文件，' + fmtSize(res.restoredBytes) +
      (res.skipped ? ('，跳过 ' + res.skipped + ' 个') : ''));
    await refresh();
  } catch (exc) {
    notify(exc.message || '还原失败', true);
  }
}

function bind() {
  doc.addEventListener('click', async ev => {
    const el = ev.target.closest('button,[data-dirref],[data-version],[data-toggle-dir],[data-modal-close]');
    if (!el) return;
    if (el.dataset.modalClose) { closeModal(el.dataset.modalClose); return; }
    if (el.dataset.loc) { setLocationMode(el.dataset.loc, true); return; }
    if (el.dataset.dirref !== undefined) {
      await loadDir(el.dataset.dirref);
      return;
    }
    if (el.dataset.toggleDir !== undefined) {
      const p = el.dataset.toggleDir;
      if (expanded.has(p)) expanded.delete(p);
      else expanded.add(p);
      renderTree();
      return;
    }
    if (el.dataset.version) {
      await openVersionModal(el.dataset.version);
      return;
    }
    const id = el.id;
    if (id === 'refresh') { await refresh(); return; }
    if (id === 'btnNewTask2') { openTaskModal(''); return; }
    if (id === 'btnSaveTask') { await saveTask(); return; }
    if (id === 'btnTestRemote') { await testRemote(); return; }
    if (id === 'btnPickCurrent') { pickCurrentDir(); return; }
    if (id === 'btnDirMkdir') {
      const name = byId('dirNewName').value.trim();
      if (!name) { notify('请先填写文件夹名称', true); return; }
      try {
        const res = await api('mkdir_dir', { ref: pickerRef, name: name });
        byId('dirNewName').value = '';
        notify(res.message || '文件夹已创建');
        await loadDir(pickerRef);
      } catch (exc) { notify(exc.message || '创建失败', true); }
      return;
    }
    if (id === 'btnRestoreSelected') { openRestoreModal(false); return; }
    if (id === 'btnRestoreAll') { openRestoreModal(true); return; }
    if (id === 'btnConfirmRestore') { await confirmRestore(); return; }
    if (id === 'btnClearSelected') { selected.clear(); renderTree(); return; }
    if (id === 'btnDeleteVersion') {
      const v = browseVersion;
      const t = taskById(browseTask);
      if (!v) return;
      openConfirm('删除历史版本',
        '将删除任务「' + (t ? t.name : '') + '」的 ' +
        (browseData ? (browseData.timeText || fmtTime(browseData.createdAt)) : v) +
        ' 版本，并回收不再被其他版本引用的数据块。此操作不可恢复，确定删除吗？',
        async () => {
          try {
            const res = await api('delete_version', { taskId: browseTask, version: v });
            closeModal('versionModal');
            notify('版本已删除，剩余 ' + res.versionCount + ' 个版本');
            await refresh();
          } catch (exc) { notify(exc.message || '删除版本失败', true); }
        }, '是，删除版本', '否，保留');
      return;
    }
    if (id === 'btnExpandAll') { expanded = new Set(allDirPaths); renderTree(); return; }
    if (id === 'btnCollapseAll') { expanded = new Set(['']); renderTree(); return; }
    if (id === 'btnRefreshLogs') {
      const logs = await api('operations', { limit: 60 });
      logData = logs.items || [];
      renderLogs();
      return;
    }
    if (id === 'btnConfirmOk') {
      const cb = confirmCallback;
      confirmCallback = null;
      closeModal('confirmModal');
      if (cb) await cb();
      return;
    }
    if (el.dataset.picker) {
      const f = el.dataset.picker;
      if (f === 'fRestoreTarget') await openDirPicker(f, '选择还原目标目录', '还原文件会写入此目录，保留版本内相对路径');
      else if (f === 'fTarget') await openDirPicker(f,
        locationMode === 'local' ? '选择仓库存放目录' : '选择远程路径',
        locationMode === 'local' ? '将在此目录下创建 任务ID.nbk 只读备份仓库'
          : '逐层浏览远程目录，将在此路径下创建 任务ID.nbk 备份仓库');
      else await openDirPicker(f, '选择备份源目录', '逐层点击进入，可选中当前层作为备份源');
      return;
    }
    if (el.dataset.download) {
      try {
        await apiBinary('download', { taskId: browseTask, version: browseVersion, path: el.dataset.download });
      } catch (exc) { notify(exc.message || '下载失败', true); }
      return;
    }
    if (el.dataset.run) {
      try {
        const res = await api('run_task', { id: el.dataset.run });
        if (!res.result || !res.result.ok) throw new Error((res.result && res.result.error) || '备份失败');
        notify('版本 ' + res.result.version + ' 已生成，新增 ' + fmtSize(res.result.addedBytes));
        await refresh();
      } catch (exc) { notify(exc.message || '执行失败', true); }
      return;
    }
    if (el.dataset.browse) {
      browseTask = el.dataset.browse;
      browseVersion = ''; browseData = null; selected.clear();
      byId('browserTaskSelect').value = browseTask;
      switchPage('browser');
      await loadVersions(false);
      return;
    }
    if (el.dataset.edit) { openTaskModal(el.dataset.edit); return; }
    if (el.dataset.toggle) {
      try {
        await api('toggle_task', { id: el.dataset.toggle, enabled: el.dataset.enabled === '1' });
        await refresh();
      } catch (exc) { notify(exc.message || '操作失败', true); }
      return;
    }
    if (el.dataset.verify) {
      try {
        const res = await api('verify', { taskId: el.dataset.verify });
        if (res.ok) notify('完整性检查通过：' + res.versions + ' 个版本，' + res.checkedChunks + ' 个数据块');
        else notify('发现 ' + res.errors.length + ' 处异常：' + res.errors.slice(0, 3).join('；'), true);
        await refresh();
      } catch (exc) { notify(exc.message || '检查失败', true); }
      return;
    }
    if (el.dataset.delete) {
      const t = taskById(el.dataset.delete);
      openConfirm('删除备份任务', '将删除任务「' + (t ? t.name : '') + '」及其备份仓库与全部历史版本，此操作不可恢复。', async () => {
        try { await api('delete_task', { id: el.dataset.delete }); notify('任务已删除'); await refresh(); }
        catch (exc) { notify(exc.message || '删除失败', true); }
      });
    }
  });
  doc.addEventListener('change', ev => {
    const el = ev.target;
    if (el.id === 'browserTaskSelect') {
      browseTask = el.value;
      browseVersion = ''; browseData = null; selected.clear();
      loadVersions(false);
      return;
    }
    if (el.dataset.sel) {
      if (el.checked) selected.add(el.dataset.sel);
      else selected.delete(el.dataset.sel);
      byId('selectedHint').textContent = selected.size ? ('已勾选 ' + selected.size + ' 项') : '未勾选';
    }
  });
}
function switchPage(name) {
  doc.querySelectorAll('.hg-segmented-btn[data-page]').forEach(btn => {
    const active = btn.dataset.page === name;
    btn.classList.toggle('is-active', active);
    if (active) btn.setAttribute('aria-current', 'page');
    else btn.removeAttribute('aria-current');
  });
  doc.querySelectorAll('.page').forEach(sec => {
    const active = sec.id === 'page-' + name;
    sec.classList.toggle('is-active', active);
    sec.hidden = !active;
  });
}

async function main() {
  initShell();
  bind();
  doc.querySelectorAll('.hg-segmented-btn[data-page]').forEach(btn => {
    btn.addEventListener('click', () => switchPage(btn.dataset.page));
  });
  await refresh();
  schedulePoll();
}
if (doc.readyState === 'loading') doc.addEventListener('DOMContentLoaded', main);
else main();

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
