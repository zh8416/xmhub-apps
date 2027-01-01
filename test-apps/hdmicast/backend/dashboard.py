"""NAS 监控看板渲染器（GPL-3.0-or-later）。

使用系统 libcairo + libpangocairo 直接绘制 1920x1080 深色监控看板，输出 PNG，
不依赖 ImageMagick/PIL，也不修改任何系统配置。数据采集全部来自 /proc、df 与 smartctl。
"""
from __future__ import annotations

import ctypes
import math
import os
import re
import subprocess
import time
from pathlib import Path

_CAIRO = ctypes.CDLL('libcairo.so.2')
_PANGO = ctypes.CDLL('libpango-1.0.so.0')
_PANGOCAIRO = ctypes.CDLL('libpangocairo-1.0.so.0')

_D = ctypes.c_double
_P = ctypes.c_void_p
_I = ctypes.c_int

_CAIRO.cairo_image_surface_create.argtypes = [_I, _I, _I]
_CAIRO.cairo_image_surface_create.restype = _P
_CAIRO.cairo_create.argtypes = [_P]
_CAIRO.cairo_create.restype = _P
_CAIRO.cairo_destroy.argtypes = [_P]
_CAIRO.cairo_surface_destroy.argtypes = [_P]
_CAIRO.cairo_surface_write_to_png.argtypes = [_P, ctypes.c_char_p]
_CAIRO.cairo_surface_write_to_png.restype = _I
_CAIRO.cairo_save.argtypes = [_P]
_CAIRO.cairo_restore.argtypes = [_P]
_CAIRO.cairo_new_path.argtypes = [_P]
_CAIRO.cairo_close_path.argtypes = [_P]
_CAIRO.cairo_move_to.argtypes = [_P, _D, _D]
_CAIRO.cairo_line_to.argtypes = [_P, _D, _D]
_CAIRO.cairo_arc.argtypes = [_P, _D, _D, _D, _D, _D]
_CAIRO.cairo_rectangle.argtypes = [_P, _D, _D, _D, _D]
_CAIRO.cairo_fill.argtypes = [_P]
_CAIRO.cairo_stroke.argtypes = [_P]
_CAIRO.cairo_clip.argtypes = [_P]
_CAIRO.cairo_set_source_rgb.argtypes = [_P, _D, _D, _D]
_CAIRO.cairo_set_source_rgba.argtypes = [_P, _D, _D, _D, _D]
_CAIRO.cairo_set_source.argtypes = [_P, _P]
_CAIRO.cairo_set_source_surface.argtypes = [_P, _P, _D, _D]
_CAIRO.cairo_set_line_width.argtypes = [_P, _D]
_CAIRO.cairo_set_line_cap.argtypes = [_P, _I]
_CAIRO.cairo_pattern_create_linear.argtypes = [_D, _D, _D, _D]
_CAIRO.cairo_pattern_create_linear.restype = _P
_CAIRO.cairo_pattern_add_color_stop_rgba.argtypes = [_P, _D, _D, _D, _D, _D]
_CAIRO.cairo_pattern_destroy.argtypes = [_P]

_PANGOCAIRO.pango_cairo_create_layout.argtypes = [_P]
_PANGOCAIRO.pango_cairo_create_layout.restype = _P
_PANGOCAIRO.pango_cairo_show_layout.argtypes = [_P, _P]
_PANGO.pango_font_description_from_string.argtypes = [ctypes.c_char_p]
_PANGO.pango_font_description_from_string.restype = _P
_PANGO.pango_font_description_free.argtypes = [_P]
_PANGO.pango_layout_set_font_description.argtypes = [_P, _P]
_PANGO.pango_layout_set_text.argtypes = [_P, ctypes.c_char_p, _I]
_PANGO.pango_layout_set_alignment.argtypes = [_P, _I]
_PANGO.pango_layout_set_width.argtypes = [_P, _I]
_PANGO.pango_layout_get_pixel_size.argtypes = [_P, ctypes.POINTER(_I), ctypes.POINTER(_I)]
_PANGO.g_object_unref.argtypes = [_P]

CAIRO_FORMAT_ARGB32 = 0
CAIRO_LINE_CAP_ROUND = 1
PANGO_ALIGN_LEFT = 0
PANGO_ALIGN_CENTER = 1
PANGO_ALIGN_RIGHT = 2
FONT = 'WenQuanYi Zen Hei'
_FONT_CACHE = {}

