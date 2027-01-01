"""HDMI 大屏投放插件 —— 投片、遥控、规格预检、静音、CEC 与初始页引擎（GPL-3.0-or-later）。

设计约束：
1. 仅通过系统 D-Bus 服务 com.minas.hdmisrv 控制官方 HDMI 播放器；
2. 投放前用 ffprobe 对照 /etc/codec-spec.json 做解码规格预检，超规格的文件直接提示原因；
3. 静音策略：开播前把 ALSA Master Volume 置零（硬件层零漏音），停止/播放结束自动恢复；
   可叠加播放器音量归零双保险；
4. 所有状态仅写入 /data/backup/plugins/hdmicast/state/；
   仅当用户主动启用「自定义初始页」时替换 /etc/xdg/weston/logo_banner.jpg（先备份原图，可一键恢复）；
5. 接口不返回系统敏感信息。
"""
from __future__ import annotations

import base64
import glob
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
from pathlib import Path

import dashboard

VERSION = '0.3.1'

BASE = Path('/data/backup/plugins/hdmicast')
STATE = BASE / 'state'
CONFIG_FILE = STATE / 'config.json'
AUDIT_FILE = STATE / 'audit.log'
ALSA_SAVE_FILE = STATE / 'alsa-restore.json'
LOCKOUT_FILE = STATE / 'auth-lockout.json'
BANNER_BACKUP = STATE / 'logo_banner.jpg.orig'
BANNER_DIR = STATE / 'banners'

BUS = 'com.minas.hdmisrv'
OBJ = '/com/minas/hdmisrv'
IFACE = 'com.minas.hdmisrv.interface'
CODEC_SPEC_FILE = Path('/etc/codec-spec.json')
BANNER_TARGET = Path('/etc/xdg/weston/logo_banner.jpg')
WESTON_INI = Path('/etc/xdg/weston/weston.ini')
HUB_AUTH_FILE = Path('/data/plugin/plugin-hub/security/lan-auth.json')
FFPROBE = '/usr/bin/ffprobe'
FFMPEG = '/usr/bin/ffmpeg'
BUSCTL = '/usr/bin/busctl'
AMIXER = '/usr/bin/amixer'
CEC_CTL = '/usr/bin/cec-ctl'
CEC_DEV = '/dev/cec0'
PBKDF2_ITERATIONS = 200000
UNLOCK_FAIL_LIMIT = 5
UNLOCK_LOCK_SECONDS = 60
TOKEN_TTL = 12 * 3600

VIDEO_EXTS = {'.mp4', '.mkv', '.mov', '.avi', '.ts', '.m2ts', '.flv', '.wmv', '.webm', '.m4v', '.mpg', '.mpeg', '.3gp'}
IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.bmp', '.webp', '.gif', '.heic'}

MAX_PLAYLIST = 20
MAX_BROWSE_ENTRIES = 2000
MAX_BANNER_BYTES = 6 * 1024 * 1024

DEFAULT_CONFIG = {
    'muteAlways': True,          # 开播前 ALSA 硬件层静音（测试期默认开）
    'zeroPlayerVolume': False,   # 播放器音量归零双保险（测试期可开）
    'restoreAlsaOnStop': True,   # 停止/播放结束后自动恢复系统音量
    'allowRoots': [],            # 允许浏览的根目录，空则自动发现数据池
    'maxPlaylist': 20,
    'gateEnabled': False,        # 进入插件需输局域网管理密码（默认关）
    'cecEnabled': True,          # CEC 预配置（检测到 CEC 设备才显示）
    'cecAutoWake': True,         # 播放开始时系统自动 One Touch Play
    'liveDashboard': False,      # 实时看板模式（常驻全屏底层窗口，每几秒刷新）
    'liveRefreshSec': 3,         # 实时看板刷新间隔（3~30 秒）
    'customBanner': False,       # 已启用自定义待机初始页
    'bannerFile': '',            # 当前自定义初始页文件名（state/banners/ 下）
}

_SPEC_LOCK = threading.Lock()
_SPEC_CACHE = {'data': None, 'ts': 0.0}
_DBUS_LOCK = threading.Lock()
_ALSA_NUMID_CACHE = {'numid': 0, 'ts': 0.0}
_UNLOCK_LOCK = threading.Lock()
_UNLOCK = {}
_BANNER_LOCK = threading.Lock()

_PLAY_STATUS_LABEL = {0: '空闲', 1: '播放中', 2: '已暂停', 3: '已停止'}

CODEC_LABEL = {
    'h264': 'H.264/AVC', 'hevc': 'HEVC/H.265', 'h265': 'HEVC/H.265', 'vp9': 'VP9',
    'av1': 'AV1', 'mpeg1video': 'MPEG1', 'mpeg2video': 'MPEG2', 'mpeg4': 'MPEG4',
    'flv1': 'FLV', 'h263': 'H.263', 'mjpeg': 'MJPEG', 'wmv3': 'WMV9', 'vc1': 'VC-1',
}


# ---------------------------------------------------------------------
# 日志与审计
# ---------------------------------------------------------------------
def log(message: str) -> None:
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        line = '[%s] %s\n' % (time.strftime('%Y-%m-%d %H:%M:%S'), message)
        with open(STATE / 'engine.log', 'a', encoding='utf-8') as fp:
            fp.write(line)
    except OSError:
        pass


def audit(owner: str, action: str, detail: str = '') -> None:
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        item = {'time': int(time.time()), 'owner': owner, 'action': action, 'detail': detail[:500]}
        with open(AUDIT_FILE, 'a', encoding='utf-8') as fp:
            fp.write(json.dumps(item, ensure_ascii=False) + '\n')
    except OSError:
        pass


def read_audit(limit: int = 200) -> list:
    limit = max(1, min(1000, limit))
    try:
        lines = AUDIT_FILE.read_text(encoding='utf-8').splitlines()
    except OSError:
        return []
    out = []
    for line in reversed(lines[-limit * 3:]):
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------
def read_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    try:
        raw = json.loads(CONFIG_FILE.read_text(encoding='utf-8'))
        if isinstance(raw, dict):
            for key in DEFAULT_CONFIG:
                if key in raw:
                    cfg[key] = raw[key]
    except (OSError, ValueError):
        pass
    cfg['maxPlaylist'] = max(1, min(50, int(cfg.get('maxPlaylist') or DEFAULT_CONFIG['maxPlaylist'])))
    return cfg


