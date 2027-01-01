"""SSH 客户端插件 —— 多会话终端、凭据加密与安全解锁引擎（GPL-3.0-or-later）。

设计约束：
1. 进入插件必须输入插件市场「局域网管理密码」解锁，未解锁不暴露会话、密钥与连接能力；
2. 登录密码使用 AES-GCM 加密后落盘，加密密钥单独存放在本插件 state 目录（0600）；
3. 所有状态文件仅写入 /data/backup/plugins/sshterm/state/，不改动系统配置；
4. 通过系统自带 Dropbear SSH 客户端建立连接，使用 PTY 与 HTTP 长轮询转发终端数据；
5. 断连、锁定与插件卸载时确保终止全部 SSH 子进程。
"""
from __future__ import annotations

import base64
import datetime
import fcntl
import hashlib
import hmac
import ipaddress
import json
import os
import pty
import re
import secrets
import select
import signal
import struct
import subprocess
import termios
import threading
import time
from pathlib import Path

VERSION = '0.1.0'

BASE = Path('/data/backup/plugins/sshterm')
STATE = BASE / 'state'
SESSIONS_FILE = STATE / 'sessions.json'
KEYS_DIR = STATE / 'keys'
KEYS_FILE = KEYS_DIR / 'keys.json'
CONFIG_FILE = STATE / 'config.json'
PRESETS_FILE = STATE / 'presets.json'
AUDIT_FILE = STATE / 'audit.log'
LOCKOUT_FILE = STATE / 'lockout.json'
SECRET_FILE = STATE / 'secret.key'
SSH_HOME = STATE / 'ssh-home'

HUB_AUTH_FILE = Path('/data/plugin/plugin-hub/security/lan-auth.json')
PBKDF2_ITERATIONS = 200000

SSH_BIN = '/usr/bin/ssh'
DBCONVERT = '/usr/sbin/dropbearconvert'
DBKEY = '/usr/sbin/dropbearkey'

MAX_BUF = 200000
POLL_MAX = 15.0
RESIZE_MIN_COLS, RESIZE_MAX_COLS = 2, 500
RESIZE_MIN_ROWS, RESIZE_MAX_ROWS = 1, 200

USERNAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')
HOSTNAME_RE = re.compile(
    r'^(?=.{1,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)*'
    r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$')

DEFAULT_CONFIG = {
    'allowedCidrs': ['127.0.0.0/8', '10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16'],
    'allowDomain': True,
    'idleLockMinutes': 15,
    'idleDisconnectMinutes': 10,
    'maxSessions': 8,
    'maxUnlockedDevices': 5,
    'keepAliveSec': 0,
}

UNLOCK_FAIL_LIMIT = 5
UNLOCK_LOCK_SECONDS = 60

_LOG_LOCK = threading.Lock()
_CFG_LOCK = threading.Lock()
_STORE_LOCK = threading.RLock()
_SECRET_LOCK = threading.Lock()
_CONN_LOCK = threading.RLock()
_UNLOCK_LOCK = threading.Lock()
_UNLOCK = {}  # token -> {'created': ts, 'last': ts}


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def log(message: str) -> None:
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        with _LOG_LOCK:
            with (STATE / 'engine.log').open('a', encoding='utf-8') as handle:
                handle.write('[%s] %s\n' % (
                    datetime.datetime.now().isoformat(timespec='seconds'), message))
    except OSError:
        pass


def audit(owner: str, event: str, detail: dict | None = None) -> None:
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        record = {'ts': int(time.time()), 'owner': owner, 'event': event}
        if detail:
            for key, value in detail.items():
                if value is not None:
                    record[key] = value
        with _LOG_LOCK:
            with AUDIT_FILE.open('a', encoding='utf-8') as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + '\n')
    except OSError:
        pass


def read_audit(limit: int = 200) -> list[dict]:
    if not AUDIT_FILE.is_file():
        return []
    try:
        lines = AUDIT_FILE.read_text(encoding='utf-8', errors='ignore').splitlines()
    except OSError:
        return []
    out = []
    for line in lines[-max(1, min(500, limit)):]:
        try:
            item = json.loads(line)
            if isinstance(item, dict):
                out.append(item)
        except ValueError:
            continue
    out.reverse()
    return out


def _atomic_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp-' + secrets.token_hex(3))
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def _read_json(path: Path, default):
    try:
        if not path.is_file():
            return default
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------

def _clamp_int(value, low: int, high: int, default: int) -> int:
    try:
        num = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, num))


def read_config() -> dict:
    raw = _read_json(CONFIG_FILE, {})
    if not isinstance(raw, dict):
        raw = {}
    cfg = dict(DEFAULT_CONFIG)
    cidrs = raw.get('allowedCidrs')
    if isinstance(cidrs, list):
        cleaned = []
        for item in cidrs:
            if not isinstance(item, str) or not item.strip():
                continue
            try:
                net = ipaddress.ip_network(item.strip(), strict=False)
            except ValueError:
                continue
            if str(net) not in cleaned:
                cleaned.append(str(net))
        if cleaned:
            cfg['allowedCidrs'] = cleaned
    if isinstance(raw.get('allowDomain'), bool):
        cfg['allowDomain'] = raw['allowDomain']
    cfg['idleLockMinutes'] = _clamp_int(raw.get('idleLockMinutes'), 5, 60, 15)
    cfg['idleDisconnectMinutes'] = _clamp_int(raw.get('idleDisconnectMinutes'), 3, 120, 10)
    cfg['maxSessions'] = _clamp_int(raw.get('maxSessions'), 1, 16, 8)
    cfg['maxUnlockedDevices'] = _clamp_int(raw.get('maxUnlockedDevices'), 1, 16, 5)
    cfg['keepAliveSec'] = _clamp_int(raw.get('keepAliveSec'), 0, 120, 0)
    return cfg