# 配色（深色高档仪表盘）
BG_TOP = (0.024, 0.047, 0.094)
BG_BOT = (0.047, 0.114, 0.200)
CARD_BG = (0.063, 0.110, 0.184)
CARD_BG_2 = (0.043, 0.090, 0.157)
CARD_LINE = (0.133, 0.227, 0.361)
TEXT = (0.945, 0.965, 0.980)
MUTED = (0.561, 0.667, 0.780)
DIM = (0.392, 0.478, 0.565)
CYAN = (0.133, 0.827, 0.933)
BLUE = (0.231, 0.510, 0.965)
PURPLE = (0.655, 0.545, 0.980)
GREEN = (0.204, 0.827, 0.600)
AMBER = (0.984, 0.749, 0.141)


def _read(path: str) -> str:
    try:
        return Path(path).read_text(encoding='utf-8', errors='replace')
    except OSError:
        return ''


def _cpu_ticks():
    parts = _read('/proc/stat').splitlines()[0].split()
    vals = [int(x) for x in parts[1:]]
    idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
    return sum(vals), idle


def _parse_net(text: str) -> dict:
    out = {}
    for line in text.splitlines()[2:]:
        name, _, rest = line.partition(':')
        name = name.strip()
        v = rest.split()
        if len(v) >= 16:
            out[name] = (int(v[0]), int(v[8]))
    return out


def _collect_disks() -> list:
    disks = []
    for dev, label in (('/dev/sda', '磁盘 1'), ('/dev/sdb', '磁盘 2')):
        if not os.path.exists(dev):
            continue
        info = {'dev': dev.split('/')[-1], 'label': label, 'model': '未知硬盘',
                'temp': '--', 'hours': '--', 'health': '未知', 'realloc': '--'}
        try:
            out = subprocess.check_output(['smartctl', '-i', '-A', '-H', dev], text=True, timeout=6)
            m = re.search(r'Device Model:\s+(.+)', out)
            if m:
                info['model'] = m.group(1).strip()
            m = re.search(r'SMART overall-health self-assessment test result:\s+(\S+)', out)
            if m:
                info['health'] = m.group(1)
            for line in out.splitlines():
                if 'Temperature_Celsius' in line:
                    info['temp'] = line.split()[-1]
                elif 'Power_On_Hours' in line:
                    info['hours'] = line.split()[-1]
                elif 'Reallocated_Sector_Ct' in line:
                    info['realloc'] = line.split()[-1]
        except (OSError, subprocess.SubprocessError):
            pass
        disks.append(info)
    return disks


