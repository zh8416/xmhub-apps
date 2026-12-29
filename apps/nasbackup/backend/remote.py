"""多版本备份 —— 远程目标同步（rsync daemon / WebDAV，GPL-3.0-or-later）。

只把本地内容寻址仓库（<taskId>.nbk）的目录树增量同步到远程，不暴露原始目录结构。
rsync 使用 daemon 协议（默认 873）与 --password-file，命令行中不出现密码；
WebDAV 使用标准 MKCOL / PUT / PROPFIND / DELETE，仅依赖 Python 标准库。
"""
from __future__ import annotations

import base64
import os
import re
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

HOST_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,252}$')
MODULE_RE = re.compile(r'^[A-Za-z0-9_\u4e00-\u9fff][A-Za-z0-9_.\-\u4e00-\u9fff ]{0,63}$')
SEGMENT_RE = re.compile(r'^[A-Za-z0-9_\u4e00-\u9fff][A-Za-z0-9_.\-\u4e00-\u9fff ]{0,80}$')
USER_RE = re.compile(r'^[A-Za-z0-9_.\-@]{1,64}$')
DAV_NS = '{DAV:}'


def _int_port(value, default: int) -> int:
    try:
        port = int(value)
    except (TypeError, ValueError):
        return default
    return port if 1 <= port <= 65535 else default


def normalize_remote(value, existing=None, task_id: str = '') -> dict:
    """规范化远程目标配置；未启用时保留已填字段以便再次启用。"""
    base = (existing or {}).get('remote') or {}
    data = value if isinstance(value, dict) else {}
    protocol = str(data.get('protocol', base.get('protocol', 'rsync')) or 'rsync').strip().lower()
    if protocol not in ('rsync', 'webdav'):
        raise ValueError('远程协议仅支持 rsync 或 WebDAV')
    enabled = bool(data.get('enabled', base.get('enabled', False)))
    host = str(data.get('host', base.get('host', '')) or '').strip()
    module = str(data.get('module', base.get('module', '')) or '').strip()
    rel = str(data.get('path', base.get('path', '')) or '').strip().replace('\\', '/')
    username = str(data.get('username', base.get('username', '')) or '').strip()
    password = str(data.get('password', base.get('password', '')) or '')
    https = bool(data.get('https', base.get('https', False)))
    mirror = bool(data.get('mirror', base.get('mirror', True)))

    default_port = (5006 if https else 5005) if protocol == 'webdav' else 873
    port = _int_port(data.get('port', base.get('port', default_port)), default_port)

    if enabled:
        if not HOST_RE.fullmatch(host):
            raise ValueError('远程主机地址无效（仅允许 IP 或域名）')
        if not MODULE_RE.fullmatch(module):
            raise ValueError('远程共享文件夹 / rsync 模块名无效')
        if not USER_RE.fullmatch(username):
            raise ValueError('远程用户名无效')
        if not password:
            raise ValueError('请填写远程密码')
        rel = rel.strip('/')
        if rel:
            for part in rel.split('/'):
                if not SEGMENT_RE.fullmatch(part):
                    raise ValueError('远端目录路径无效，不能包含 .. 或特殊字符')
        if protocol == 'webdav' and https and port == 5005:
            port = 5006
        elif protocol == 'rsync' and port == 5005:
            port = 873

    return {
        'enabled': enabled,
        'protocol': protocol,
        'host': host,
        'port': port,
        'module': module,
        'path': rel,
        'username': username,
        'password': password,
        'https': https,
        'mirror': mirror,
        'lastSyncAt': base.get('lastSyncAt', 0),
        'lastSyncOk': base.get('lastSyncOk', None),
        'lastSyncError': base.get('lastSyncError', ''),
        'lastSyncedFiles': base.get('lastSyncedFiles', 0),
    }


def remote_target(remote: dict, task_id: str = '') -> str:
    """返回可读的远程目标描述（不含密码）。"""
    if not remote or not remote.get('enabled'):
        return ''
    rel = (remote.get('path') or '').strip('/')
    if not rel and task_id:
        rel = task_id + '.nbk'
    return '%s://%s:%d/%s/%s' % (
        'rsync' if remote.get('protocol') == 'rsync' else ('https' if remote.get('https') else 'http'),
        remote.get('host', ''), int(remote.get('port') or 0),
        remote.get('module', ''), rel,
    )


