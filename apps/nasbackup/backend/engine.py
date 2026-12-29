"""多版本备份 —— 类群晖 Hyper Backup 的内容寻址多版本备份引擎（GPL-3.0-or-later）。

设计约束：
1. 备份仓库对外不呈现原始目录树，而是「版本清单 + 内容寻址分块池」的开放格式，
   平时设为只读，仅能通过版本浏览器逐层预览、下载与自选版本还原；
2. 一切读写严格限定在机主数据目录 /home/<owner>/pool0/data/ 内，拒绝符号链接与 .. 越界；
3. 仅使用 Python 3 标准库，后台线程串行执行备份、轮换与还原，避免并发写同一仓库；
4. 所有任务配置变更、执行、还原与完整性检查均写入审计日志。
"""
from __future__ import annotations

import datetime
import hashlib
import json
import mimetypes
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path

import remote

VERSION = '0.2.0'
BASE = Path('/data/backup/plugins/nasbackup')
STATE = BASE / 'state'
TASKS_FILE = STATE / 'tasks.json'
OPS_FILE = STATE / 'operations.jsonl'
RUNTIME_FILE = STATE / 'runtime.json'
USER_RE = re.compile(r'^u\d+$')
NAME_RE = re.compile(r'^[\w\u4e00-\u9fff\-\. ]{1,32}$', re.UNICODE)
TS_RE = re.compile(r'^\d{17}$')
CHUNK_SIZE = 4 * 1024 * 1024
MAX_DOWNLOAD = 64 * 1024 * 1024

RETENTIONS = ('rotate', 'count', 'keep_all')
_lock = threading.RLock()
_exec_lock = threading.Lock()
_watcher = None
_owner = ''
_runtime = {
    'running': False, 'taskId': '', 'name': '', 'stage': '', 'startedAt': 0,
    'totalFiles': 0, 'doneFiles': 0, 'totalBytes': 0, 'doneBytes': 0,
    'addedBytes': 0, 'reusedBytes': 0, 'newChunks': 0, 'reusedChunks': 0,
    'speed': 0, 'eta': 0, 'message': '',
}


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
        _watcher = threading.Thread(target=_daemon_loop, name='nasbackup-daemon', daemon=True)
        _watcher.start()


def _atomic_write(path: Path, text: str, readonly: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp-%d' % os.getpid())
    tmp.write_text(text, encoding='utf-8')
    if path.exists():
        try:
            os.chmod(path, 0o644)
        except OSError:
            pass
    os.replace(tmp, path)
    if readonly:
        os.chmod(path, 0o444)


def _read_json(path: Path, default):
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default


def _append_op(event: str, task_id: str, detail: dict) -> None:
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        record = {'at': int(time.time()), 'event': event, 'taskId': task_id}
        record.update(detail)
        with OPS_FILE.open('a', encoding='utf-8') as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + '\n')
    except OSError:
        pass


def operations(limit: int = 60) -> list:
    if not OPS_FILE.is_file():
        return []
    try:
        lines = OPS_FILE.read_text(encoding='utf-8').splitlines()
    except OSError:
        return []
    limit = max(1, min(500, int(limit or 60)))
    items = []
    for line in reversed(lines[-limit * 2:]):
        try:
            items.append(json.loads(line))
        except ValueError:
            continue
        if len(items) >= limit:
            break
    return items


def _save_runtime() -> None:
    try:
        _atomic_write(RUNTIME_FILE, json.dumps(_runtime, ensure_ascii=False))
    except OSError:
        pass


def _fmt_time(ts) -> str:
    try:
        return datetime.datetime.fromtimestamp(float(ts)).strftime('%Y-%m-%d %H:%M:%S')
    except (TypeError, ValueError, OSError):
        return '-'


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


def default_root(owner: str) -> Path:
    return Path('/home/%s/pool0/data' % owner)


def root(owner: str) -> Path:
    return default_root(owner)


def _check_inside(path: Path, base: Path) -> None:
    try:
        p = os.path.abspath(str(path))
        b = os.path.abspath(str(base))
        if os.path.commonpath([p, b]) != b:
            raise ValueError('路径超出机主数据目录')
    except ValueError as exc:
        raise ValueError('路径超出机主数据目录') from exc


def _has_symlink(path: Path, base: Path) -> bool:
    """检查路径从 base 到末端的所有已存在组件是否含符号链接。"""
    cur = base
    try:
        rel = path.relative_to(base)
    except ValueError:
        return True
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            return True
        if not cur.exists():
            break
    return False


def resolve_ref(owner: str, ref: str) -> Path:
    """把前端路径（NAS:/sub 或绝对路径）解析为机主数据目录内的绝对路径。"""
    base = root(owner)
    raw = (ref or '').strip().replace('\\', '/')
    is_nas = raw.startswith('NAS:')
    if is_nas:
        raw = raw[4:]
    if not raw or raw == '/':
        return base
    if is_nas:
        p = Path(os.path.normpath(str(base) + '/' + raw.lstrip('/')))
    elif raw.startswith('/') or os.path.isabs(raw):
        p = Path(os.path.normpath(raw))
    else:
        p = Path(os.path.normpath(str(base) + '/' + raw))
    if '..' in p.parts:
        raise ValueError('路径不允许包含 ..')
    _check_inside(p, base)
    if _has_symlink(p, base):
        raise ValueError('路径包含符号链接，已拒绝访问')
    return p


def ref_of(owner: str, path: Path) -> str:
    base = root(owner)
    try:
        rel = Path(path).relative_to(base)
    except ValueError:
        return str(path)
    return 'NAS:/' + ('' if str(rel) == '.' else str(rel).replace('\\', '/'))


def display_path(owner: str, path: Path) -> str:
    return ref_of(owner, path)


def browse_dir(owner: str, ref: str) -> dict:
    try:
        target = resolve_ref(owner, ref)
    except ValueError as exc:
        return {'ok': False, 'error': str(exc)}
    if not target.is_dir():
        return {'ok': False, 'error': '目录不存在或不可访问'}
    dirs, files = [], []
    try:
        with os.scandir(target) as it:
            for entry in it:
                if entry.is_symlink():
                    continue
                try:
                    if entry.is_dir(follow_symlinks=False):
                        dirs.append({'name': entry.name, 'ref': ref_of(owner, Path(entry.path))})
                    elif entry.is_file(follow_symlinks=False):
                        st = entry.stat(follow_symlinks=False)
                        files.append({'name': entry.name, 'size': st.st_size})
                except OSError:
                    continue
    except OSError as exc:
        return {'ok': False, 'error': '读取目录失败：%s' % exc}
    dirs.sort(key=lambda x: x['name'].lower())
    files.sort(key=lambda x: x['name'].lower())
    parent = target.parent if target != root(owner) else None
    return {
        'ok': True,
        'ref': ref_of(owner, target),
        'parent': ref_of(owner, parent) if parent else '',
        'dirs': dirs,
        'files': files,
    }