def public_config() -> dict:
    return read_config()


def save_config(data: dict, owner: str) -> dict:
    if not isinstance(data, dict):
        raise ValueError('无效设置')
    with _CFG_LOCK:
        cfg = read_config()
        if 'allowedCidrs' in data:
            raw = data.get('allowedCidrs')
            if isinstance(raw, str):
                raw = raw.replace(',', '\n').splitlines()
            if not isinstance(raw, list):
                raise ValueError('允许的网段格式无效')
            cleaned = []
            for item in raw[:32]:
                text = str(item).strip()
                if not text:
                    continue
                try:
                    net = ipaddress.ip_network(text, strict=False)
                except ValueError:
                    raise ValueError('网段格式无效：%s' % text[:40])
                if net.prefixlen < 8:
                    raise ValueError('网段范围过大（前缀需不小于 /8）：%s' % text[:40])
                if str(net) not in cleaned:
                    cleaned.append(str(net))
            if not cleaned:
                raise ValueError('至少保留一个允许的网段')
            cfg['allowedCidrs'] = cleaned
        if 'allowDomain' in data:
            cfg['allowDomain'] = bool(data.get('allowDomain'))
        if 'idleLockMinutes' in data:
            cfg['idleLockMinutes'] = _clamp_int(data.get('idleLockMinutes'), 5, 60, cfg['idleLockMinutes'])
        if 'idleDisconnectMinutes' in data:
            cfg['idleDisconnectMinutes'] = _clamp_int(
                data.get('idleDisconnectMinutes'), 3, 120, cfg['idleDisconnectMinutes'])
        if 'maxSessions' in data:
            cfg['maxSessions'] = _clamp_int(data.get('maxSessions'), 1, 16, cfg['maxSessions'])
        if 'maxUnlockedDevices' in data:
            cfg['maxUnlockedDevices'] = _clamp_int(
                data.get('maxUnlockedDevices'), 1, 16, cfg['maxUnlockedDevices'])
        if 'keepAliveSec' in data:
            cfg['keepAliveSec'] = _clamp_int(data.get('keepAliveSec'), 0, 120, cfg['keepAliveSec'])
        _atomic_json(CONFIG_FILE, cfg)
    audit(owner, 'settings_save')
    return {'ok': True, 'config': cfg}


def check_host(host: str, cfg: dict | None = None) -> str:
    """校验目标主机：IP 需落在允许的网段内，域名默认放行（可在设置中关闭）。"""
    cfg = cfg or read_config()
    text = str(host or '').strip().lower()
    if not text or len(text) > 255:
        raise ValueError('请输入主机地址（IP 或域名）')
    ip = None
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        ip = None
    if ip is not None:
        for cidr in cfg.get('allowedCidrs', []):
            try:
                net = ipaddress.ip_network(cidr, strict=False)
            except ValueError:
                continue
            try:
                if ip in net:
                    return text
            except TypeError:
                continue
        raise ValueError('目标地址不在允许的网段中，可在「设置」中将其加入允许网段')
    if not HOSTNAME_RE.match(text):
        raise ValueError('主机地址格式无效')
    if not cfg.get('allowDomain', True):
        raise ValueError('当前设置已关闭域名连接，可在「设置」中开启')
    return text


# ---------------------------------------------------------------------------
# 凭据加密（AES-GCM）
# ---------------------------------------------------------------------------

def _aesgcm_cls():
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        return AESGCM
    except Exception:
        return None


