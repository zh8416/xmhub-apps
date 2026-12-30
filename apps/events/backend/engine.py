"""事件通知中心 —— 只读聚合、中文归类与通知渠道引擎（GPL-3.0-or-later）。

设计约束：
1. 官方日志与 SQLite 库一律只读，不写入 /nas/sys、/etc/nas 或 /log；
2. 配置与扫描缓存只存放在本插件自己的 /data/backup/plugins/events/state/；
3. 通知渠道默认全部关闭，只有用户显式开启并点击「测试发送」才发起请求；
4. 本版本不做后台自动推送，也不修改系统消息中心或任务中心。
"""
from __future__ import annotations

import datetime
import json
import os
import re
import sqlite3
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

VERSION = '0.2.10'
BASE = Path('/data/backup/plugins/events')
STATE = BASE / 'state'
CONFIG_FILE = STATE / 'config.json'
CACHE_FILE = STATE / 'scan-cache.json'

LOG_FILE = Path('/log/messages.log')
TASK_DB = Path('/nas/sys/system/data/taskcenter/taskcenter.db')
SMART_DB = Path('/etc/nas/smart.db')
EVENT_DB = Path('/nas/sys/msgcenter/event.db')

CACHE_TTL = 60
LOG_TAIL_BYTES = 8 * 1024 * 1024
LOG_MAX_LINES = 30000
MAX_EVENTS = 500

DEFAULTS = {
    'minLevel': 'INFO',
    'dedupMinutes': 10,
    'quietEnabled': False,
    'quietStart': '23:00',
    'quietEnd': '07:00',
    'mutedTags': [],
    'channels': [],
}

LEVELS = {'INFO': 10, 'NOTICE': 20, 'WARNING': 30, 'WARN': 30,
          'ERROR': 40, 'ERR': 40, 'CRIT': 50, 'CRITICAL': 50,
          'FATAL': 60, 'ALERT': 60, 'EMERG': 70}
ALERT_LEVELS = {'WARNING', 'WARN', 'ERROR', 'ERR', 'CRIT', 'CRITICAL',
                'FATAL', 'ALERT', 'EMERG'}
LEVEL_LABELS = {
    'INFO': '信息', 'NOTICE': '提示', 'WARNING': '警告', 'WARN': '警告',
    'ERROR': '错误', 'ERR': '错误', 'CRIT': '严重', 'CRITICAL': '严重',
    'FATAL': '致命', 'ALERT': '紧急', 'EMERG': '紧急',
}
LOG_RE = re.compile(r'^\[([^\]]+)\]\[([^\]]+)\]\[([^\]]+)\]\s*:\s*(.*)$')
TIME_RE = re.compile(r'^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})')
TOKEN_RE = re.compile(r'(\d+|0x[0-9a-fA-F]+|[0-9a-fA-F]{8,}|/[^\s,;)]+)')
TAG_RE = re.compile(r'^[A-Za-z0-9_.-]{1,48}$')
URL_RE = re.compile(r'^https?://[A-Za-z0-9._-]+(?::\d{1,5})?(?:/[^\s]*)?$')
CHANNEL_TYPES = {'pushplus', 'webhook'}
MASK_RE = re.compile(r'^\*{4,}[A-Za-z0-9_-]{0,6}$')

