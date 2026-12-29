"""USB备份 —— 类群晖 USB Copy 的 USB 导入/导出、多版本与轮换引擎（GPL-3.0-or-later）。

设计约束：
1. 不改动系统 udev / syshotplug / 挂载配置，仅通过 /proc/mounts 发现系统已挂载的 USB 设备；
2. 一切读写路径严格限定在机主数据目录 /home/<owner>/pool0/data/ 与当前 USB 挂载点内；
3. 复制由系统自带 rsync 完成，删除源与旧版本轮换必须经显式校验，全程写审计日志；
4. 后台线程串行执行任务，热插拔与定时触发共用同一执行队列，避免并发写同一块 U 盘。
"""
from __future__ import annotations

import datetime
import json
import os
import re
import select
import shutil
import subprocess
import threading
import time
from pathlib import Path

VERSION = '1.0.10'
BASE = Path('/data/backup/plugins/usbbackup')
STATE = BASE / 'state'
TASKS_FILE = STATE / 'tasks.json'
OPS_FILE = STATE / 'operations.jsonl'
RUNTIME_FILE = STATE / 'runtime.json'
SEEN_FILE = STATE / 'usb-seen.json'
USER_RE = re.compile(r'^u\d+$')
USB_LABEL_RE = re.compile(r'^[A-Za-z0-9_\-\u4e00-\u9fff .]{1,64}$')
VERSION_DIR_RE = re.compile(r'^(.+)-(\d{17})\.usbbackup$')
PROGRESS_LINE_RE = re.compile(
    r'^\s*([\d,]+)\s+(\d+)%\s+([\d.]+[KMGTP]?i?B/s)\s+(\d+:\d+:\d+)(?:\s+\(xfr#(\d+)[^)]*\))?',
    re.IGNORECASE,
)

MODES = ('versioned', 'mirror', 'incremental')
DIRECTIONS = ('import', 'export')
TRIGGERS = ('manual', 'on_insert', 'scheduled')
CONFLICTS = ('skip', 'overwrite', 'rename')

_lock = threading.RLock()
_exec_lock = threading.Lock()
_watcher = None
_owner = ''
_runtime = {'running': False, 'taskId': '', 'name': '', 'startedAt': 0, 'stage': ''}


def log(msg: str) -> None:
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        with (STATE / 'engine.log').open('a', encoding='utf-8') as handle:
            handle.write('%s %s\n' % (datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'), msg))
    except OSError:
        pass


def set_owner(owner: str) -> None:
    global _owner, _watcher
    if not USER_RE.fullmatch(owner or ''):
        raise ValueError('无法确认机主身份')
    _owner = owner
    STATE.mkdir(parents=True, exist_ok=True)
    if _watcher is None:
        _watcher = threading.Thread(target=_daemon_loop, name='usbbackup-daemon', daemon=True)
        _watcher.start()


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(text, encoding='utf-8')
    os.replace(tmp, path)


def _read_json(path: Path, default):
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default


def _save_runtime() -> None:
    try:
        _atomic_write(RUNTIME_FILE, json.dumps(_runtime, ensure_ascii=False))
    except OSError:
        pass


def default_root(owner: str) -> Path:
    return Path('/home/%s/pool0/data' % owner)


def run(cmd, timeout=1800):
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, encoding='utf-8', errors='replace',
                              timeout=timeout, check=False)
        return proc.returncode, proc.stdout or ''
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, str(exc)


def run_stream(cmd, timeout=7200, on_line=None):
    """流式读取 rsync 输出，按 \\r / \\n 切分并回调实时进度行。"""
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                bufsize=0)
    except OSError as exc:
        return 127, str(exc)
    fd = proc.stdout.fileno()
    chunks, buf = [], ''
    started, last_emit = time.time(), 0.0
    try:
        while True:
            ready, _, _ = select.select([fd], [], [], 0.5)
            if ready:
                try:
                    piece = os.read(fd, 65536)
                except OSError:
                    piece = b''
                if not piece:
                    break
                buf += piece.decode('utf-8', 'replace')
                while True:
                    positions = [p for p in (buf.find('\r'), buf.find('\n')) if p >= 0]
                    if not positions:
                        break
                    idx = min(positions)
                    line, buf = buf[:idx], buf[idx + 1:]
                    chunks.append(line)
                    if on_line:
                        on_line(line)
                now = time.time()
                if on_line and now - last_emit >= 0.5:
                    on_line('')
                    last_emit = now
            else:
                if proc.poll() is not None:
                    try:
                        rest = proc.stdout.read()
                        if rest:
                            chunks.append(rest.decode('utf-8', 'replace'))
                    except OSError:
                        pass
                    break
                if time.time() - started > timeout:
                    proc.kill()
                    chunks.append('执行超时')
                    break
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
        if buf:
            chunks.append(buf)
        return proc.returncode, '\n'.join(chunks)
    finally:
        try:
            proc.stdout.close()
        except OSError:
            pass