def save_config(data: dict, owner: str) -> dict:
    if not isinstance(data, dict):
        raise ValueError('配置格式无效')
    cfg = read_config()
    prev_interval = cfg.get('liveRefreshSec')
    if 'muteAlways' in data:
        cfg['muteAlways'] = bool(data['muteAlways'])
    if 'zeroPlayerVolume' in data:
        cfg['zeroPlayerVolume'] = bool(data['zeroPlayerVolume'])
    if 'restoreAlsaOnStop' in data:
        cfg['restoreAlsaOnStop'] = bool(data['restoreAlsaOnStop'])
    if 'allowRoots' in data and isinstance(data['allowRoots'], list):
        roots = []
        for item in data['allowRoots'][:20]:
            if not isinstance(item, str):
                continue
            path = Path(item)
            try:
                resolved = path.resolve()
            except OSError:
                continue
            if resolved.is_dir() and str(resolved) not in roots:
                roots.append(str(resolved))
        cfg['allowRoots'] = roots
    if 'maxPlaylist' in data:
        try:
            cfg['maxPlaylist'] = max(1, min(50, int(data['maxPlaylist'])))
        except (TypeError, ValueError):
            pass
    for flag in ('gateEnabled', 'cecEnabled', 'cecAutoWake', 'liveDashboard'):
        if flag in data:
            cfg[flag] = bool(data[flag])
    if 'liveRefreshSec' in data:
        try:
            cfg['liveRefreshSec'] = max(3, min(30, int(data['liveRefreshSec'])))
        except (TypeError, ValueError):
            pass
    STATE.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding='utf-8')
    audit(owner, 'save_settings', json.dumps(cfg, ensure_ascii=False))
    log('配置已更新')
    try:
        if cfg['liveDashboard']:
            # 刷新间隔改变时重启采集线程；仅时钟刷新不变，无需重启
            if live_running() and prev_interval != cfg['liveRefreshSec']:
                live_stop(owner)
            live_start(owner, cfg['liveRefreshSec'])
        else:
            live_stop(owner)
    except Exception as exc:
        log('实时看板状态同步失败: %s' % exc)
    return {'ok': True, 'config': public_config()}


def public_config() -> dict:
    cfg = read_config()
    roots = cfg['allowRoots'] or discover_roots()
    return {
        'version': VERSION,
        'muteAlways': cfg['muteAlways'],
        'zeroPlayerVolume': cfg['zeroPlayerVolume'],
        'restoreAlsaOnStop': cfg['restoreAlsaOnStop'],
        'allowRoots': roots,
        'maxPlaylist': cfg['maxPlaylist'],
        'gateEnabled': cfg['gateEnabled'],
        'cecEnabled': cfg['cecEnabled'],
        'cecAutoWake': cfg['cecAutoWake'],
        'liveDashboard': cfg['liveDashboard'],
        'liveRefreshSec': cfg['liveRefreshSec'],
        'customBanner': cfg['customBanner'],
    }


# ---------------------------------------------------------------------
# D-Bus 封装
# ---------------------------------------------------------------------
def _unescape_dbus(text: str) -> str:
    r"""还原 busctl 字符串输出中的 \NNN 八进制（UTF-8 字节）与常见转义。"""
    out = bytearray()
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == '\\' and i + 1 < n:
            m = re.match(r'\\([0-7]{1,3})', text[i:])
            if m:
                out.append(int(m.group(1), 8) & 0xFF)
                i += m.end()
                continue
            nxt = text[i + 1]
            mapping = {'n': 10, 't': 9, 'r': 13, '"': 34, "'": 39, '\\': 92, '/': 47}
            if nxt in mapping:
                out.append(mapping[nxt])
                i += 2
                continue
            out.append(92)
            i += 1
            continue
        out.extend(ch.encode('utf-8'))
        i += 1
    return out.decode('utf-8', 'replace')


_STR_RE = re.compile(r'"((?:[^"\\]|\\.)*)"')
_INT_RE = re.compile(r'-?\d+')
_FLOAT_RE = re.compile(r'-?\d+(?:\.\d+)?(?:e[+-]?\d+)?')


def _parse_dbus_output(signature: str, rest: str) -> list:
    values = []
    pos = 0
    for ch in signature:
        if ch in 'iu':
            m = _INT_RE.search(rest, pos)
            if not m:
                values.append(0)
                pos = len(rest)
            else:
                values.append(int(m.group(0)))
                pos = m.end()
        elif ch == 'd':
            m = _FLOAT_RE.search(rest, pos)
            if not m:
                values.append(0.0)
                pos = len(rest)
            else:
                values.append(float(m.group(0)))
                pos = m.end()
        elif ch == 'b':
            m = re.compile(r'(true|false)').search(rest, pos)
            if not m:
                values.append(False)
                pos = len(rest)
            else:
                values.append(m.group(1) == 'true')
                pos = m.end()
        elif ch in 'so':
            m = _STR_RE.search(rest, pos)
            if not m:
                values.append('')
                pos = len(rest)
            else:
                values.append(_unescape_dbus(m.group(1)))
                pos = m.end()
        else:
            break
    return values


def _dbus(method: str, *args: tuple) -> list:
    """调用 com.minas.hdmisrv 方法。args 为 (type_char, value) 二元组。返回值列表。"""
    cmd = [BUSCTL, '--system', 'call', BUS, OBJ, IFACE, method]
    for type_char, value in args:
        cmd += [type_char, str(value)]
    with _DBUS_LOCK:
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError) as exc:
            log('dbus %s failed: %s' % (method, exc))
            return []
        if res.returncode != 0:
            log('dbus %s rc=%s err=%s' % (method, res.returncode, (res.stderr or '').strip()[:200]))
            return []
    out = (res.stdout or '').strip()
    if not out:
        return []
    parts = out.split(' ', 1)
    signature = parts[0].strip()
    rest = parts[1] if len(parts) > 1 else ''
    signature = signature.replace('(', '').replace(')', '').replace(',', '')
    return _parse_dbus_output(signature, rest)


def dbus_available() -> bool:
    try:
        res = subprocess.run([BUSCTL, '--system', 'status', BUS], capture_output=True, text=True, timeout=6)
        return res.returncode == 0 or 'Running' in (res.stdout or '')
    except Exception:
        return False


# 具体接口封装 -----------------------------------------------------------------
def hdmi_status() -> dict:
    vals = _dbus('get_hdmi_status')
    connected = bool(vals[0]) if vals else False
    detail = str(vals[1]) if len(vals) > 1 else ''
    return {'connected': connected, 'detail': detail}


def play_status() -> int:
    vals = _dbus('get_play_status')
    if len(vals) >= 2:
        try:
            return int(vals[1])
        except (TypeError, ValueError):
            return 0
    return 0


def play_progress() -> float:
    vals = _dbus('get_progress')
    if len(vals) >= 2 and isinstance(vals[1], str):
        return _hms_to_sec(vals[1])
    return -1.0


def play_duration() -> float:
    vals = _dbus('get_duration')
    if len(vals) >= 2 and isinstance(vals[1], str):
        return _hms_to_sec(vals[1])
    return 0.0


