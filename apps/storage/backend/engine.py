"""存储与重复文件治理 —— 用户数据目录内的分析与回收站引擎（GPL-3.0-or-later）。

设计约束：
1. 官方 SQLite 索引库一律只读打开（mode=ro），绝不写入 /nas/sys 或 /etc/nas；
2. 所有扫描、预览与文件操作严格限定在机主自己的数据目录
   /home/<owner>/pool0/data/ 及其子目录，系统目录一律排除；
3. 删除类操作只经过本插件自建回收站 .xmhub-trash/，不触碰官方回收站协议；
4. 所有写入操作记录审计日志，永久删除必须带二次确认。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import threading
import time
from pathlib import Path

VERSION = '0.4.15'
BASE = Path('/data/backup/plugins/storage')
STATE = BASE / 'state'
THUMB_DIR = STATE / 'thumbs'
PROXY_DIR = STATE / 'proxy'
SEGMENT_DIR = STATE / 'segments'
SEGMENT_MAX_FILES = 40
SEGMENT_MAX_BYTES = 1536 * 1024 * 1024
SEGMENT_SECONDS = 60
DUP_DB = Path('/nas/sys/dupcheck/dupcache.db')
FINDEX_DIR = Path('/nas/sys/findex')
TRASH_DIR = Path('/nas/sys/system/data/trash')
USER_RE = re.compile(r'^u\d+$')
TRASH_NAME = '.xmhub-trash'
SCAN_RECORD_VERSION = 1
_record_lock = threading.Lock()
THUMB_MAX_FILES = 2000
THUMB_WIDTH = 240
PROXY_MAX_FILES = 60
PROXY_MAX_SIZE = 300 * 1024 * 1024
PROXY_MAX_DURATION = 180
PROXY_TIMEOUT = 180
QUALITY_PRESETS = {
    '1080p': {'width': 1920, 'bitrate': '4M', 'label': '1080P · 4M'},
    '720p': {'width': 1280, 'bitrate': '2M', 'label': '720P · 2M'},
    '480p': {'width': 854, 'bitrate': '1M', 'label': '480P · 1M'},
}
DEFAULT_QUALITY = '720p'

IMAGE_EXTS = {'jpg', 'jpeg', 'png', 'gif', 'webp', 'bmp', 'heic', 'heif', 'avif', 'svg', 'tif', 'tiff'}
VIDEO_EXTS = {'mp4', 'mov', 'mkv', 'avi', 'm4v', 'webm', 'ts', 'm2ts', 'flv', 'wmv', '3gp', 'mpg', 'mpeg'}
PRESET_FILETYPES = {
    'image': {'label': '图片', 'exts': sorted(IMAGE_EXTS)},
    'video': {'label': '视频', 'exts': sorted(VIDEO_EXTS)},
}
MIME_TYPES = {
    'jpg': 'image/jpeg', 'jpeg': 'image/jpeg', 'png': 'image/png', 'gif': 'image/gif',
    'webp': 'image/webp', 'bmp': 'image/bmp', 'svg': 'image/svg+xml', 'avif': 'image/avif',
    'mp4': 'video/mp4', 'm4v': 'video/mp4', 'mov': 'video/quicktime', 'webm': 'video/webm',
    'mkv': 'video/x-matroska', 'avi': 'video/x-msvideo', 'ts': 'video/mp2t',
}

# 系统级保留路径：即便出现在本账号缓存中也不纳入用户数据治理
SYSTEM_DENY = (
    '/data/docker', '/data/minas', '/data/plugin', '/data/etc', '/data/home',
    '/data/backup', '/data/central', '/data/miio_ot', '/data/onetrack',
    '/data/other', '/data/statpoint', '/etc/', '/usr/', '/nas/sys',
    '/log/', '/firmware/', '/upgrade/', '/home/rootx/',
)

_owner = ''


def set_owner(owner: str):
    global _owner
    if USER_RE.fullmatch(owner or ''):
        _owner = owner


def default_root(owner: str) -> str:
    return '/home/%s/pool0/data/' % owner


def display_path(full: str, owner: str) -> str:
    """把绝对路径转换为相对用户数据目录的路径，如 /test/a.jpg。"""
    base = default_root(owner)
    if isinstance(full, str) and full.startswith(base):
        return '/' + full[len(base):]
    return full or ''


def resolve_user_path(owner: str, value: str) -> tuple[Path, str]:
    """把相对路径或绝对路径解析为受控的绝对路径，拒绝越界与符号链接逃逸。"""
    if not USER_RE.fullmatch(owner or ''):
        raise ValueError('无效机主标识')
    text = str(value or '').strip()
    if not text:
        raise ValueError('路径不能为空')
    base = Path(default_root(owner))
    if text.startswith('/home/') or text.startswith(default_root(owner)):
        candidate = Path(text)
    else:
        candidate = base / text.lstrip('/')
    try:
        root = base.resolve(strict=False)
        full = candidate.resolve(strict=False)
    except OSError:
        raise ValueError('路径无效')
    if not full.is_relative_to(root):
        raise ValueError('只能操作用户数据目录内的文件')
    rel = full.relative_to(root).as_posix()
    parts = rel.split('/') if rel else []
    if not rel or any(p in ('', '.', '..') for p in parts) or parts[0] == TRASH_NAME:
        raise ValueError('不允许操作该路径')
    return full, '/' + rel


def file_kind(name: str) -> str:
    ext = Path(str(name or '')).suffix.lower().lstrip('.')
    if ext in IMAGE_EXTS:
        return 'image'
    if ext in VIDEO_EXTS:
        return 'video'
    return 'file'


def mime_of(name: str) -> str:
    ext = Path(str(name or '')).suffix.lower().lstrip('.')
    return MIME_TYPES.get(ext, 'application/octet-stream')


def smart_keep(files: list) -> str:
    """智能保留策略：非隐藏、非备份目录、层级浅、文件名短、修改时间新。"""
    def score(item):
        rel = str(item.get('displayPath') or item.get('path') or '')
        parts = [p for p in rel.strip('/').split('/') if p]
        hidden = any(p.startswith('.') for p in parts)
        backup = any(any(k in p.lower() for k in ('backup', '备份', 'copy', '副本'))
                     for p in parts)
        return (hidden, backup, len(parts), len(str(item.get('name') or '')),
                -(int(item.get('mtime') or 0)))
    return sorted(files, key=score)[0].get('path', '') if files else ''


def filetypes_file(owner: str) -> Path:
    return STATE / ('filetypes-%s.json' % owner)


def read_filetypes(owner: str) -> dict:
    """返回查重文件类型配置；默认勾选图片与视频。"""
    presets = ['image', 'video']
    custom = []
    updated = 0
    path = filetypes_file(owner)
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(raw, dict):
                if isinstance(raw.get('presets'), list):
                    presets = [p for p in raw['presets'] if p in PRESET_FILETYPES]
                if isinstance(raw.get('custom'), list):
                    custom = sorted({str(x).strip().lower().lstrip('*.')
                                     for x in raw['custom']
                                     if re.fullmatch(r'[a-z0-9]{1,12}', str(x).strip().lower().lstrip('*.'))})
                updated = int(raw.get('updatedAt') or 0)
        except (OSError, ValueError):
            pass
    exts = set(custom)
    for key in presets:
        exts.update(PRESET_FILETYPES[key]['exts'])
    return {
        'presets': presets, 'custom': custom, 'exts': sorted(exts),
        'presetDefs': {k: {'label': v['label'], 'exts': v['exts']}
                       for k, v in PRESET_FILETYPES.items()},
        'updatedAt': updated,
    }


def save_filetypes(owner: str, presets: list, custom_text: str = '') -> dict:
    if not USER_RE.fullmatch(owner):
        raise ValueError('无效机主标识')
    if not isinstance(presets, list):
        raise ValueError('预设类型格式不正确')
    clean_presets = sorted({str(p).strip() for p in presets if str(p).strip() in PRESET_FILETYPES})
    text = str(custom_text or '')
    pieces = [p.strip() for p in text.replace('，', ';').split(';') if p.strip()]
    custom = []
    for piece in pieces:
        ext = piece.lower().lstrip('*.').strip()
        if not re.fullmatch(r'[a-z0-9]{1,12}', ext):
            raise ValueError('自定义后缀格式不正确，请用英文分号分隔，如 *.txt;*.md：%s' % piece)
        custom.append(ext)
    custom = sorted(set(custom))
    if not clean_presets and not custom:
        raise ValueError('请至少选择一类预设或填写自定义后缀')
    STATE.mkdir(parents=True, exist_ok=True)
    filetypes_file(owner).write_text(json.dumps({
        'presets': clean_presets, 'custom': custom, 'updatedAt': int(time.time()),
    }, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    log('filetypes updated for %s presets=%s custom=%s' % (owner, ','.join(clean_presets), ','.join(custom)))
    return {'ok': True, 'filetypes': read_filetypes(owner)}


def scope_file(owner: str) -> Path:
    return STATE / ('scope-%s.json' % owner)


def read_scope(owner: str) -> list:
    """返回经过严格校验的扫描根目录列表，默认覆盖机主全部用户数据。"""
    if not USER_RE.fullmatch(owner):
        raise ValueError('无效机主标识')
    base = default_root(owner)
    path = scope_file(owner)
    if not path.is_file():
        return [base]
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
        subs = raw.get('subdirs', []) if isinstance(raw, dict) else []
        if not isinstance(subs, list) or not subs:
            return [base]
        roots = []
        for item in subs:
            if not isinstance(item, str):
                continue
            rel = item.strip().replace('\\', '/').strip('/')
            parts = rel.split('/') if rel else []
            if not rel or any(p in ('.', '..') or not p for p in parts) or '//' in rel:
                continue
            root = base + rel + '/'
            if _in_scope(root, [base]):
                roots.append(root)
        return sorted(set(roots)) or [base]
    except (OSError, ValueError):
        return [base]


def browse_dir(owner: str, value: str) -> dict:
    """逐层列出用户数据目录内真实存在的子文件夹（相对路径，不含隐藏目录与符号链接）。"""
    if not USER_RE.fullmatch(owner):
        raise ValueError('无效机主标识')
    text = str(value or '').strip().lstrip('/')
    root = Path(default_root(owner)).resolve(strict=False)
    if text:
        probe = Path(default_root(owner))
        for part in [p for p in text.split('/') if p]:
            probe = probe / part
            if probe.is_symlink():
                raise ValueError('符号链接目录不可选')
        directory, rel = resolve_user_path(owner, text)
        rel_path = rel.lstrip('/')
    else:
        directory, rel_path = root, ''
    try:
        if not directory.resolve(strict=False).is_relative_to(root):
            raise ValueError('只能浏览用户数据目录内的文件夹')
    except OSError:
        raise ValueError('路径无效')
    if not directory.is_dir():
        raise ValueError('目录不存在')
    entries = []
    for child in directory.iterdir():
        try:
            name = child.name
            if child.is_symlink() or not child.is_dir() or name.startswith('.'):
                continue
            if '/' in name or '\x00' in name:
                continue
            entries.append({'name': name,
                            'path': (rel_path + '/' if rel_path else '') + name})
        except OSError:
            continue
    entries.sort(key=lambda item: item['name'].lower())
    return {'ok': True, 'path': rel_path, 'entries': entries}


def save_scope(owner: str, subdirs: list) -> dict:
    """把扫描范围收窄到机主数据下的一个或多个相对路径（不限层数）；空列表表示全部用户数据。"""
    if not USER_RE.fullmatch(owner):
        raise ValueError('无效机主标识')
    if not isinstance(subdirs, list):
        raise ValueError('目录列表格式不正确')
    base = default_root(owner)
    clean = []
    for item in subdirs:
        if not isinstance(item, str):
            raise ValueError('目录格式不正确')
        raw = item.strip()
        if raw.startswith('/') or '\\' in raw:
            raise ValueError('请填写相对路径，不要以 / 开头：%s' % item)
        rel = raw.strip('/')
        if not rel or '..' in rel.split('/') or '.' in rel.split('/') or '//' in rel:
            raise ValueError('请填写用户数据目录下的相对路径：%s' % item)
        root = base + rel + '/'
        if not _in_scope(root, [base]):
            raise ValueError('不允许扫描系统目录：%s' % item)
        clean.append(rel)
    clean = sorted(set(clean))
    STATE.mkdir(parents=True, exist_ok=True)
    scope_file(owner).write_text(
        json.dumps({'subdirs': clean, 'updatedAt': int(time.time())}, ensure_ascii=False) + '\n',
        encoding='utf-8')
    log('scope updated for %s: %s' % (owner, ','.join(clean) or 'ALL_USER_DATA'))
    return {'ok': True, 'roots': read_scope(owner), 'subdirs': clean}


def scope_options(owner: str) -> list:
    """列出机主数据目录下的文件夹相对路径（不限层数），供界面选择或输入。"""
    path = _findex_db()
    conn = _ro_conn(path) if path else None
    if conn is None or not USER_RE.fullmatch(owner):
        return []
    table = 'index_' + owner
    try:
        exists = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                              (table,)).fetchone()
        if not exists:
            return []
        rows = conn.execute(
            'SELECT id FROM %s WHERE (mode & 61440)=16384 AND substr(name,1,1)!=? LIMIT 500'
            % table, ('.',)).fetchall()
        out = set()
        for (fid,) in rows:
            rel = _path_of(conn, table, fid)
            if rel:
                out.add(rel)
        return sorted(out)[:500]
    except sqlite3.Error:
        return []
    finally:
        conn.close()


def _in_scope(path: str, roots: list) -> bool:
    if not isinstance(path, str) or not path.startswith('/'):
        return False
    if any(path.startswith(d) for d in SYSTEM_DENY):
        return False
    base = ''
    for root in roots:
        if path.startswith(root):
            base = root
            break
    if not base:
        return False
    rel = path[len(base):]
    return not any(part in ('.', '..', TRASH_NAME) for part in rel.split('/') if part)


def log(message: str):
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        with (STATE / 'engine.log').open('a', encoding='utf-8') as fp:
            fp.write('%s %s\n' % (time.strftime('%F %T'), message))
    except OSError:
        pass


def audit(owner: str, action: str, detail: dict, ok: bool = True):
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        record = {'time': int(time.time()), 'owner': owner, 'action': action,
                  'ok': ok, 'detail': detail}
        with (STATE / ('operations-%s.jsonl' % owner)).open('a', encoding='utf-8') as fp:
            fp.write(json.dumps(record, ensure_ascii=False) + '\n')
    except OSError:
        pass


def run(cmd: list, timeout: int = 15):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, '', str(exc)


def _ro_conn(path: Path):
    if not path.is_file():
        return None
    try:
        return sqlite3.connect('file:%s?mode=ro' % path, uri=True, timeout=3)
    except sqlite3.Error:
        return None


def _fmt_size(value) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def capacity() -> list:
    rc, out, _ = run(['df', '-B1', '-P'], timeout=10)
    if rc != 0:
        return []
    interesting = ('/nas/pool0', '/nas/sys', '/data', '/', '/nas/mnt/pa0', '/nas/mnt/pa1')
    rows = []
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 6 or parts[5] not in interesting:
            continue
        total, used, avail = _fmt_size(parts[1]), _fmt_size(parts[2]), _fmt_size(parts[3])
        rows.append({
            'mount': parts[5],
            'total': total,
            'used': used,
            'avail': avail,
            'percent': round(used * 100.0 / total, 1) if total else 0,
        })
    return rows


def duplicates(owner: str, roots: list, limit: int = 30, allowed_exts: set = None) -> dict:
    if not USER_RE.fullmatch(owner):
        return {'groups': [], 'reclaimable': 0, 'available': False}
    if allowed_exts is None:
        allowed_exts = set(read_filetypes(owner)['exts'])
    conn = _ro_conn(DUP_DB)
    if conn is None:
        return {'groups': [], 'reclaimable': 0, 'available': False}
    try:
        group_table = 'dupg_' + owner
        file_table = 'dupf_' + owner
        r1 = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                          (group_table,)).fetchone()
        r2 = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                          (file_table,)).fetchone()
        if not r1 or not r2:
            return {'groups': [], 'reclaimable': 0, 'available': False}
        groups = conn.execute(
            'SELECT size, hash, name FROM %s ORDER BY size * cnt DESC LIMIT ?'
            % group_table, (max(limit * 5, 60),)).fetchall()
        out = []
        reclaimable = 0
        # 过滤掉索引碎片等无扩展名小文件，优先展示真实用户媒体与文档
        for size, digest, name in groups:
            size = _fmt_size(size)
            rows = conn.execute(
                'SELECT path, size, msec FROM %s WHERE size=? AND hash=? ORDER BY path LIMIT 200'
                % file_table, (size, digest)).fetchall()
            kept = []
            for p, s, m in rows:
                if not _in_scope(p, roots):
                    continue
                ext = Path(p).suffix.lower().lstrip('.')
                if ext not in allowed_exts:
                    continue
                kind = file_kind(p)
                rel = display_path(p, owner)
                kept.append({
                    'path': p, 'displayPath': rel, 'name': Path(p).name,
                    'size': _fmt_size(s), 'sizeBytes': int(s or 0), 'mtime': int(m or 0),
                    'kind': kind, 'isImage': kind == 'image', 'isVideo': kind == 'video',
                    'thumbUrl': 'api/thumb?path=' + rel if kind != 'file' else '',
                    'mediaUrl': 'api/media?path=' + rel if kind != 'file' else '',
                })
            if len(kept) < 2:
                continue
            extra = (len(kept) - 1) * size
            reclaimable += extra
            rep = kept[0]
            out.append({
                'id': hashlib.sha1(('%s|%s' % (size, digest)).encode()).hexdigest()[:16],
                'size': size,
                'count': len(kept),
                'reclaimable': extra,
                'name': name or '',
                'displayPath': rep['displayPath'],
                'representative': rep['path'],
                'mtime': rep['mtime'],
                'suggestedKeep': smart_keep(kept),
                'files': kept[:20],
            })
            if len(out) >= limit:
                break
        return {'groups': out, 'reclaimable': reclaimable, 'available': True}
    except sqlite3.Error as exc:
        log('duplicates query failed: %s' % exc)
        return {'groups': [], 'reclaimable': 0, 'available': False}
    finally:
        conn.close()


def _findex_db() -> Path | None:
    files = sorted(FINDEX_DIR.glob('findex-*.db'))
    return files[-1] if files else None


def _path_of(conn, table: str, file_id: int, depth: int = 10) -> str:
    parts = []
    cur = file_id
    for _ in range(depth):
        row = conn.execute('SELECT parent, name FROM %s WHERE id=?' % table, (cur,)).fetchone()
        if not row:
            break
        parent, name = row
        if name:
            parts.append(name)
        if not parent or parent <= 0 or parent == cur:
            break
        cur = parent
    return '/'.join(reversed(parts))


def largest_files(owner: str, roots: list, limit: int = 20) -> dict:
    if not USER_RE.fullmatch(owner):
        return {'files': [], 'available': False}
    path = _findex_db()
    conn = _ro_conn(path) if path else None
    if conn is None:
        return {'files': [], 'available': False}
    table = 'index_' + owner
    try:
        exists = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                              (table,)).fetchone()
        if not exists:
            return {'files': [], 'available': False}
        rows = conn.execute(
            'SELECT id, name, size, suffix, msec FROM %s '
            'WHERE (mode & 61440)=32768 AND substr(name,1,1)!=? '
            'ORDER BY size DESC LIMIT ?' % table, ('.', max(limit * 6, 120))).fetchall()
        out = []
        for fid, name, size, suffix, msec in rows:
            relative = _path_of(conn, table, fid)
            full = default_root(owner) + relative if relative else ''
            if not _in_scope(full, roots):
                continue
            disp = display_path(full, owner)
            dir_part = disp[:disp.rfind('/')] if '/' in disp else ''
            out.append({
                'id': fid,
                'name': name or '',
                'path': full,
                'displayPath': disp,
                'displayDir': dir_part or '/',
                'size': _fmt_size(size),
                'sizeBytes': int(size or 0),
                'suffix': (suffix or '').lower(),
                'mtime': int(msec or 0),
            })
            if len(out) >= limit:
                break
        return {'files': out, 'available': True}
    except sqlite3.Error as exc:
        log('largest files query failed: %s' % exc)
        return {'files': [], 'available': False}
    finally:
        conn.close()


def _dir_id(conn, table: str, rel: str):
    cur = 0
    for part in rel.split('/'):
        if not part:
            return None
        row = conn.execute(
            'SELECT id FROM %s WHERE parent=? AND name=? AND (mode & 61440)=40960 LIMIT 1'
            % table, (cur, part)).fetchone()
        if not row:
            return None
        cur = row[0]
    return cur


def type_breakdown(owner: str, subdirs: list, limit: int = 12) -> list:
    path = _findex_db()
    conn = _ro_conn(path) if path else None
    if conn is None or not USER_RE.fullmatch(owner):
        return []
    table = 'index_' + owner
    try:
        exists = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                              (table,)).fetchone()
        if not exists:
            return []
        merged = {}
        targets = []
        for rel in (subdirs or []):
            did = _dir_id(conn, table, rel)
            if did is not None:
                targets.append(did)
        if subdirs and not targets:
            return []
        if targets:
            sql = (
                'WITH RECURSIVE sub(id) AS ('
                'SELECT id FROM %s WHERE id IN (%s) '
                'UNION ALL '
                'SELECT c.id FROM %s c JOIN sub s ON c.parent=s.id) '
                'SELECT COALESCE(NULLIF(suffix,?), ?) AS kind, COUNT(*), SUM(size) '
                'FROM %s WHERE id IN (SELECT id FROM sub) '
                'AND (mode & 61440)=32768 AND substr(name,1,1)!=? '
                'GROUP BY kind'
            ) % (table, ','.join('?' * len(targets)), table, table)
            rows = conn.execute(sql, list(targets) + ['', '无扩展名', '.']).fetchall()
        else:
            sql = (
                'SELECT COALESCE(NULLIF(suffix,?), ?) AS kind, COUNT(*), SUM(size) '
                'FROM %s WHERE (mode & 61440)=32768 AND substr(name,1,1)!=? '
                'GROUP BY kind'
            ) % table
            rows = conn.execute(sql, ('', '无扩展名', '.')).fetchall()
        for kind, cnt, size in rows:
            k = str(kind or '')
            item = merged.setdefault(k, {'kind': k, 'count': 0, 'size': 0})
            item['count'] += _fmt_size(cnt)
            item['size'] += _fmt_size(size)
        return sorted(merged.values(), key=lambda x: x['size'], reverse=True)[:limit]
    except sqlite3.Error:
        return []
    finally:
        conn.close()


def plugin_trash_dir(owner: str) -> Path:
    return Path(default_root(owner)) / TRASH_NAME


def plugin_trash_file(owner: str) -> Path:
    return STATE / ('plugin-trash-%s.json' % owner)


def _read_plugin_trash(owner: str) -> list:
    try:
        raw = json.loads(plugin_trash_file(owner).read_text(encoding='utf-8'))
        return list(raw.get('items', [])) if isinstance(raw, dict) else []
    except (OSError, ValueError):
        return []


def _write_plugin_trash(owner: str, items: list):
    STATE.mkdir(parents=True, exist_ok=True)
    tmp = plugin_trash_file(owner).with_suffix('.tmp')
    tmp.write_text(json.dumps({'items': items}, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    os.replace(tmp, plugin_trash_file(owner))


def plugin_trash_items(owner: str) -> list:
    if not USER_RE.fullmatch(owner or ''):
        return []
    items = _read_plugin_trash(owner)
    out = []
    for item in items:
        name = str(item.get('trashName') or '')
        full = plugin_trash_dir(owner) / name if name else None
        if not full or not full.is_file():
            continue
        origin = str(item.get('origin') or '')
        kind = file_kind(origin)
        out.append({
            'id': item.get('id'), 'origin': origin, 'name': Path(origin).name,
            'size': _fmt_size(item.get('size')), 'deletedAt': _fmt_size(item.get('deletedAt')),
            'groupId': item.get('groupId') or '', 'trashName': name,
            'kind': kind, 'isImage': kind == 'image', 'isVideo': kind == 'video',
            'thumbUrl': 'api/thumb?path=' + TRASH_NAME + '/' + name if kind != 'file' and name else '',
        })
    out.sort(key=lambda x: x['deletedAt'], reverse=True)
    return out


def _record_file(owner: str) -> Path:
    return STATE / ('cache-%s.json' % owner)


def _load_record(owner: str):
    """读取持久化的扫描记录；不存在或损坏时返回 None。"""
    path = _record_file(owner)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _save_record(owner: str, data: dict):
    """原子写入扫描记录，确保忽略/删除后的记录在插件或 NAS 重启后仍保留。"""
    path = _record_file(owner)
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix('.tmp')
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        os.replace(tmp, path)
    except OSError as exc:
        log('save scan record failed: %s' % exc)


def _record_matches(data: dict, roots: list, ft: dict) -> bool:
    if not isinstance(data, dict) or not isinstance(data.get('duplicates'), dict):
        return False
    if data.get('recordVersion') != SCAN_RECORD_VERSION:
        return False
    scope = data.get('scope') or {}
    if scope.get('roots') != roots:
        return False
    rec_ft = data.get('filetypes') or {}
    return (rec_ft.get('updatedAt') == ft.get('updatedAt') and
            rec_ft.get('exts') == ft.get('exts'))


def _dup_reclaimable(dup: dict):
    total = 0
    for group in dup.get('groups') or []:
        extra = group.get('reclaimable')
        if extra is None:
            extra = max(0, (int(group.get('count') or 1) - 1)) * int(group.get('size') or 0)
        total += max(0, int(extra or 0))
    dup['reclaimable'] = total


def _record_drop_group(owner: str, group_id: str) -> bool:
    gid = str(group_id or '').strip()
    if not gid:
        return False
    with _record_lock:
        record = _load_record(owner)
        if not record:
            return False
        dup = record.get('duplicates')
        if not isinstance(dup, dict) or not isinstance(dup.get('groups'), list):
            return False
        groups = dup['groups']
        kept = [g for g in groups if str((g or {}).get('id') or '') != gid]
        if len(kept) == len(groups):
            return False
        dup['groups'] = kept
        _dup_reclaimable(dup)
        record['duplicates'] = dup
        _save_record(owner, record)
        return True


def ignore_group(owner: str, group_id: str) -> dict:
    """把重复组从持久化扫描记录中移除；重新扫描前不会再出现。"""
    if not USER_RE.fullmatch(owner or ''):
        raise ValueError('无效机主标识')
    gid = str(group_id or '').strip()
    if not gid:
        raise ValueError('缺少重复组标识')
    with _record_lock:
        record = _load_record(owner)
        if not record:
            raise ValueError('扫描记录不存在，请先重新扫描')
        dup = record.get('duplicates')
        if record.get('recordVersion') != SCAN_RECORD_VERSION or not isinstance(dup, dict) or not isinstance(dup.get('groups'), list):
            raise ValueError('扫描记录需要更新，请重新扫描')
        groups = dup['groups']
        kept = [g for g in groups if str((g or {}).get('id') or '') != gid]
        if len(kept) != len(groups):
            dup['groups'] = kept
            _dup_reclaimable(dup)
            record['duplicates'] = dup
            _save_record(owner, record)
            log('ignored duplicate group %s for %s' % (gid, owner))
        return {'ok': True, 'ignored': gid, 'groups': len(kept),
                'reclaimable': int(dup.get('reclaimable') or 0)}


def _record_remove_paths(owner: str, rels: list) -> bool:
    """永久删除文件后同步精简扫描记录，避免已删文件仍留在重复/大文件记录中。"""
    wanted = {str(r or '').strip() for r in rels if str(r or '').strip()}
    if not wanted:
        return False
    with _record_lock:
        record = _load_record(owner)
        if not record:
            return False
        changed = False
        dup = record.get('duplicates')
        if isinstance(dup, dict) and isinstance(dup.get('groups'), list):
            new_groups = []
            for group in dup['groups']:
                if not isinstance(group, dict):
                    continue
                files = group.get('files')
                if not isinstance(files, list):
                    new_groups.append(group)
                    continue
                kept = [f for f in files if str((f or {}).get('displayPath') or '') not in wanted]
                if len(kept) == len(files):
                    new_groups.append(group)
                    continue
                changed = True
                if len(kept) < 2:
                    continue
                updated = dict(group)
                updated['files'] = kept
                updated['count'] = len(kept)
                updated['reclaimable'] = max(0, len(kept) - 1) * int(group.get('size') or 0)
                updated['suggestedKeep'] = smart_keep(kept)
                updated['representative'] = kept[0].get('path') or updated.get('representative') or ''
                updated['displayPath'] = kept[0].get('displayPath') or updated.get('displayPath') or ''
                updated['mtime'] = kept[0].get('mtime') or updated.get('mtime') or 0
                new_groups.append(updated)
            if changed:
                dup['groups'] = new_groups
                _dup_reclaimable(dup)
                record['duplicates'] = dup
        largest = record.get('largest')
        if isinstance(largest, dict) and isinstance(largest.get('files'), list):
            kept = [f for f in largest['files']
                    if str((f or {}).get('displayPath') or '') not in wanted]
            if len(kept) != len(largest['files']):
                largest['files'] = kept
                record['largest'] = largest
                changed = True
        if changed:
            _save_record(owner, record)
        return changed


def delete_file(owner: str, value: str) -> dict:
    """永久删除单个用户数据文件（需前端二次确认），并记录审计日志。"""
    if not USER_RE.fullmatch(owner):
        raise ValueError('无效机主标识')
    full, rel = resolve_user_path(owner, value)
    if not _in_scope(str(full), read_scope(owner)):
        raise ValueError('该文件不在当前扫描范围内')
    if not full.is_file():
        raise ValueError('文件不存在或已移除')
    size = full.stat().st_size
    full.unlink()
    _record_remove_paths(owner, [rel])
    audit(owner, 'delete_file', {'path': rel, 'size': size}, True)
    log('deleted file %s size=%d' % (rel, size))
    return {'ok': True, 'deleted': rel, 'size': size}


def move_to_trash(owner: str, paths: list, group_id: str = '') -> dict:
    if not USER_RE.fullmatch(owner or ''):
        raise ValueError('无效机主标识')
    if not isinstance(paths, list) or not paths:
        raise ValueError('请先勾选需要移出的文件')
    trash = plugin_trash_dir(owner)
    STATE.mkdir(parents=True, exist_ok=True)
    trash.mkdir(parents=True, exist_ok=True)
    os.chmod(trash, 0o700)
    items = _read_plugin_trash(owner)
    now = int(time.time())
    moved, missing = [], []
    for idx, value in enumerate(paths):
        if not isinstance(value, str):
            continue
        full, rel = resolve_user_path(owner, value)
        if not full.is_file():
            missing.append(rel)
            continue
        stat = full.stat()
        dest_name = '%d_%d_%s' % (now, idx, full.name)
        dest = trash / dest_name
        suffix = 1
        while dest.exists():
            dest = trash / ('%d_%d_%d_%s' % (now, idx, suffix, full.name))
            suffix += 1
        os.rename(full, dest)
        record = {
            'id': hashlib.sha1(('%s|%s|%s' % (rel, now, idx)).encode()).hexdigest()[:16],
            'origin': rel, 'trashName': dest.name, 'size': stat.st_size,
            'mtime': int(stat.st_mtime), 'deletedAt': now, 'groupId': str(group_id or '')[:40],
        }
        items.append(record)
        moved.append({'origin': rel, 'id': record['id']})
    _write_plugin_trash(owner, items)
    audit(owner, 'move_to_trash', {'moved': moved, 'missing': missing, 'groupId': group_id})
    if not moved:
        raise ValueError('所选文件已不存在或不在允许范围内')
    if group_id:
        _record_drop_group(owner, str(group_id))
    return {'ok': True, 'moved': moved, 'missing': missing,
            'reclaimed': sum(x['size'] for x in _read_plugin_trash(owner) if x.get('id') in
                             {m['id'] for m in moved})}


def restore_from_trash(owner: str, ids: list) -> dict:
    if not USER_RE.fullmatch(owner or ''):
        raise ValueError('无效机主标识')
    if not isinstance(ids, list) or not ids:
        raise ValueError('请先选择要还原的项目')
    wanted = {str(x) for x in ids}
    items = _read_plugin_trash(owner)
    keep, restored, blocked = [], [], []
    base = Path(default_root(owner))
    for item in items:
        if str(item.get('id')) not in wanted:
            keep.append(item)
            continue
        trash_file = plugin_trash_dir(owner) / str(item.get('trashName') or '')
        rel = str(item.get('origin') or '')
        try:
            target, _ = resolve_user_path(owner, rel)
        except ValueError:
            keep.append(item)
            blocked.append({'origin': rel, 'reason': '原路径不在允许范围内'})
            continue
        if not trash_file.is_file():
            blocked.append({'origin': rel, 'reason': '回收站文件已丢失'})
            continue
        if target.exists():
            keep.append(item)
            blocked.append({'origin': rel, 'reason': '原位置已有同名文件'})
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        os.rename(trash_file, target)
        restored.append(rel)
    _write_plugin_trash(owner, keep)
    audit(owner, 'restore', {'restored': restored, 'blocked': blocked})
    return {'ok': True, 'restored': restored, 'blocked': blocked}


def purge_from_trash(owner: str, ids: list, confirm: bool = False) -> dict:
    if not USER_RE.fullmatch(owner or ''):
        raise ValueError('无效机主标识')
    if not confirm:
        raise ValueError('永久删除需要二次确认')
    if not isinstance(ids, list) or not ids:
        raise ValueError('请先选择要永久删除的项目')
    wanted = {str(x) for x in ids}
    items = _read_plugin_trash(owner)
    keep, purged, missing = [], [], []
    for item in items:
        if str(item.get('id')) not in wanted:
            keep.append(item)
            continue
        trash_file = plugin_trash_dir(owner) / str(item.get('trashName') or '')
        if trash_file.is_file():
            os.unlink(trash_file)
            purged.append(str(item.get('origin') or ''))
        else:
            missing.append(str(item.get('origin') or ''))
    _write_plugin_trash(owner, keep)
    audit(owner, 'purge', {'purged': purged, 'missing': missing})
    return {'ok': True, 'purged': purged, 'missing': missing}


def _trim_thumb_cache():
    try:
        files = sorted(THUMB_DIR.glob('*.jpg'), key=lambda p: p.stat().st_mtime)
        excess = len(files) - THUMB_MAX_FILES
        for path in files[:max(0, excess)]:
            path.unlink(missing_ok=True)
    except OSError:
        pass


def thumbnail_bytes(owner: str, value: str) -> tuple[bytes, str]:
    full, rel = resolve_user_path(owner, value)
    if not full.is_file():
        raise ValueError('文件不存在')
    kind = file_kind(full.name)
    if kind == 'file':
        raise ValueError('该文件不支持生成缩略图')
    stat = full.stat()
    key = hashlib.sha1(('%s|%s|%s' % (rel, stat.st_size, int(stat.st_mtime))).encode()).hexdigest()
    THUMB_DIR.mkdir(parents=True, exist_ok=True)
    out = THUMB_DIR / (key + '.jpg')
    if not out.is_file():
        cmd = ['ffmpeg', '-y', '-loglevel', 'error']
        if kind == 'video':
            cmd += ['-ss', '1']
        cmd += ['-i', str(full), '-frames:v', '1', '-vf', 'scale=%d:-2' % THUMB_WIDTH,
                '-q:v', '5', str(out)]
        rc, _, err = run(cmd, timeout=20)
        if rc != 0 or not out.is_file():
            raise ValueError('无法生成缩略图：' + (err or '格式不受支持')[:120])
        _trim_thumb_cache()
    return out.read_bytes(), 'image/jpeg'


_hw_lock = threading.Lock()
_hw_cache = None
_proxy_lock = threading.Lock()
_proxy_jobs: dict = {}
_proc_lock = threading.Lock()
_active_proc = None
_active_key = ''


def hw_decode_available() -> bool:
    """检测设备是否具备 V4L2 M2M 硬解/硬编能力，结果进程内缓存。"""
    global _hw_cache
    if _hw_cache is not None:
        return _hw_cache
    with _hw_lock:
        if _hw_cache is not None:
            return _hw_cache
        ok = False
        try:
            nodes = list(Path('/dev').glob('video[0-9]*'))
            rc_d, out_d, _ = run(['ffmpeg', '-nostdin', '-hide_banner', '-decoders'], timeout=12)
            rc_e, out_e, _ = run(['ffmpeg', '-nostdin', '-hide_banner', '-encoders'], timeout=12)
            ok = (bool(nodes) and rc_d == 0 and rc_e == 0 and
                  'h264_v4l2m2m' in out_d and 'h264_v4l2m2m' in out_e)
        except OSError:
            ok = False
        _hw_cache = ok
        return ok


def settings_file(owner: str) -> Path:
    return STATE / ('settings-%s.json' % owner)


DEFAULT_QUALITY_OPTIONS = ('direct',) + tuple(QUALITY_PRESETS.keys())


def read_settings(owner: str) -> dict:
    """返回插件配置；默认关闭 NAS 代理转码，默认原片直出。"""
    enabled = False
    quality = 'direct'
    path = settings_file(owner)
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(raw, dict):
                if 'previewHwDecode' in raw:
                    enabled = bool(raw['previewHwDecode'])
                if str(raw.get('defaultQuality') or '') in DEFAULT_QUALITY_OPTIONS:
                    quality = str(raw['defaultQuality'])
        except (OSError, ValueError):
            pass
    return {'previewHwDecode': enabled, 'defaultQuality': quality,
            'hwDecodeAvailable': hw_decode_available()}


def save_settings(owner: str, preview_hw_decode=None, default_quality=None) -> dict:
    if not USER_RE.fullmatch(owner):
        raise ValueError('无效机主标识')
    existing = read_settings(owner)
    enabled = existing['previewHwDecode'] if preview_hw_decode is None else bool(preview_hw_decode)
    quality = existing['defaultQuality'] if default_quality is None else str(default_quality)
    if quality not in DEFAULT_QUALITY_OPTIONS:
        raise ValueError('默认画质档位无效')
    STATE.mkdir(parents=True, exist_ok=True)
    tmp = settings_file(owner).with_suffix('.tmp')
    tmp.write_text(json.dumps({'previewHwDecode': enabled, 'defaultQuality': quality,
                               'updatedAt': int(time.time())},
                              ensure_ascii=False) + '\n', encoding='utf-8')
    os.replace(tmp, settings_file(owner))
    return read_settings(owner)


def probe_video(full: Path) -> dict:
    rc, out, _ = run(['ffprobe', '-v', 'error', '-show_entries',
                      'stream=codec_type,codec_name,profile,pix_fmt,width,height,bit_rate',
                      '-show_entries', 'format=duration,size', '-of', 'json', str(full)], timeout=15)
    if rc != 0:
        return {}
    try:
        raw = json.loads(out)
    except ValueError:
        return {}
    streams = raw.get('streams') or []
    video = next((s for s in streams if s.get('codec_type') == 'video'), {})
    fmt = raw.get('format') or {}

    def _int(value):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return 0

    return {'codec': str(video.get('codec_name') or ''),
            'profile': str(video.get('profile') or ''),
            'pixFmt': str(video.get('pix_fmt') or ''),
            'width': _int(video.get('width')),
            'height': _int(video.get('height')),
            'bitRate': _int(video.get('bit_rate') or fmt.get('bit_rate')),
            'duration': _int(fmt.get('duration')),
            'size': _int(fmt.get('size'))}


def _browser_friendly(info: dict) -> bool:
    """浏览器通常可硬件解码的 H.264 8bit 1080p 以内温和码率，直接播放原片。"""
    if info.get('codec') != 'h264':
        return False
    if info.get('pixFmt') not in ('', 'yuv420p'):
        return False
    profile = (info.get('profile') or '').lower()
    if 'high 10' in profile or 'high 4' in profile:
        return False
    if not any(k in profile for k in ('baseline', 'main', 'high')):
        return False
    if info.get('width', 0) > 1920 or info.get('height', 0) > 1080:
        return False
    if info.get('bitRate', 0) > 10000000:
        return False
    return True


def _proxy_key(rel: str, stat, quality: str = DEFAULT_QUALITY) -> str:
    return hashlib.sha1(('%s|%s|%s|%s' % (rel, stat.st_size, int(stat.st_mtime), quality)).encode()).hexdigest()


def _set_job(key: str, **updates):
    with _proxy_lock:
        job = _proxy_jobs.get(key)
        if job is not None:
            job.update(updates)


def _trim_proxy_cache():
    try:
        files = sorted(PROXY_DIR.glob('*.mp4'), key=lambda p: p.stat().st_mtime)
        excess = len(files) - PROXY_MAX_FILES
        for path in files[:max(0, excess)]:
            path.unlink(missing_ok=True)
        with _proxy_lock:
            for key, job in list(_proxy_jobs.items()):
                if job.get('status') != 'running':
                    _proxy_jobs.pop(key, None)
    except OSError:
        pass


def _cancel_active() -> bool:
    """强制终止当前转码子进程并清理临时文件，避免 VPU 长期被占用。"""
    global _active_proc, _active_key
    with _proc_lock:
        proc, key = _active_proc, _active_key
        _active_proc, _active_key = None, ''
    if proc is not None:
        try:
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=5)
        except Exception:
            pass
    if key:
        with _proxy_lock:
            _proxy_jobs.pop(key, None)
        for suffix in ('.video.mp4', '.tmp.mp4'):
            try:
                (PROXY_DIR / (key + suffix)).unlink(missing_ok=True)
            except OSError:
                pass
    return bool(key)


def cancel_active_transcode() -> bool:
    cancelled = _cancel_active()
    if cancelled:
        log('active proxy transcode cancelled')
    return cancelled


def _run_hw_transcode(full: Path, key: str, info: dict, quality: str):
    """软解 + V4L2 M2M 硬编 H.264 代理（实测比 V4L2 硬解+硬编快约 1.7 倍），再封装原音轨。"""
    global _active_proc, _active_key
    _cancel_active()
    PROXY_DIR.mkdir(parents=True, exist_ok=True)
    tmp_video = PROXY_DIR / (key + '.video.mp4')
    tmp_out = PROXY_DIR / (key + '.tmp.mp4')
    out = PROXY_DIR / (key + '.mp4')
    preset = QUALITY_PRESETS.get(quality, QUALITY_PRESETS[DEFAULT_QUALITY])
    duration = max(1, int(info.get('duration') or 0))
    target = min(PROXY_MAX_DURATION, duration)
    cmd = ['ffmpeg', '-nostdin', '-y', '-loglevel', 'error', '-threads', '4',
           '-progress', 'pipe:1', '-nostats',
           '-i', str(full), '-an', '-map', '0:v:0',
           '-vf', 'scale=min(%d\\,iw):-2:flags=fast_bilinear' % preset['width'],
           '-c:v', 'h264_v4l2m2m', '-b:v', preset['bitrate'], '-pix_fmt', 'yuv420p',
           '-t', str(PROXY_MAX_DURATION), str(tmp_video)]
    proc = None
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, encoding='utf-8', errors='replace')
        with _proc_lock:
            _active_proc, _active_key = proc, key
        started = time.time()
        while True:
            line = proc.stdout.readline()
            if not line:
                break
            line = line.strip()
            if line.startswith('out_time_ms='):
                try:
                    # ffmpeg 6 的 out_time_ms 实际单位为微秒
                    micros = int(line.split('=', 1)[1])
                    pct = min(95, int(micros / (target * 1000000) * 95))
                    _set_job(key, progress=pct)
                except (ValueError, ZeroDivisionError):
                    pass
            elif line == 'progress=end':
                break
            if time.time() - started > PROXY_TIMEOUT:
                proc.kill()
                raise RuntimeError('转码超时')
        _, stderr = proc.communicate(timeout=30)
        if proc.returncode != 0 or not tmp_video.is_file() or tmp_video.stat().st_size < 1024:
            raise RuntimeError((stderr or '视频硬解转码失败').strip()[:200])
        _set_job(key, progress=96)
        mux = ['ffmpeg', '-nostdin', '-y', '-loglevel', 'error',
               '-i', str(tmp_video), '-i', str(full),
               '-map', '0:v:0', '-map', '1:a:0?',
               '-c:v', 'copy', '-c:a', 'aac', '-b:a', '128k',
               '-shortest', '-movflags', '+faststart', str(tmp_out)]
        rc, _, err = run(mux, timeout=120)
        if rc == 0 and tmp_out.is_file() and tmp_out.stat().st_size > 1024:
            os.replace(tmp_out, out)
            tmp_video.unlink(missing_ok=True)
        else:
            os.replace(tmp_video, out)
            log('proxy audio mux skipped: ' + (err or 'no audio')[:120])
        _trim_proxy_cache()
        _set_job(key, status='done', progress=100)
    except Exception as exc:
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
                proc.communicate(timeout=5)
            except Exception:
                pass
        tmp_video.unlink(missing_ok=True)
        tmp_out.unlink(missing_ok=True)
        log('proxy transcode failed %s: %s' % (key, exc))
        _set_job(key, status='error', error=str(exc)[:200])
    finally:
        with _proc_lock:
            if _active_proc is proc:
                _active_proc, _active_key = None, ''


def preview_plan(owner: str, value: str, quality: str = '') -> dict:
    """返回视频预览方案：direct 原片 / proxy 代理 / transcoding 转码中。"""
    full, rel = resolve_user_path(owner, value)
    if not full.is_file():
        raise ValueError('文件不存在')
    settings = read_settings(owner)
    raw_q = str(quality or DEFAULT_QUALITY).lower()
    q = raw_q if raw_q in QUALITY_PRESETS else DEFAULT_QUALITY
    preset = QUALITY_PRESETS[q]
    base = {'ok': True, 'action': 'direct', 'reason': '', 'key': '', 'progress': 0,
            'quality': raw_q, 'qualityLabel': preset['label'],
            'duration': round(float(probe_video(full).get('duration') or 0), 2),
            'hwDecode': settings['previewHwDecode'], 'hwAvailable': settings['hwDecodeAvailable']}
    if file_kind(full.name) != 'video' or raw_q == 'direct':
        return base
    if not settings['previewHwDecode']:
        return {**base, 'reason': '预览硬解已关闭，原片直出'}
    if not settings['hwDecodeAvailable']:
        return {**base, 'reason': '设备不支持 V4L2 硬解，原片直出'}
    stat = full.stat()
    if stat.st_size > PROXY_MAX_SIZE:
        return {**base, 'reason': '文件超过 300 MB，为避免长时间转码使用原片直出'}
    key = _proxy_key(rel, stat, q)
    out = PROXY_DIR / (key + '.mp4')
    if out.is_file() and out.stat().st_size > 1024:
        return {**base, 'action': 'proxy', 'key': key,
                'proxySize': out.stat().st_size,
                'duration': round(float(probe_video(out).get('duration') or base['duration']), 2),
                'reason': 'NAS 代理已缓存'}
    info = probe_video(full)
    if not info.get('codec'):
        return {**base, 'reason': '无法读取视频编码，原片直出'}
    if 0 < info.get('duration', 0) > PROXY_MAX_DURATION:
        return {**base, 'reason': '视频超过 3 分钟，原片直出'}
    if _browser_friendly(info) and q == DEFAULT_QUALITY:
        return {**base, 'reason': '原片已是浏览器兼容 H.264，无需转码'}
    with _proxy_lock:
        running = [k for k, job in _proxy_jobs.items()
                   if job['status'] == 'running' and time.time() - job['started'] < PROXY_TIMEOUT + 60]
        other = next((k for k in running if k != key), None)
    if other:
        cancel_active_transcode()
        with _proxy_lock:
            _proxy_jobs.pop(other, None)
    with _proxy_lock:
        job = _proxy_jobs.get(key)
        if job and job['status'] == 'done' and out.is_file():
            return {**base, 'action': 'proxy', 'key': key,
                    'proxySize': out.stat().st_size,
                    'duration': round(float(probe_video(out).get('duration') or base['duration']), 2),
                    'reason': 'NAS 代理已缓存'}
        if not job or job['status'] != 'running':
            _proxy_jobs[key] = {'status': 'running', 'progress': 0,
                                'error': '', 'started': time.time()}
            threading.Thread(target=_run_hw_transcode,
                             args=(full, key, info, q), daemon=True).start()
            return {**base, 'action': 'transcoding', 'key': key, 'progress': 0,
                    'reason': '正在生成 %s 代理，先播放原片…' % preset['label']}
        return {**base, 'action': 'transcoding', 'key': key, 'progress': job['progress'],
                'reason': '正在生成 %s 代理，先播放原片…' % preset['label']}


def preview_progress(owner: str, key: str) -> dict:
    if not USER_RE.fullmatch(owner or '') or not re.fullmatch(r'[0-9a-f]{40}', str(key or '')):
        raise ValueError('无效的转码任务')
    out = PROXY_DIR / (key + '.mp4')
    with _proxy_lock:
        job = dict(_proxy_jobs.get(key) or {})
    if job.get('status') == 'error':
        return {'ok': True, 'action': 'direct', 'progress': 0,
                'reason': '转码失败：' + str(job.get('error') or '未知原因')}
    if out.is_file() and out.stat().st_size > 1024:
        return {'ok': True, 'action': 'proxy', 'key': key, 'progress': 100,
                'proxySize': out.stat().st_size,
                'duration': round(float(probe_video(out).get('duration') or 0), 2),
                'reason': 'NAS 代理已就绪'}
    if job.get('status') == 'running':
        return {'ok': True, 'action': 'transcoding', 'key': key,
                'progress': int(job.get('progress') or 0),
                'reason': '正在生成 NAS 代理…'}
    return {'ok': True, 'action': 'direct', 'progress': 0,
            'reason': '转码未完成，原片直出'}


def proxy_path(key: str) -> Path:
    if not re.fullmatch(r'[0-9a-f]{40}', str(key or '')):
        raise ValueError('无效的代理标识')
    out = PROXY_DIR / (key + '.mp4')
    if not out.is_file():
        raise ValueError('代理文件不存在')
    return out


def _trim_segment_cache():
    try:
        files = sorted(SEGMENT_DIR.glob('*.mp4'), key=lambda p: p.stat().st_mtime)
        entries = [(p, p.stat().st_size) for p in files]
        excess = len(entries) - SEGMENT_MAX_FILES
        total = sum(size for _, size in entries)
        for path, size in entries:
            if excess > 0:
                path.unlink(missing_ok=True)
                excess -= 1
                total -= size
            elif total > SEGMENT_MAX_BYTES:
                path.unlink(missing_ok=True)
                total -= size
            else:
                break
    except OSError:
        pass


def video_segment(owner: str, path: str = '', start: float = 0, key: str = '',
                  duration: float = 0) -> tuple:
    """生成可独立播放的 MP4 片段，绕开 Hub 网关剥离 Range 头导致的拖动失效。

    通过 -ss 快速定位并以 +faststart 把 moov 放到片段头部，浏览器拿到完整小片段即可自由播放。
    """
    if not USER_RE.fullmatch(owner or ''):
        raise ValueError('无法确认机主身份')
    if key:
        full = proxy_path(key)
        rel = 'proxy:' + key
    else:
        full, rel = resolve_user_path(owner, path)
    if not full.is_file():
        raise ValueError('视频文件不存在')
    try:
        start = max(0.0, min(float(start or 0), 86400.0))
        seg_len = float(duration or 0)
    except (TypeError, ValueError):
        raise ValueError('时间参数无效')
    SEGMENT_DIR.mkdir(parents=True, exist_ok=True)
    st = full.stat()
    if seg_len <= 0:
        info = probe_video(full)
        media_duration = float(info.get('duration') or 0)
        bitrate = (st.st_size / media_duration) if media_duration > 0 else 0
        seg_len = 180.0
        if bitrate > 0:
            seg_len = max(20.0, min(180.0, (128 * 1024 * 1024) / bitrate))
        seg_len = round(seg_len, 1)
    else:
        seg_len = max(8.0, min(seg_len, 600.0))
    cache_key = hashlib.sha1(('%s|%s|%s|%s|%s' % (
        rel, st.st_size, int(st.st_mtime), round(start, 1), seg_len)).encode()).hexdigest()
    out = SEGMENT_DIR / (cache_key + '.mp4')
    if not (out.is_file() and out.stat().st_size > 1024):
        tmp = SEGMENT_DIR / (cache_key + '.tmp.mp4')
        cmd = ['ffmpeg', '-nostdin', '-y', '-loglevel', 'error',
               '-ss', '%.2f' % start, '-i', str(full), '-t', '%.2f' % seg_len,
               '-c', 'copy', '-movflags', '+faststart', str(tmp)]
        rc, _, err = run(cmd, timeout=90)
        if rc != 0 or not tmp.is_file() or tmp.stat().st_size < 1024:
            tmp.unlink(missing_ok=True)
            cmd = ['ffmpeg', '-nostdin', '-y', '-loglevel', 'error',
                   '-ss', '%.2f' % start, '-i', str(full), '-t', '%.2f' % seg_len,
                   '-c:v', 'libx264', '-preset', 'ultrafast', '-crf', '26',
                   '-c:a', 'aac', '-movflags', '+faststart', str(tmp)]
            rc, _, err = run(cmd, timeout=180)
            if rc != 0 or not tmp.is_file() or tmp.stat().st_size < 1024:
                tmp.unlink(missing_ok=True)
                raise ValueError('无法生成视频片段：' + (err or '')[-200:])
        os.replace(tmp, out)
        _trim_segment_cache()
    return out, st


def trash_summary(owner: str) -> dict:
    if not USER_RE.fullmatch(owner) or not TRASH_DIR.is_dir():
        return {'count': 0, 'size': 0, 'recent': [], 'available': False}
    total_count, total_size, recent = 0, 0, []
    for db in sorted(TRASH_DIR.glob('%s-pool-*-trashinfo.db' % owner)):
        conn = _ro_conn(db)
        if conn is None:
            continue
        try:
            rows = conn.execute(
                'SELECT origin_name, size, deleted_time FROM trash ORDER BY deleted_time DESC LIMIT 5'
            ).fetchall()
            agg = conn.execute('SELECT COUNT(*), COALESCE(SUM(size),0) FROM trash').fetchone()
            total_count += _fmt_size(agg[0])
            total_size += _fmt_size(agg[1])
            recent.extend({'name': str(n or ''), 'size': _fmt_size(s), 'deleted': _fmt_size(t)}
                          for n, s, t in rows)
        except sqlite3.Error:
            pass
        finally:
            conn.close()
    recent.sort(key=lambda r: r['deleted'], reverse=True)
    return {'count': total_count, 'size': total_size,
            'recent': recent[:8], 'available': True}


def scan(owner: str, force: bool = False) -> dict:
    if not USER_RE.fullmatch(owner):
        raise ValueError('无效机主标识')
    roots = read_scope(owner)
    ft = read_filetypes(owner)
    STATE.mkdir(parents=True, exist_ok=True)
    now = int(time.time())
    if not force:
        with _record_lock:
            record = _load_record(owner)
        if record and _record_matches(record, roots, ft):
            # 扫描记录持久保留：仅刷新容量、回收站等实时字段，重复/大文件等结果沿用记录，
            # 避免每次打开插件都重新查重导致已忽略的重复组重新出现。
            base = default_root(owner)
            record['version'] = VERSION
            record['capacity'] = capacity()
            record['trash'] = trash_summary(owner)
            record['pluginTrash'] = {'items': plugin_trash_items(owner)}
            record['filetypes'] = ft
            record['scope'] = {
                'roots': roots,
                'default': base,
                'subdirs': sorted({r[len(base):].rstrip('/') for r in roots if r != base}),
                'options': scope_options(owner),
            }
            return record
    base = default_root(owner)
    subdirs = sorted({r[len(base):].rstrip('/') for r in roots if r != base})
    result = {
        'ok': True,
        'version': VERSION,
        'recordVersion': SCAN_RECORD_VERSION,
        'owner': owner,
        'generatedAt': now,
        'scope': {'roots': roots, 'default': base, 'subdirs': subdirs,
                  'options': scope_options(owner)},
        'filetypes': ft,
        'capacity': capacity(),
        'duplicates': duplicates(owner, roots),
        'largest': largest_files(owner, roots),
        'types': type_breakdown(owner, subdirs),
        'trash': trash_summary(owner),
        'pluginTrash': {'items': plugin_trash_items(owner)},
    }
    with _record_lock:
        _save_record(owner, result)
    log('scan completed for %s scope=%s' % (owner, ','.join(roots)))
    return result