def _fmt_size(num) -> str:
    try:
        val = float(num or 0)
    except (TypeError, ValueError):
        return '0 B'
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if val < 1024 or unit == 'TB':
            return ('%.0f %s' if val < 10 else '%.1f %s') % (val, unit)
        val /= 1024
    return '0 B'


def _fmt_time(ts) -> str:
    try:
        return datetime.datetime.fromtimestamp(float(ts)).strftime('%Y-%m-%d %H:%M:%S')
    except (TypeError, ValueError, OSError):
        return ''


def usb_mounts() -> list:
    """只把系统挂载在 /mnt 下、来自 /dev/sdX 的可移动块设备视为 USB 盘。"""
    mounts = []
    seen = set()
    try:
        lines = Path('/proc/mounts').read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return []
    for line in lines:
        parts = line.split()
        if len(parts) < 3:
            continue
        dev, mnt, fstype = parts[0], parts[1], parts[2]
        if not dev.startswith('/dev/sd'):
            continue
        if not (mnt == '/mnt' or mnt.startswith('/mnt/')):
            continue
        if mnt in seen or any(chr(c) in mnt for c in (0,)):
            continue
        seen.add(mnt)
        label = ''
        rc, out = run(['blkid', '-o', 'value', '-s', 'LABEL', dev], timeout=8)
        if rc == 0:
            label = out.strip().splitlines()[0] if out.strip() else ''
        size = used = avail = 0
        rc, out = run(['df', '-k', mnt], timeout=8)
        if rc == 0:
            for row in out.splitlines()[1:]:
                cols = row.split()
                if len(cols) >= 5 and cols[0].startswith('/dev/'):
                    try:
                        size, used, avail = int(cols[1]) * 1024, int(cols[2]) * 1024, int(cols[3]) * 1024
                    except ValueError:
                        pass
                    break
        mounts.append({
            'device': dev, 'mountpoint': mnt, 'fstype': fstype, 'label': label,
            'sizeBytes': size, 'usedBytes': used, 'availBytes': avail,
            'size': _fmt_size(size), 'used': _fmt_size(used), 'avail': _fmt_size(avail),
            'percent': round(used * 100 / size, 1) if size else 0,
        })
    return mounts


def allow_roots(owner: str) -> list:
    roots = [default_root(owner).resolve(strict=False)]
    for item in usb_mounts():
        p = Path(item['mountpoint'])
        if p.is_dir():
            roots.append(p.resolve(strict=False))
    return roots


def _pick_usb_mount(label: str = '') -> dict:
    mounts = usb_mounts()
    if label:
        for m in mounts:
            if m['label'] == label:
                return m
        raise ValueError('未找到卷标为「%s」的 USB 设备' % label)
    if not mounts:
        raise ValueError('当前未检测到已挂载的 USB 设备')
    return mounts[0]


def resolve_ref(owner: str, ref: str, usb_label: str = '') -> tuple:
    """把任务里保存的路径引用解析成绝对路径与显示文本。

    以 'USB:' 开头表示相对 USB 挂载根；其余表示相对机主数据目录。
    """
    text = str(ref or '').strip()
    if not text:
        raise ValueError('路径不能为空')
    is_usb = text.upper().startswith('USB:')
    if is_usb:
        sub = text[4:].lstrip('/')
        base = Path(_pick_usb_mount(usb_label)['mountpoint']).resolve(strict=False)
        full = (base / sub).resolve(strict=False)
        roots = [base]
    else:
        base = default_root(owner).resolve(strict=False)
        full = (base / text.lstrip('/')).resolve(strict=False)
        roots = [base]
    if not any(full == r or r in full.parents for r in roots):
        raise ValueError('路径超出允许范围')
    return full, text


def browse_dir(owner: str, ref: str = '', mountpoint: str = '') -> dict:
    """逐层浏览目录，只返回当前层真实子目录。"""
    if ref.upper().startswith('USB:'):
        sub = ref[4:].lstrip('/')
        try:
            chosen = next(m for m in usb_mounts() if m['mountpoint'] == mountpoint) if mountpoint else _pick_usb_mount()
        except (StopIteration, ValueError):
            return {'ok': True, 'ref': 'USB:', 'path': 'USB:', 'entries': [], 'error': '当前未检测到 USB 设备'}
        base = Path(chosen['mountpoint']).resolve(strict=False)
        current = (base / sub).resolve(strict=False)
        prefix = 'USB:'
        roots = [base]
    else:
        base = default_root(owner).resolve(strict=False)
        current = (base / ref.strip().lstrip('/')).resolve(strict=False)
        prefix = ''
        roots = [base]
    if not any(current == r or r in current.parents for r in roots):
        return {'ok': True, 'ref': ref, 'path': ref, 'entries': [], 'error': '目录超出允许范围'}
    if not current.is_dir():
        return {'ok': True, 'ref': ref, 'path': ref, 'entries': [], 'error': '目录不存在'}
    rel = '' if current == base else str(current)[len(str(base)) + 1:].replace(os.sep, '/')
    show = prefix + rel
    entries = []
    try:
        for item in sorted(current.iterdir(), key=lambda p: p.name.lower()):
            if item.name.startswith('.') or item.is_symlink() or not item.is_dir():
                continue
            child_rel = (rel + '/' + item.name) if rel else item.name
            entries.append({'name': item.name, 'ref': prefix + child_rel})
    except OSError:
        pass
    return {'ok': True, 'ref': show, 'path': show, 'entries': entries, 'error': ''}