def current_item() -> dict:
    vals = _dbus('get_current_item_info')
    if len(vals) >= 2 and isinstance(vals[1], str):
        try:
            data = json.loads(vals[1])
            if isinstance(data, dict):
                return data
        except ValueError:
            pass
    return {}


def player_volume() -> float:
    vals = _dbus('get_volume')
    if len(vals) >= 2 and isinstance(vals[1], (int, float)):
        try:
            return max(0.0, min(1.0, float(vals[1])))
        except (TypeError, ValueError):
            return -1.0
    return -1.0


def _hms_to_sec(text: str) -> float:
    m = re.match(r'^(?:(\d+):)?(\d+):(\d+(?:\.\d+)?)$', str(text).strip())
    if not m:
        try:
            return float(text)
        except (TypeError, ValueError):
            return -1.0
    hours = int(m.group(1) or 0)
    minutes = int(m.group(2) or 0)
    seconds = float(m.group(3) or 0)
    return hours * 3600 + minutes * 60 + seconds


# ---------------------------------------------------------------------
# ALSA 硬件层静音（零漏音）
# ---------------------------------------------------------------------
def _alsa_numid() -> int:
    now = time.time()
    if _ALSA_NUMID_CACHE['numid'] and now - _ALSA_NUMID_CACHE['ts'] < 300:
        return int(_ALSA_NUMID_CACHE['numid'])
    try:
        res = subprocess.run([AMIXER, '-c', '0', 'controls'], capture_output=True, text=True, timeout=6)
        m = re.search(r"numid=(\d+).*name='Master Volume'", res.stdout or '')
        if m:
            _ALSA_NUMID_CACHE['numid'] = int(m.group(1))
            _ALSA_NUMID_CACHE['ts'] = now
            return _ALSA_NUMID_CACHE['numid']
    except (OSError, subprocess.SubprocessError) as exc:
        log('alsa controls failed: %s' % exc)
    return 0


def alsa_get() -> int:
    numid = _alsa_numid()
    if not numid:
        return -1
    try:
        res = subprocess.run([AMIXER, '-c', '0', 'cget', 'numid=%d' % numid],
                             capture_output=True, text=True, timeout=6)
        m = re.search(r':\s*values=(\d+)', res.stdout or '')
        return int(m.group(1)) if m else -1
    except (OSError, subprocess.SubprocessError):
        return -1


def alsa_set(value: int) -> bool:
    numid = _alsa_numid()
    if not numid:
        return False
    try:
        res = subprocess.run([AMIXER, '-c', '0', 'cset', 'numid=%d' % numid, '%d,%d' % (value, value)],
                             capture_output=True, text=True, timeout=6)
        return res.returncode == 0
    except (OSError, subprocess.SubprocessError) as exc:
        log('alsa set failed: %s' % exc)
        return False


def alsa_saved_value() -> int:
    try:
        data = json.loads(ALSA_SAVE_FILE.read_text(encoding='utf-8'))
        return int(data.get('value', -1))
    except (OSError, ValueError):
        return -1


def alsa_mute_for_playback() -> None:
    if alsa_saved_value() >= 0:
        return
    original = alsa_get()
    if original < 0:
        log('无法读取 ALSA Master Volume，跳过硬件静音')
        return
    if original == 0:
        return
    STATE.mkdir(parents=True, exist_ok=True)
    ALSA_SAVE_FILE.write_text(json.dumps({'value': original}, ensure_ascii=False), encoding='utf-8')
    alsa_set(0)
    log('ALSA Master Volume %d -> 0（硬件静音）' % original)


def alsa_restore(force: bool = False) -> None:
    value = alsa_saved_value()
    if value < 0:
        return
    alsa_set(value)
    try:
        ALSA_SAVE_FILE.unlink()
    except OSError:
        pass
    log('ALSA Master Volume -> %d（已恢复）' % value)


def maybe_restore_after_stop() -> None:
    """播放结束/停止后自动恢复系统音量。"""
    cfg = read_config()
    if not cfg.get('restoreAlsaOnStop'):
        return
    if play_status() in (0, 3) and alsa_saved_value() >= 0:
        alsa_restore()


