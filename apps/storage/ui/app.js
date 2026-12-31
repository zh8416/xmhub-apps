/* 存储与重复文件治理 —— 用户数据治理界面（GPL-3.0-or-later）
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
      realm.XiaomiNasPluginUI['storage'] = mountAdapter;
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
let toastTimer = null, busy = false, scanData = null, trashData = null;
let previewItems = [], previewIndex = 0, confirmCallback = null, copyPathText = '';
let previewBlobUrl = '', pathDeleteRel = '', scopeOptions = [], activeScopeRow = null;
let videoPlayer = null;
let previewToken = 0, previewPollTimer = null, dirPath = '';
const PREVIEW_QUALITY = 'direct';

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
  const shell = byId('storageAppShell');
  if (!shell) return;
  const mode = detectChannel();
  shell.setAttribute('data-host-channel', mode);
  const port = byId('storageScrollport');
  if (mode !== 'desktop_micro_app' && port) {
    const anchor = byId('toastHost');
    if (anchor && anchor.parentNode) shell.appendChild(anchor);
    while (port.firstChild) shell.insertBefore(port.firstChild, anchor);
    port.remove();
  }
  installViewport(shell, mode);
  byId('stripChannel').textContent = '通道：' + channelLabel(mode);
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
function esc(text) {
  return String(text == null ? '' : text).replace(/[&<>"']/g, c => (
    {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function pill(text, tone) {
  const cls = tone === 'ok' ? 'hg-pill-ok'
    : tone === 'warn' ? 'hg-pill-warn'
    : tone === 'danger' ? 'hg-pill-danger'
    : tone === 'system' ? 'hg-pill-system' : 'hg-pill-neutral';
  return '<span class="hg-dm-status-pill ' + cls + '">' + esc(text) + '</span>';
}
function infoRow(label, value) {
  return '<div class="st-row"><span>' + esc(label) + '</span><span>' + value + '</span></div>';
}
function shorten(text, max) {
  const s = String(text == null ? '' : text);
  if (s.length <= max) return s;
  const head = Math.ceil((max - 1) * 0.55);
  const tail = max - 1 - head;
  return s.slice(0, head) + '…' + s.slice(-tail);
}
function fmtSize(n) {
  const v = Number(n) || 0;
  if (v >= 1099511627776) return (v / 1099511627776).toFixed(2) + ' TB';
  if (v >= 1073741824) return (v / 1073741824).toFixed(2) + ' GB';
  if (v >= 1048576) return (v / 1048576).toFixed(1) + ' MB';
  if (v >= 1024) return (v / 1024).toFixed(1) + ' KB';
  return v + ' B';
}
function fmtTime(ms) {
  if (!ms) return '—';
  const d = new Date(Number(ms) > 1e12 ? Number(ms) : Number(ms) * 1000);
  return isNaN(d.getTime()) ? '—' : d.toLocaleString('zh-CN', { hour12: false });
}
function fmtDate(sec) {
  if (!sec) return '日期未知';
  const d = new Date(Number(sec) * 1000);
  if (isNaN(d.getTime())) return '日期未知';
  const p = n => String(n).padStart(2, '0');
  return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
}
function showError(message) {
  const box = byId('error');
  box.textContent = message || '';
  box.hidden = !message;
}
function showPending(message) {
  const box = byId('pending');
  box.textContent = message || '';
  box.hidden = !message;
}
function notify(message, error) {
  clearTimer(toastTimer);
  const host = byId('toastHost');
  const toast = byId('toast');
  toast.querySelector('.hg-toast-text').textContent = message;
  toast.className = 'hg-toast-banner ' + (error ? 'hg-modal-warn-box is-entering' : 'hg-modal-info-box is-entering');
  host.hidden = false;
  toastTimer = timer(() => { host.hidden = true; }, error ? 10000 : 5000);
}
async function api(action, data) {
  const controller = new AbortController();
  const guard = timer(() => controller.abort(), 60000);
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
function apiAsset(rel) {
  return new URL('api/' + rel, API_BASE).toString();
}
function openPathModal(rel, abs, allowDelete) {
  copyPathText = abs || '';
  pathDeleteRel = allowDelete ? (rel || '') : '';
  byId('pathRel').textContent = rel || '—';
  byId('pathAbs').textContent = copyPathText || '—';
  byId('btnDeleteFile').hidden = !allowDelete;
  byId('pathModal').hidden = false;
}
function openConfirm(title, text, callback) {
  byId('confirmTitle').textContent = title;
  byId('confirmText').textContent = text;
  byId('confirmCheck').checked = false;
  confirmCallback = callback;
  byId('confirmModal').hidden = false;
}
function stopMedia() {
  previewToken += 1;
  if (previewPollTimer) { clearTimer(previewPollTimer); previewPollTimer = null; }
  if (document.fullscreenElement || document.webkitFullscreenElement) {
    if (document.exitFullscreen) document.exitFullscreen().catch(() => {});
    else if (document.webkitExitFullscreen) document.webkitExitFullscreen();
  }
  if (videoPlayer) {
    if (videoPlayer.controller) videoPlayer.controller.abort();
    if (videoPlayer.blobUrl) URL.revokeObjectURL(videoPlayer.blobUrl);
    if (videoPlayer.onResize) window.removeEventListener('resize', videoPlayer.onResize);
    if (videoPlayer.onFullscreen) {
      document.removeEventListener('fullscreenchange', videoPlayer.onFullscreen);
      document.removeEventListener('webkitfullscreenchange', videoPlayer.onFullscreen);
    }
    videoPlayer = null;
  }
  const body = byId('previewBody');
  body.querySelectorAll('video, audio').forEach(media => {
    try { media.pause(); media.removeAttribute('src'); media.load(); } catch (_) {}
  });
  if (previewBlobUrl) {
    URL.revokeObjectURL(previewBlobUrl);
    previewBlobUrl = '';
  }
  body.innerHTML = '';
}
function closePreview() {
  stopMedia();
  byId('previewModal').hidden = true;
  api('cancel_preview', {}).catch(() => {});
}
async function openPreview(items, index) {
  stopMedia();
  previewItems = items || [];
  previewIndex = Math.max(0, Math.min(index || 0, previewItems.length - 1));
  byId('previewModal').hidden = false;
  renderPreview();
}
function fmtDuration(sec) {
  const s = Math.max(0, Math.floor(Number(sec) || 0));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), x = s % 60;
  const pad = n => String(n).padStart(2, '0');
  return h ? (h + ':' + pad(m) + ':' + pad(x)) : (pad(m) + ':' + pad(x));
}
function playVideoSource(src, sizeBytes, modeLabel, reason, token, opts) {
  const body = byId('previewBody');
  const hint = byId('previewHint');
  const info = opts || {};
  const total = Number(info.duration || 0);
  const small = Boolean(sizeBytes && sizeBytes <= 24 * 1024 * 1024);
  const key = info.key || '';
  const rel = info.path || '';
  body.innerHTML =
    '<div class="st-vp">' +
    '<div class="st-vp-stage">' +
    '<video class="st-player" preload="auto" playsinline></video>' +
    '<video class="st-player" preload="auto" playsinline></video>' +
    '</div>' +
    '<div class="st-vp-bar">' +
    '<button type="button" class="st-vp-mute" title="静音">🔊</button>' +
    '<input type="range" class="st-vp-seek" min="0" max="1000" value="0" step="1" aria-label="播放进度" />' +
    '<span class="st-vp-time">00:00 / ' + fmtDuration(total) + '</span>' +
    '<button type="button" class="st-vp-full" title="全屏">⛶</button>' +
    '</div></div>';
  const wrap = body.querySelector('.st-vp');
  const stage = body.querySelector('.st-vp-stage');
  const slots = Array.from(stage.querySelectorAll('video'));
  const seek = body.querySelector('.st-vp-seek');
  const timeEl = body.querySelector('.st-vp-time');
  const mute = body.querySelector('.st-vp-mute');
  const full = body.querySelector('.st-vp-full');
  const p = { token, slots, active: 0, seek, timeEl, total, offset: 0, segmentDuration: 0,
              seeking: false, wasPlaying: false, small, blobUrl: '',
              controller: null, busy: false, src, key, rel, streamingFull: false,
              pending: null, onResize: null, onFullscreen: null };
  videoPlayer = p;
  const curVideo = () => p.slots[p.active];

  const bar = body.querySelector('.st-vp-bar');
  function fitStage() {
    if (videoPlayer !== p) return;
    const v = curVideo();
    const availW = Math.max(160, wrap.clientWidth || (window.innerWidth - 32));
    const barH = (bar.offsetHeight || 36) + 8;
    const availH = Math.max(120, (wrap.clientHeight || (window.innerHeight - 240)) - barH);
    const ratio = (v.videoWidth > 0 && v.videoHeight > 0)
      ? (v.videoWidth / v.videoHeight) : 16 / 9;
    let w = availW, h = w / ratio;
    if (h > availH) { h = availH; w = h * ratio; }
    stage.style.width = Math.round(w) + 'px';
    stage.style.height = Math.round(h) + 'px';
  }
  function syncFullscreen() {
    if (videoPlayer !== p) return;
    const on = (document.fullscreenElement || document.webkitFullscreenElement) === wrap;
    full.textContent = on ? '✕ 退出' : '⛶';
    full.title = on ? '退出全屏' : '全屏';
    requestAnimationFrame(fitStage);
  }
  p.onResize = fitStage;
  p.onFullscreen = syncFullscreen;
  window.addEventListener('resize', fitStage);
  document.addEventListener('fullscreenchange', syncFullscreen);
  document.addEventListener('webkitfullscreenchange', syncFullscreen);
  requestAnimationFrame(fitStage);

  function updateProgress() {
    if (videoPlayer !== p || p.seeking) return;
    const v = curVideo();
    const cur = p.offset + (v.currentTime || 0);
    seek.value = p.total > 0 ? String(Math.max(0, Math.min(1000, Math.round(cur / p.total * 1000)))) : '0';
    timeEl.textContent = fmtDuration(cur) + ' / ' + fmtDuration(p.total);
  }
  function safePlay(autoplay) {
    if (!autoplay || videoPlayer !== p) return;
    const v = curVideo();
    const promise = v.play();
    if (!promise || !promise.catch) return;
    promise.catch(() => {
      if (videoPlayer !== p) return;
      v.muted = true;
      mute.textContent = '🔇';
      v.play().catch(() => {});
    });
  }
  // 双缓冲切换：新源在隐藏 video 中加载，首帧就绪后才替换显示，加载期间保留上一帧不黑屏
  function applySource(url, offset, autoplay, streamingFull) {
    if (videoPlayer !== p) return;
    const nextIdx = 1 - p.active;
    const next = p.slots[nextIdx];
    const cur = p.slots[p.active];
    const pending = { url, offset, autoplay, streamingFull: Boolean(streamingFull), nextIdx };
    p.pending = pending;
    p.seeking = true;
    next.muted = cur.muted;
    next.pause();
    next.removeAttribute('src');
    const finish = ok => {
      next.removeEventListener('loadeddata', onReady);
      next.removeEventListener('error', onError);
      if (videoPlayer !== p || p.pending !== pending) return;
      p.pending = null;
      p.seeking = false;
      if (!ok) {
        hint.textContent = '视频加载失败，请点击「切换 / 重试」';
        return;
      }
      p.offset = offset;
      p.streamingFull = pending.streamingFull;
      p.active = nextIdx;
      p.segmentDuration = (next.duration && isFinite(next.duration)) ? next.duration : 0;
      cur.pause();
      cur.classList.remove('is-active');
      next.classList.add('is-active');
      fitStage();
      updateProgress();
      hint.textContent = modeLabel;
      if (autoplay) safePlay(true);
    };
    const onReady = () => finish(true);
    const onError = () => finish(false);
    next.addEventListener('loadeddata', onReady, { once: true });
    next.addEventListener('error', onError, { once: true });
    next.src = url;
  }
  function applyBlob(blob, offset, autoplay) {
    if (videoPlayer !== p) return;
    if (p.blobUrl) URL.revokeObjectURL(p.blobUrl);
    p.blobUrl = URL.createObjectURL(blob);
    applySource(p.blobUrl, offset, autoplay, true);
  }
  function segmentUrl(target, duration) {
    const qs = p.key ? ('key=' + encodeURIComponent(p.key)) : ('path=' + encodeURIComponent(p.rel));
    let url = apiAsset('segment?' + qs + '&start=' + encodeURIComponent(Math.max(0, target).toFixed(2)));
    if (duration) url += '&duration=' + encodeURIComponent(duration);
    return url;
  }
  // 起播先取 10 秒 faststart 头段（绕开 moov 在尾部的文件起播慢），随后自动接 20~180 秒长段流式续播
  function loadSegment(target, autoplay, duration) {
    if (videoPlayer !== p) return;
    seek.value = p.total > 0 ? String(Math.max(0, Math.min(1000, Math.round(target / p.total * 1000)))) : '0';
    timeEl.textContent = fmtDuration(target) + ' / ' + fmtDuration(p.total);
    hint.textContent = modeLabel;
    applySource(segmentUrl(target, duration), target, autoplay, false);
  }
  slots.forEach(slot => {
    slot.addEventListener('timeupdate', () => { if (slot === curVideo()) updateProgress(); });
    slot.addEventListener('ended', () => {
      if (slot !== curVideo() || videoPlayer !== p || small || p.total <= 0) return;
      const cur = p.offset + (slot.currentTime || 0);
      if (cur < p.total - 2) loadSegment(cur, true);
    });
  });
  function seekBy(delta) {
    const v = curVideo();
    const cur = p.offset + (v.currentTime || 0);
    const target = Math.max(0, Math.min(p.total > 0 ? p.total : cur + delta, cur + delta));
    const autoplay = !v.paused;
    if (small && v.src) {
      p.seeking = false;
      v.currentTime = target;
      safePlay(autoplay);
      updateProgress();
    } else {
      loadSegment(target, autoplay);
    }
  }
  let clickTimer = null;
  stage.addEventListener('click', ev => {
    if (ev.target.closest('.st-vp-bar') || clickTimer) return;
    clickTimer = setTimeout(() => {
      clickTimer = null;
      if (videoPlayer !== p) return;
      const v = curVideo();
      if (!v.src) { loadSegment(0, true); return; }
      if (v.paused) safePlay(true); else v.pause();
    }, 220);
  });
  stage.addEventListener('dblclick', ev => {
    if (clickTimer) { clearTimeout(clickTimer); clickTimer = null; }
    if (ev.target.closest('.st-vp-bar') || videoPlayer !== p || !curVideo().src) return;
    const rect = stage.getBoundingClientRect();
    seekBy((ev.clientX - rect.left) > rect.width / 2 ? 10 : -10);
  });
  seek.addEventListener('input', () => {
    if (videoPlayer !== p || p.total <= 0) return;
    const v = curVideo();
    if (!p.seeking) { p.wasPlaying = !v.paused; p.seeking = true; v.pause(); }
    const target = Number(seek.value) / 1000 * p.total;
    timeEl.textContent = fmtDuration(target) + ' / ' + fmtDuration(p.total);
  });
  seek.addEventListener('change', () => {
    if (videoPlayer !== p || p.total <= 0) return;
    const target = Number(seek.value) / 1000 * p.total;
    const autoplay = p.wasPlaying;
    const v = curVideo();
    if (small && v.src) {
      p.seeking = false;
      v.currentTime = target;
      safePlay(autoplay);
      updateProgress();
    } else {
      loadSegment(target, autoplay);
    }
  });
  mute.addEventListener('click', ev => {
    ev.stopPropagation();
    const next = !curVideo().muted;
    slots.forEach(s => { s.muted = next; });
    mute.textContent = next ? '🔇' : '🔊';
  });
  full.addEventListener('click', ev => {
    ev.stopPropagation();
    const fsEl = document.fullscreenElement || document.webkitFullscreenElement;
    if (fsEl) {
      if (document.exitFullscreen) document.exitFullscreen().catch(() => {});
      else if (document.webkitExitFullscreen) document.webkitExitFullscreen();
      syncFullscreen();
      return;
    }
    if (wrap.requestFullscreen) {
      wrap.requestFullscreen().catch(() => {
        const v = curVideo();
        if (v.webkitEnterFullscreen) v.webkitEnterFullscreen();
      });
    } else if (wrap.webkitRequestFullscreen) {
      wrap.webkitRequestFullscreen();
    } else if (curVideo().webkitEnterFullscreen) {
      curVideo().webkitEnterFullscreen();
    }
  });
  if (small) {
    hint.textContent = modeLabel;
    fetch(src, { credentials: 'include', cache: 'no-store' })
      .then(resp => { if (!resp.ok) throw new Error('HTTP ' + resp.status); return resp.blob(); })
      .then(blob => {
        if (token !== previewToken || videoPlayer !== p) return;
        applyBlob(blob, 0, true);
        updateProgress();
        hint.textContent = modeLabel;
      })
      .catch(exc => {
        if (token !== previewToken || videoPlayer !== p) return;
        hint.textContent = '加载失败：' + (exc.message || exc);
      });
  } else {
    loadSegment(0, true, 10);
    hint.textContent = modeLabel;
  }
}
function pollPreview(plan, rel, sizeBytes, token) {
  const poll = async () => {
    if (token !== previewToken) return;
    let res;
    try { res = await api('preview_progress', { key: plan.key }); }
    catch (_) { return; }
    if (token !== previewToken) return;
    if (res.action === 'transcoding') {
      byId('previewHint').textContent = 'NAS 代理生成中 ' + (res.progress || 0) + '%';
      previewPollTimer = timer(poll, 1500);
    } else if (res.action === 'proxy') {
      if (videoPlayer && res.duration) {
        videoPlayer.total = Number(res.duration);
        videoPlayer.timeEl.textContent = fmtDuration(videoPlayer.offset +
          (videoPlayer.slots[videoPlayer.active].currentTime || 0)) +
          ' / ' + fmtDuration(videoPlayer.total);
      }
      byId('previewHint').textContent = 'NAS 代理已就绪';
    } else {
      byId('previewHint').textContent = res.reason || '原片直出';
    }
  };
  previewPollTimer = timer(poll, 1500);
}
async function renderPreview() {
  const item = previewItems[previewIndex];
  if (!item) return;
  stopMedia();
  const token = previewToken;
  byId('previewTitle').textContent = item.name || item.displayPath || '预览';
  const body = byId('previewBody');
  const rel = item.displayPath || (item.trashName ? '.xmhub-trash/' + item.trashName : '');
  const mediaUrl = apiAsset('media?path=' + encodeURIComponent(rel));
  if (item.isImage) {
    body.innerHTML = '<img class="st-player" src="' + esc(mediaUrl) + '" alt="" />';
    byId('previewHint').textContent = '原图预览';
  } else if (item.isVideo) {
    const sizeBytes = Number(item.sizeBytes || item.size || 0);
    let plan;
    try { plan = await api('preview_plan', { path: rel, quality: PREVIEW_QUALITY }); }
    catch (exc) {
      if (token !== previewToken) return;
      byId('previewHint').textContent = '无法获取预览方案：' + (exc.message || exc);
      return;
    }
    if (token !== previewToken) return;
    if (plan.action === 'transcoding') {
      playVideoSource(mediaUrl, sizeBytes, '原片直出（代理生成中）',
        plan.reason || '正在生成 NAS 代理，先播放原片', token,
        { duration: plan.duration, path: rel });
      byId('previewHint').textContent = 'NAS 代理生成中 ' + (plan.progress || 0) + '%';
      pollPreview(plan, rel, sizeBytes, token);
    } else if (plan.action === 'proxy') {
      playVideoSource(apiAsset('proxy?key=' + encodeURIComponent(plan.key)),
        plan.proxySize || 0, 'NAS 代理（' + (plan.qualityLabel || PREVIEW_QUALITY) + '）',
        plan.reason || '', token,
        { duration: plan.duration, key: plan.key, path: rel });
    } else {
      playVideoSource(mediaUrl, sizeBytes, '原片直出（内置播放器）',
        plan.reason || '', token,
        { duration: plan.duration, path: rel });
    }
  } else {
    body.innerHTML = '<p class="hg-field-hint">该文件不支持预览。</p>';
    byId('previewHint').textContent = '';
  }
  byId('btnPreviewPrev').disabled = previewIndex <= 0;
  byId('btnPreviewNext').disabled = previewIndex >= previewItems.length - 1;
}
function renderOverview() {
  const d = scanData;
  if (!d) return;
  const dup = d.duplicates || {}, pt = (d.pluginTrash || {}).items || [];
  const cap = (d.capacity || []).find(c => c.mount === '/nas/pool0') || (d.capacity || [])[0];
  const scope = d.scope || {};
  const roots = scope.roots || [];
  const label = roots.length === 1 && roots[0] === scope.default
    ? '全部用户数据（不含系统目录）'
    : roots.map(r => r.slice((scope.default || '').length).replace(/\/$/, '')).join('、');
  byId('stripTime').textContent = '扫描时间：' + fmtTime(d.generatedAt * 1000);
  byId('ovPill').className = 'hg-dm-status-pill hg-pill-ok';
  byId('ovPill').textContent = '用户数据治理';
  byId('ovSummary').innerHTML = [
    infoRow('扫描范围', esc(label || '用户数据目录')),
    infoRow('存储池可用空间', cap ? '<span class="hg-tabular-nums">' + esc(fmtSize(cap.avail)) + ' / ' + esc(fmtSize(cap.total)) + '</span>' : '—'),
    infoRow('重复文件可释放', dup.available
      ? '<strong>' + esc(fmtSize(dup.reclaimable)) + '</strong> · ' + (dup.groups || []).length + ' 组'
      : pill('索引不可用', 'warn')),
    infoRow('本插件回收站', esc(pt.length) + ' 项 · ' + esc(fmtSize(pt.reduce((s, x) => s + (x.size || 0), 0)))),
  ].join('');
  byId('ovCapacity').innerHTML = (d.capacity || []).map(c =>
    infoRow(c.mount, '<span class="hg-tabular-nums">' + esc(fmtSize(c.used)) + ' / ' + esc(fmtSize(c.total)) +
      '（' + esc(c.percent) + '%）· 可用 ' + esc(fmtSize(c.avail)) + '</span>')
  ).join('') || '<p class="hg-field-hint">暂无容量数据</p>';
  byId('ovTypes').innerHTML = (d.types || []).map(t =>
    infoRow(t.kind || '其他', '<span class="hg-tabular-nums">' + esc(fmtSize(t.size)) + ' · ' + t.count + ' 个文件</span>')
  ).join('') || '<p class="hg-field-hint">暂无索引统计</p>';
}
function updateDupPill() {
  const dup = (scanData && scanData.duplicates) || {};
  const groups = dup.groups || [];
  byId('dupPill').textContent = dup.available ? groups.length + ' 组 · 可释放 ' + fmtSize(dup.reclaimable) : '索引不可用';
  byId('dupPill').className = 'hg-dm-status-pill ' + (dup.available ? 'hg-pill-ok' : 'hg-pill-warn');
}
function renderDup() {
  const d = scanData;
  if (!d) return;
  updateDupPill();
  const groups = (d.duplicates && d.duplicates.groups) || [];
  if (!groups.length) {
    byId('dupRows').innerHTML = '<p class="hg-field-hint">当前扫描记录中没有重复文件分组；如文件有变动，可点击「重新扫描」重新查重。</p>';
    return;
  }
  byId('dupRows').innerHTML = groups.map((g, gi) => {
    const files = g.files || [];
    const cards = files.map((f, fi) => {
      const del = f.path !== g.suggestedKeep;
      const checkbox = '<label class="st-thumb-check" title="勾选删除">' +
        '<input type="checkbox" data-dup-del="' + gi + '" data-dup-path="' + esc(f.path) + '"' +
        (del ? ' checked' : '') + ' /><span class="st-check-mark is-del-mark"></span></label>';
      const preview = f.isImage || f.isVideo
        ? '<button type="button" class="st-thumb" data-preview-group="' + gi + '" data-preview-index="' + fi + '">' +
          '<img loading="lazy" src="' + esc(apiAsset('thumb?path=' + encodeURIComponent(f.displayPath))) +
          '" alt="" onerror="this.style.display=\'none\'" />' +
          '<span class="st-thumb-label" style="display:none">' + (f.isVideo ? '视频' : '图片') + '</span></button>'
        : '<button type="button" class="st-thumb" data-preview-group="' + gi + '" data-preview-index="' + fi + '">' +
          '<span class="st-thumb-label">' + esc((f.name.split('.').pop() || '文件').toUpperCase()) + '</span></button>';
      return '<div class="st-card' + (del ? ' is-del' : '') + '">' +
        '<div class="st-thumb-wrap">' + preview + checkbox + '</div>' +
        '<div class="st-card-path" title="' + esc(f.displayPath) + '">' + esc(fmtSize(f.size)) +
        ' · ' + esc(fmtDate(f.mtime)) + '</div>' +
        '<button type="button" class="st-card-path-btn" data-open-path="' + esc(f.displayPath) +
        '" title="' + esc(f.displayPath) + '">' + esc(shorten(f.displayPath, 30)) + '</button>' +
        '</div>';
    }).join('');
    return '<div class="st-group" data-group="' + esc(g.id) + '">' +
      '<div class="st-group-head">' +
      '<span class="hg-field-hint">修改日期 ' + esc(fmtDate(g.mtime)) + '</span>' +
      '<span class="hg-field-hint">' + esc(g.count) + ' 项 · 每项 ' + esc(fmtSize(g.size)) + '</span>' +
      '<span class="st-spacer"></span>' +
      '<button type="button" class="hg-btn hg-btn-glass hg-btn-sm" data-smart-merge="' + gi + '">智能合并</button>' +
      '</div><div class="st-cards">' + cards + '</div>' +
      '<div class="st-actions">' +
      '<button type="button" class="hg-btn hg-btn-glass hg-btn-sm" data-ignore-group="' + gi + '">忽略重复</button>' +
      '<button type="button" class="hg-btn hg-btn-glass hg-btn-sm st-btn-danger" data-delete-checked="' + gi + '">删除已勾选</button>' +
      '</div></div>';
  }).join('');
}
function renderLarge() {
  const d = scanData;
  if (!d) return;
  byId('largeRows').innerHTML = ((d.largest || {}).files || []).map((f, i) => {
    const disp = f.displayPath || '';
    const dir = f.displayDir || (disp.indexOf('/') >= 0 ? disp.slice(0, disp.lastIndexOf('/')) : '/');
    const name = f.name || disp.split('/').pop() || disp;
    return '<div class="st-large-row">' +
      '<span class="st-large-idx">' + (i + 1) + '.</span>' +
      '<button type="button" class="st-large-name" data-open-path="' + esc(disp) + '" data-allow-delete="1" title="' + esc(name) + '">' +
        esc(name) + '</button>' +
      '<span class="st-large-dir" data-open-path="' + esc(disp) + '" data-allow-delete="1" title="' + esc(dir) + '">' +
        esc(dir || '/') + '</span>' +
      '<span class="st-large-meta">' + esc(fmtSize(f.size)) + ' · ' + esc(fmtTime(f.mtime)) + '</span>' +
    '</div>';
  }).join('') || '<p class="hg-field-hint">暂无索引数据</p>';
}
function renderTrash() {
  const items = (trashData && trashData.plugin && trashData.plugin.items) || [];
  byId('trashRows').innerHTML = items.length ? items.map(it =>
    '<div class="st-row"><span><label style="display:flex;align-items:center;gap:6px;min-width:0;overflow:hidden">' +
    '<input type="checkbox" data-trash-id="' + esc(it.id) + '" />' +
    '<span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="' + esc(it.origin) + '">' +
    esc(shorten(it.origin, 40)) + '</span></label></span><span>' +
    esc(fmtSize(it.size)) + ' · ' + esc(fmtTime(it.deletedAt * 1000)) + '</span></div>').join('')
    : '<p class="hg-field-hint">本插件回收站为空。重复文件中未勾选的项会移入这里。</p>';
  const sys = (trashData && trashData.system) || {};
  byId('systemTrash').innerHTML = [
    infoRow('系统回收站条目', esc(sys.count || 0) + ' 项 · ' + esc(fmtSize(sys.size || 0))),
  ].join('');
}
async function renderOperations() {
  try {
    const res = await api('operations', {});
    byId('opList').innerHTML = (res.items || []).length ? res.items.map(op =>
      infoRow(op.action + ' · ' + fmtTime(op.time * 1000),
        (op.ok ? '成功' : '失败') + ' · ' + esc(shorten(JSON.stringify(op.detail || {}), 100)))).join('')
      : '<p class="hg-field-hint">暂无操作记录。</p>';
  } catch (_) {
    byId('opList').innerHTML = '<p class="hg-field-hint">无法读取操作记录。</p>';
  }
}
function switchPage(page) {
  doc.querySelectorAll('[data-page]').forEach(btn => {
    const active = btn.getAttribute('data-page') === page;
    btn.classList.toggle('is-active', active);
    if (active) btn.setAttribute('aria-current', 'page');
    else btn.removeAttribute('aria-current');
  });
  doc.querySelectorAll('.page').forEach(section => {
    const active = section.id === 'page-' + page;
    section.classList.toggle('is-active', active);
    section.hidden = !active;
  });
  const port = byId('storageScrollport');
  if (port) port.scrollTop = 0;
}
async function refreshAll(force) {
  if (busy) return;
  busy = true;
  byId('refresh').disabled = true;
  const topRefreshBtn = byId('topRefresh');
  if (topRefreshBtn) topRefreshBtn.disabled = true;
  showPending(force ? '正在重新扫描…' : '正在读取数据…');
  showError('');
  try {
    scanData = await api('scan', { force: Boolean(force) });
    renderOverview(); renderDup(); renderFiletypes(); renderLarge();
    trashData = await api('trash', {});
    renderTrash();
    await renderOperations();
    if (force) notify('扫描已完成');
  } catch (exc) {
    showError(exc.message || '读取失败');
    notify(exc.message || '读取失败', true);
  } finally {
    busy = false;
    showPending('');
    byId('refresh').disabled = false;
    if (topRefreshBtn) topRefreshBtn.disabled = false;
  }
}
function selectedDelPaths(gi) {
  return Array.from(doc.querySelectorAll('[data-dup-del="' + gi + '"]:checked'))
    .map(el => el.getAttribute('data-dup-path'));
}
function currentGroup(gi) {
  return ((scanData && scanData.duplicates && scanData.duplicates.groups) || [])[gi];
}
function reindexDupDom() {
  const host = byId('dupRows');
  if (!host) return;
  const groups = ((scanData && scanData.duplicates && scanData.duplicates.groups) || []);
  const indexById = new Map(groups.map((g, i) => [String((g && g.id) || ''), i]));
  host.querySelectorAll('.st-group').forEach(node => {
    const idx = indexById.get(String(node.getAttribute('data-group') || ''));
    if (idx === undefined) { node.remove(); return; }
    node.querySelectorAll('[data-ignore-group]').forEach(el => el.setAttribute('data-ignore-group', String(idx)));
    node.querySelectorAll('[data-smart-merge]').forEach(el => el.setAttribute('data-smart-merge', String(idx)));
    node.querySelectorAll('[data-delete-checked]').forEach(el => el.setAttribute('data-delete-checked', String(idx)));
    node.querySelectorAll('[data-preview-group]').forEach(el => el.setAttribute('data-preview-group', String(idx)));
    node.querySelectorAll('[data-dup-del]').forEach(el => el.setAttribute('data-dup-del', String(idx)));
  });
}
function removeDupGroupFromView(groupId) {
  const dup = scanData && scanData.duplicates;
  const groups = dup && dup.groups;
  if (!groups) return;
  const gid = String(groupId || '');
  const idx = groups.findIndex(g => String((g && g.id) || '') === gid);
  if (idx < 0) return;
  groups.splice(idx, 1);
  dup.reclaimable = groups.reduce((sum, g) =>
    sum + Math.max(0, (Number(g.count) || 1) - 1) * (Number(g.size) || 0), 0);
  const host = byId('dupRows');
  if (host) {
    const node = Array.from(host.querySelectorAll('.st-group'))
      .find(el => String(el.getAttribute('data-group') || '') === gid);
    if (node) node.remove();
    if (!groups.length) {
      host.innerHTML = '<p class="hg-field-hint">当前扫描记录中没有重复文件分组；如文件有变动，可点击「重新扫描」重新查重。</p>';
    } else if (node) {
      reindexDupDom();
    } else {
      renderDup();
    }
  }
  updateDupPill();
  renderOverview();
}
async function refreshTrashOnly() {
  trashData = await api('trash', {});
  renderTrash();
  if (scanData && trashData && trashData.plugin) {
    scanData.pluginTrash = trashData.plugin;
    renderOverview();
  }
  await renderOperations();
}
async function movePaths(paths, groupId, message) {
  if (!paths.length) { notify('请先勾选要删除的条目'); return; }
  try {
    const res = await api('move_to_trash', { paths: paths, groupId: groupId || '' });
    removeDupGroupFromView(groupId);
    await refreshTrashOnly();
    notify(message || ('已移入回收站 ' + res.moved.length + ' 项'));
  } catch (exc) { notify(exc.message || '移动失败', true); }
}
function addScopeRow(value) {
  const host = byId('scopeRows');
  const row = document.createElement('div');
  row.className = 'st-scope-row';
  row.innerHTML = '<input class="hg-input" type="text" data-scope-row placeholder="相对路径，如 ISCSI/备份/2026" value="' +
    esc(value || '') + '" />' +
    '<button class="hg-btn hg-btn-glass hg-btn-sm" type="button" data-scope-browse title="从目录中选择">选择</button>' +
    '<button class="hg-btn hg-btn-glass hg-btn-sm" type="button" data-scope-remove title="删除此行">-</button>';
  host.appendChild(row);
}
async function loadDirBrowser() {
  const entriesBox = byId('dirEntries');
  byId('dirCurrent').textContent = '读取中…';
  entriesBox.innerHTML = '';
  try {
    const res = await api('browse_dir', { path: dirPath });
    dirPath = res.path || '';
    byId('dirCurrent').textContent = dirPath ? (dirPath + '/') : '用户数据目录（根）';
    byId('btnDirUp').disabled = !dirPath;
    const entries = res.entries || [];
    entriesBox.innerHTML = entries.length
      ? entries.map(e =>
        '<button type="button" class="hg-folder-tree-item st-dir-entry" data-path="' +
        esc(e.path) + '">' +
        '<span class="hg-folder-tree-main">' + esc(e.name) + '</span>' +
        '<span class="hg-picker-chevron">›</span></button>').join('')
      : '<p class="hg-field-hint">该目录没有可选的子文件夹，可直接选中当前目录。</p>';
  } catch (exc) {
    byId('dirCurrent').textContent = '读取失败';
    entriesBox.innerHTML = '<p class="hg-field-hint">' + esc(exc.message || '无法读取目录') + '</p>';
  }
}
function openDirModal() {
  dirPath = (activeScopeRow ? activeScopeRow.value.trim() : '').replace(/^\/+/, '');
  byId('dirModal').hidden = false;
  loadDirBrowser();
}
function selectCurrentDir() {
  if (activeScopeRow) activeScopeRow.value = dirPath;
  byId('dirModal').hidden = true;
}
async function openScopeModal() {
  try {
    const st = await api('get_scope');
    const current = (st.roots || []).filter(r => r !== st.default)
      .map(r => r.slice((st.default || '').length).replace(/\/$/, ''));
    scopeOptions = st.options || [];
    byId('scopeRows').innerHTML = '';
    (current.length ? current : ['']).forEach(addScopeRow);
    byId('scopeModal').hidden = false;
  } catch (exc) { notify(exc.message || '读取范围失败', true); }
}
async function saveScope() {
  const picked = Array.from(doc.querySelectorAll('[data-scope-row]'))
    .map(el => el.value.trim()).filter(Boolean);
  try {
    await api('set_scope', { subdirs: picked });
    byId('scopeModal').hidden = true;
    notify(picked.length ? '已限定到 ' + picked.length + ' 个目录' : '已恢复扫描全部用户数据');
    await refreshAll(true);
  } catch (exc) { notify(exc.message || '保存范围失败', true); }
}
function renderFiletypes() {
  const ft = (scanData && scanData.filetypes) || {};
  const defs = ft.presetDefs || {};
  const presets = ft.presets || [];
  byId('ftPresets').innerHTML = Object.keys(defs).map(key => {
    const def = defs[key];
    const checked = presets.indexOf(key) >= 0;
    return '<div class="hg-plugin-info-row"><span>' +
      '<label style="display:flex;align-items:center;gap:8px;cursor:pointer">' +
      '<input type="checkbox" data-ft-preset="' + esc(key) + '"' + (checked ? ' checked' : '') + ' /> ' +
      '<strong>' + esc(def.label) + '</strong></label></span>' +
      '<span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text-muted);font-size:11px" title="' + esc(def.exts.map(e => '*.' + e).join('; ')) + '">' +
      esc(def.exts.slice(0, 8).map(e => '*.' + e).join(' ')) + ' 等 ' + def.exts.length + ' 种</span></div>';
  }).join('');
  byId('ftCustom').value = (ft.custom || []).map(e => '*.' + e).join(';');
  byId('ftPill').textContent = (ft.exts || []).length + ' 种后缀参与查重';
}
async function saveFiletypes() {
  const presets = Array.from(doc.querySelectorAll('[data-ft-preset]:checked'))
    .map(el => el.getAttribute('data-ft-preset'));
  const custom = byId('ftCustom').value.trim();
  try {
    await api('set_filetypes', { presets: presets, custom: custom });
    notify('查重文件类型已保存，正在重新扫描');
    await refreshAll(true);
  } catch (exc) { notify(exc.message || '保存文件类型失败', true); }
}
function selectedTrashIds() {
  return Array.from(doc.querySelectorAll('[data-trash-id]:checked')).map(el => el.getAttribute('data-trash-id'));
}
function bindEvents() {
  doc.addEventListener('click', async ev => {
    const closer = ev.target.closest('[data-modal-close]');
    if (closer) {
      const id = closer.getAttribute('data-modal-close');
      if (id === 'previewModal') closePreview();
      else byId(id).hidden = true;
      if (id === 'confirmModal') confirmCallback = null;
      return;
    }
    if (ev.target.classList && ev.target.classList.contains('hg-modal-overlay')) {
      if (ev.target.id === 'previewModal') closePreview();
      else ev.target.hidden = true;
      if (ev.target.id === 'confirmModal') confirmCallback = null;
      return;
    }
    const tab = ev.target.closest('[data-page]');
    if (tab) { switchPage(tab.getAttribute('data-page')); return; }
    const pathBtn = ev.target.closest('[data-open-path]');
    if (pathBtn) {
      const rel = pathBtn.getAttribute('data-open-path');
      const base = (scanData && scanData.scope && scanData.scope.default) || '';
      openPathModal(rel, base + rel.replace(/^\//, ''), pathBtn.hasAttribute('data-allow-delete'));
      return;
    }
    const browse = ev.target.closest('[data-scope-browse]');
    if (browse) {
      activeScopeRow = browse.closest('.st-scope-row').querySelector('[data-scope-row]');
      openDirModal();
      return;
    }
    const removeRow = ev.target.closest('[data-scope-remove]');
    if (removeRow) {
      const row = removeRow.closest('.st-scope-row');
      const host = byId('scopeRows');
      if (host.children.length > 1) row.remove();
      else row.querySelector('[data-scope-row]').value = '';
      return;
    }
    const dirEntry = ev.target.closest('[data-dir-entry]');
    if (dirEntry) {
      dirPath = dirEntry.getAttribute('data-path') || '';
      loadDirBrowser();
      return;
    }
    const prev = ev.target.closest('[data-preview-group]');
    if (prev) {
      const gi = Number(prev.getAttribute('data-preview-group'));
      const fi = Number(prev.getAttribute('data-preview-index'));
      const group = ((scanData && scanData.duplicates && scanData.duplicates.groups) || [])[gi];
      openPreview((group && group.files) || [], fi);
      return;
    }
    const smart = ev.target.closest('[data-smart-merge]');
    if (smart) {
      const gi = Number(smart.getAttribute('data-smart-merge'));
      const group = currentGroup(gi);
      if (!group) return;
      const paths = (group.files || []).map(f => f.path).filter(p => p !== group.suggestedKeep);
      await movePaths(paths, group.id, '智能合并完成，已将 ' + paths.length + ' 个重复项移入回收站');
      return;
    }
    const ignore = ev.target.closest('[data-ignore-group]');
    if (ignore) {
      const gi = Number(ignore.getAttribute('data-ignore-group'));
      const group = currentGroup(gi);
      if (!group) return;
      try {
        await api('ignore_group', { groupId: group.id });
        removeDupGroupFromView(group.id);
        notify('已忽略该重复组，重新扫描后才会再次出现');
      } catch (exc) { notify(exc.message || '忽略失败', true); }
      return;
    }
    const del = ev.target.closest('[data-delete-checked]');
    if (del) {
      const gi = Number(del.getAttribute('data-delete-checked'));
      const group = currentGroup(gi);
      const paths = selectedDelPaths(gi);
      await movePaths(paths, group ? group.id : '', '已移入回收站 ' + paths.length + ' 项');
      return;
    }
    const card = ev.target.closest('.st-card');
    if (card) card.classList.toggle('is-del', Boolean(card.querySelector('input[type=checkbox]:checked')));
  });
  byId('refresh').addEventListener('click', () => refreshAll(true));
  byId('topRefresh').addEventListener('click', () => refreshAll(false));
  byId('btnScope').addEventListener('click', () => openScopeModal());
  byId('btnScopeAdd').addEventListener('click', () => addScopeRow(''));
  byId('scopeCancel').addEventListener('click', () => { byId('scopeModal').hidden = true; });
  byId('scopeSave').addEventListener('click', () => saveScope());
  byId('btnDirUp').addEventListener('click', () => {
    dirPath = dirPath.includes('/') ? dirPath.slice(0, dirPath.lastIndexOf('/')) : '';
    loadDirBrowser();
  });
  byId('btnDirSelect').addEventListener('click', selectCurrentDir);
  byId('btnSaveFiletypes').addEventListener('click', () => saveFiletypes());
  byId('btnPathClose').addEventListener('click', () => { byId('pathModal').hidden = true; });
  byId('btnCopyPath').addEventListener('click', () => {
    if (navigator.clipboard && copyPathText) navigator.clipboard.writeText(copyPathText).then(() => notify('已复制绝对路径'));
  });
  byId('btnDeleteFile').addEventListener('click', () => {
    if (!pathDeleteRel) return;
    const rel = pathDeleteRel;
    openConfirm('删除文件', '将永久删除「' + rel + '」，此操作不可恢复且不会进入回收站。', async () => {
      try {
        const res = await api('delete_file', { path: rel });
        byId('pathModal').hidden = true;
        notify('已删除 ' + res.deleted);
        await refreshAll(false);
      } catch (exc) { notify(exc.message || '删除失败', true); }
    });
  });
  byId('btnPreviewClose').addEventListener('click', closePreview);
  byId('btnPreviewRetry').addEventListener('click', () => renderPreview());
  byId('btnPreviewPrev').addEventListener('click', () => { previewIndex = Math.max(0, previewIndex - 1); renderPreview(); });
  byId('btnPreviewNext').addEventListener('click', () => { previewIndex = Math.min(previewItems.length - 1, previewIndex + 1); renderPreview(); });
  byId('btnRestore').addEventListener('click', async () => {
    const ids = selectedTrashIds();
    if (!ids.length) { notify('请先勾选要还原的项目'); return; }
    try {
      const res = await api('restore', { ids: ids });
      notify('已还原 ' + res.restored.length + ' 项' + (res.blocked.length ? '，' + res.blocked.length + ' 项被阻止' : '') +
        '；重复列表需重新扫描才会更新',
        Boolean(res.blocked.length));
      await refreshTrashOnly();
    } catch (exc) { notify(exc.message || '还原失败', true); }
  });
  byId('btnPurge').addEventListener('click', () => {
    const ids = selectedTrashIds();
    if (!ids.length) { notify('请先勾选要永久删除的项目'); return; }
    openConfirm('永久删除', '将永久删除选中的 ' + ids.length + ' 个回收站文件，此操作不可恢复。', async () => {
      try {
        const res = await api('purge', { ids: ids, confirm: true });
        notify('已永久删除 ' + res.purged.length + ' 项');
        await refreshAll(false);
      } catch (exc) { notify(exc.message || '删除失败', true); }
    });
  });
  byId('btnConfirmCancel').addEventListener('click', () => { byId('confirmModal').hidden = true; confirmCallback = null; });
  byId('btnConfirmOk').addEventListener('click', () => {
    if (!byId('confirmCheck').checked) { notify('请先勾选确认框', true); return; }
    const cb = confirmCallback;
    byId('confirmModal').hidden = true;
    confirmCallback = null;
    if (cb) cb();
  });
}
async function boot() {
  try { initShell(); } catch (exc) { showError('界面初始化异常：' + (exc.message || exc)); }
  try { bindEvents(); } catch (exc) { showError('事件绑定异常：' + (exc.message || exc)); }
  await refreshAll(false);
}
if (doc.readyState === 'loading') doc.addEventListener('DOMContentLoaded', boot);
else boot();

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