def version_tree(owner: str, task_id: str, version: str) -> dict:
    """返回指定版本的完整目录树（精简字段），供弹窗以文件夹层级形式展示。"""
    task = _get_task(task_id)
    doc = _load_version(_task_repo(task), version)

    def slim(node: dict, rel: str) -> dict:
        out = {'type': node.get('type'), 'name': node.get('name', ''), 'path': rel}
        if node.get('type') == 'f':
            out.update({
                'size': int(node.get('size') or 0),
                'mtime': int(node.get('mtime') or 0),
                'blocks': int(node.get('blocks') or 0),
            })
            return out
        children = []
        for name, child in sorted((node.get('children') or {}).items(),
                                  key=lambda kv: (0 if kv[1].get('type') == 'd' else 1, kv[0].lower())):
            children.append(slim(child, (rel + '/' + name).lstrip('/')))
        out['children'] = children
        return out

    return {
        'ok': True,
        'version': version,
        'createdAt': doc.get('createdAt', 0),
        'timeText': _fmt_time(doc.get('createdAt', 0)),
        'source': doc.get('source', ''),
        'fileCount': doc.get('fileCount', 0),
        'totalSize': doc.get('totalSize', 0),
        'addedBytes': doc.get('addedBytes', 0),
        'tree': slim(doc['tree'], ''),
    }


def mkdir_dir(owner: str, ref: str = '', name: str = '') -> dict:
    """在当前浏览层新建文件夹；限定在机主数据目录内，并归属机主。"""
    name = str(name or '').strip()
    if not name or len(name) > 255 or name in ('.', '..') or name.startswith('.'):
        raise ValueError('文件夹名称无效（1-255 字符，不能以 . 开头）')
    if any(ch in name for ch in '/\\:*?"<>|\x00') or name != name.strip():
        raise ValueError('文件夹名称不能包含 / \\ : * ? " < > | 或首尾空格')
    parent = resolve_ref(owner, ref)
    if not parent.is_dir():
        raise ValueError('当前目录不存在')
    target = parent / name
    if target.exists() or target.is_symlink():
        raise ValueError('同名文件夹已存在')
    try:
        target.mkdir(mode=0o775)
        st = root(owner).stat()
        try:
            os.chown(str(target), st.st_uid, st.st_gid)
        except OSError:
            pass
    except OSError as exc:
        raise ValueError('创建失败：%s' % str(exc)[:120])
    created = ref_of(owner, target)
    _append_op('mkdir_dir', '', {'ref': created})
    return {'ok': True, 'ref': created, 'message': '已创建文件夹 ' + name}


def mount_info(owner: str) -> dict:
    return {'ok': True, 'root': ref_of(owner, root(owner))}


# ---------------------------------------------------------------------------
# 任务配置
# ---------------------------------------------------------------------------

def _load_tasks() -> list:
    return _read_json(TASKS_FILE, [])


def _save_tasks(tasks: list) -> None:
    _atomic_write(TASKS_FILE, json.dumps(tasks, ensure_ascii=False, indent=2))


def _get_task(task_id: str) -> dict:
    with _lock:
        for item in _load_tasks():
            if item['id'] == task_id:
                return item
    raise KeyError('任务不存在')


def _task_repo(task: dict) -> Path:
    return Path(task.get('localRepo') or (Path(task['target']) / (task['id'] + '.nbk')))


def _repo_paths(repo: Path) -> dict:
    return {
        'root': repo,
        'meta': repo / 'repo.json',
        'bucket': repo / 'bucketID.conf',
        'config': repo / 'Config',
        'control': repo / 'Control',
        'guard': repo / 'Guard',
        'versionlog': repo / 'Versionlog',
        'status': repo / 'Control' / 'status.json',
        'stats': repo / 'Control' / 'statistics.json',
        'pool': repo / 'Pool',
        'file_pool': repo / 'Pool' / 'file_pool',
        'chunk_index': repo / 'Pool' / 'chunk_index',
    }