def _password_file(password: str) -> Path:
    fd, name = tempfile.mkstemp(prefix='nbk-sync-', suffix='.pw')
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(password + '\n')
    except Exception:
        os.unlink(name)
        raise
    return Path(name)


def _rsync_cmd(remote: dict, repo: Path, task_id: str, *, list_only: bool = False,
               module_only: bool = False, pw_file: Path | None = None) -> list:
    rel = (remote.get('path') or '').strip('/')
    if not rel:
        rel = task_id + '.nbk'
    target = '%s@%s::%s/%s/' % (
        remote['username'], remote['host'], remote['module'], '' if module_only else rel)
    cmd = ['/usr/bin/rsync', '--port=%d' % int(remote['port'])]
    if pw_file is not None:
        cmd.append('--password-file=%s' % pw_file)
    if list_only:
        cmd.append(target)
        return cmd
    cmd += ['-rlpt', '--delete', '--partial', '--timeout=120', '--info=progress2']
    cmd += [str(repo) + '/', target]
    return cmd


def _run(cmd: list, timeout: int = 1800) -> tuple:
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return 124, '', '同步超时'
    except OSError as exc:
        return 127, '', str(exc)
    out = proc.stdout.decode('utf-8', 'replace')
    err = proc.stderr.decode('utf-8', 'replace')
    return proc.returncode, out, err


def _dav_url(remote: dict, rel: str = '') -> str:
    base = '%s://%s:%d' % ('https' if remote.get('https') else 'http',
                           remote['host'], int(remote['port']))
    parts = [remote['module']] + ([rel.strip('/')] if rel.strip('/') else [])
    return base + '/' + '/'.join(urllib.parse.quote(p, safe='') for p in parts) + '/'


def _dav_request(remote: dict, method: str, url: str, data=None, depth: str = '') -> tuple:
    headers = {'Authorization': 'Basic ' + base64.b64encode(
        ('%s:%s' % (remote['username'], remote.get('password') or '')).encode('utf-8')
    ).decode('ascii')}
    if depth:
        headers['Depth'] = depth
    if data is not None:
        headers['Content-Type'] = 'application/octet-stream'
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except (urllib.error.URLError, OSError) as exc:
        return 0, str(exc).encode('utf-8')


def _dav_list(remote: dict, rel: str = '') -> dict:
    """PROPFIND Depth:1 返回 {'files': {rel: size}, 'dirs': set(rel)}。"""
    status, body = _dav_request(remote, 'PROPFIND', _dav_url(remote, rel), depth='1')
    files, dirs = {}, set()
    if status not in (200, 207):
        return {'status': status, 'files': files, 'dirs': dirs}
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return {'status': status, 'files': files, 'dirs': dirs}
    base_path = urllib.parse.unquote(urllib.parse.urlparse(_dav_url(remote, rel)).path)
    for resp in root.findall(DAV_NS + 'response'):
        href_el = resp.find(DAV_NS + 'href')
        if href_el is None or not href_el.text:
            continue
        href = urllib.parse.unquote(href_el.text)
        path = urllib.parse.urlparse(href).path
        if not path.startswith(base_path):
            continue
        rest = path[len(base_path):].strip('/')
        if not rest:
            continue
        prop = resp.find('.//' + DAV_NS + 'prop')
        is_dir = prop is not None and prop.find(DAV_NS + 'resourcetype/' + DAV_NS + 'collection') is not None
        if is_dir:
            dirs.add(rest)
        else:
            size_el = prop.find(DAV_NS + 'getcontentlength') if prop is not None else None
            try:
                size = int(size_el.text) if size_el is not None and size_el.text else -1
            except ValueError:
                size = -1
            files[rest] = size
    return {'status': status, 'files': files, 'dirs': dirs}


def _dav_tree(remote: dict, rel: str = '') -> tuple:
    """递归列出远端文件与目录（限制深度与数量，避免异常目录树）。"""
    files, dirs = {}, set()
    queue = [(rel, 0)]
    while queue:
        cur, depth = queue.pop(0)
        if depth > 16:
            continue
        info = _dav_list(remote, cur)
        if info['status'] not in (200, 207):
            return info['status'], files, dirs
        for name, size in info['files'].items():
            files[(cur + '/' + name).strip('/')] = size
        for name in info['dirs']:
            full = (cur + '/' + name).strip('/')
            dirs.add(full)
            queue.append((full, depth + 1))
    return 207, files, dirs


