/* 事件通知中心 —— 中文归类与通知渠道界面（GPL-3.0-or-later）
 * 外观与交互沿用上游 HyperGlass 设计系统。
 */
(function () {
'use strict';

function runPlugin(mountRoot, ctx) {
const doc = mountRoot || document;
if (ctx && ctx.basePath) window.__XMHUB_BASE_PATH__ = ctx.basePath;
const byId = id => doc.getElementById(id);
const API_BASE = (() => {
  const raw = (ctx && ctx.basePath) || window.__MICRO_APP_PUBLIC_PATH__;
  if (raw) {
    const clean = String(raw).split(/[?#]/)[0].replace(/\/+$/, '') + '/';
    try { return new URL(clean, document.baseURI || window.location.href).href; }
    catch (_) { return clean; }
  }
  return document.baseURI;
})();
let toastTimer = null, busy = false, scanData = null, channels = [], editingChannelId = '';
const timer = (fn, ms) => window.setTimeout(fn, ms);
const clearTimer = id => { if (id) window.clearTimeout(id); };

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
  // 与上游一致：仅非 PC 微应用通道、且市场路径为插件中心根路径时才显示返回按钮
  const brandLogo = doc.querySelector('.hg-brand-logo');
  if (brandLogo && ctx && ctx.basePath) {
    try { brandLogo.src = new URL('icon.png', API_BASE).href; }
    catch (_) { brandLogo.src = String(ctx.basePath).replace(/[?#].*$/, '').replace(/\/+$/, '') + '/icon.png'; }
  }
  const marketMeta = document.querySelector('meta[name="plugin-market-path"]');
  const marketPath = (ctx && ctx.marketPath) || (marketMeta && marketMeta.content || '').trim();
  const isDesktop = typeof detectChannel === 'function' && detectChannel() === 'desktop_micro_app';
  const showReturn = /^\/(?:plugin\/u?\d+\/pluginhub\/)?$/.test(marketPath) && (!ctx || typeof ctx.onReturn === 'function');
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
  const closeBtn = byId('notifClose');
  if (!bell || !pop || !list) return;
  const setOpen = open => {
    pop.hidden = !open;
    bell.setAttribute('aria-expanded', open ? 'true' : 'false');
  };
  const renderNotifs = items => {
    const arr = Array.isArray(items) ? items : [];
    if (count) count.textContent = arr.length ? arr.length + ' 条' : '';
    if (badge) {
      badge.textContent = arr.length > 99 ? '99+' : String(arr.length);
      badge.hidden = !arr.length;
    }
    if (!arr.length) {
      list.innerHTML = '<div class="hg-notif-empty">暂无提醒</div>';
      return;
    }
    list.innerHTML = arr.slice(0, 30).map(n => {
      const title = esc(n.title || n.summary || n.message || '通知');
      const detail = esc(n.message || n.detail || n.body || '');
      const rawTime = Number(n.createdAt || n.at || 0);
      const when = rawTime ? esc(new Date(rawTime > 1e12 ? rawTime : rawTime * 1000).toLocaleString('zh-CN')) : '';
      return '<div class="hg-state-panel hg-notif-item"><div class="hg-notif-item-meta-row"><strong>' + title + '</strong><span>' + when + '</span></div>' +
        (detail ? '<div class="hg-field-hint">' + detail + '</div>' : '') + '</div>';
    }).join('');
  };
  const loadNotifs = async () => {
    try {
      const res = await fetch('/api/notifications', { credentials: 'include', headers: { Accept: 'application/json' } });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      const data = await res.json();
      renderNotifs(data && data.notifications);
    } catch (_) {
      if (count) count.textContent = '';
      if (badge) badge.hidden = true;
      list.innerHTML = '<div class="hg-notif-empty">当前入口无法读取通知中心，请返回插件市场查看提醒。<div class="hg-notif-link-row" style="justify-content:center;margin-top:10px"><button id="notifGoMarket" class="hg-btn hg-btn-glass hg-btn-sm" type="button">返回插件市场</button></div></div>';
      const go = byId('notifGoMarket');
      if (go) go.addEventListener('click', goMarket);
    }
  };
  bell.addEventListener('click', () => {
    const open = pop.hidden;
    setOpen(open);
    if (open) loadNotifs();
  });
  if (closeBtn) closeBtn.addEventListener('click', () => setOpen(false));
  doc.addEventListener('click', ev => {
    if (!pop.hidden && !pop.contains(ev.target) && !bell.contains(ev.target)) setOpen(false);
  });
  doc.addEventListener('keydown', ev => {
    if (ev.key === 'Escape' && !pop.hidden) setOpen(false);
  });
}

function initShell() {
  if (typeof initShellChrome === "function") initShellChrome(ctx);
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
  if (level === 'ERROR' || level === 'ERR' || level === 'CRIT' || level === 'CRITICAL' || level === 'FATAL' || level === 'ALERT') return 'danger';
  if (level === 'WARNING' || level === 'WARN') return 'warn';
  return 'neutral';
}
function levelName(e) {
  return e.levelLabel || e.level || '信息';
}
function sourceLabel(source) {
  return {'system-log': '系统日志', smart: '硬盘健康', msgcenter: '消息中心', task: '任务记录'}[source] || source;
}
function channelTypeName(type) {
  return type === 'pushplus' ? 'PushPlus 推送加' : '通用 Webhook';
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
  doc.querySelectorAll('.page').forEach(sec => {
    const active = sec.id === 'page-' + page;
    sec.classList.toggle('is-active', active);
    sec.hidden = !active;
  });
  if (page === 'channels') renderChannels();
}
function showError(text) {
  const box = byId('error');
  box.textContent = text || '';
  box.hidden = !text;
}
function alertRow(e, idx) {
  const cat = e.category || '其他系统事件';
  const summary = e.summary || cat;
  const meta = (e.count > 1 ? '合并 ' + e.count + ' 次 · ' : '') + fmtTime(e.time);
  const pos = idx == null ? (scanData ? scanData.events.indexOf(e) : -1) : idx;
  return '<div class="ev-alert-row" data-idx="' + esc(pos) + '">' +
    '<div class="ev-alert-main">' +
      '<div class="ev-alert-title">' + pill(levelName(e), levelTone(e.level)) +
        '<span class="ev-alert-cat">' + esc(cat) + '</span>' +
        (e.muted ? ' ' + pill('已静默', 'neutral') : '') + '</div>' +
      '<div class="ev-alert-summary" title="' + esc(summary) + '">' + esc(summary) + '</div>' +
    '</div>' +
    '<div class="ev-alert-meta">' + esc(meta) + '</div>' +
  '</div>';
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
  const cats = Object.keys(s.byCategory || {}).sort((a, b) => s.byCategory[b] - s.byCategory[a]);
  byId('ovCategories').innerHTML = cats.length ? cats.map(cat =>
    '<div class="hg-plugin-info-row ev-pick-category" data-category="' + esc(cat) + '" style="cursor:pointer">' +
    '<span>' + esc(cat) + '</span><span><strong>' + esc(s.byCategory[cat]) + '</strong> 条 →</span></div>').join('')
    : '<p class="hg-field-hint">当前没有活跃告警分类。</p>';
  const alerts = (data.events || []).filter(e => e.active).slice(0, 20);
  byId('ovAlerts').innerHTML = alerts.length ? alerts.map(alertRow).join('')
    : '<p class="hg-field-hint">当前筛选条件下没有活跃告警，系统状态平稳。</p>';
}
function renderEvents(items) {
  if (!items.length) {
    byId('eventList').innerHTML = '<p class="hg-field-hint">没有符合条件的事件。</p>';
    return;
  }
  const all = (scanData && scanData.events) || [];
  byId('eventList').innerHTML = items.map(e => alertRow(e,
    all.findIndex(x => x.key === e.key && x.message === e.message && x.time === e.time)
  )).join('');
}
function renderTasks(items) {
  if (!items.length) {
    byId('taskList').innerHTML = '<p class="hg-field-hint">暂无任务记录。</p>';
    return;
  }
  byId('taskList').innerHTML = items.map(e =>
    '<div class="hg-plugin-info-row"><span>' + esc(e.category || '任务中心') + '</span>' +
    '<span>' + esc(e.summary || e.action || '任务') + ' · ' + esc(fmtTime(e.time)) + '</span></div>').join('');
}
function renderSmart(items) {
  if (!items.length) {
    byId('smartList').innerHTML = '<p class="hg-field-hint">未读取到 SMART 历史记录。</p>';
    return;
  }
  byId('smartList').innerHTML = items.map(e =>
    '<div class="hg-plugin-info-row"><span>' + esc(e.summary || e.message) + '</span><span>' +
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
  channels = Array.isArray(cfg.channels) ? cfg.channels : [];
  renderChannels();
}
function renderChannels() {
  const list = byId('channelList');
  if (!channels.length) {
    list.innerHTML = '<p class="hg-field-hint">尚未配置通知渠道。添加 PushPlus 推送加或通用 Webhook 后，默认保持关闭，需要时启用并测试发送。</p>';
    return;
  }
  list.innerHTML = channels.map(c => {
    const detail = c.type === 'pushplus'
      ? ('Token：' + (c.tokenMasked || '未设置') + (c.topic ? ' · 主题：' + c.topic : '') + ' · ' + (c.channel || 'wechat'))
      : ('地址：' + (c.url || '未设置'));
    return '<div class="ev-channel-row">' +
      '<div class="ev-channel-main">' +
        '<div class="ev-channel-name">' + esc(c.name) + ' ' + pill(c.enabled ? '已启用' : '已关闭', c.enabled ? 'ok' : 'neutral') + '</div>' +
        '<div class="ev-channel-sub">' + esc(channelTypeName(c.type)) + ' · ' + esc(detail) + '</div>' +
      '</div>' +
      '<div class="ev-actions">' +
        '<button type="button" class="hg-btn hg-btn-glass hg-btn-sm" data-ch-test="' + esc(c.id) + '">测试发送</button>' +
        '<button type="button" class="hg-btn hg-btn-glass hg-btn-sm" data-ch-toggle="' + esc(c.id) + '">' + (c.enabled ? '停用' : '启用') + '</button>' +
        '<button type="button" class="hg-btn hg-btn-glass hg-btn-sm" data-ch-edit="' + esc(c.id) + '">编辑</button>' +
        '<button type="button" class="hg-btn hg-btn-glass hg-btn-sm" data-ch-del="' + esc(c.id) + '">删除</button>' +
      '</div>' +
    '</div>';
  }).join('');
}
function syncChannelForm() {
  const type = byId('chType').value;
  byId('chPushFields').hidden = type !== 'pushplus';
  byId('chWebhookFields').hidden = type !== 'webhook';
}
function resetChannelForm() {
  editingChannelId = '';
  byId('channelFormTitle').textContent = '新增通知渠道';
  byId('btnCancelChannel').hidden = true;
  byId('chType').value = 'pushplus';
  byId('chName').value = '';
  byId('chToken').value = '';
  byId('chTopic').value = '';
  byId('chPpChannel').value = 'wechat';
  byId('chTemplate').value = 'markdown';
  byId('chUrl').value = '';
  syncChannelForm();
}
function startEditChannel(id) {
  const c = channels.find(x => x.id === id);
  if (!c) return;
  editingChannelId = id;
  byId('channelFormTitle').textContent = '编辑通知渠道：' + c.name;
  byId('btnCancelChannel').hidden = false;
  byId('chType').value = c.type;
  byId('chName').value = c.name || '';
  byId('chToken').value = c.tokenMasked || '';
  byId('chTopic').value = c.topic || '';
  byId('chPpChannel').value = c.channel || 'wechat';
  byId('chTemplate').value = c.template || 'markdown';
  byId('chUrl').value = c.url || '';
  syncChannelForm();
}
async function persistChannels(next, message) {
  try {
    await api('set_config', { channels: next });
    notify(message || '通知渠道已保存');
    await refreshAll(false);
  } catch (exc) {
    notify(exc.message || '保存渠道失败', true);
  }
}
async function saveChannel() {
  const type = byId('chType').value;
  const item = {
    id: editingChannelId || (type + '-' + Date.now().toString(36)),
    type: type,
    name: byId('chName').value.trim(),
    enabled: false,
    token: byId('chToken').value.trim(),
    topic: byId('chTopic').value.trim(),
    channel: byId('chPpChannel').value,
    template: byId('chTemplate').value,
    url: byId('chUrl').value.trim(),
  };
  if (editingChannelId) {
    const old = channels.find(x => x.id === editingChannelId);
    if (old) item.enabled = Boolean(old.enabled);
  }
  const next = channels.slice();
  const idx = next.findIndex(x => x.id === item.id);
  if (idx >= 0) next[idx] = item; else next.push(item);
  await persistChannels(next, editingChannelId ? '渠道已更新' : '渠道已添加');
  resetChannelForm();
}
function showDetail(e) {
  if (!e) return;
  byId('detailMeta').innerHTML = [
    infoRow('中文分类', esc(e.category || '其他系统事件')),
    infoRow('中文摘要', esc(e.summary || '—')),
    infoRow('级别 / 来源', esc(levelName(e)) + ' · ' + esc(sourceLabel(e.source))),
    infoRow('标签 / 时间', '<span class="ev-chip">' + esc(e.tag) + '</span> · ' + esc(fmtTime(e.time))),
    infoRow('合并次数', esc(e.count || 1) + ' 次'),
  ].join('');
  byId('detailRaw').textContent = e.message || e.summary || '（无原始日志）';
  byId('detailModal').hidden = false;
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
      category: byId('filterCategory').value,
      q: byId('filterQuery').value.trim(),
      limit: 300,
    });
    const sel = byId('filterCategory');
    const current = sel.value;
    const cats = res.categories || (scanData.summary && Object.keys(scanData.summary.byCategory || {})) || [];
    sel.innerHTML = '<option value="">全部分类</option>' + cats.map(c =>
      '<option value="' + esc(c) + '"' + (c === current ? ' selected' : '') + '>' + esc(c) + '</option>').join('');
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
      channels: channels,
    });
    notify('规则已保存');
    await refreshAll(true);
  } catch (exc) {
    notify(exc.message || '保存失败', true);
  }
}
async function testChannel(id) {
  try {
    const res = await api('test_channel', { id: id || '' });
    notify(res.message || '测试消息已发送');
  } catch (exc) {
    notify(exc.message || '测试发送失败', true);
  }
}
function bindEvents() {
  doc.addEventListener('click', async ev => {
    const tab = ev.target.closest('[data-page]');
    if (tab) { switchPage(tab.getAttribute('data-page')); return; }
    const cat = ev.target.closest('[data-category]');
    if (cat) {
      byId('filterCategory').value = cat.getAttribute('data-category');
      switchPage('events');
      await applyFilter();
      return;
    }
    const row = ev.target.closest('[data-idx]');
    if (row && scanData) {
      const idx = Number(row.getAttribute('data-idx'));
      showDetail((scanData.events || [])[idx]);
      return;
    }
    if (ev.target.closest('#btnDetailClose') || ev.target === byId('detailModal')) {
      byId('detailModal').hidden = true;
      return;
    }
    const action = ev.target.closest('[data-ch-test],[data-ch-toggle],[data-ch-edit],[data-ch-del]');
    if (action) {
      const id = action.getAttribute('data-ch-test') || action.getAttribute('data-ch-toggle') ||
        action.getAttribute('data-ch-edit') || action.getAttribute('data-ch-del');
      if (action.hasAttribute('data-ch-test')) { await testChannel(id); return; }
      if (action.hasAttribute('data-ch-edit')) { startEditChannel(id); return; }
      const next = channels.map(c => c.id === id
        ? Object.assign({}, c, { enabled: action.hasAttribute('data-ch-toggle') ? !c.enabled : c.enabled })
        : c).filter(c => action.hasAttribute('data-ch-del') ? c.id !== id : true);
      await persistChannels(next, action.hasAttribute('data-ch-del') ? '渠道已删除' : '渠道状态已更新');
      if (editingChannelId === id) resetChannelForm();
      return;
    }
  });
  byId('refresh').addEventListener('click', () => refreshAll(true));
  byId('btnFilter').addEventListener('click', () => applyFilter());
  byId('filterQuery').addEventListener('keydown', ev => { if (ev.key === 'Enter') applyFilter(); });
  byId('btnSaveRules').addEventListener('click', () => saveRules());
  byId('chType').addEventListener('change', syncChannelForm);
  byId('btnSaveChannel').addEventListener('click', () => saveChannel());
  byId('btnCancelChannel').addEventListener('click', resetChannelForm);
}
try { initShell(); }
catch (exc) { showError('界面初始化异常：' + (exc.message || exc)); }
try { bindEvents(); resetChannelForm(); }
catch (exc) { showError('事件绑定异常：' + (exc.message || exc)); }
refreshAll(false);

  return function unmountPlugin() {
    try { if (typeof stopPlugin === 'function') stopPlugin(); } catch (_) {}
  };
}

  const activeRoot = window.__XMHUB_ACTIVE_ROOT__;
  if (activeRoot) {
    window.__XMHUB_ACTIVE_START__ = runPlugin(activeRoot, window.__XMHUB_ACTIVE_CTX__ || {});
    return;
  }
  // 与上游 devicemanager.js 的 $y() 一致：遍历所有可能的 realm 注册适配器，
  // 覆盖 PC 微应用沙箱下 globalThis / window / rawWindow / proxyWindow 不一致的情况。
  const mountAdapter = {
    mount(root, context) {
      const ctx = context || {};
      window.__XMHUB_ACTIVE_ROOT__ = root;
      window.__XMHUB_ACTIVE_CTX__ = ctx;
      return runPlugin(root, ctx);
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
      realm.XiaomiNasPluginUI['events'] = mountAdapter;
    } catch (_) {}
  }
  if (document.querySelector('[data-workbench-root]')) {
    runPlugin(document, {});
  }
})();