# 告警中文归类规则：(标签匹配, 消息关键词, 中文类别, 中文摘要)
# 顺序匹配，第一条命中生效；关键词为空表示仅按标签匹配。
CLASSIFY_RULES = [
    ('MICONT', ('OnAddPrivateTxt', 'unknown ifname'), '米家互联 · 设备发现',
     '发现服务未登记本机网络接口，忽略该接口广播'),
    ('MICONT', ('OnDeviceFound', 'unsupported medium type'), '米家互联 · 设备发现',
     '发现不支持直连协议的设备，已忽略'),
    ('MICONT', ('OnDeviceLost',), '米家互联 · 设备发现',
     '局域网设备离线或发现记录失效'),
    ('MICONT', ('lyra-identity', 'CheckCertCred', 'GetSharedUidList'), '米家互联 · 身份认证',
     '设备身份或共享账号证书校验未通过'),
    ('MICONT', ('lyra-conn-trans', 'kcp failed', 'SendTransData', 'ClearPriorityBuffer'),
     '米家互联 · 连接传输', '米家设备连接通道或数据传输异常'),
    ('MICONT', ('lyra-conn-phys', 'lyra-conn-mgr', 'OnConnectionLost', 'no channel'),
     '米家互联 · 连接传输', '米家设备物理连接中断'),
    ('MICONT', ('lyra-mpt', 'OnSessionDisconnected'), '米家互联 · 连接传输',
     '米家投屏/媒体传输会话断开'),
    ('MICONT', ('MISS_MTP', 'lyra-remote', 'MTP_'), '米家互联 · 远程服务',
     '米家远程传输服务会话或信令异常'),
    ('MICONT', ('lyra-net-remote', 'ssid not match', 'ConnectionAuthRemote'),
     '米家互联 · 远程服务', '远程协助网络或 Wi-Fi 信息不匹配'),
    ('MICONT', (), '米家互联 · 其他', '米家互联服务运行提示'),
    ('NETCHECK', ('run success', 'check ok'), '网络连通 · 检查通过',
     '网络连通性检查通过（固件以 ERR 级别记录成功）'),
    ('NETCHECK', ('not up', 'link down', 'carrier'), '网络连通 · 链路异常',
     '主网卡链路未就绪或载波中断'),
    ('NETCHECK', ('ping', 'timeout', 'failed'), '网络连通 · 出口异常',
     '网关或外网连通性检测失败'),
    ('NETCHECK', (), '网络连通 · 检查', '网络状态检查提示'),
    ('SYSTEMD', ('Unknown key name',), '系统服务 · 单元配置',
     '服务单元含有固件不识别的配置项，已忽略'),
    ('SYSTEMD', ('KillMode=none',), '系统服务 · 单元配置',
     '服务单元使用不安全的 KillMode=none 配置'),
    ('SYSTEMD', ('PIDFile=', 'legacy directory'), '系统服务 · 单元配置',
     '服务单元 PIDFile 路径已自动迁移到 /run'),
    ('SYSTEMD', ('Reloading', 'Started', 'Stopped'), '系统服务 · 生命周期',
     '系统服务重载或启停'),
    ('SYSTEMD', (), '系统服务 · 提示', 'systemd 服务运行提示'),
    ('MIIO_CLIENT', ('Token private',), '米家客户端 · 令牌',
     '米家客户端令牌访问受限'),
    ('MIIO_CLIENT', ('payload too long',), '米家客户端 · 消息',
     '米家客户端上报消息长度超出限制'),
    ('MIIO_CLIENT', (), '米家客户端 · 通信',
     '米家客户端与本地服务通信'),
    ('FCGI-CGI', ('No token found',), '网页接口 · 认证',
     '网页请求未携带访问令牌'),
    ('FCGI-CGI', ('No client certificate',), '网页接口 · 认证',
     '网页请求未提供客户端证书'),
    ('FCGI-CGI', ('Certificate authentication successful',), '网页接口 · 认证',
     '网页请求证书认证通过'),
    ('FCGI-CGI', (), '网页接口 · 认证', '网页接口访问提示'),
    ('LUCI', ('Failed to open',), '管理界面 · 配置读取',
     '管理页面读取用户共享配置失败'),
    ('LUCI', ('batchUpdateFileFavorite',), '管理界面 · 收藏',
     '收藏夹批量更新结果提示'),
    ('LUCI', (), '管理界面 · 请求', '管理页面请求记录'),
    ('DROPBEAR', ('PAM password auth succeeded', 'Auth succeeded'), '远程登录 · SSH',
     'SSH 登录认证成功'),
    ('DROPBEAR', ('Child connection', 'Exit ('), '远程登录 · SSH',
     'SSH 连接建立或断开'),
    ('DROPBEAR', (), '远程登录 · SSH', 'SSH 服务提示'),
    ('IPC', ('refresh_token', 'access_token'), '云端账号 · 令牌',
     '米家云端令牌读取失败，检查账号登录状态'),
    ('IPC', (), '云端账号 · 同步', '云端账号同步提示'),
    ('PYTHON3', ('[hub]',), '插件中心 · 接口', '插件中心接口访问提示'),
    ('CROND', (), '定时任务 · 执行', '系统定时任务执行'),
    ('SYSOTA', (), '固件升级 · 检查', '固件版本检查'),
    ('HDIDLE', (), '硬盘休眠 · 状态', '硬盘活动与休眠状态'),
    ('CHECK_BTRFS.SH', (), '文件系统 · 巡检', 'Btrfs 文件系统健康检查'),
    ('SYSLOG-NG', (), '系统日志 · 轮转', '系统日志轮转与统计'),
    ('FINDEXD', (), '文件索引 · 扫描', '文件索引库扫描'),
    ('DSYNC', (), '文件同步 · 状态', '用户数据同步任务'),
    ('PLUGIN.CGI', (), '插件中心 · 接口', '插件页面请求'),
    ('RUNUSER', (), '系统权限 · 切换', '用户身份切换会话'),
    ('SU', (), '系统权限 · 切换', '管理员切换用户会话'),
    ('TASKCENTER', (), '任务中心 · 看护', '任务中心看护心跳'),
    ('MSGCENTER', (), '消息中心 · 接口', '消息中心接口提示'),
    ('FEATURE', (), '系统功能 · 提示', '系统功能服务提示'),
]

