"""WSGI application for the 多版本备份 extension (GPL-3.0-or-later).

The Hub's sdk_http.py runs this module behind an authenticated local Unix
socket and supplies the NAS owner in environ["REMOTE_USER"].
"""
from __future__ import annotations

import json
import threading
import urllib.parse

import engine

MAX_BODY = 65536
_STARTED = False
_START_LOCK = threading.Lock()

READ_ACTIONS = {
    'status', 'mount_info', 'browse_dir', 'browse_remote', 'test_remote',
    'versions', 'browse_version', 'version_tree', 'operations', 'repo_info',
}
WRITE_ACTIONS = {
    'create_task', 'update_task', 'delete_task', 'toggle_task', 'run_task',
    'restore', 'verify', 'delete_version', 'check_trigger', 'mkdir_dir',
}
BINARY_ACTIONS = {'download'}
ACTIONS = READ_ACTIONS | WRITE_ACTIONS | BINARY_ACTIONS


def _start(owner):
    global _STARTED
    with _START_LOCK:
        if _STARTED:
            return
        engine.set_owner(owner)
        engine.log('nasbackup plugin started for %s' % owner)
        _STARTED = True


def _respond(start, status, payload):
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    start(status, [('Content-Type', 'application/json; charset=utf-8'),
                   ('Content-Length', str(len(body))),
                   ('Cache-Control', 'no-store'),
                   ('X-Content-Type-Options', 'nosniff')])
    return [body]


def _respond_bytes(start, status, body, content_type, filename=''):
    headers = [('Content-Type', content_type),
               ('Content-Length', str(len(body))),
               ('Cache-Control', 'no-store'),
               ('X-Content-Type-Options', 'nosniff')]
    if filename:
        quoted = urllib.parse.quote(filename)
        headers.append(('Content-Disposition',
                        "attachment; filename*=UTF-8''%s" % quoted))
    start(status, headers)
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
        return engine.status(owner)
    if action == 'mount_info':
        return engine.mount_info(owner)
    if action == 'browse_dir':
        return engine.browse_dir(owner, str(data.get('ref') or ''))
    if action == 'browse_remote':
        return engine.browse_remote(owner, data)
    if action == 'test_remote':
        return engine.test_remote(owner, data)
    if action == 'mkdir_dir':
        return engine.mkdir_dir(owner, str(data.get('ref') or ''), str(data.get('name') or ''))
    if action == 'versions':
        return engine.versions(owner, str(data.get('taskId') or ''))
    if action == 'browse_version':
        return engine.browse_version(owner, str(data.get('taskId') or ''),
                                     str(data.get('version') or ''),
                                     str(data.get('path') or ''))
    if action == 'version_tree':
        return engine.version_tree(owner, str(data.get('taskId') or ''),
                                   str(data.get('version') or ''))
    if action == 'repo_info':
        return engine.repo_info(owner, str(data.get('taskId') or ''))
    if action == 'operations':
        return {'ok': True, 'items': engine.operations(int(data.get('limit') or 60))}
    if action == 'create_task':
        return {'ok': True, 'task': engine.create_task(owner, data)}
    if action == 'update_task':
        return {'ok': True, 'task': engine.update_task(owner, str(data.get('id') or ''), data)}
    if action == 'delete_task':
        return engine.delete_task(owner, str(data.get('id') or ''))
    if action == 'toggle_task':
        return {'ok': True, 'task': engine.update_task(
            owner, str(data.get('id') or ''), {'enabled': bool(data.get('enabled'))})}
    if action == 'run_task':
        return {'ok': True, 'result': engine.run_task_now(owner, str(data.get('id') or ''))}
    if action == 'restore':
        return engine.restore(owner, data)
    if action == 'verify':
        return engine.verify(owner, str(data.get('taskId') or ''))
    if action == 'delete_version':
        return engine.delete_version(owner, str(data.get('taskId') or ''),
                                     str(data.get('version') or ''))
    if action == 'check_trigger':
        engine.check_trigger(owner)
        return {'ok': True}
    if action == 'download':
        return engine.download(owner, str(data.get('taskId') or ''),
                               str(data.get('version') or ''),
                               str(data.get('path') or ''))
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
        data = {}
    elif method == 'POST':
        try:
            data = _read_json(environ)
        except ValueError as exc:
            return _respond(start_response, '400 Bad Request', {'ok': False, 'error': str(exc)})
    else:
        return _respond(start_response, '405 Method Not Allowed', {'ok': False, 'error': 'Method not allowed'})
    if action not in ACTIONS:
        return _respond(start_response, '404 Not Found', {'ok': False, 'error': '未知操作'})
    try:
        result = _dispatch(action, owner, data)
        if action in BINARY_ACTIONS and isinstance(result, tuple):
            body, content_type, filename = result
            return _respond_bytes(start_response, '200 OK', body, content_type, filename)
        return _respond(start_response, '200 OK', result)
    except ValueError as exc:
        return _respond(start_response, '200 OK', {'ok': False, 'error': str(exc)})
    except KeyError:
        return _respond(start_response, '404 Not Found', {'ok': False, 'error': '任务或版本不存在'})
    except Exception as exc:
        engine.log('api %s failed: %s' % (action, exc))
        return _respond(start_response, '500 Internal Server Error',
                        {'ok': False, 'error': '内部服务处理异常，请稍后重试'})