# ---------------------------------------------------------------------
# 规格预检
# ---------------------------------------------------------------------
def codec_spec() -> dict:
    now = time.time()
    with _SPEC_LOCK:
        if _SPEC_CACHE['data'] is not None and now - _SPEC_CACHE['ts'] < 300:
            return _SPEC_CACHE['data']
        try:
            data = json.loads(CODEC_SPEC_FILE.read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            log('读取 codec-spec 失败: %s' % exc)
            data = {}
        _SPEC_CACHE['data'] = data
        _SPEC_CACHE['ts'] = now
        return data


def probe_file(path: str) -> dict:
    try:
        res = subprocess.run(
            [FFPROBE, '-v', 'error', '-show_format', '-show_streams', '-of', 'json', path],
            capture_output=True, text=True, timeout=15)
        if res.returncode != 0:
            return {'ok': False, 'error': 'ffprobe 读取失败：%s' % (res.stderr or '').strip()[:160]}
        data = json.loads(res.stdout or '{}')
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return {'ok': False, 'error': 'ffprobe 执行失败：%s' % exc}
    streams = data.get('streams') or []
    video = next((s for s in streams if s.get('codec_type') == 'video'), None)
    if not video:
        return {'ok': False, 'error': '未找到视频流（hdmisrv 仅支持视频文件）'}
    fmt = data.get('format') or {}
    rate = str(video.get('avg_frame_rate') or '0/1')
    fps = 0.0
    try:
        num, _, den = rate.partition('/')
        fps = float(num) / float(den or 1) if float(den or 1) else 0.0
    except (TypeError, ValueError, ZeroDivisionError):
        fps = 0.0
    info = {
        'codec': str(video.get('codec_name') or ''),
        'width': int(video.get('width') or 0),
        'height': int(video.get('height') or 0),
        'fps': round(fps, 2),
        'bitrateMbps': round(float(fmt.get('bit_rate') or 0) / 1e6, 2),
        'durationSec': round(float(fmt.get('duration') or 0), 1),
        'audioTracks': sum(1 for s in streams if s.get('codec_type') == 'audio'),
        'subtitleTracks': sum(1 for s in streams if s.get('codec_type') == 'subtitle'),
    }
    ok, reason = check_support(info)
    return {'ok': ok, 'info': info, 'reason': reason}


def check_support(info: dict) -> tuple:
    spec = codec_spec().get('decode') or {}
    codec = str(info.get('codec') or '').lower()
    entries = spec.get(codec)
    if not entries:
        return (False, '编码 %s 不在 HDMI 直连解码白名单内，请转码后再投' % CODEC_LABEL.get(codec, codec or '未知'))
    w = int(info.get('width') or 0)
    h = int(info.get('height') or 0)
    fps = float(info.get('fps') or 0)
    bps = float(info.get('bitrateMbps') or 0)
    label = CODEC_LABEL.get(codec, codec)
    # 与系统 codec-spec 判定对齐：码率/帧率取整数部分再比较
    # （实测 50.7Mbps 系统放行、62Mbps 拒收；119.91fps 拒收）
    bps_int = int(bps)
    fps_int = int(fps) if fps > 0 else 0
    for item in entries:
        if (w <= int(item.get('max_width', 0)) and h <= int(item.get('max_height', 0))
                and bps_int <= int(item.get('max_bps', 0)) and (fps_int <= int(item.get('max_fps', 0)) or fps_int <= 0)):
            return (True, '')
    # 生成更精确的拒收原因
    limits = entries[0]
    detail = []
    over_bps = bps_int > int(limits.get('max_bps', 0))
    over_fps = fps_int > int(limits.get('max_fps', 0))
    if over_fps:
        detail.append('帧率 %gfps 超出 %gfps 上限' % (fps, float(limits.get('max_fps', 0))))
    if over_bps:
        detail.append('码率 %.1fMbps 超出 %.0fMbps 上限' % (bps, float(limits.get('max_bps', 0))))
    if not detail and (w > int(limits.get('max_width', 0)) or h > int(limits.get('max_height', 0))):
        detail.append('分辨率 %dx%d 超出 %dx%d' % (w, h, int(limits.get('max_width', 0)), int(limits.get('max_height', 0))))
    parts = ['%s %dx%d' % (label, w, h)]
    if fps:
        parts.append('%gfps' % fps)
    parts.append('码率 %.1fMbps' % bps)
    if detail:
        reason = '超出 HDMI 直连解码规格（%s），%s' % (
            '%s 支持：%dx%d@%gfps、%.0fMbps' % (label, int(limits.get('max_width', 0)), int(limits.get('max_height', 0)),
            float(limits.get('max_fps', 0)), float(limits.get('max_bps', 0))),
            '；'.join(detail))
    else:
        reason = '超出 HDMI 直连解码规格（%s 支持上限：%dx%d、%.0fMbps、%.0ffps）' % (
            label, int(limits.get('max_width', 0)), int(limits.get('max_height', 0)),
            float(limits.get('max_bps', 0)), float(limits.get('max_fps', 0)))
    return (False, '、'.join(parts) + '，' + reason)


# ---------------------------------------------------------------------
# 投放与控制
# ---------------------------------------------------------------------
def _safe_paths(paths) -> list:
    out = []
    for item in paths or []:
        if isinstance(item, str) and item.startswith('/') and len(item) < 1024:
            out.append(item)
    return out[:MAX_PLAYLIST]


def cast(data: dict, owner: str) -> dict:
    cfg = read_config()
    paths = _safe_paths(data.get('paths'))
    if not paths:
        raise ValueError('请先选择要投放的视频文件')
    max_n = max(1, min(50, int(cfg.get('maxPlaylist') or 20)))
    if len(paths) > max_n:
        raise ValueError('一次最多投放 %d 个文件' % max_n)

    accepted, rejected = [], []
    force = bool(data.get('force'))
    for path in paths:
        p = Path(path)
        try:
            resolved = str(p.resolve())
        except OSError:
            resolved = path
        if not p.is_file():
            rejected.append({'path': path, 'reason': '文件不存在或不可读'})
            continue
        probe = probe_file(resolved)
        if probe.get('ok'):
            accepted.append(resolved)
        elif force and probe.get('error'):
            # force 模式只豁免「预检超规格」；ffprobe 读取失败仍视为不可投
            rejected.append({'path': path, 'reason': probe.get('reason') or probe.get('error') or '不支持'})
        elif force:
            accepted.append(resolved)
        else:
            rejected.append({'path': path, 'reason': probe.get('reason') or probe.get('error') or '不支持'})
    if not accepted:
        return {'ok': False, 'error': '所选文件均无法投放', 'rejected': rejected}

    start_index = int(data.get('startIndex') or 0)
    start_index = max(0, min(start_index, len(accepted) - 1))
    playlist = [{'file_path': p, 'file_id': 0} for p in accepted]
    payload = json.dumps({'playlist': playlist, 'start_index': start_index, 'continue_mode': 0},
                         ensure_ascii=False)

    if cfg.get('muteAlways'):
        alsa_mute_for_playback()

    vals = _dbus('load_playlist', ('s', payload))
    code = vals[0] if vals else -1
    audit(owner, 'cast', 'files=%d accepted=%d rejected=%d start=%d code=%s'
          % (len(paths), len(accepted), len(rejected), start_index, code))
    if code != 1:
        if cfg.get('muteAlways') and cfg.get('restoreAlsaOnStop'):
            alsa_restore()
        return {'ok': False, 'error': '播放器启动失败（返回码 %s）' % code, 'rejected': rejected}

    if cfg.get('zeroPlayerVolume'):
        threading.Thread(target=_zero_player_volume, daemon=True).start()

    status = play_status()
    return {
        'ok': True,
        'accepted': accepted,
        'rejected': rejected,
        'startIndex': start_index,
        'mutedByAlsa': cfg.get('muteAlways') and alsa_saved_value() >= 0,
        'playStatus': status,
        'playStatusLabel': _PLAY_STATUS_LABEL.get(status, '未知'),
    }


def _zero_player_volume() -> None:
    deadline = time.time() + 10
    while time.time() < deadline:
        vals = _dbus('get_volume')
        if len(vals) >= 2 and isinstance(vals[1], (int, float)):
            try:
                if float(vals[1]) <= 0.0:
                    return
            except (TypeError, ValueError):
                return
        for _ in range(5):
            _dbus('volume_down')
        vals = _dbus('get_volume')
        if len(vals) >= 2 and isinstance(vals[1], (int, float)):
            try:
                if float(vals[1]) <= 0.0:
                    return
            except (TypeError, ValueError):
                return


def control(action: str, owner: str, value=None) -> dict:
    simple = {
        'pause': 'pause', 'play': 'play', 'stop': 'stop_video',
        'next': 'play_next', 'previous': 'play_previous',
        'forward': 'fast_forward', 'backward': 'fast_backward',
        'volumeUp': 'volume_up', 'volumeDown': 'volume_down',
    }
    method = simple.get(action)
    cfg = read_config()
    if method:
        vals = _dbus(method)
        code = vals[0] if vals else -1
        if action == 'stop' and cfg.get('restoreAlsaOnStop'):
            time.sleep(1.0)
            maybe_restore_after_stop()
        audit(owner, 'control:%s' % action, 'code=%s' % code)
        return {'ok': code == 1, 'code': code}
    if action == 'setPoint':
        try:
            ms = int(value)
        except (TypeError, ValueError):
            raise ValueError('跳转位置无效')
        ms = max(0, ms)
        vals = _dbus('set_play_point', ('i', ms))
        audit(owner, 'control:setPoint', 'ms=%d code=%s' % (ms, vals[0] if vals else -1))
        return {'ok': bool(vals and vals[0] == 1)}
    if action == 'setRate':
        try:
            rate = float(value)
        except (TypeError, ValueError):
            raise ValueError('倍速值无效')
        rate = max(0.25, min(4.0, rate))
        vals = _dbus('set_rate', ('d', rate))
        audit(owner, 'control:setRate', 'rate=%s' % rate)
        return {'ok': bool(vals and vals[0] == 1), 'rate': rate}
    raise KeyError('未知控制指令')


def volume_set(target: float) -> dict:
    target = max(0.0, min(1.0, float(target)))
    vals = _dbus('get_volume')
    current = -1.0
    if len(vals) >= 2 and isinstance(vals[1], (int, float)):
        current = float(vals[1])
    if current < 0:
        return {'ok': False, 'error': '当前没有播放任务，无法调整音量'}
    steps = int(abs(target - current) * 100) + 1
    method = 'volume_up' if target > current else 'volume_down'
    for _ in range(min(steps, 120)):
        _dbus(method)
        vals = _dbus('get_volume')
        if len(vals) >= 2 and isinstance(vals[1], (int, float)):
            try:
                current = float(vals[1])
                if (method == 'volume_up' and current >= target) or \
                   (method == 'volume_down' and current <= target):
                    break
            except (TypeError, ValueError):
                break
    return {'ok': True, 'volume': round(current, 2)}


def full_status() -> dict:
    maybe_restore_after_stop()
    cfg = read_config()
    status = play_status()
    item = current_item()
    progress = play_progress()
    duration = play_duration()
    alsa = alsa_get()
    return {
        'ok': True,
        'dbusAlive': True,
        'playStatus': status,
        'playStatusLabel': _PLAY_STATUS_LABEL.get(status, '未知'),
        'running': bool(item.get('running')),
        'file': item.get('file_path') or '',
        'currentIndex': item.get('current_index', 0),
        'progress': max(progress, 0.0) if progress >= 0 else 0.0,
        'duration': duration,
        'volume': player_volume(),
        'rate': 0.0,
        'hdmi': hdmi_status(),
        'alsaVolume': alsa,
        'alsaMutedByPlugin': alsa_saved_value() >= 0,
        'muteAlways': cfg.get('muteAlways'),
    }


# ---------------------------------------------------------------------
# 目录浏览
# ---------------------------------------------------------------------
def discover_roots() -> list:
    roots = []
    try:
        for path in sorted(glob.glob('/home/*/pool0/data')):
            if path not in roots:
                roots.append(path)
    except OSError:
        pass
    for extra in ('/mnt', '/data/minas'):
        p = Path(extra)
        try:
            if p.is_dir() and str(p) not in roots:
                roots.append(str(p))
        except OSError:
            pass
    return roots


def allowed_roots() -> list:
    cfg = read_config()
    roots = cfg.get('allowRoots') or discover_roots()
    resolved = []
    for item in roots:
        try:
            resolved.append(str(Path(item).resolve()))
        except OSError:
            continue
    return resolved


def _within_roots(path: str, roots: list) -> bool:
    try:
        resolved = str(Path(path).resolve())
    except OSError:
        return False
    return any(resolved == root or resolved.startswith(root.rstrip('/') + '/') for root in roots)


def list_roots() -> dict:
    roots = allowed_roots()
    items = []
    for root in roots:
        p = Path(root)
        try:
            items.append({'path': str(p), 'name': p.name or str(p), 'kind': 'dir', 'size': 0, 'mtime': 0})
        except OSError:
            continue
    return {'ok': True, 'path': '', 'roots': True, 'entries': items}


def browse(path: str) -> dict:
    roots = allowed_roots()
    if not path:
        return list_roots()
    if not _within_roots(path, roots):
        raise PermissionError('该目录不在允许浏览的范围内')
    p = Path(path)
    if not p.is_dir():
        raise ValueError('目录不存在')
    entries = []
    try:
        children = sorted(p.iterdir(), key=lambda c: (not c.is_dir(), c.name.lower()))
    except OSError as exc:
        raise ValueError('无法读取目录：%s' % exc)
    for child in children[:MAX_BROWSE_ENTRIES]:
        name = child.name
        if name.startswith('.'):
            continue
        try:
            if child.is_dir():
                entries.append({'name': name, 'path': str(child), 'kind': 'dir', 'size': 0, 'mtime': 0})
                continue
            ext = child.suffix.lower()
            if ext in VIDEO_EXTS or ext in IMAGE_EXTS:
                st = child.stat()
                entries.append({
                    'name': name, 'path': str(child),
                    'kind': 'video' if ext in VIDEO_EXTS else 'image',
                    'size': int(st.st_size), 'mtime': int(st.st_mtime),
                })
        except OSError:
            continue
    return {'ok': True, 'path': str(p), 'entries': entries}


def probe(data: dict) -> dict:
    path = str(data.get('path') or '')
    roots = allowed_roots()
    if not _within_roots(path, roots):
        raise PermissionError('文件不在允许浏览的范围内')
    result = probe_file(path)
    result['path'] = path
    return {'ok': True, 'result': result}


def alsa_control(data: dict, owner: str) -> dict:
    action = str(data.get('action') or '')
    if action == 'mute':
        if play_status() not in (1, 2):
            raise ValueError('当前没有播放任务；投放时会按「开播前系统静音」设置自动静音')
        alsa_mute_for_playback()
        audit(owner, 'alsa:mute')
        return {'ok': True, 'muted': alsa_saved_value() >= 0, 'alsaVolume': alsa_get()}
    if action == 'unmute':
        alsa_restore()
        audit(owner, 'alsa:unmute')
        return {'ok': True, 'muted': alsa_saved_value() >= 0, 'alsaVolume': alsa_get()}
    if action == 'toggle':
        if alsa_saved_value() >= 0:
            return alsa_control({'action': 'unmute'}, owner)
        return alsa_control({'action': 'mute'}, owner)
    raise ValueError('未知静音操作')


# ---------------------------------------------------------------------
# 可选门禁（复用 Hub 局域网管理密码校验，多设备令牌并存，默认关）
# ---------------------------------------------------------------------
def _load_lockout() -> dict:
    try:
        raw = json.loads(LOCKOUT_FILE.read_text(encoding='utf-8'))
        return {'fails': int(raw.get('fails') or 0), 'until': float(raw.get('until') or 0)}
    except (OSError, ValueError):
        return {'fails': 0, 'until': 0.0}


def _save_lockout(data: dict) -> None:
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        LOCKOUT_FILE.write_text(json.dumps(data), encoding='utf-8')
    except OSError:
        pass


def _cleanup_tokens(now: float) -> None:
    for token, rec in list(_UNLOCK.items()):
        if now - float(rec.get('last') or 0) > TOKEN_TTL:
            _UNLOCK.pop(token, None)


def check_token(token: str, touch: bool = True) -> bool:
    if not token:
        return False
    now = time.time()
    with _UNLOCK_LOCK:
        _cleanup_tokens(now)
        rec = _UNLOCK.get(token)
        if not rec:
            return False
        if touch:
            rec['last'] = now
        return True


def require_gate(data: dict, owner: str) -> None:
    if not read_config().get('gateEnabled'):
        return
    token = str(data.get('token') or '')
    if not check_token(token):
        audit(owner, 'gate_denied')
        raise PermissionError('请先输入局域网管理密码解锁')


def hub_auth_available() -> bool:
    try:
        raw = json.loads(HUB_AUTH_FILE.read_text(encoding='utf-8'))
        return bool(raw.get('passwordHashHex') and raw.get('passwordSaltHex'))
    except (OSError, ValueError):
        return False


def auth_status(token: str = '') -> dict:
    cfg = read_config()
    with _UNLOCK_LOCK:
        _cleanup_tokens(time.time())
        devices = len(_UNLOCK)
    return {
        'ok': True,
        'gateEnabled': bool(cfg.get('gateEnabled')),
        'unlocked': (not cfg.get('gateEnabled')) or check_token(token, touch=True),
        'unlockedDevices': devices,
        'hubAuthAvailable': hub_auth_available(),
    }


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
        if until:
            raise ValueError('管理密码不正确，已连续失败 %d 次，请 %d 秒后再试' % (
                UNLOCK_FAIL_LIMIT, UNLOCK_LOCK_SECONDS))
        raise ValueError('管理密码不正确')
    _save_lockout({'fails': 0, 'until': 0})
    token = secrets.token_urlsafe(32)
    with _UNLOCK_LOCK:
        _cleanup_tokens(now)
        _UNLOCK[token] = {'created': now, 'last': now}
        devices = len(_UNLOCK)
    audit(owner, 'unlock_ok', 'devices=%d' % devices)
    log('已通过局域网管理密码解锁 HDMI 大屏投放（当前解锁设备 %d 台）' % devices)
    return {'ok': True, 'token': token, 'unlockedDevices': devices}


def auth_lock(owner: str, token: str = '') -> dict:
    with _UNLOCK_LOCK:
        if token:
            removed = _UNLOCK.pop(token, None) is not None
        else:
            _UNLOCK.clear()
            removed = True
    audit(owner, 'lock')
    return {'ok': True, 'removed': removed}


# ---------------------------------------------------------------------
# CEC 预配置（检测到 CEC 设备才显示相关 UI）
# ---------------------------------------------------------------------
# 系统 cec-ctl 仅支持 --raw-msg 发送无参 CEC 帧（0x04 Image View On / 0x41 Play / 0x42 Pause / 0x36 Standby）
CEC_ACTIONS = {
    'wake': ['04'],
    'play': ['41'],
    'pause': ['42'],
    'standby': ['36'],
}


def cec_status() -> dict:
    cfg = read_config()
    present = Path(CEC_DEV).exists() and Path(CEC_CTL).exists()
    topology = ''
    devices = []
    if present:
        try:
            res = subprocess.run([CEC_CTL, '--show-topology', '-d', CEC_DEV],
                                 capture_output=True, text=True, timeout=8)
            topology = (res.stdout or '') + (res.stderr or '')
            # 只解析 Topology: 段，排除本机 (Playback Device 1)
            part = topology.split('Topology:', 1)[-1] if 'Topology:' in topology else ''
            for line in part.splitlines():
                line = line.strip()
                if not line or 'Playback Device 1' in line:
                    continue
                if re.search(r'(?i)(TV|Display|Audio System|Recorder|Tuner|Switch)', line):
                    devices.append(line[:120])
        except (OSError, subprocess.SubprocessError) as exc:
            log('CEC 拓扑读取失败: %s' % exc)
    return {
        'ok': True,
        'available': present,
        'hasPeer': bool(devices),
        'devices': devices[:8],
        'enabled': bool(cfg.get('cecEnabled')) and present,
        'autoWake': bool(cfg.get('cecAutoWake')),
        'topology': topology[:800],
    }


def cec_control(action: str, owner: str) -> dict:
    args = CEC_ACTIONS.get(str(action or ''))
    if not args:
        raise ValueError('未知 CEC 操作')
    if not Path(CEC_DEV).exists() or not Path(CEC_CTL).exists():
        raise ValueError('当前设备未检测到 CEC 接口')
    try:
        cmd = [CEC_CTL, '--raw-msg', '-d', CEC_DEV, '-t', '0'] + args
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=8)
        output = ((res.stdout or '') + (res.stderr or '')).strip()[:300]
        if res.returncode != 0:
            raise ValueError('CEC 指令执行失败：%s' % (output or '返回码 %d' % res.returncode))
        audit(owner, 'cec:' + action, output[:160])
        return {'ok': True, 'action': action, 'output': output}
    except subprocess.SubprocessError as exc:
        raise ValueError('CEC 指令执行超时：%s' % exc)