def mkdir_dir(owner: str, ref: str = '', mountpoint: str = '', name: str = '') -> dict:
    """在当前浏览层新建文件夹；限定在机主数据目录或当前 USB 挂载点内。"""
    name = str(name or '').strip()
    if not name or len(name) > 255 or name in ('.', '..') or name.startswith('.'):
        raise ValueError('文件夹名称无效（1-255 字符，不能以 . 开头）')
    if any(ch in name for ch in '/\\:*?"<>|\x00') or name != name.strip():
        raise ValueError('文件夹名称不能包含 / \\ : * ? " < > | 或首尾空格')
    text = str(ref or '')
    if text.upper().startswith('USB:'):
        sub = text[4:].lstrip('/')
        try:
            chosen = next(m for m in usb_mounts() if m['mountpoint'] == mountpoint) if mountpoint else _pick_usb_mount()
        except (StopIteration, ValueError):
            raise ValueError('当前未检测到 USB 设备')
        base = Path(chosen['mountpoint']).resolve(strict=False)
        current = (base / sub).resolve(strict=False)
        prefix = 'USB:'
        roots = [base]
    else:
        base = default_root(owner).resolve(strict=False)
        current = (base / text.strip().lstrip('/')).resolve(strict=False)
        prefix = ''
        roots = [base]
    if not any(current == r or r in current.parents for r in roots):
        raise ValueError('目录超出允许范围')
    if not current.is_dir():
        raise ValueError('目录不存在')
    rel = '' if current == base else str(current)[len(str(base)) + 1:].replace(os.sep, '/')
    cur = base
    for part in (rel.split('/') if rel else []):
        cur = cur / part
        if cur.is_symlink():
            raise ValueError('路径包含符号链接，已拒绝创建')
    target = current / name
    if target.exists() or target.is_symlink():
        raise ValueError('同名文件夹已存在')
    try:
        target.mkdir(mode=0o775)
        st = base.stat()
        try:
            os.chown(str(target), st.st_uid, st.st_gid)
        except OSError:
            pass
    except OSError as exc:
        raise ValueError('创建失败：%s' % str(exc)[:120])
    created = (rel + '/' + name) if rel else name
    audit(owner, {'kind': 'mkdir_dir', 'ref': prefix + created})
    return {'ok': True, 'ref': prefix + created, 'message': '已创建文件夹 ' + name}


def _infer_direction(source: str, target: str) -> str:
    """根据源/目标的 USB: 前缀推断唯一合法的备份方向。"""
    src_usb = str(source or '').upper().startswith('USB:')
    dst_usb = str(target or '').upper().startswith('USB:')
    if src_usb and not dst_usb:
        return 'import'
    if dst_usb and not src_usb:
        return 'export'
    return ''


def load_tasks() -> list:
    with _lock:
        data = _read_json(TASKS_FILE, [])
        tasks = data if isinstance(data, list) else []
    changed = False
    for task in tasks:
        if not isinstance(task, dict):
            continue
        expected = _infer_direction(task.get('source'), task.get('target'))
        if expected and task.get('direction') != expected:
            task['direction'] = expected
            changed = True
    if changed:
        save_tasks(tasks)
    return tasks


def save_tasks(tasks: list) -> list:
    with _lock:
        _atomic_write(TASKS_FILE, json.dumps(tasks, ensure_ascii=False, indent=2))
        return tasks


def _task_id() -> str:
    return 't' + datetime.datetime.now().strftime('%Y%m%d%H%M%S') + str(os.getpid() % 100)