def _dav_ensure_dir(remote: dict, rel: str) -> None:
    """逐级 MKCOL，已存在（405）则忽略。"""
    parts = [p for p in rel.strip('/').split('/') if p]
    cur = ''
    for part in parts:
        cur = (cur + '/' + part).strip('/')
        status, _ = _dav_request(remote, 'MKCOL', _dav_url(remote, cur))
        if status not in (201, 405, 207):
            raise RuntimeError('WebDAV 创建目录 %s 失败（HTTP %s）' % (cur, status))


def _local_files(repo: Path) -> list:
    out = []
    for root, dirs, files in os.walk(repo):
        dirs[:] = [d for d in dirs if not (Path(root) / d).is_symlink()]
        for name in files:
            full = Path(root) / name
            if full.is_symlink():
                continue
            rel = full.relative_to(repo).as_posix()
            out.append((rel, full.stat().st_size, full))
    return sorted(out)


def _sync_rsync(remote: dict, repo: Path, task_id: str, progress_cb=None) -> dict:
    pw = _password_file(remote.get('password') or '') if remote.get('password') else None
    try:
        cmd = _rsync_cmd(remote, repo, task_id, pw_file=pw)
        if progress_cb:
            progress_cb('正在同步到远程 rsync 服务…')
        code, out, err = _run(cmd)
        if code != 0:
            raise RuntimeError((err or out or 'rsync 同步失败').strip()[-400:])
        transferred = 0
        for line in (out + '\n' + err).splitlines():
            if 'sent ' in line and ' bytes' in line:
                match = re.search(r'sent ([\d,]+) bytes', line)
                if match:
                    transferred = int(match.group(1).replace(',', ''))
        return {'ok': True, 'transferredBytes': transferred, 'message': 'rsync 同步完成'}
    finally:
        if pw is not None:
            try:
                pw.unlink()
            except OSError:
                pass


def _sync_webdav(remote: dict, repo: Path, task_id: str, progress_cb=None) -> dict:
    rel = (remote.get('path') or '').strip('/') or (task_id + '.nbk')
    _dav_ensure_dir(remote, rel)
    status, remote_files, remote_dirs = _dav_tree(remote, rel)
    if status not in (200, 207):
        raise RuntimeError('WebDAV 读取远端目录失败（HTTP %s）' % status)
    local = _local_files(repo)
    local_paths = set(rel_path for rel_path, _, _ in local)
    uploaded, skipped, deleted, sent = 0, 0, 0, 0
    total = len(local)
    for idx, (rel_path, size, full) in enumerate(local):
        parent = rel_path.rsplit('/', 1)[0] if '/' in rel_path else ''
        if parent and parent not in remote_dirs:
            _dav_ensure_dir(remote, rel + '/' + parent)
            parts = parent.split('/')
            for i in range(1, len(parts) + 1):
                remote_dirs.add('/'.join(parts[:i]))
        if remote_files.get(rel_path) == size:
            skipped += 1
            continue
        with full.open('rb') as handle:
            code, _ = _dav_request(remote, 'PUT', _dav_url(remote, rel + '/' + rel_path), data=handle)
        if code not in (200, 201, 204):
            raise RuntimeError('WebDAV 上传 %s 失败（HTTP %s）' % (rel_path, code))
        uploaded += 1
        sent += size
        if progress_cb and (idx % 20 == 0 or idx + 1 == total):
            progress_cb('正在同步到 WebDAV（%d / %d）' % (idx + 1, total))
    if remote.get('mirror', True):
        for old in sorted(remote_files):
            if old not in local_paths:
                code, _ = _dav_request(remote, 'DELETE', _dav_url(remote, rel + '/' + old))
                if code in (200, 204):
                    deleted += 1
    return {
        'ok': True, 'uploaded': uploaded, 'skipped': skipped,
        'deleted': deleted, 'transferredBytes': sent,
        'message': 'WebDAV 同步完成（新增 %d、复用 %d、清理 %d）' % (uploaded, skipped, deleted),
    }