def collect(smart_cache: dict = None, smart_ttl: float = 30.0) -> dict:
    """采集 NAS 实时监控数据（不含 SMART 时约 0.6 秒；smart_cache 用于低频缓存磁盘信息）。"""
    t1, i1 = _cpu_ticks()
    net1 = _parse_net(_read('/proc/net/dev'))
    time.sleep(0.6)
    t2, i2 = _cpu_ticks()
    net2 = _parse_net(_read('/proc/net/dev'))
    cpu_pct = 100.0 * (1.0 - (i2 - i1) / max(1, t2 - t1))
    load = _read('/proc/loadavg').split()
    loads = tuple(float(x) for x in load[:3]) if len(load) >= 3 else (0.0, 0.0, 0.0)

    mem = {}
    for line in _read('/proc/meminfo').splitlines():
        k, _, v = line.partition(':')
        parts = v.strip().split()
        if parts:
            mem[k] = int(parts[0])
    total_mb = mem.get('MemTotal', 0) / 1024.0
    free_mb = mem.get('MemAvailable', mem.get('MemFree', 0)) / 1024.0
    used_mb = max(0.0, total_mb - free_mb)
    mem_pct = 100.0 * used_mb / max(1.0, total_mb)

    def to_gb(s: str) -> float:
        m = re.match(r'([\d.]+)([TGMK])', s, re.I)
        if not m:
            return 0.0
        return float(m.group(1)) * {'T': 1024.0, 'G': 1.0, 'M': 1 / 1024, 'K': 1 / (1024 * 1024)}[m.group(2).upper()]

    pool = {'total': 0.0, 'used': 0.0, 'avail': 0.0, 'pct': 0}
    try:
        out = subprocess.check_output(['df', '-h', '/nas/pool0'], text=True, timeout=5)
        for line in out.splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 6 and parts[0] == 'cfs':
                pool = {'total': to_gb(parts[1]), 'used': to_gb(parts[2]),
                        'avail': to_gb(parts[3]), 'pct': int(parts[4].rstrip('%'))}
                break
    except (OSError, subprocess.SubprocessError):
        pass

    if smart_cache is not None and smart_cache.get('disks') and time.time() - float(smart_cache.get('ts') or 0) < smart_ttl:
        disks = smart_cache['disks']
    else:
        disks = _collect_disks()
        if smart_cache is not None:
            smart_cache['disks'] = disks
            smart_cache['ts'] = time.time()

    net = {'iface': '—', 'rx': 0.0, 'tx': 0.0, 'rxTotal': 0, 'txTotal': 0}
    candidates = [n for n in net2 if n.startswith(('enu', 'eth', 'end'))]
    best = None
    for name in candidates:
        total = sum(net2[name])
        if total > 0 and (best is None or total > best[1]):
            best = (name, total)
    if best:
        name = best[0]
        r0, t0 = net1.get(name, net2[name])
        r1, t1 = net2[name]
        net = {'iface': name, 'rx': max(0.0, (r1 - r0) / 0.6 / 1048576),
               'tx': max(0.0, (t1 - t0) / 0.6 / 1048576), 'rxTotal': r1, 'txTotal': t1}

    uptime = 0.0
    try:
        uptime = float(_read('/proc/uptime').split()[0])
    except (IndexError, ValueError):
        pass
    return {
        'cpu': round(max(0.0, min(100.0, cpu_pct)), 1),
        'load': loads,
        'cores': os.cpu_count() or 4,
        'memTotal': round(total_mb / 1024, 2),
        'memUsed': round(used_mb / 1024, 2),
        'memFree': round(free_mb / 1024, 2),
        'memPct': round(mem_pct, 1),
        'pool': pool,
        'disks': disks,
        'net': net,
        'host': os.uname().nodename,
        'time': time.strftime('%Y-%m-%d %H:%M:%S'),
        'uptime': uptime,
        'healthy': all(d['health'] == 'PASSED' for d in disks) if disks else True,
    }


