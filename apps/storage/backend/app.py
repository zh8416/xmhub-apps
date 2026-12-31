"""WSGI application for the xmhub-storage extension (GPL-3.0-or-later).

The Hub's sdk_http.py runs this module behind an authenticated local Unix
socket and supplies the NAS owner in environ["REMOTE_USER"].
"""
from __future__ import annotations

import json
import re
import threading
import urllib.parse

import engine

MAX_BODY = 65536
_started = False
_start_lock = threading.Lock()


def _start(owner):
    global _started
    with _start_lock:
        if _started:
            return
        engine.set_owner(owner)
        engine.STATE.mkdir(parents=True, exist_ok=True)
        engine.log('storage plugin started for %s' % owner)
        _started = True


def _respond(start, status, payload):
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    start(status, [('Content-Type', 'application/json; charset=utf-8'),
                   ('Content-Length', str(len(body))),
                   ('Cache-Control', 'no-store'),
                   ('X-Content-Type-Options', 'nosniff')])
    return [body]


def _bytes(start, status, content_type, body):
    start(status, [('Content-Type', content_type),
                   ('Content-Length', str(len(body))),
                   ('Cache-Control', 'private, max-age=3600'),
                   ('X-Content-Type-Options', 'nosniff')])
    return [body]


def _read_json(environ):
    try:
        length = int(environ.get('CONTENT_LENGTH') or '0')
    except ValueError:
        raise ValueError('请求大小无效')
    if not 0 < length <= MAX_BODY:
        raise ValueError('请求大小无效')
    raw = environ['wsgi.input'].read(length)
    if len(raw) != length:
        raise ValueError('请求不完整')
    data = json.loads(raw or b'{}')
    if not isinstance(data, dict):
        raise ValueError('无效请求')
    return data


def _serve_thumb(environ, start_response, owner):
    qs = urllib.parse.parse_qs(environ.get('QUERY_STRING', ''))
    path = (qs.get('path') or [''])[0]
    body, mime = engine.thumbnail_bytes(owner, path)
    return _bytes(start_response, '200 OK', mime, body)


def _serve_file(start_response, full, mime, spec, extra_headers=None):
    size = full.stat().st_size
    start, end = 0, size - 1
    status = '200 OK'
    if spec.startswith('bytes='):
        m = re.fullmatch(r'bytes=(\d*)-(\d*)', spec.strip())
        if m:
            s, e = m.group(1), m.group(2)
            if s:
                start = int(s)
            if e:
                end = min(int(e), size - 1)
            if 0 <= start <= end < size:
                status = '206 Partial Content'
    headers = [('Content-Type', mime),
               ('Accept-Ranges', 'bytes'),
               ('Cache-Control', 'private, max-age=3600'),
               ('X-Content-Type-Options', 'nosniff')]
    if status.startswith('206'):
        headers += [('Content-Range', 'bytes %d-%d/%d' % (start, end, size)),
                    ('Content-Length', str(end - start + 1))]
    else:
        headers += [('Content-Length', str(size))]
    headers += list(extra_headers or [])
    start_response(status, headers)

    def chunks():
        with full.open('rb') as handle:
            handle.seek(start)
            left = end - start + 1
            while left > 0:
                piece = handle.read(min(1024 * 1024, left))
                if not piece:
                    break
                left -= len(piece)
                yield piece
    return chunks()


def _serve_media(environ, start_response, owner):
    qs = urllib.parse.parse_qs(environ.get('QUERY_STRING', ''))
    path = (qs.get('path') or [''])[0]
    full, _ = engine.resolve_user_path(owner, path)
    if not full.is_file():
        return _respond(start_response, '404 Not Found', {'ok': False, 'error': '文件不存在'})
    spec = (qs.get('range') or [''])[0] or environ.get('HTTP_RANGE', '')
    return _serve_file(start_response, full, engine.mime_of(full.name), spec)


def _serve_proxy(environ, start_response, owner):
    qs = urllib.parse.parse_qs(environ.get('QUERY_STRING', ''))
    key = (qs.get('key') or [''])[0]
    try:
        full = engine.proxy_path(key)
    except ValueError as exc:
        return _respond(start_response, '404 Not Found', {'ok': False, 'error': str(exc)})
    spec = (qs.get('range') or [''])[0] or environ.get('HTTP_RANGE', '')
    return _serve_file(start_response, full, 'video/mp4', spec)


def _serve_segment(environ, start_response, owner):
    qs = urllib.parse.parse_qs(environ.get('QUERY_STRING', ''))
    try:
        start = float((qs.get('start') or ['0'])[0])
    except ValueError:
        start = 0.0
    try:
        duration = float((qs.get('duration') or [''])[0] or 0)
    except ValueError:
        duration = 0
    full, _ = engine.video_segment(
        owner, (qs.get('path') or [''])[0], start,
        (qs.get('key') or [''])[0], duration)
    info = engine.probe_video(full)
    extra = [('X-Video-Duration', str(info.get('duration') or 0))]
    return _serve_file(start_response, full, 'video/mp4', '', extra_headers=extra)


