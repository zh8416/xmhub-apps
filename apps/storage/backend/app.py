"""WSGI application for the xmhub-storage extension (GPL-3.0-or-later).

The Hub's sdk_http.py runs this module as root behind an authenticated local
Unix socket and supplies the NAS owner in environ["REMOTE_USER"].
This release is read-only: no deletion, move or official database writes.
"""
from __future__ import annotations

import json
import os
import threading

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
        engine.log('storage readonly plugin started')
        _started = True


def defer_update():
    """Read-only plugin has no stateful daemon, update is always safe."""
    return False, ''


def _respond(start, status, payload):
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    start(status, [('Content-Type', 'application/json; charset=utf-8'),
                   ('Content-Length', str(len(body))),
                   ('Cache-Control', 'no-store'),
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


def _dispatch(action, owner, data):
    if action == 'status':
        return {'ok': True, 'version': engine.VERSION,
                'readonly': True,
                'capabilities': {
                    'dupcheck': engine.DUP_DB.is_file(),
                    'findex': engine._findex_db() is not None,
                    'smart': engine.SMART_DB.is_file(),
                    'trash': engine.TRASH_DIR.is_dir(),
                }}
    if action == 'get_scope':
        return {'ok': True, 'roots': engine.read_scope(owner),
                'default': engine.default_root(owner),
                'options': engine.scope_options(owner)}
    if action == 'set_scope':
        return engine.save_scope(owner, data.get('subdirs') or [])
    if action == 'scan':
        return engine.scan(owner, bool(data.get('force')))
    if action == 'duplicates':
        return {'ok': True, **engine.duplicates(owner, engine.read_scope(owner),
                                                int(data.get('limit') or 10))}
    if action == 'largest':
        return {'ok': True, **engine.largest_files(owner, engine.read_scope(owner),
                                                   int(data.get('limit') or 20))}
    if action == 'trash':
        return {'ok': True, **engine.trash_summary(owner)}
    if action == 'smart':
        return {'ok': True, **engine.smart_history()}
    raise KeyError('未知操作')


def application(environ, start_response):
    owner = environ.get('REMOTE_USER') or os.environ.get('NAS_USER_ID') or ''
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
    readonly = {'status', 'get_scope', 'scan', 'duplicates', 'largest', 'trash', 'smart'}
    if method == 'GET':
        if action not in readonly:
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