def normalize_task(data: dict, old: dict = None) -> dict:
    base = dict(old or {})
    for key in ('id', 'createdAt', 'lastRunAt', 'lastStatus', 'lastRunDate'):
        if key in base:
            data.setdefault(key, base[key])
    task = {
        'id': str(data.get('id') or _task_id()),
        'name': str(data.get('name') or '未命名任务').strip()[:60],
        'enabled': bool(data.get('enabled', True)),
        'direction': str(data.get('direction') or 'import'),
        'mode': str(data.get('mode') or 'versioned'),
        'source': str(data.get('source') or '').strip(),
        'target': str(data.get('target') or '').strip(),
        'trigger': str(data.get('trigger') or 'manual'),
        'usbLabel': str(data.get('usbLabel') or '').strip()[:64],
        'schedule': {
            'type': str((data.get('schedule') or {}).get('type') or 'daily'),
            'hour': max(0, min(23, int((data.get('schedule') or {}).get('hour') or 2))),
            'minute': max(0, min(59, int((data.get('schedule') or {}).get('minute') or 0))),
            'weekday': max(0, min(6, int((data.get('schedule') or {}).get('weekday') or 1))),
        },
        'filters': {
            'includeExts': str((data.get('filters') or {}).get('includeExts') or '').strip(),
            'excludeExts': str((data.get('filters') or {}).get('excludeExts') or '').strip(),
            'minSizeMB': max(0, int((data.get('filters') or {}).get('minSizeMB') or 0)),
            'maxSizeMB': max(0, int((data.get('filters') or {}).get('maxSizeMB') or 0)),
            'includeHidden': bool((data.get('filters') or {}).get('includeHidden')),
        },
        'conflict': str(data.get('conflict') or 'skip'),
        'keepVersions': max(1, min(99, int(data.get('keepVersions') or 5))),
        'smartRecycle': bool(data.get('smartRecycle', True)),
        'deleteSource': bool(data.get('deleteSource', False)),
        'lastRunAt': int(data.get('lastRunAt') or 0),
        'lastStatus': str(data.get('lastStatus') or ''),
        'lastRunDate': str(data.get('lastRunDate') or ''),
        'createdAt': int(data.get('createdAt') or time.time()),
    }
    if task['direction'] not in DIRECTIONS:
        raise ValueError('方向无效')
    if task['mode'] not in MODES:
        raise ValueError('备份模式无效')
    if task['trigger'] not in TRIGGERS:
        raise ValueError('触发方式无效')
    if task['conflict'] not in CONFLICTS:
        raise ValueError('冲突策略无效')
    if not task['source'] or not task['target']:
        raise ValueError('请填写源目录和目标目录')
    expected = _infer_direction(task['source'], task['target'])
    if not expected:
        raise ValueError('源目录与目标目录必须一端在 USB 设备、另一端在 NAS 数据目录，且不可同侧')
    if task['direction'] != expected:
        name = 'USB → NAS（导入）' if expected == 'import' else 'NAS → USB（导出）'
        raise ValueError('备份方向与所选目录不一致，当前目录对应「' + name + '」，请重新确认方向')
    if task['usbLabel'] and not USB_LABEL_RE.fullmatch(task['usbLabel']):
        raise ValueError('USB 卷标包含非法字符')
    if task['deleteSource'] and (task['direction'] != 'import' or task['mode'] == 'versioned'):
        raise ValueError('复制后删除源仅支持「USB 导入 + 增量/镜像」模式')
    return task


def create_task(owner: str, data: dict) -> dict:
    task = normalize_task(data)
    tasks = load_tasks()
    tasks.insert(0, task)
    save_tasks(tasks)
    audit(owner, {'kind': 'task_create', 'taskId': task['id'], 'name': task['name']})
    return task


def update_task(owner: str, task_id: str, data: dict) -> dict:
    tasks = load_tasks()
    for i, old in enumerate(tasks):
        if old['id'] == task_id:
            merged = dict(old)
            merged.update(data)
            task = normalize_task(merged, old)
            tasks[i] = task
            save_tasks(tasks)
            audit(owner, {'kind': 'task_update', 'taskId': task['id'], 'name': task['name']})
            return task
    raise KeyError('任务不存在')


def delete_task(owner: str, task_id: str) -> dict:
    tasks = load_tasks()
    left = [t for t in tasks if t['id'] != task_id]
    if len(left) == len(tasks):
        raise KeyError('任务不存在')
    save_tasks(left)
    audit(owner, {'kind': 'task_delete', 'taskId': task_id})
    return {'ok': True, 'id': task_id}


def audit(owner: str, entry: dict) -> None:
    row = {'time': int(time.time()), 'at': _fmt_time(time.time()), **entry}
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        with OPS_FILE.open('a', encoding='utf-8') as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + '\n')
        lines = OPS_FILE.read_text(encoding='utf-8').splitlines()
        if len(lines) > 500:
            _atomic_write(OPS_FILE, '\n'.join(lines[-500:]) + '\n')
    except OSError:
        pass


def operations(limit: int = 60) -> list:
    if not OPS_FILE.is_file():
        return []
    try:
        lines = OPS_FILE.read_text(encoding='utf-8').splitlines()[-max(1, min(limit, 300)):]
        rows = [json.loads(line) for line in lines if line.strip()]
        rows.reverse()
        return rows
    except (OSError, ValueError):
        return []


def _ext_list(text: str) -> list:
    out = []
    for part in re.split(r'[;,，；\s]+', str(text or '')):
        ext = part.strip().lstrip('*.').lower()
        if ext and re.fullmatch(r'[a-z0-9]{1,12}', ext):
            out.append(ext)
    return out


