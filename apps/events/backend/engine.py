"""事件通知中心 —— 日志归集、中文消息提醒与通知渠道引擎（GPL-3.0-or-later）。

设计约束：
1. 官方日志、插件日志与 SQLite 库一律只读，不写入 /nas/sys、/etc/nas 或 /log；
2. 只把用户看得懂的日志升级为「消息提醒」，固件内部日志统一降级到「系统日志」；
3. 配置与扫描缓存只存放在本插件自己的 /data/backup/plugins/events/state/；
4. 通知渠道默认全部关闭，只有用户显式启用并配置提醒规则后，才对之后新出现的活跃告警自动推送；
5. 本版本不做系统状态监控，也不修改系统消息中心或任务中心。
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

VERSION = '0.4.1'
CACHE_SCHEMA = 2
BASE = Path('/data/backup/plugins/events')
STATE = BASE / 'state'
CONFIG_FILE = STATE / 'config.json'
CACHE_FILE = STATE / 'scan-cache.json'
NOTIFY_STATE_FILE = STATE / 'notify-state.json'
_SCAN_LOCK = threading.Lock()
_DISPATCH_LOCK = threading.Lock()

LOG_FILE = Path('/log/messages.log')
TASK_DB = Path('/nas/sys/system/data/taskcenter/taskcenter.db')
SMART_DB = Path('/etc/nas/smart.db')
EVENT_DB = Path('/nas/sys/msgcenter/event.db')
PLUGIN_STATE_ROOT = Path('/data/backup/plugins')
HUB_LOG_DIR = Path('/data/plugin/plugin-hub/logs')
PLUGIN_LOG_TAIL_BYTES = 256 * 1024
PLUGIN_LOG_MAX_LINES = 1500
PLUGIN_ALERT_WINDOW = 24 * 3600

CACHE_TTL = 60
LOG_TAIL_BYTES = 8 * 1024 * 1024
LOG_MAX_LINES = 30000
MAX_EVENTS = 500
MESSAGE_LIMIT = 300
SYSTEM_LOG_LIMIT = 300
PLUGIN_LOG_LIMIT = 80
PLUGIN_LOG_PER_SOURCE = 30

PLUGIN_NAMES = {
    'storage': '存储与重复文件治理',
    'nasbackup': '多版本备份',
    'usbbackup': 'USB 备份',
    'iscsi': 'iSCSI 服务',
    'shadowrt': 'ShadowRT',
    'hub': '插件市场',
    'hub-update': '插件市场',
    'hub-restore': '插件市场',
    'hub-deploy': '插件市场',
    'boot-restore': '插件市场',
    'dockerctl': '容器管理',
    'devicemanager': '设备管家',
    'webdav': '系统账号 WebDAV',
    'micloudbackup': '小米云备份',
}

SYSTEMD_SERVICE_CN = {
    'samba': 'Samba 文件共享服务',
    'smbd': 'Samba 文件共享服务',
    'nmbd': 'Samba 文件共享服务',
    'docker': 'Docker 容器服务',
    'containerd': '容器运行时',
    'dropbear': 'SSH 远程登录服务',
    'ssh': 'SSH 远程登录服务',
    'nginx': 'Web 服务',
    'webdav': 'WebDAV 文件服务',
    'iscsi': 'iSCSI 存储服务',
    'tgtd': 'iSCSI 存储服务',
    'dnsmasq': 'DNS 服务',
    'nfs': 'NFS 文件服务',
}

TASK_ACTION_CN = {
    'copy': '复制', 'move': '移动', 'delete': '删除', 'decompress': '解压',
    'compress': '压缩', 'extract': '解压', 'rename': '重命名', 'upload': '上传',
    'download': '下载', 'restore': '还原', 'backup': '备份', 'archive': '归档',
}

HUB_FAIL_WORDS = ('failed', 'fail', 'error', 'exception', 'timeout')

DEFAULTS = {
    'minLevel': 'INFO',
    'dedupMinutes': 10,
    'quietEnabled': False,
    'quietStart': '23:00',
    'quietEnd': '07:00',
    'mutedTags': [],
    'channels': [],
    'alertRules': {},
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

DROPBEAR_OK_RE = re.compile(r"for '([^']+)' from (?:<)?(?:::ffff:)?([0-9a-fA-F:.]+?):\d+(?:>|$)")
DROPBEAR_BAD_RE = re.compile(r"(?:Bad password attempt|Login attempt|Failed password|Bad username) (?:for |by )?'?([^' ]+)'? from (?:<)?(?:::ffff:)?([0-9a-fA-F:.]+?):\d+")
HDIDLE_RE = re.compile(r'disk (\S+): (spindown|spinup)')
BLOCK_RE = re.compile(r'mounting (\S+) \(([^)]+)\) as (\S+) (begin|success|failed)')
HUB_LINE_RE = re.compile(r'^(\S+)\s+\[([A-Z]+)\]\s+\[([^\]]+)\]\s+(.*)$')
PLAIN_TIME_RE = re.compile(r'^(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2})\s+(.*)$')


def classify_user_log(tag: str, text: str):
    """把用户看得懂的日志归为消息提醒；返回 (中文类别, 中文摘要, 级别) 或 None（归入系统日志）。"""
    msg = str(text or '')
    low = msg.lower()

    if tag == 'KERNEL' and 'Booting Linux' in msg:
        return '系统运行 · 启动', 'NAS 系统正在启动', 'NOTICE'
    if tag == 'SYSTEMD-LOGIND':
        if 'system will reboot now' in low or 'system is rebooting' in low:
            return '系统运行 · 重启', 'NAS 系统执行重启', 'NOTICE'
        if 'powering down' in low or 'shutting down' in low:
            return '系统运行 · 关机', 'NAS 系统执行关机', 'NOTICE'
    if tag == 'RTC' and 'sync hardware clock success' in low:
        return '系统运行 · 时钟', '系统硬件时钟已同步', 'NOTICE'

    if tag == 'DROPBEAR':
        m = DROPBEAR_BAD_RE.search(msg)
        if m:
            return '远程登录 · SSH 登录失败', '用户 %s 从 %s 尝试登录 SSH 失败（密码错误或账号无效）' % (m.group(1), m.group(2)), 'WARNING'
        m = DROPBEAR_OK_RE.search(msg)
        if m and ('auth succeeded' in low or 'password auth succeeded' in low):
            return '远程登录 · SSH 登录', '用户 %s 从 %s 通过 SSH 登录系统' % (m.group(1), m.group(2)), 'NOTICE'
        return None

    if tag == 'HDIDLE':
        m = HDIDLE_RE.search(msg)
        if m:
            if m.group(2) == 'spindown':
                return '硬盘 · 休眠与唤醒', '硬盘 %s 已进入休眠' % m.group(1), 'INFO'
            return '硬盘 · 休眠与唤醒', '硬盘 %s 被唤醒' % m.group(1), 'INFO'
        return None

    if tag == 'NASADM':
        m = re.search(r'nas_check_disk_in_pool: serial=([^,\s]+), action=(\w+)', msg)
        if m:
            action = m.group(2).lower()
            if action == 'remove':
                return '存储 · 硬盘变动', '检测到硬盘 %s 被移除或离线' % m.group(1), 'NOTICE'
            if action == 'add':
                return '存储 · 硬盘变动', '检测到硬盘 %s 已接入' % m.group(1), 'NOTICE'
        m = re.search(r'storage_mount mount pool (\d+) start', msg)
        if m:
            return '存储 · 存储池挂载', '存储池 %s 开始挂载' % m.group(1), 'NOTICE'
        if 'umount /nas/' in low and 'failed' in low or 'stop_cfs failed' in low or 'stop cfs failed' in low:
            return '存储 · 存储池卸载', '存储池卸载未完成，仍有程序正在占用存储池文件', 'NOTICE'
        return None

    if tag == 'SYSHOTPLUG':
        m = re.search(r'mount-\d+-storage: run because of (\w+) add', msg)
        if m:
            return '存储 · 硬盘接入', '检测到硬盘 %s 接入，正在准备挂载存储池' % m.group(1), 'NOTICE'
        return None
    if tag == 'USBSTORAGE':
        if 'hotplug failed' in low:
            return '存储 · USB 挂载', 'USB 存储设备热插拔处理失败', 'WARNING'
        m = re.search(r'block-\d+-storage: run because of (\w+) add', msg)
        if m:
            return '存储 · USB 挂载', '检测到 USB 存储设备 %s 接入' % m.group(1), 'NOTICE'
        return None
    if tag == 'BLOCK':
        m = BLOCK_RE.search(msg)
        if m:
            dev, fs, mount, stage = m.groups()
            if stage == 'success':
                return '存储 · USB 挂载', 'U 盘挂载成功：%s（%s）→ %s' % (dev, fs, mount), 'NOTICE'
            if stage == 'failed':
                return '存储 · USB 挂载', 'U 盘挂载失败：%s（%s）' % (dev, fs), 'WARNING'
            if stage == 'begin':
                return '存储 · USB 挂载', '正在挂载 U 盘 %s（%s）' % (dev, fs), 'NOTICE'
        return None

    if tag == 'MDADM':
        m = re.search(r'DeviceDisappeared event detected on md device (\S+)', msg)
        if m:
            return '存储阵列 · 状态变化', '阵列设备 %s 检测到成员盘离线（重启或关机阶段属常见现象）' % m.group(1), 'NOTICE'
        m = re.search(r'NewArray event detected on md device (\S+)', msg)
        if m:
            return '存储阵列 · 状态变化', '阵列设备 %s 检测到阵列重新组建' % m.group(1), 'NOTICE'
        return None

    if tag == 'SYSOTA':
        if 'No upgrade available' in msg:
            return '固件升级 · 检查', '固件版本检查：当前已是最新版本', 'INFO'
        if ('upgrade available' in low or 'new version' in low or 'new_version' in low) and 'no upgrade' not in low:
            return '固件升级 · 检查', '固件版本检查：发现可用更新', 'NOTICE'
        if 'fail' in low or 'error' in low:
            return '固件升级 · 检查', '固件升级检查失败', 'WARNING'
        return None

    if tag == 'DHCPCD':
        m = re.search(r'(\S+): carrier acquired', msg)
        if m:
            return '网络连接 · 有线网络', '网卡 %s 已连接（检测到网线）' % m.group(1), 'NOTICE'
        m = re.search(r'(\S+): carrier lost', msg)
        if m:
            return '网络连接 · 有线网络', '网卡 %s 已断开（网线断开或链路丢失）' % m.group(1), 'WARNING'
        m = re.search(r'(\S+): offered ([\d.]+) from ([\d.]+)', msg)
        if m:
            return '网络连接 · 有线网络', '网卡 %s 从 %s 获得 IP 地址 %s' % (m.group(1), m.group(3), m.group(2)), 'NOTICE'
        m = re.search(r'(\S+): bound to ([\d.]+)', msg)
        if m:
            return '网络连接 · 有线网络', '网卡 %s 已绑定 IP 地址 %s' % (m.group(1), m.group(2)), 'NOTICE'
        return None

    if tag == 'SYSHOTPLUG.NET':
        if 'internet_fail' in msg:
            return '网络连接 · 外网', '外网连接暂时不可用', 'NOTICE'
        if 'internet_ok' in msg:
            return '网络连接 · 外网', '外网连接已恢复', 'NOTICE'
        return None

    if tag == 'SYSTEMD':
        if 'Failed to start' in msg or 'Failed with result' in msg or 'Main process exited' in msg:
            for key in sorted(SYSTEMD_SERVICE_CN, key=len, reverse=True):
                if key in low:
                    return '系统服务 · 启动异常', '系统服务启动异常：%s' % SYSTEMD_SERVICE_CN[key], 'WARNING'
        return None

    if tag == 'DSYNC':
        if 'dsync_main: dsync start' in msg:
            return '数据同步 · 双盘同步', '双盘数据同步任务开始', 'INFO'
        if 'dsync_main: dsync done' in msg:
            return '数据同步 · 双盘同步', '双盘数据同步任务完成', 'INFO'
        return None

    if tag == 'PYTHON3' and '[hub-restore]' in msg:
        m = re.search(r'boot_restore_finished ok=(\w+) restored_count=(\d+) failed_count=(\d+)', msg)
        if m:
            ok, restored, failed = m.group(1).lower() == 'true', m.group(2), m.group(3)
            if ok and int(failed) == 0:
                return '插件服务 · 开机恢复', '插件市场开机恢复完成：已恢复 %s 个插件' % restored, 'INFO'
            return '插件服务 · 开机恢复', '插件市场开机恢复异常：已恢复 %s 个，失败 %s 个' % (restored, failed), 'WARNING'
        return None
    if tag == 'XIAOMI-PLUGIN-HUB-RESTORE':
        if 'boot-restore completed successfully' in low:
            return '插件服务 · 开机恢复', '插件市场开机恢复完成', 'INFO'
        if 'fail' in low:
            return '插件服务 · 开机恢复', '插件市场开机恢复出现失败', 'WARNING'
        return None

    return None


def _fmt_bytes(value) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ''
    units = ('B', 'KB', 'MB', 'GB', 'TB')
    for unit in units:
        if abs(number) < 1024 or unit == 'TB':
            return ('%d %s' % (number, unit)) if unit == 'B' else ('%.1f %s' % (number, unit))
        number /= 1024.0
    return ''


def _to_epoch(value) -> int:
    if isinstance(value, bool) or value is None:
        return 0
    if isinstance(value, (int, float)):
        number = int(value)
        return number // 1000 if number > 100000000000 else number
    text = str(value).strip()
    if not text:
        return 0
    if text.isdigit():
        number = int(text)
        return number // 1000 if number > 100000000000 else number
    try:
        dt = datetime.datetime.fromisoformat(text.replace('Z', '+00:00'))
        return int(dt.timestamp())
    except ValueError:
        pass
    try:
        return int(time.mktime(time.strptime(text[:19], '%Y-%m-%d %H:%M:%S')))
    except ValueError:
        return _parse_ts(text)


_PLUGIN_NAME_CACHE: dict[str, str] = {}


def _plugin_display(plugin_id: str) -> str:
    key = str(plugin_id or '').strip()
    low = key.lower()
    if low in PLUGIN_NAMES:
        return PLUGIN_NAMES[low]
    if key in _PLUGIN_NAME_CACHE:
        return _PLUGIN_NAME_CACHE[key]
    name = key or '未知插件'
    for candidate in (Path('/data/plugin') / key / 'current' / 'plugin.json',
                      PLUGIN_STATE_ROOT / key / 'plugin.json'):
        try:
            data = json.loads(candidate.read_text(encoding='utf-8'))
            if isinstance(data, dict) and data.get('name'):
                name = str(data['name'])[:40]
                break
        except (OSError, ValueError):
            continue
    _PLUGIN_NAME_CACHE[key] = name
    return name


def _plugin_item(plugin_id, level, summary, raw, ts, key='') -> dict:
    name = _plugin_display(plugin_id)
    return {
        'source': 'plugin-log', 'tier': 'user', 'plugin': plugin_id,
        'pluginName': name, 'tag': 'plugin:' + str(plugin_id),
        'level': level, 'category': '插件日志 · ' + name,
        'summary': summary, 'message': (raw or summary)[:500],
        'time': int(ts or 0), 'count': 1,
        'key': 'PLUGIN:%s:%s' % (plugin_id, key or 'log'),
    }


def _merge_plugin_items(items: list[dict]) -> list[dict]:
    merged: dict[tuple, dict] = {}
    for item in items:
        if not item.get('time'):
            continue
        group = (item.get('plugin'), item.get('level'), item.get('summary'))
        current = merged.get(group)
        if current is None:
            merged[group] = item
        else:
            current['count'] += 1
            if item['time'] >= current['time']:
                current['time'] = item['time']
                current['message'] = item['message']
    return list(merged.values())


def _task_names(plugin_id: str) -> dict:
    path = PLUGIN_STATE_ROOT / plugin_id / 'state' / 'tasks.json'
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    out: dict[str, str] = {}
    items = data
    if isinstance(data, dict):
        items = data.get('tasks', data)
    if isinstance(items, dict):
        for key, value in items.items():
            if isinstance(value, dict):
                name = value.get('name') or value.get('taskName')
                if name:
                    out[str(key)] = str(name)
        items = list(items.values()) if not out else []
    if isinstance(items, list):
        for value in items:
            if not isinstance(value, dict):
                continue
            tid = value.get('id') or value.get('taskId') or value.get('task_id')
            name = value.get('name') or value.get('taskName')
            if tid is not None and name:
                out[str(tid)] = str(name)
    return out


def _translate_nasbackup_op(data: dict, names: dict):
    event = str(data.get('event') or '')
    tid = str(data.get('taskId') or '')
    name = str(data.get('name') or names.get(tid) or ('任务 ' + tid[-6:]))
    ok = data.get('ok', True)
    if event == 'create_task':
        return 'NOTICE', '创建多版本备份任务「%s」' % name
    if event == 'update_task':
        return 'NOTICE', '修改多版本备份任务「%s」' % name
    if event == 'delete_task':
        return 'NOTICE', '删除多版本备份任务「%s」' % name
    if event == 'mkdir_dir':
        return 'NOTICE', '新建文件夹：%s' % (data.get('ref') or '')
    if event == 'delete_version':
        return 'NOTICE', '删除历史版本 %s（任务 %s）' % (data.get('version') or '', name)
    if event == 'verify':
        if ok:
            return 'INFO', '完整性检查通过：%s 个版本、校验 %s 个分块' % (data.get('versions', 0), data.get('checkedChunks', 0))
        errors = data.get('errors') or []
        count = len(errors) if isinstance(errors, list) else (errors or 0)
        return 'WARNING', '完整性检查发现异常：%s 个错误' % count
    if event == 'restore':
        if ok:
            return 'INFO', '还原备份成功：版本 %s，%s 个文件，跳过 %s 个' % (
                data.get('version') or '', data.get('restoredFiles', 0), data.get('skipped', 0))
        return 'WARNING', '还原备份失败（任务 %s，版本 %s）' % (name, data.get('version') or '')
    if event == 'run_task':
        if ok:
            size = _fmt_bytes(data.get('totalSize'))
            extra = ('，数据量 %s' % size) if size else ''
            return 'INFO', '备份任务「%s」执行成功：%s 个文件%s' % (name, data.get('fileCount', 0), extra)
        err = data.get('error') or data.get('message') or ''
        return 'WARNING', '备份任务「%s」执行失败%s' % (name, ('：' + str(err)[:100]) if err else '')
    if event == 'sync_remote':
        if ok:
            return 'INFO', '远程同步完成（任务 %s）' % name
        return 'WARNING', '远程同步失败（任务 %s）' % name
    return ('WARNING' if not ok else 'NOTICE'), '多版本备份操作：%s（任务 %s）' % (event or '未知操作', name)


def _translate_usbbackup_op(data: dict, names: dict):
    kind = str(data.get('kind') or '')
    tid = str(data.get('taskId') or '')
    name = str(data.get('name') or names.get(tid) or ('任务 ' + tid[-6:]))
    ok = data.get('ok', True)
    direction = data.get('direction')
    act = '导出到 USB' if direction == 'export' else ('从 USB 导入' if direction == 'import' else 'USB 备份')
    if kind == 'task_run':
        if ok:
            size = str(data.get('bytesText') or _fmt_bytes(data.get('bytes')) or '')
            return 'INFO', 'USB 备份任务「%s」%s 成功：%s 个文件%s' % (name, act, data.get('files', 0), ('，' + size) if size else '')
        err = data.get('error') or data.get('message') or ''
        return 'WARNING', 'USB 备份任务「%s」%s 失败%s' % (name, act, ('：' + str(err)[:100]) if err else '')
    if kind == 'task_create':
        return 'NOTICE', '创建 USB 备份任务「%s」' % name
    if kind == 'task_update':
        return 'NOTICE', '修改 USB 备份任务「%s」' % name
    if kind == 'task_delete':
        return 'NOTICE', '删除 USB 备份任务「%s」' % name
    if kind == 'mkdir_dir':
        return 'NOTICE', '新建文件夹：%s' % (data.get('ref') or '')
    return ('WARNING' if not ok else 'NOTICE'), 'USB 备份操作：%s（任务 %s）' % (kind or '未知操作', name)


def _translate_storage_op(data: dict):
    action = str(data.get('action') or '')
    ok = bool(data.get('ok', True))
    detail = data.get('detail') if isinstance(data.get('detail'), dict) else {}
    if action == 'move_to_trash':
        moved = detail.get('moved') if isinstance(detail.get('moved'), list) else []
        origin = ''
        if moved and isinstance(moved[0], dict):
            origin = str(moved[0].get('origin') or '')
        return ('NOTICE' if ok else 'WARNING'), '移入回收站 %d 项%s' % (len(moved), ('：' + origin) if origin else '')
    if action == 'restore':
        value = detail.get('restored') if isinstance(detail.get('restored'), list) else detail.get('count')
        count = len(value) if isinstance(value, list) else (value or '')
        return ('NOTICE' if ok else 'WARNING'), ('从回收站还原 %s 项' % count) if count != '' else '从回收站还原文件'
    if action == 'purge':
        value = detail.get('purged') if isinstance(detail.get('purged'), list) else detail.get('count')
        count = len(value) if isinstance(value, list) else (value or '')
        return 'NOTICE', ('永久删除回收站项目 %s 项' % count) if count != '' else '永久删除回收站项目'
    if action == 'delete_file':
        path = detail.get('path') or detail.get('displayPath') or ''
        return 'NOTICE', ('永久删除文件：%s' % path) if path else '永久删除文件'
    if action == 'ignore_group':
        gid = str(detail.get('groupId') or data.get('groupId') or '')[:8]
        return 'NOTICE', ('忽略重复文件分组：%s' % gid) if gid else '忽略重复文件分组'
    if action == 'set_scope':
        return 'NOTICE', '修改重复文件扫描范围'
    if action == 'set_filetypes':
        return 'NOTICE', '修改查重文件类型'
    if action == 'cancel_preview':
        return 'NOTICE', '取消视频预览转码'
    return ('WARNING' if not ok else 'NOTICE'), '存储插件操作：%s%s' % (action or '未知操作', '' if ok else '（失败）')


def _translate_iscsi_audit(data: dict):
    action = str(data.get('action') or '操作')
    summary = str(data.get('summary') or '').strip()
    result = str(data.get('result') or '').strip()
    text = 'iSCSI 服务：%s' % action
    if summary:
        text += '（%s）' % summary
    if result:
        text += '，结果：%s' % result
    failed = any(k in result for k in ('失败', '错误')) or 'fail' in result.lower()
    return ('WARNING' if failed else 'NOTICE'), text


def _translate_engine_line(plugin_id: str, msg: str):
    low = msg.lower()
    if plugin_id == 'storage':
        if 'storage plugin started' in low or 'storage readonly plugin started' in low:
            return 'INFO', '存储与重复文件治理插件已启动'
        m = re.search(r'scan completed for \S+ scope=(\S+)', msg)
        if m:
            return 'INFO', '重复文件扫描完成（范围：%s）' % m.group(1)
        m = re.search(r'ignored duplicate group (\w+) for', msg)
        if m:
            return 'NOTICE', '已忽略重复文件分组：%s' % m.group(1)[:8]
        m = re.search(r'filetypes updated for \S+ presets=([^\s]*) custom=(.*)$', msg)
        if m:
            presets = m.group(1) or '无'
            custom = m.group(2).strip() or '无'
            return 'NOTICE', '已更新查重文件类型（预置：%s；自定义：%s）' % (presets, custom)
        m = re.search(r'proxy transcode failed \w+: (.*)$', msg)
        if m:
            return 'WARNING', '视频预览转码失败：%s' % m.group(1).strip()[:80]
        if 'active proxy transcode cancelled' in low:
            return 'NOTICE', '已取消视频预览转码'
    if plugin_id == 'nasbackup':
        if 'nasbackup plugin started' in low or '多版本备份插件已启动' in msg:
            return 'INFO', '多版本备份插件已启动'
        m = re.search(r'(?:scheduled task triggered|定时任务触发)：?\s*(\w+)', msg)
        if m:
            return 'NOTICE', '定时任务已触发（任务 %s）' % m.group(1)
    if plugin_id == 'usbbackup':
        if 'usbbackup plugin started' in low:
            return 'INFO', 'USB 备份插件已启动'
        m = re.search(r'usb mounted: (\S+)', msg)
        if m:
            return 'NOTICE', '检测到 USB 存储挂载：%s' % m.group(1)
        m = re.search(r'usb baseline initialized: (\S+)', msg)
        if m:
            return 'NOTICE', '已初始化 USB 备份基线：%s' % m.group(1)
    if plugin_id in ('storage', 'nasbackup', 'usbbackup'):
        failed = any(k in low for k in ('failed', 'error', '失败', '异常'))
        return ('WARNING' if failed else 'INFO'), msg[:140]
    # 其他插件的纯文本日志：作为信息归集，不直接升级为告警
    return 'INFO', msg[:140]


def _translate_hub_event(plugin_id: str, event: str, fields: dict):
    target = fields.get('plugin') or ''
    tname = _plugin_display(target) if target else ''
    ver = fields.get('version') or ''

    def ver_change():
        old = fields.get('from_version') or fields.get('old_version') or ''
        new = fields.get('to_version') or fields.get('version') or ''
        return (old + ' → ' + new) if old and new else (new or old)

    if event == 'plugin_install_ok':
        return 'INFO', ('插件安装成功：%s %s' % (tname or target, ver)).strip()
    if event == 'plugin_install_failed':
        return 'WARNING', ('插件安装失败：%s %s' % (tname or target, ver)).strip()
    if event in ('plugin_update_succeeded', 'plugin_update_ok', 'plugin_upgrade_succeeded'):
        return 'INFO', ('插件更新成功：%s %s' % (tname or target, ver_change())).strip()
    if event in ('plugin_update_failed', 'plugin_upgrade_failed'):
        return 'WARNING', ('插件更新失败：%s %s' % (tname or target, ver_change())).strip()
    if event == 'plugin_uninstall_ok':
        return 'NOTICE', ('插件已卸载：%s' % (tname or target)).strip()
    if event == 'hub_update_started':
        return 'NOTICE', ('插件市场更新开始：%s' % ver_change()).strip()
    if event == 'hub_update_succeeded':
        return 'INFO', ('插件市场更新成功：%s' % ver_change()).strip()
    if event == 'hub_update_failed':
        return 'WARNING', '插件市场更新失败'
    if event == 'boot_restore_started':
        return None
    if event == 'boot_restore_finished':
        ok = str(fields.get('ok') or '').lower() == 'true'
        failed = int(fields.get('failed_count') or 0)
        restored = fields.get('restored_count') or '0'
        if ok and failed == 0:
            return 'INFO', '插件市场开机恢复完成：已恢复 %s 个插件' % restored
        return 'WARNING', '插件市场开机恢复异常：已恢复 %s 个，失败 %s 个' % (restored, failed)
    if event == 'http_api_error':
        try:
            status = int(fields.get('status') or 0)
        except ValueError:
            status = 0
        path = fields.get('path') or ''
        code = fields.get('error_code') or ''
        if status >= 500:
            return 'WARNING', '插件接口请求异常（HTTP %s）：%s' % (status, path)
        return 'NOTICE', '插件接口返回提示（HTTP %s%s）%s' % (status, (' · ' + code) if code else '', (': ' + path) if path else '')
    if event == 'http_unhandled_exception':
        method = fields.get('method') or ''
        path = fields.get('path') or ''
        return 'NOTICE', '插件市场接口连接中断（客户端提前断开）：%s %s' % (method, path)
    if event == 'lan_login_ok':
        return 'NOTICE', '网页管理面板登录成功'
    if event == 'lan_login_failed':
        reason = fields.get('reason') or ''
        return 'NOTICE', '网页管理面板登录失败%s' % ('' if not reason else '（%s）' % ('账号或密码错误' if reason == 'INVALID_CREDENTIALS' else reason))
    if event in ('service_started', 'service_stopped'):
        return None
    if event.endswith('_started'):
        return None
    level = 'WARNING' if any(w in event.lower() for w in HUB_FAIL_WORDS) else 'NOTICE'
    text = '插件事件：%s' % event
    if tname or target:
        text += '（%s%s）' % (tname or target, (' ' + ver) if ver else '')
    return level, text


def _collect_jsonl_items(plugin_id: str, path: Path, names: dict) -> list[dict]:
    out = []
    for line in _tail_lines(path, PLUGIN_LOG_TAIL_BYTES, PLUGIN_LOG_MAX_LINES):
        raw = line.strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        ts = _to_epoch(data['time'] if data.get('time') not in (None, '') else data.get('at'))
        if not ts:
            continue
        if plugin_id == 'nasbackup':
            res = _translate_nasbackup_op(data, names)
        elif plugin_id == 'usbbackup':
            res = _translate_usbbackup_op(data, names)
        elif plugin_id == 'storage':
            res = _translate_storage_op(data)
        elif plugin_id == 'iscsi':
            res = _translate_iscsi_audit(data)
        else:
            label = data.get('action') or data.get('event') or data.get('kind') or data.get('message') or '插件记录'
            res = ('WARNING' if data.get('ok') is False else 'INFO'), '插件记录：%s' % label
        if res:
            out.append(_plugin_item(plugin_id, res[0], res[1], raw, ts))
    return out


def _collect_plain_items(plugin_id: str, path: Path, names: dict) -> list[dict]:
    out = []
    for line in _tail_lines(path, PLUGIN_LOG_TAIL_BYTES, PLUGIN_LOG_MAX_LINES):
        raw = line.strip()
        if not raw:
            continue
        if raw.startswith('{'):
            try:
                data = json.loads(raw)
            except ValueError:
                data = None
            if isinstance(data, dict):
                ts = _to_epoch(data['at'] if data.get('at') not in (None, '') else data.get('time'))
                if plugin_id == 'iscsi':
                    res = _translate_iscsi_audit(data)
                elif plugin_id == 'nasbackup':
                    res = _translate_nasbackup_op(data, names)
                elif plugin_id == 'usbbackup':
                    res = _translate_usbbackup_op(data, names)
                elif plugin_id == 'storage':
                    res = _translate_storage_op(data)
                else:
                    label = data.get('action') or data.get('event') or data.get('kind') or data.get('message') or '记录'
                    res = ('WARNING' if data.get('ok') is False else 'INFO'), '插件记录：%s' % label
                if ts and res:
                    out.append(_plugin_item(plugin_id, res[0], res[1], raw, ts))
                continue
        m = PLAIN_TIME_RE.match(raw)
        if not m:
            continue
        ts = _to_epoch(m.group(1))
        msg = m.group(2).strip()
        if not ts or not msg:
            continue
        res = _translate_engine_line(plugin_id, msg)
        if res:
            out.append(_plugin_item(plugin_id, res[0], res[1], raw, ts))
    return out


def _collect_hub_items(plugin_id: str, path: Path) -> list[dict]:
    out = []
    for line in _tail_lines(path, PLUGIN_LOG_TAIL_BYTES, 800):
        raw = line.strip()
        if not raw:
            continue
        m = HUB_LINE_RE.match(raw)
        if not m:
            continue
        ts = _to_epoch(m.group(1))
        if not ts:
            continue
        body = m.group(4)
        fields = dict(re.findall(r'([A-Za-z0-9_]+)=([^\s]+)', body))
        event = fields.get('event')
        if event:
            res = _translate_hub_event(plugin_id, event, fields)
        else:
            low = body.lower()
            if any(w in low for w in HUB_FAIL_WORDS):
                res = ('WARNING', '插件市场日志异常：%s' % body[:120])
            else:
                res = None
        if not res:
            continue
        out.append(_plugin_item(plugin_id, res[0], res[1], raw, ts, key=event or 'log'))
    return out


def _plugin_log_sources() -> list[tuple[str, str, Path]]:
    sources: list[tuple[str, str, Path]] = []
    if PLUGIN_STATE_ROOT.is_dir():
        for pdir in sorted(PLUGIN_STATE_ROOT.glob('*')):
            pid = pdir.name
            if not pdir.is_dir() or pid == 'events':
                continue
            state_dir = pdir / 'state'
            if state_dir.is_dir():
                for f in sorted(state_dir.glob('*.jsonl')):
                    sources.append((pid, 'plain', f))
                for fname in ('engine.log', 'audit.log'):
                    f = state_dir / fname
                    if f.is_file():
                        sources.append((pid, 'plain', f))
            logs_dir = pdir / 'logs'
            if logs_dir.is_dir():
                for f in sorted(logs_dir.glob('*.log'))[:10]:
                    sources.append((pid, 'plain', f))
    if HUB_LOG_DIR.is_dir():
        for f in sorted(HUB_LOG_DIR.glob('*.log')):
            sources.append((f.stem, 'hub', f))
    return sources


def collect_plugin_events(now_ts: int) -> list[dict]:
    items: list[dict] = []
    for plugin_id, kind, path in _plugin_log_sources():
        try:
            if kind == 'hub':
                items.extend(_collect_hub_items(plugin_id, path))
            else:
                names = _task_names(plugin_id) if plugin_id in ('nasbackup', 'usbbackup') else {}
                if path.suffix == '.jsonl':
                    items.extend(_collect_jsonl_items(plugin_id, path, names))
                else:
                    items.extend(_collect_plain_items(plugin_id, path, names))
        except OSError:
            continue
    merged = _merge_plugin_items(items)
    for item in merged:
        item['levelLabel'] = LEVEL_LABELS.get(item.get('level'), item.get('level'))
    return merged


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
    if not isinstance(cfg.get('alertRules'), dict):
        cfg['alertRules'] = {}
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
    if 'alertRules' in data:
        raw_rules = data['alertRules']
        if not isinstance(raw_rules, dict):
            raise ValueError('提醒设置格式不正确')
        allowed_ids = {c['id'] for c in cfg['channels']}
        clean_rules = {}
        for cat, rule in raw_rules.items():
            category = str(cat or '').strip()[:100]
            if not category or not isinstance(rule, dict):
                continue
            selected = rule.get('channels') or []
            if not isinstance(selected, list):
                raise ValueError('提醒渠道需为列表')
            ids_sel = []
            for cid in selected:
                cid_text = str(cid or '').strip()
                if not cid_text or cid_text in ids_sel:
                    continue
                if allowed_ids and cid_text not in allowed_ids:
                    continue
                ids_sel.append(cid_text)
            clean_rules[category] = {
                'enabled': bool(rule.get('enabled')),
                'channels': ids_sel[:20],
            }
            if len(clean_rules) >= 100:
                break
        cfg['alertRules'] = clean_rules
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
    user_grouped: dict[tuple, dict] = {}
    system_grouped: dict[tuple, dict] = {}
    for line in _tail_lines(LOG_FILE):
        m = LOG_RE.match(line)
        if not m:
            continue
        ts_raw, tag, level, message = m.groups()
        upper = level.upper()
        ts = _parse_ts(ts_raw)
        text = message.strip()
        normalized = _normalize(text)

        # 用户看得懂的日志：白名单优先，不受「系统日志最低级别」影响
        user = classify_user_log(tag, text)
        if user:
            category, summary, ulevel = user
            gkey = (tag, ulevel, summary)
            item = user_grouped.get(gkey)
            if item is None:
                user_grouped[gkey] = {
                    'source': 'system-log', 'tier': 'user', 'tag': tag, 'level': ulevel,
                    'category': category, 'summary': summary,
                    'message': text[:500], 'template': normalized[:240],
                    'time': ts, 'timestamp': ts_raw, 'count': 1,
                    'key': 'USER:%s:%s' % (tag, ulevel),
                }
            else:
                item['count'] += 1
                if ts >= item['time']:
                    item['time'] = ts
                    item['timestamp'] = ts_raw
                    item['message'] = text[:500]
            continue

        # 其余系统内部日志：统一降级到「系统日志」，同模板合并计数
        if upper not in LEVELS or _level_rank(upper) < min_rank:
            continue
        effective = upper
        for dtag, keywords in DOWNGRADE_LEVELS.items():
            if tag == dtag and any(k in text for k in keywords):
                effective = 'INFO'
                break
        category, summary = classify(tag, text)
        gkey = (tag, effective, normalized)
        item = system_grouped.get(gkey)
        if item is None:
            system_grouped[gkey] = {
                'source': 'system-log', 'tier': 'system', 'tag': tag, 'level': effective,
                'category': category, 'summary': summary,
                'message': text[:500], 'template': normalized[:240],
                'time': ts, 'timestamp': ts_raw, 'count': 1,
                'key': 'SYS:%s:%s' % (tag, effective),
            }
        else:
            item['count'] += 1
            if ts >= item['time']:
                item['time'] = ts
                item['timestamp'] = ts_raw
                item['message'] = text[:500]
    out = []
    for item in list(user_grouped.values()) + list(system_grouped.values()):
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
        level = 'WARNING' if abnormal else 'INFO'
        mode = str(info['mode'] or '')
        summary = ('硬盘 %s 健康状态异常：%s' % (sn, health or '未知')) if abnormal else ('硬盘 %s 健康检查正常' % sn)
        out.append({
            'source': 'smart', 'tier': 'user', 'tag': 'SMART', 'level': level,
            'levelLabel': LEVEL_LABELS[level],
            'category': '硬盘健康 · 异常' if abnormal else '硬盘健康 · 检查',
            'summary': summary,
            'message': '硬盘 %s 健康状态：%s%s' % (sn, health or '未知', ('（检查方式：%s）' % mode) if mode else ''),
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
        status_key = str(status or '').lower()
        failed = status_key in ('failed', 'fail', 'error', 'cancelled')
        action_cn = TASK_ACTION_CN.get(str(action or '').lower(), str(action or '任务'))
        module_cn = {'filemgr': '文件管理', 'backup': '备份'}.get(str(module or '').lower(), str(module or '任务中心'))
        summary = '%s任务：%s（%s）' % (module_cn, action_cn, _task_status_cn(status))
        out.append({
            'source': 'task', 'tier': 'user', 'tag': str(module or 'task'),
            'level': 'WARNING' if failed else 'INFO',
            'levelLabel': '警告' if failed else '信息',
            'category': '文件任务 · %s' % action_cn,
            'summary': summary,
            'message': '%s（任务 #%s，原始动作：%s，原始状态：%s）' % (summary, tid, action or '', status or ''),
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
        summary = '系统消息 #%s' % eid
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                title = data.get('title') or data.get('name') or data.get('summary')
                content = data.get('content') or data.get('message') or data.get('desc') or ''
                if title:
                    summary = str(title)[:120]
                    if content:
                        text = '%s：%s' % (summary, str(content)[:300])
                elif content:
                    summary = str(content)[:120]
        except (ValueError, TypeError):
            pass
        out.append({
            'source': 'msgcenter', 'tier': 'user', 'tag': 'MSGCENTER', 'level': 'WARNING',
            'levelLabel': '警告', 'category': '系统消息 · 事件',
            'summary': summary,
            'message': text or summary,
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
    with _SCAN_LOCK:
        return _scan_impl(force)


def _scan_impl(force: bool = False) -> dict:
    cfg = read_config()
    now = int(time.time())
    if not force and CACHE_FILE.is_file():
        try:
            cached = json.loads(CACHE_FILE.read_text(encoding='utf-8'))
            if (isinstance(cached, dict) and cached.get('schema') == CACHE_SCHEMA and
                    now - int(cached.get('generatedAt') or 0) < CACHE_TTL):
                cached['cached'] = True
                cached['config'] = public_config()
                return cached
        except (OSError, ValueError):
            pass

    local = time.localtime(now)
    quiet = _in_quiet_hours(local, cfg)
    raw = (collect_log_events(cfg, now) + collect_smart_events(now)
           + collect_msgcenter_events() + collect_task_events()
           + collect_plugin_events(now))
    for item in raw:
        item['levelLabel'] = LEVEL_LABELS.get(item.get('level'), item.get('level'))
        item['muted'] = _muted(item.get('tag', ''), cfg, quiet)
        tier = item.get('tier') or 'system'
        item['tier'] = tier
        active = tier == 'user' and item['level'] in ALERT_LEVELS and not item['muted']
        if active and item.get('source') == 'plugin-log':
            active = now - int(item.get('time') or 0) <= PLUGIN_ALERT_WINDOW
        item['active'] = active

    messages = [e for e in raw if e['tier'] == 'user']
    system_logs = [e for e in raw if e['tier'] == 'system']
    plugin_msgs = [e for e in messages if e.get('source') == 'plugin-log']
    if plugin_msgs:
        by_plugin: dict[str, list] = {}
        for item in plugin_msgs:
            by_plugin.setdefault(str(item.get('plugin') or ''), []).append(item)
        keep_ids = set()
        for group in by_plugin.values():
            group.sort(key=lambda x: (bool(x.get('active')), x.get('time') or 0), reverse=True)
            keep_ids.update(id(x) for x in group[:PLUGIN_LOG_PER_SOURCE])
        plugin_msgs = [e for e in plugin_msgs if id(e) in keep_ids]
    if len(plugin_msgs) > PLUGIN_LOG_LIMIT:
        plugin_msgs.sort(key=lambda x: (bool(x.get('active')), x.get('time') or 0), reverse=True)
        plugin_msgs = plugin_msgs[:PLUGIN_LOG_LIMIT]
    if len(plugin_msgs) < sum(1 for e in messages if e.get('source') == 'plugin-log'):
        keep = {id(x) for x in plugin_msgs}
        messages = [e for e in messages if e.get('source') != 'plugin-log' or id(e) in keep]
    messages.sort(key=lambda x: (x.get('time') or 0, _level_rank(x.get('level'))), reverse=True)
    system_logs.sort(key=lambda x: (x.get('time') or 0, _level_rank(x.get('level'))), reverse=True)
    messages = messages[:MESSAGE_LIMIT]
    system_logs = system_logs[:SYSTEM_LOG_LIMIT]
    active = [e for e in messages if e['active']]
    by_level = {}
    by_source = {}
    by_category = {}
    for e in messages:
        by_level[e['levelLabel']] = by_level.get(e['levelLabel'], 0) + 1
        by_source[e['source']] = by_source.get(e['source'], 0) + 1
        cat = e.get('category') or '其他事件'
        by_category[cat] = by_category.get(cat, 0) + 1
    sys_by_category = {}
    for e in system_logs:
        cat = e.get('category') or '其他系统事件'
        sys_by_category[cat] = sys_by_category.get(cat, 0) + 1
    has_plugin_logs = any((PLUGIN_STATE_ROOT / p / 'state').is_dir() for p in ('storage', 'nasbackup', 'usbbackup', 'iscsi')) or HUB_LOG_DIR.is_dir()

    result = {
        'ok': True, 'version': VERSION, 'schema': CACHE_SCHEMA,
        'generatedAt': now, 'cached': False,
        'config': public_config(), 'quietNow': quiet,
        'summary': {
            'active': len(active), 'messages': len(messages), 'total': len(messages),
            'muted': sum(1 for e in messages if e['muted']),
            'byLevel': by_level, 'bySource': by_source, 'byCategory': by_category,
            'system': {
                'templates': len(system_logs),
                'occurrences': sum(int(e.get('count') or 1) for e in system_logs),
                'byCategory': sys_by_category,
            },
            'network': collect_network_status(),
            'sources': {
                'log': LOG_FILE.is_file(), 'smart': SMART_DB.is_file(),
                'task': TASK_DB.is_file(), 'msgcenter': EVENT_DB.is_file(),
                'plugin': has_plugin_logs,
            },
        },
        'events': messages,
        'systemLogs': system_logs,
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
                            ('tag', 'category', 'summary', 'message', 'levelLabel', 'template', 'pluginName'))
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


def _build_alert_content(channel: dict, event: dict) -> tuple[str, str]:
    category = str(event.get('category') or '消息提醒')
    summary = str(event.get('summary') or category)
    level = str(event.get('levelLabel') or event.get('level') or '提示')
    source = str(event.get('pluginName') or '')
    if not source:
        src = event.get('source')
        source = {'system-log': '系统日志', 'plugin-log': '插件日志', 'smart': '硬盘健康',
                  'task': '文件任务', 'msgcenter': '消息中心'}.get(src, str(src or ''))
    ts = int(event.get('time') or time.time())
    when = datetime.datetime.fromtimestamp(ts).strftime('%Y-%m-%d %H:%M:%S')
    title = ('【小米 NAS】%s：%s' % (category, summary))[:120]
    raw = str(event.get('message') or '').strip()
    if channel['type'] == 'pushplus':
        lines = ['### %s' % summary,
                 '- 分类：%s' % category,
                 '- 级别：%s' % level,
                 '- 来源：%s' % (source or '系统'),
                 '- 时间：%s' % when]
        if raw and raw != summary:
            lines.append('- 原始记录：%s' % raw[:200])
        content = '\n'.join(lines)
    else:
        content = '【%s】%s\n级别：%s\n来源：%s\n时间：%s' % (category, summary, level, source or '系统', when)
        if raw and raw != summary:
            content += '\n原始记录：%s' % raw[:200]
    return title, content


def send_alert(channel: dict, event: dict) -> dict:
    norm = _normalize_channel(channel)
    if not norm['enabled']:
        raise ValueError('通知渠道未启用')
    title, content = _build_alert_content(norm, event)
    if norm['type'] == 'pushplus':
        payload = {
            'token': norm['token'], 'title': title, 'content': content,
            'template': norm['template'], 'channel': norm['channel'],
        }
        if norm['topic']:
            payload['topic'] = norm['topic']
        status, text = _post_json('https://www.pushplus.plus/send', payload)
        try:
            resp = json.loads(text)
        except ValueError:
            raise ValueError('PushPlus 返回格式异常：%s' % text[:120])
        if resp.get('code') != 200:
            raise ValueError('PushPlus 返回错误：%s' % (resp.get('msg') or text[:120]))
        log('pushplus alert ok channel=%s' % norm['id'])
        return {'ok': True, 'channel': norm['id'], 'status': status}
    payload = {
        'title': title, 'text': content, 'content': content,
        'channel': norm['name'], 'category': event.get('category') or '',
        'level': event.get('level') or '', 'summary': event.get('summary') or '',
        'source': event.get('pluginName') or event.get('tag') or '',
        'time': int(event.get('time') or time.time()), 'version': VERSION,
    }
    status, _ = _post_json(norm['url'], payload)
    log('webhook alert ok channel=%s status=%s' % (norm['id'], status))
    return {'ok': True, 'channel': norm['id'], 'status': status}


def _event_fingerprint(event: dict) -> str:
    raw = '|'.join(str(event.get(k) or '') for k in
                   ('key', 'category', 'summary', 'time', 'plugin', 'level'))
    return hashlib.sha1(raw.encode('utf-8')).hexdigest()


def _load_notify_state() -> dict:
    try:
        raw = json.loads(NOTIFY_STATE_FILE.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    sent = raw.get('sent') if isinstance(raw.get('sent'), dict) else {}
    return {'seeded': bool(raw.get('seeded')), 'sent': sent}


def _save_notify_state(state: dict) -> None:
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        NOTIFY_STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    except OSError:
        pass


def dispatch_alerts() -> dict:
    """按提醒设置把新出现的活跃告警推送到所选渠道；首次运行只建立基线，不补发历史告警。"""
    cfg = read_config()
    rules = cfg.get('alertRules') if isinstance(cfg.get('alertRules'), dict) else {}
    channels = {c['id']: c for c in cfg.get('channels', []) if c.get('enabled')}
    enabled_rules = {cat: r for cat, r in rules.items() if isinstance(r, dict) and r.get('enabled')}
    if not enabled_rules or not channels:
        return {'ok': True, 'sent': 0, 'seeded': False, 'reason': 'no_rules_or_channels'}
    now = int(time.time())
    result = scan(False)
    active = [e for e in result.get('events', []) if e.get('active')]
    with _DISPATCH_LOCK:
        state = _load_notify_state()
        sent = state['sent']
        if not state.get('seeded'):
            for e in active:
                sent[_event_fingerprint(e)] = now
            state['seeded'] = True
            _save_notify_state(state)
            log('notify baseline seeded active=%d' % len(active))
            return {'ok': True, 'sent': 0, 'seeded': True, 'baseline': len(active)}
        sent_count = 0
        errors = []
        for e in active:
            category = e.get('category') or ''
            rule = enabled_rules.get(category)
            if not rule:
                continue
            targets = [channels[cid] for cid in (rule.get('channels') or []) if cid in channels]
            if not targets:
                continue
            fp = _event_fingerprint(e)
            if fp in sent:
                continue
            ok_any = False
            for channel in targets[:10]:
                try:
                    send_alert(channel, e)
                    ok_any = True
                    log('alert sent channel=%s category=%s' % (channel['id'], category))
                except Exception as exc:
                    errors.append('%s: %s' % (channel.get('name') or channel.get('id'), exc))
                    log('alert send failed channel=%s: %s' % (channel['id'], exc))
            sent[fp] = now
            if ok_any:
                sent_count += 1
        cutoff = now - 7 * 86400
        for key in list(sent):
            try:
                if int(sent[key]) < cutoff:
                    sent.pop(key, None)
            except (TypeError, ValueError):
                sent.pop(key, None)
        _save_notify_state(state)
        return {'ok': True, 'sent': sent_count, 'errors': errors[:10]}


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