# ---------------------------------------------------------------------
# 待机初始页自定义（替换 weston 背景图，先备份原图，可一键恢复）
# ---------------------------------------------------------------------
def _weston_active() -> bool:
    try:
        res = subprocess.run(['systemctl', 'is-active', 'weston'], capture_output=True, text=True, timeout=6)
        return res.returncode == 0 and 'active' in (res.stdout or '')
    except (OSError, subprocess.SubprocessError):
        return False


def _apply_banner_file(src: Path, owner: str, action: str) -> dict:
    """将 1920x1080 JPEG 写入 weston 背景图并重启显示合成器使其立即生效。"""
    if not BANNER_TARGET.is_file():
        raise ValueError('系统初始页图片不存在：%s' % BANNER_TARGET)
    if play_status() in (1, 2):
        raise ValueError('正在播放视频，请先停止播放再更换初始页')
    STATE.mkdir(parents=True, exist_ok=True)
    if not BANNER_BACKUP.is_file():
        shutil.copy2(str(BANNER_TARGET), str(BANNER_BACKUP))
        log('已备份系统初始页原图到 %s' % BANNER_BACKUP)
    with _BANNER_LOCK:
        try:
            shutil.copy2(str(src), str(BANNER_TARGET))
            os.chmod(str(BANNER_TARGET), 0o644)
            subprocess.run(['systemctl', 'restart', 'weston'], capture_output=True, text=True, timeout=25)
            time.sleep(2)
            if not _weston_active():
                raise ValueError('显示服务重启后未恢复，已自动还原原图')
            # weston 重启后 GTK 客户端会断开，重启播放器服务重新挂载初始页文字层
            try:
                subprocess.run(['systemctl', 'restart', 'miplayer.service'],
                               capture_output=True, text=True, timeout=20)
                time.sleep(1)
            except (OSError, subprocess.SubprocessError):
                pass
        except Exception as exc:
            if BANNER_BACKUP.is_file():
                shutil.copy2(str(BANNER_BACKUP), str(BANNER_TARGET))
                subprocess.run(['systemctl', 'restart', 'weston'], capture_output=True, text=True, timeout=25)
            raise ValueError('更换初始页失败，已恢复原图：%s' % exc)
    audit(owner, action, src.name)
    log('初始页已更新：%s' % action)
    return banner_status()