# 固件以 ERR 级别打印成功消息，降级为信息，避免误报。
DOWNGRADE_LEVELS = {
    'NETCHECK': ('run success', 'check ok'),
    'FCGI-CGI': ('Certificate authentication successful',),
    'DROPBEAR': ('PAM password auth succeeded', 'Auth succeeded'),
}


def log(message: str) -> None:
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        with (STATE / 'events.log').open('a', encoding='utf-8') as handle:
            handle.write('[%s] %s\n' % (datetime.datetime.now().isoformat(timespec='seconds'), message))
    except OSError:
        pass


def _normalize_channel(raw: dict) -> dict:
    ctype = str(raw.get('type') or 'webhook').strip().lower()
    if ctype not in CHANNEL_TYPES:
        raise ValueError('不支持的通知渠道类型：%s' % ctype)
    name = str(raw.get('name') or '').strip()[:40]
    if not name:
        name = 'PushPlus 推送加' if ctype == 'pushplus' else '通用 Webhook'
    cid = str(raw.get('id') or '').strip()[:40]
    if not cid or not re.fullmatch(r'[A-Za-z0-9_-]+', cid):
        cid = '%s-%d' % (ctype, int(time.time() * 1000) % 100000000)
    token = str(raw.get('token') or '').strip()[:256]
    if ctype == 'pushplus' and not token:
        raise ValueError('PushPlus 渠道需要填写 token')
    url = str(raw.get('url') or '').strip()[:512]
    if ctype == 'webhook':
        if url and not URL_RE.fullmatch(url):
            raise ValueError('Webhook 地址需为 http/https 链接')
        if not url:
            raise ValueError('Webhook 渠道需要填写地址')
    topic = str(raw.get('topic') or '').strip()[:64]
    channel = str(raw.get('channel') or 'wechat').strip()[:32]
    template = str(raw.get('template') or 'markdown').strip()[:16]
    if template not in ('markdown', 'html', 'text'):
        template = 'markdown'
    return {
        'id': cid, 'type': ctype, 'name': name,
        'enabled': bool(raw.get('enabled')),
        'token': token, 'url': url, 'topic': topic,
        'channel': channel, 'template': template,
    }


def _mask_channel(channel: dict) -> dict:
    out = dict(channel)
    token = out.get('token') or ''
    out['tokenMasked'] = ('****' + token[-6:]) if token else ''
    out['tokenSet'] = bool(token)
    out.pop('token', None)
    return out