def _rsync_cmd(src: Path, dst: Path, task: dict, stamp: str, link_dest: str = '') -> list:
    filters = task['filters']
    cmd = ['rsync', '-a', '--no-inc-recursive', '--stats', '--info=progress2']
    if not filters.get('includeHidden'):
        cmd.append('--exclude=.*')
    inc = _ext_list(filters.get('includeExts'))
    exc = _ext_list(filters.get('excludeExts'))
    if inc:
        cmd.append('--include=*/')
        cmd.extend('--include=*.' + e for e in inc)
        cmd.append('--exclude=*')
    cmd.extend('--exclude=*.' + e for e in exc)
    if filters.get('minSizeMB'):
        cmd.append('--min-size=%d' % (int(filters['minSizeMB']) * 1024 * 1024))
    if filters.get('maxSizeMB'):
        cmd.append('--max-size=%d' % (int(filters['maxSizeMB']) * 1024 * 1024))
    if task['mode'] == 'versioned':
        if link_dest:
            cmd.append('--link-dest=' + link_dest)
        return cmd + [str(src) + '/', str(dst) + '/']
    if task['conflict'] == 'skip':
        cmd.append('--ignore-existing')
    elif task['conflict'] == 'rename':
        cmd.extend(['-b', '--suffix=.bak-%s' % stamp])
    if task['mode'] == 'mirror':
        cmd.append('--delete')
    return cmd + [str(src) + '/', str(dst) + '/']


def _parse_num_bytes(text: str) -> int:
    """解析 '20,971,520 bytes' 或 '14.00G bytes' 等 rsync 字节表达。"""
    m = re.search(r'([\d,]+(?:\.\d+)?)\s*([KMGTP]?i?)?B?\b', str(text or ''), re.IGNORECASE)
    if not m:
        return 0
    try:
        val = float(m.group(1).replace(',', ''))
    except ValueError:
        return 0
    unit = (m.group(2) or '').upper().rstrip('I')
    mult = {'': 1, 'K': 1024, 'M': 1024 ** 2, 'G': 1024 ** 3,
            'T': 1024 ** 4, 'P': 1024 ** 5}.get(unit, 1)
    return int(val * mult)


def _parse_stats(text: str) -> dict:
    stats = {'files': 0, 'bytes': 0, 'regular': 0}
    for line in text.splitlines():
        line = line.strip()
        if line.startswith('Number of files:'):
            m = re.search(r'\(reg:\s*([\d,]+)', line)
            if m:
                try:
                    stats['regular'] = int(m.group(1).replace(',', ''))
                except ValueError:
                    pass
        elif line.startswith('Number of regular files:'):
            try:
                stats['regular'] = int(line.split(':', 1)[1].split('(', 1)[0].strip().replace(',', ''))
            except ValueError:
                pass
        elif line.startswith('Number of regular files transferred:'):
            try:
                stats['files'] = int(line.split(':', 1)[1].strip().replace(',', ''))
            except ValueError:
                pass
        elif line.startswith('Total transferred file size:'):
            stats['bytes'] = _parse_num_bytes(line.split(':', 1)[1])
    return stats


def _scan_source(src: Path, filters: dict) -> tuple:
    """按与 rsync 相同的过滤规则预扫描源目录，得到待传输文件数与总字节数。"""
    inc = _ext_list(filters.get('includeExts'))
    exc = _ext_list(filters.get('excludeExts'))
    hidden = bool(filters.get('includeHidden'))
    min_size = int(filters.get('minSizeMB') or 0) * 1024 * 1024
    max_size = int(filters.get('maxSizeMB') or 0) * 1024 * 1024
    count, total = 0, 0
    try:
        for root, dirs, files in os.walk(src):
            if not hidden:
                dirs[:] = [d for d in dirs if not d.startswith('.')]
            for name in files:
                if not hidden and name.startswith('.'):
                    continue
                ext = name.rsplit('.', 1)[-1].lower() if '.' in name else ''
                if inc and ext not in inc:
                    continue
                if exc and ext in exc:
                    continue
                try:
                    size = (Path(root) / name).stat().st_size
                except OSError:
                    continue
                if min_size and size < min_size:
                    continue
                if max_size and size > max_size:
                    continue
                count += 1
                total += size
    except OSError:
        pass
    return count, total


def _version_time(stamp: str, fallback: Path) -> float:
    """从版本目录名中的 17 位时间戳解析备份时间，避免受源目录 mtime 影响。"""
    try:
        return datetime.datetime.strptime(stamp[:14], '%Y%m%d%H%M%S').timestamp()
    except ValueError:
        try:
            return fallback.stat().st_mtime
        except OSError:
            return 0.0