def banner_status() -> dict:
    cfg = read_config()
    cur = BANNER_TARGET.stat().st_size if BANNER_TARGET.is_file() else 0
    orig = BANNER_BACKUP.stat().st_size if BANNER_BACKUP.is_file() else 0
    return {
        'ok': True,
        'customized': bool(cfg.get('customBanner')),
        'bannerFile': str(cfg.get('bannerFile') or ''),
        'hasBackup': BANNER_BACKUP.is_file(),
        'target': str(BANNER_TARGET),
        'targetSize': cur,
        'originalSize': orig,
        'westonActive': _weston_active(),
        'configLine': 'background-image=%s' % BANNER_TARGET,
    }


BANNER_CHUNK_FILE = BANNER_DIR / 'upload.bin'
BANNER_CHUNK_MAX = 40 * 1024  # 单次网关上限 64KB，base64 后留足余量


def banner_upload_begin(data: dict, owner: str) -> dict:
    """开始分片上传待机初始页图片。"""
    BANNER_DIR.mkdir(parents=True, exist_ok=True)
    try:
        BANNER_CHUNK_FILE.unlink()
    except OSError:
        pass
    audit(owner, 'banner_upload_begin')
    return {'ok': True, 'chunkMax': BANNER_CHUNK_MAX}


def banner_upload_chunk(data: dict, owner: str) -> dict:
    """追加一片 base64 图片数据（每片解码后 ≤40KB）。"""
    raw = str(data.get('data') or '')
    if raw.startswith('data:') and ',' in raw:
        raw = raw.split(',', 1)[1]
    try:
        chunk = base64.b64decode(raw, validate=True)
    except (ValueError, TypeError):
        raise ValueError('图片分片格式无效')
    if not chunk or len(chunk) > BANNER_CHUNK_MAX:
        raise ValueError('图片分片过大（单片上限 %d 字节）' % BANNER_CHUNK_MAX)
    try:
        index = int(data.get('index'))
        total = int(data.get('total'))
    except (TypeError, ValueError):
        raise ValueError('分片序号无效')
    if total < 1 or total > 1000 or index < 0 or index >= total:
        raise ValueError('分片序号越界')
    BANNER_DIR.mkdir(parents=True, exist_ok=True)
    current_size = BANNER_CHUNK_FILE.stat().st_size if BANNER_CHUNK_FILE.is_file() else 0
    if index == 0:
        with open(BANNER_CHUNK_FILE, 'wb') as fp:
            fp.write(chunk)
    else:
        if not BANNER_CHUNK_FILE.is_file() or current_size == 0:
            raise ValueError('上传会话已失效，请重新选择图片')
        with open(BANNER_CHUNK_FILE, 'ab') as fp:
            fp.write(chunk)
    return {'ok': True, 'index': index, 'total': total, 'size': BANNER_CHUNK_FILE.stat().st_size}