def _secret_bytes() -> bytes:
    with _SECRET_LOCK:
        STATE.mkdir(parents=True, exist_ok=True)
        try:
            if SECRET_FILE.is_file():
                raw = SECRET_FILE.read_bytes()
                if len(raw) == 32:
                    return raw
        except OSError:
            pass
        raw = secrets.token_bytes(32)
        try:
            fd = os.open(str(SECRET_FILE), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.write(fd, raw)
            finally:
                os.close(fd)
        except OSError:
            pass
        return raw


def encrypt_text(plain: str) -> str:
    if not plain:
        return ''
    cls = _aesgcm_cls()
    if cls is None:
        raise ValueError('当前设备缺少加密组件，无法保存登录密码')
    nonce = secrets.token_bytes(12)
    sealed = cls(_secret_bytes()).encrypt(nonce, plain.encode('utf-8'), b'sshterm-v1')
    return 'v1:' + base64.b64encode(nonce + sealed).decode('ascii')


def decrypt_text(token: str) -> str:
    if not token or not token.startswith('v1:'):
        return ''
    cls = _aesgcm_cls()
    if cls is None:
        return ''
    try:
        blob = base64.b64decode(token[3:])
        plain = cls(_secret_bytes()).decrypt(blob[:12], blob[12:], b'sshterm-v1')
        return plain.decode('utf-8')
    except Exception:
        return ''


# ---------------------------------------------------------------------------
# 解锁（复用插件市场局域网管理密码）
# ---------------------------------------------------------------------------

def _load_lockout() -> dict:
    raw = _read_json(LOCKOUT_FILE, {})
    if not isinstance(raw, dict):
        raw = {}
    try:
        fails = int(raw.get('fails') or 0)
    except (TypeError, ValueError):
        fails = 0
    try:
        until = float(raw.get('until') or 0)
    except (TypeError, ValueError):
        until = 0.0
    return {'fails': fails, 'until': until}


def _save_lockout(value: dict) -> None:
    try:
        _atomic_json(LOCKOUT_FILE, value)
    except OSError:
        pass


def hub_auth_available() -> bool:
    try:
        data = json.loads(HUB_AUTH_FILE.read_text(encoding='utf-8'))
        return bool(isinstance(data, dict) and data.get('passwordHashHex') and data.get('passwordSaltHex'))
    except (OSError, ValueError):
        return False


def _cleanup_tokens(now: float) -> list[str]:
    cfg = read_config()
    ttl = max(1, int(cfg.get('idleLockMinutes') or 15)) * 60
    expired = [tok for tok, info in _UNLOCK.items() if now - info['last'] > ttl]
    for tok in expired:
        _UNLOCK.pop(tok, None)
    return expired


def check_token(token: str, touch: bool = True) -> bool:
    if not token:
        return False
    now = time.time()
    with _UNLOCK_LOCK:
        _cleanup_tokens(now)
        info = _UNLOCK.get(token)
        if not info:
            return False
        if touch:
            info['last'] = now
        return True


def auth_status(token: str = '') -> dict:
    cfg = read_config()
    unlocked = check_token(token, touch=True)
    with _UNLOCK_LOCK:
        devices = len(_UNLOCK)
    return {'ok': True, 'unlocked': unlocked, 'idleMinutes': cfg['idleLockMinutes'],
            'unlockedDevices': devices, 'hubAuthAvailable': hub_auth_available()}


def auth_unlock(password: str, owner: str) -> dict:
    password = str(password or '')
    if not password:
        raise ValueError('请输入插件市场的局域网管理密码')
    now = time.time()
    lock = _load_lockout()
    if lock['until'] > now:
        raise ValueError('尝试次数过多，请 %d 秒后再试' % int(lock['until'] - now + 0.99))
    try:
        data = json.loads(HUB_AUTH_FILE.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        data = None
    hash_hex = str((data or {}).get('passwordHashHex') or '')
    salt_hex = str((data or {}).get('passwordSaltHex') or '')
    if not hash_hex or not salt_hex:
        raise ValueError('尚未设置插件市场的局域网管理密码，请先在插件市场完成设置')
    try:
        salt = bytes.fromhex(salt_hex)
    except ValueError:
        raise ValueError('局域网管理密码记录格式异常')
    derived = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, PBKDF2_ITERATIONS).hex()
    if not hmac.compare_digest(derived, hash_hex):
        fails = lock['fails'] + 1
        until = 0.0
        if fails >= UNLOCK_FAIL_LIMIT:
            fails = 0
            until = now + UNLOCK_LOCK_SECONDS
        _save_lockout({'fails': fails, 'until': until})
        audit(owner, 'unlock_failed')
        log('解锁失败：局域网管理密码不正确')
        if until:
            raise ValueError('管理密码不正确，已连续失败 %d 次，请 %d 秒后再试' % (
                UNLOCK_FAIL_LIMIT, UNLOCK_LOCK_SECONDS))
        raise ValueError('管理密码不正确')
    _save_lockout({'fails': 0, 'until': 0})
    cfg = read_config()
    token = secrets.token_urlsafe(32)
    limit = max(1, int(cfg.get('maxUnlockedDevices') or 5))
    with _UNLOCK_LOCK:
        _cleanup_tokens(now)
        if len(_UNLOCK) >= limit:
            raise ValueError('同时解锁的设备数已达上限（%d 台），请先在其它设备锁定后再试，或到「设置」调高上限' % limit)
        _UNLOCK[token] = {'created': now, 'last': now}
        devices = len(_UNLOCK)
    audit(owner, 'unlock_ok', {'devices': devices})
    log('已通过局域网管理密码解锁 SSH 客户端（当前解锁设备 %d 台）' % devices)
    return {'ok': True, 'token': token, 'idleMinutes': cfg['idleLockMinutes'],
            'unlockedDevices': devices}


def auth_lock(owner: str, token: str = '') -> dict:
    """仅锁定当前设备（撤销当前令牌并断开该设备的会话），不影响其它已解锁设备。"""
    if token:
        with _UNLOCK_LOCK:
            removed = _UNLOCK.pop(token, None) is not None
        if removed:
            disconnect_token(token)
        audit(owner, 'lock')
        log('已锁定当前设备并断开该设备的会话')
        return {'ok': True}
    with _UNLOCK_LOCK:
        _UNLOCK.clear()
    disconnect_all()
    audit(owner, 'lock_all')
    log('已锁定 SSH 客户端并断开全部会话')
    return {'ok': True}


def lock_now() -> None:
    """无审计的强制锁定（供清理任务使用）。"""
    with _UNLOCK_LOCK:
        _UNLOCK.clear()
    disconnect_all()


# ---------------------------------------------------------------------------
# 预设命令按钮（SecureCRT 风格）：名称 + 一组命令文本，转义由前端展开
# ---------------------------------------------------------------------------

PRESET_MAX = 40
PRESET_NAME_MAX = 32
PRESET_COMMAND_MAX = 4000


def _normalize_presets(raw: list) -> list[dict]:
    out: list[dict] = []
    if not isinstance(raw, list):
        return out
    seen_ids: set[str] = set()
    for item in raw[:PRESET_MAX]:
        if not isinstance(item, dict):
            continue
        name = str(item.get('name') or '').strip()[:PRESET_NAME_MAX]
        command = str(item.get('command') or '')[:PRESET_COMMAND_MAX]
        if not name:
            continue
        pid = str(item.get('id') or '').strip()
        if not re.fullmatch(r'p-[a-f0-9]{8,16}', pid) or pid in seen_ids:
            pid = 'p-' + secrets.token_hex(5)
        seen_ids.add(pid)
        out.append({'id': pid, 'name': name, 'command': command})
    return out


def list_presets() -> dict:
    data = _read_json(PRESETS_FILE, {})
    raw = data.get('presets') if isinstance(data, dict) else []
    return {'ok': True, 'presets': _normalize_presets(raw if isinstance(raw, list) else [])}


def save_presets(data: dict, owner: str) -> dict:
    raw = data.get('presets')
    if not isinstance(raw, list):
        raise ValueError('预设命令列表格式无效')
    presets = _normalize_presets(raw)
    with _STORE_LOCK:
        _atomic_json(PRESETS_FILE, {'presets': presets})
    audit(owner, 'presets_save', {'count': len(presets)})
    return {'ok': True, 'presets': presets}


# ---------------------------------------------------------------------------
# 会话配置
# ---------------------------------------------------------------------------

def _default_local() -> dict:
    now = int(time.time())
    return {
        'id': 'local', 'name': '本机 SSH', 'host': '127.0.0.1', 'port': 22, 'user': 'root',
        'auth': 'none', 'keyId': '', 'passwordEnc': '', 'initialCommand': '',
        'group': '本机', 'note': '', 'builtin': True, 'createdAt': now, 'updatedAt': now,
    }


def _normalize_session(raw: dict, index: int) -> dict | None:
    if not isinstance(raw, dict):
        return None
    sid = str(raw.get('id') or '').strip()
    if not sid or not re.fullmatch(r'[A-Za-z0-9_-]{1,40}', sid):
        return None
    auth = str(raw.get('auth') or 'password')
    if auth not in ('none', 'password', 'key'):
        auth = 'password'
    try:
        port = int(raw.get('port') or 22)
    except (TypeError, ValueError):
        port = 22
    return {
        'id': sid,
        'name': str(raw.get('name') or ('会话 %d' % index))[:48],
        'host': str(raw.get('host') or '')[:255],
        'port': max(1, min(65535, port)),
        'user': str(raw.get('user') or 'root')[:64],
        'auth': auth,
        'keyId': str(raw.get('keyId') or '')[:40],
        'passwordEnc': str(raw.get('passwordEnc') or '')[:4000],
        'initialCommand': str(raw.get('initialCommand') or '')[:500],
        'group': str(raw.get('group') or '')[:24],
        'note': str(raw.get('note') or '')[:200],
        'builtin': bool(raw.get('builtin')),
        'createdAt': int(raw.get('createdAt') or 0),
        'updatedAt': int(raw.get('updatedAt') or 0),
    }


def _load_sessions() -> list[dict]:
    with _STORE_LOCK:
        raw = _read_json(SESSIONS_FILE, None)
        sessions = []
        if isinstance(raw, dict) and isinstance(raw.get('sessions'), list):
            for idx, item in enumerate(raw['sessions']):
                norm = _normalize_session(item, idx + 1)
                if norm and norm['id'] != 'local':
                    sessions.append(norm)
        if not any(s['id'] == 'local' for s in sessions):
            sessions.insert(0, _default_local())
            _save_sessions(sessions)
        return sessions


def _save_sessions(sessions: list[dict]) -> None:
    with _STORE_LOCK:
        _atomic_json(SESSIONS_FILE, {'version': 1, 'sessions': sessions})


def _find_session(sid: str) -> dict | None:
    for item in _load_sessions():
        if item['id'] == sid:
            return item
    return None


def _public_session(rec: dict) -> dict:
    return {
        'id': rec['id'], 'name': rec['name'], 'host': rec['host'], 'port': rec['port'],
        'user': rec['user'], 'auth': rec['auth'], 'keyId': rec.get('keyId', ''),
        'initialCommand': rec.get('initialCommand', ''), 'group': rec.get('group', ''),
        'note': rec.get('note', ''), 'builtin': bool(rec.get('builtin')),
        'passwordSet': bool(rec.get('passwordEnc')),
        'createdAt': rec.get('createdAt', 0), 'updatedAt': rec.get('updatedAt', 0),
    }


def list_sessions() -> dict:
    sessions = _load_sessions()
    sessions.sort(key=lambda s: (0 if s.get('builtin') else 1, s.get('group') or '', s.get('name') or ''))
    return {'ok': True, 'sessions': [_public_session(s) for s in sessions]}


def save_session(data: dict, owner: str) -> dict:
    if not isinstance(data, dict):
        raise ValueError('无效会话数据')
    cfg = read_config()
    sessions = _load_sessions()
    sid = str(data.get('id') or '').strip()
    existing = None
    if sid:
        existing = next((s for s in sessions if s['id'] == sid), None)
        if existing is None:
            raise ValueError('会话不存在或已被删除')
    name = str(data.get('name') or '').strip()
    if not name or len(name) > 48:
        raise ValueError('请输入 1-48 个字符的会话名称')
    host = check_host(str(data.get('host') or ''), cfg)
    try:
        port = int(data.get('port') or 22)
    except (TypeError, ValueError):
        raise ValueError('端口无效')
    if not 1 <= port <= 65535:
        raise ValueError('端口范围应为 1-65535')
    user = str(data.get('user') or '').strip()
    if not USERNAME_RE.fullmatch(user):
        raise ValueError('用户名格式无效（仅支持字母、数字、点、下划线、连字符）')
    auth = str(data.get('auth') or 'password').strip()
    if auth not in ('none', 'password', 'key'):
        raise ValueError('认证方式无效')
    key_id = str(data.get('keyId') or '').strip()
    if auth == 'key':
        if not _find_key(key_id):
            raise ValueError('请选择用于登录的私钥')
    else:
        key_id = ''
    enc = existing.get('passwordEnc', '') if existing else ''
    if auth != 'password':
        enc = ''
    else:
        if data.get('clearPassword'):
            enc = ''
        new_password = data.get('password')
        if isinstance(new_password, str) and new_password != '':
            enc = encrypt_text(new_password)
        if not enc:
            raise ValueError('请填写登录密码')
    initial = str(data.get('initialCommand') or '').strip()
    if len(initial) > 500:
        raise ValueError('初始命令不能超过 500 个字符')
    group = str(data.get('group') or '').strip()[:24]
    note = str(data.get('note') or '').strip()[:200]
    now = int(time.time())
    builtin = bool(existing.get('builtin')) if existing else (sid == 'local')
    rec = {
        'id': existing['id'] if existing else ('local' if sid == 'local' else 's-' + secrets.token_hex(4)),
        'name': name, 'host': host, 'port': port, 'user': user, 'auth': auth, 'keyId': key_id,
        'passwordEnc': enc, 'initialCommand': initial, 'group': group, 'note': note,
        'builtin': builtin,
        'createdAt': (existing.get('createdAt') if existing else now) or now,
        'updatedAt': now,
    }
    if existing is not None:
        sessions = [rec if s['id'] == existing['id'] else s for s in sessions]
    else:
        sessions.append(rec)
    _save_sessions(sessions)
    audit(owner, 'session_save', {'name': name, 'host': host, 'port': port, 'user': user, 'auth': auth})
    log('保存会话「%s」（%s@%s:%d，认证：%s）' % (name, user, host, port,
        {'none': '无', 'password': '密码', 'key': '私钥'}.get(auth, auth)))
    return {'ok': True, 'session': _public_session(rec)}


def delete_session(sid: str, owner: str) -> dict:
    sid = str(sid or '').strip()
    sessions = _load_sessions()
    target = next((s for s in sessions if s['id'] == sid), None)
    if target is None:
        raise ValueError('会话不存在')
    if target.get('builtin') or sid == 'local':
        raise ValueError('内置的「本机 SSH」会话不可删除')
    with _CONN_LOCK:
        for conn in list(_CONNS.values()):
            if conn.session_id == sid:
                conn.close()
                _CONNS.pop(conn.sid, None)
    sessions = [s for s in sessions if s['id'] != sid]
    _save_sessions(sessions)
    audit(owner, 'session_delete', {'name': target['name']})
    log('删除会话「%s」' % target['name'])
    return {'ok': True}


# ---------------------------------------------------------------------------
# 密钥库
# ---------------------------------------------------------------------------

def _load_key_store() -> dict:
    raw = _read_json(KEYS_FILE, None)
    if not isinstance(raw, dict) or not isinstance(raw.get('keys'), list):
        return {'keys': []}
    keys = []
    for item in raw['keys']:
        if not isinstance(item, dict):
            continue
        kid = str(item.get('id') or '').strip()
        if not re.fullmatch(r'k-[a-f0-9]{4,16}', kid):
            continue
        keys.append({
            'id': kid, 'name': str(item.get('name') or '私钥')[:48],
            'algo': str(item.get('algo') or '')[:40],
            'fingerprint': str(item.get('fingerprint') or '')[:120],
            'publicKey': str(item.get('publicKey') or '')[:2000],
            'createdAt': int(item.get('createdAt') or 0),
        })
    return {'keys': keys}


def _save_key_store(store: dict) -> None:
    KEYS_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(KEYS_DIR, 0o700)
    except OSError:
        pass
    _atomic_json(KEYS_FILE, store)


def _find_key(key_id: str) -> dict | None:
    if not key_id:
        return None
    for item in _load_key_store()['keys']:
        if item['id'] == key_id:
            return item
    return None


def _key_path(key_id: str) -> Path:
    return KEYS_DIR / (key_id + '.key')


def _inspect_key(path: Path) -> dict:
    """调用 dropbearkey 读取公钥与指纹。"""
    try:
        proc = subprocess.run([DBKEY, '-y', '-f', str(path)], capture_output=True,
                              text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        raise ValueError('无法读取私钥，请确认内容完整')
    out = (proc.stdout or '') + '\n' + (proc.stderr or '')
    m = re.search(r'(ssh-(?:ed25519|rsa)|ecdsa-sha2-nistp(?:256|384|521))\s+([A-Za-z0-9+/=]+)',
                  out)
    if proc.returncode != 0 or not m:
        raise ValueError('私钥无法解析，请确认为有效的 OpenSSH 或 Dropbear 私钥')
    public = (m.group(1) + ' ' + m.group(2)).strip()
    fm = re.search(r'Fingerprint:\s*(\S+)', out)
    return {'algo': m.group(1), 'publicKey': public,
            'fingerprint': fm.group(1) if fm else ''}


def _convert_openssh(tmp: Path, dst: Path) -> None:
    """把 OpenSSH/PEM 私钥转换为 Dropbear 格式（Dropbear 工具不支持带口令私钥）。"""
    if dst.exists():
        dst.unlink()
    try:
        proc = subprocess.run([DBCONVERT, 'openssh', 'dropbear', str(tmp), str(dst)],
                              capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        raise ValueError('私钥格式转换失败')
    if proc.returncode == 0 and dst.is_file() and dst.stat().st_size > 0:
        return
    err = ((proc.stderr or '') + (proc.stdout or '')).lower()
    if 'decoding' in err or 'passphrase' in err or 'password' in err:
        raise ValueError('该私钥带有口令或格式不受支持：当前系统转换工具不支持带口令私钥，'
                         '请先移除口令后再导入')
    raise ValueError('无法识别该私钥格式：仅支持 OpenSSH（BEGIN OPENSSH PRIVATE KEY）'
                     '与传统 PEM RSA（BEGIN RSA PRIVATE KEY），PKCS#8 等其他格式请先转换')


def list_keys() -> dict:
    store = _load_key_store()
    store_keys = []
    for item in store['keys']:
        if _key_path(item['id']).is_file():
            store_keys.append(item)
    return {'ok': True, 'keys': store_keys}


def import_key(data: dict, owner: str) -> dict:
    name = str(data.get('name') or '').strip()[:48]
    if not name:
        raise ValueError('请输入密钥名称')
    content = str(data.get('content') or '')
    if not content.strip():
        raise ValueError('请粘贴私钥内容或选择私钥文件')
    if len(content) > 20000:
        raise ValueError('私钥内容过大')
    passphrase = str(data.get('passphrase') or '')
    encoding = str(data.get('encoding') or 'text')
    KEYS_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(KEYS_DIR, 0o700)
    except OSError:
        pass
    key_id = 'k-' + secrets.token_hex(4)
    dst = _key_path(key_id)
    tmp = KEYS_DIR / ('.import-' + secrets.token_hex(4))
    try:
        if '-----BEGIN' in content:
            tmp.write_text(content.strip() + '\n', encoding='utf-8')
            os.chmod(tmp, 0o600)
            _convert_openssh(tmp, dst)
        else:
            try:
                blob = base64.b64decode(content.strip(), validate=True) if encoding == 'base64' \
                    else content.encode('latin-1')
            except Exception:
                raise ValueError('私钥内容格式无效')
            if not blob:
                raise ValueError('私钥内容为空')
            dst.write_bytes(blob)
            os.chmod(dst, 0o600)
            _inspect_key(dst)
        os.chmod(dst, 0o600)
        info = _inspect_key(dst)
        store = _load_key_store()
        entry = {'id': key_id, 'name': name, 'algo': info['algo'],
                 'fingerprint': info['fingerprint'], 'publicKey': info['publicKey'],
                 'createdAt': int(time.time())}
        store['keys'].append(entry)
        _save_key_store(store)
        audit(owner, 'key_import', {'name': name, 'algo': info['algo']})
        log('导入私钥「%s」（%s）' % (name, info['algo']))
        return {'ok': True, 'key': entry}
    except Exception:
        try:
            if dst.exists():
                dst.unlink()
        except OSError:
            pass
        raise
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def generate_key(data: dict, owner: str) -> dict:
    name = str(data.get('name') or '').strip()[:48] or '新密钥'
    KEYS_DIR.mkdir(parents=True, exist_ok=True)
    key_id = 'k-' + secrets.token_hex(4)
    dst = _key_path(key_id)
    try:
        proc = subprocess.run([DBKEY, '-t', 'ed25519', '-f', str(dst)], capture_output=True,
                              text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        raise ValueError('生成密钥失败')
    if proc.returncode != 0 or not dst.is_file():
        raise ValueError('生成密钥失败：' + ((proc.stderr or proc.stdout or '').strip()[:100]))
    os.chmod(dst, 0o600)
    info = _inspect_key(dst)
    store = _load_key_store()
    entry = {'id': key_id, 'name': name, 'algo': info['algo'],
             'fingerprint': info['fingerprint'], 'publicKey': info['publicKey'],
             'createdAt': int(time.time())}
    store['keys'].append(entry)
    _save_key_store(store)
    audit(owner, 'key_generate', {'name': name, 'algo': info['algo']})
    log('生成新密钥「%s」（%s）' % (name, info['algo']))
    return {'ok': True, 'key': entry}


def delete_key(key_id: str, owner: str) -> dict:
    key_id = str(key_id or '').strip()
    store = _load_key_store()
    target = next((k for k in store['keys'] if k['id'] == key_id), None)
    if not target:
        raise ValueError('密钥不存在')
    for session in _load_sessions():
        if session.get('auth') == 'key' and session.get('keyId') == key_id:
            raise ValueError('密钥正被会话「%s」使用，请先修改该会话' % session['name'])
    store['keys'] = [k for k in store['keys'] if k['id'] != key_id]
    _save_key_store(store)
    try:
        path = _key_path(key_id)
        if path.exists():
            path.unlink()
    except OSError:
        pass
    audit(owner, 'key_delete', {'name': target['name']})
    log('删除密钥「%s」' % target['name'])
    return {'ok': True}


# ---------------------------------------------------------------------------
# SSH 连接管理（PTY + 长轮询）
# ---------------------------------------------------------------------------

class Conn:
    def __init__(self, owner: str, session: dict, password: str, key_path: str, keepalive: int,
                 token: str = ''):
        self.sid = 'c-' + secrets.token_hex(6)
        self.owner = owner
        self.token = token
        self.session_id = session['id']
        self.session_name = session['name']
        self.host = session['host']
        self.port = int(session['port'])
        self.user = session['user']
        self.password = password
        self.key_path = key_path
        self.keepalive = keepalive
        self.initial_command = session.get('initialCommand') or ''
        self.buf = bytearray()
        self.total = 0
        self.closed = False
        self.exit_code = None
        self.cond = threading.Condition()
        self.last_active = time.time()
        self.created = time.time()
        self.pid = None
        self.master = None
        self._pass_sent = False
        self._prompt_tail = b''
        self._thread = None
        self.error = ''

    # -- 启动 ------------------------------------------------------------
    def start(self) -> None:
        args = [SSH_BIN, '-y', '-t', '-p', str(self.port), '-l', self.user]
        if self.key_path:
            args += ['-i', self.key_path]
        if self.keepalive:
            args += ['-K', str(self.keepalive)]
        args.append(self.host)
        env = {
            'HOME': str(SSH_HOME), 'TERM': 'xterm-256color',
            'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8',
        }
        SSH_HOME.mkdir(parents=True, exist_ok=True)
        (SSH_HOME / '.ssh').mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(SSH_HOME, 0o700)
            os.chmod(SSH_HOME / '.ssh', 0o700)
        except OSError:
            pass
        pid, master = pty.fork()
        if pid == 0:
            try:
                os.execve(SSH_BIN, args, env)
            except Exception:
                os._exit(127)
        self.pid = pid
        self.master = master
        try:
            fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack('HHHH', 32, 120, 0, 0))
        except OSError:
            pass
        self._thread = threading.Thread(target=self._reader, name='ssh-' + self.sid, daemon=True)
        self._thread.start()
        if self.initial_command:
            threading.Thread(target=self._send_initial, daemon=True).start()

    def _send_initial(self) -> None:
        time.sleep(1.2)
        if self.closed:
            return
        try:
            self.write((self.initial_command + '\r').encode('utf-8'))
        except Exception:
            pass

    # -- 读线程 ----------------------------------------------------------
    def _maybe_answer_prompt(self, data: bytes) -> None:
        if self._pass_sent or not self.password:
            return
        if self.total > 8192:
            return
        self._prompt_tail = (self._prompt_tail + data)[-512:]
        low = self._prompt_tail.lower()
        if b'password:' in low or '密码：'.encode('utf-8') in self._prompt_tail:
            self._pass_sent = True
            self._prompt_tail = b''
            try:
                os.write(self.master, (self.password + '\n').encode('utf-8'))
            except OSError:
                pass

    def _reader(self) -> None:
        while True:
            try:
                data = os.read(self.master, 4096)
            except OSError:
                break
            if not data:
                break
            try:
                self._maybe_answer_prompt(data)
            except Exception:
                pass
            with self.cond:
                self.buf += data
                if len(self.buf) > MAX_BUF:
                    del self.buf[:len(self.buf) - MAX_BUF]
                self.total += len(data)
                self.cond.notify_all()
        code = None
        try:
            _, status = os.waitpid(self.pid, 0)
            if os.WIFEXITED(status):
                code = os.WEXITSTATUS(status)
            elif os.WIFSIGNALED(status):
                code = -os.WTERMSIG(status)
        except OSError:
            pass
        with self.cond:
            self.closed = True
            self.exit_code = code
            self.cond.notify_all()
        try:
            if self.master is not None:
                os.close(self.master)
        except OSError:
            pass
        self.master = None

    # -- 交互 ------------------------------------------------------------
    def wait_output(self, seq: int, timeout: float):
        deadline = time.time() + timeout
        with self.cond:
            while True:
                if self.total > seq or self.closed:
                    break
                remain = deadline - time.time()
                if remain <= 0:
                    break
                self.cond.wait(min(remain, 0.5))
            base = self.total - len(self.buf)
            start = max(seq, base)
            chunk = bytes(self.buf[start - base:]) if start < self.total else b''
            return chunk, self.total, self.closed, self.exit_code

    def write(self, data: bytes) -> None:
        if self.closed or self.master is None:
            raise ValueError('会话已断开')
        self.last_active = time.time()
        try:
            os.write(self.master, data)
        except OSError:
            raise ValueError('写入终端失败，会话可能已断开')

    def resize(self, cols: int, rows: int) -> None:
        if self.closed or self.master is None:
            return
        try:
            fcntl.ioctl(self.master, termios.TIOCSWINSZ,
                        struct.pack('HHHH', rows, cols, 0, 0))
        except OSError:
            pass

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            if self.pid:
                os.killpg(self.pid, signal.SIGTERM)
        except OSError:
            try:
                if self.pid:
                    os.kill(self.pid, signal.SIGTERM)
            except OSError:
                pass
        with self.cond:
            self.cond.notify_all()

    def kill(self) -> None:
        self.close()
        time.sleep(0.3)
        try:
            if self.pid:
                os.killpg(self.pid, signal.SIGKILL)
        except OSError:
            pass


_CONNS: dict[str, Conn] = {}


def _get_conn(sid: str) -> Conn | None:
    with _CONN_LOCK:
        return _CONNS.get(sid)


def _active_conns() -> list[Conn]:
    with _CONN_LOCK:
        return [c for c in _CONNS.values() if not c.closed]


def connect(data: dict, owner: str) -> dict:
    session_id = str(data.get('sessionId') or '').strip()
    if not session_id:
        raise ValueError('缺少会话标识')
    cfg = read_config()
    session = _find_session(session_id)
    if session is None:
        raise ValueError('会话不存在')
    check_host(session['host'], cfg)
    with _CONN_LOCK:
        active = [c for c in _CONNS.values() if not c.closed and c.owner == owner]
        if len(active) >= cfg['maxSessions']:
            raise ValueError('同时连接的会话已达上限（%d 个），请先断开会话' % cfg['maxSessions'])
    password = ''
    key_path = ''
    auth = session.get('auth') or 'none'
    if auth == 'password':
        password = decrypt_text(session.get('passwordEnc') or '')
        if not password:
            raise ValueError('该会话的登录密码无法读取，请编辑会话重新填写密码')
    elif auth == 'key':
        key = _find_key(session.get('keyId') or '')
        if not key:
            raise ValueError('会话引用的私钥不存在，请重新选择私钥')
        path = _key_path(key['id'])
        if not path.is_file():
            raise ValueError('私钥文件已丢失，请重新导入')
        key_path = str(path)
    conn = Conn(owner, session, password, key_path, int(cfg.get('keepAliveSec') or 0),
                str(data.get('token') or ''))
    conn.start()
    with _CONN_LOCK:
        _CONNS[conn.sid] = conn
    audit(owner, 'connect', {'name': session['name'], 'host': session['host'],
                             'port': session['port'], 'user': session['user']})
    log('打开 SSH 会话「%s」→ %s@%s:%d' % (session['name'], session['user'],
                                        session['host'], session['port']))
    return {'ok': True, 'sid': conn.sid, 'name': session['name'],
            'host': session['host'], 'port': session['port'], 'user': session['user']}


def _owned_conn(sid: str, owner: str) -> Conn:
    conn = _get_conn(str(sid or '').strip())
    if conn is None or conn.owner != owner:
        raise ValueError('会话不存在或已断开')
    return conn


def poll(data: dict, owner: str) -> dict:
    conn = _owned_conn(str(data.get('sid') or ''), owner)
    try:
        seq = int(data.get('seq') or 0)
    except (TypeError, ValueError):
        seq = 0
    try:
        timeout = float(data.get('timeout') if data.get('timeout') is not None else 10)
    except (TypeError, ValueError):
        timeout = 10.0
    timeout = max(0.0, min(POLL_MAX, timeout))
    chunk, total, closed, code = conn.wait_output(seq, timeout)
    return {'ok': True, 'data': base64.b64encode(chunk).decode('ascii'),
            'seq': total, 'closed': closed, 'exit': code,
            'base': total - len(conn.buf)}


def send_input(data: dict, owner: str) -> dict:
    conn = _owned_conn(str(data.get('sid') or ''), owner)
    raw = str(data.get('data') or '')
    try:
        blob = base64.b64decode(raw, validate=True) if data.get('encoding') == 'base64' \
            else raw.encode('utf-8')
    except Exception:
        raise ValueError('输入数据格式无效')
    if len(blob) > 65536:
        raise ValueError('输入内容过长')
    conn.write(blob)
    return {'ok': True}


def resize(data: dict, owner: str) -> dict:
    conn = _owned_conn(str(data.get('sid') or ''), owner)
    try:
        cols = int(data.get('cols') or 0)
        rows = int(data.get('rows') or 0)
    except (TypeError, ValueError):
        raise ValueError('窗口尺寸无效')
    cols = max(RESIZE_MIN_COLS, min(RESIZE_MAX_COLS, cols))
    rows = max(RESIZE_MIN_ROWS, min(RESIZE_MAX_ROWS, rows))
    conn.resize(cols, rows)
    return {'ok': True, 'cols': cols, 'rows': rows}


def disconnect(data: dict, owner: str) -> dict:
    sid = str(data.get('sid') or '').strip()
    with _CONN_LOCK:
        conn = _CONNS.pop(sid, None)
    if conn is None or conn.owner != owner:
        return {'ok': True}
    conn.close()
    audit(owner, 'disconnect', {'name': conn.session_name, 'host': conn.host})
    log('断开 SSH 会话「%s」' % conn.session_name)
    return {'ok': True}


def disconnect_token(token: str) -> None:
    """断开指定解锁令牌建立的会话，不影响其它已解锁设备。"""
    if not token:
        return
    with _CONN_LOCK:
        items = [(sid, conn) for sid, conn in _CONNS.items() if conn.token == token]
        for sid, _ in items:
            _CONNS.pop(sid, None)
    for _, conn in items:
        try:
            conn.close()
        except Exception:
            pass


def disconnect_all() -> None:
    with _CONN_LOCK:
        items = list(_CONNS.items())
        _CONNS.clear()
    for _, conn in items:
        try:
            conn.close()
        except Exception:
            pass


def list_connections(owner: str) -> dict:
    out = []
    for conn in _active_conns():
        if conn.owner == owner:
            out.append({'sid': conn.sid, 'sessionId': conn.session_id, 'name': conn.session_name,
                        'host': conn.host, 'port': conn.port, 'user': conn.user})
    return {'ok': True, 'connections': out}


def cleanup(now: float | None = None) -> None:
    """清理过期令牌、空闲连接与已结束连接。"""
    now = now or time.time()
    cfg = read_config()
    idle_disconnect = max(1, int(cfg.get('idleDisconnectMinutes') or 10)) * 60
    with _UNLOCK_LOCK:
        expired_tokens = _cleanup_tokens(now)
        no_tokens = not _UNLOCK
    for tok in expired_tokens:
        disconnect_token(tok)
    if no_tokens:
        disconnect_all()
    with _CONN_LOCK:
        for sid, conn in list(_CONNS.items()):
            if conn.closed:
                if now - conn.last_active > 120:
                    _CONNS.pop(sid, None)
                continue
            if conn.master is not None:
                try:
                    ready, _, _ = select.select([conn.master], [], [], 0)
                    if ready:
                        # 有输出等待读取，视为活跃
                        conn.last_active = now
                        continue
                except (OSError, ValueError):
                    pass
            if now - conn.last_active > idle_disconnect:
                conn.close()
                _CONNS.pop(sid, None)
                log('会话「%s」长时间无交互已自动断开' % conn.session_name)
