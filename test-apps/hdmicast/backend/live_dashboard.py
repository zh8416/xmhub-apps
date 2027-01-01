"""常驻实时 NAS 监控看板（GTK3 + Wayland 全屏底层窗口，GPL-3.0-or-later）。

原型验证：不改动 /etc 任何文件，不重启 weston；采集放后台线程，GUI 线程只做 Cairo 重绘。
时钟按整秒实时刷新，其余监控指标按插件配置的间隔采集。
"""
from __future__ import annotations

import ctypes
import faulthandler
import os
import sys
import threading
import time
from pathlib import Path

faulthandler.enable()

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dashboard

_GTK = ctypes.CDLL('libgtk-3.so.0')
_GOBJ = ctypes.CDLL('libgobject-2.0.so.0')
_GLIB = ctypes.CDLL('libglib-2.0.so.0')
_V = ctypes.c_void_p
_I = ctypes.c_int
_D = ctypes.c_double

_GTK.gtk_init.argtypes = [_V, _V]
_GTK.gtk_window_new.argtypes = [_I]
_GTK.gtk_window_new.restype = _V
_GTK.gtk_window_set_decorated.argtypes = [_V, _I]
_GTK.gtk_window_set_keep_below.argtypes = [_V, _I]
_GTK.gtk_window_set_keep_above.argtypes = [_V, _I]
_GTK.gtk_window_set_accept_focus.argtypes = [_V, _I]
_GTK.gtk_window_set_default_size.argtypes = [_V, _I, _I]
_GTK.gtk_window_fullscreen.argtypes = [_V]
_GTK.gtk_widget_set_app_paintable.argtypes = [_V, _I]
_GTK.gtk_widget_show_all.argtypes = [_V]
_GTK.gtk_widget_queue_draw.argtypes = [_V]
_GTK.gtk_widget_queue_draw_area.argtypes = [_V, _I, _I, _I, _I]
_GTK.gtk_main.argtypes = []
_GOBJ.g_signal_connect_data.argtypes = [_V, ctypes.c_char_p, _V, _V, _V, _I]
_GLIB.g_timeout_add.argtypes = [ctypes.c_uint, _V, _V]
_GLIB.g_timeout_add.restype = ctypes.c_uint
_GTK.gtk_main_quit.argtypes = []

_CAIRO = ctypes.CDLL('libcairo.so.2')
_CAIRO.cairo_save.argtypes = [_V]
_CAIRO.cairo_restore.argtypes = [_V]
_CAIRO.cairo_reset_clip.argtypes = [_V]
_CAIRO.cairo_image_surface_create.argtypes = [_I, _I, _I]
_CAIRO.cairo_image_surface_create.restype = _V
_CAIRO.cairo_create.argtypes = [_V]
_CAIRO.cairo_create.restype = _V
_CAIRO.cairo_destroy.argtypes = [_V]
_CAIRO.cairo_set_source_surface.argtypes = [_V, _V, _D, _D]
_CAIRO.cairo_rectangle.argtypes = [_V, _D, _D, _D, _D]
_CAIRO.cairo_fill.argtypes = [_V]
_CAIRO.cairo_clip_extents.argtypes = [_V, ctypes.POINTER(_D), ctypes.POINTER(_D),
                                     ctypes.POINTER(_D), ctypes.POINTER(_D)]

_DRAW_CB = ctypes.CFUNCTYPE(_I, _V, _V, _V)
_TIMER_CB = ctypes.CFUNCTYPE(_I, _V)
# 必须持久持有回调对象：转成 c_void_p 后若被 GC，GTK/GLib 仍会调用悬空指针导致 SEGV
_DRAW_CB_INST = None
_TIMER_CB_INST = None

_DATA = {'cpu': 0, 'load': (0, 0, 0), 'cores': 4, 'memTotal': 0, 'memUsed': 0,
         'memFree': 0, 'memPct': 0, 'pool': {'total': 0, 'used': 0, 'avail': 0, 'pct': 0},
         'disks': [], 'net': {'iface': '—', 'rx': 0, 'tx': 0, 'rxTotal': 0, 'txTotal': 0},
         'host': '', 'time': '--:--:--', 'uptime': 0, 'healthy': True}
_REFRESH_SEC = 3
_WIN = None
_SMART_CACHE = {}
# 缓存完整上一帧，时钟秒跳只重绘右上角小区域，显著降低 CPU
_FRAME_SURF = None
_FRAME_CR = None
_BG_SURF = None
_LAST_DATA = None
_DRAWN_SEC = ''
_REQUESTED_SEC = ''
_CLOCK_BOX = (1440, 16, 440, 126)  # x, y, w, h：覆盖右上角时钟与日期/主机名


def _collect_loop(interval: int):
    global _DATA
    # 采集相位错开到半秒，避免整秒时钟刷新与全帧重绘撞车造成掉帧/跳秒
    now = time.time()
    half = int(now) + 0.5
    if half <= now:
        half += 1
    next_at = time.monotonic() + (half - now)
    while True:
        try:
            _DATA = dashboard.collect(smart_cache=_SMART_CACHE, smart_ttl=30.0)
        except Exception:
            pass
        # 按绝对时钟对齐，避免「采集耗时 + 睡眠」叠加导致间隔翻倍
        next_at += interval
        delay = next_at - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        else:
            next_at = time.monotonic()