def _ensure_not_live() -> None:
    if read_config().get('liveDashboard'):
        raise ValueError('实时看板模式已开启，请先关闭「实时看板」再更换静态初始页')


def _finalize_banner(src: Path, owner: str, action: str) -> dict:
    _ensure_not_live()
    content = src.read_bytes()
    if not content or len(content) > MAX_BANNER_BYTES:
        raise ValueError('图片过大（上限 6MB）')
    if content[:2] != b'\xff\xd8' and content[:8] != b'\x89PNG\r\n\x1a\n':
        raise ValueError('仅支持 JPG 或 PNG 图片')
    jpg = BANNER_DIR / 'banner.jpg'
    # 统一转为 1920x1080 JPEG（居中裁剪填满，避免变形）
    cmd = [FFMPEG, '-y', '-v', 'error', '-i', str(src),
           '-vf', 'scale=1920:1080:force_original_aspect_ratio=increase,crop=1920:1080',
           '-frames:v', '1', '-q:v', '2', str(jpg)]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=25)
    if res.returncode != 0 or not jpg.is_file():
        raise ValueError('图片处理失败：%s' % (res.stderr or '').strip()[:120])
    out = _apply_banner_file(jpg, owner, action)
    cfg = read_config()
    cfg['customBanner'] = True
    cfg['bannerFile'] = 'banner.jpg'
    CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding='utf-8')
    out['customized'] = True
    out['bannerFile'] = 'banner.jpg'
    return out


def banner_apply(data: dict, owner: str) -> dict:
    """分片上传完成后转换并替换初始页。"""
    if not BANNER_CHUNK_FILE.is_file() or BANNER_CHUNK_FILE.stat().st_size == 0:
        raise ValueError('尚未上传图片数据，请重新选择图片')
    try:
        return _finalize_banner(BANNER_CHUNK_FILE, owner, 'banner_upload')
    finally:
        try:
            BANNER_CHUNK_FILE.unlink()
        except OSError:
            pass


def banner_upload(data: dict, owner: str) -> dict:
    """兼容小图单次上传（前端默认走分片接口）。"""
    raw = str(data.get('image') or '')
    if raw.startswith('data:') and ',' in raw:
        raw = raw.split(',', 1)[1]
    try:
        content = base64.b64decode(raw, validate=True)
    except (ValueError, TypeError):
        raise ValueError('图片数据格式无效')
    BANNER_DIR.mkdir(parents=True, exist_ok=True)
    src = BANNER_DIR / 'upload.bin'
    try:
        src.write_bytes(content)
        return _finalize_banner(src, owner, 'banner_upload')
    finally:
        try:
            src.unlink()
        except OSError:
            pass