class _Canvas:
    def __init__(self, w=1920, h=1080, cr=None):
        self.w, self.h = w, h
        self.cr = cr
        self.surf = None
        if cr is None:
            self.surf = _CAIRO.cairo_image_surface_create(CAIRO_FORMAT_ARGB32, w, h)
            self.cr = _CAIRO.cairo_create(self.surf)

    def close(self):
        if self.surf is not None:
            _CAIRO.cairo_destroy(self.cr)
            _CAIRO.cairo_surface_destroy(self.surf)

    def rgb(self, color, alpha=1.0):
        _CAIRO.cairo_set_source_rgba(self.cr, color[0], color[1], color[2], alpha)

    def rect(self, x, y, w, h, color, alpha=1.0):
        _CAIRO.cairo_new_path(self.cr)
        _CAIRO.cairo_rectangle(self.cr, x, y, w, h)
        self.rgb(color, alpha)
        _CAIRO.cairo_fill(self.cr)

    def roundrect(self, x, y, w, h, r, fill=None, stroke=None, line=1.5, alpha=1.0):
        cr = self.cr
        _CAIRO.cairo_new_path(cr)
        _CAIRO.cairo_arc(cr, x + r, y + r, r, math.pi, 1.5 * math.pi)
        _CAIRO.cairo_arc(cr, x + w - r, y + r, r, 1.5 * math.pi, 2 * math.pi)
        _CAIRO.cairo_arc(cr, x + w - r, y + h - r, r, 0, 0.5 * math.pi)
        _CAIRO.cairo_arc(cr, x + r, y + h - r, r, 0.5 * math.pi, math.pi)
        _CAIRO.cairo_close_path(cr)
        if fill:
            self.rgb(fill, alpha)
            if stroke:
                _CAIRO.cairo_set_source_rgba(cr, fill[0], fill[1], fill[2], alpha)
                _CAIRO.cairo_fill_preserve = getattr(_CAIRO, 'cairo_fill_preserve')
                _CAIRO.cairo_fill_preserve.argtypes = [_P]
                _CAIRO.cairo_fill_preserve(cr)
            else:
                _CAIRO.cairo_fill(cr)
        if stroke:
            _CAIRO.cairo_set_line_width(cr, line)
            self.rgb(stroke, alpha)
            _CAIRO.cairo_stroke(cr)

    def line(self, x1, y1, x2, y2, color, width=1.5, alpha=1.0):
        cr = self.cr
        _CAIRO.cairo_new_path(cr)
        _CAIRO.cairo_move_to(cr, x1, y1)
        _CAIRO.cairo_line_to(cr, x2, y2)
        _CAIRO.cairo_set_line_width(cr, width)
        self.rgb(color, alpha)
        _CAIRO.cairo_stroke(cr)

    def circle(self, cx, cy, r, color, alpha=1.0):
        cr = self.cr
        _CAIRO.cairo_new_path(cr)
        _CAIRO.cairo_arc(cr, cx, cy, r, 0, 2 * math.pi)
        self.rgb(color, alpha)
        _CAIRO.cairo_fill(cr)

    def gradient(self, x1, y1, x2, y2, stops):
        pat = _CAIRO.cairo_pattern_create_linear(x1, y1, x2, y2)
        for pos, color, alpha in stops:
            _CAIRO.cairo_pattern_add_color_stop_rgba(pat, pos, color[0], color[1], color[2], alpha)
        _CAIRO.cairo_set_source(self.cr, pat)
        return pat

    def ring(self, cx, cy, r, pct, color, width=16):
        cr = self.cr
        pct = max(0.0, min(100.0, pct))
        _CAIRO.cairo_set_line_cap(cr, CAIRO_LINE_CAP_ROUND)
        _CAIRO.cairo_set_line_width(cr, width)
        _CAIRO.cairo_new_path(cr)
        _CAIRO.cairo_arc(cr, cx, cy, r, 0, 2 * math.pi)
        self.rgb(CARD_LINE, 1.0)
        _CAIRO.cairo_stroke(cr)
        if pct > 0.5:
            _CAIRO.cairo_new_path(cr)
            _CAIRO.cairo_arc(cr, cx, cy, r, -math.pi / 2, -math.pi / 2 + 2 * math.pi * pct / 100.0)
            self.rgb(color, 1.0)
            _CAIRO.cairo_stroke(cr)

    def text(self, x, y, s, size=20, color=TEXT, bold=False, align='left', alpha=1.0):
        cr = self.cr
        layout = _PANGOCAIRO.pango_cairo_create_layout(cr)
        desc_str = '%s %s %d' % (FONT, 'Bold' if bold else 'Regular', size)
        desc = _FONT_CACHE.get(desc_str)
        if desc is None:
            desc = _PANGO.pango_font_description_from_string(desc_str.encode('utf-8'))
            _FONT_CACHE[desc_str] = desc
        _PANGO.pango_layout_set_font_description(layout, desc)
        _PANGO.pango_layout_set_text(layout, str(s).encode('utf-8'), -1)
        if align in ('center', 'right'):
            w = ctypes.c_int()
            h = ctypes.c_int()
            _PANGO.pango_layout_get_pixel_size(layout, ctypes.byref(w), ctypes.byref(h))
            x -= w.value / 2 if align == 'center' else w.value
        self.rgb(color, alpha)
        _CAIRO.cairo_move_to(cr, float(x), float(y))
        _PANGOCAIRO.pango_cairo_show_layout(cr, layout)
        _PANGO.g_object_unref(layout)

    def save(self, path: str):
        if self.surf is None:
            return
        rc = _CAIRO.cairo_surface_write_to_png(self.surf, str(path).encode('utf-8'))
        if rc != 0:
            raise OSError('Cairo PNG 写入失败，错误码 %d' % rc)


def _card(cv: _Canvas, x, y, w, h, title, accent):
    cv.roundrect(x, y, w, h, 22, fill=CARD_BG, stroke=CARD_LINE, line=1.5)
    cv.roundrect(x + 26, y + 26, 6, 24, 3, fill=accent)
    cv.text(x + 46, y + 24, title, 21, MUTED)


def render_clock(d: dict, cr) -> None:
    """仅绘制右上角时钟与日期/主机名（配合上一帧缓存做局部刷新）。"""
    cv = _Canvas(cr=cr)
    cv.text(1856, 46, d['time'][11:], 44, TEXT, True, 'right')
    cv.text(1856, 104, '%s   ·   %s' % (d['time'][:10], d['host']), 18, MUTED, False, 'right')


