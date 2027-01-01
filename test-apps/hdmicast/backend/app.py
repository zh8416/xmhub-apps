"""WSGI application for the xmhub-hdmicast extension (GPL-3.0-or-later).

The Hub's sdk_http.py supplies the owner in environ["REMOTE_USER"] and isolates
this app behind a local Unix socket. State lives under the plugin's own state
directory; the weston background image is only touched when the user explicitly
enables a custom standby banner (original is backed up first).
"""
from __future__ import annotations

import json
import re
import threading
import time

import engine

OWNER_RE = re.compile(r'^u\d+$')

MAX_BODY = 8 * 1024 * 1024
_started = False
_start_lock = threading.Lock()


def _janitor_loop():
    time.sleep(20)
    while True:
        try:
            engine.cleanup()
        except Exception as exc:
            engine.log('cleanup failed: %s' % exc)
        time.sleep(30)


def _start(owner):
    global _started
    with _start_lock:
        if _started:
            return
        engine.STATE.mkdir(parents=True, exist_ok=True)
        engine.log('hdmicast plugin started for %s' % owner)
        _started = True
        threading.Thread(target=_janitor_loop, name='hdmicast-janitor', daemon=True).start()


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


_PUBLIC_ACTIONS = {'auth_status', 'auth_unlock', 'auth_lock'}


def _dispatch(action, data, owner):
    if action not in _PUBLIC_ACTIONS:
        engine.require_gate(data, owner)
    if action == 'status':
        return engine.full_status()
    if action == 'auth_status':
        return engine.auth_status(str(data.get('token') or ''))
    if action == 'auth_unlock':
        return engine.auth_unlock(str(data.get('password') or ''), owner)
    if action == 'auth_lock':
        return engine.auth_lock(owner, str(data.get('token') or ''))
    if action == 'browse':
        return engine.browse(str(data.get('path') or ''))
    if action == 'probe':
        return engine.probe(data)
    if action == 'cast':
        return engine.cast(data, owner)
    if action == 'control':
        return engine.control(str(data.get('action') or ''), owner, data.get('value'))
    if action == 'alsa':
        return engine.alsa_control(data if isinstance(data, dict) else {}, owner)
    if action == 'volume':
        try:
            target = float(data.get('value'))
        except (TypeError, ValueError):
            raise ValueError('音量值无效')
        return engine.volume_set(target)
    if action == 'cec_status':
        return engine.cec_status()
    if action == 'cec_control':
        return engine.cec_control(str(data.get('action') or ''), owner)
    if action == 'banner_status':
        return engine.banner_status()
    if action == 'banner_upload':
        return engine.banner_upload(data, owner)
    if action == 'banner_upload_begin':
        return engine.banner_upload_begin(data, owner)
    if action == 'banner_upload_chunk':
        return engine.banner_upload_chunk(data, owner)
    if action == 'banner_apply':
        return engine.banner_apply(data, owner)
    if action == 'browse_images':
        return engine.browse_images(str(data.get('path') or ''))
    if action == 'banner_from_file':
        return engine.banner_from_file(str(data.get('path') or ''), owner)
    if action == 'dashboard_data':
        return engine.dashboard_data()
    if action == 'dashboard_show':
        return engine.dashboard_show(owner)
    if action == 'live_status':
        return engine.live_status()
    if action == 'live_start':
        return engine.live_start(owner, int(data.get('interval') or 3))
    if action == 'live_stop':
        return engine.live_stop(owner)
    if action == 'banner_reset':
        return engine.banner_reset(owner)
    if action == 'settings':
        return {'ok': True, 'config': engine.public_config()}
    if action == 'save_settings':
        return engine.save_config(data.get('config') if isinstance(data.get('config'), dict) else {}, owner)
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
    except PermissionError as exc:
        return _respond(start_response, '200 OK', {'ok': False, 'error': str(exc) or '没有权限'})
    except KeyError:
        return _respond(start_response, '404 Not Found', {'ok': False, 'error': '未知操作'})
    except Exception as exc:
        engine.log('api %s failed: %s' % (action, exc))
        return _respond(start_response, '500 Internal Server Error',
                        {'ok': False, 'error': '内部服务处理异常，请稍后重试'})