def _dispatch(action, owner, data):
    if action == 'status':
        return {'ok': True, 'version': engine.VERSION,
                'readonly': False,
                'capabilities': {
                    'dupcheck': engine.DUP_DB.is_file(),
                    'findex': engine._findex_db() is not None,
                    'trash': engine.TRASH_DIR.is_dir(),
                    'thumb': True,
                    'recycle': True,
                    'hwDecode': engine.hw_decode_available(),
                }}
    if action == 'get_settings':
        return {'ok': True, **engine.read_settings(owner)}
    if action == 'set_settings':
        return {'ok': True, **engine.save_settings(
            owner, data.get('previewHwDecode'), data.get('defaultQuality'))}
    if action == 'preview_plan':
        return engine.preview_plan(owner, str(data.get('path') or ''),
                                   str(data.get('quality') or ''))
    if action == 'preview_progress':
        return engine.preview_progress(owner, str(data.get('key') or ''))
    if action == 'cancel_preview':
        return {'ok': True, 'cancelled': engine.cancel_active_transcode()}
    if action == 'get_scope':
        return {'ok': True, 'roots': engine.read_scope(owner),
                'default': engine.default_root(owner),
                'options': engine.scope_options(owner)}
    if action == 'browse_dir':
        return engine.browse_dir(owner, str(data.get('path') or ''))
    if action == 'set_scope':
        return engine.save_scope(owner, data.get('subdirs') or [])
    if action == 'get_filetypes':
        return {'ok': True, 'filetypes': engine.read_filetypes(owner)}
    if action == 'set_filetypes':
        return engine.save_filetypes(owner, data.get('presets') or [],
                                     data.get('custom') or '')
    if action == 'scan':
        return engine.scan(owner, bool(data.get('force')))
    if action == 'ignore_group':
        return engine.ignore_group(owner, str(data.get('groupId') or ''))
    if action == 'duplicates':
        return {'ok': True, **engine.duplicates(owner, engine.read_scope(owner),
                                                int(data.get('limit') or 30))}
    if action == 'largest':
        return {'ok': True, **engine.largest_files(owner, engine.read_scope(owner),
                                                   int(data.get('limit') or 20))}
    if action == 'trash':
        return {'ok': True, 'system': engine.trash_summary(owner),
                'plugin': {'items': engine.plugin_trash_items(owner)}}
    if action == 'move_to_trash':
        return engine.move_to_trash(owner, data.get('paths') or [],
                                    str(data.get('groupId') or ''))
    if action == 'restore':
        return engine.restore_from_trash(owner, data.get('ids') or [])
    if action == 'purge':
        return engine.purge_from_trash(owner, data.get('ids') or [],
                                       bool(data.get('confirm')))
    if action == 'delete_file':
        return engine.delete_file(owner, str(data.get('path') or ''))
    if action == 'operations':
        path = engine.STATE / ('operations-%s.jsonl' % owner)
        rows = []
        if path.is_file():
            try:
                lines = path.read_text(encoding='utf-8').splitlines()[-50:]
                rows = [json.loads(line) for line in lines if line.strip()]
                rows.reverse()
            except (OSError, ValueError):
                rows = []
        return {'ok': True, 'items': rows}
    raise KeyError('未知操作')


def application(environ, start_response):
    owner = environ.get('REMOTE_USER') or ''
    if not engine.USER_RE.fullmatch(owner):
        return _respond(start_response, '403 Forbidden', {'ok': False, 'error': '无法确认机主身份'})
    try:
        _start(owner)
    except Exception as exc:
        engine.log('startup failed: ' + str(exc))
        return _respond(start_response, '500 Internal Server Error', {'ok': False, 'error': '服务初始化失败'})

    path = environ.get('PATH_INFO', '')
    if not path.startswith('/api/'):
        return _respond(start_response, '404 Not Found', {'ok': False, 'error': 'Not found'})
    action = path[5:].strip('/')
    method = environ.get('REQUEST_METHOD', 'GET')
    if method == 'GET':
        if action == 'thumb':
            try:
                return _serve_thumb(environ, start_response, owner)
            except (ValueError, OSError) as exc:
                return _respond(start_response, '404 Not Found', {'ok': False, 'error': str(exc)})
        if action == 'media':
            try:
                return _serve_media(environ, start_response, owner)
            except (ValueError, OSError) as exc:
                return _respond(start_response, '404 Not Found', {'ok': False, 'error': str(exc)})
        if action == 'proxy':
            try:
                return _serve_proxy(environ, start_response, owner)
            except (ValueError, OSError) as exc:
                return _respond(start_response, '404 Not Found', {'ok': False, 'error': str(exc)})
        if action == 'segment':
            try:
                return _serve_segment(environ, start_response, owner)
            except (ValueError, OSError) as exc:
                return _respond(start_response, '404 Not Found', {'ok': False, 'error': str(exc)})
        if action not in {'status', 'get_settings', 'get_scope', 'browse_dir', 'get_filetypes',
                          'scan', 'duplicates', 'largest', 'trash', 'operations'}:
            return _respond(start_response, '405 Method Not Allowed', {'ok': False, 'error': 'Use POST'})
        data = {}
    elif method == 'POST':
        try:
            data = _read_json(environ)
        except ValueError as exc:
            return _respond(start_response, '400 Bad Request', {'ok': False, 'error': str(exc)})
    else:
        return _respond(start_response, '405 Method Not Allowed', {'ok': False, 'error': 'Method not allowed'})
    try:
        return _respond(start_response, '200 OK', _dispatch(action, owner, data))
    except ValueError as exc:
        return _respond(start_response, '200 OK', {'ok': False, 'error': str(exc)})
    except KeyError:
        return _respond(start_response, '404 Not Found', {'ok': False, 'error': '未知操作'})
    except Exception as exc:
        engine.log('api %s failed: %s' % (action, exc))
        return _respond(start_response, '500 Internal Server Error',
                        {'ok': False, 'error': '内部服务处理异常，请稍后重试'})
