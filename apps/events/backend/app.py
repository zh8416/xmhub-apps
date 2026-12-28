"""WSGI application for the xmhub-events extension (GPL-3.0-or-later).

The Hub's sdk_http.py supplies the owner in environ["REMOTE_USER"] and isolates
this app behind a local Unix socket. System logs and databases are read-only.
"""
from __future__ import annotations

import json
import re
import threading

import engine

OWNER_RE = re.compile(r'^u\d+$')

MAX_BODY = 65536
_started = False
_start_lock = threading.Lock()


def _start(owner):
    global _started
    with _start_lock:
        if _started:
            return
        engine.STATE.mkdir(parents=True, exist_ok=True)
        engine.log('events plugin started for %s' % owner)
        _started = True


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


def _dispatch(action, data):
    if action == 'status':
        return {'ok': True, 'version': engine.VERSION,
                'sources': {'log': engine.LOG_FILE.is_file(),
                            'smart': engine.SMART_DB.is_file(),
                            'task': engine.TASK_DB.is_file(),
                            'msgcenter': engine.EVENT_DB.is_file()}}
    if action == 'config':
        return {'ok': True, 'config': engine.read_config()}
    if action == 'set_config':
        return engine.save_config(data)
    if action == 'scan':
        return engine.scan(bool(data.get('force')))
    if action == 'events':
        snapshot = engine.scan(False)
        items = engine.filter_events(snapshot.get('events', []),
                                     level=str(data.get('level') or ''),
                                     source=str(data.get('source') or ''),
                                     query=str(data.get('q') or ''),
                                     category_name=str(data.get('category') or ''),
                                     limit=int(data.get('limit') or 100))
        return {'ok': True, 'events': items, 'total': len(items),
                'categories': engine.categories(snapshot.get('events', []))}
    if action == 'channels':
        return {'ok': True, 'channels': engine.public_config()['channels']}
    if action == 'test_channel':
        return engine.test_channel(str(data.get('id') or ''))
    if action == 'test_webhook':
        return engine.test_channel(str(data.get('id') or ''))
    raise KeyError('未知操作')


def application(environ, start_response):
    owner = environ.get('REMOTE_USER') or ''
    if not OWNER_RE.fullmatch(owner or ''):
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
    readonly = {'status', 'config', 'scan', 'events', 'channels'}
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
        return _respond(start_response, '200 OK', _dispatch(action, data))
    except ValueError as exc:
        return _respond(start_response, '200 OK', {'ok': False, 'error': str(exc)})
    except KeyError:
        return _respond(start_response, '404 Not Found', {'ok': False, 'error': '未知操作'})
    except Exception as exc:
        engine.log('api %s failed: %s' % (action, exc))
        return _respond(start_response, '500 Internal Server Error',
                        {'ok': False, 'error': '内部服务处理异常，请稍后重试'})