def browse_images(path: str) -> dict:
    """浏览允许目录中的子目录与图片文件（供初始页选图使用）。"""
    roots = allowed_roots()
    if not path:
        return list_roots()
    if not _within_roots(path, roots):
        raise PermissionError('该目录不在允许浏览的范围内')
    p = Path(path)
    if not p.is_dir():
        raise ValueError('目录不存在')
    entries = []
    try:
        children = sorted(p.iterdir(), key=lambda c: (not c.is_dir(), c.name.lower()))
    except OSError as exc:
        raise ValueError('无法读取目录：%s' % exc)
    for child in children[:MAX_BROWSE_ENTRIES]:
        name = child.name
        if name.startswith('.'):
            continue
        try:
            if child.is_dir():
                entries.append({'name': name, 'path': str(child.resolve()), 'kind': 'dir', 'size': 0})
            elif child.suffix.lower() in IMAGE_EXTS and child.is_file():
                st = child.stat()
                entries.append({'name': name, 'path': str(child.resolve()),
                                'kind': 'image', 'size': st.st_size, 'mtime': int(st.st_mtime)})
        except OSError:
            continue
    return {'ok': True, 'path': str(p.resolve()), 'roots': False, 'entries': entries}


def banner_from_file(path: str, owner: str) -> dict:
    """直接从 NAS 已允许目录中选择图片设为待机初始页（无需上传）。"""
    roots = allowed_roots()
    if not path or not _within_roots(path, roots):
        raise PermissionError('该图片不在允许浏览的范围内')
    p = Path(path)
    if not p.is_file() or p.suffix.lower() not in IMAGE_EXTS:
        raise ValueError('请选择 JPG / PNG 等图片文件')
    if p.stat().st_size > 20 * 1024 * 1024:
        raise ValueError('图片超过 20MB，请选择更小的文件')
    audit(owner, 'banner_from_file', str(p)[:300])
    return _finalize_banner(p, owner, 'banner_from_file')


def dashboard_data() -> dict:
    """采集 NAS 实时监控数据（不改动系统状态）。"""
    try:
        return {'ok': True, 'data': dashboard.collect()}
    except Exception as exc:
        raise ValueError('监控数据采集失败：%s' % exc)


def dashboard_show(owner: str) -> dict:
    """渲染高档 NAS 监控看板并设为 HDMI 待机初始页。"""
    if play_status() in (1, 2):
        raise ValueError('正在播放视频，请先停止播放再切换监控看板')
    data = dashboard.collect()
    BANNER_DIR.mkdir(parents=True, exist_ok=True)
    png = BANNER_DIR / 'dashboard.png'
    jpg = BANNER_DIR / 'dashboard.jpg'
    try:
        dashboard.render(data, str(png))
        res = subprocess.run([FFMPEG, '-y', '-v', 'error', '-i', str(png),
                              '-frames:v', '1', '-q:v', '2', str(jpg)],
                             capture_output=True, text=True, timeout=25)
        if res.returncode != 0 or not jpg.is_file():
            raise ValueError('看板转换失败：%s' % (res.stderr or '').strip()[:120])
        out = _finalize_banner(jpg, owner, 'dashboard_show')
        out['data'] = data
        return out
    finally:
        for p in (png, jpg):
            try:
                p.unlink()
            except OSError:
                pass


# ---------------------------------------------------------------------
# 常驻实时看板（systemd 瞬态单元，不写 /etc，无黑屏闪烁）
# ---------------------------------------------------------------------
LIVE_UNIT = 'xmhub-hdmicast-display'
LIVE_SCRIPT = Path(__file__).resolve().parent / 'live_dashboard.py'


def live_running() -> bool:
    try:
        res = subprocess.run(['systemctl', 'is-active', LIVE_UNIT], capture_output=True, text=True, timeout=6)
        return res.returncode == 0 and 'active' in (res.stdout or '')
    except (OSError, subprocess.SubprocessError):
        return False


def live_start(owner: str, interval: int = 3) -> dict:
    if not LIVE_SCRIPT.is_file():
        raise ValueError('实时看板程序不存在')
    interval = max(3, min(30, int(interval or 3)))
    if live_running():
        return {'ok': True, 'running': True, 'interval': interval}
    subprocess.run(['systemctl', 'stop', LIVE_UNIT], capture_output=True, text=True, timeout=8)
    subprocess.run(['systemctl', 'reset-failed', LIVE_UNIT], capture_output=True, text=True, timeout=8)
    # 等待瞬态单元文件清理完毕，避免紧接着 systemd-run 撞上竞态
    time.sleep(0.8)
    cmd = ['systemd-run', '--unit=' + LIVE_UNIT, '--collect',
           '--property=Restart=always', '--property=RestartSec=1',
           '--setenv=WAYLAND_DISPLAY=/run/wayland-0',
           '--setenv=XDG_RUNTIME_DIR=/run/user/0',
           '--setenv=GDK_BACKEND=wayland',
           '--setenv=PYTHONUNBUFFERED=1',
           '/usr/bin/python3', str(LIVE_SCRIPT), str(interval)]
    for attempt in range(2):
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        except subprocess.SubprocessError as exc:
            raise ValueError('启动实时看板失败：%s' % exc)
        if res.returncode == 0:
            break
        err = (res.stderr or res.stdout or '').strip()
        if attempt == 0 and '/run/systemd/transient' in err:
            time.sleep(1.2)
            continue
        raise ValueError('启动实时看板失败：%s' % err[:160])
    time.sleep(1.5)
    if not live_running():
        raise ValueError('实时看板启动后未保持运行，请查看系统日志')
    audit(owner, 'live_start', 'interval=%d' % interval)
    log('实时看板已启动（每 %d 秒刷新）' % interval)
    return {'ok': True, 'running': True, 'interval': interval}


def live_stop(owner: str = '') -> dict:
    subprocess.run(['systemctl', 'stop', LIVE_UNIT], capture_output=True, text=True, timeout=10)
    subprocess.run(['systemctl', 'reset-failed', LIVE_UNIT], capture_output=True, text=True, timeout=8)
    if owner:
        audit(owner, 'live_stop')
    log('实时看板已停止')
    return {'ok': True, 'running': False}


def live_status() -> dict:
    cfg = read_config()
    return {'ok': True, 'enabled': bool(cfg.get('liveDashboard')),
            'running': live_running(), 'interval': cfg.get('liveRefreshSec') or 3}


def banner_reset(owner: str) -> dict:
    cfg = read_config()
    if BANNER_BACKUP.is_file():
        out = _apply_banner_file(BANNER_BACKUP, owner, 'banner_reset')
    else:
        out = banner_status()
    cfg['customBanner'] = False
    cfg['bannerFile'] = ''
    CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding='utf-8')
    out['customized'] = False
    out['bannerFile'] = ''
    return out


def cleanup() -> None:
    try:
        maybe_restore_after_stop()
    except Exception as exc:
        log('cleanup failed: %s' % exc)
    try:
        _cleanup_tokens(time.time())
    except Exception:
        pass
    try:
        cfg = read_config()
        if cfg.get('liveDashboard') and not live_running():
            live_start('system', cfg.get('liveRefreshSec') or 3)
        elif not cfg.get('liveDashboard') and live_running():
            live_stop()
    except Exception as exc:
        log('live dashboard guard failed: %s' % exc)
