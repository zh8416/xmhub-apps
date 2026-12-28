/* 存储与重复文件治理 —— 用户数据治理界面（GPL-3.0-or-later）
 * 外观与交互沿用上游 HyperGlass 设计系统。
 */
(function () {
'use strict';

const doc = document;
const byId = id => doc.getElementById(id);
const client = window.XiaomiPluginClient;
const API_BASE = window.__MICRO_APP_PUBLIC_PATH__ || document.baseURI;
let toastTimer = null, busy = false, scanData = null, trashData = null;
let previewItems = [], previewIndex = 0, confirmCallback = null, copyPathText = '';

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
    const anchor = byId('toastHost');
    if (anchor && anchor.parentNode) shell.appendChild(anchor);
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
function openPathModal(rel, abs) {
  copyPathText = abs || '';
  byId('pathRel').textContent = rel || '—';
  byId('pathAbs').textContent = copyPathText || '—';
  byId('pathModal').hidden = false;
}
function openConfirm(title, text, callback) {
  byId('confirmTitle').textContent = title;
  byId('confirmText').textContent = text;
  byId('confirmCheck').checked = false;
  confirmCallback = callback;
  byId('confirmModal').hidden = false;
}
function openPreview(items, index) {
  previewItems = items || [];
  previewIndex = Math.max(0, Math.min(index || 0, previewItems.length - 1));
  renderPreview();
  byId('previewModal').hidden = false;
}
function renderPreview() {
  const item = previewItems[previewIndex];
  if (!item) return;
  byId('previewTitle').textContent = item.displayPath || item.name || '预览';
  const body = byId('previewBody');
  const rel = item.displayPath || (item.trashName ? '.xmhub-trash/' + item.trashName : '');
  if (item.isImage) {
    body.innerHTML = '<img class="st-player" src="' + esc(apiAsset('thumb?path=' + encodeURIComponent(rel))) +
      '" alt="" />';
    byId('previewHint').textContent = '缩略图预览；原图路径：' + rel;
  } else if (item.isVideo) {
    body.innerHTML = '<video class="st-player" controls preload="metadata" src="' +
      esc(apiAsset('media?path=' + encodeURIComponent(rel))) + '"></video>';
    byId('previewHint').textContent = '视频按原文件流式播放；大文件拖动进度可能需要重新缓冲，不支持的格式请改用系统播放器。';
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
function renderDup() {
  const d = scanData;
  if (!d) return;
  const dup = d.duplicates || {};
  const groups = dup.groups || [];
  byId('dupPill').textContent = dup.available ? groups.length + ' 组 · 可释放 ' + fmtSize(dup.reclaimable) : '索引不可用';
  byId('dupPill').className = 'hg-dm-status-pill ' + (dup.available ? 'hg-pill-ok' : 'hg-pill-warn');
  if (!groups.length) {
    byId('dupRows').innerHTML = '<p class="hg-field-hint">没有发现重复文件分组，或官方 dupcheck 缓存尚未建立。</p>';
    return;
  }
  byId('dupRows').innerHTML = groups.map((g, gi) => {
    const files = g.files || [];
    const rel = g.displayPath || (files[0] && files[0].displayPath) || g.name || '';
    const cards = files.map((f, fi) => {
      const keep = f.path === g.suggestedKeep;
      const thumb = f.isImage || f.isVideo
        ? '<button type="button" class="st-thumb" data-preview-group="' + gi + '" data-preview-index="' + fi + '">' +
          '<img loading="lazy" src="' + esc(apiAsset('thumb?path=' + encodeURIComponent(f.displayPath))) +
          '" alt="" onerror="this.style.display=\'none\'" />' +
          '<span class="st-thumb-label" style="display:none">' + (f.isVideo ? '视频' : '图片') + '</span></button>'
        : '<button type="button" class="st-thumb" data-preview-group="' + gi + '" data-preview-index="' + fi + '">' +
          '<span class="st-thumb-label">' + esc((f.name.split('.').pop() || '文件').toUpperCase()) + '</span></button>';
      const parentDir = (f.displayPath || '').split('/').slice(0, -1).join('/') || '/';
      return '<div class="st-card' + (keep ? ' is-keep' : '') + '">' + thumb +
        '<div class="st-card-meta">' +
        '<label><input type="checkbox" data-dup-keep="' + gi + '" data-dup-path="' + esc(f.path) + '"' +
        (keep ? ' checked' : '') + ' /> 保留</label>' +
        '<span class="st-card-path" title="' + esc(f.displayPath) + '">' + esc(shorten(parentDir, 18)) + '</span>' +
        '</div><div class="st-card-path" title="' + esc(f.name) + '">' + esc(shorten(f.name, 24)) +
        ' · ' + esc(fmtSize(f.size)) + '</div></div>';
    }).join('');
    return '<div class="st-group" data-group="' + esc(g.id) + '">' +
      '<div class="st-group-head">' +
      '<button type="button" class="st-path-btn" data-open-path="' + esc(rel) + '" title="' + esc(rel) + '">' +
      esc(shorten(rel, 46)) + '</button>' +
      '<span class="hg-field-hint">' + esc(g.count) + ' 项 · 每项 ' + esc(fmtSize(g.size)) + '</span>' +
      '<span class="st-spacer"></span>' +
      '<button type="button" class="hg-btn hg-btn-glass hg-btn-sm" data-smart-merge="' + gi + '">智能合并</button>' +
      '</div><div class="st-cards">' + cards + '</div>' +
      '<div class="st-actions"><button type="button" class="hg-btn hg-btn-glass hg-btn-sm" data-move-rest="' + gi + '">未勾选移入回收站</button></div></div>';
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
      '<button type="button" class="st-large-name" data-open-path="' + esc(disp) + '" title="' + esc(name) + '">' +
        esc(name) + '</button>' +
      '<span class="st-large-dir" data-open-path="' + esc(disp) + '" title="' + esc(dir) + '">' +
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
  byId('smartRows').innerHTML = disks + hist || '<p class="hg-field-hint">暂无 SMART 数据</p>';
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
  showPending(force ? '正在重新扫描…' : '正在读取数据…');
  showError('');
  try {
    scanData = await api('scan', { force: Boolean(force) });
    renderOverview(); renderDup(); renderLarge(); renderSmart();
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
  }
}
function selectedKeepPaths(gi) {
  return Array.from(doc.querySelectorAll('[data-dup-keep="' + gi + '"]:checked'))
    .map(el => el.getAttribute('data-dup-path'));
}
function unselectedPaths(gi) {
  return Array.from(doc.querySelectorAll('[data-dup-keep="' + gi + '"]:not(:checked)'))
    .map(el => el.getAttribute('data-dup-path'));
}
async function movePaths(paths, groupId, message) {
  if (!paths.length) { notify('没有需要移出的文件'); return; }
  try {
    const res = await api('move_to_trash', { paths: paths, groupId: groupId || '' });
    notify(message || ('已移入回收站 ' + res.moved.length + ' 项'));
    await refreshAll(true);
  } catch (exc) { notify(exc.message || '移动失败', true); }
}
async function openScopeModal() {
  try {
    const st = await api('get_scope');
    const current = (st.roots || []).filter(r => r !== st.default)
      .map(r => r.slice((st.default || '').length).replace(/\/$/, ''));
    byId('scopeInput').value = current.join('\n');
    const options = st.options || [];
    byId('scopeOptions').innerHTML = options.length
      ? options.slice(0, 60).map(name =>
        '<div class="st-row"><span>' + esc(shorten(name, 50)) + '</span><span>' +
        '<button type="button" class="hg-btn hg-btn-glass hg-btn-sm" data-scope-pick="' +
        esc(name) + '">追加</button></span></div>').join('')
      : '<p class="hg-field-hint">未读取到用户数据目录列表，可直接输入相对路径。</p>';
    byId('scopeModal').hidden = false;
  } catch (exc) { notify(exc.message || '读取范围失败', true); }
}
async function saveScope() {
  const picked = byId('scopeInput').value.split('\n').map(s => s.trim()).filter(Boolean);
  try {
    await api('set_scope', { subdirs: picked });
    byId('scopeModal').hidden = true;
    notify(picked.length ? '已限定到 ' + picked.length + ' 个目录' : '已恢复扫描全部用户数据');
    await refreshAll(true);
  } catch (exc) { notify(exc.message || '保存范围失败', true); }
}
function selectedTrashIds() {
  return Array.from(doc.querySelectorAll('[data-trash-id]:checked')).map(el => el.getAttribute('data-trash-id'));
}
function bindEvents() {
  doc.addEventListener('click', async ev => {
    const closer = ev.target.closest('[data-modal-close]');
    if (closer) {
      const modal = byId(closer.getAttribute('data-modal-close'));
      if (modal) modal.hidden = true;
      if (closer.getAttribute('data-modal-close') === 'confirmModal') confirmCallback = null;
      return;
    }
    if (ev.target.classList && ev.target.classList.contains('hg-modal-overlay')) {
      ev.target.hidden = true;
      if (ev.target.id === 'confirmModal') confirmCallback = null;
      return;
    }
    const tab = ev.target.closest('[data-page]');
    if (tab) { switchPage(tab.getAttribute('data-page')); return; }
    const pathBtn = ev.target.closest('[data-open-path]');
    if (pathBtn) {
      const rel = pathBtn.getAttribute('data-open-path');
      const base = (scanData && scanData.scope && scanData.scope.default) || '';
      openPathModal(rel, base + rel.replace(/^\//, ''));
      return;
    }
    const pick = ev.target.closest('[data-scope-pick]');
    if (pick) {
      const box = byId('scopeInput');
      const lines = box.value.split('\n').map(s => s.trim()).filter(Boolean);
      const name = pick.getAttribute('data-scope-pick');
      if (lines.indexOf(name) < 0) lines.push(name);
      box.value = lines.join('\n');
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
      const group = ((scanData && scanData.duplicates && scanData.duplicates.groups) || [])[gi];
      if (!group) return;
      const keep = selectedKeepPaths(gi);
      const keepSet = new Set(keep.length ? keep : [group.suggestedKeep]);
      const paths = (group.files || []).map(f => f.path).filter(p => !keepSet.has(p));
      await movePaths(paths, group.id, '智能合并完成，已将 ' + paths.length + ' 个重复项移入回收站');
      return;
    }
    const rest = ev.target.closest('[data-move-rest]');
    if (rest) {
      const gi = Number(rest.getAttribute('data-move-rest'));
      const group = ((scanData && scanData.duplicates && scanData.duplicates.groups) || [])[gi];
      await movePaths(unselectedPaths(gi), group ? group.id : '', '未勾选项目已移入回收站');
      return;
    }
    const card = ev.target.closest('.st-card');
    if (card) card.classList.toggle('is-keep', Boolean(card.querySelector('input[type=checkbox]:checked')));
  });
  byId('refresh').addEventListener('click', () => refreshAll(true));
  byId('btnScope').addEventListener('click', () => openScopeModal());
  byId('scopeCancel').addEventListener('click', () => { byId('scopeModal').hidden = true; });
  byId('scopeSave').addEventListener('click', () => saveScope());
  byId('btnPathClose').addEventListener('click', () => { byId('pathModal').hidden = true; });
  byId('btnCopyPath').addEventListener('click', () => {
    if (navigator.clipboard && copyPathText) navigator.clipboard.writeText(copyPathText).then(() => notify('已复制绝对路径'));
  });
  byId('btnPreviewClose').addEventListener('click', () => { byId('previewModal').hidden = true; });
  byId('btnPreviewPrev').addEventListener('click', () => { previewIndex = Math.max(0, previewIndex - 1); renderPreview(); });
  byId('btnPreviewNext').addEventListener('click', () => { previewIndex = Math.min(previewItems.length - 1, previewIndex + 1); renderPreview(); });
  byId('btnRestore').addEventListener('click', async () => {
    const ids = selectedTrashIds();
    if (!ids.length) { notify('请先勾选要还原的项目'); return; }
    try {
      const res = await api('restore', { ids: ids });
      notify('已还原 ' + res.restored.length + ' 项' + (res.blocked.length ? '，' + res.blocked.length + ' 项被阻止' : ''),
        Boolean(res.blocked.length));
      await refreshAll(true);
    } catch (exc) { notify(exc.message || '还原失败', true); }
  });
  byId('btnPurge').addEventListener('click', () => {
    const ids = selectedTrashIds();
    if (!ids.length) { notify('请先勾选要永久删除的项目'); return; }
    openConfirm('永久删除', '将永久删除选中的 ' + ids.length + ' 个回收站文件，此操作不可恢复。', async () => {
      try {
        const res = await api('purge', { ids: ids, confirm: true });
        notify('已永久删除 ' + res.purged.length + ' 项');
        await refreshAll(true);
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
})();