def _new_version_ts() -> str:
    now = datetime.datetime.now()
    ts = now.strftime('%Y%m%d%H%M%S') + '%03d' % (now.microsecond // 1000)
    return ts


def _ext_list(value) -> list:
    if isinstance(value, list):
        items = value
    else:
        items = re.split(r'[,，\s]+', str(value or ''))
    out = []
    for item in items:
        ext = str(item or '').strip().lower().lstrip('.')
        if ext and re.fullmatch(r'[a-z0-9_-]{1,16}', ext):
            out.append(ext)
    return sorted(set(out))


def _int_range(value, default: int, lo: int, hi: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def _normalize_schedule(value) -> dict:
    data = value if isinstance(value, dict) else {}
    t = str(data.get('time') or '03:00')
    if not re.fullmatch(r'([01]\d|2[0-3]):[0-5]\d', t):
        t = '03:00'
    kind = str(data.get('type') or 'daily')
    if kind not in ('daily', 'weekly'):
        kind = 'daily'
    return {
        'enabled': bool(data.get('enabled')),
        'type': kind,
        'time': t,
        'weekday': _int_range(data.get('weekday'), 0, 0, 6),
    }


def _public_remote(cfg: dict | None) -> dict:
    if not isinstance(cfg, dict):
        return {'enabled': False, 'protocol': 'rsync', 'hasPassword': False}
    out = {k: v for k, v in cfg.items() if k != 'password'}
    out['hasPassword'] = bool(cfg.get('password'))
    return out


def _public_task(task: dict) -> dict:
    out = dict(task)
    out['remote'] = _public_remote(task.get('remote'))
    return out


def _normalize_task(owner: str, data: dict, existing: dict | None = None) -> dict:
    base = existing or {}
    name = str(data.get('name') or base.get('name') or '').strip()
    if not NAME_RE.fullmatch(name):
        raise ValueError('任务名称需为 1~32 个字符，不含特殊符号')
    source_raw = str(data.get('source') or base.get('source') or '')
    target_raw = str(data.get('target') or base.get('target') or '')
    if not source_raw or not target_raw:
        raise ValueError('请选择备份源目录与路径')
    source = resolve_ref(owner, source_raw)
    if not source.is_dir():
        raise ValueError('备份源目录不存在')
    task_id = base.get('id') or uuid.uuid4().hex[:8]

    remote_raw = data.get('remote')
    if isinstance(remote_raw, dict):
        merged_remote = dict(base.get('remote') or {})
        merged_remote.update(remote_raw)
        if remote_raw.get('keepPassword') and not remote_raw.get('password'):
            merged_remote['password'] = (base.get('remote') or {}).get('password', '')
    else:
        merged_remote = dict(base.get('remote') or {})
    location = str(data.get('location', base.get('location', 'local')) or 'local').strip().lower()
    if target_raw.startswith(('rsync:', 'webdav:')):
        proto, sep, rest = target_raw.partition(':')
        location = proto.lower()
        hostport, slash, rel = rest.partition('/')
        host, colon, port = hostport.rpartition(':')
        if not colon:
            host, port = hostport, ''
        if host:
            merged_remote['host'] = host
        if port:
            merged_remote['port'] = port
        parts = [p for p in rel.strip('/').split('/') if p] if slash else []
        if parts:
            merged_remote['module'] = parts[0]
            merged_remote['path'] = '/'.join(parts[1:])

    if location in ('rsync', 'webdav'):
        merged_remote['protocol'] = location
        merged_remote['enabled'] = True
        remote_cfg = remote.normalize_remote(merged_remote, task_id=task_id)
        target = remote_cfg['module'] + ('/' + remote_cfg['path'] if remote_cfg['path'] else '')
        repo = default_root(owner) / 'repos' / (task_id + '.nbk')
    else:
        target = resolve_ref(owner, target_raw)
        if not target.is_dir():
            raise ValueError('仓库存放目录不存在')
        remote_cfg = remote.normalize_remote({
            'enabled': False, 'protocol': merged_remote.get('protocol', 'rsync')}, task_id=task_id)
        repo = target / (task_id + '.nbk')
    if source == repo or source in repo.parents or repo in source.parents:
        raise ValueError('备份源与备份仓库不能相互包含，请分别选择独立目录')
    retention = str(data.get('retention') or base.get('retention') or 'rotate')
    if retention not in RETENTIONS:
        raise ValueError('轮换策略无效')
    now = int(time.time())
    return {
        'id': task_id,
        'name': name,
        'location': 'local' if location not in ('rsync', 'webdav') else location,
        'source': str(source),
        'target': str(target),
        'localRepo': str(repo),
        'remote': remote_cfg,
        'enabled': bool(data.get('enabled', base.get('enabled', True))),
        'includeExt': _ext_list(data.get('includeExt', base.get('includeExt', []))),
        'excludeExt': _ext_list(data.get('excludeExt', base.get('excludeExt', []))),
        'minSize': _int_range(data.get('minSize', base.get('minSize', 0)), 0, 0, 10 ** 12),
        'maxSize': _int_range(data.get('maxSize', base.get('maxSize', 0)), 0, 0, 10 ** 12),
        'includeHidden': bool(data.get('includeHidden', base.get('includeHidden', False))),
        'retention': retention,
        'maxVersions': _int_range(data.get('maxVersions', base.get('maxVersions', 10)), 10, 1, 65535),
        'smartRecycle': bool(data.get('smartRecycle', base.get('smartRecycle', True))),
        'schedule': _normalize_schedule(data.get('schedule', base.get('schedule', {}))),
        'createdAt': base.get('createdAt', now),
        'updatedAt': now,
        'lastRunAt': base.get('lastRunAt', 0),
        'versionCount': base.get('versionCount', 0),
    }


def create_task(owner: str, data: dict) -> dict:
    with _lock:
        task = _normalize_task(owner, data)
        tasks = _load_tasks()
        if any(t['id'] == task['id'] for t in tasks):
            raise ValueError('任务 ID 冲突，请重试')
        _init_repo(_task_repo(task), task)
        tasks.append(task)
        _save_tasks(tasks)
        _append_op('create_task', task['id'], {'name': task['name']})
        return _public_task(task)


def update_task(owner: str, task_id: str, data: dict) -> dict:
    with _lock:
        existing = _get_task(task_id)
        task = _normalize_task(owner, data, existing)
        repo = _task_repo(existing)
        new_repo = _task_repo(task)
        if repo != new_repo:
            raise ValueError('已创建仓库的任务不允许修改仓库存放目录')
        tasks = _load_tasks()
        for i, item in enumerate(tasks):
            if item['id'] == task_id:
                tasks[i] = task
                break
        _save_tasks(tasks)
        meta = _repo_paths(repo)['meta']
        doc = _read_json(meta, {})
        if isinstance(doc, dict):
            doc['source'] = display_path(owner, Path(task['source']))
            doc['retention'] = task['retention']
            doc['maxVersions'] = task['maxVersions']
            _atomic_write(meta, json.dumps(doc, ensure_ascii=False, indent=2), readonly=True)
        _append_op('update_task', task_id, {'name': task['name']})
        return _public_task(task)


def delete_task(owner: str, task_id: str) -> dict:
    with _exec_lock:
        with _lock:
            task = _get_task(task_id)
            if _runtime['running'] and _runtime['taskId'] == task_id:
                raise ValueError('任务正在运行，请稍后再删除')
            repo = _task_repo(task)
            if repo.is_dir():
                shutil.rmtree(repo)
            tasks = [t for t in _load_tasks() if t['id'] != task_id]
            _save_tasks(tasks)
            _append_op('delete_task', task_id, {'name': task['name']})
            return {'ok': True, 'deleted': task_id}


# ---------------------------------------------------------------------------
# 仓库初始化与只读保护
# ---------------------------------------------------------------------------

def _init_repo(repo: Path, task: dict) -> None:
    p = _repo_paths(repo)
    for key in ('config', 'control', 'guard', 'versionlog', 'pool', 'file_pool', 'chunk_index'):
        p[key].mkdir(parents=True, exist_ok=True)
    if not p['meta'].is_file():
        _atomic_write(p['meta'], json.dumps({
            'format': 'nasbackup-open-repo-v1',
            'formatNote': '内容寻址多版本备份仓库：Versionlog 为版本清单，Pool/file_pool 为 4MiB 数据块，Pool/chunk_index 为文件块索引。可通过多版本备份插件浏览与还原。',
            'taskId': task['id'],
            'name': task['name'],
            'source': display_path(_owner, Path(task['source'])),
            'chunkSize': CHUNK_SIZE,
            'createdAt': int(time.time()),
            'retention': task['retention'],
            'maxVersions': task['maxVersions'],
        }, ensure_ascii=False, indent=2), readonly=True)
    if not p['bucket'].is_file():
        _atomic_write(p['bucket'], uuid.uuid4().hex + '\n', readonly=True)
    _atomic_write(p['config'] / 'retention.json', json.dumps({
        'retention': task['retention'],
        'maxVersions': task['maxVersions'],
        'smartRecycle': task['smartRecycle'],
    }, ensure_ascii=False, indent=2), readonly=True)
    if not p['status'].is_file():
        _atomic_write(p['status'], json.dumps({'state': 'idle', 'versions': 0},
                                              ensure_ascii=False, indent=2), readonly=True)
    if not p['stats'].is_file():
        _atomic_write(p['stats'], json.dumps({
            'totalRuns': 0, 'poolBytes': 0, 'storedBytes': 0, 'savedBytes': 0,
            'chunks': 0,
        }, ensure_ascii=False, indent=2), readonly=True)
    _lock_repo(repo)


def _set_tree_mode(repo: Path, mode: int) -> None:
    try:
        os.chmod(repo, mode)
    except OSError:
        pass
    for name in ('Config', 'Control', 'Guard', 'Versionlog', 'Pool',
                 'Pool/file_pool', 'Pool/chunk_index'):
        try:
            os.chmod(repo / name, mode)
        except OSError:
            pass
    try:
        with os.scandir(repo / 'Pool' / 'file_pool') as it:
            for entry in it:
                if entry.is_dir(follow_symlinks=False):
                    os.chmod(entry.path, mode)
    except OSError:
        pass
    try:
        with os.scandir(repo / 'Pool' / 'chunk_index') as it:
            for entry in it:
                if entry.is_dir(follow_symlinks=False):
                    os.chmod(entry.path, mode)
    except OSError:
        pass


def _unlock_repo(repo: Path) -> None:
    _set_tree_mode(repo, 0o755)


def _lock_repo(repo: Path) -> None:
    _set_tree_mode(repo, 0o555)
    for relative in ('repo.json', 'bucketID.conf', 'Config/retention.json',
                     'Control/status.json', 'Control/statistics.json'):
        try:
            os.chmod(repo / relative, 0o444)
        except OSError:
            pass


def _version_files(repo: Path) -> list:
    vdir = _repo_paths(repo)['versionlog']
    if not vdir.is_dir():
        return []
    try:
        names = sorted(n for n in os.listdir(vdir)
                       if n.endswith('.json') and TS_RE.fullmatch(n[:-5]))
    except OSError:
        return []
    return [vdir / n for n in names]


def _version_stats(repo: Path, full: bool = True) -> dict:
    files = _version_files(repo)
    versions = []
    for path in files:
        doc = _read_json(path, None)
        if isinstance(doc, dict) and doc.get('version'):
            versions.append(doc)
    versions.sort(key=lambda x: str(x['version']), reverse=True)
    cached = _read_json(_repo_paths(repo)['stats'], {}) or {}
    if not full:
        pool_bytes = int(cached.get('poolBytes') or 0)
        chunks = int(cached.get('chunks') or 0)
        return {
            'versions': versions,
            'versionCount': len(versions),
            'poolBytes': pool_bytes,
            'chunks': chunks,
            'savedBytes': max(0, int(cached.get('savedBytes') or 0)),
        }
    pool = _repo_paths(repo)['file_pool']
    chunk = _repo_paths(repo)['chunk_index']
    pool_bytes, chunks = 0, 0
    for base in (pool, chunk):
        if not base.is_dir():
            continue
        try:
            with os.scandir(base) as it:
                for entry in it:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                    with os.scandir(entry.path) as sub:
                        for f in sub:
                            if f.is_file(follow_symlinks=False):
                                pool_bytes += f.stat(follow_symlinks=False).st_size
                                if base == pool:
                                    chunks += 1
        except OSError:
            continue
    logical = sum(int(v.get('totalSize') or 0) for v in versions)
    return {
        'versions': versions,
        'versionCount': len(versions),
        'poolBytes': pool_bytes,
        'chunks': chunks,
        'savedBytes': max(0, logical - pool_bytes),
    }


def repo_info(owner: str, task_id: str) -> dict:
    task = _get_task(task_id)
    repo = _task_repo(task)
    if not repo.is_dir():
        return {'ok': False, 'error': '备份仓库尚未初始化'}
    st = _version_stats(repo)
    return {
        'ok': True,
        'repo': display_path(owner, repo),
        'versionCount': st['versionCount'],
        'poolBytes': st['poolBytes'],
        'chunks': st['chunks'],
        'savedBytes': st['savedBytes'],
        'readonly': (os.stat(repo).st_mode & 0o222) == 0,
    }


# ---------------------------------------------------------------------------
# 版本清单与逐层浏览
# ---------------------------------------------------------------------------

def _load_version(repo: Path, version: str) -> dict:
    if not TS_RE.fullmatch(version or ''):
        raise ValueError('版本号无效')
    path = _repo_paths(repo)['versionlog'] / (version + '.json')
    if not path.is_file():
        raise KeyError('备份版本不存在')
    doc = _read_json(path, None)
    if not isinstance(doc, dict) or not isinstance(doc.get('tree'), dict):
        raise ValueError('版本清单损坏')
    return doc


def _child_dir_summary(node: dict) -> tuple:
    files, size = 0, 0
    for child in (node.get('children') or {}).values():
        if child.get('type') == 'd':
            f, s = _child_dir_summary(child)
            files += f
            size += s
        elif child.get('type') == 'f':
            files += 1
            size += int(child.get('size') or 0)
    return files, size


def versions(owner: str, task_id: str) -> dict:
    task = _get_task(task_id)
    repo = _task_repo(task)
    if not repo.is_dir():
        return {'ok': True, 'items': []}
    st = _version_stats(repo, full=False)
    items = []
    for doc in st['versions']:
        items.append({
            'version': doc['version'],
            'createdAt': doc.get('createdAt', 0),
            'timeText': _fmt_time(doc.get('createdAt', 0)),
            'fileCount': doc.get('fileCount', 0),
            'dirCount': doc.get('dirCount', 0),
            'totalSize': doc.get('totalSize', 0),
            'addedBytes': doc.get('addedBytes', 0),
            'addedFiles': doc.get('addedFiles', 0),
            'modifiedFiles': doc.get('modifiedFiles', 0),
            'source': doc.get('source', ''),
        })
    return {
        'ok': True, 'items': items, 'poolBytes': st['poolBytes'],
        'chunks': st['chunks'], 'savedBytes': st['savedBytes'],
        'versionCount': st['versionCount'],
    }


def _node_at(tree: dict, rel: str) -> dict | None:
    node = tree
    rel = (rel or '').strip('/')
    if not rel:
        return node
    for part in rel.split('/'):
        if part in ('', '.', '..') or node.get('type') != 'd':
            return None
        children = node.get('children') or {}
        node = children.get(part)
        if not isinstance(node, dict):
            return None
    return node


def _iter_tree_files(node: dict, prefix: str = ''):
    for name, child in (node.get('children') or {}).items():
        rel = (prefix + '/' + name).lstrip('/')
        if child.get('type') == 'f':
            yield rel, child
        elif child.get('type') == 'd':
            yield from _iter_tree_files(child, rel)


def browse_version(owner: str, task_id: str, version: str, path: str = '') -> dict:
    task = _get_task(task_id)
    repo = _task_repo(task)
    doc = _load_version(repo, version)
    node = _node_at(doc['tree'], path)
    if not isinstance(node, dict) or node.get('type') != 'd':
        raise ValueError('目录不存在于该版本中')
    dirs, files = [], []
    for name, child in sorted((node.get('children') or {}).items(),
                              key=lambda kv: (0 if kv[1].get('type') == 'd' else 1, kv[0].lower())):
        rel = (path.strip('/') + '/' + name).lstrip('/')
        if child.get('type') == 'd':
            fc, sz = _child_dir_summary(child)
            dirs.append({'name': name, 'path': rel, 'fileCount': fc, 'size': sz})
        elif child.get('type') == 'f':
            files.append({
                'name': name, 'path': rel, 'size': int(child.get('size') or 0),
                'mtime': int(child.get('mtime') or 0),
                'sha': child.get('sha', ''), 'blocks': int(child.get('blocks') or 0),
            })
    parent = ''
    if path.strip('/'):
        parent = '/'.join(path.strip('/').split('/')[:-1])
    return {
        'ok': True, 'version': version, 'path': path.strip('/'), 'parent': parent,
        'createdAt': doc.get('createdAt', 0),
        'source': doc.get('source', ''),
        'dirs': dirs, 'files': files,
        'summary': {
            'fileCount': doc.get('fileCount', 0), 'totalSize': doc.get('totalSize', 0),
            'addedBytes': doc.get('addedBytes', 0),
        },
    }


# ---------------------------------------------------------------------------
# 扫描与内容寻址写入
# ---------------------------------------------------------------------------

def _allowed_file(name: str, st: os.stat_result, task: dict) -> bool:
    if not task.get('includeHidden', False) and name.startswith('.'):
        return False
    size = st.st_size
    if task.get('minSize') and size < task['minSize']:
        return False
    if task.get('maxSize') and size > task['maxSize']:
        return False
    ext = name.rsplit('.', 1)[-1].lower() if '.' in name else ''
    inc = task.get('includeExt') or []
    exc = task.get('excludeExt') or []
    if inc and ext not in inc:
        return False
    if exc and ext in exc:
        return False
    return True


def scan_files(source: Path, task: dict, exclude: Path | None = None) -> list:
    """预扫描源文件，返回 [(rel, full, size, mtime)]。"""
    found = []
    stack = ['']
    while stack:
        rel = stack.pop()
        cur = source / rel if rel else source
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    if entry.is_symlink():
                        continue
                    sub = (rel + '/' + entry.name).lstrip('/')
                    full = source / sub
                    if exclude and (full == exclude or exclude in full.parents):
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(sub)
                        elif entry.is_file(follow_symlinks=False):
                            st = entry.stat(follow_symlinks=False)
                            if _allowed_file(entry.name, st, task):
                                found.append((sub, full, st.st_size, int(st.st_mtime)))
                    except OSError:
                        continue
        except OSError:
            continue
    found.sort(key=lambda x: x[0])
    return found


def _write_object(path: Path, data: bytes) -> bool:
    """写入内容寻址对象；已存在则复用，返回是否为新增。"""
    if path.is_file() and path.stat().st_size == len(data):
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp-%d' % os.getpid())
    tmp.write_bytes(data)
    if path.exists():
        try:
            os.chmod(path, 0o644)
        except OSError:
            pass
    os.replace(tmp, path)
    os.chmod(path, 0o444)
    return True


def _backup_file(full: Path, paths: dict, runtime: dict) -> dict | None:
    """读取文件、分块去重、写块索引，返回文件树节点。"""
    whole = hashlib.sha256()
    blocks = []
    added = reused = new_chunks = 0
    with full.open('rb') as handle:
        while True:
            chunk = handle.read(CHUNK_SIZE)
            if not chunk:
                break
            whole.update(chunk)
            h = hashlib.sha256(chunk).hexdigest()
            target = paths['file_pool'] / h[:2] / h
            is_new = _write_object(target, chunk)
            if is_new:
                added += len(chunk)
                new_chunks += 1
            else:
                reused += len(chunk)
            blocks.append([h, len(chunk)])
    sha = whole.hexdigest()
    idx_data = json.dumps({'v': 1, 'sha': sha, 'blocks': blocks},
                          separators=(',', ':')).encode('utf-8')
    idx = hashlib.sha256(idx_data).hexdigest()
    idx_path = paths['chunk_index'] / idx[:2] / idx
    _write_object(idx_path, idx_data)
    runtime['addedBytes'] += added
    runtime['reusedBytes'] += reused
    runtime['newChunks'] += new_chunks
    runtime['reusedChunks'] += len(blocks) - new_chunks
    return {
        'type': 'f', 'name': full.name,
        'size': sum(n for _, n in blocks),
        'mtime': int(full.stat().st_mtime),
        'sha': sha, 'idx': idx, 'blocks': len(blocks),
    }


def _update_runtime(progress: dict, force: bool = False) -> None:
    now = time.time()
    if not force and getattr(_update_runtime, 'last', 0) and now - _update_runtime.last < 0.5:
        return
    _update_runtime.last = now
    done = progress.get('doneBytes', 0)
    total = progress.get('totalBytes', 0)
    elapsed = max(0.1, now - progress.get('startedAt', now))
    speed = done / elapsed
    _runtime.update(progress)
    _runtime['speed'] = round(speed, 1)
    _runtime['eta'] = int((total - done) / speed) if speed > 0 and total > done else 0
    _save_runtime()


# ---------------------------------------------------------------------------
# 轮换与孤儿块回收
# ---------------------------------------------------------------------------

def _retention_keep(vdocs: list, task: dict) -> set:
    """返回应保留的版本号集合（vdocs 按时间倒序）。"""
    if not vdocs:
        return set()
    if task.get('retention') == 'keep_all':
        return {v['version'] for v in vdocs}
    limit = max(1, int(task.get('maxVersions') or 10))
    if len(vdocs) <= limit:
        return {v['version'] for v in vdocs}
    keep = {vdocs[0]['version']}
    if task.get('retention') == 'count' or not task.get('smartRecycle', True):
        return {v['version'] for v in vdocs[:limit]}
    now = time.time()
    buckets = {}
    for v in vdocs:
        created = float(v.get('createdAt') or 0)
        age = now - created
        if age < 86400:
            key = ('h', datetime.datetime.fromtimestamp(created).strftime('%Y%m%d%H'))
        elif age < 30 * 86400:
            key = ('d', datetime.datetime.fromtimestamp(created).strftime('%Y%m%d'))
        else:
            iso = datetime.datetime.fromtimestamp(created).isocalendar()
            key = ('w', '%04dW%02d' % (iso.year, iso.week))
        # vdocs 为倒序，同一桶首次遇到的是最新，覆盖为最早
        buckets[key] = v['version']
    keep |= set(buckets.values())
    if len(keep) > limit:
        keep = {v['version'] for v in vdocs[:limit]}
    return keep


def _gc_pool(repo: Path, vdocs: list) -> int:
    """删除不再被任何版本引用的索引与数据块，返回清理文件数。"""
    paths = _repo_paths(repo)
    idxs, chunks = set(), set()
    for doc in vdocs:
        for _, node in _iter_tree_files(doc.get('tree') or {}):
            idx = node.get('idx')
            if not idx:
                continue
            idxs.add(idx)
            idx_path = paths['chunk_index'] / idx[:2] / idx
            data = _read_json(idx_path, None)
            if isinstance(data, dict):
                for h, _ in (data.get('blocks') or []):
                    chunks.add(h)
    removed = 0
    for root_dir, valid in ((paths['chunk_index'], idxs), (paths['file_pool'], chunks)):
        if not root_dir.is_dir():
            continue
        try:
            with os.scandir(root_dir) as it:
                buckets = [e.path for e in it if e.is_dir(follow_symlinks=False)]
        except OSError:
            continue
        for bucket in buckets:
            try:
                with os.scandir(bucket) as it:
                    for entry in it:
                        if entry.is_file(follow_symlinks=False) and entry.name not in valid:
                            try:
                                os.chmod(entry.path, 0o644)
                                os.unlink(entry.path)
                                removed += 1
                            except OSError:
                                pass
                if not os.listdir(bucket):
                    os.rmdir(bucket)
            except OSError:
                continue
    return removed


def _prune_versions(repo: Path, task: dict) -> tuple:
    vfiles = _version_files(repo)
    vdocs = []
    for path in vfiles:
        doc = _read_json(path, None)
        if isinstance(doc, dict) and doc.get('version'):
            vdocs.append((path, doc))
    vdocs.sort(key=lambda x: str(x[1]['version']), reverse=True)
    docs_only = [d for _, d in vdocs]
    keep = _retention_keep(docs_only, task)
    removed = []
    for path, doc in vdocs:
        if doc['version'] not in keep:
            try:
                os.chmod(path, 0o644)
                path.unlink()
                removed.append(doc['version'])
            except OSError:
                pass
    survivors = [d for _, d in vdocs if d['version'] in keep]
    gc = _gc_pool(repo, survivors)
    return removed, gc


def delete_version(owner: str, task_id: str, version: str) -> dict:
    with _exec_lock:
        with _lock:
            task = _get_task(task_id)
            repo = _task_repo(task)
            _load_version(repo, version)
            _unlock_repo(repo)
            path = _repo_paths(repo)['versionlog'] / (version + '.json')
            os.chmod(path, 0o644)
            path.unlink()
            st = _version_stats(repo)
            _gc_pool(repo, st['versions'])
            _atomic_write(_repo_paths(repo)['stats'], json.dumps({
                'totalRuns': (_read_json(_repo_paths(repo)['stats'], {}) or {}).get('totalRuns', 0),
                'poolBytes': st['poolBytes'], 'savedBytes': st['savedBytes'],
                'chunks': st['chunks'], 'versionCount': st['versionCount'],
                'lastAt': int(time.time()),
            }, ensure_ascii=False, indent=2), readonly=True)
            _lock_repo(repo)
            _append_op('delete_version', task_id, {'version': version})
            return {'ok': True, 'deleted': version, 'versionCount': st['versionCount']}


# ---------------------------------------------------------------------------
# 执行备份
# ---------------------------------------------------------------------------

def _execute_task(owner: str, task: dict) -> dict:
    repo = _task_repo(task)
    paths = _repo_paths(repo)
    started = time.time()
    ts = _new_version_ts()
    progress = {
        'running': True, 'taskId': task['id'], 'name': task['name'],
        'stage': 'scanning', 'startedAt': started,
        'totalFiles': 0, 'doneFiles': 0, 'totalBytes': 0, 'doneBytes': 0,
        'addedBytes': 0, 'reusedBytes': 0, 'newChunks': 0, 'reusedChunks': 0,
        'speed': 0, 'eta': 0, 'message': '正在扫描源目录',
    }
    _update_runtime(progress, force=True)
    try:
        _init_repo(repo, task)
        _unlock_repo(repo)
        lock_path = paths['guard'] / 'lock'
        lock_path.write_text('%s %s\n' % (os.getpid(), ts), encoding='utf-8')
        os.chmod(lock_path, 0o644)
        source = Path(task['source'])
        entries = scan_files(source, task, exclude=repo)
        total_bytes = sum(e[2] for e in entries)
        progress.update({
            'stage': 'backing_up', 'totalFiles': len(entries), 'totalBytes': total_bytes,
            'message': '正在生成版本 %s' % ts,
        })
        _update_runtime(progress, force=True)

        tree = {'type': 'd', 'name': '', 'children': {}}
        dir_count = 0
        for rel, full, size, mtime in entries:
            node = _backup_file(full, paths, progress)
            parent = tree
            parts = rel.split('/')
            for part in parts[:-1]:
                children = parent['children']
                if part not in children:
                    children[part] = {'type': 'd', 'name': part, 'children': {}}
                    dir_count += 1
                parent = children[part]
            node['name'] = parts[-1]
            parent['children'][parts[-1]] = node
            progress['doneFiles'] += 1
            progress['doneBytes'] += size
            _update_runtime(progress)

        # 与上一版本比较，统计新增/修改文件
        prev_files_all = _version_files(repo)
        prev_docs = []
        if prev_files_all:
            prev = _read_json(prev_files_all[-1], None)
            if isinstance(prev, dict) and isinstance(prev.get('tree'), dict):
                prev_docs = [prev]
        prev_nodes = dict(_iter_tree_files(prev_docs[0]['tree'])) if prev_docs else {}
        curr_nodes = dict(_iter_tree_files(tree))
        added_files = sum(1 for k, v in curr_nodes.items() if k not in prev_nodes)
        modified_files = sum(1 for k, v in curr_nodes.items()
                             if k in prev_nodes and prev_nodes[k].get('sha') != v.get('sha'))

        doc = {
            'version': ts,
            'createdAt': int(started),
            'finishedAt': int(time.time()),
            'source': display_path(owner, source),
            'fileCount': len(curr_nodes),
            'dirCount': dir_count,
            'totalSize': sum(int(v.get('size') or 0) for v in curr_nodes.values()),
            'addedBytes': progress['addedBytes'],
            'reusedBytes': progress['reusedBytes'],
            'addedFiles': added_files,
            'modifiedFiles': modified_files,
            'duration': round(time.time() - started, 1),
            'tree': tree,
        }
        _atomic_write(paths['versionlog'] / (ts + '.json'),
                      json.dumps(doc, ensure_ascii=False, separators=(',', ':')), readonly=True)
        progress['stage'] = 'pruning'
        progress['message'] = '正在轮换版本与回收未引用数据块'
        _update_runtime(progress, force=True)
        removed, gc = _prune_versions(repo, task)
        st = _version_stats(repo)
        _atomic_write(paths['stats'], json.dumps({
            'totalRuns': (_read_json(paths['stats'], {}) or {}).get('totalRuns', 0) + 1,
            'poolBytes': st['poolBytes'], 'storedBytes': progress['addedBytes'],
            'savedBytes': st['savedBytes'], 'chunks': st['chunks'],
            'lastVersion': ts, 'lastAt': int(time.time()),
        }, ensure_ascii=False, indent=2), readonly=True)
        _atomic_write(paths['status'], json.dumps({
            'state': 'success', 'lastVersion': ts, 'versions': st['versionCount'],
            'finishedAt': int(time.time()), 'duration': doc['duration'],
            'fileCount': doc['fileCount'], 'totalSize': doc['totalSize'],
            'addedBytes': progress['addedBytes'], 'reusedBytes': progress['reusedBytes'],
            'prunedVersions': removed, 'gcFiles': gc,
        }, ensure_ascii=False, indent=2), readonly=True)
        _atomic_write(paths['config'] / 'retention.json', json.dumps({
            'retention': task['retention'], 'maxVersions': task['maxVersions'],
            'smartRecycle': task['smartRecycle'],
        }, ensure_ascii=False, indent=2), readonly=True)
        try:
            lock_path.unlink()
        except OSError:
            pass
        _lock_repo(repo)
        sync_info = None
        cfg = task.get('remote') or {'enabled': False}
        if cfg.get('enabled'):
            def _sync_progress(msg):
                progress['stage'] = 'syncing'
                progress['message'] = msg
                _update_runtime(progress, force=True)

            sync_info = remote.sync_remote(cfg, repo, task['id'], _sync_progress)
            cfg = dict(cfg)
            cfg['lastSyncAt'] = int(time.time()) if sync_info.get('ok') else cfg.get('lastSyncAt', 0)
            cfg['lastSyncOk'] = bool(sync_info.get('ok'))
            cfg['lastSyncError'] = '' if sync_info.get('ok') else sync_info.get('error', '')
            cfg['lastSyncedFiles'] = int(sync_info.get('uploaded') or sync_info.get('transferredBytes') or 0)
            try:
                st_doc = _read_json(paths['status'], {}) or {}
                st_doc['remote'] = {k: v for k, v in cfg.items() if k != 'password'}
                _atomic_write(paths['status'], json.dumps(st_doc, ensure_ascii=False, indent=2), readonly=True)
            except OSError:
                pass
            _append_op('sync_remote', task['id'], sync_info)
        with _lock:
            tasks = _load_tasks()
            for item in tasks:
                if item['id'] == task['id']:
                    item['lastRunAt'] = int(time.time())
                    item['versionCount'] = st['versionCount']
                    item['remote'] = cfg
            _save_tasks(tasks)
        result = {
            'ok': True, 'version': ts, 'fileCount': doc['fileCount'],
            'totalSize': doc['totalSize'], 'addedBytes': progress['addedBytes'],
            'reusedBytes': progress['reusedBytes'], 'duration': doc['duration'],
            'prunedVersions': removed, 'gcFiles': gc, 'versionCount': st['versionCount'],
            'remoteSync': sync_info,
        }
        _append_op('run_task', task['id'], result)
        done_msg = '备份完成'
        if sync_info is not None:
            done_msg = ('备份完成，远程同步完成' if sync_info.get('ok')
                        else '备份完成，远程同步失败：%s' % sync_info.get('error', ''))
        progress.update({'running': False, 'stage': 'idle', 'message': done_msg})
        _update_runtime(progress, force=True)
        return result
    except Exception as exc:
        log('backup %s failed: %s' % (task['id'], exc))
        try:
            _atomic_write(paths['status'], json.dumps({
                'state': 'failed', 'lastVersion': ts, 'error': str(exc),
                'finishedAt': int(time.time()),
            }, ensure_ascii=False, indent=2), readonly=True)
        except OSError:
            pass
        try:
            (paths['guard'] / 'lock').unlink(missing_ok=True)
        except OSError:
            pass
        _lock_repo(repo)
        progress.update({'running': False, 'stage': 'idle', 'message': '备份失败：%s' % exc})
        _update_runtime(progress, force=True)
        _append_op('run_task', task['id'], {'ok': False, 'error': str(exc)})
        return {'ok': False, 'error': str(exc)}


def run_task_now(owner: str, task_id: str) -> dict:
    with _exec_lock:
        task = _get_task(task_id)
        if not task.get('enabled', True):
            raise ValueError('任务已停用，请先启用')
        return _execute_task(owner, task)


def _remote_config_from(data: dict) -> tuple:
    with _lock:
        tasks = _load_tasks()
    task_id = str(data.get('taskId') or '')
    base = next((t for t in tasks if t['id'] == task_id), {}).get('remote') or {}
    raw = data.get('remote') if isinstance(data.get('remote'), dict) else {}
    merged = dict(base)
    merged.update(raw)
    if raw.get('keepPassword') and not raw.get('password'):
        merged['password'] = base.get('password', '')
    location = str(data.get('location') or '')
    if location in ('rsync', 'webdav'):
        merged['protocol'] = location
    merged['enabled'] = True
    return remote.normalize_remote(merged, task_id=task_id), task_id


def test_remote(owner: str, data: dict) -> dict:
    cfg, task_id = _remote_config_from(data)
    return remote.test_remote(cfg, task_id)


def browse_remote(owner: str, data: dict) -> dict:
    cfg, _ = _remote_config_from(data)
    return remote.browse_remote(cfg, str(data.get('ref') or ''))


# ---------------------------------------------------------------------------
# 还原与下载
# ---------------------------------------------------------------------------

def _read_file_from_version(paths: dict, node: dict) -> bytes:
    idx_path = paths['chunk_index'] / node['idx'][:2] / node['idx']
    idx_doc = _read_json(idx_path, None)
    if not isinstance(idx_doc, dict) or not isinstance(idx_doc.get('blocks'), list):
        raise ValueError('文件块索引缺失或损坏：%s' % node.get('name'))
    out = bytearray()
    for h, size in idx_doc['blocks']:
        chunk_path = paths['file_pool'] / h[:2] / h
        if not chunk_path.is_file():
            raise ValueError('数据块缺失：%s' % h[:12])
        data = chunk_path.read_bytes()
        if len(data) != size or hashlib.sha256(data).hexdigest() != h:
            raise ValueError('数据块校验失败：%s' % h[:12])
        out.extend(data)
    if hashlib.sha256(out).hexdigest() != node.get('sha'):
        raise ValueError('文件完整性校验失败：%s' % node.get('name'))
    return bytes(out)


def _safe_target(target: Path) -> Path:
    base = root(_owner)
    if '..' in target.parts:
        raise ValueError('还原路径不允许包含 ..')
    _check_inside(target, base)
    if _has_symlink(target, base):
        raise ValueError('还原路径包含符号链接，已拒绝访问')
    return target


def restore(owner: str, data: dict) -> dict:
    task_id = str(data.get('taskId') or '')
    version = str(data.get('version') or '')
    target_raw = str(data.get('target') or '')
    conflict = str(data.get('conflict') or 'skip')
    if conflict not in ('skip', 'overwrite', 'rename'):
        raise ValueError('冲突策略无效')
    if not target_raw:
        raise ValueError('请选择还原目标目录')
    target = _safe_target(resolve_ref(owner, target_raw))
    paths_filter = data.get('paths') or []
    if isinstance(paths_filter, str):
        paths_filter = [p for p in re.split(r'[\n,]+', paths_filter) if p.strip()]
    with _exec_lock:
        task = _get_task(task_id)
        repo = _task_repo(task)
        doc = _load_version(repo, version)
        paths = _repo_paths(repo)
        selected = []
        if not paths_filter:
            selected = list(_iter_tree_files(doc['tree']))
        else:
            for raw in paths_filter:
                rel = str(raw).strip('/')
                if not rel or '..' in rel.split('/'):
                    raise ValueError('还原路径无效')
                node = _node_at(doc['tree'], rel)
                if not isinstance(node, dict):
                    raise ValueError('版本中不存在：%s' % rel)
                if node.get('type') == 'f':
                    selected.append((rel, node))
                elif node.get('type') == 'd':
                    selected.extend(_iter_tree_files(node, rel))
        restored_files, restored_bytes, skipped = 0, 0, 0
        for rel, node in sorted(selected):
            dest = _safe_target(target / rel)
            if dest.exists():
                if conflict == 'skip':
                    skipped += 1
                    continue
                if conflict == 'rename':
                    stem, suffix = os.path.splitext(dest.name)
                    dest = dest.with_name('%s_restore-%s%s' % (stem, version[:14], suffix))
            content = _read_file_from_version(paths, node)
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(dest.name + '.tmp-nasbackup-%d' % os.getpid())
            tmp.write_bytes(content)
            os.replace(tmp, dest)
            try:
                os.utime(dest, (int(node.get('mtime') or time.time()),
                                int(node.get('mtime') or time.time())))
            except OSError:
                pass
            restored_files += 1
            restored_bytes += len(content)
        result = {
            'ok': True, 'version': version, 'target': display_path(owner, target),
            'restoredFiles': restored_files, 'restoredBytes': restored_bytes,
            'skipped': skipped, 'conflict': conflict,
        }
        _append_op('restore', task_id, result)
        return result


def download(owner: str, task_id: str, version: str, rel: str) -> tuple:
    task = _get_task(task_id)
    repo = _task_repo(task)
    doc = _load_version(repo, version)
    rel = (rel or '').strip('/')
    if not rel or '..' in rel.split('/'):
        raise ValueError('文件路径无效')
    node = _node_at(doc['tree'], rel)
    if not isinstance(node, dict) or node.get('type') != 'f':
        raise KeyError('文件不存在于该版本中')
    if int(node.get('size') or 0) > MAX_DOWNLOAD:
        raise ValueError('单文件超过 64 MB，请使用还原功能写入目标目录')
    content = _read_file_from_version(_repo_paths(repo), node)
    ctype = mimetypes.guess_type(rel)[0] or 'application/octet-stream'
    return content, ctype, node['name']


def verify(owner: str, task_id: str) -> dict:
    with _exec_lock:
        task = _get_task(task_id)
        repo = _task_repo(task)
        paths = _repo_paths(repo)
        vfiles = _version_files(repo)
        errors = []
        checked_chunks, checked_idx = set(), set()
        for vpath in vfiles:
            doc = _read_json(vpath, None)
            if not isinstance(doc, dict) or not isinstance(doc.get('tree'), dict):
                errors.append('版本清单损坏：%s' % vpath.name)
                continue
            for rel, node in _iter_tree_files(doc['tree']):
                idx = node.get('idx') or ''
                idx_path = paths['chunk_index'] / idx[:2] / idx
                if not idx_path.is_file():
                    errors.append('缺少块索引：%s' % rel)
                    continue
                if idx not in checked_idx:
                    checked_idx.add(idx)
                    data = idx_path.read_bytes()
                    if hashlib.sha256(data).hexdigest() != idx:
                        errors.append('块索引校验失败：%s' % rel)
                        continue
                    idx_doc = json.loads(data.decode('utf-8'))
                    for h, size in idx_doc.get('blocks') or []:
                        if h in checked_chunks:
                            continue
                        checked_chunks.add(h)
                        cpath = paths['file_pool'] / h[:2] / h
                        if not cpath.is_file():
                            errors.append('缺少数据块：%s' % h[:12])
                            continue
                        blob = cpath.read_bytes()
                        if len(blob) != size or hashlib.sha256(blob).hexdigest() != h:
                            errors.append('数据块校验失败：%s' % h[:12])
        result = {
            'ok': not errors, 'versions': len(vfiles),
            'checkedChunks': len(checked_chunks), 'checkedIndexes': len(checked_idx),
            'errors': errors[:50],
        }
        _append_op('verify', task_id, result)
        return result


# ---------------------------------------------------------------------------
# 调度与状态
# ---------------------------------------------------------------------------

def check_trigger(owner: str) -> None:
    with _lock:
        tasks = _load_tasks()
    now = datetime.datetime.now()
    hhmm = now.strftime('%H:%M')
    minute_key = now.strftime('%Y%m%d%H%M')
    state = _read_json(STATE / 'scheduler.json', {}) or {}
    if state.get('minute') == minute_key:
        return
    state['minute'] = minute_key
    _atomic_write(STATE / 'scheduler.json', json.dumps(state, ensure_ascii=False))
    for task in tasks:
        sched = task.get('schedule') or {}
        if not (task.get('enabled') and sched.get('enabled')):
            continue
        if str(sched.get('time') or '') != hhmm:
            continue
        if sched.get('type') == 'weekly' and int(sched.get('weekday', 0)) != now.weekday():
            continue
        if _runtime['running']:
            log('scheduled task skipped (busy): %s' % task['id'])
            continue
        log('scheduled task triggered: %s' % task['id'])
        try:
            run_task_now(owner, task['id'])
        except Exception as exc:
            log('scheduled task failed %s: %s' % (task['id'], exc))


def _daemon_loop() -> None:
    while True:
        try:
            if _owner:
                if _runtime['running'] and not _exec_lock.locked():
                    # 服务重启后残留的运行中标记
                    _runtime.update({'running': False, 'stage': 'idle', 'message': ''})
                    _save_runtime()
                check_trigger(_owner)
        except Exception as exc:
            log('daemon tick failed: %s' % exc)
        time.sleep(15)


def status(owner: str) -> dict:
    with _lock:
        tasks = _load_tasks()
    items = []
    for task in tasks:
        repo = _task_repo(task)
        st = _version_stats(repo, full=False) if repo.is_dir() else {
            'versionCount': 0, 'poolBytes': 0, 'chunks': 0, 'savedBytes': 0, 'versions': [],
        }
        last = st['versions'][0] if st['versions'] else None
        is_remote = bool((task.get('remote') or {}).get('enabled'))
        items.append({
            'id': task['id'], 'name': task['name'],
            'location': task.get('location', 'local'),
            'source': display_path(owner, Path(task['source'])),
            'target': remote.remote_target(task.get('remote'), task['id']) if is_remote
                      else display_path(owner, Path(task['target'])),
            'repo': display_path(owner, repo),
            'remote': _public_remote(task.get('remote')),
            'enabled': task['enabled'],
            'retention': task['retention'],
            'maxVersions': task['maxVersions'],
            'smartRecycle': task['smartRecycle'],
            'schedule': task['schedule'],
            'lastRunAt': task.get('lastRunAt', 0),
            'versionCount': st['versionCount'],
            'poolBytes': st['poolBytes'],
            'savedBytes': st['savedBytes'],
            'chunks': st['chunks'],
            'readonly': (os.stat(repo).st_mode & 0o222) == 0 if repo.is_dir() else True,
            'lastVersion': last['version'] if last else '',
            'lastSize': last.get('totalSize', 0) if last else 0,
        })
    return {
        'ok': True, 'version': VERSION, 'root': display_path(owner, root(owner)),
        'tasks': items, 'runtime': dict(_runtime),
    }
