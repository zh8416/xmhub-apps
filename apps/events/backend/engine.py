"""事件通知中心 —— 只读聚合与可配置告警引擎（GPL-3.0-or-later）。

设计约束：
1. 官方日志与 SQLite 库一律只读，不写入 /nas/sys、/etc/nas 或 /log；
2. 配置与扫描缓存只存放在本插件自己的 /data/backup/plugins/events/state/；
3. 外发通道默认关闭，只有用户显式开启并填写地址后，点击「测试发送」才发起请求；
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

VERSION = '0.1.1'
BASE = Path('/data/backup/plugins/events')
STATE = BASE / 'state'
CONFIG_FILE = STATE / 'config.json'
CACHE_FILE = STATE / 'scan-cache.json'

LOG_FILE = Path('/log/messages.log')
TASK_DB = Path('/nas/sys/system/data/taskcenter/taskcenter.db')
SMART_DB = Path('/etc/nas/smart.db')
EVENT_DB = Path('/nas/sys/msgcenter/event.db')

CACHE_TTL = 60
LOG_TAIL_BYTES = 2 * 1024 * 1024
LOG_MAX_LINES = 6000
MAX_EVENTS = 300

DEFAULTS = {
    'minLevel': 'WARNING',
    'dedupMinutes': 60,
    'quietEnabled': False,
    'quietStart': '23:00',
    'quietEnd': '07:00',
    'mutedTags': [],
    'webhookEnabled': False,
    'webhookUrl': '',
}

LEVELS = {'INFO': 10, 'NOTICE': 20, 'WARNING': 30, 'WARN': 30,
          'ERROR': 40, 'CRIT': 50, 'CRITICAL': 50, 'FATAL': 60, 'ALERT': 60, 'EMERG': 70}
ALERT_LEVELS = {'WARNING', 'WARN', 'ERROR', 'CRIT', 'CRITICAL', 'FATAL', 'ALERT', 'EMERG'}
LOG_RE = re.compile(r'^\[([^\]]+)\]\[([^\]]+)\]\[([^\]]+)\]\s*:\s*(.*)$')
TIME_RE = re.compile(r'^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})')
TOKEN_RE = re.compile(r'(\d+|0x[0-9a-fA-F]+|[0-9a-fA-F]{8,}|/[^\s,;)]+)')
TAG_RE = re.compile(r'^[A-Za-z0-9_.-]{1,48}$')
URL_RE = re.compile(r'^https?://[A-Za-z0-9._-]+(?::\d{1,5})?(?:/[^\s]*)?$')


def log(message: str) -> None:
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        with (STATE / 'events.log').open('a', encoding='utf-8') as handle:
            handle.write('[%s] %s\n' % (datetime.datetime.now().isoformat(timespec='seconds'), message))
    except OSError:
        pass


def read_config() -> dict:
    try:
        raw = json.loads(CONFIG_FILE.read_text(encoding='utf-8'))
        cfg = dict(DEFAULTS)
        if isinstance(raw, dict):
            for key in DEFAULTS:
                if key in raw:
                    cfg[key] = raw[key]
        cfg['minLevel'] = str(cfg['minLevel']).upper()
        if cfg['minLevel'] not in LEVELS:
            cfg['minLevel'] = 'WARNING'
        cfg['mutedTags'] = [str(t).strip() for t in (cfg['mutedTags'] or [])
                            if isinstance(t, str) and TAG_RE.fullmatch(str(t).strip())][:60]
        cfg['dedupMinutes'] = max(1, min(1440, int(cfg['dedupMinutes'] or 60)))
        cfg['webhookEnabled'] = bool(cfg['webhookEnabled'])
        cfg['webhookUrl'] = str(cfg['webhookUrl'] or '').strip()
        return cfg
    except (OSError, ValueError, TypeError):
        return dict(DEFAULTS)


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
    for key in ('quietEnabled', 'webhookEnabled'):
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
    if 'webhookUrl' in data:
        url = str(data['webhookUrl'] or '').strip()
        if url and not URL_RE.fullmatch(url):
            raise ValueError('Webhook 地址需为 http/https 链接')
        cfg['webhookUrl'] = url
    if cfg['webhookEnabled'] and not cfg['webhookUrl']:
        raise ValueError('启用 Webhook 前请先填写地址')
    STATE.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    log('config updated')
    return {'ok': True, 'config': cfg}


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
        if upper not in ALERT_LEVELS or _level_rank(upper) < min_rank:
            continue
        ts = _parse_ts(ts_raw)
        key = (tag, upper, _normalize(message))
        item = grouped.get(key)
        if item is None:
            grouped[key] = {
                'source': 'system-log', 'tag': tag, 'level': upper,
                'message': message.strip()[:500], 'time': ts, 'timestamp': ts_raw,
                'count': 1, 'key': '%s:%s' % (tag, upper),
            }
        else:
            item['count'] += 1
            if ts >= item['time']:
                item['time'] = ts
                item['timestamp'] = ts_raw
                item['message'] = message.strip()[:500]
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
        out.append({
            'source': 'smart', 'tag': 'SMART', 'level': 'ERROR' if abnormal else 'INFO',
            'message': '硬盘 %s 健康状态：%s' % (sn, health or '未知'),
            'time': int(info['time'] or 0), 'count': 1,
            'key': 'SMART:%s' % sn, 'abnormal': abnormal,
        })
    return out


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
        out.append({
            'source': 'task', 'tag': str(module or 'task'), 'level': 'INFO',
            'message': '任务 #%s %s / %s，状态 %s' % (tid, action or '未知', module or '未知', status),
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
                return cached
        except (OSError, ValueError):
            pass

    local = time.localtime(now)
    quiet = _in_quiet_hours(local, cfg)
    raw = (collect_log_events(cfg, now) + collect_smart_events(now)
           + collect_msgcenter_events() + collect_task_events())
    for item in raw:
        item['muted'] = _muted(item['tag'], cfg, quiet)
        item['active'] = (not item['muted']) and item['level'] in ALERT_LEVELS

    raw.sort(key=lambda x: (x.get('time') or 0, _level_rank(x.get('level'))), reverse=True)
    events = raw[:MAX_EVENTS]
    active = [e for e in events if e['active']]
    by_level = {}
    by_source = {}
    for e in active:
        by_level[e['level']] = by_level.get(e['level'], 0) + 1
        by_source[e['source']] = by_source.get(e['source'], 0) + 1

    result = {
        'ok': True, 'version': VERSION, 'generatedAt': now, 'cached': False,
        'config': cfg, 'quietNow': quiet,
        'summary': {
            'active': len(active), 'total': len(events),
            'muted': sum(1 for e in events if e['muted']),
            'byLevel': by_level, 'bySource': by_source,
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


def filter_events(events: list, level: str = '', source: str = '', query: str = '', limit: int = 100) -> list:
    rank = _level_rank(level) if level else 0
    q = (query or '').strip().lower()
    out = []
    for e in events:
        if rank and _level_rank(e.get('level')) < rank:
            continue
        if source and e.get('source') != source:
            continue
        if q and q not in ('%s %s' % (e.get('tag', ''), e.get('message', ''))).lower():
            continue
        out.append(e)
        if len(out) >= max(1, min(MAX_EVENTS, limit)):
            break
    return out


def test_webhook() -> dict:
    cfg = read_config()
    if not cfg['webhookEnabled'] or not cfg['webhookUrl']:
        raise ValueError('请先开启 Webhook 并填写地址')
    payload = json.dumps({
        'text': '小米 NAS 事件通知中心测试消息',
        'version': VERSION,
        'timestamp': int(time.time()),
    }, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(
        cfg['webhookUrl'], data=payload,
        headers={'Content-Type': 'application/json; charset=utf-8'}, method='POST')
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            code = resp.status
    except urllib.error.HTTPError as exc:
        raise ValueError('目标返回 HTTP %s' % exc.code)
    except (urllib.error.URLError, OSError) as exc:
        raise ValueError('发送失败：%s' % str(exc.reason or exc))
    log('webhook test ok status=%s' % code)
    return {'ok': True, 'status': code, 'message': '测试消息已发送'}
