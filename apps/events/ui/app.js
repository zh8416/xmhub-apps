/* 事件通知中心 —— 只读聚合界面（GPL-3.0-or-later）
 * 外观与交互沿用上游 HyperGlass 设计系统。
 */
(function () {
'use strict';

const doc = document;
const byId = id => doc.getElementById(id);
const API_BASE = window.__MICRO_APP_PUBLIC_PATH__ || document.baseURI;
let toastTimer = null, busy = false, scanData = null;
const timer = (fn, ms) => window.setTimeout(fn, ms);
const clearTimer = id => { if (id) window.clearTimeout(id); };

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
function initShell() {
  const shell = byId('eventsAppShell');
  if (!shell) return;
  const mode = detectChannel();
  shell.setAttribute('data-host-channel', mode);
  const port = byId('eventsScrollport');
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
function infoRow(label, value) {
  return '<div class="hg-plugin-info-row"><span>' + esc(label) + '</span><span>' + value + '</span></div>';
}
function fmtTime(sec) {
  if (!sec) return '—';
  const d = new Date(Number(sec) * 1000);
  return isNaN(d.getTime()) ? '—' : d.toLocaleString('zh-CN', { hour12: false });
}
function levelTone(level) {
  if (level === 'ERROR' || level === 'CRIT' || level === 'CRITICAL' || level === 'FATAL' || level === 'ALERT') return 'danger';
  if (level === 'WARNING' || level === 'WARN') return 'warn';
  return 'neutral';
}
function sourceLabel(source) {
  return {'system-log': '系统日志', smart: '硬盘健康', msgcenter: '消息中心', task: '任务记录'}[source] || source;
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
function switchPage(page) {
  doc.querySelectorAll('[data-page]').forEach(btn => {
    const active = btn.getAttribute('data-page') === page;
    btn.classList.toggle('is-active', active);
    if (active) btn.setAttribute('aria-current', 'page'); else btn.removeAttribute('aria-current');
  });
  doc.querySelectorAll('.page').forEach(sec => sec.classList.toggle('is-active', sec.id === 'page-' + page));
}
function showError(text) {
  const box = byId('error');
  box.textContent = text || '';
  box.hidden = !text;
}
function renderOverview(data) {
  const s = data.summary || {};
  const net = s.network || {};
  byId('stripTime').textContent = '采集时间：' + fmtTime(data.generatedAt);
  byId('stripQuiet').textContent = '静默：' + (data.quietNow ? '当前时段内' : '未生效');
  const active = Number(s.active) || 0;
  byId('ovPill').className = 'hg-dm-status-pill ' + (active ? 'hg-pill-warn' : 'hg-pill-ok');
  byId('ovPill').textContent = active ? (active + ' 条活跃告警') : '当前无活跃告警';
  const levels = Object.keys(s.byLevel || {}).sort();
  byId('ovSummary').innerHTML = [
    infoRow('活跃告警', '<strong>' + active + '</strong> 条'),
    infoRow('采集条目', esc(s.total || 0) + ' 条（静默 ' + esc(s.muted || 0) + ' 条）'),
    infoRow('级别分布', levels.length ? levels.map(k => esc(k) + ' ' + esc(s.byLevel[k])).join(' · ') : '—'),
    infoRow('网络状态', pill(net.state || '未知', net.state === 'ONLINE' ? 'ok' : 'warn')),
    infoRow('数据源', Object.keys(s.sources || {}).map(k => esc(sourceLabel(k)) + '：' +
      (s.sources[k] ? '正常' : '不可用')).join(' · ')),
  ].join('');
  const alerts = (data.events || []).filter(e => e.active).slice(0, 8);
  byId('ovAlerts').innerHTML = alerts.length ? alerts.map(e =>
    '<div class="hg-plugin-info-row"><span>' + pill(e.level, levelTone(e.level)) + ' ' + esc(e.tag) + '</span>' +
    '<span>' + esc((e.message || '').slice(0, 110)) + ' · ' + esc(fmtTime(e.time)) + '</span></div>').join('')
    : '<p class="hg-field-hint">当前筛选条件下没有活跃告警，系统状态平稳。</p>';
}
function renderEvents(items) {
  if (!items.length) {
    byId('eventList').innerHTML = '<p class="hg-field-hint">没有符合条件的事件。</p>';
    return;
  }
  byId('eventList').innerHTML = items.map(e =>
    '<div class="hg-plugin-info-row"><span>' + pill(e.level, levelTone(e.level)) + ' ' +
    esc(sourceLabel(e.source)) + ' / ' + esc(e.tag) +
    (e.muted ? ' ' + pill('已静默', 'neutral') : '') + '</span>' +
    '<span>' + esc((e.message || '').slice(0, 160)) + (e.count > 1 ? '（合并 ' + esc(e.count) + ' 次）' : '') +
    ' · ' + esc(fmtTime(e.time)) + '</span></div>').join('');
}
function renderTasks(items) {
  if (!items.length) {
    byId('taskList').innerHTML = '<p class="hg-field-hint">暂无任务记录。</p>';
    return;
  }
  byId('taskList').innerHTML = items.map(e =>
    '<div class="hg-plugin-info-row"><span>' + esc(e.tag) + ' / ' + esc(e.action || '任务') + '</span>' +
    '<span>状态 ' + esc(e.status) + ' · ' + esc(fmtTime(e.time)) + '</span></div>').join('');
}
function renderSmart(items) {
  if (!items.length) {
    byId('smartList').innerHTML = '<p class="hg-field-hint">未读取到 SMART 历史记录。</p>';
    return;
  }
  byId('smartList').innerHTML = items.map(e =>
    '<div class="hg-plugin-info-row"><span>' + esc(e.message) + '</span><span>' +
    pill(e.abnormal ? '需关注' : '正常', e.abnormal ? 'danger' : 'ok') + ' · ' + esc(fmtTime(e.time)) +
    '</span></div>').join('');
}
function renderRules(cfg) {
  byId('cfgMinLevel').value = cfg.minLevel || 'WARNING';
  byId('cfgDedup').value = cfg.dedupMinutes || 60;
  byId('cfgQuietEnabled').value = cfg.quietEnabled ? 'on' : 'off';
  byId('cfgQuietStart').value = cfg.quietStart || '23:00';
  byId('cfgQuietEnd').value = cfg.quietEnd || '07:00';
  byId('cfgMutedTags').value = (cfg.mutedTags || []).join('\n');
  byId('cfgWebhookEnabled').value = cfg.webhookEnabled ? 'on' : 'off';
  byId('cfgWebhookUrl').value = cfg.webhookUrl || '';
}
async function refreshAll(force) {
  if (busy) return;
  busy = true;
  byId('pending').textContent = force ? '正在重新采集事件…' : '正在读取事件…';
  byId('pending').hidden = false;
  showError('');
  try {
    const data = await api('scan', { force: Boolean(force) });
    scanData = data;
    renderOverview(data);
    renderRules(data.config || {});
    await applyFilter();
    renderTasks((data.events || []).filter(e => e.source === 'task'));
    renderSmart((data.events || []).filter(e => e.source === 'smart'));
  } catch (exc) {
    showError(exc.message || '读取事件失败');
  } finally {
    busy = false;
    byId('pending').hidden = true;
  }
}
async function applyFilter() {
  if (!scanData) return;
  try {
    const res = await api('events', {
      level: byId('filterLevel').value,
      source: byId('filterSource').value,
      q: byId('filterQuery').value.trim(),
      limit: 120,
    });
    renderEvents(res.events || []);
  } catch (exc) {
    showError(exc.message || '筛选失败');
  }
}
async function saveRules() {
  const tags = byId('cfgMutedTags').value.split('\n').map(s => s.trim()).filter(Boolean);
  try {
    await api('set_config', {
      minLevel: byId('cfgMinLevel').value,
      dedupMinutes: Number(byId('cfgDedup').value) || 60,
      quietEnabled: byId('cfgQuietEnabled').value === 'on',
      quietStart: byId('cfgQuietStart').value,
      quietEnd: byId('cfgQuietEnd').value,
      mutedTags: tags,
      webhookEnabled: byId('cfgWebhookEnabled').value === 'on',
      webhookUrl: byId('cfgWebhookUrl').value.trim(),
    });
    notify('规则已保存');
    await refreshAll(true);
  } catch (exc) {
    notify(exc.message || '保存失败', true);
  }
}
async function testWebhook() {
  try {
    const res = await api('test_webhook', {});
    notify(res.message || '测试消息已发送');
  } catch (exc) {
    notify(exc.message || '测试发送失败', true);
  }
}
function bindEvents() {
  doc.addEventListener('click', async ev => {
    const tab = ev.target.closest('[data-page]');
    if (tab) { switchPage(tab.getAttribute('data-page')); return; }
  });
  byId('refresh').addEventListener('click', () => refreshAll(true));
  byId('btnFilter').addEventListener('click', () => applyFilter());
  byId('filterQuery').addEventListener('keydown', ev => { if (ev.key === 'Enter') applyFilter(); });
  byId('btnSaveRules').addEventListener('click', () => saveRules());
  byId('btnTestWebhook').addEventListener('click', () => testWebhook());
}
try { initShell(); }
catch (exc) { showError('界面初始化异常：' + (exc.message || exc)); }
try { bindEvents(); }
catch (exc) { showError('事件绑定异常：' + (exc.message || exc)); }
refreshAll(false);
})();