def _latest_version_dir(base: Path, slug: str) -> Path | None:
    """返回同任务最近一次成功的多版本目录，用作硬链接去重基准。"""
    entries = []
    try:
        for item in base.iterdir():
            m = VERSION_DIR_RE.fullmatch(item.name)
            if m and m.group(1) == slug and item.is_dir() and any(item.iterdir()):
                entries.append((m.group(2), item))
    except OSError:
        return None
    entries.sort(key=lambda x: x[0], reverse=True)
    return entries[0][1] if entries else None


def _hardlink_supported(folder: Path) -> bool:
    """在目标目录内实测硬链接能力，兼容 exFAT / FAT32 等不支持的文件系统。"""
    a = folder / '.hl-probe-a'
    b = folder / '.hl-probe-b'
    try:
        a.write_bytes(b'x')
        os.link(a, b)
        return True
    except OSError:
        return False
    finally:
        b.unlink(missing_ok=True)
        a.unlink(missing_ok=True)


def _prune_versions(base: Path, slug: str, keep: int, smart: bool) -> list:
    entries = []
    try:
        for item in base.iterdir():
            m = VERSION_DIR_RE.fullmatch(item.name)
            if m and m.group(1) == slug and item.is_dir():
                entries.append((m.group(2), item))
    except OSError:
        return []
    entries.sort(key=lambda x: x[0], reverse=True)
    if not entries:
        return []
    if not smart:
        selected = {str(p) for _, p in entries[:keep]}
    else:
        now = time.time()
        keep_set, by_day, by_week = set(), {}, {}
        for stamp, p in entries:
            mtime = _version_time(stamp, p)
            age_days = (now - mtime) / 86400.0
            if age_days <= 7:
                keep_set.add(str(p))
            elif age_days <= 30:
                day = time.strftime('%Y-%m-%d', time.localtime(mtime))
                by_day.setdefault(day, str(p))
            else:
                week = time.strftime('%Y-GW%W', time.localtime(mtime))
                by_week.setdefault(week, str(p))
        chosen = keep_set | set(by_day.values()) | set(by_week.values())
        selected = {str(p) for _, p in entries if str(p) in chosen}
        # 分级保留仍受最大份数约束，超出时淘汰最旧的
        ordered = [str(p) for _, p in entries if str(p) in selected]
        selected = set(ordered[:max(keep, 1)])
    removed = []
    for _, p in entries:
        if str(p) not in selected:
            try:
                shutil.rmtree(p)
                removed.append(p.name)
            except OSError as exc:
                log('prune failed %s: %s' % (p, exc))
    return removed


def _delete_verified_sources(src: Path, dst: Path, include_hidden: bool) -> tuple:
    """仅当目标存在同名且大小一致的文件时才删除源文件。"""
    deleted, skipped = 0, 0
    for root, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if include_hidden or not d.startswith('.')]
        rel = Path(root).relative_to(src)
        for name in files:
            if not include_hidden and name.startswith('.'):
                continue
            s = Path(root) / name
            t = dst / rel / name
            try:
                if t.is_file() and t.stat().st_size == s.stat().st_size:
                    s.unlink()
                    deleted += 1
                else:
                    skipped += 1
            except OSError:
                skipped += 1
    return deleted, skipped


