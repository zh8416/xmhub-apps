/* USB备份 —— 类群晖 USB Copy 管理界面（GPL-3.0-or-later）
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
      realm.XiaomiNasPluginUI['usbbackup'] = mountAdapter;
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
let editingId = '', dirFieldId = '', dirPath = '', dirRoot = 'nas';
let dirEntries = [], confirmCallback = null, pollTimer = null;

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
  const shell = byId('usbbackupAppShell');
  if (!shell) return;
  const mode = detectChannel();
  shell.setAttribute('data-host-channel', mode);
  const port = byId('usbbackupScrollport');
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
function pill(text, tone) {
  return '<span class="hg-dm-status-pill hg-pill-' + esc(tone || 'neutral') + '">' + esc(text) + '</span>';
}
function tag(text) {
  return '<span class="ub-tag">' + esc(text) + '</span>';
}
function infoRow(k, v) {
  return '<div class="ub-row"><span class="ub-row-k">' + esc(k) + '</span><span class="ub-row-v">' + v + '</span></div>';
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
function openConfirm(title, text, callback, yesLabel, noLabel) {
  byId('confirmTitle').textContent = title;
  byId('confirmText').textContent = text;
  byId('btnConfirmOk').textContent = yesLabel || '确认执行';
  byId('btnConfirmCancel').textContent = noLabel || '取消';
  confirmCallback = callback;
  byId('confirmModal').hidden = false;
}

const DIRECTION_LABEL = { import: 'USB → NAS 导入', export: 'NAS → USB 导出' };
const MODE_LABEL = { versioned: '多版本 + 轮换', mirror: '镜像同步', incremental: '增量同步' };
const TRIGGER_LABEL = { manual: '手动执行', on_insert: '插入即备份', scheduled: '定时执行' };

function renderUsb() {
  const mounts = (statusData && statusData.mounts) || [];
  byId('usbPill').textContent = mounts.length ? ('已连接 ' + mounts.length + ' 台') : '未连接';
  byId('usbPill').className = 'hg-dm-status-pill ' + (mounts.length ? 'hg-pill-success' : 'hg-pill-neutral');
  byId('stripUsb').textContent = 'USB 设备：' + mounts.length + ' 台';
  if (!mounts.length) {
    byId('usbRows').innerHTML = '<p class="hg-field-hint">未检测到 USB 存储设备。将 U 盘或移动硬盘插入 NAS 后，系统会自动挂载，本插件会在 4 秒内识别。</p>';
    return;
  }
  byId('usbRows').innerHTML = mounts.map(m => {
    const label = m.label || '未命名卷标';
    return '<div class="ub-card" style="margin-bottom:8px">' +
      '<div class="ub-card-head"><span class="ub-card-title">' + esc(label) + '</span>' +
      tag(esc(m.fstype)) + '<span class="ub-spacer"></span>' +
      pill('已挂载', 'success') + '</div>' +
      infoRow('挂载点', '<span class="ub-path">' + esc(m.mountpoint) + '</span>') +
      infoRow('设备', esc(m.device)) +
      infoRow('容量 / 可用', esc(m.avail) + ' / ' + esc(m.size) + '（已用 ' + esc(m.percent) + '%）') +
      '<div class="ub-actions"><button class="hg-btn hg-btn-glass hg-btn-sm" type="button" data-unmount="' +
      esc(m.mountpoint) + '">安全弹出</button></div></div>';
  }).join('');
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
function renderOverview() {
  const s = statusData && statusData.summary || {};
  const tasks = (statusData && statusData.tasks) || [];
  byId('stripTasks').textContent = '任务：' + (s.tasks || 0) + ' 个（启用 ' + (s.enabled || 0) + '）';
  byId('ovTasks').innerHTML = tasks.length
    ? infoRow('全部任务', String(s.tasks)) +
      infoRow('已启用', String(s.enabled)) +
      infoRow('插入即备份 / 定时', String(tasks.filter(t => t.trigger === 'on_insert').length) + ' / ' +
        String(tasks.filter(t => t.trigger === 'scheduled').length)) +
      infoRow('历史成功 / 失败', String(s.success || 0) + ' / ' + String(s.failed || 0))
    : '<p class="hg-field-hint">还没有备份任务，点击右上角「新建任务」开始配置。</p>';
  const rt = statusData && statusData.runtime;
  byId('stripState').textContent = (rt && rt.running) ? '状态：执行中' : '状态：空闲';
}
function renderTasks() {
  const tasks = (statusData && statusData.tasks) || [];
  if (!tasks.length) {
    byId('taskRows').innerHTML = '<p class="hg-field-hint">暂无备份任务。可先插入 USB 盘，再新建任务并逐层选择目录。</p>';
    return;
  }
  byId('taskRows').innerHTML = tasks.map(t => {
    const last = t.lastStatus === 'success' ? pill('上次成功', 'success')
      : t.lastStatus === 'failed' ? pill('上次失败', 'warn') : pill('未执行', 'neutral');
    const statusPill = t.enabled ? pill('已启用', 'success') : pill('已暂停', 'neutral');
    const srcText = t.source.toUpperCase().startsWith('USB:') ? 'USB:' + esc(t.source.slice(4)) : esc(t.source);
    const dstText = t.target.toUpperCase().startsWith('USB:') ? 'USB:' + esc(t.target.slice(4)) : esc(t.target);
    let sched = TRIGGER_LABEL[t.trigger] || t.trigger;
    if (t.trigger === 'scheduled') {
      const sc = t.schedule || {};
      sched += '（' + (sc.type === 'weekly' ? '每周' : '每天') + ' ' +
        String(sc.hour).padStart(2, '0') + ':' + String(sc.minute).padStart(2, '0') + '）';
    }
    const rt = statusData && statusData.runtime;
    const run = rt && rt.running && rt.taskId === t.id ? rt : null;
    let progressHtml = '';
    if (run) {
      const p = run.progress || {};
      const total = Number(p.totalBytes || 0);
      const done = Number(p.doneBytes || 0);
      const pct = total > 0 ? Math.min(100, Math.round(done / total * 100)) : Math.min(100, Number(p.percent || 0));
      const parts = [];
      if (p.totalFiles) parts.push('已传输文件 ' + (p.doneFiles || 0) + ' / ' + p.totalFiles);
      if (total) parts.push('已传输大小 ' + fmtSize(done) + ' / ' + fmtSize(total));
      if (p.speed) parts.push('速度 ' + p.speed);
      if (p.eta) parts.push('预计 ' + p.eta);
      progressHtml = '<div class="ub-progress" style="margin-top:10px"><div style="width:' + pct + '%"></div></div>' +
        '<div class="hg-field-hint" style="margin-top:6px">' + esc(run.stage || '处理中') + ' · ' + pct + '%' +
        (parts.length ? ' · ' + esc(parts.join(' · ')) : ' · 正在统计源文件…') + '</div>';
    }
    return '<div class="ub-card" data-task-card="' + esc(t.id) + '">' +
      '<div class="ub-task-head"><span class="ub-task-name">' + esc(t.name) + '</span>' +
      statusPill + last + '<span class="ub-spacer"></span>' + tag(DIRECTION_LABEL[t.direction] || t.direction) + '</div>' +
      '<div class="ub-task-line">' + tag(MODE_LABEL[t.mode] || t.mode) + tag(sched) +
      (t.usbLabel ? tag('卷标：' + t.usbLabel) : '') +
      (t.deleteSource ? tag('复制后删源') : '') + '</div>' +
      '<div class="ub-task-line"><span style="flex:0 0 auto">源</span><span class="ub-path">' + srcText + '</span>' +
      '<span style="flex:0 0 auto">→</span><span style="flex:0 0 auto">目标</span><span class="ub-path">' + dstText + '</span></div>' +
      '<div class="ub-task-line"><span>上次执行：' + esc(fmtTime(t.lastRunAt)) + '</span>' +
      '<span>版本保留：' + esc(t.keepVersions) + (t.smartRecycle ? '（Smart Recycle）' : '') + '</span></div>' +
      '<div class="ub-actions">' +
      '<button class="hg-btn hg-btn-primary hg-btn-sm" type="button" data-run="' + esc(t.id) + '">立即执行</button>' +
      '<button class="hg-btn hg-btn-glass hg-btn-sm" type="button" data-toggle="' + esc(t.id) + '" data-enabled="' + (t.enabled ? '1' : '0') + '">' +
      (t.enabled ? '暂停' : '启用') + '</button>' +
      '<button class="hg-btn hg-btn-glass hg-btn-sm" type="button" data-edit="' + esc(t.id) + '">编辑</button>' +
      '<button class="hg-btn hg-btn-glass hg-btn-sm" type="button" data-del="' + esc(t.id) + '">删除</button>' +
      '</div>' + progressHtml + '</div>';
  }).join('');
}
function renderLogs() {
  if (!logData.length) {
    byId('logRows').innerHTML = '<p class="hg-field-hint">暂无运行记录。</p>';
    return;
  }
  byId('logRows').innerHTML = logData.map(r => {
    const isRun = r.kind === 'task_run';
    const head = isRun
      ? '<span class="ub-card-title">' + esc(r.name || r.taskId) + '</span>' +
        pill(r.ok ? '成功' : '失败', r.ok ? 'success' : 'warn') +
        tag(DIRECTION_LABEL[r.direction] || '') + tag(MODE_LABEL[r.mode] || '') +
        '<span class="ub-spacer"></span><span class="hg-field-hint">' + esc(r.at || fmtTime(r.time)) + '</span>'
      : '<span class="ub-card-title">' + esc(r.kind === 'usb_unmount' ? '安全弹出 USB' : '任务配置变更') + '</span>' +
        '<span class="ub-spacer"></span><span class="hg-field-hint">' + esc(r.at || fmtTime(r.time)) + '</span>';
    let body = '';
    if (isRun) {
      body = infoRow('文件 / 传输量', esc(r.files || 0) + ' 个 / ' + esc(r.bytesText || '0 B')) +
        (r.linkDedup ? infoRow('硬链接复用', esc(r.linkedFiles || 0) + ' 个文件（基准：' + esc(r.linkDest || '') + '）') : '') +
        (r.dedupNote ? infoRow('去重说明', esc(r.dedupNote)) : '') +
        infoRow('耗时', esc(r.duration || 0) + ' 秒') +
        (r.removedVersions && r.removedVersions.length
          ? infoRow('轮换清理', esc(r.removedVersions.join('、'))) : '') +
        (r.deletedSource ? infoRow('已删除源文件', String(r.deletedSource) + ' 个') : '') +
        (r.error ? infoRow('错误', '<span style="color:var(--color-warning)">' + esc(r.error) + '</span>') : '');
    } else if (r.mountpoint) {
      body = infoRow('挂载点', esc(r.mountpoint)) + infoRow('卷标', esc(r.label || '—'));
    } else {
      body = infoRow('任务', esc(r.name || r.taskId || '—'));
    }
    return '<div class="ub-card" style="margin-bottom:8px"><div class="ub-card-head">' + head + '</div>' + body + '</div>';
  }).join('');
}
function switchPage(page) {
  doc.querySelectorAll('[data-page]').forEach(btn => {
    const active = btn.getAttribute('data-page') === page;
    btn.classList.toggle('is-active', active);
    if (active) btn.setAttribute('aria-current', 'page'); else btn.removeAttribute('aria-current');
  });
  doc.querySelectorAll('section.page').forEach(sec => {
    sec.hidden = sec.id !== 'page-' + page;
    sec.classList.toggle('is-active', !sec.hidden);
  });
  if (page === 'logs') loadLogs();
}

async function loadLogs() {
  try {
    const d = await api('operations', { limit: 60 });
    logData = d.items || [];
    renderLogs();
  } catch (exc) { showError(exc.message); }
}
async function refreshAll(silent) {
  try {
    statusData = await api('status', {});
    showError('');
    renderUsb();
    renderOverview();
    renderTasks();
    if ((statusData.runtime || {}).running) {
      if (!pollTimer) pollTimer = timer(() => { pollTimer = null; refreshAll(true); }, 1500);
    } else if (pollTimer) {
      clearTimer(pollTimer); pollTimer = null;
    }
  } catch (exc) {
    showError(exc.message);
    if (!silent) notify(exc.message, true);
  }
}

function syncFormState() {
  const dir = byId('fDirection').value;
  const mode = byId('fMode').value;
  const trigger = byId('fTrigger').value;
  byId('schedBox').hidden = trigger !== 'scheduled';
  byId('fConflict').disabled = mode === 'versioned';
  const del = byId('fDeleteSource');
  const allowDelete = dir === 'import' && mode !== 'versioned';
  del.disabled = !allowDelete;
  if (!allowDelete) del.checked = false;
  const isImport = dir === 'import';
  byId('lblSource').textContent = isImport ? '源目录（USB 设备）' : '源目录（机主数据目录）';
  byId('lblTarget').textContent = isImport ? '目标目录（机主数据目录）' : '目标目录（USB 设备）';
  byId('fSource').placeholder = isImport ? '点击「浏览」逐层选择 USB 目录' : '点击「浏览」逐层选择 NAS 目录';
  byId('fTarget').placeholder = isImport ? '点击「浏览」逐层选择 NAS 目录' : '点击「浏览」逐层选择 USB 目录';
  const srcUsb = byId('fSource').value.toUpperCase().startsWith('USB:');
  const dstUsb = byId('fTarget').value.toUpperCase().startsWith('USB:');
  if (isImport && !(srcUsb && !dstUsb)) { byId('fSource').value = 'USB:'; byId('fTarget').value = ''; }
  if (!isImport && !(!srcUsb && dstUsb)) { byId('fSource').value = ''; byId('fTarget').value = 'USB:'; }
}
function openTaskModal(task) {
  editingId = task ? task.id : '';
  byId('taskModalTitle').textContent = task ? '编辑备份任务' : '新建备份任务';
  byId('fName').value = task ? task.name : '';
  let dir = task ? task.direction : 'import';
  if (task) {
    const srcUsb = (task.source || '').toUpperCase().startsWith('USB:');
    const dstUsb = (task.target || '').toUpperCase().startsWith('USB:');
    const inferred = srcUsb && !dstUsb ? 'import' : (!srcUsb && dstUsb ? 'export' : dir);
    if (inferred !== dir) {
      dir = inferred;
      notify('已按所选目录自动校正备份方向，保存后生效');
    }
  }
  byId('fDirection').value = dir;
  byId('fMode').value = task ? task.mode : 'versioned';
  byId('fSource').value = task ? task.source : 'USB:';
  byId('fTarget').value = task ? task.target : '';
  byId('fTrigger').value = task ? task.trigger : 'manual';
  byId('fUsbLabel').value = task ? (task.usbLabel || '') : '';
  const sc = (task && task.schedule) || {};
  byId('fSchedType').value = sc.type || 'daily';
  byId('fWeekday').value = String(sc.weekday == null ? 1 : sc.weekday);
  byId('fHour').value = sc.hour == null ? 2 : sc.hour;
  byId('fMinute').value = sc.minute == null ? 0 : sc.minute;
  const fl = (task && task.filters) || {};
  byId('fIncludeExts').value = fl.includeExts || '';
  byId('fExcludeExts').value = fl.excludeExts || '';
  byId('fMinSize').value = fl.minSizeMB || 0;
  byId('fMaxSize').value = fl.maxSizeMB || 0;
  byId('fConflict').value = task ? task.conflict : 'skip';
  byId('fKeepVersions').value = task ? task.keepVersions : 5;
  byId('fEnabled').checked = task ? task.enabled : true;
  byId('fIncludeHidden').checked = !!(fl.includeHidden);
  byId('fSmartRecycle').checked = task ? task.smartRecycle : true;
  byId('fDeleteSource').checked = task ? task.deleteSource : false;
  syncFormState();
  byId('taskModal').hidden = false;
}
function collectForm() {
  return {
    id: editingId || undefined,
    name: byId('fName').value.trim(),
    enabled: byId('fEnabled').checked,
    direction: byId('fDirection').value,
    mode: byId('fMode').value,
    source: byId('fSource').value.trim(),
    target: byId('fTarget').value.trim(),
    trigger: byId('fTrigger').value,
    usbLabel: byId('fUsbLabel').value.trim(),
    schedule: {
      type: byId('fSchedType').value,
      weekday: Number(byId('fWeekday').value),
      hour: Number(byId('fHour').value),
      minute: Number(byId('fMinute').value),
    },
    filters: {
      includeExts: byId('fIncludeExts').value.trim(),
      excludeExts: byId('fExcludeExts').value.trim(),
      minSizeMB: Number(byId('fMinSize').value) || 0,
      maxSizeMB: Number(byId('fMaxSize').value) || 0,
      includeHidden: byId('fIncludeHidden').checked,
    },
    conflict: byId('fConflict').value,
    keepVersions: Number(byId('fKeepVersions').value) || 5,
    smartRecycle: byId('fSmartRecycle').checked,
    deleteSource: byId('fDeleteSource').checked,
  };
}
async function saveTask() {
  const form = collectForm();
  if (!form.name) { notify('请填写任务名称', true); return; }
  if (!form.source || !form.target) { notify('请填写源目录和目标目录', true); return; }
  const doSave = async () => {
    try {
      let saved = await (editingId
        ? api('update_task', { id: editingId, ...form })
        : api('create_task', form));
      const savedId = editingId || (saved.task && saved.task.id) || '';
      const prev = editingId ? ((statusData && statusData.tasks) || []).find(t => t.id === editingId) : null;
      const sourceChanged = !editingId || !prev || prev.source !== form.source;
      byId('taskModal').hidden = true;
      notify('备份任务已保存');
      await refreshAll(true);
      if (savedId && sourceChanged) {
        timer(() => openConfirm('是否立刻备份',
          '任务「' + form.name + '」已保存，是否现在立刻执行一次备份？',
          async () => {
            try {
              notify('已提交任务，正在执行…');
              const d = await api('run_task', { id: savedId });
              const r = d.result || {};
              notify(r.ok
                ? ('备份完成：' + (r.files || 0) + ' 个文件 / ' + (r.bytesText || '0 B') + '，耗时 ' + (r.duration || 0) + ' 秒')
                : ('备份失败：' + (r.error || '未知错误')), !r.ok);
              await refreshAll(true);
            } catch (exc) { notify(exc.message || '执行失败', true); }
          }, '是，立刻备份', '否，暂不备份'), 1000);
      }
    } catch (exc) { notify(exc.message, true); }
  };
  if (form.deleteSource) {
    openConfirm('确认复制后删除源', '此任务在复制成功后会删除 USB 源目录中已校验一致的源文件，操作不可撤销。确定保存吗？', doSave);
  } else {
    await doSave();
  }
}

async function loadDir() {
  const usbSelect = byId('usbSelect');
  const mounts = (statusData && statusData.mounts) || [];
  usbSelect.hidden = dirRoot !== 'usb';
  usbSelect.innerHTML = mounts.map(m =>
    '<option value="' + esc(m.mountpoint) + '">' + esc(m.label || m.device) + '（' + esc(m.mountpoint) + '）</option>'
  ).join('');
  const prefix = dirRoot === 'usb' ? 'USB:' : '';
  const ref = dirPath || prefix;
  try {
    const d = await api('browse_dir', { ref: ref, mountpoint: usbSelect.value || '' });
    dirPath = d.ref || prefix;
    dirEntries = d.entries || [];
    byId('dirCurrent').textContent = dirPath || prefix;
    if (d.error) notify(d.error, true);
    const list = dirEntries.map(e =>
      '<div class="ub-dir-item" data-dir-go="' + esc(e.ref) + '"><span>📁</span><span class="ub-dir-name">' +
      esc(e.name) + '</span><span class="hg-field-hint">›</span></div>').join('');
    byId('dirList').innerHTML = list || '<p class="hg-field-hint">当前层没有子目录，可点击「选中当前目录」。</p>';
    byId('btnDirUp').disabled = !dirPath || dirPath === prefix;
  } catch (exc) {
    byId('dirList').innerHTML = '<p class="hg-field-hint">' + esc(exc.message) + '</p>';
    byId('btnDirUp').disabled = true;
  }
}
function openDirModal(fieldId) {
  dirFieldId = fieldId;
  const isImport = byId('fDirection').value === 'import';
  const wantUsb = isImport ? fieldId === 'fSource' : fieldId === 'fTarget';
  dirRoot = wantUsb ? 'usb' : 'nas';
  dirPath = wantUsb ? 'USB:' : '';
  const side = wantUsb ? 'USB 设备' : '机主数据目录';
  const role = fieldId === 'fSource' ? '源目录' : '目标目录';
  byId('dirTitle').textContent = '选择' + role + '（' + side + '）';
  byId('dirSubtitle').textContent = '方向已锁定在' + side + '，逐层点击进入，可选中当前层';
  doc.querySelectorAll('[data-root]').forEach(b => b.classList.toggle('is-active', b.getAttribute('data-root') === dirRoot));
  byId('dirModal').hidden = false;
  loadDir();
}
function dirUp() {
  const prefix = dirRoot === 'usb' ? 'USB:' : '';
  if (!dirPath || dirPath === prefix) return;
  const idx = dirPath.lastIndexOf('/');
  dirPath = idx < 0 ? prefix : dirPath.slice(0, idx);
  loadDir();
}

function bind() {
  byId('refresh').addEventListener('click', () => refreshAll(false));
  byId('btnNewTask2').addEventListener('click', () => openTaskModal(null));
  byId('btnRefreshLogs').addEventListener('click', () => loadLogs());
  doc.querySelectorAll('[data-page]').forEach(btn =>
    btn.addEventListener('click', () => switchPage(btn.getAttribute('data-page'))));
  doc.querySelectorAll('[data-modal-close]').forEach(btn =>
    btn.addEventListener('click', () => { byId(btn.getAttribute('data-modal-close')).hidden = true; }));
  doc.querySelectorAll('.hg-modal-overlay').forEach(overlay =>
    overlay.addEventListener('click', ev => { if (ev.target === overlay) overlay.hidden = true; }));
  byId('fDirection').addEventListener('change', syncFormState);
  byId('fMode').addEventListener('change', syncFormState);
  byId('fTrigger').addEventListener('change', syncFormState);
  byId('btnSaveTask').addEventListener('click', () => saveTask());
  byId('btnBrowseSource').addEventListener('click', () => openDirModal('fSource'));
  byId('btnBrowseTarget').addEventListener('click', () => openDirModal('fTarget'));
  doc.querySelectorAll('[data-root]').forEach(btn =>
    btn.addEventListener('click', () => {
      dirRoot = btn.getAttribute('data-root');
      dirPath = dirRoot === 'usb' ? 'USB:' : '';
      doc.querySelectorAll('[data-root]').forEach(b => b.classList.toggle('is-active', b === btn));
      loadDir();
    }));
  byId('usbSelect').addEventListener('change', () => { dirPath = 'USB:'; loadDir(); });
  byId('btnDirUp').addEventListener('click', dirUp);
  byId('btnDirMkdir').addEventListener('click', async () => {
    const name = byId('dirNewName').value.trim();
    if (!name) { notify('请先填写文件夹名称', true); return; }
    try {
      const res = await api('mkdir_dir', {
        ref: dirPath || (dirRoot === 'usb' ? 'USB:' : ''),
        mountpoint: dirRoot === 'usb' ? (byId('usbSelect').value || '') : '',
        name: name,
      });
      byId('dirNewName').value = '';
      notify(res.message || '文件夹已创建');
      await loadDir();
    } catch (exc) { notify(exc.message || '创建失败', true); }
  });
  byId('btnDirPick').addEventListener('click', () => {
    byId(dirFieldId).value = dirPath || (dirRoot === 'usb' ? 'USB:' : '');
    byId('dirModal').hidden = true;
  });
  byId('dirList').addEventListener('click', ev => {
    const item = ev.target.closest('[data-dir-go]');
    if (!item) return;
    dirPath = item.getAttribute('data-dir-go');
    loadDir();
  });
  byId('btnConfirmCancel').addEventListener('click', () => {
    byId('confirmModal').hidden = true; confirmCallback = null;
  });
  byId('btnConfirmOk').addEventListener('click', () => {
    const cb = confirmCallback;
    byId('confirmModal').hidden = true; confirmCallback = null;
    if (cb) cb();
  });

  doc.addEventListener('click', async ev => {
    const unmount = ev.target.closest('[data-unmount]');
    if (unmount) {
      const mp = unmount.getAttribute('data-unmount');
      openConfirm('安全弹出 USB', '将卸载 ' + mp + '。请先确认没有任务正在读写该设备。', async () => {
        try { await api('unmount_usb', { mountpoint: mp }); notify('USB 设备已安全弹出'); await refreshAll(true); }
        catch (exc) { notify(exc.message, true); }
      });
      return;
    }
    const run = ev.target.closest('[data-run]');
    if (run) {
      try {
        notify('已提交任务，正在执行…');
        const d = await api('run_task', { id: run.getAttribute('data-run') });
        const r = d.result || {};
        notify(r.ok
          ? ('备份完成：' + (r.files || 0) + ' 个文件 / ' + (r.bytesText || '0 B') + '，耗时 ' + (r.duration || 0) + ' 秒')
          : ('备份失败：' + (r.error || '未知错误')), !r.ok);
        await refreshAll(true);
        if (!byId('page-logs').hidden) loadLogs();
      } catch (exc) { notify(exc.message, true); }
      return;
    }
    const toggle = ev.target.closest('[data-toggle]');
    if (toggle) {
      try {
        await api('toggle_task', { id: toggle.getAttribute('data-toggle'),
          enabled: toggle.getAttribute('data-enabled') !== '1' });
        await refreshAll(true);
      } catch (exc) { notify(exc.message, true); }
      return;
    }
    const edit = ev.target.closest('[data-edit]');
    if (edit) {
      const t = ((statusData && statusData.tasks) || []).find(x => x.id === edit.getAttribute('data-edit'));
      if (t) openTaskModal(t);
      return;
    }
    const del = ev.target.closest('[data-del]');
    if (del) {
      const id = del.getAttribute('data-del');
      const t = ((statusData && statusData.tasks) || []).find(x => x.id === id);
      openConfirm('删除备份任务', '仅删除任务配置「' + (t ? t.name : id) + '」，不会删除已备份的文件。确定删除吗？', async () => {
        try { await api('delete_task', { id }); notify('任务已删除'); await refreshAll(true); }
        catch (exc) { notify(exc.message, true); }
      });
    }
  });
}

async function init() {
  try { initShell(); } catch (exc) { /* 保持默认布局 */ }
  bind();
  await refreshAll(false);
  timer(() => refreshAll(true), 12000);
}
if (doc.readyState === 'loading') doc.addEventListener('DOMContentLoaded', init);
else init();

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