def _snapshot_frame(snap):
    global _FRAME_SURF, _FRAME_CR, _BG_SURF
    if _FRAME_SURF is None:
        _FRAME_SURF = _CAIRO.cairo_image_surface_create(0, 1920, 1080)
        _FRAME_CR = _CAIRO.cairo_create(_FRAME_SURF)
    if _BG_SURF is None:
        _BG_SURF = _CAIRO.cairo_image_surface_create(0, 1920, 1080)
        bg_cr = _CAIRO.cairo_create(_BG_SURF)
        dashboard.render_backdrop(bg_cr)
        _CAIRO.cairo_destroy(bg_cr)
    # 缓存不含时钟的干净背景，复用静态渐变/网格，只重绘卡片与指标文字
    dashboard.render(snap, cr=_FRAME_CR, draw_clock=False, backdrop_surf=_BG_SURF)


def _on_draw(widget, cr, user_data):
    global _LAST_DATA, _DRAWN_SEC, _REQUESTED_SEC
    snap = dict(_DATA)
    # 时钟秒数实时变化，与后台指标采集间隔解耦
    snap['time'] = time.strftime('%Y-%m-%d %H:%M:%S')
    _DRAWN_SEC = snap['time'][11:]
    _REQUESTED_SEC = _DRAWN_SEC
    # 时钟秒跳按 GTK 实际 damage 区域精确覆盖（不重置裁剪），避免方框与闪烁；
    # 指标刷新时重建缓存并整屏输出。
    _CAIRO.cairo_save(cr)
    try:
        if _LAST_DATA is not _DATA or _FRAME_SURF is None:
            _snapshot_frame(snap)
            _LAST_DATA = _DATA
            _CAIRO.cairo_reset_clip(cr)
            _CAIRO.cairo_set_source_surface(cr, _FRAME_SURF, 0.0, 0.0)
            _CAIRO.cairo_rectangle(cr, 0.0, 0.0, 1920.0, 1080.0)
            _CAIRO.cairo_fill(cr)
        else:
            x1, y1, x2, y2 = _D(), _D(), _D(), _D()
            _CAIRO.cairo_clip_extents(cr, ctypes.byref(x1), ctypes.byref(y1),
                                      ctypes.byref(x2), ctypes.byref(y2))
            _CAIRO.cairo_set_source_surface(cr, _FRAME_SURF, 0.0, 0.0)
            _CAIRO.cairo_rectangle(cr, x1.value, y1.value,
                                   x2.value - x1.value, y2.value - y1.value)
            _CAIRO.cairo_fill(cr)
        dashboard.render_clock(snap, cr=cr)
    except Exception as exc:
        print('draw failed:', exc, flush=True)
    finally:
        _CAIRO.cairo_restore(cr)
    return 1


def _on_timer(user_data):
    global _REQUESTED_SEC
    # 固定 250ms 轻量检查：相位对齐整秒，正常情况下秒跳严格命中整秒，漏秒时 250ms 内补帧
    sec = time.strftime('%H:%M:%S')[11:]
    if _WIN and (sec != _REQUESTED_SEC or _LAST_DATA is not _DATA):
        _REQUESTED_SEC = sec
        if _LAST_DATA is _DATA:
            _GTK.gtk_widget_queue_draw_area(_WIN, *_CLOCK_BOX)
        else:
            _GTK.gtk_widget_queue_draw(_WIN)
    return 1


def main():
    global _WIN, _REFRESH_SEC, _DRAW_CB_INST, _TIMER_CB_INST
    try:
        _REFRESH_SEC = int(sys.argv[1]) if len(sys.argv) > 1 else 3
    except ValueError:
        _REFRESH_SEC = 3
    _REFRESH_SEC = max(2, min(60, _REFRESH_SEC))
    # 首次采集后再创建窗口
    try:
        _DATA = dashboard.collect()
    except Exception as exc:
        print('initial collect failed:', exc, flush=True)
    threading.Thread(target=_collect_loop, args=(_REFRESH_SEC,), name='dash-collector', daemon=True).start()

    _GTK.gtk_init(None, None)
    win = _GTK.gtk_window_new(0)
    _WIN = win
    _GTK.gtk_window_set_decorated(win, 0)
    _GTK.gtk_window_set_accept_focus(win, 0)
    _GTK.gtk_window_set_keep_above(win, 0)
    _GTK.gtk_window_set_keep_below(win, 1)
    _GTK.gtk_widget_set_app_paintable(win, 1)
    _GTK.gtk_window_set_default_size(win, 1920, 1080)
    _DRAW_CB_INST = _DRAW_CB(_on_draw)
    _TIMER_CB_INST = _TIMER_CB(_on_timer)
    _GOBJ.g_signal_connect_data(win, b'draw', ctypes.cast(_DRAW_CB_INST, _V), None, None, 0)
    # 首次对齐 250ms 网格（整秒是 250ms 的整数倍，故固定周期必然命中整秒）
    now = time.time()
    first_ms = int((int(now * 4) + 1) / 4.0 - now) * 1000
    first_ms = max(20, min(250, first_ms))
    _GLIB.g_timeout_add(first_ms, ctypes.cast(_TIMER_CB_INST, _V), None)
    _GTK.gtk_window_fullscreen(win)
    _GTK.gtk_widget_show_all(win)
    print('LIVE-DASH-READY', os.getpid(), 'refresh=', _REFRESH_SEC, 'clock=1s', flush=True)
    _GTK.gtk_main()


if __name__ == '__main__':
    main()
