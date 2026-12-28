"""存储与重复文件治理 —— 只读扫描引擎（GPL-3.0-or-later）。

设计约束：
1. 只读访问官方 SQLite 索引库（mode=ro），绝不写入 /nas/sys 或 /etc/nas；
2. 所有扫描范围严格限定在机主自己的数据目录（/home/<owner>/pool0/data/ 及其子目录），
   系统目录（/data 下的 Docker、插件、配置、备份等）一律不纳入排查；
3. 所有表名仅由严格校验的机主 ID（u<数字>）拼接，SQL 参数一律绑定；
4. 本阶段不提供任何删除、移动或清理动作，只做统计、排行与风险提示。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import time
from pathlib import Path

VERSION = '0.1.0'
BASE = Path('/data/backup/plugins/storage')
STATE = BASE / 'state'
DUP_DB = Path('/nas/sys/dupcheck/dupcache.db')
FINDEX_DIR = Path('/nas/sys/findex')
SMART_DB = Path('/etc/nas/smart.db')
TRASH_DIR = Path('/nas/sys/system/data/trash')
USER_RE = re.compile(r'^u\d+$')
CACHE_TTL = 300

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
            name = item.strip().strip('/')
            if not name or '/' in name or '\\' in name or name in ('.', '..') or '..' in name:
                continue
            root = base + name + '/'
            if _in_scope(root, [base]):
                roots.append(root)
        return sorted(set(roots)) or [base]
    except (OSError, ValueError):
        return [base]


def save_scope(owner: str, subdirs: list) -> dict:
    """把扫描范围收窄到机主数据下的一个或多个顶层目录；空列表表示全部用户数据。"""
    if not USER_RE.fullmatch(owner):
        raise ValueError('无效机主标识')
    if not isinstance(subdirs, list):
        raise ValueError('目录列表格式不正确')
    base = default_root(owner)
    clean = []
    for item in subdirs:
        if not isinstance(item, str):
            raise ValueError('目录名格式不正确')
        name = item.strip().strip('/')
        if not name or '/' in name or '\\' in name or name in ('.', '..') or '..' in name:
            raise ValueError('只能选择用户数据下的顶层目录：%s' % item)
        root = base + name + '/'
        if not _in_scope(root, [base]):
            raise ValueError('不允许扫描系统目录：%s' % item)
        clean.append(name)
    clean = sorted(set(clean))
    STATE.mkdir(parents=True, exist_ok=True)
    scope_file(owner).write_text(
        json.dumps({'subdirs': clean, 'updatedAt': int(time.time())}, ensure_ascii=False) + '\n',
        encoding='utf-8')
    log('scope updated for %s: %s' % (owner, ','.join(clean) or 'ALL_USER_DATA'))
    return {'ok': True, 'roots': read_scope(owner), 'subdirs': clean}


def scope_options(owner: str) -> list:
    """列出机主数据目录下的顶层文件夹，供界面选择收窄范围。"""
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
            'SELECT name FROM %s WHERE parent=0 AND (mode & 61440)=40960 '
            'AND substr(name,1,1)!=? ORDER BY name LIMIT 100' % table, ('.',)).fetchall()
        return [str(r[0]) for r in rows if r[0]]
    except sqlite3.Error:
        return []
    finally:
        conn.close()


def _in_scope(path: str, roots: list) -> bool:
    if not isinstance(path, str) or not path.startswith('/'):
        return False
    if any(path.startswith(d) for d in SYSTEM_DENY):
        return False
    return any(path.startswith(r) for r in roots)


def log(message: str):
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        with (STATE / 'engine.log').open('a', encoding='utf-8') as fp:
            fp.write('%s %s\n' % (time.strftime('%F %T'), message))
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


def duplicates(owner: str, roots: list, limit: int = 10) -> dict:
    if not USER_RE.fullmatch(owner):
        return {'groups': [], 'reclaimable': 0, 'available': False}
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
            % group_table, (max(limit * 4, 40),)).fetchall()
        out = []
        reclaimable = 0
        for size, digest, name in groups:
            size = _fmt_size(size)
            rows = conn.execute(
                'SELECT path, size, msec FROM %s WHERE size=? AND hash=? ORDER BY path LIMIT 200'
                % file_table, (size, digest)).fetchall()
            kept = [{'path': p, 'size': _fmt_size(s), 'mtime': _fmt_size(m)}
                    for p, s, m in rows if _in_scope(p, roots)]
            if len(kept) < 2:
                continue
            extra = (len(kept) - 1) * size
            reclaimable += extra
            out.append({
                'size': size,
                'count': len(kept),
                'reclaimable': extra,
                'name': name or '',
                'representative': kept[0]['path'],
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
            out.append({
                'id': fid,
                'name': name or '',
                'path': full,
                'size': _fmt_size(size),
                'suffix': (suffix or '').lower(),
                'mtime': _fmt_size(msec),
            })
            if len(out) >= limit:
                break
        return {'files': out, 'available': True}
    except sqlite3.Error as exc:
        log('largest files query failed: %s' % exc)
        return {'files': [], 'available': False}
    finally:
        conn.close()


def type_breakdown(owner: str, roots: list, limit: int = 12, single_top: str = '') -> list:
    """按文件类型统计；收窄到单个顶层目录时只统计该目录子树。"""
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
        if single_top:
            root_id = conn.execute(
                'SELECT id FROM %s WHERE parent=0 AND name=? AND (mode & 61440)=40960'
                % table, (single_top,)).fetchone()
            if not root_id:
                return []
            sql = (
                'WITH RECURSIVE sub(id) AS ('
                'SELECT id FROM %s WHERE id=? '
                'UNION ALL '
                'SELECT c.id FROM %s c JOIN sub s ON c.parent=s.id) '
                'SELECT COALESCE(NULLIF(suffix,?), ?) AS kind, COUNT(*), SUM(size) '
                'FROM %s WHERE id IN (SELECT id FROM sub) '
                'AND (mode & 61440)=32768 AND substr(name,1,1)!=? '
                'GROUP BY kind ORDER BY SUM(size) DESC LIMIT ?'
            ) % (table, table, table)
            params = ('', '无扩展名', root_id[0], '.', limit)
        else:
            sql = (
                'SELECT COALESCE(NULLIF(suffix,?), ?) AS kind, COUNT(*), SUM(size) '
                'FROM %s WHERE (mode & 61440)=32768 AND substr(name,1,1)!=? '
                'GROUP BY kind ORDER BY SUM(size) DESC LIMIT ?'
            ) % table
            params = ('', '无扩展名', '.', limit)
        rows = conn.execute(sql, params).fetchall()
        return [{'kind': str(k or ''), 'count': _fmt_size(c), 'size': _fmt_size(s)}
                for k, c, s in rows]
    except sqlite3.Error:
        return []
    finally:
        conn.close()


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


def smart_history(limit: int = 10) -> dict:
    conn = _ro_conn(SMART_DB)
    history = []
    if conn is not None:
        try:
            rows = conn.execute(
                'SELECT sn, size, health, mode, time, autotest FROM hrecords '
                'ORDER BY time DESC LIMIT ?', (limit,)).fetchall()
            history = [{'sn': str(sn or ''), 'size': _fmt_size(sz), 'health': str(h or ''),
                        'mode': str(m or ''), 'time': _fmt_size(t),
                        'autotest': _fmt_size(a)} for sn, sz, h, m, t, a in rows]
        except sqlite3.Error:
            pass
        finally:
            conn.close()
    disks = []
    for dev in ('/dev/sda', '/dev/sdb'):
        rc, out, _ = run(['smartctl', '-a', dev], timeout=12)
        if rc != 0:
            continue
        model, temp, health = '', '', ''
        for line in out.splitlines():
            if 'Device Model:' in line or 'Model Number:' in line:
                model = line.split(':', 1)[1].strip()
            elif line.startswith('194 '):
                temp = line.split()[-1]
            elif 'SMART overall-health self-assessment test result:' in line:
                health = line.split(':', 1)[1].strip()
        disks.append({'device': dev, 'model': model, 'health': health, 'temp': temp})
    return {'history': history, 'disks': disks, 'available': bool(history or disks)}


def scan(owner: str, force: bool = False) -> dict:
    if not USER_RE.fullmatch(owner):
        raise ValueError('无效机主标识')
    roots = read_scope(owner)
    STATE.mkdir(parents=True, exist_ok=True)
    cache = STATE / ('cache-%s.json' % owner)
    now = int(time.time())
    if not force and cache.is_file():
        try:
            data = json.loads(cache.read_text(encoding='utf-8'))
            if (now - int(data.get('generatedAt', 0)) < CACHE_TTL and
                    data.get('scope', {}).get('roots') == roots):
                return data
        except (OSError, ValueError):
            pass
    base = default_root(owner)
    single_top = ''
    if len(roots) == 1 and roots[0] != base and roots[0].startswith(base):
        single_top = roots[0][len(base):].rstrip('/')
    result = {
        'ok': True,
        'version': VERSION,
        'owner': owner,
        'generatedAt': now,
        'scope': {'roots': roots, 'default': base, 'options': scope_options(owner)},
        'capacity': capacity(),
        'duplicates': duplicates(owner, roots),
        'largest': largest_files(owner, roots),
        'types': type_breakdown(owner, roots, single_top=single_top),
        'trash': trash_summary(owner),
        'smart': smart_history(),
    }
    try:
        tmp = cache.with_suffix('.tmp')
        tmp.write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
        os.replace(tmp, cache)
    except OSError:
        pass
    log('readonly scan completed for %s scope=%s' % (owner, ','.join(roots)))
    return result