def test_remote(remote: dict, task_id: str = '') -> dict:
    """只读探测远程目标可达性，不做任何写入。"""
    if not remote or not remote.get('enabled'):
        raise ValueError('请先启用并填写远程目标')
    try:
        if remote['protocol'] == 'rsync':
            pw = _password_file(remote.get('password') or '') if remote.get('password') else None
            try:
                code, out, err = _run(_rsync_cmd(
                    remote, Path('/'), task_id, list_only=True, module_only=True, pw_file=pw), timeout=20)
                if code not in (0, 23):
                    msg = (err or out or '无法连接 rsync 服务').strip()[-300:]
                    if 'auth failed' in msg.lower():
                        msg = '远程账号或密码错误'
                    return {'ok': False, 'error': msg}
                target_code, _, _ = _run(_rsync_cmd(
                    remote, Path('/'), task_id, list_only=True, pw_file=pw), timeout=20)
                hint = '模块可达，同步时将自动创建备份目录' if target_code != 0 else '模块与备份目录均可访问'
                return {'ok': True, 'message': 'rsync 连接成功：' + hint,
                        'target': remote_target(remote, task_id)}
            finally:
                if pw is not None:
                    try:
                        pw.unlink()
                    except OSError:
                        pass
        rel = (remote.get('path') or '').strip('/') or (task_id + '.nbk')
        status, _ = _dav_request(remote, 'PROPFIND', _dav_url(remote, rel), depth='1')
        if status == 401:
            return {'ok': False, 'error': 'WebDAV 账号或密码错误'}
        if status in (200, 207):
            return {'ok': True, 'message': 'WebDAV 连接成功，备份目录可访问',
                    'target': remote_target(remote, task_id)}
        root_status, _ = _dav_request(remote, 'PROPFIND', _dav_url(remote, ''), depth='1')
        if root_status in (200, 207):
            return {'ok': True, 'message': 'WebDAV 连接成功，共享文件夹可达，同步时将自动创建备份目录',
                    'target': remote_target(remote, task_id)}
        return {'ok': False, 'error': 'WebDAV 连接失败（HTTP %s）' % (status or root_status)}
    except Exception as exc:
        return {'ok': False, 'error': str(exc)[:300]}


def browse_remote(remote: dict, rel: str = '') -> dict:
    """逐层浏览远程目录，返回与 browse_dir 一致的目录列表结构（只读）。"""
    rel = (rel or '').strip('/')
    if rel:
        for part in rel.split('/'):
            if not SEGMENT_RE.fullmatch(part):
                raise ValueError('远程路径无效')
    try:
        if remote['protocol'] == 'rsync':
            pw = _password_file(remote.get('password') or '') if remote.get('password') else None
            try:
                target = '%s@%s::%s/%s/' % (
                    remote['username'], remote['host'], remote['module'], rel)
                cmd = ['/usr/bin/rsync', '--port=%d' % int(remote['port'])]
                if pw is not None:
                    cmd.append('--password-file=%s' % pw)
                cmd.append(target)
                code, out, err = _run(cmd, timeout=25)
                if code not in (0, 23):
                    msg = (err or out or '无法列出远程目录').strip()[-300:]
                    if 'auth failed' in msg.lower():
                        msg = '远程账号或密码错误'
                    return {'ok': False, 'error': msg, 'dirs': []}
                dirs = []
                for line in out.splitlines():
                    line = line.strip()
                    if not line or not line.startswith('d'):
                        continue
                    name = line.split()[-1]
                    if name in ('.', '..'):
                        continue
                    dirs.append({'name': name, 'path': (rel + '/' + name).strip('/')})
                return {'ok': True, 'ref': rel, 'dirs': dirs, 'error': ''}
            finally:
                if pw is not None:
                    try:
                        pw.unlink()
                    except OSError:
                        pass
        info = _dav_list(remote, rel)
        if info['status'] not in (200, 207):
            return {'ok': False, 'error': 'WebDAV 列目录失败（HTTP %s）' % info['status'], 'dirs': []}
        dirs = [{'name': name, 'path': (rel + '/' + name).strip('/')}
                for name in sorted(info['dirs'])]
        return {'ok': True, 'ref': rel, 'dirs': dirs, 'error': ''}
    except Exception as exc:
        return {'ok': False, 'error': str(exc)[:300], 'dirs': []}


def sync_remote(remote: dict, repo: Path, task_id: str, progress_cb=None) -> dict:
    """把本地 nbk 仓库增量同步到远程目标。"""
    if not remote or not remote.get('enabled'):
        return {'ok': True, 'skipped': True}
    try:
        if remote['protocol'] == 'rsync':
            result = _sync_rsync(remote, repo, task_id, progress_cb)
        else:
            result = _sync_webdav(remote, repo, task_id, progress_cb)
        result['target'] = remote_target(remote, task_id)
        return result
    except Exception as exc:
        return {'ok': False, 'error': str(exc)[:400], 'target': remote_target(remote, task_id)}
