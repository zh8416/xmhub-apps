/* HDMI大屏投放 —— 投片与遥控界面（GPL-3.0-or-later）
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
      realm.XiaomiNasPluginUI['hdmicast'] = mountAdapter;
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
  const shell = byId('hcAppShell');
  if (!shell) return;
  const mode = detectChannel();
  shell.setAttribute('data-host-channel', mode);
  const port = byId('hcScrollport');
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
  if (page === 'files' && !browsePath) loadDir('');
  if (page === 'settings') renderSettings();
  if (page === 'banner') {
    refreshBanner();
    if (!dashLoaded) { dashLoaded = true; refreshDashData(); }
  }
}

// ---------------------------------------------------------------------
// 状态
// ---------------------------------------------------------------------
let st = { playStatus: 0, playStatusLabel: '空闲', running: false, file: '', currentIndex: 0,
           progress: 0, duration: 0, volume: -1, hdmi: { connected: false },
           alsaVolume: -1, alsaMutedByPlugin: false, muteAlways: true };
let cfg = {};
let queuePaths = [];
let browsePath = '';
let selectedPaths = new Set();
let lastPlayStatus = 0;
let statusBusy = false;
let gateToken = '';
try { gateToken = window.localStorage.getItem('hdmicast_gate_token') || ''; } catch (_) {}

async function api(action, data, opts) {
  opts = opts || {};
  const body = data ? Object.assign({}, data) : {};
  if (gateToken && !body.token) body.token = gateToken;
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
    catch (_) {
      if (response.status === 413) throw new Error('图片过大，超出网关单次请求上限，请重新选择图片');
      throw new Error(raw.trim().startsWith('<')
        ? '接口返回了网页，请重新打开插件。'
        : '设备返回的数据格式异常，请稍后刷新。');
    }
    if (!response.ok || (!result.ok && !opts.allowFail)) throw new Error((result && result.error) || '操作失败');
    return result;
  } catch (exc) {
    if (exc.name === 'AbortError') throw new Error('请求超时，请稍后重试');
    throw exc;
  } finally { clearTimer(guard); }
}

function fmtHMS(sec) {
  sec = Math.max(0, Math.round(Number(sec) || 0));
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = sec % 60;
  return (h ? h + ':' : '') + String(h ? m : m).padStart(h ? 2 : 1, '0') + ':' + String(s).padStart(2, '0');
}
function fmtSize(bytes) {
  bytes = Number(bytes) || 0;
  if (bytes >= 1024 * 1024 * 1024) return (bytes / 1024 / 1024 / 1024).toFixed(2) + ' GB';
  if (bytes >= 1024 * 1024) return (bytes / 1024 / 1024).toFixed(1) + ' MB';
  if (bytes >= 1024) return (bytes / 1024).toFixed(0) + ' KB';
  return bytes + ' B';
}

// ---------------------------------------------------------------------
// 状态轮询与渲染
// ---------------------------------------------------------------------
async function pollStatus() {
  if (statusBusy || !__alive) return;
  statusBusy = true;
  try {
    const res = await api('status');
    const prev = lastPlayStatus;
    st = Object.assign(st, res || {});
    lastPlayStatus = st.playStatus;
    renderStatus();
    if (prev === 1 || prev === 2) {
      if (st.playStatus === 3) {
        notify('播放已结束，系统音量已恢复');
        renderQueue();
      }
    }
  } catch (_) {}
  statusBusy = false;
}

function renderStatus() {
  const playing = st.playStatus === 1;
  const paused = st.playStatus === 2;
  const stopped = st.playStatus === 0 || st.playStatus === 3;
  const title = byId('nowTitle');
  const sub = byId('nowSub');
  const fileName = st.file ? st.file.split('/').pop() : '';
  if (title) title.textContent = playing ? (fileName || '播放中') : (paused ? (fileName || '已暂停') : '未在播放');
  if (sub) {
    if (playing || paused) {
      const dur = st.duration > 0 ? '，总时长 ' + fmtHMS(st.duration) : '';
      sub.textContent = (paused ? '已暂停，' : '正在通过 HDMI 播放') + '第 ' + (Number(st.currentIndex) + 1) + ' 条' + dur;
    } else {
      sub.textContent = '在「文件投放」页选择视频投到 HDMI 大屏';
    }
  }
  const chipHdmi = byId('chipHdmi');
  if (chipHdmi) {
    chipHdmi.textContent = 'HDMI ' + (st.hdmi && st.hdmi.connected ? '已连接' : '未连接');
    chipHdmi.className = 'hc-chip ' + (st.hdmi && st.hdmi.connected ? 'is-live' : '');
  }
  const chipRate = byId('chipRate');
  if (chipRate) chipRate.textContent = '倍速 ' + (currentRate ? currentRate : 1) + 'x';
  const chipMute = byId('chipMute');
  if (chipMute) {
    if (st.alsaMutedByPlugin) {
      chipMute.textContent = '系统已静音';
      chipMute.className = 'hc-chip is-muted';
    } else {
      chipMute.textContent = '系统音量 ' + (st.alsaVolume >= 0 ? st.alsaVolume : '—') + '/31';
      chipMute.className = 'hc-chip';
    }
  }
  const fill = byId('progressFill');
  if (fill && !dragging) {
    const ratio = st.duration > 0 ? Math.min(1, st.progress / st.duration) : 0;
    fill.style.width = (ratio * 100).toFixed(1) + '%';
  }
  if (!dragging) {
    const cur = byId('timeCur');
    const dur = byId('timeDur');
    if (cur) cur.textContent = fmtHMS(st.progress);
    if (dur) dur.textContent = st.duration > 0 ? fmtHMS(st.duration) : '0:00';
  }
  const stripHdmi = byId('stripHdmi');
  if (stripHdmi) stripHdmi.textContent = 'HDMI：' + (st.hdmi && st.hdmi.connected ? '已连接' : '未连接');
  const stripPlay = byId('stripPlay');
  if (stripPlay) stripPlay.textContent = '播放：' + st.playStatusLabel;
  const stripMute = byId('stripMute');
  if (stripMute) stripMute.textContent = st.alsaMutedByPlugin ? '静音：已开启' : '静音：未开启';
  const playBtn = byId('btnPlayToggle');
  if (playBtn) playBtn.textContent = playing ? '⏸ 暂停' : '⏯ 播放';
  renderQueueHighlight();
}

function renderQueue() {
  const wrap = byId('queueList');
  const count = byId('queueCount');
  if (!wrap) return;
  if (count) count.textContent = queuePaths.length + ' 个';
  if (!queuePaths.length) {
    wrap.innerHTML = '<div class="hc-empty" id="queueEmpty">还没有投放任务。在「文件投放」页选择视频后点击「投放所选」。</div>';
    return;
  }
  const playing = st.playStatus === 1;
  const paused = st.playStatus === 2;
  wrap.innerHTML = queuePaths.map((p, i) => {
    const name = p.split('/').pop();
    const isCurrent = (playing || paused) && Number(st.currentIndex) === i;
    return '<div class="hc-queue-item' + (isCurrent ? ' is-current' : '') + '">' +
      '<span class="hc-queue-idx">' + (i + 1) + '</span>' +
      '<span class="hc-queue-name" title="' + esc(p) + '">' + esc(name) + '</span>' +
      (isCurrent ? '<span class="hc-chip is-live">播放中</span>' : '') +
      '</div>';
  }).join('');
}
function renderQueueHighlight() {
  renderQueue();
}

// ---------------------------------------------------------------------
// 遥控
// ---------------------------------------------------------------------
let currentRate = 1;
const RATE_STEPS = [1, 1.25, 1.5, 2];

async function sendControl(action, value) {
  try {
    return await api('control', { action: action, value: value });
  } catch (exc) {
    notify(exc.message || '控制失败', true);
    throw exc;
  }
}
async function togglePlay() {
  const playing = st.playStatus === 1;
  await sendControl(playing ? 'pause' : 'play');
  timer(pollStatus, 500);
}
async function cycleRate() {
  const idx = RATE_STEPS.indexOf(currentRate);
  const next = RATE_STEPS[(idx + 1) % RATE_STEPS.length];
  currentRate = next;
  try {
    await sendControl('setRate', next);
    notify('已切换为 ' + next + 'x 倍速');
  } catch (_) {
    currentRate = 1;
  }
  renderStatus();
}
async function stopPlayback() {
  try {
    await sendControl('stop');
    notify('已停止播放');
  } catch (_) {}
  timer(pollStatus, 800);
}
async function toggleAlsaMute() {
  try {
    const res = await api('alsa', { action: st.alsaMutedByPlugin ? 'unmute' : 'mute' });
    st.alsaMutedByPlugin = !!res.muted;
    notify(res.muted ? '已静音系统输出（原音量已记录）' : '已恢复系统音量');
    renderStatus();
  } catch (exc) {
    notify(exc.message || '静音操作失败', true);
  }
}

let dragging = false, dragRatio = 0;
function ratioFromEvent(track, ev) {
  const r = track.getBoundingClientRect();
  const x = (ev.clientX - r.left) / (r.width || 1);
  return Math.max(0, Math.min(1, x));
}
function renderProgressPreview(sec) {
  const fill = byId('progressFill');
  const cur = byId('timeCur');
  if (fill && st.duration > 0) fill.style.width = (Math.min(1, sec / st.duration) * 100).toFixed(1) + '%';
  if (cur) cur.textContent = fmtHMS(sec);
}
function bindProgressDrag() {
  const track = byId('progressTrack');
  if (!track) return;
  track.addEventListener('pointerdown', ev => {
    if (!(st.duration > 0)) return;
    dragging = true;
    dragRatio = ratioFromEvent(track, ev);
    try { track.setPointerCapture(ev.pointerId); } catch (_) {}
    renderProgressPreview(dragRatio * st.duration);
  });
  track.addEventListener('pointermove', ev => {
    if (!dragging) return;
    dragRatio = ratioFromEvent(track, ev);
    renderProgressPreview(dragRatio * st.duration);
  });
  track.addEventListener('pointerup', async ev => {
    if (!dragging) return;
    dragging = false;
    const ms = Math.round(dragRatio * st.duration * 1000);
    try {
      await sendControl('setPoint', ms);
      notify('已跳转到 ' + fmtHMS(ms / 1000));
    } catch (_) {}
    timer(pollStatus, 600);
  });
  track.addEventListener('pointercancel', () => { dragging = false; pollStatus(); });
}

// ---------------------------------------------------------------------
// 文件浏览与投放
// ---------------------------------------------------------------------
async function loadDir(path) {
  const list = byId('fileList');
  const crumbs = byId('crumbs');
  if (!list) return;
  try {
    const res = await api('browse', { path: path });
    browsePath = res.path || '';
    renderCrumbs(res.roots);
    renderFiles(res.entries || []);
  } catch (exc) {
    if (list) list.innerHTML = '<div class="hc-empty">' + esc(exc.message || '无法读取目录') + '</div>';
    if (crumbs) crumbs.innerHTML = '';
  }
}
function renderCrumbs(isRoots) {
  const crumbs = byId('crumbs');
  if (!crumbs) return;
  let html = '<button type="button" data-crumb="">数据目录</button>';
  if (browsePath) {
    const parts = browsePath.split('/').filter(Boolean);
    let acc = '';
    for (const part of parts) {
      acc += '/' + part;
      html += '<span>/</span><button type="button" data-crumb="' + esc(acc) + '">' + esc(part) + '</button>';
    }
    html += '<span class="hc-chip">上级</span>';
    const parent = browsePath.slice(0, browsePath.lastIndexOf('/')) || '';
    html = '<button type="button" data-crumb="' + esc(parent) + '">⬅ 上级</button>' + html;
  } else {
    html += '<span class="hg-field-hint">以下为自动发现的数据池目录，可在「设置」中自定义</span>';
  }
  crumbs.innerHTML = html;
}
function renderFiles(entries) {
  const list = byId('fileList');
  if (!list) return;
  if (!entries.length) {
    list.innerHTML = '<div class="hc-empty">此目录没有视频 / 图片文件，也没有子目录。</div>';
    return;
  }
  list.innerHTML = entries.map(e => {
    const kind = e.kind === 'dir' ? 'dir' : e.kind;
    const icon = kind === 'dir' ? '📁' : (e.kind === 'video' ? '🎬' : '🖼');
    const selected = selectedPaths.has(e.path);
    const meta = e.kind === 'dir' ? '目录' : fmtSize(e.size);
    const cls = ['hc-file-item', kind === 'dir' ? 'is-dir' : '', e.kind === 'video' ? 'is-video' : '',
                 selected ? 'is-selected' : ''].filter(Boolean).join(' ');
    const right = e.kind === 'dir' ? '<span class="hc-file-meta">进入 ›</span>'
      : '<span class="hc-file-check">✓</span>';
    return '<div class="' + cls + '" data-entry-kind="' + kind + '" data-path="' + esc(e.path) + '">' +
      '<span class="hc-file-icon">' + icon + '</span>' +
      '<div class="hc-file-main"><div class="hc-file-name">' + esc(e.name) + '</div>' +
      '<div class="hc-file-meta">' + meta + '</div></div>' + right + '</div>';
  }).join('');
}
function updateCastHint() {
  const hint = byId('castHint');
  if (hint) hint.textContent = '已选 ' + selectedPaths.size + ' 个视频（最多 ' + (cfg.maxPlaylist || 20) + ' 个，可连播）';
}
async function castSelected(force) {
  if (!selectedPaths.size) { notify('请先选择至少一个视频文件', true); return; }
  const paths = Array.from(selectedPaths);
  setPending('正在检查规格并投放…');
  try {
    const res = await api('cast', { paths: paths, startIndex: 0, force: !!force }, { allowFail: true });
    if (res.ok === false && res.rejected && res.rejected.length && !force) {
      // 全部被预检拦截：询问是否强制交给系统播放器
      setPending('');
      const first = res.rejected[0];
      const msg = (first.reason || '超出解码规格');
      if (window.confirm('所选文件超出 HDMI 直连解码规格，系统可能拒绝播放或严重卡顿。\n\n' + msg + '\n\n仍要强制投放吗？')) {
        return castSelected(true);
      }
      return;
    }
    queuePaths = res.accepted || paths;
    selectedPaths.clear();
    updateCastHint();
    renderQueue();
    setPending('');
    if (res.rejected && res.rejected.length) {
      const first = res.rejected[0];
      notify('已投放 ' + queuePaths.length + ' 个；' + res.rejected.length + ' 个被拦截：' + (first.name || first.path || '') + ' ' + (first.reason || ''), true);
    } else {
      notify('已投放到 HDMI 大屏' + (res.mutedByAlsa ? '（静音播放）' : ''));
    }
    switchPage('remote');
    timer(pollStatus, 800);
  } catch (exc) {
    setPending('');
    notify(exc.message || '投放失败', true);
  }
}

// ---------------------------------------------------------------------
// 设置
// ---------------------------------------------------------------------
async function renderSettings() {
  try {
    const res = await api('settings');
    cfg = res.config || {};
  } catch (_) {}
  const set = (id, v) => { const el = byId(id); if (el) el.checked = !!v; };
  set('cfgMuteAlways', cfg.muteAlways);
  set('cfgZeroVolume', cfg.zeroPlayerVolume);
  set('cfgRestore', cfg.restoreAlsaOnStop);
  set('cfgGateEnabled', cfg.gateEnabled);
  set('cfgCecEnabled', cfg.cecEnabled);
  set('cfgCecAutoWake', cfg.cecAutoWake);
  set('cfgLiveDashboard', cfg.liveDashboard);
  const liveSel = byId('cfgLiveInterval');
  if (liveSel) liveSel.value = String(cfg.liveRefreshSec || 3);
  const maxEl = byId('cfgMaxPlaylist');
  if (maxEl) maxEl.value = cfg.maxPlaylist || 20;
  const rootsEl = byId('cfgRoots');
  if (rootsEl) rootsEl.value = (cfg.allowRoots || []).join('\n');
  updateCastHint();
  refreshCec();
}
async function saveSettings() {
  const rootsRaw = (byId('cfgRoots') && byId('cfgRoots').value) || '';
  const payload = {
    config: {
      muteAlways: !!(byId('cfgMuteAlways') && byId('cfgMuteAlways').checked),
      zeroPlayerVolume: !!(byId('cfgZeroVolume') && byId('cfgZeroVolume').checked),
      restoreAlsaOnStop: !!(byId('cfgRestore') && byId('cfgRestore').checked),
      gateEnabled: !!(byId('cfgGateEnabled') && byId('cfgGateEnabled').checked),
      cecEnabled: !!(byId('cfgCecEnabled') && byId('cfgCecEnabled').checked),
      cecAutoWake: !!(byId('cfgCecAutoWake') && byId('cfgCecAutoWake').checked),
      liveDashboard: !!(byId('cfgLiveDashboard') && byId('cfgLiveDashboard').checked),
      liveRefreshSec: Number(byId('cfgLiveInterval') && byId('cfgLiveInterval').value) || 3,
      maxPlaylist: Number(byId('cfgMaxPlaylist') && byId('cfgMaxPlaylist').value) || 20,
      allowRoots: rootsRaw.split(/\r?\n/).map(s => s.trim()).filter(Boolean),
    }
  };
  try {
    const res = await api('save_settings', payload);
    cfg = res.config || cfg;
    notify('设置已保存');
    st.muteAlways = cfg.muteAlways;
    const lockBtn = byId('btnGateLock');
    if (lockBtn) lockBtn.hidden = !cfg.gateEnabled;
    pollStatus();
    refreshCec();
    refreshBanner();
  } catch (exc) {
    notify(exc.message || '保存失败', true);
  }
}

// ---------------------------------------------------------------------
// 可选门禁
// ---------------------------------------------------------------------
function showLockGate(msg) {
  const gate = byId('lockGate');
  if (gate) gate.hidden = false;
  const err = byId('gateError');
  if (err) { err.hidden = !msg; err.textContent = msg || ''; }
  const pw = byId('gatePassword');
  if (pw) { pw.value = ''; timer(() => pw.focus(), 60); }
}
function hideLockGate() {
  const gate = byId('lockGate');
  if (gate) gate.hidden = true;
  const err = byId('gateError');
  if (err) err.hidden = true;
}
async function unlockGate() {
  const pw = byId('gatePassword');
  const password = pw ? pw.value : '';
  try {
    const res = await api('auth_unlock', { password: password });
    gateToken = res.token || '';
    try { window.localStorage.setItem('hdmicast_gate_token', gateToken); } catch (_) {}
    hideLockGate();
    notify('已解锁');
    await bootContent();
  } catch (exc) {
    const err = byId('gateError');
    if (err) { err.hidden = false; err.textContent = exc.message || '解锁失败'; }
  }
}
async function initGate() {
  try {
    const res = await api('auth_status', { token: gateToken });
    if (res.gateEnabled && !res.unlocked) {
      gateToken = '';
      try { window.localStorage.removeItem('hdmicast_gate_token'); } catch (_) {}
      showLockGate('');
      return false;
    }
  } catch (exc) {
    showLockGate(exc.message || '无法检查门禁状态');
    return false;
  }
  const lockBtn = byId('btnGateLock');
  if (lockBtn) lockBtn.hidden = !(res && res.gateEnabled);
  hideLockGate();
  return true;
}

async function lockGateNow() {
  try { await api('auth_lock', { token: gateToken }); } catch (_) {}
  gateToken = '';
  try { window.localStorage.removeItem('hdmicast_gate_token'); } catch (_) {}
  const lockBtn = byId('btnGateLock');
  if (lockBtn) lockBtn.hidden = true;
  showLockGate('');
}

// ---------------------------------------------------------------------
// CEC 预配置
// ---------------------------------------------------------------------
async function refreshCec() {
  let res;
  try { res = await api('cec_status'); } catch (_) { return; }
  const box = byId('cecConfigBox');
  const actions = byId('cecActions');
  const text = byId('cecStatusText');
  const hasCec = !!(res && res.hasPeer);
  if (box) box.hidden = !hasCec;
  if (actions) actions.hidden = !(hasCec && cfg.cecEnabled);
  if (text) {
    if (!res.available) text.textContent = '当前设备未检测到 CEC 接口（纯显示器正常），已预配置，接入支持 CEC 的电视后自动启用。';
    else if (hasCec) text.textContent = '已检测到 CEC 设备：' + (res.devices || []).join('；');
    else text.textContent = 'CEC 接口存在，但当前未检测到电视等 CEC 设备（纯显示器正常），相关功能已预配置并自动隐藏。';
  }
}

// ---------------------------------------------------------------------
// 待机初始页自定义
// ---------------------------------------------------------------------
async function refreshBanner() {
  let res;
  try { res = await api('banner_status'); } catch (_) { return; }
  const s = (id, txt, cls) => {
    const el = byId(id);
    if (!el) return;
    el.textContent = txt;
    if (cls !== undefined) el.className = 'hc-chip' + (cls ? ' ' + cls : '');
  };
  s('chipBannerState', '状态：' + (res.customized ? '已自定义' : '系统默认'), res.customized ? 'is-live' : '');
  s('chipBannerBackup', '原图备份：' + (res.hasBackup ? '已备份' : '未备份'), res.hasBackup ? 'is-muted' : 'is-warn');
  s('chipWeston', '显示服务：' + (res.westonActive ? '正常' : '异常'), res.westonActive ? '' : 'is-warn');
  try {
    const live = await api('live_status');
    s('chipLiveState', '实时看板：' + (live.running ? '运行中（' + live.interval + '秒）' : '未开启'),
      live.running ? 'is-live' : '');
    if (live.enabled !== undefined) {
      const cb = byId('cfgLiveDashboard');
      if (cb) cb.checked = !!live.enabled;
      const sel = byId('cfgLiveInterval');
      if (sel) sel.value = String(live.interval || 3);
    }
  } catch (_) {}
}
async function uploadBanner(file) {
  if (!file) return;
  if (file.size > 12 * 1024 * 1024) { notify('图片不能超过 12MB', true); return; }
  setPending('正在处理并上传图片…');
  try {
    // 浏览器侧先居中裁切缩放到 1920x1080，再分片上传（网关单次 POST 上限 64KB）
    const dataUrl = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const img = new Image();
        img.onload = () => {
          try {
            const c = document.createElement('canvas');
            c.width = 1920; c.height = 1080;
            const ctx = c.getContext('2d');
            const scale = Math.max(1920 / (img.width || 1), 1080 / (img.height || 1));
            const w = (img.width || 1) * scale, h = (img.height || 1) * scale;
            ctx.fillStyle = '#000000';
            ctx.fillRect(0, 0, 1920, 1080);
            ctx.drawImage(img, (1920 - w) / 2, (1080 - h) / 2, w, h);
            resolve(c.toDataURL('image/jpeg', 0.88));
          } catch (err) { reject(new Error('图片处理失败：' + (err.message || err))); }
        };
        img.onerror = () => reject(new Error('图片解码失败，请换一张 JPG/PNG'));
        img.src = String(reader.result || '');
      };
      reader.onerror = () => reject(new Error('图片读取失败'));
      reader.readAsDataURL(file);
    });
    const b64 = String(dataUrl).split(',')[1] || '';
    if (!b64) throw new Error('图片数据为空');
    const CHUNK = 28 * 1024;
    const total = Math.max(1, Math.ceil(b64.length / CHUNK));
    await api('banner_upload_begin', { total: total });
    for (let i = 0; i < total; i++) {
      await api('banner_upload_chunk', {
        index: i, total: total, data: b64.slice(i * CHUNK, (i + 1) * CHUNK)
      });
    }
    const res = await api('banner_apply', {}, { timeout: 60000 });
    cfg.customBanner = res.customized;
    setPending('');
    notify('初始页已更换（播放停止后生效）');
    refreshBanner();
  } catch (exc) {
    setPending('');
    notify(exc.message || '更换初始页失败', true);
  }
}
async function resetBanner() {
  setPending('正在恢复系统原图…');
  try {
    await api('banner_reset', {}, { timeout: 60000 });
    cfg.customBanner = false;
    setPending('');
    notify('已恢复系统初始页');
    refreshBanner();
  } catch (exc) {
    setPending('');
    notify(exc.message || '恢复失败', true);
  }
}

let dashLoaded = false;
async function refreshDashData() {
  const set = (id, txt, cls) => {
    const el = byId(id);
    if (el) { el.textContent = txt; if (cls !== undefined) el.className = 'hc-chip' + (cls ? ' ' + cls : ''); }
  };
  set('chipDashCpu', 'CPU：采集中…');
  try {
    const res = await api('dashboard_data', {}, { timeout: 20000 });
    const d = res.data || {};
    set('chipDashCpu', 'CPU：' + d.cpu + '% · 负载 ' + (d.load ? d.load[0].toFixed(2) : '—'));
    set('chipDashMem', '内存：' + d.memPct + '% · 可用 ' + d.memFree + ' GB');
    set('chipDashPool', '存储池：' + (d.pool ? d.pool.pct : '—') + '% · 可用 ' + (d.pool ? (d.pool.avail / 1024).toFixed(1) : '—') + ' TB');
    const disks = d.disks || [];
    const ok = disks.every(x => x.health === 'PASSED');
    set('chipDashDisk', '硬盘：' + disks.length + ' 块 · ' + (ok ? 'SMART 正常' : '需检查'), ok ? 'is-live' : 'is-warn');
    const hint = byId('dashHint');
    if (hint) hint.textContent = '数据时间：' + d.time + ' · 请先停止正在播放的视频';
  } catch (exc) {
    set('chipDashCpu', 'CPU：采集失败', 'is-warn');
    notify(exc.message || '监控数据采集失败', true);
  }
}
async function showDashboard() {
  setPending('正在生成 NAS 监控看板并投到待机页…');
  try {
    const res = await api('dashboard_show', {}, { timeout: 60000 });
    cfg.customBanner = res.customized;
    setPending('');
    notify('NAS 监控看板已投到 HDMI 待机页（先停止播放后查看）');
    refreshBanner();
    refreshDashData();
  } catch (exc) {
    setPending('');
    notify(exc.message || '生成看板失败', true);
  }
}

let bannerBrowsePath = '';
let bannerSelectedPath = '';
async function loadBannerDir(path) {
  const list = byId('bannerFileList');
  const crumbs = byId('bannerCrumbs');
  if (!list) return;
  try {
    const res = await api('browse_images', { path: path || '' });
    bannerBrowsePath = res.path || '';
    let html = '<button type="button" data-bcrumb="">数据目录</button>';
    if (bannerBrowsePath) {
      const parent = bannerBrowsePath.slice(0, bannerBrowsePath.lastIndexOf('/')) || '';
      html = '<button type="button" data-bcrumb="' + esc(parent) + '">⬅ 上级</button>' + html;
      const parts = bannerBrowsePath.split('/').filter(Boolean);
      let acc = '';
      for (const part of parts) {
        acc += '/' + part;
        html += '<span>/</span><button type="button" data-bcrumb="' + esc(acc) + '">' + esc(part) + '</button>';
      }
    }
    if (crumbs) crumbs.innerHTML = html;
    const entries = res.entries || [];
    if (!entries.length) {
      list.innerHTML = '<div class="hc-empty">此目录没有图片或子目录</div>';
    } else {
      list.innerHTML = entries.map(e => {
        if (e.kind === 'dir') {
          return '<div class="hc-file-item is-dir" role="button" tabindex="0" data-bdir="' + esc(e.path) + '">'
            + '<span class="hc-file-icon">📁</span><div class="hc-file-main"><div class="hc-file-name">' + esc(e.name) + '</div></div></div>';
        }
        const selected = bannerSelectedPath === e.path;
        return '<div class="hc-file-item' + (selected ? ' is-selected' : '') + '" role="button" tabindex="0" data-bimage="' + esc(e.path) + '">'
          + '<span class="hc-file-icon">🖼</span><div class="hc-file-main"><div class="hc-file-name">' + esc(e.name) + '</div>'
          + '<div class="hc-file-meta">' + (e.size ? (e.size / 1024 / 1024).toFixed(2) + ' MB' : '') + '</div></div>'
          + '<span class="hc-file-check">✓</span></div>';
      }).join('');
    }
    updateBannerPickHint();
  } catch (exc) {
    if (list) list.innerHTML = '<div class="hc-empty">' + esc(exc.message || '无法读取目录') + '</div>';
    if (crumbs) crumbs.innerHTML = '';
  }
}
function updateBannerPickHint() {
  const hint = byId('bannerPickHint');
  if (hint) hint.textContent = bannerSelectedPath
    ? '已选：' + bannerSelectedPath.split('/').pop()
    : '点击照片选中，再点「设为初始页」';
}
async function useBannerSelected() {
  if (!bannerSelectedPath) { notify('请先点选一张照片', true); return; }
  setPending('正在设置 NAS 照片为初始页…');
  try {
    const res = await api('banner_from_file', { path: bannerSelectedPath }, { timeout: 60000 });
    cfg.customBanner = res.customized;
    setPending('');
    notify('已将 NAS 照片设为初始页');
    refreshBanner();
    const picker = byId('bannerPicker');
    if (picker) picker.hidden = true;
  } catch (exc) {
    setPending('');
    notify(exc.message || '设置失败', true);
  }
}

// ---------------------------------------------------------------------
// 事件绑定
// ---------------------------------------------------------------------
function bindEvents() {
  doc.addEventListener('click', ev => {
    const target = ev.target;
    if (!target || !target.closest) return;
    const pageBtn = target.closest('[data-page]');
    if (pageBtn) { switchPage(pageBtn.getAttribute('data-page')); return; }
    const crumb = target.closest('[data-crumb]');
    if (crumb) { loadDir(crumb.getAttribute('data-crumb')); return; }
    const bcrumb = target.closest('[data-bcrumb]');
    if (bcrumb) { loadBannerDir(bcrumb.getAttribute('data-bcrumb')); return; }
    const bdir = target.closest('[data-bdir]');
    if (bdir) { loadBannerDir(bdir.getAttribute('data-bdir')); return; }
    const bimage = target.closest('[data-bimage]');
    if (bimage) {
      bannerSelectedPath = bimage.getAttribute('data-bimage');
      doc.querySelectorAll('[data-bimage]').forEach(el => el.classList.toggle('is-selected', el === bimage));
      updateBannerPickHint();
      return;
    }
    const entry = target.closest('[data-entry-kind]');
    if (entry) {
      const kind = entry.getAttribute('data-entry-kind');
      const path = entry.getAttribute('data-path');
      if (kind === 'dir') { loadDir(path); return; }
      if (kind === 'video') {
        if (selectedPaths.has(path)) selectedPaths.delete(path);
        else {
          if (selectedPaths.size >= (cfg.maxPlaylist || 20)) { notify('最多选择 ' + (cfg.maxPlaylist || 20) + ' 个文件', true); return; }
          selectedPaths.add(path);
        }
        entry.classList.toggle('is-selected', selectedPaths.has(path));
        updateCastHint();
        return;
      }
    }
  });

  const bind = (id, fn) => { const el = byId(id); if (el) el.addEventListener('click', fn); };
  bind('refresh', () => { pollStatus(); if (browsePath !== null) loadDir(browsePath); });
  bind('btnPlayToggle', () => togglePlay());
  bind('btnPrev', () => sendControl('previous').then(() => timer(pollStatus, 600)).catch(() => {}));
  bind('btnNext', () => sendControl('next').then(() => timer(pollStatus, 600)).catch(() => {}));
  bind('btnForward', () => sendControl('forward').then(() => timer(pollStatus, 500)).catch(() => {}));
  bind('btnBackward', () => sendControl('backward').then(() => timer(pollStatus, 500)).catch(() => {}));
  bind('btnRate', () => cycleRate());
  bind('btnVolUp', () => api('volume', { value: Math.min(1, (st.volume >= 0 ? st.volume : 0.5) + 0.2) }).then(renderStatus).catch(exc => notify(exc.message, true)));
  bind('btnVolDown', () => api('volume', { value: Math.max(0, Math.max(0, st.volume) - 0.2) }).then(renderStatus).catch(exc => notify(exc.message, true)));
  bind('btnMuteAlsa', () => toggleAlsaMute());
  bind('btnStop', () => stopPlayback());
  bind('btnStopAll', () => stopPlayback());
  bind('btnClearSel', () => { selectedPaths.clear(); updateCastHint(); loadDir(browsePath); });
  bind('btnCast', () => castSelected());
  bind('btnSaveSettings', () => saveSettings());
  bind('btnSaveSettings2', () => saveSettings());
  bind('btnBannerUpload', () => { const f = byId('bannerFileInput'); if (f) f.click(); });
  bind('btnBannerReset', () => resetBanner());
  bind('btnDashData', () => refreshDashData());
  bind('btnLiveApply', () => saveSettings());
  bind('btnDashboardShow', () => showDashboard());
  bind('btnBannerPick', () => {
    const picker = byId('bannerPicker');
    if (picker) picker.hidden = false;
    loadBannerDir('');
  });
  bind('btnBannerPickClose', () => { const picker = byId('bannerPicker'); if (picker) picker.hidden = true; });
  bind('btnBannerUseSelected', () => useBannerSelected());
  bind('btnGateUnlock', () => unlockGate());
  bind('btnGateLock', () => lockGateNow());
  bind('btnCecWake', () => api('cec_control', { action: 'wake' }).then(() => notify('已发送唤醒指令')).catch(exc => notify(exc.message, true)));
  bind('btnCecPlay', () => api('cec_control', { action: 'play' }).then(() => notify('已发送 CEC 播放指令')).catch(exc => notify(exc.message, true)));
  bind('btnCecPause', () => api('cec_control', { action: 'pause' }).then(() => notify('已发送 CEC 暂停指令')).catch(exc => notify(exc.message, true)));
  bind('btnCecStandby', () => api('cec_control', { action: 'standby' }).then(() => notify('已发送电视待机指令')).catch(exc => notify(exc.message, true)));
  const fileInput = byId('bannerFileInput');
  if (fileInput) fileInput.addEventListener('change', () => {
    const f = fileInput.files && fileInput.files[0];
    if (f) uploadBanner(f);
    fileInput.value = '';
  });
  const gatePw = byId('gatePassword');
  if (gatePw) gatePw.addEventListener('keydown', ev => {
    if (ev.key === 'Enter') { ev.preventDefault(); unlockGate(); }
  });

  bindProgressDrag();
}

// ---------------------------------------------------------------------
// 启动
// ---------------------------------------------------------------------
let bootStarted = false;
async function bootContent() {
  if (bootStarted) return;
  bootStarted = true;
  try {
    const res = await api('settings');
    cfg = res.config || {};
  } catch (_) { cfg = { maxPlaylist: 20, muteAlways: true }; }
  renderSettings();
  await pollStatus();
  const tick = () => {
    if (!__alive) return;
    pollStatus();
    timer(tick, 2000);
  };
  timer(tick, 2000);
}

async function boot() {
  try { initShell(); } catch (exc) { showError('界面初始化异常：' + (exc.message || exc)); }
  try { bindEvents(); } catch (exc) { showError('事件绑定异常：' + (exc.message || exc)); }
  if (await initGate()) await bootContent();
}

boot();

  return function unmountPlugin() {
    __alive = false;
    __timers.forEach(h => window.clearTimeout(h));
    __timers.clear();
    try { clearTimer(toastTimer); } catch (_) {}
    try { if (window.__XMHUB_ACTIVE_STOP__ === unmountPlugin) window.__XMHUB_ACTIVE_STOP__ = null; } catch (_) {}
  };
}
})();