def render_backdrop(cr) -> None:
    """绘制静态背景（渐变 + 顶部光带 + 细网格），供常驻看板缓存复用。"""
    cv = _Canvas(1920, 1080, cr=cr)
    pat = cv.gradient(0, 0, 1920, 1080,
                      [(0, BG_TOP, 1.0), (0.55, (0.039, 0.082, 0.149), 1.0), (1, BG_BOT, 1.0)])
    _CAIRO.cairo_rectangle(cv.cr, 0, 0, 1920, 1080)
    _CAIRO.cairo_fill(cv.cr)
    _CAIRO.cairo_pattern_destroy(pat)
    pat2 = cv.gradient(0, 0, 1920, 0,
                       [(0, CYAN, 0), (0.45, CYAN, 0.45), (1, BLUE, 0)])
    _CAIRO.cairo_rectangle(cv.cr, 0, 0, 1920, 3)
    _CAIRO.cairo_fill(cv.cr)
    _CAIRO.cairo_pattern_destroy(pat2)
    for gx in range(80, 1920, 80):
        cv.line(gx, 0, gx, 1080, CYAN, 0.7, 0.025)
    for gy in range(80, 1080, 80):
        cv.line(0, gy, 1920, gy, CYAN, 0.7, 0.025)


def render(d: dict, out_path: str = None, cr=None, draw_clock: bool = True,
           backdrop_surf=None) -> str:
    """绘制看板；out_path 不为空时输出 PNG，cr 不为空时直接绘制到外部 Cairo 上下文。

    draw_clock=False 用于常驻看板缓存「不含时钟」的干净背景，避免局部刷新叠字。
    backdrop_surf 提供时直接复用静态背景缓存，省去每轮渐变与网格计算。
    """
    cv = _Canvas(1920, 1080, cr=cr)
    try:
        if backdrop_surf is not None:
            _CAIRO.cairo_set_source_surface(cv.cr, backdrop_surf, 0.0, 0.0)
            _CAIRO.cairo_rectangle(cv.cr, 0, 0, 1920, 1080)
            _CAIRO.cairo_fill(cv.cr)
        else:
            render_backdrop(cv.cr)

        # 顶部标题栏
        cv.roundrect(64, 52, 62, 62, 16, fill=CYAN)
        cv.text(95, 65, 'NAS', 21, (0.024, 0.047, 0.094), True, 'center')
        cv.text(146, 52, 'NAS SYSTEM OVERVIEW', 16, CYAN, True)
        cv.text(146, 80, '小米 NAS · 系统监控', 40, TEXT, True)
        if draw_clock:
            cv.text(1856, 46, d['time'][11:], 44, TEXT, True, 'right')
            cv.text(1856, 104, '%s   ·   %s' % (d['time'][:10], d['host']), 18, MUTED, False, 'right')
        cv.circle(690, 114, 7, GREEN if d['healthy'] else AMBER)
        cv.text(708, 104, '运行正常' if d['healthy'] else '注意检查', 18, GREEN if d['healthy'] else AMBER, True)
        cv.line(64, 152, 1856, 152, CARD_LINE, 1.5)

        # 上排三卡
        l1, l5, l15 = d['load']
        _card(cv, 64, 180, 560, 354, '处理器负载', CYAN)
        cv.ring(200, 372, 88, d['cpu'], CYAN)
        cv.text(200, 344, '%.1f%%' % d['cpu'], 36, TEXT, True, 'center')
        cv.text(200, 396, '%d 核心' % d['cores'], 17, MUTED, False, 'center')
        cv.text(332, 288, '平均负载', 18, MUTED)
        cv.text(332, 322, '%.2f' % l1, 36, TEXT, True)
        cv.text(332, 370, '1 / 5 / 15 分钟', 17, MUTED)
        cv.text(332, 406, '%.2f  ·  %.2f  ·  %.2f' % (l1, l5, l15), 20, TEXT)
        cv.text(332, 466, '实时采样 0.6 秒', 15, DIM)

        _card(cv, 652, 180, 560, 354, '内存使用', BLUE)
        cv.ring(788, 372, 88, d['memPct'], BLUE)
        cv.text(788, 344, '%.1f%%' % d['memPct'], 36, TEXT, True, 'center')
        cv.text(788, 396, '已用比例', 17, MUTED, False, 'center')
        cv.text(920, 288, '可用 / 总量', 18, MUTED)
        cv.text(920, 322, '%.2f GB' % d['memFree'], 34, TEXT, True)
        cv.text(920, 370, '已用 %.2f GB' % d['memUsed'], 19, TEXT)
        cv.text(920, 406, '总量 %.2f GB' % d['memTotal'], 18, MUTED)
        cv.text(920, 466, 'MemAvailable 口径', 15, DIM)

        p = d['pool']
        pb = max(0, min(100, p['pct']))
        _card(cv, 1240, 180, 616, 354, '存储池容量', PURPLE)
        cv.text(1272, 262, '%d%%' % pb, 58, TEXT, True)
        cv.text(1438, 296, '已使用空间', 20, MUTED)
        cv.roundrect(1272, 344, 552, 20, 10, fill=CARD_LINE)
        if pb > 0:
            cv.roundrect(1272, 344, max(20, 552 * pb / 100), 20, 10, fill=PURPLE)
        cv.text(1272, 414, '已用 %.2f TB' % (p['used'] / 1024), 21, TEXT)
        cv.text(1824, 414, '可用 %.2f TB' % (p['avail'] / 1024), 21, TEXT, False, 'right')
        cv.line(1272, 446, 1824, 446, CARD_LINE)
        cv.text(1272, 478, '总容量 %.2f TB   ·   Btrfs 存储池   ·   双盘冗余' % (p['total'] / 1024), 17, MUTED)

        # 下排：硬盘健康 + 网络与系统
        dy = 562
        _card(cv, 64, dy, 1140, 354, '硬盘健康 · SMART', GREEN)
        for i, dk in enumerate(d['disks'][:2]):
            x = 96 + i * 556
            ok = dk['health'] == 'PASSED'
            col = GREEN if ok else AMBER
            cv.roundrect(x, dy + 82, 528, 238, 16, fill=CARD_BG_2, stroke=CARD_LINE, line=1)
            cv.text(x + 24, dy + 108, '%s · %s' % (dk['label'], dk['dev']), 23, TEXT, True)
            cv.roundrect(x + 392, dy + 94, 112, 32, 16, fill=col, stroke=col, alpha=0.16)
            cv.text(x + 448, dy + 100, dk['health'], 16, col, True, 'center')
            cv.text(x + 24, dy + 152, dk['model'][:42], 16, MUTED)
            cv.line(x + 24, dy + 172, x + 504, dy + 172, CARD_LINE)
            cv.text(x + 24, dy + 186, '温度', 17, MUTED)
            cv.text(x + 92, dy + 182, '%s°C' % dk['temp'], 28, TEXT, True)
            cv.text(x + 260, dy + 186, '通电', 17, MUTED)
            cv.text(x + 326, dy + 184, '%s h' % dk['hours'], 24, TEXT)
            cv.text(x + 24, dy + 242, '重映射扇区', 17, MUTED)
            cv.text(x + 158, dy + 238, dk['realloc'], 24, GREEN, True)
            cv.text(x + 326, dy + 244, 'SMART 自检正常' if ok else '请检查硬盘', 16, DIM)

        net = d['net']
        up_m = d['uptime'] / 60
        _card(cv, 1232, dy, 624, 354, '网络与系统', CYAN)
        cv.text(1264, dy + 92, '网口 %s · 实时速率' % net['iface'], 18, MUTED)
        cv.text(1264, dy + 138, '↓ %.1f MB/s' % net['rx'], 36, CYAN, True)
        cv.text(1264, dy + 192, '↑ %.1f MB/s' % net['tx'], 36, PURPLE, True)
        cv.line(1264, dy + 252, 1824, dy + 252, CARD_LINE)
        cv.text(1264, dy + 276, '累计接收 %.1f GB  ·  发送 %.1f GB' % (
            net['rxTotal'] / 1073741824, net['txTotal'] / 1073741824), 17, MUTED)
        cv.text(1264, dy + 312, '系统已运行 %d 天 %d 小时 %d 分' % (
            int(up_m // 1440), int(up_m % 1440 // 60), int(up_m % 60)), 17, DIM)

        # 底部状态条
        cv.line(64, 954, 1856, 954, CARD_LINE, 1.5)
        cv.circle(76, 1002, 6, GREEN if d['healthy'] else AMBER)
        cv.text(96, 992, '所有监控指标正常   ·   CPU / 内存 / 存储池 / SMART / 网络', 18, MUTED)
        cv.text(1856, 992, 'HDMI 大屏投放 · NAS 监控看板', 17, DIM, False, 'right')
        if out_path:
            cv.save(out_path)
        return out_path
    finally:
        cv.close()


if __name__ == '__main__':
    import sys
    data = collect()
    out = sys.argv[1] if len(sys.argv) > 1 else '/tmp/hdmicast-dashboard.png'
    render(data, out)
    print('DASHBOARD-OK', out)