def execute_task(owner: str, task: dict) -> dict:
    """串行执行一次备份任务，返回结构化结果并写审计日志。"""
    global _runtime
    with _exec_lock:
        stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
        started = time.time()
        result = {'ok': True, 'taskId': task['id'], 'name': task['name'],
                  'direction': task['direction'], 'mode': task['mode'],
                  'startedAt': int(started), 'at': _fmt_time(started),
                  'files': 0, 'bytes': 0, 'bytesText': '0 B', 'duration': 0,
                  'removedVersions': [], 'deletedSource': 0, 'error': ''}
        progress = {'percent': 0, 'doneFiles': 0, 'totalFiles': 0,
                    'doneBytes': 0, 'totalBytes': 0, 'speed': '', 'eta': ''}
        _runtime = {'running': True, 'taskId': task['id'], 'name': task['name'],
                    'startedAt': int(started), 'stage': '校验路径', 'progress': progress}
        _save_runtime()
        target_dir = None
        try:
            src, src_ref = resolve_ref(owner, task['source'], task['usbLabel'])
            dst, dst_ref = resolve_ref(owner, task['target'], task['usbLabel'])
            expected = _infer_direction(task['source'], task['target'])
            if expected != task['direction']:
                raise ValueError('备份方向与所选目录不一致，请重新确认任务')
            if not src.is_dir():
                raise ValueError('源目录不存在：' + src_ref)
            if task['usbLabel']:
                mounts = usb_mounts()
                if not any(m['label'] == task['usbLabel'] for m in mounts):
                    raise ValueError('未找到卷标为「%s」的 USB 设备' % task['usbLabel'])
            _runtime['stage'] = '统计源文件'
            total_files, total_bytes = _scan_source(src, task['filters'])
            result['totalFiles'] = total_files
            result['totalBytes'] = total_bytes
            progress.update(totalFiles=total_files, totalBytes=total_bytes)
            link_dest = ''
            if task['mode'] == 'versioned':
                dst.mkdir(parents=True, exist_ok=True)
                prev_dir = _latest_version_dir(dst, task['id'])
                now = datetime.datetime.now()
                version_stamp = now.strftime('%Y%m%d%H%M%S') + '%03d' % (now.microsecond // 1000)
                target_dir = dst / ('%s-%s.usbbackup' % (task['id'], version_stamp))
                target_dir.mkdir(parents=True, exist_ok=False)
                result['versionDir'] = str(target_dir)
                if prev_dir is not None and _hardlink_supported(target_dir):
                    link_dest = str(prev_dir)
                    result['linkDedup'] = True
                    result['linkDest'] = prev_dir.name
                else:
                    result['linkDedup'] = False
                    result['dedupNote'] = ('目标文件系统不支持硬链接，已全量复制'
                                           if prev_dir is not None else '首次备份，全量复制')
            else:
                dst.mkdir(parents=True, exist_ok=True)
                target_dir = dst
            cmd = _rsync_cmd(src, target_dir, task, stamp, link_dest)
            _runtime['stage'] = '正在复制'
            _save_runtime()

            def _on_line(line):
                if not line:
                    _save_runtime()
                    return
                m = PROGRESS_LINE_RE.match(line)
                if not m:
                    return
                progress['doneBytes'] = _parse_num_bytes(m.group(1))
                progress['percent'] = int(m.group(2))
                progress['speed'] = m.group(3)
                progress['eta'] = m.group(4)
                if m.group(5):
                    progress['doneFiles'] = int(m.group(5))
                elif progress['totalBytes']:
                    estimated = round(progress['doneBytes'] / progress['totalBytes'] * progress['totalFiles'])
                    progress['doneFiles'] = min(progress['totalFiles'], estimated)
                _runtime['progress'] = dict(progress)
                _save_runtime()

            rc, out = run_stream(cmd, timeout=7200, on_line=_on_line)
            stats = _parse_stats(out)
            result['files'] = stats['files']
            result['bytes'] = stats['bytes']
            result['bytesText'] = _fmt_size(stats['bytes'])
            if result.get('linkDedup'):
                result['linkedFiles'] = max(0, stats['regular'] - stats['files'])
            progress.update(doneFiles=stats['files'], doneBytes=stats['bytes'], percent=100)
            if rc != 0:
                raise ValueError('rsync 退出码 %d：%s' % (rc, out.strip().splitlines()[-1] if out.strip() else ''))
            if task['mode'] == 'versioned':
                # rsync -a 会把源目录 mtime 同步到版本目录；这里把版本根目录的
                # 修改时间校正为实际备份时间，方便在文件管理器中按备份先后识别，
                # 内部文件与子目录仍保留源文件原始时间。
                os.utime(target_dir, (started, started))
                _runtime['stage'] = '清理旧版本'
                _save_runtime()
                result['removedVersions'] = _prune_versions(
                    dst, task['id'], task['keepVersions'], task['smartRecycle'])
            elif task['deleteSource'] and task['direction'] == 'import':
                _runtime['stage'] = '校验并清理源'
                _save_runtime()
                deleted, skipped = _delete_verified_sources(
                    src, dst, task['filters'].get('includeHidden'))
                result['deletedSource'] = deleted
                result['skippedSource'] = skipped
            result['command'] = ' '.join(cmd[:4]) + ' ...'
            result['at'] = _fmt_time(started)
        except Exception as exc:
            result['ok'] = False
            result['error'] = str(exc)
            if target_dir is not None and target_dir.name.endswith('.usbbackup'):
                shutil.rmtree(target_dir, ignore_errors=True)
                result.pop('versionDir', None)
            log('task %s failed: %s' % (task['id'], exc))
        finally:
            result['duration'] = round(time.time() - started, 1)
            tasks = load_tasks()
            for i, t in enumerate(tasks):
                if t['id'] == task['id']:
                    tasks[i]['lastRunAt'] = int(started)
                    tasks[i]['lastStatus'] = 'success' if result['ok'] else 'failed'
                    tasks[i]['lastRunDate'] = datetime.datetime.now().strftime('%Y-%m-%d')
                    save_tasks(tasks)
                    break
            audit(owner, {'kind': 'task_run', **result})
            _runtime = {'running': False, 'taskId': '', 'name': '', 'startedAt': 0,
                        'stage': '', 'progress': {}}
            _save_runtime()
        return result


def run_task_now(owner: str, task_id: str) -> dict:
    for task in load_tasks():
        if task['id'] == task_id:
            return execute_task(owner, task)
    raise KeyError('任务不存在')


def _due(task: dict, now: datetime.datetime) -> bool:
    sched = task.get('schedule') or {}
    if int(sched.get('hour', 2)) != now.hour:
        return False
    if int(sched.get('minute', 0)) > now.minute:
        return False
    stype = sched.get('type') or 'daily'
    today = now.strftime('%Y-%m-%d')
    if task.get('lastRunDate') == today:
        return False
    if stype == 'weekly' and now.weekday() != int(sched.get('weekday', 1)):
        return False
    return True


def check_trigger(owner: str, hotplug: bool = False) -> None:
    """由守护线程调用：检查定时与插入即备份任务。"""
    global _owner
    if owner:
        _owner = owner
    active = _owner
    if not active or _runtime['running']:
        return
    now = datetime.datetime.now()
    mounts = usb_mounts()
    for task in load_tasks():
        if not task.get('enabled'):
            continue
        if task['trigger'] == 'on_insert' and hotplug:
            pass
        elif task['trigger'] == 'scheduled' and _due(task, now):
            pass
        else:
            continue
        if task.get('usbLabel') and not any(m['label'] == task['usbLabel'] for m in mounts):
            continue
        try:
            execute_task(active, task)
        except Exception as exc:
            log('trigger failed %s: %s' % (task['id'], exc))
        if _runtime['running']:
            break


_last_mounts = []


def _load_seen_mounts():
    """读取已见过的 USB 挂载点基线；文件不存在或损坏时返回 None。"""
    try:
        data = json.loads(SEEN_FILE.read_text(encoding='utf-8'))
        if isinstance(data, list):
            return [str(x) for x in data]
    except (OSError, ValueError):
        pass
    return None


def _save_seen_mounts(points: list) -> None:
    try:
        _atomic_write(SEEN_FILE, json.dumps(points, ensure_ascii=False))
    except OSError as exc:
        log('save usb baseline failed: %s' % exc)


def _init_seen_mounts() -> None:
    """首次启动或升级后，以当前已挂载 USB 为基线，避免重启服务误触发「插入即备份」。"""
    global _last_mounts
    seen = _load_seen_mounts()
    current = [m['mountpoint'] for m in usb_mounts()]
    if seen is None:
        _last_mounts = current
        _save_seen_mounts(current)
        log('usb baseline initialized: ' + (', '.join(current) or 'none'))
    else:
        _last_mounts = seen
        if seen != current:
            _last_mounts = current
            _save_seen_mounts(current)
            log('usb baseline synced: ' + (', '.join(current) or 'none'))


def _daemon_loop() -> None:
    global _last_mounts
    _init_seen_mounts()
    while True:
        try:
            current = usb_mounts()
            points = [m['mountpoint'] for m in current]
            fresh = [p for p in points if p not in _last_mounts]
            if points != _last_mounts:
                _last_mounts = points
                _save_seen_mounts(points)
            if fresh:
                log('usb mounted: ' + ', '.join(fresh))
                check_trigger(_owner, hotplug=True)
            else:
                check_trigger(_owner, hotplug=False)
        except Exception as exc:
            log('daemon error: ' + str(exc))
        time.sleep(4)


def status(owner: str) -> dict:
    mounts = usb_mounts()
    tasks = load_tasks()
    return {
        'ok': True, 'version': VERSION,
        'capabilities': {'usb': True, 'rsync': shutil.which('rsync') is not None,
                         'hotplug': True, 'schedule': True, 'smartRecycle': True},
        'ownerRoot': str(default_root(owner)),
        'mounts': mounts,
        'seenMounts': list(_last_mounts),
        'tasks': tasks,
        'runtime': dict(_runtime),
        'summary': {
            'tasks': len(tasks), 'enabled': sum(1 for t in tasks if t.get('enabled')),
            'usb': len(mounts),
            'success': sum(1 for r in operations(100) if r.get('kind') == 'task_run' and r.get('ok')),
            'failed': sum(1 for r in operations(100) if r.get('kind') == 'task_run' and not r.get('ok')),
        },
    }


def mount_info(owner: str) -> dict:
    return {'ok': True, 'mounts': usb_mounts(), 'ownerRoot': str(default_root(owner))}


def unmount_usb(owner: str, mountpoint: str) -> dict:
    if _runtime['running']:
        raise ValueError('正在执行备份任务，请等待完成后再弹出 USB 设备')
    target = None
    for m in usb_mounts():
        if m['mountpoint'] == mountpoint:
            target = m
            break
    if target is None:
        raise ValueError('该 USB 设备已不在挂载状态')
    rc, out = run(['umount', mountpoint], timeout=30)
    if rc != 0:
        raise ValueError('卸载失败：' + (out.strip().splitlines()[-1] if out.strip() else '设备繁忙'))
    audit(owner, {'kind': 'usb_unmount', 'mountpoint': mountpoint, 'label': target['label']})
    return {'ok': True, 'mountpoint': mountpoint}
