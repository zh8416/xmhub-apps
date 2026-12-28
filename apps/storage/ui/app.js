/* 存储与重复文件治理 —— 只读分析界面（GPL-3.0-or-later）
 * 外观与交互沿用上游 HyperGlass 设计系统。
 */
(function () {
'use strict';

const doc = document;
const byId = id => doc.getElementById(id);
const client = window.XiaomiPluginClient;
const API_BASE = window.__MICRO_APP_PUBLIC_PATH__ || document.baseURI;
let toastTimer = null, busy = false, scanData = null;

function detectChannel() {
  const path = (window.location && window.location.pathname) || '';
  const proto = ((window.location && window.location.protocol) || '').toLowerCase();
  const base = (doc.querySelector('meta[name="plugin-base-path"]') || {}).content || '';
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
function initShell() {
  const shell = byId('storageAppShell');
  if (!shell) return;
  const mode = detectChannel();
  shell.setAttribute('data-host-channel', mode);
  const port = byId('storageScrollport');
  if (mode !== 'desktop_micro_app' && port) {
    const anchor = byId('toastHost') || null;
    while (port.firstChild) shell.insertBefore(port.firstChild, anchor);
    port.remove();
  }
  installViewport(shell, mode);
  byId('stripChannel').textContent = '通道：' + channelLabel(mode);
}

function timer(callback, delay) {
  return client ? client.setTimer(callback, delay) : setTimeout(callback, delay);
}
function clearTimer(handle) {
  if (client) client.clearTimer(handle); else clearTimeout(handle);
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
  return '<div class="hg-plugin-info-row"><span>' + esc(label) + '</span><span>' + value + '</span></div>';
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
function showError(message) {
  const box = byId('error');
  if (message) { box.textContent = message; box.hidden = false; }
  else { box.textContent = ''; box.hidden = true; }
}
function showPending(message) {
  const box = byId('pending');
  if (message) { box.textContent = message; box.hidden = false; }
  else { box.textContent = ''; box.hidden = true; }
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
  } finally { clearTimer(guard); }
}

function renderOverview() {
  const d = scanData;
  if (!d) return;
  const dup = d.duplicates || {}, tr = d.trash || {}, sm = d.smart || {};
  const cap = (d.capacity || []).find(c => c.mount === '/nas/pool0') || (d.capacity || [])[0];
  const scope = d.scope || {};
  const roots = scope.roots || [];
  const label = roots.length === 1 && roots[0] === scope.default
    ? '全部用户数据（不含系统目录）'
    : roots.map(r => r.slice((scope.default || '').length).replace(/\/$/, '')).join('、');
  byId('stripTime').textContent = '扫描时间：' + fmtTime(d.generatedAt * 1000);
  byId('ovPill').className = 'hg-dm-status-pill hg-pill-ok';
  byId('ovPill').textContent = '只读分析';
  byId('ovSummary').innerHTML = [
    infoRow('扫描范围', '<span class="hg-tabular-nums">' + esc(label || '用户数据目录') + '</span>'),
    infoRow('存储池可用空间', cap ? '<span class="hg-tabular-nums">' + esc(fmtSize(cap.avail)) + ' / ' + esc(fmtSize(cap.total)) + '</span>' : '—'),
    infoRow('重复文件可释放', dup.available
      ? '<span class="hg-tabular-nums">' + esc(fmtSize(dup.reclaimable)) + '（' + (dup.groups || []).length + ' 组）</span>'
      : pill('索引不可用', 'warn')),
    infoRow('回收站占用', tr.available
      ? '<span class="hg-tabular-nums">' + esc(fmtSize(tr.size)) + '（' + tr.count + ' 项）</span>'
      : pill('索引不可用', 'warn')),
    infoRow('硬盘实时摘要', (sm.disks || []).length
      ? '<span class="hg-tabular-nums">' + esc((sm.disks || []).map(x => x.device + ' ' + (x.health || '—')).join(' · ')) + '</span>'
      : pill('暂未获取', 'warn')),
  ].join('');
  byId('ovCapacity').innerHTML = (d.capacity || []).map(c =>
    infoRow(c.mount, '<span class="hg-tabular-nums">' + esc(fmtSize(c.used)) + ' / ' + esc(fmtSize(c.total)) +
      '（' + esc(c.percent) + '%）· 可用 ' + esc(fmtSize(c.avail)) + '</span>')
  ).join('') || '<p class="hg-field-hint">暂无容量数据</p>';
  byId('ovTypes').innerHTML = (d.types || []).map(t =>
    infoRow(t.kind || '其他', '<span class="hg-tabular-nums">' + esc(fmtSize(t.size)) + ' · ' + t.count + ' 个文件</span>')
  ).join('') || '<p class="hg-field-hint">暂无索引统计</p>';
}

function renderDup() {
  const d = scanData;
  if (!d) return;
  const dup = d.duplicates || {};
  byId('dupPill').textContent = dup.available ? '可释放 ' + fmtSize(dup.reclaimable) : '索引不可用';
  byId('dupPill').className = 'hg-dm-status-pill ' + (dup.available ? 'hg-pill-ok' : 'hg-pill-warn');
  byId('dupRows').innerHTML = (dup.groups || []).length
    ? dup.groups.map(g =>
        infoRow(g.name || '未命名分组',
          '<span class="hg-tabular-nums">' + esc(fmtSize(g.size)) + ' × ' + g.count +
          ' · 可释放 ' + esc(fmtSize(g.reclaimable)) + '</span>' +
          '<div class="hg-plugin-kicker">' + (g.files || []).map(f => esc(f.path)).join('<br>') + '</div>'))
        .join('')
    : '<p class="hg-field-hint">没有发现重复文件分组，或官方 dupcheck 缓存尚未建立。</p>';
}

function renderLarge() {
  const d = scanData;
  if (!d) return;
  byId('largeRows').innerHTML = ((d.largest || {}).files || []).map((f, i) =>
    infoRow((i + 1) + '. ' + (f.name || '未命名'),
      '<span class="hg-tabular-nums">' + esc(fmtSize(f.size)) + '</span>' +
      '<div class="hg-plugin-kicker">' + esc(f.path) + '</div>' +
      '<div class="hg-field-hint">修改时间：' + esc(fmtTime(f.mtime)) + '</div>')
  ).join('') || '<p class="hg-field-hint">暂无索引数据</p>';
}

function renderTrash() {
  const d = scanData;
  if (!d) return;
  const tr = d.trash || {};
  byId('trashRows').innerHTML = [
    infoRow('回收站项目数', '<span class="hg-tabular-nums">' + (tr.count || 0) + '</span>'),
    infoRow('回收站占用', '<span class="hg-tabular-nums">' + esc(fmtSize(tr.size)) + '</span>'),
  ].join('') + (tr.recent || []).map(r =>
    infoRow(r.name || '未命名', '<span class="hg-tabular-nums">' + esc(fmtSize(r.size)) +
      ' · ' + esc(fmtTime(r.deleted)) + '</span>')
  ).join('');
}

function renderSmart() {
  const d = scanData;
  if (!d) return;
  const sm = d.smart || {};
  const disks = (sm.disks || []).map(x =>
    infoRow(x.device + ' · ' + (x.model || '未知型号'),
      pill(x.health || '未知', (x.health || '').toLowerCase() === 'passed' ? 'ok' : 'warn') +
      ' <span class="hg-tabular-nums">温度 ' + esc(x.temp || '—') + '</span>')
  ).join('');
  const hist = (sm.history || []).map(h =>
    infoRow(esc(fmtTime(h.time)), '<span class="hg-tabular-nums">' + esc(h.health || '—') +
      ' · ' + esc(h.mode || '—') + ' · ' + esc(fmtSize(h.size)) + '</span>')
  ).join('');
  byId('smartRows').innerHTML = disks + hist ||
    '<p class="hg-field-hint">暂无 SMART 数据</p>';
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
  if (window.scrollTo) window.scrollTo(0, 0);
  const port = byId('storageScrollport');
  if (port) port.scrollTop = 0;
}

async function refreshAll(force) {
  if (busy) return;
  busy = true;
  byId('refresh').disabled = true;
  showPending(force ? '正在重新读取系统索引与硬盘信息…' : '正在载入存储概览…');
  try {
    scanData = await api('scan', { force: !!force });
    renderOverview(); renderDup(); renderLarge(); renderTrash(); renderSmart();
    showError('');
    if (force) notify('扫描已完成');
  } catch (exc) {
    showError(exc.message || '读取失败');
    notify(exc.message || '读取失败', true);
  } finally {
    busy = false;
    showPending('');
    byId('refresh').disabled = false;
  }
}

async function openScopeModal() {
  try {
    const st = await api('get_scope');
    const current = (st.roots || []).filter(r => r !== st.default)
      .map(r => r.slice((st.default || '').length).replace(/\/$/, ''));
    byId('scopeInput').value = current.join('\n');
    const options = st.options || [];
    byId('scopeOptions').innerHTML = options.length
      ? '<div class="hg-field-hint">可选目录（点击追加，支持继续输入多层子目录）：</div>' +
        options.slice(0, 60).map(name =>
          '<button type="button" class="hg-btn hg-btn-glass hg-btn-sm" data-scope-pick="' +
          esc(name) + '">' + esc(name) + '</button> ').join(' ')
      : '<p class="hg-field-hint">未读取到用户数据目录列表，可直接输入相对路径。</p>';
    byId('scopeModal').hidden = false;
  } catch (exc) {
    notify(exc.message || '读取范围失败', true);
  }
}
async function saveScope() {
  const picked = byId('scopeInput').value.split('\n')
    .map(s => s.trim()).filter(Boolean);
  try {
    await api('set_scope', { subdirs: picked });
    byId('scopeModal').hidden = true;
    notify(picked.length ? '已限定到 ' + picked.join('、') : '已恢复扫描全部用户数据');
    await refreshAll(true);
  } catch (exc) {
    notify(exc.message || '保存范围失败', true);
  }
}
function bindEvents() {
  doc.addEventListener('click', async ev => {
    const tab = ev.target.closest('[data-page]');
    if (tab) { switchPage(tab.getAttribute('data-page')); return; }
    if (ev.target.closest('[data-scope-close]')) { byId('scopeModal').hidden = true; return; }
    const pick = ev.target.closest('[data-scope-pick]');
    if (pick) {
      const box = byId('scopeInput');
      const name = pick.getAttribute('data-scope-pick') || '';
      const lines = box.value.split('\n').map(s => s.trim()).filter(Boolean);
      if (lines.indexOf(name) < 0) lines.push(name);
      box.value = lines.join('\n');
      return;
    }
    if (ev.target.closest('#btnScope')) { await openScopeModal(); return; }
    if (ev.target.closest('#scopeSave')) { await saveScope(); return; }
  });
  byId('refresh').addEventListener('click', () => refreshAll(true));
}

async function boot() {
  initShell();
  bindEvents();
  await refreshAll(false);
}
if (doc.readyState === 'loading') doc.addEventListener('DOMContentLoaded', boot);
else boot();
})();