def read_config() -> dict:
    try:
        raw = json.loads(CONFIG_FILE.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    cfg = dict(DEFAULTS)
    for key in DEFAULTS:
        if key in raw:
            cfg[key] = raw[key]
    cfg['minLevel'] = str(cfg['minLevel']).upper()
    if cfg['minLevel'] not in LEVELS:
        cfg['minLevel'] = 'WARNING'
    cfg['mutedTags'] = [str(t).strip() for t in (cfg['mutedTags'] or [])
                        if isinstance(t, str) and TAG_RE.fullmatch(str(t).strip())][:60]
    cfg['dedupMinutes'] = max(1, min(1440, int(cfg['dedupMinutes'] or 60)))
    # 兼容旧版单一 webhook 配置
    channels = cfg.get('channels')
    if not isinstance(channels, list) or not channels:
        channels = []
        if raw.get('webhookUrl'):
            channels.append({'id': 'webhook-legacy', 'type': 'webhook',
                             'name': '通用 Webhook', 'enabled': bool(raw.get('webhookEnabled')),
                             'url': str(raw['webhookUrl'])})
    cfg['channels'] = []
    for item in channels:
        if isinstance(item, dict):
            try:
                cfg['channels'].append(_normalize_channel(item))
            except ValueError:
                continue
    return cfg


def public_config() -> dict:
    cfg = read_config()
    cfg['channels'] = [_mask_channel(c) for c in cfg['channels']]
    return cfg


def save_config(data: dict) -> dict:
    if not isinstance(data, dict):
        raise ValueError('配置格式不正确')
    cfg = read_config()
    if 'minLevel' in data:
        level = str(data['minLevel']).upper()
        if level not in LEVELS:
            raise ValueError('无效的最低级别')
        cfg['minLevel'] = level
    if 'dedupMinutes' in data:
        try:
            cfg['dedupMinutes'] = max(1, min(1440, int(data['dedupMinutes'])))
        except (TypeError, ValueError):
            raise ValueError('去重窗口需为 1-1440 之间的分钟数')
    for key in ('quietEnabled',):
        if key in data:
            cfg[key] = bool(data[key])
    for key in ('quietStart', 'quietEnd'):
        if key in data:
            val = str(data[key]).strip()
            if not re.fullmatch(r'([01]\d|2[0-3]):[0-5]\d', val):
                raise ValueError('静默时间需为 HH:MM 格式')
            cfg[key] = val
    if 'mutedTags' in data:
        tags = data['mutedTags']
        if not isinstance(tags, list):
            raise ValueError('静默标签需为列表')
        clean = []
        for item in tags:
            tag = str(item).strip()
            if not TAG_RE.fullmatch(tag):
                raise ValueError('静默标签包含非法字符：%s' % tag)
            clean.append(tag)
        cfg['mutedTags'] = sorted(set(clean))[:60]
    if 'channels' in data:
        channels = data['channels']
        if not isinstance(channels, list) or len(channels) > 20:
            raise ValueError('通知渠道数量需在 0-20 之间')
        old = {c['id']: c['token'] for c in cfg['channels']}
        merged = []
        for item in channels:
            if not isinstance(item, dict):
                raise ValueError('渠道格式不正确')
            cid = str(item.get('id') or '').strip()
            token = str(item.get('token') or '').strip()
            # 前端仅回传掩码时保留原 token
            if (not token or MASK_RE.fullmatch(token)) and cid in old:
                item = dict(item)
                item['token'] = old[cid]
            merged.append(_normalize_channel(item))
        ids = [c['id'] for c in merged]
        if len(set(ids)) != len(ids):
            raise ValueError('通知渠道标识重复')
        cfg['channels'] = merged
    STATE.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    log('config updated channels=%d' % len(cfg['channels']))
    return {'ok': True, 'config': public_config()}


def _ro_conn(path: Path):
    if not path.is_file():
        return None
    try:
        return sqlite3.connect('file:%s?mode=ro' % path, uri=True, timeout=5)
    except sqlite3.Error:
        return None


def _tail_lines(path: Path, max_bytes: int = LOG_TAIL_BYTES, max_lines: int = LOG_MAX_LINES) -> list[str]:
    if not path.is_file():
        return []
    try:
        size = path.stat().st_size
        with path.open('rb') as handle:
            handle.seek(max(0, size - max_bytes))
            raw = handle.read()
        lines = raw.decode('utf-8', 'replace').splitlines()
        return lines[-max_lines:]
    except OSError:
        return []


def _parse_ts(raw: str) -> int:
    m = TIME_RE.match(raw or '')
    if not m:
        return 0
    try:
        dt = datetime.datetime.fromisoformat(m.group(1))
        return int(dt.timestamp())
    except ValueError:
        return 0


def _normalize(message: str) -> str:
    clean = TOKEN_RE.sub('#', message.strip())
    return clean[:240]


def _level_rank(level: str) -> int:
    return LEVELS.get(str(level).upper(), 0)


def classify(tag: str, message: str) -> tuple[str, str]:
    """返回（中文事件类别，中文摘要）；未命中时给出通用分类。"""
    text = str(message or '')
    for rule_tag, keywords, category, summary in CLASSIFY_RULES:
        if rule_tag != tag:
            continue
        if not keywords or any(k in text for k in keywords):
            return category, summary
    return '其他系统事件', '%s 相关系统提示' % (tag or '未知服务')


def _in_quiet_hours(now: time.struct_time, cfg: dict) -> bool:
    if not cfg.get('quietEnabled'):
        return False
    current = now.tm_hour * 60 + now.tm_min
    sh, sm = (int(x) for x in cfg['quietStart'].split(':'))
    eh, em = (int(x) for x in cfg['quietEnd'].split(':'))
    start, end = sh * 60 + sm, eh * 60 + em
    if start == end:
        return False
    return (start <= current < end) if start < end else (current >= start or current < end)


def _muted(tag: str, cfg: dict, quiet: bool) -> bool:
    if tag in (cfg.get('mutedTags') or []):
        return True
    return bool(quiet)


def collect_log_events(cfg: dict, now_ts: int) -> list[dict]:
    min_rank = _level_rank(cfg['minLevel'])
    dedup = cfg['dedupMinutes'] * 60
    grouped: dict[tuple, dict] = {}
    for line in _tail_lines(LOG_FILE):
        m = LOG_RE.match(line)
        if not m:
            continue
        ts_raw, tag, level, message = m.groups()
        upper = level.upper()
        if upper not in LEVELS or _level_rank(upper) < min_rank:
            continue
        ts = _parse_ts(ts_raw)
        text = message.strip()
        # 固件误用 ERR 记录成功结果，降级为信息，避免噪音淹没真实异常
        effective = upper
        for dtag, keywords in DOWNGRADE_LEVELS.items():
            if tag == dtag and any(k in text for k in keywords):
                effective = 'INFO'
                break
        category, summary = classify(tag, text)
        # 保留原始消息特征分组：不同设备/接口的同类告警分别呈现，完全相同内容仍合并计数
        key = (tag, effective, text[:240])
        item = grouped.get(key)
        if item is None:
            grouped[key] = {
                'source': 'system-log', 'tag': tag, 'level': effective,
                'levelLabel': LEVEL_LABELS.get(effective, effective),
                'category': category, 'summary': summary,
                'message': text[:500], 'time': ts, 'timestamp': ts_raw,
                'count': 1, 'key': '%s:%s' % (tag, effective),
            }
        else:
            item['count'] += 1
            if ts >= item['time']:
                item['time'] = ts
                item['timestamp'] = ts_raw
                item['message'] = text[:500]
    out = []
    for item in grouped.values():
        if now_ts - item['time'] > dedup:
            item['count'] = 1
        out.append(item)
    return out


def collect_smart_events(now_ts: int) -> list[dict]:
    conn = _ro_conn(SMART_DB)
    if conn is None:
        return []
    try:
        rows = conn.execute('SELECT sn, health, mode, time FROM hrecords ORDER BY time DESC LIMIT 200').fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    latest = {}
    for sn, health, mode, ts in rows:
        if sn not in latest:
            latest[sn] = {'sn': sn, 'health': health, 'mode': mode, 'time': ts}
    out = []
    for sn, info in latest.items():
        health = str(info['health'] or '')
        abnormal = health.lower() not in ('normal', 'ok', 'healthy', 'passed', '')
        level = 'ERROR' if abnormal else 'INFO'
        out.append({
            'source': 'smart', 'tag': 'SMART', 'level': level,
            'levelLabel': LEVEL_LABELS[level],
            'category': '硬盘健康 · 状态',
            'summary': '硬盘 %s 健康状态：%s' % (sn, health or '未知'),
            'message': '硬盘 %s 健康状态：%s' % (sn, health or '未知'),
            'time': int(info['time'] or 0), 'count': 1,
            'key': 'SMART:%s' % sn, 'abnormal': abnormal,
        })
    return out


def _task_status_cn(status) -> str:
    return {'success': '成功', 'done': '已完成', 'failed': '失败',
            'running': '运行中', 'pending': '等待中', 'cancelled': '已取消'}.get(
                str(status or '').lower(), str(status or '未知'))


def collect_task_events() -> list[dict]:
    conn = _ro_conn(TASK_DB)
    if conn is None:
        return []
    try:
        rows = conn.execute(
            'SELECT task_id, status, module, date_create, date_done, action '
            'FROM history ORDER BY task_id DESC LIMIT 30').fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    out = []
    for tid, status, module, created, done, action in rows:
        ts = _parse_ts(str(done or created or ''))
        summary = '后台任务 #%s：%s（%s）' % (tid, action or '未命名任务', _task_status_cn(status))
        out.append({
            'source': 'task', 'tag': str(module or 'task'), 'level': 'INFO',
            'levelLabel': '信息', 'category': '任务中心 · 记录',
            'summary': summary,
            'message': summary,
            'time': ts, 'count': 1, 'key': 'TASK:%s' % tid,
            'status': status, 'action': action, 'module': module,
        })
    return out


def collect_msgcenter_events() -> list[dict]:
    conn = _ro_conn(EVENT_DB)
    if conn is None:
        return []
    try:
        exists = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='6f745f7461626c65'").fetchone()
        if not exists:
            return []
        rows = conn.execute('SELECT id, timestamp, event FROM "6f745f7461626c65" ORDER BY id DESC LIMIT 50').fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    out = []
    for eid, ts, payload in rows:
        text = str(payload or '').strip()[:400]
        out.append({
            'source': 'msgcenter', 'tag': 'MSGCENTER', 'level': 'WARNING',
            'levelLabel': '警告', 'category': '系统消息 · 事件',
            'summary': '系统消息 #%s' % eid,
            'message': text or '系统消息 #%s' % eid,
            'time': int((ts or 0) / 1000) if (ts or 0) > 100000000000 else int(ts or 0),
            'count': 1, 'key': 'MSG:%s' % eid,
        })
    return out


def collect_network_status() -> dict:
    try:
        res = subprocess.run(
            ['gdbus', 'call', '--system', '--dest', 'com.minas.netcheck',
             '--object-path', '/com/minas/netcheck',
             '--method', 'com.minas.netcheck.interface.dump'],
            capture_output=True, text=True, timeout=6)
        text = res.stdout.strip()
        m = re.search(r'\{\s*"state"\s*:\s*"([^"]+)".*?"code"\s*:\s*(-?\d+)', text)
        if m:
            return {'ok': True, 'state': m.group(1), 'code': int(m.group(2))}
    except (OSError, subprocess.SubprocessError):
        pass
    return {'ok': False, 'state': '未知', 'code': -1}


def scan(force: bool = False) -> dict:
    cfg = read_config()
    now = int(time.time())
    if not force and CACHE_FILE.is_file():
        try:
            cached = json.loads(CACHE_FILE.read_text(encoding='utf-8'))
            if isinstance(cached, dict) and now - int(cached.get('generatedAt') or 0) < CACHE_TTL:
                cached['cached'] = True
                cached['config'] = public_config()
                return cached
        except (OSError, ValueError):
            pass

    local = time.localtime(now)
    quiet = _in_quiet_hours(local, cfg)
    raw = (collect_log_events(cfg, now) + collect_smart_events(now)
           + collect_msgcenter_events() + collect_task_events())
    for item in raw:
        item['levelLabel'] = LEVEL_LABELS.get(item.get('level'), item.get('level'))
        item['muted'] = _muted(item['tag'], cfg, quiet)
        item['active'] = (not item['muted']) and item['level'] in ALERT_LEVELS

    raw.sort(key=lambda x: (x.get('time') or 0, _level_rank(x.get('level'))), reverse=True)
    events = raw[:MAX_EVENTS]
    active = [e for e in events if e['active']]
    by_level = {}
    by_source = {}
    by_category = {}
    for e in active:
        by_level[e['levelLabel']] = by_level.get(e['levelLabel'], 0) + 1
        by_source[e['source']] = by_source.get(e['source'], 0) + 1
        cat = e.get('category') or '其他系统事件'
        by_category[cat] = by_category.get(cat, 0) + 1

    result = {
        'ok': True, 'version': VERSION, 'generatedAt': now, 'cached': False,
        'config': public_config(), 'quietNow': quiet,
        'summary': {
            'active': len(active), 'total': len(events),
            'muted': sum(1 for e in events if e['muted']),
            'byLevel': by_level, 'bySource': by_source, 'byCategory': by_category,
            'network': collect_network_status(),
            'sources': {
                'log': LOG_FILE.is_file(), 'smart': SMART_DB.is_file(),
                'task': TASK_DB.is_file(), 'msgcenter': EVENT_DB.is_file(),
            },
        },
        'events': events,
    }
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        CACHE_FILE.write_text(json.dumps(result, ensure_ascii=False) + '\n', encoding='utf-8')
    except OSError:
        pass
    return result


def categories(events: list) -> list[str]:
    names = sorted({str(e.get('category') or '其他系统事件') for e in events})
    return names


def filter_events(events: list, level: str = '', source: str = '', query: str = '',
                  category_name: str = '', limit: int = 100) -> list:
    rank = _level_rank(level) if level else 0
    q = (query or '').strip().lower()
    out = []
    for e in events:
        if rank and _level_rank(e.get('level')) < rank:
            continue
        if source and e.get('source') != source:
            continue
        if category_name and (e.get('category') or '其他系统事件') != category_name:
            continue
        haystack = ' '.join(str(e.get(k) or '') for k in
                            ('tag', 'category', 'summary', 'message', 'levelLabel'))
        if q and q not in haystack.lower():
            continue
        out.append(e)
        if len(out) >= max(1, min(MAX_EVENTS, limit)):
            break
    return out


def _build_test_content(channel: dict) -> tuple[str, str]:
    title = '小米 NAS 事件通知中心 · 渠道测试'
    if channel['type'] == 'pushplus':
        content = ('### 小米 NAS 事件通知中心\n\n'
                   '这是一条来自事件通知中心的测试消息，说明 PushPlus 渠道已配置成功。\n\n'
                   '- 渠道名称：%s\n- 插件版本：%s\n- 发送时间：%s'
                   % (channel['name'], VERSION,
                      datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
    else:
        content = ('小米 NAS 事件通知中心测试消息\n渠道：%s\n版本：%s\n时间：%s'
                   % (channel['name'], VERSION,
                      datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
    return title, content


def _post_json(url: str, payload: dict, timeout: int = 10) -> tuple[int, str]:
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(
        url, data=body,
        headers={'Content-Type': 'application/json; charset=utf-8'}, method='POST')
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode('utf-8', 'replace')[:400]
    except urllib.error.HTTPError as exc:
        raise ValueError('目标返回 HTTP %s' % exc.code)
    except (urllib.error.URLError, OSError) as exc:
        raise ValueError('发送失败：%s' % str(exc.reason or exc))


def send_channel(channel: dict) -> dict:
    norm = _normalize_channel(channel)
    if not norm['enabled']:
        raise ValueError('请先启用该通知渠道')
    title, content = _build_test_content(norm)
    if norm['type'] == 'pushplus':
        payload = {
            'token': norm['token'], 'title': title, 'content': content,
            'template': norm['template'], 'channel': norm['channel'],
        }
        if norm['topic']:
            payload['topic'] = norm['topic']
        url = 'https://www.pushplus.plus/send'
        status, text = _post_json(url, payload)
        try:
            resp = json.loads(text)
        except ValueError:
            raise ValueError('PushPlus 返回格式异常：%s' % text[:120])
        code = resp.get('code')
        if code != 200:
            raise ValueError('PushPlus 返回错误：%s' % (resp.get('msg') or text[:120]))
        log('pushplus test ok channel=%s' % norm['id'])
        return {'ok': True, 'channel': norm['id'], 'status': status,
                'message': 'PushPlus 测试消息已发送'}
    payload = {'title': title, 'text': content, 'content': content,
               'channel': norm['name'], 'version': VERSION,
               'timestamp': int(time.time())}
    status, _ = _post_json(norm['url'], payload)
    log('webhook test ok channel=%s status=%s' % (norm['id'], status))
    return {'ok': True, 'channel': norm['id'], 'status': status,
            'message': '测试消息已发送'}


def test_channel(channel_id: str = '') -> dict:
    cfg = read_config()
    channels = cfg['channels']
    if not channels:
        raise ValueError('尚未配置通知渠道')
    if channel_id:
        for channel in channels:
            if channel['id'] == channel_id:
                return send_channel(channel)
        raise ValueError('未找到该通知渠道')
    for channel in channels:
        if channel['enabled']:
            return send_channel(channel)
    raise ValueError('请先在通知渠道列表中启用一个渠道')
