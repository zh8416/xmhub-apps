"""WSGI application for the xmhub-sshterm extension (GPL-3.0-or-later).

The Hub's sdk_http.py supplies the owner in environ["REMOTE_USER"] and isolates
this app behind a local Unix socket. All state lives under the plugin's own
state directory; nothing in the firmware is modified.
"""
from __future__ import annotations

import json
import re
import threading
import time

import engine

OWNER_RE = re.compile(r'^u\d+$')

MAX_BODY = 512 * 1024
_started = False
_start_lock = threading.Lock()


def _janitor_loop():
    time.sleep(15)
    while True:
        try:
            engine.cleanup()
        except Exception as exc:
            engine.log('cleanup failed: %s' % exc)
        time.sleep(20)


def _start(owner):
    global _started
    with _start_lock:
        if _started:
            return
        engine.STATE.mkdir(parents=True, exist_ok=True)
        engine.log('sshterm plugin started for %s' % owner)
        _started = True
        threading.Thread(target=_janitor_loop, name='sshterm-janitor', daemon=True).start()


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
    if not 0 <= length <= MAX_BODY:
        raise ValueError('请求大小无效')
    raw = environ['wsgi.input'].read(length) if length else b''
    if len(raw) != length:
        raise ValueError('请求不完整')
    try:
        data = json.loads(raw or b'{}')
    except ValueError:
        raise ValueError('请求格式无效')
    if not isinstance(data, dict):
        raise ValueError('无效请求')
    return data


def _dispatch(action, data, owner):
    if action == 'status':
        return {'ok': True, 'version': engine.VERSION,
                'hubAuthAvailable': engine.hub_auth_available()}
    if action == 'auth_status':
        return engine.auth_status(str(data.get('token') or ''))
    if action == 'auth_unlock':
        return engine.auth_unlock(str(data.get('password') or ''), owner)
    if action == 'auth_lock':
        return engine.auth_lock(owner, str(data.get('token') or ''))

    token = str(data.get('token') or '')
    if not engine.check_token(token, touch=(action != 'poll')):
        return {'ok': False, 'locked': True, 'error': '已锁定，请重新输入局域网管理密码解锁'}

    if action == 'sessions':
        return engine.list_sessions()
    if action == 'save_session':
        return engine.save_session(data.get('session') if isinstance(data.get('session'), dict) else {}, owner)
    if action == 'delete_session':
        return engine.delete_session(str(data.get('id') or ''), owner)
    if action == 'settings':
        return {'ok': True, 'config': engine.public_config()}
    if action == 'save_settings':
        return engine.save_config(data.get('config') if isinstance(data.get('config'), dict) else {}, owner)
    if action == 'keys':
        return engine.list_keys()
    if action == 'import_key':
        return engine.import_key(data, owner)
    if action == 'generate_key':
        return engine.generate_key(data, owner)
    if action == 'delete_key':
        return engine.delete_key(str(data.get('id') or ''), owner)
    if action == 'presets':
        return engine.list_presets()
    if action == 'save_presets':
        return engine.save_presets(data, owner)
    if action == 'connect':
        return engine.connect(data, owner)
    if action == 'poll':
        return engine.poll(data, owner)
    if action == 'input':
        return engine.send_input(data, owner)
    if action == 'resize':
        return engine.resize(data, owner)
    if action == 'disconnect':
        return engine.disconnect(data, owner)
    if action == 'connections':
        return engine.list_connections(owner)
    if action == 'audit':
        return {'ok': True, 'items': engine.read_audit(int(data.get('limit') or 200))}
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
    if method == 'GET':
        if action != 'status':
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
        return _respond(start_response, '200 OK', _dispatch(action, data, owner))
    except ValueError as exc:
        return _respond(start_response, '200 OK', {'ok': False, 'error': str(exc)})
    except PermissionError:
        return _respond(start_response, '200 OK', {'ok': False, 'locked': True, 'error': '已锁定，请重新解锁'})
    except KeyError:
        return _respond(start_response, '404 Not Found', {'ok': False, 'error': '未知操作'})
    except Exception as exc:
        engine.log('api %s failed: %s' % (action, exc))
        return _respond(start_response, '500 Internal Server Error',
                        {'ok': False, 'error': '内部服务处理异常，请稍后重试'})
