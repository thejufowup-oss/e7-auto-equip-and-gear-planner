"""E7 Gear Planner bridge: reads and clicks in the Epic Seven window (Windows, STOVE or Steam).

Started by "Start bridge.bat", which runs it as administrator (the game runs elevated).

What it does
  * Clicks inside the game window with posted input, so your own mouse and
    keyboard stay free. Keep the pointer off the game window during a run.
    Press F8 to stop a run.
  * Reads the game with PrintWindow and the Windows OCR engine (windows_ocr.ps1).
  * Equips a whole build: for each slot it opens Change, filters by set and
    substats, reads the list, picks the piece whose main stat and substats
    match exactly, checks it, and presses Equip.
  * Scans a hero (gear, artifact, stats) and the gear and artifact inventory.
  * Equips a spare artifact, or replaces the one that is on ("artifact" in an equip plan).

The planner helper talks to it through files in this folder:
  cmd.json       the next command
  result.json    what happened; shot.jpg shows the end state
  progress.json  progress of a long run
  status.json    heartbeat, so the planner knows the bridge is running
"""
import ctypes
from ctypes import wintypes as w
import json
import os
import re
import struct
import subprocess
import sys
import threading
import time
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
CMD = os.path.join(HERE, 'cmd.json')
RESULT = os.path.join(HERE, 'result.json')
OCR_IMAGE = os.path.join(HERE, 'ocr_tmp.png')
OCR_SCRIPT = os.path.join(HERE, 'windows_ocr.ps1')
GAME_TITLE = 'Epic Seven'

try:
    from PIL import Image  # optional: small JPEG screenshots
except ImportError:
    Image = None

# ---- Layout, measured on a 2882 x 1621 client; scaled to the real size. ----
REF_W, REF_H = 2882, 1621
SLOT = {'Weapon': (1006, 720), 'Helmet': (1006, 956), 'Armor': (1006, 1194),
        'Necklace': (2000, 720), 'Ring': (2000, 956), 'Boots': (2000, 1194)}   # further right, the hero list catches clicks
CHANGE = (1398, 1310)      # "Change" in the slot popup
FILTER = (2326, 240)       # sort/filter button on the Equip screen
SET_ROW = (1360, 738)      # Set "Tap to choose"
SET_CLOSE = (1080, 386)
SUB_ROW = (1360, 1262)     # Substat "Tap to choose"
SUB_CLOSE = (1040, 386)
PLUS = (1754, 1148)        # "Include All Selected" +
PANEL_CLOSE = (400, 1100)
EQUIP = (1520, 1508)
BACK = (80, 76)
LIST_DRAG = ((2500, 1450), (2500, 400))
LIST_ROW_X = 2500
SETS = {'attack': (1720, 492), 'defense': (2430, 492), 'health': (1700, 612), 'speed': (2412, 612),
        'critical': (1740, 730), 'destruction': (2464, 730), 'hit': (1700, 850), 'resist': (2412, 850),
        'lifesteal': (1720, 968), 'counter': (2426, 968), 'unity': (1720, 1088), 'immunity': (2470, 1088),
        'rage': (1724, 1206), 'penetration': (2464, 1206), 'revenge': (1720, 1326), 'injury': (2408, 1326),
        'protection': (1780, 1444), 'torrent': (2420, 1444)}
SET_ALIASES = {'crit': 'critical', 'destroy': 'destruction', 'res': 'resist', 'resistance': 'resist',
               'acc': 'hit', 'accuracy': 'hit', 'hp': 'health', 'def': 'defense', 'atk': 'attack'}
SUBS = {'Health%': (2440, 868), 'Attack': (1720, 980), 'Speed': (2406, 980), 'Defense': (1740, 1092),
        'Crit Chance': (2530, 1092), 'Health': (1726, 1204), 'Crit Dmg': (2540, 1206),
        'Attack%': (1760, 1316), 'Effectiveness': (2486, 1318), 'Defense%': (1786, 1430),
        'Resistance': (2530, 1430)}
# OCR regions (x0, y0, x1, y1)
TITLE = (0, 0, 1300, 150)   # include the "<" arrow and some margin, or OCR misses "Equip"
TITLE_RETRY = ((0, 0, 900, 160), (0, 0, 700, 160))
EQUIPPED_PANEL = (50, 610, 990, 1040)
SELECTING_PANEL = (1050, 610, 1990, 1040)
LIST = (2330, 310, 2870, 1610)
EQUIP_AREA = (30, 1380, 2000, 1621)   # where the Equip / Unequip buttons sit
POPUP_AREA = (1040, 1230, 1860, 1390)  # Unequip / Change / Modify row of the slot popup

# ---- Win32 ----
user = ctypes.WinDLL('user32', use_last_error=True)
gdi = ctypes.WinDLL('gdi32', use_last_error=True)
kernel = ctypes.WinDLL('kernel32', use_last_error=True)
ENUMPROC = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [('dx', w.LONG), ('dy', w.LONG), ('mouseData', w.DWORD), ('dwFlags', w.DWORD),
                ('time', w.DWORD), ('dwExtraInfo', ctypes.c_size_t)]


class INPUT(ctypes.Structure):
    _fields_ = [('type', w.DWORD), ('mi', MOUSEINPUT)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [('wVk', w.WORD), ('wScan', w.WORD), ('dwFlags', w.DWORD), ('time', w.DWORD), ('dwExtraInfo', ctypes.c_size_t)]


class _KI(ctypes.Structure):
    _fields_ = [('type', w.DWORD), ('ki', KEYBDINPUT)]


class KINPUT(ctypes.Structure):   # keyboard INPUT, padded to the size of the mouse INPUT union
    _fields_ = [('type', w.DWORD), ('ki', KEYBDINPUT), ('pad', ctypes.c_ubyte * (ctypes.sizeof(INPUT) - ctypes.sizeof(_KI)))]


KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x0002, 0x0004
VK = {'enter': 0x0D, 'backspace': 0x08, 'escape': 0x1B, 'tab': 0x09, 'delete': 0x2E, 'end': 0x23, 'home': 0x24}


for name, args, res in (
        ('EnumWindows', [ENUMPROC, w.LPARAM], w.BOOL),
        ('GetWindowTextW', [w.HWND, w.LPWSTR, ctypes.c_int], ctypes.c_int),
        ('GetClassNameW', [w.HWND, w.LPWSTR, ctypes.c_int], ctypes.c_int),
        ('IsWindowVisible', [w.HWND], w.BOOL), ('IsWindow', [w.HWND], w.BOOL), ('IsIconic', [w.HWND], w.BOOL),
        ('GetClientRect', [w.HWND, ctypes.POINTER(w.RECT)], w.BOOL),
        ('GetWindowRect', [w.HWND, ctypes.POINTER(w.RECT)], w.BOOL),
        ('ClientToScreen', [w.HWND, ctypes.POINTER(w.POINT)], w.BOOL),
        ('GetCursorPos', [ctypes.POINTER(w.POINT)], w.BOOL), ('SetCursorPos', [ctypes.c_int, ctypes.c_int], w.BOOL),
        ('WindowFromPoint', [w.POINT], w.HWND), ('GetAncestor', [w.HWND, w.UINT], w.HWND),
        ('GetWindowDC', [w.HWND], w.HDC), ('ReleaseDC', [w.HWND, w.HDC], ctypes.c_int),
        ('PrintWindow', [w.HWND, w.HDC, w.UINT], w.BOOL),
        ('GetForegroundWindow', [], w.HWND), ('SetForegroundWindow', [w.HWND], w.BOOL),
        ('BringWindowToTop', [w.HWND], w.BOOL),
        ('GetWindowThreadProcessId', [w.HWND, ctypes.c_void_p], w.DWORD),
        ('AttachThreadInput', [w.DWORD, w.DWORD, w.BOOL], w.BOOL),
        ('SendInput', [w.UINT, ctypes.POINTER(INPUT), ctypes.c_int], w.UINT),
        ('PostMessageW', [w.HWND, w.UINT, w.WPARAM, w.LPARAM], w.BOOL),
        ('GetAsyncKeyState', [ctypes.c_int], ctypes.c_short)):
    fn = getattr(user, name); fn.argtypes, fn.restype = args, res
kernel.GetCurrentThreadId.restype = w.DWORD
gdi.CreateCompatibleDC.argtypes = [w.HDC]; gdi.CreateCompatibleDC.restype = w.HDC
gdi.CreateCompatibleBitmap.argtypes = [w.HDC, ctypes.c_int, ctypes.c_int]; gdi.CreateCompatibleBitmap.restype = w.HBITMAP
gdi.SelectObject.argtypes = [w.HDC, w.HGDIOBJ]; gdi.SelectObject.restype = w.HGDIOBJ
gdi.DeleteObject.argtypes = [w.HGDIOBJ]; gdi.DeleteDC.argtypes = [w.HDC]
gdi.GetDIBits.argtypes = [w.HDC, w.HBITMAP, w.UINT, w.UINT, ctypes.c_void_p, ctypes.c_void_p, w.UINT]
gdi.GetDIBits.restype = ctypes.c_int

MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP, MK_LBUTTON = 0x0200, 0x0201, 0x0202, 0x0001
WM_KEYDOWN, WM_KEYUP, WM_CHAR = 0x0100, 0x0101, 0x0102
VK_F8 = 0x77
# Background mode (default): input is posted to the game window as messages, like the E7 Refresher's
# background mode, so your real pointer and keyboard stay free. The game ignores posted clicks while
# your pointer rests on its window, so the bridge waits (up to 10 s) for the pointer to leave.
BACKGROUND = '--mouse' not in sys.argv


import gear_guard as guard


class Stop(Exception):
    pass


def dpi_aware():
    try:
        user.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user.SetProcessDpiAwarenessContext.restype = w.BOOL
        if user.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except AttributeError:
        pass
    user.SetProcessDPIAware()


def find_game():
    found = []

    @ENUMPROC
    def visit(handle, _):
        title, cls = ctypes.create_unicode_buffer(64), ctypes.create_unicode_buffer(64)
        user.GetWindowTextW(handle, title, 64); user.GetClassNameW(handle, cls, 64)
        if user.IsWindowVisible(handle) and title.value == GAME_TITLE and cls.value.startswith('GLFW'):
            found.append(handle)
        return True
    user.EnumWindows(visit, 0)
    if not found:
        raise Stop('Epic Seven window not found. Start the game first.')
    if len(found) > 1:
        raise Stop('More than one Epic Seven window is open.')
    return found[0]


def client_size(hwnd):
    rect = w.RECT()
    return (rect.right, rect.bottom) if user.GetClientRect(hwnd, ctypes.byref(rect)) else (0, 0)


GWL_STYLE = -16
WS_THICKFRAME, WS_MAXIMIZEBOX, WS_MINIMIZEBOX = 0x00040000, 0x00010000, 0x00020000
SWP_NOMOVE, SWP_NOZORDER, SWP_FRAMECHANGED, SWP_NOACTIVATE = 0x2, 0x4, 0x20, 0x10
user.GetWindowLongW.restype = ctypes.c_long
user.SetWindowLongW.restype = ctypes.c_long


def window_info(hwnd):
    outer = w.RECT(); user.GetWindowRect(hwnd, ctypes.byref(outer))
    style = user.GetWindowLongW(hwnd, GWL_STYLE) & 0xffffffff
    return {'client': list(client_size(hwnd)), 'window': [outer.left, outer.top, outer.right - outer.left, outer.bottom - outer.top],
            'style': hex(style), 'resizable': bool(style & WS_THICKFRAME), 'maximize': bool(style & WS_MAXIMIZEBOX)}


def make_resizable(hwnd):
    """Give the game window a sizing border and a maximise button (Windows allows it from an elevated process)."""
    style = user.GetWindowLongW(hwnd, GWL_STYLE) & 0xffffffff
    want = style | WS_THICKFRAME | WS_MAXIMIZEBOX | WS_MINIMIZEBOX
    if want != style:
        user.SetWindowLongW(hwnd, GWL_STYLE, ctypes.c_long(want - (1 << 32) if want >= 1 << 31 else want))
        user.SetWindowPos(hwnd, 0, 0, 0, 0, 0, SWP_NOMOVE | 0x1 | SWP_NOZORDER | SWP_FRAMECHANGED | SWP_NOACTIVATE)
    return want != style


def set_client_size(hwnd, cw, ch):
    """Resize so the client area is cw x ch, keeping the window's top-left corner."""
    outer = w.RECT(); user.GetWindowRect(hwnd, ctypes.byref(outer))
    now = client_size(hwnd)
    ww = (outer.right - outer.left) + cw - now[0]
    wh = (outer.bottom - outer.top) + ch - now[1]
    user.SetWindowPos(hwnd, 0, 0, 0, ww, wh, SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE)


def cursor():
    point = w.POINT()
    user.GetCursorPos(ctypes.byref(point))
    return point.x, point.y


def _write_atomic(path, data):
    """Write via a temp file and swap it in. Windows can refuse the swap for a moment (a reader, an
    antivirus scan); retry the whole step, then fall back to writing the file directly."""
    for _ in range(20):
        try:
            with open(path + '.tmp', 'wb') as handle:
                handle.write(data)
            os.replace(path + '.tmp', path)
            return
        except (PermissionError, FileNotFoundError):
            time.sleep(.1)
    try:
        with open(path, 'wb') as handle:
            handle.write(data)
    except OSError:
        pass   # a status or scratch file is never worth stopping a run for


# ---- Capture ----

class Frame:
    """One PrintWindow capture of the game's client area (BGRX)."""
    last = 0.0                                   # when the last capture was taken (clicks keep clear of it)

    def __init__(self, hwnd):
        outer, origin = w.RECT(), w.POINT(0, 0)
        self.w, self.h = client_size(hwnd)
        if not user.GetWindowRect(hwnd, ctypes.byref(outer)) or not user.ClientToScreen(hwnd, ctypes.byref(origin)):
            raise Stop('The game window closed.')
        ow, oh = outer.right - outer.left, outer.bottom - outer.top
        if ow <= 0 or oh <= 0 or self.w <= 0 or self.h <= 0:
            raise Stop('The game window is minimized or hidden.')
        window_dc = user.GetWindowDC(hwnd)
        memory_dc = gdi.CreateCompatibleDC(window_dc)
        bitmap = gdi.CreateCompatibleBitmap(window_dc, ow, oh)
        previous = gdi.SelectObject(memory_dc, bitmap)
        try:
            printed = user.PrintWindow(hwnd, memory_dc, 2)  # PW_RENDERFULLCONTENT
            gdi.SelectObject(memory_dc, previous)
            header = (ctypes.c_uint32 * 10)(40, ow, (-oh) & 0xffffffff, 1 | (32 << 16), 0, 0, 0, 0, 0, 0)
            pixels = ctypes.create_string_buffer(ow * oh * 4)
            rows = gdi.GetDIBits(memory_dc, bitmap, 0, oh, pixels, header, 0)
        finally:
            gdi.DeleteObject(bitmap); gdi.DeleteDC(memory_dc); user.ReleaseDC(hwnd, window_dc)
        if not printed or rows != oh:
            raise Stop('Windows could not capture the game window. Run this terminal as administrator.')
        self.raw, self.stride = pixels.raw, ow * 4
        self.ox, self.oy = origin.x - outer.left, origin.y - outer.top
        Frame.last = time.time()

    def rgb(self, box, step=1):
        """RGB bytes of box = (x0, y0, x1, y1), keeping every `step`-th pixel."""
        x0, y0, x1, y1 = box
        out, width, height = bytearray(), 0, 0
        for y in range(y0, y1, step):
            start = (self.oy + y) * self.stride + (self.ox + x0) * 4
            line = self.raw[start:start + (x1 - x0) * 4]
            b, g, r = line[0::4 * step], line[1::4 * step], line[2::4 * step]
            width = len(b)
            row = bytearray(width * 3)
            row[0::3], row[1::3], row[2::3] = r, g, b
            out += row
            height += 1
        return width, height, bytes(out)

    def save_png(self, path, box, step=1, zoom=1):
        width, height, data = self.rgb(box, step)
        stride = width * 3
        lines = [data[i * stride:(i + 1) * stride] for i in range(height)]
        if zoom == 2:   # pixel-double: Windows OCR reads small game text far better when it is larger
            doubled = []
            for line in lines:
                big = bytearray(len(line) * 2)
                for k in range(3):
                    big[k::6] = line[k::3]
                    big[3 + k::6] = line[k::3]
                big = bytes(big)
                doubled += [big, big]
            lines, width, height = doubled, width * 2, height * 2
        rows = b''.join(b'\x00' + line for line in lines)

        def chunk(kind, payload):
            return struct.pack('>I', len(payload)) + kind + payload + struct.pack('>I', zlib.crc32(kind + payload) & 0xffffffff)
        png = (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
               + chunk(b'IDAT', zlib.compress(rows, 1)) + chunk(b'IEND', b''))
        _write_atomic(path, png)

    def save_ocr_png(self, path, box, zoom=2, threshold=150, invert=False):
        """Black text on white for OCR: bright game text (white/gold) becomes black, everything else white.
        invert=True keeps white text on black instead."""
        x0, y0, x1, y1 = box
        fg, bg = (255, 0) if invert else (0, 255)
        if threshold < 0:   # soft: inverted greyscale, keeps anti-aliasing
            table = bytes((v if invert else 255 - v) for v in range(256))
        else:
            table = bytes(fg if v >= threshold else bg for v in range(256))
        lines = []
        for y in range(y0, y1):
            start = (self.oy + y) * self.stride + (self.ox + x0) * 4
            g = self.raw[start:start + (x1 - x0) * 4][1::4].translate(table)   # green channel
            if zoom == 2:
                big = bytearray(len(g) * 2); big[0::2] = g; big[1::2] = g
                g = bytes(big)
            rgb = bytearray(len(g) * 3); rgb[0::3] = g; rgb[1::3] = g; rgb[2::3] = g   # OCR wants colour, not Gray8
            lines += [bytes(rgb)] * zoom
        width, height = (x1 - x0) * zoom, len(lines)
        rows = b''.join(b'\x00' + line for line in lines)

        def chunk(kind, payload):
            return struct.pack('>I', len(payload)) + kind + payload + struct.pack('>I', zlib.crc32(kind + payload) & 0xffffffff)
        png = (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
               + chunk(b'IDAT', zlib.compress(rows, 1)) + chunk(b'IEND', b''))
        _write_atomic(path, png)

    def save_shot(self):
        """Half-size screenshot: JPEG with Pillow, PNG without. Returns the file name."""
        if Image is not None:
            width, height, data = self.rgb((0, 0, self.w, self.h), 2)
            path = os.path.join(HERE, 'shot.jpg')
            Image.frombytes('RGB', (width, height), data).save(path + '.tmp', 'JPEG', quality=80)
            os.replace(path + '.tmp', path)
            return 'shot.jpg'
        self.save_png(os.path.join(HERE, 'shot.png'), (0, 0, self.w, self.h), 2)
        return 'shot.png'


# ---- OCR (Windows OCR through the E7 Refresher's script, kept running) ----

class Ocr:
    def __init__(self):
        if not os.path.isfile(OCR_SCRIPT):
            raise Stop(f'OCR script not found: {OCR_SCRIPT}')
        env = dict(os.environ, E7_MOUSE_OCR_SERVE='1')
        self.proc = subprocess.Popen(
            ['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', OCR_SCRIPT],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding='utf-8', env=env, creationflags=0x08000000)

    def words(self, frame, box, zoom=2, threshold=150, invert=False):
        """[(text, x0, y0, x1, y1)] in client pixels. threshold=0 sends the plain colour image."""
        if threshold:
            frame.save_ocr_png(OCR_IMAGE, box, zoom, threshold, invert)
        else:
            frame.save_png(OCR_IMAGE, box, zoom=zoom)
        self.proc.stdin.write(OCR_IMAGE + '\n'); self.proc.stdin.flush()
        line = ''
        while not line.strip():
            line = self.proc.stdout.readline()
            if not line:
                raise Stop('The OCR helper exited.')
        reply = json.loads(line)
        if 'error' in reply:
            raise Stop('OCR: ' + reply['error'])
        found = reply.get('words') or []
        if isinstance(found, dict):
            found = [found]
        return [(item['text'], box[0] + item['box'][0] / zoom, box[1] + item['box'][1] / zoom,
                 box[0] + item['box'][2] / zoom, box[1] + item['box'][3] / zoom) for item in found]

    def close(self):
        try:
            self.proc.stdin.close(); self.proc.wait(timeout=3)
        except Exception:
            self.proc.kill()


NUMBER = re.compile(r'\d[\d,.]*%?')
DIGIT_FIX = str.maketrans({'O': '0', 'o': '0', 'I': '1', 'l': '1', '|': '1'})


def tokens(words):
    """Numbers read from OCR words, e.g. ['2835', '19%', '10']. Rejoins '2,' + '835'."""
    merged = []
    for text, *_ in sorted(words, key=lambda item: (round(item[2] / 12), item[1])):
        if any(ch.isdigit() for ch in text):
            text = text.translate(DIGIT_FIX)
        if merged and merged[-1].endswith((',', '.')) and text[:1].isdigit():
            merged[-1] += text
        else:
            merged.append(text)
    out = []
    for text in merged:
        for match in NUMBER.findall(text):
            value = match.rstrip(',.')
            digits = re.sub(r'[,.%]', '', value)
            if digits:
                out.append(digits + ('%' if value.endswith('%') else ''))
    return out


def norm(value):
    value = str(value).strip()
    return re.sub(r'[^\d]', '', value) + ('%' if value.endswith('%') else '')


def contains(have, want):
    pool = list(have)
    for item in want:
        if item not in pool:
            return False
        pool.remove(item)
    return True


# ---- Game control with the real mouse ----

class Game:
    def __init__(self):
        self.hwnd = find_game()
        self.refresh()
        self.expected = None   # where we last left the pointer

    def refresh(self):
        """Re-read the window size; called before every command."""
        if not user.IsWindow(self.hwnd):
            self.hwnd = find_game()
        self.size = client_size(self.hwnd)
        if (self.size[0] <= 0 or self.size[1] <= 0) and user.IsIconic(self.hwnd):
            # minimized: bring the window back where it was, without giving it the keyboard
            user.ShowWindow.argtypes, user.ShowWindow.restype = [w.HWND, ctypes.c_int], w.BOOL
            user.ShowWindow(self.hwnd, 4)                   # SW_SHOWNOACTIVATE
            end = time.time() + 4
            while time.time() < end and min(client_size(self.hwnd)) <= 0:
                time.sleep(.2)
            time.sleep(1.5)                                 # the game needs a moment to draw again
            self.size = client_size(self.hwnd)
        if self.size[0] <= 0 or self.size[1] <= 0:
            raise Stop('The game window is minimized or hidden.')
        self.sx, self.sy = self.size[0] / REF_W, self.size[1] / REF_H
        if not hasattr(self, 'ocr'):
            self.ocr = None

    def p(self, point):
        return round(point[0] * self.sx), round(point[1] * self.sy)

    def box(self, box):
        return self.p(box[:2]) + self.p(box[2:])

    def check(self):
        if not user.IsWindow(self.hwnd):
            raise Stop('The game window closed.')
        if user.IsIconic(self.hwnd):
            raise Stop('The game window is minimized.')
        now = client_size(self.hwnd)
        if abs(now[0] - self.size[0]) > 8 or abs(now[1] - self.size[1]) > 8:
            raise Stop('The game window was resized during the run.')
        if user.GetAsyncKeyState(VK_F8) & 0x8001:
            raise Stop('Stopped with F8.')
        if not BACKGROUND and self.expected is not None and cursor() != self.expected:
            raise Stop('You moved the mouse, so I stopped. Nothing else was clicked.')
        if BACKGROUND:
            self.wait_pointer_off()
        if getattr(self, 'need_focus', False) and user.GetForegroundWindow() != self.hwnd:
            print('  The game lost focus: bringing it back to the front.', flush=True)
            for _ in range(3):
                self.front()
                if user.GetForegroundWindow() == self.hwnd:
                    break
                time.sleep(.5)
            if user.GetForegroundWindow() != self.hwnd:
                raise Stop('Windows would not give the game focus, so I stopped.')
            time.sleep(.6)                 # the game swallows the first click after getting focus
        if os.path.exists(STOP_FLAG):
            try:
                os.remove(STOP_FLAG)
            except OSError:
                pass
            raise Stop('Stopped from the planner.')

    def pointer_on_game(self):
        p = w.POINT()
        if not user.GetCursorPos(ctypes.byref(p)):
            return False
        hit = user.WindowFromPoint(p)
        return bool(hit) and user.GetAncestor(hit, 2) == self.hwnd

    def wait_pointer_off(self):
        if not self.pointer_on_game():
            return
        print('  Waiting: move your mouse off the game window (the game ignores background clicks under it).', flush=True)
        self.paused = True
        deadline = time.time() + 30
        while self.pointer_on_game():
            if time.time() > deadline:
                raise Stop('Your mouse stayed on the game window for 30 seconds, so I stopped. '
                           'Move it off the game and start again.')
            time.sleep(.1)
        time.sleep(.2)

    def post_mouse(self, msg, x, y, flags=0):
        user.PostMessageW(self.hwnd, msg, flags, ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF))

    def front(self):
        if user.GetForegroundWindow() == self.hwnd:
            return
        foreground = user.GetForegroundWindow()
        theirs = user.GetWindowThreadProcessId(foreground, None) if foreground else 0
        mine = kernel.GetCurrentThreadId()
        attached = bool(theirs) and theirs != mine and user.AttachThreadInput(mine, theirs, True)
        try:
            user.SetForegroundWindow(self.hwnd); user.BringWindowToTop(self.hwnd)
        finally:
            if attached:
                user.AttachThreadInput(mine, theirs, False)
        time.sleep(.3)

    def _screen(self, x, y):
        point = w.POINT(x, y)
        user.ClientToScreen(self.hwnd, ctypes.byref(point))
        hit = user.WindowFromPoint(point)
        if not hit or user.GetAncestor(hit, 2) != self.hwnd:
            raise Stop(f'Something covers the game at {x},{y}. Move other windows off the game.')
        return point.x, point.y

    def _move(self, sx, sy):
        user.SetCursorPos(sx, sy)
        time.sleep(.02)
        if cursor() != (sx, sy):
            raise Stop('You moved the mouse, so I stopped.')
        self.expected = (sx, sy)

    def _button(self, flags):
        event = INPUT(type=0, mi=MOUSEINPUT(0, 0, 0, flags, 0, 0))
        if user.SendInput(1, ctypes.byref(event), ctypes.sizeof(INPUT)) != 1:
            raise Stop('Windows refused the mouse input. Is this terminal running as administrator?')

    def click_client(self, x, y, hold=.08):
        gap = max(.3 - (time.time() - getattr(self, 'last_click', 0)),     # the game ignores faster clicks
                  .2 - (time.time() - Frame.last))                        # and a click right after a capture
        if gap > 0:
            time.sleep(gap)
        self.check()
        if not (0 <= x < self.size[0] and 0 <= y < self.size[1]):
            raise Stop(f'Target {x},{y} is outside the game window.')
        self.guard(x, y)
        gap = .2 - (time.time() - Frame.last)                     # the guard's capture: keep the same distance
        if gap > 0:
            time.sleep(gap)
        self.last_click = time.time()
        if BACKGROUND:
            for dx in (-2, 0):                           # arrive like a real pointer does
                self.post_mouse(WM_MOUSEMOVE, x + dx, y); time.sleep(.02)
            if self.pointer_on_game():                   # the game would take the press where your pointer is
                raise Stop('Your mouse moved onto the game window just before a click, so I stopped. Nothing was '
                           'clicked. Keep the mouse off the game and start again.')
            self.post_mouse(WM_LBUTTONDOWN, x, y, MK_LBUTTON); time.sleep(hold)
            self.post_mouse(WM_LBUTTONUP, x, y)
            return
        self.front()
        self._move(*self._screen(x, y))
        self._button(MOUSEEVENTF_LEFTDOWN); time.sleep(.06); self._button(MOUSEEVENTF_LEFTUP)

    def _key(self, vk=0, scan=0, flags=0):
        if BACKGROUND:
            if flags & KEYEVENTF_UNICODE:
                if not flags & KEYEVENTF_KEYUP:
                    user.PostMessageW(self.hwnd, WM_CHAR, scan, 1)
            else:
                up = bool(flags & KEYEVENTF_KEYUP)
                user.PostMessageW(self.hwnd, WM_KEYUP if up else WM_KEYDOWN, vk, (0xC0000001 if up else 1))
            return
        event = KINPUT(type=1, ki=KEYBDINPUT(vk, scan, flags, 0, 0))
        if user.SendInput(1, ctypes.cast(ctypes.byref(event), ctypes.POINTER(INPUT)), ctypes.sizeof(INPUT)) != 1:
            raise Stop('Windows refused the keyboard input. Is this terminal running as administrator?')

    def _send_key(self, vk=0, scan=0, flags=0):
        event = KINPUT(type=1, ki=KEYBDINPUT(vk, scan, flags, 0, 0))
        if user.SendInput(1, ctypes.cast(ctypes.byref(event), ctypes.POINTER(INPUT)), ctypes.sizeof(INPUT)) != 1:
            raise Stop('Windows refused the keyboard input. Is the bridge running as administrator?')

    def post_text(self, text, gap=.06):
        """Type without focus: characters posted to the game window. Check the result; some text boxes ignore it."""
        self.check()
        for ch in text:
            user.PostMessageW(self.hwnd, WM_CHAR, ord(ch), 1); time.sleep(gap)

    def type_text(self, text, gap=.05):
        """Typing uses real keyboard events: posted characters pile up in the game's text box.
        The game must have focus (it needs it for text boxes anyway); the pointer is never moved."""
        self.check()
        self.front()
        for ch in text:
            if user.GetForegroundWindow() != self.hwnd:
                raise Stop('The game lost keyboard focus while typing, so I stopped.')
            self._send_key(scan=ord(ch), flags=KEYEVENTF_UNICODE); time.sleep(.02)
            self._send_key(scan=ord(ch), flags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP); time.sleep(gap)

    def press(self, name, times=1):
        self.check()
        if str(name).lower() in ('enter', 'return', 'space', 'delete'):
            raise Stop(f'Refused to press {name}: it could confirm something in the game.')
        if not BACKGROUND:
            self.front()
        vk = VK[name]
        for _ in range(max(1, min(int(times), 60))):
            self._key(vk=vk); time.sleep(.03); self._key(vk=vk, flags=KEYEVENTF_KEYUP); time.sleep(.03)

    # ---- gear guard: never lock, unlock, sell, extract, store, reset or modify a piece ----
    def _rgb_frame(self, frame):
        kx, ky = self.size[0] / guard.FRAME_W, self.size[1] / guard.FRAME_H
        def rgb_of(box, step=1):
            b = (round(box[0] * kx), round(box[1] * ky), round(box[2] * kx), round(box[3] * ky))
            return frame.rgb(b, max(1, round(step * kx)))[2]
        return rgb_of

    def lock_watch(self):
        """Stop if a piece that was locked before the last click now shows as unlocked. Off while scanning: reads go
        through many locked and unlocked pieces, artifacts and EEs in a row, and the button guard still holds."""
        if not getattr(self, 'watch_locks', True):
            self.locks_before = None
            return
        now = guard.lock_states(self._rgb_frame(Frame(self.hwnd)))
        flipped = guard.unlocked_since(getattr(self, 'locks_before', None), now)
        self.locks_before = now
        if flipped:
            raise Stop(f'Safety guard: a piece of gear in the {flipped[0]} now shows as unlocked, so I stopped and will not click '
                       'anything else. Check that piece in the game and lock it again.')

    def guard(self, x, y, watch=True):
        """Refuse a click on any button that could change a piece (raises Stop before anything is sent)."""
        if watch:
            self.lock_watch()
        fx, fy = x * guard.FRAME_W / self.size[0], y * guard.FRAME_H / self.size[1]
        found = guard.hits(fx, fy)
        if not found:
            return
        screen = guard.screen_of(self.title_text())
        if screen == 'unknown':                                   # title not read: look once more before
            time.sleep(.3)                                        # treating every screen's buttons as forbidden
            screen = guard.screen_of(self.title_text())
        if screen == 'hero' and any(sc == 'heropage' for sc, _, _ in found):
            if (any(w in letters(self.text(SEARCH_BTN_BOX)) for w in ('search', 'cancel'))
                    or 'unequipall' in letters(self.text(HERO_PAGE_LABEL))):
                why = guard.refused('heropage', fx, fy)
                if why:
                    raise Stop(f'Safety guard: refused a click on {why} (hero page). Nothing was pressed. '
                               'The bridge never locks, unlocks, sells, extracts, stores, resets or modifies gear.')
        words = None
        if any(kind == 'word' for sc, _, kind in found if sc == screen or screen == 'unknown'):
            r = 40 * self.size[0] / guard.FRAME_W
            words = [t[0] for t in self.read((round((x - 2 * r) / self.sx), round((y - r / 2) / self.sy),
                                              round((x + 2 * r) / self.sx), round((y + r / 2) / self.sy)))]
        filter_open = False
        if words is not None and guard.refused(screen, fx, fy, words):
            filter_open = 'displayformat' in letters(self.text(EQUIP_FILTER_SIGN))   # the filter covers the button
        why = guard.refused(screen, fx, fy, words, filter_open)
        if why:
            seen = f' Under the click: "{" ".join(words)[:40]}".' if words else ''
            raise Stop(f'Safety guard: refused a click on the {why} ({screen} screen). Nothing was pressed.{seen} '
                       'The bridge never locks, unlocks, sells, extracts, stores, resets or modifies gear.')

    def confirm_ok(self, flow, allow=()):
        """Read a confirmation dialog before pressing Confirm / OK / Yes; refuse one that changes a piece."""
        text = self.text(CONFIRM_AREA)
        bad = guard.dialog_refused(text, allow)
        if bad:
            raise Stop(f'Safety guard: {flow}: the game asked to confirm something that mentions "{bad}", so I '
                       f'did not confirm. The dialog reads "{text[:120]}". Close it in the game.')
        return text

    def click(self, point, wait=0.0):
        self.click_client(*self.p(point))
        time.sleep(wait)

    def drag_client(self, x1, y1, x2, y2, ms=1200, hold=.06):
        """hold: seconds to keep the button down at the end, so lists stop instead of coasting."""
        self.check()
        self.guard(x1, y1)
        self.guard(x2, y2, watch=False)
        gap = .2 - (time.time() - Frame.last)                     # keep clear of the guard's capture, as clicks do
        if gap > 0:
            time.sleep(gap)
        if BACKGROUND:
            ms = max(200, min(500, ms))          # the Refresher's tested range for posted drags
            steps = max(6, ms // 16)
            self.post_mouse(WM_MOUSEMOVE, x1, y1); time.sleep(.03)
            if self.pointer_on_game():
                raise Stop('Your mouse moved onto the game window just before a drag, so I stopped. Nothing was '
                           'clicked. Keep the mouse off the game and start again.')
            self.post_mouse(WM_LBUTTONDOWN, x1, y1, MK_LBUTTON); time.sleep(.04)
            for i in range(1, steps + 1):
                self.post_mouse(WM_MOUSEMOVE, x1 + (x2 - x1) * i // steps, y1 + (y2 - y1) * i // steps, MK_LBUTTON)
                time.sleep(ms / steps / 1000)
            for _ in range(max(1, int(hold / .05))):   # keep reporting the same spot while held
                self.post_mouse(WM_MOUSEMOVE, x2, y2, MK_LBUTTON); time.sleep(.05)
            self.post_mouse(WM_LBUTTONUP, x2, y2)
            return
        self.front()
        start, end = self._screen(x1, y1), self._screen(x2, y2)
        self._move(*start)
        self._button(MOUSEEVENTF_LEFTDOWN)
        try:
            steps = max(8, ms // 16)
            for i in range(1, steps + 1):
                self._move(start[0] + (end[0] - start[0]) * i // steps, start[1] + (end[1] - start[1]) * i // steps)
                time.sleep(ms / steps / 1000)
            time.sleep(max(.1, hold))
        finally:
            self._button(MOUSEEVENTF_LEFTUP)

    def read(self, box, zoom=None, threshold=150):
        """OCR a region: black-on-white first (enlarged when it stays under Windows OCR's
        ~2600 px limit), then the plain colour image if that finds nothing."""
        if self.ocr is None:
            self.ocr = Ocr()
        b = self.box(box)
        if zoom is None:
            zoom = 2 if max(b[2] - b[0], b[3] - b[1]) * 2 <= 2500 else 1
        frame = Frame(self.hwnd)
        words = self.ocr.words(frame, b, zoom, threshold) if threshold else []
        if not words:
            words = self.ocr.words(frame, b, 1, 0)
        return words

    def text(self, box):
        return ' '.join(word[0] for word in self.read(box))

    def title_words(self):
        """The words of the screen title. The OCR sometimes returns nothing for a short title in the wide box
        yet reads it in a narrower one, so an empty result is tried again with other boxes."""
        for box in (TITLE,) + TITLE_RETRY:
            words = self.read(box)
            if words:
                return words
        return []

    def title_text(self):
        return ' '.join(word[0] for word in self.title_words())

    def find_word(self, box, word):
        """Centre of the OCR word that is exactly `word` (so 'Unequip' never matches 'Equip')."""
        for text, x0, y0, x1, y1 in self.read(box):
            if text.strip() == word:
                return (x0 + x1) // 2, (y0 + y1) // 2
        return None

    def sample(self, box):
        """Green-channel sample of a client-pixel box, thinned to about 20k points."""
        x0, y0, x1, y1 = box
        step = max(1, int(((x1 - x0) * (y1 - y0) / 20000) ** .5))
        return Frame(self.hwnd).rgb(box, step)[2][1::3]

    @staticmethod
    def changed(a, b):
        if len(a) != len(b):
            return True
        moved = sum(1 for x, y in zip(a, b) if abs(x - y) > 24)
        return moved > max(3, len(a) // 500)

    @staticmethod
    def moved_much(a, b):
        if len(a) != len(b):
            return True
        moved = sum(1 for x, y in zip(a, b) if abs(x - y) > 24)
        return moved > max(8, len(a) // 120)

    def tap(self, point, watch, timeout=6.0, need_change=True):
        """Click (reference-frame point), then wait until the watched box (reference frame) has
        changed and then stayed still for 0.4 s over 3 looks, like the E7 Refresher does. Returns
        whether it changed. The game handles background clicks late, so never act on a fixed wait."""
        box = self.box(watch)
        before = self.sample(box)
        time.sleep(.25)                    # captures right around a click make the game lose it
        self.click(point)
        time.sleep(1.0)
        return self.settle(box, before, timeout, need_change)

    def tap_client(self, x, y, watch, timeout=6.0, need_change=True):
        box = self.box(watch)
        before = self.sample(box)
        time.sleep(.25)
        self.click_client(x, y)
        time.sleep(1.0)
        return self.settle(box, before, timeout, need_change)

    def settle(self, box, before, timeout, need_change):
        end = time.time() + timeout
        changed = not need_change
        last, still, still_since = None, 0, None
        while time.time() < end:
            time.sleep(.4)                 # each capture makes the game redraw: look sparingly
            now = self.sample(box)
            if not changed and self.changed(before, now):
                changed = True
            if last is not None and not self.changed(last, now):
                still += 1
                still_since = still_since or time.time()
            else:
                still, still_since = 0, None
            last = now
            if changed and still >= 2 and time.time() - still_since >= .5:
                return True
        return changed

    def brightness(self, point, r=12):
        x, y = self.p(point)
        width, height, data = Frame(self.hwnd).rgb((x - r, y - r, x + r, y + r))
        return sum(data[1::3]) / max(1, len(data) // 3)       # mean green channel

    def shot(self):
        return Frame(self.hwnd).save_shot()



# ---- Digit reader: reads the right-aligned values of a gear panel by matching glyphs against examples
# (digit_templates.json, cut from real panels). Far more reliable than Windows OCR for these numbers.
DIGITS_FILE = os.path.join(HERE, 'digit_templates.json')
try:
    with open(DIGITS_FILE, encoding='utf-8') as _f:
        DIGIT_TEMPLATES = json.load(_f)
except (OSError, ValueError):
    DIGIT_TEMPLATES = None


def _bands(rows, min_h):
    out, start = [], None
    for i, v in enumerate(list(rows) + [0]):
        if v and start is None:
            start = i
        elif not v and start is not None:
            if i - start >= min_h:
                out.append((start, i))
            start = None
    return out


def _value_glyphs(im, right_frac=0.38, red=False):
    """red: also count red text (the hero page shows a capped stat, such as 100% crit chance, in red)."""
    w, h = im.size
    px = im.load()
    if red:
        m = [[(px[x, y][0] * 3 + px[x, y][1] * 6 + px[x, y][2]) >= 1400 or (px[x, y][0] > 130 and px[x, y][0] - max(px[x, y][1], px[x, y][2]) > 45)
              for x in range(w)] for y in range(h)]
    else:
        m = [[(px[x, y][0] * 3 + px[x, y][1] * 6 + px[x, y][2]) >= 1400 for x in range(w)] for y in range(h)]
    x0 = int(w * (1 - right_frac))
    lines = _bands([1 if any(m[y][x0:]) else 0 for y in range(h)], max(6, h // 60))
    out = []
    for top, bot in lines:
        lh = bot - top
        runs = [(a + x0, b + x0) for a, b in _bands([1 if any(m[y][x] for y in range(top, bot)) else 0 for x in range(x0, w)], 1)]
        if not runs:
            continue
        word = [runs[-1]]
        for a, b in reversed(runs[:-1]):
            if word[0][0] - b > lh * 0.55:
                break
            word.insert(0, (a, b))
        glyphs = []
        for a, b in word:
            ys = [y for y in range(top, bot) if any(m[y][x] for x in range(a, b))]
            gt, gb = ys[0], ys[-1] + 1
            if gb - gt < lh * 0.45 or (b - a) < 2:
                continue
            glyphs.append(im.crop((a, gt, b, gb)).convert('L'))
        if glyphs:
            out.append(glyphs)
    return out


def _glyph_label(g):
    a = g.width / g.height
    d = list(g.resize((10, 14), Image.BILINEAR).getdata())
    lo, span = min(d), max(1, max(d) - min(d))
    v = [(x - lo) / span for x in d]
    best, label = None, '?'
    for lab, tv, ta in DIGIT_TEMPLATES:
        dist = sum((x - y) ** 2 for x, y in zip(v, tv)) + 4 * (a - ta) ** 2
        if best is None or dist < best:
            best, label = dist, lab
    return label


def panel_names(game, box):
    """Stat names down the left of a gear panel, one per line, e.g. ['Health', 'Speed', ..., 'Equipment Score']."""
    try:
        best = []
        for threshold in (110, 150, 85):       # the grey labels sit close to the usual cut-off, so try a lower one first
            words = game.read(box, None, threshold)
            if len(words) > len(best):
                best = words
            if len({round((w[2] + w[4]) / 2 / max(8, (w[4] - w[2]) * .7)) for w in words}) >= 6:
                break                          # all six lines found
        words = sorted(best, key=lambda w: (w[2] + w[4]) / 2)
    except Exception:
        return None
    lines, last = [], None
    for text, x0, y0, x1, y1 in words:
        mid = (y0 + y1) / 2
        if last is None or mid - last > max(6, (y1 - y0) * .6):
            lines.append([])
        lines[-1].append((x0, text))
        last = mid
    return [_stat_name(' '.join(t for _, t in sorted(line))) for line in lines]


STAT_NAMES = ['Critical Hit Chance', 'Critical Hit Damage', 'Effect Resistance', 'Effectiveness', 'Equipment Score', 'Attack', 'Health', 'Defense', 'Speed']


def _stat_name(text):
    """A stat line as the game spells it: drops a gem mark read as a stray letter ('HealthO') and mends a
    misread 'Equipment Score'."""
    plain = letters(text)
    if plain.endswith('score'):
        return 'Equipment Score'
    for name in STAT_NAMES:
        if plain.startswith(letters(name)):
            return name
    return text


def panel_values(game, box):
    """Values shown down the right side of a gear panel, e.g. ['2835', '9%', '31%', '4', '24%', '98']."""
    if Image is None or not DIGIT_TEMPLATES:
        return tokens(game.read(box))          # fallback: Windows OCR
    b = game.box(box)
    width, height, data = Frame(game.hwnd).rgb(b)
    im = Image.frombytes('RGB', (width, height), data)
    if abs(game.sx - 1) > .02:                   # templates were cut at about 2900 px wide
        im = im.resize((round(width / game.sx), round(height / game.sy)), Image.BILINEAR)
    return [''.join(_glyph_label(g) for g in glyphs) for glyphs in _value_glyphs(im)]


# ---- Auto gearer (v3) ----
# Extra layout, measured on the hero page / Equip screen (reference frame as above).
SEARCH_BTN = (2159, 209)            # "Search" (reads "Cancel" while a search is active)
SEARCH_BTN_BOX = (2000, 160, 2300, 260)
EQUIP_FILTER_SIGN = (880, 340, 1450, 425)      # "Display Format", the heading of the Equip screen's filter window
HERO_PAGE_LABEL = (1640, 1490, 1900, 1585)    # "Unequip All" under its button: only the hero page has it
# Hero screen search (reference frame): the Search/Cancel button, the popup's text box and its result rows.
SEARCH_BTN = (2151, 208)
SEARCH_INPUT = (1695, 339)
SEARCH_CLEAR = (2071, 339)                # the x at the end of the text box
SEARCH_GO = (2301, 339)                   # the popup's green Search button
SEARCH_TEXT = (1417, 290, 2040, 390)      # the text box itself
SEARCH_POP_TOP = (1417, 266, 2470, 557)
SEARCH_RESULTS = (1417, 557, 2470, 1114)
SEARCH_AREA = (1000, 220, 2600, 1250)       # wherever the search popup opens
# Hero list filter (opened with FILTER on the hero screen)
HERO_FILTER_BOX = (80, 130, 1800, 700)
HERO_FILTER_TEXT = (380, 140, 1000, 320)     # where 'Element'/'Class' appear: still before and after
HIDE_EQUIPPED = (959, 1405)
GEAR_FILTER_BOX = (866, 149, 2488, 1453)
GEAR_FILTER_TEXT = (900, 1330, 1700, 1460)   # 'Hide Equipped Equipment' row
around = lambda p, r=70: (p[0] - r, p[1] - r, p[0] + r, p[1] + r)   # small box to watch around a toggle
SCREEN = (0, 0, 2882, 1621)
LOBBY_BAR = (1100, 1360, 2350, 1621)         # Golden Destiny ... Journal
LOBBY_EMPTY = (1443, 697)                 # 'Hide Equipped Equipment' checkbox in the Equip filter
HERO_ELEMENT = {'all': (1059, 450), 'fire': (1214, 450), 'ice': (1365, 450), 'earth': (1517, 450),
                'light': (1668, 450), 'dark': (1819, 450)}
HERO_CLASS = {'all': (1059, 661), 'warrior': (1214, 661), 'knight': (1365, 661), 'assassin': (1517, 661),
              'ranger': (1668, 661), 'mage': (1819, 661), 'manauser': (1970, 661)}
HERO_FILTER_CLOSE = (2229, 1353)            # outside the dialog
ROSTER_Y, ROSTER_STEP = (320, 1390), 70     # hero list rows, clicked top to bottom
ROSTER_X_Y = lambda y: (2637, y)
FILTER_RESET = (1735, 623)
POPUP_DETAIL = (1049, 517, 1841, 896)   # stats of the piece in the slot popup
POPUP_NAMES = (1049, 517, 1470, 896)    # the stat names down the left of that panel
POPUP_CLOSE = (1443, 1562)              # "Tap to close"
CONFIRM_AREA = (560, 300, 2330, 1450)
HERO_STATS = (229, 925, 896, 1393)
ROW_YS = (442, 679, 916, 1151, 1388)    # first five rows of the gear list, unscrolled
STOP_FLAG = os.path.join(HERE, 'stop.flag')
PROGRESS = os.path.join(HERE, 'progress.json')


def set_key(name):
    key = (name or '').strip().lower().split(' ')[0]
    key = SET_ALIASES.get(key, key)
    return key if key in SETS else None


def fingerprint(slot):
    """Numbers the detail panel must show: the main stat value and every substat that has not been
    changed with a gem (gemmed values may have been re-rolled since the scan)."""
    want = [norm(slot['main'])] + [norm(sub['value']) for sub in slot['subs'] if not sub.get('modified')]
    return [item for item in want if item and item != '%']


def letters(text):
    return re.sub(r'[^a-z]', '', text.lower())


def list_rows(game):
    """Rows fully visible in the gear list: [(tokens, click_x, click_y)]."""
    words = [word for word in game.read(LIST) if any(ch.isdigit() for ch in word[0])]
    if not words:
        return []
    tallest = max(word[4] - word[2] for word in words)
    tops = []
    for top in sorted(word[2] for word in words if word[4] - word[2] >= .82 * tallest):
        if not tops or top - tops[-1] > 40 * game.sy:
            tops.append(top)
    list_box = game.box(LIST)
    rows = []
    for i, top in enumerate(tops):
        bottom = tops[i + 1] if i + 1 < len(tops) else list_box[3]
        if top + 150 * game.sy > list_box[3] or top < list_box[1] + 4:
            continue  # cut off at the edge
        inside = [word for word in words if top - 8 * game.sy <= (word[2] + word[4]) / 2 < bottom - 8 * game.sy]
        rows.append((tokens(inside), round(LIST_ROW_X * game.sx), round(top + 60 * game.sy)))
    return rows


def is_equip_title(text):
    return any(re.sub(r'[^a-z]', '', word.lower()) == 'equip' for word in text.split())


def on_equip_screen(game, tries=3):
    """True when the Equip screen is showing. Retries while the screen is still loading."""
    title = ''
    for attempt in range(tries):
        title = game.title_text()
        if is_equip_title(title):
            return True, title
        time.sleep(1.0)
    return False, title



# ---- Recorded gear sequence (v4) ----
# Every position and wait below was recorded by hand, clicking one step at a time
# on a 2896 x 1629 client, and is replayed exactly: plain clicks, fixed waits, and a single screen
# check only where a decision is needed. (Watching the screen continuously around clicks made the
# game drop them, so the gearer never does that.)
CW, CH = 2896, 1629
R = {   # client pixels at 2896 x 1629
    'back': (84, 76), 'filter': (2338, 242),
    'popup_close': (1450, 1570), 'change': (1406, 1316),
    'gf_reset': (1744, 628), 'hide_equipped': (964, 1412), 'set_row': (1367, 742), 'set_close': (1085, 388),
    'sub_row': (1367, 1270), 'sub_close': (1045, 388), 'plus': (1764, 1152), 'filter_close': (402, 1105),
    'equip': (1528, 1516), 'hero_filter_close': (2240, 1360), 'lobby_empty': (1450, 700), 'lobby_hero': (1826, 1440),
}
R_SLOT = {'Weapon': (1014, 724), 'Helmet': (1016, 961), 'Armor': (1016, 1200),
          'Necklace': (2010, 724), 'Ring': (2010, 961), 'Boots': (2010, 1200)}
R_SET = {'attack': (1732, 492), 'defense': (2432, 492), 'health': (1732, 612), 'speed': (2432, 612),
         'critical': (1760, 732), 'destruction': (2480, 732), 'hit': (1732, 852), 'resist': (2448, 852),
         'lifesteal': (1760, 972), 'counter': (2440, 972), 'unity': (1732, 1092), 'immunity': (2456, 1092),
         'rage': (1732, 1212), 'penetration': (2480, 1212), 'revenge': (1760, 1332), 'injury': (2416, 1332),
         'protection': (1780, 1448), 'torrent': (2440, 1448)}
R_SUB = {'Health%': (2400, 868), 'Attack': (1732, 980), 'Speed': (2400, 980), 'Defense': (1760, 1092),
         'Crit Chance': (2532, 1092), 'Health': (1732, 1208), 'Crit Dmg': (2560, 1208), 'Attack%': (1760, 1320),
         'Effectiveness': (2500, 1320), 'Defense%': (1760, 1432), 'Resistance': (2520, 1432)}
R_ELEMENT = {'all': (1064, 452), 'fire': (1220, 452), 'ice': (1372, 452), 'earth': (1524, 452),
             'light': (1676, 452), 'dark': (1828, 452), 'aether': (1980, 452)}
R_ELEMENT['wind'] = R_ELEMENT['earth']     # the planner's data calls earth heroes 'wind'
R_ELEMENT['ether'] = R_ELEMENT['aether']
R_CLASS = {'all': (1064, 664), 'warrior': (1220, 664), 'knight': (1372, 664), 'assassin': (1524, 664),
           'ranger': (1676, 664), 'mage': (1828, 664), 'manauser': (1980, 664)}
R_ROWS = (444, 682, 920, 1156, 1392)
ROW_STEP = 238
R_ART = (2101, 363)                       # artifact on the hero page
R_EE = (1897, 466)                        # exclusive equipment, left of and below the artifact (from a screenshot)
EE_POPUP = (1018, 102, 1871, 1430)        # the EE popup (reference frame, measured at 2379 x 1338)
EE_HEAD = (1255, 170, 1700, 372)          # two name lines ("Archdemon's / Eye")          # "Exclusive Equipment" and the EE's name
EE_STAT_ROW = (1045, 510, 1850, 605)      # stat name and value
EE_LABEL = (1045, 510, 1500, 605)
EE_VALUE = (1500, 515, 1850, 600)         # wide enough for "13%" in the digit reader's right-hand part
EE_ICON = (1062, 162, 1250, 352)          # the EE's picture at the top left of the popup
EE_BUTTONS = (1060, 1250, 1835, 1375)     # Unequip / Change / Craft
EE_LABELS = [('critical hit chance', 'cri'), ('effect resistance', 'res'), ('effectiveness', 'acc'), ('attack', 'att_rate'),
             ('health', 'max_hp_rate'), ('defense', 'def_rate'), ('speed', 'speed')]
# Artifact popup and hero page stat column (reference frame, measured at 1549 x 871)
ART_NAME = (1540, 253, 1861, 357)
ART_STATS = (1540, 513, 1861, 737)
ART_BUTTONS = (1040, 1230, 1860, 1390)
ART_GRADE_WORDS = {'epic', 'heroic', 'rare', 'normal', 'artifact', 'good'}
STAT_COL = (560, 927, 732, 1384)       # values only: labels end before 550, bonuses start after 735      # gear list rows, x = 2512
R_ROSTER = range(330, 1400, 70)           # hero list rows, x = 2650
# Regions in the bridge's reference frame (used for reading only)
PANEL_MID = (1050, 610, 1990, 1040)       # 'Selecting' panel on the Equip screen


# Artifact Equip screen (reference frame, measured at 2350 x 1322). The artifact list is filtered to spare
# artifacts of the planned grade and sorted by name, then read row by row.
ART_FILTER_BTN = (2328, 243)              # the sort / filter button above the list
ART_FILTER_BOX = (858, 331, 2490, 1006)   # the filter that opens
ART_HIDE = (944, 630)                     # "Hide Equipped" tick box: about 20 unticked, 83 ticked
ART_GRADE = {0: (979, 486), 5: (1138, 486), 4: (1288, 486), 3: (1440, 486), 2: (1592, 486), 1: (1739, 486)}
ART_GRADE_ON = {0: (932, 456), 5: (1082, 456), 4: (1234, 456), 3: (1386, 456), 2: (1538, 456), 1: (1690, 456)}
ART_SORT_NAME = (1962, 800)               # "Name" in the sort list
ART_SORT_NAME_ON = (2158, 800)            # light when Name is the chosen order
ART_TITLE = (1091, 294, 2024, 388)        # the selected artifact's name
ART_CARD_STATS = (221, 1467, 1006, 1550)  # its Attack and Health under the picture
ART_LIST = (2330, 478, 2858, 1500)        # level and name of each row
ART_ROW_X = 2600
ART_EQUIP_BTN = (1116, 1423, 1975, 1558)
ART_ROW_PITCH = 304


def name_match(a, b):
    """How alike two names are, letters only (0 to 1). OCR drops or swaps a letter now and then."""
    import difflib
    a, b = letters(a), letters(b)
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def ref(point):
    """Recorded client point -> the bridge's reference frame (scaled to the real window by Game.p)."""
    return round(point[0] * REF_W / CW), round(point[1] * REF_H / CH)


# ---- Finding the way: which screen the game is on, and how to reach another one from anywhere ----
# Everything here goes by the game's own buttons and titles, never by the picture behind them, so the lobby
# background (which changes, and which is all the lobby shows when it has been left alone) does not matter.
LOBBY_RIGHT = (2300, 330, 2882, 1260)        # Episode ... Shop, down the right of the lobby
LOBBY_WORDS = {'episode', 'side', 'story', 'battle', 'arena', 'summon', 'shop', 'destiny', 'forge', 'orbis', 'guide',
               'hero', 'grace', 'growth', 'journal', 'sanctuary', 'event'}
MENU_PANEL = (1960, 200, 2882, 1300)         # the panel the top-right grid button opens
MENU_WORDS = {'friends', 'guild', 'reputation', 'recruit', 'workshop', 'waiting', 'imprint', 'pet'}
TOP_MENU = (2794, 74)                        # the grid button, top right (an X while the panel is open)
TOP_INVENTORY = (2399, 74)                   # the backpack, top right: opens the Inventory
BACK_ARROW = (84, 76)                        # "<" at the top left of every screen that has a title
USER_STOP_WORDS = ('safety guard', 'f8', 'stopped', 'mouse', 'minimized', 'resized', 'closed', 'focus', '16:9', 'window is only')


def user_stop(error):
    """True when a run ended because of something you did (F8, Stop, the mouse on the game, the window), which
    must never be retried."""
    text = str(error).lower()
    return any(word in text for word in USER_STOP_WORDS)


class Nav:
    def __init__(self, game, say=None):
        self.game, self.say = game, say or (lambda step: print('  ' + step, flush=True))
        self.title = ''

    def seen(self, box, wanted):
        """Which of `wanted` the game shows in `box`. Read twice (black-on-white, then the plain picture):
        text over a bright or busy background is usually caught by one of the two."""
        g = self.game
        found = {letters(word[0]) for word in g.read(box)} & wanted
        if len(found) < 3:
            b = g.box(box)
            zoom = 2 if max(b[2] - b[0], b[3] - b[1]) * 2 <= 2500 else 1
            found |= {letters(word[0]) for word in g.ocr.words(Frame(g.hwnd), b, zoom, 0)} & wanted
        return found

    def screen(self):
        """'menu', 'inventory', 'equip', 'heroes', 'lobby', 'titled' (some other screen with a "<" title) or 'unknown'."""
        g = self.game
        g.check()
        if len(self.seen(MENU_PANEL, MENU_WORDS)) >= 2:
            return 'menu'
        words = [word[0] for word in g.title_words()]
        self.title = ' '.join(words)
        title = letters(self.title)
        if 'inventory' in title:
            return 'inventory'
        if 'storage' in title:
            return 'storage'                     # the Equipment Storage, a part of the Inventory that the game reopens on
        if 'equip' in title and len(title) <= 7:
            return 'equip'
        search = letters(g.text(SEARCH_BTN_BOX))
        if 'search' in search or 'cancel' in search:
            return 'heroes'
        if len(self.seen(LOBBY_RIGHT, LOBBY_WORDS) | self.seen(LOBBY_BAR, LOBBY_WORDS)) >= 3:
            return 'lobby'
        if words and words[0].strip().startswith('<') and len(title) >= 3:
            return 'titled'
        return 'unknown'

    def settle(self):
        """The screen, waking the lobby first if nothing is recognised: left alone, the lobby hides every button
        and shows only its background. The wake-up click lands where the lobby has no button."""
        where = self.screen()
        if where == 'unknown':
            time.sleep(1.5)                        # a screen may still be loading
            where = self.screen()
        if where == 'unknown':
            self.game.click(LOBBY_EMPTY, 1.8)
            where = self.screen()
        return where

    def menu_hero(self):
        """With the top-right menu open: click "Hero" in it. False if it isn't there."""
        g = self.game
        spot = None
        for word in ('Hero', 'Heroes'):
            spot = spot or g.find_word(MENU_PANEL, word)
        if not spot:
            return False
        self.say('Opening the hero screen from the menu')
        g.click_client(*spot); time.sleep(4.0)
        return True

    def to(self, target):
        """Go to 'lobby', 'heroes' (the character screen) or 'inventory' from wherever the game is."""
        g, names = self.game, {'lobby': 'the lobby', 'heroes': 'the character screen', 'inventory': 'the Inventory'}
        for step in range(9):
            where = self.settle()
            if where == target:
                return
            if step == 0:
                self.say(f'Going to {names[target]}')
            if where == 'menu' and target == 'heroes' and self.menu_hero():
                continue
            if where == 'menu':
                g.click(TOP_MENU, 1.5)                                   # close the panel
            elif target == 'heroes' and where in ('inventory', 'storage', 'equip', 'titled', 'unknown'):
                g.click(TOP_MENU, 1.8)                                   # the grid button, top right, then "Hero"
                if not self.menu_hero():
                    g.click(ref(BACK_ARROW), 3.0)
            elif where == 'lobby':
                if target == 'heroes':
                    spot = g.find_word(LOBBY_BAR, 'Hero')
                    if spot:
                        g.click_client(round(spot[0]), round(spot[1] - 45 * g.sy)); time.sleep(4.0)
                    else:
                        g.click(ref(R['lobby_hero']), 4.0)
                else:
                    g.click(TOP_INVENTORY, 4.0)
            elif where == 'heroes' and target == 'inventory':
                g.click(TOP_INVENTORY, 4.0)
            elif where == 'storage' and target == 'inventory':
                g.click(INV_SIDE['gear'], 2.5)                           # the gear list: back in the Inventory proper
            elif where == 'storage':
                g.click(ref(BACK_ARROW), 3.0)
            elif where in ('heroes', 'inventory', 'equip', 'titled'):
                g.click(ref(BACK_ARROW), 3.0)                            # one screen back; the lobby is the last stop
            else:
                break
        seen = f' (the screen reads "{self.title}")' if self.title.strip() else ''
        raise Stop(f'Could not get to {names[target]}{seen}. Close any message or menu in the game, or open the lobby, '
                   'and start again.')


class Gearer:
    def __init__(self, game, plan, ident, dry=False):
        self.game, self.plan, self.ident, self.dry = game, plan, ident, dry
        self.hero = plan.get('hero', '')
        self.slots = [{'slot': s['slot'], 'status': 'waiting'} for s in plan.get('slots', [])]
        self.art = plan.get('artifact') if isinstance(plan.get('artifact'), dict) and (plan['artifact'].get('name') or plan['artifact'].get('unequip')) else None
        if self.art:
            self.slots.append({'slot': 'Artifact', 'status': 'waiting'})
        self.filtered_roster = False
        self.careful = False        # True: the old fixed waits (used to re-check a slot that wasn't found)

    def say(self, step, slot=None, **info):
        if slot is not None:
            self.slots[slot].update(info)
        print('  ' + step, flush=True)
        _write_atomic(PROGRESS, json.dumps({'id': self.ident, 'hero': self.hero, 'done': False, 'dry': self.dry,
                                            'step': step, 'slots': self.slots}).encode())

    def click(self, name_or_point, wait, watch=None):
        """Click, then wait until the game has answered: the area around the click (or `watch`, a
        reference-frame box) has changed and stopped moving. The game answers in about 0.3 s; `wait`
        is only the upper limit. Equip keeps its full wait (it goes to the server). Every screen this
        leads to is still checked, and every piece is read and matched before it is equipped."""
        point = R[name_or_point] if isinstance(name_or_point, str) else name_or_point
        g = self.game
        if name_or_point == 'equip' or self.careful:
            g.click(ref(point))
            time.sleep(wait)
            return
        if watch:
            box = g.box(watch)
        else:
            x, y = g.p(ref(point))
            box = (max(0, x - 190), max(0, y - 150), min(g.size[0], x + 190), min(g.size[1], y + 150))
        before = g.sample(box)
        g.click(ref(point))
        start = time.time()
        time.sleep(.2)
        last, changed, looks, moving = None, False, 0, 0
        label = name_or_point if isinstance(name_or_point, str) else 'row' if watch else f'{point[0]},{point[1]}'
        while time.time() - start < wait:
            now = g.sample(box); looks += 1
            if not changed:
                changed = g.changed(before, now)
            elif last is not None:
                if not g.moved_much(last, now):           # only a fade's last few pixels still moving
                    CLICKS.append((label, round(time.time() - start, 2), 'settled', looks, moving))
                    return
                moving += 1
            last = now
            time.sleep(.05)
        CLICKS.append((label, round(time.time() - start, 2), 'changed, kept moving' if changed else 'no change seen', looks, moving))

    def quick(self, name_or_point, wait):
        """A click that doesn't change the layout (ticking a box, +1 on a counter): only the gap between clicks.
        A dropped one shows up as a piece not found, which is then checked again slowly."""
        point = R[name_or_point] if isinstance(name_or_point, str) else name_or_point
        self.game.click(ref(point))
        time.sleep(wait if self.careful else .2)

    def wait_for(self, check, timeout=2.5):
        """Look again until `check()` is true (the game may still be drawing). Returns the last result."""
        end = time.time() + timeout
        while True:
            ok = check()
            if ok or time.time() > end:
                return ok
            time.sleep(.15)

    def look(self):
        time.sleep(.05)   # captures keep clear of clicks by themselves (Game.click_client)

    # -- screen checks (one capture each) --
    def title(self):
        return letters(self.game.title_text())

    def on_hero_page(self):
        title, want = self.title(), letters(self.hero)
        return bool(title) and want in title and len(title) - len(want) <= 2, title

    def on_equip_screen(self):
        title = self.title()                  # the title reads "< Equip"
        return 'equip' in title and len(title) <= 7

    def on_hero_screen(self):
        text = letters(self.game.text(SEARCH_BTN_BOX))
        return 'search' in text or 'cancel' in text

    # -- getting to the hero --
    def open_hero(self):
        try:
            return self._open_hero()
        except Stop as error:
            if user_stop(error) or getattr(self, 'via_menu', False):
                raise
            # The game may be on a hero page that isn't the character screen (one opened from elsewhere): start
            # again from the top-right menu's "Hero", as a person would.
            self.via_menu = True
            self.say(f'{str(error)[:60]} Trying again from the menu')
            g, nav = self.game, Nav(self.game, self.say)
            if nav.screen() != 'menu':
                g.click(TOP_MENU, 1.8)
            if not nav.menu_hero():
                raise
            return self._open_hero()

    def _open_hero(self):
        ok, title = self.on_hero_page()
        if ok:
            return
        if not self.on_hero_screen():
            Nav(self.game, self.say).to('heroes')        # from the lobby (even with its buttons hidden) or any other screen
            ok, title = self.on_hero_page()
            if ok:
                return
        self.say(f'Finding {self.hero}')
        if self.search_hero():
            return
        element, role = (self.plan.get('element') or '').lower(), (self.plan.get('role') or '').lower()
        if element in R_ELEMENT or role in R_CLASS:
            self.click('filter', 2.5)
            words = ' '.join(t.lower() for t, *_ in self.game.read(HERO_FILTER_BOX))
            if 'element' not in words and 'class' not in words:
                raise Stop('The character list filter did not open.')
            self.look()
            # The filter keeps earlier picks and lets several be on at once; 'All' clears each row first.
            self.click(R_ELEMENT['all'], 1.2)
            self.click(R_CLASS['all'], 1.2)
            if element in R_ELEMENT:
                self.click(R_ELEMENT[element], 1.5)
            if role in R_CLASS:
                self.click(R_CLASS[role], 1.5)
            self.click('hero_filter_close', 2.0)
            self.filtered_roster = True
            ok, title = self.on_hero_page()          # the game often jumps straight to the only match
            if ok:
                return
        for y in R_ROSTER:
            self.click((2650, y), 2.0)
            ok, title = self.on_hero_page()
            if ok:
                return
        self.reset_roster()
        raise Stop(f'Could not find {self.hero} in the character list.')

    def search_hero(self):
        """Find the hero with the hero screen's Search box: type the name (posted to the game window, so
        nothing takes focus), then open the matching suggestion. If the suggestion can't be read, press
        the popup's Search button so the list shows only matches, and open the one whose page title is
        right. Returns False when it can't, so the list method can try."""
        g = self.game
        dbg = []
        def note(*x):
            dbg.append(' '.join(str(v) for v in x))
            try:
                _write_atomic(os.path.join(HERE, 'search_debug.json'), json.dumps({'hero': self.hero, 'log': dbg}).encode())
            except OSError:
                pass
        def popup():
            t = letters(g.text(SEARCH_POP_TOP)); note('popup text:', t)
            return any(w in t for w in ('search', 'enter', 'recent'))
        try:
            # The game drops a background click that lands right after a screen capture: pause first.
            if not popup():
                if 'cancel' in letters(g.text(SEARCH_BTN_BOX)):  # an earlier search still filters the list
                    time.sleep(.4); g.click(SEARCH_BTN, 1.5)
                for attempt in range(2):
                    time.sleep(.4); g.click(SEARCH_BTN, 2.0)
                    if popup():
                        break
                else:
                    return False
            want = letters(self.hero)
            time.sleep(.4); g.click(SEARCH_CLEAR, .8)           # start from an empty box
            g.click(SEARCH_INPUT, 1.2)
            g.post_text(self.hero)
            time.sleep(1.5)
            self.searched = True
            # 1. the suggestion under the box. The element icon before the name can read as a stray letter.
            lines = []                                              # words -> lines, top to bottom
            for text, x0, y0, x1, y1 in sorted(g.read(SEARCH_RESULTS), key=lambda w: (w[2] + w[4]) / 2):
                yc, h = (y0 + y1) / 2, max(8, y1 - y0)
                if lines and abs(lines[-1][0] - yc) < h * .6:
                    lines[-1][1].append((x0, text, int((x0 + x1) / 2), int(yc)))
                else:
                    lines.append([yc, [(x0, text, int((x0 + x1) / 2), int(yc))]])
            note('result lines:', [' '.join(w[1] for w in sorted(ws)) for _, ws in lines])
            ranked = []
            for yc, words in lines:
                words.sort()
                text = letters(' '.join(w[1] for w in words))
                if text == want:
                    ranked.append((0, words))
                elif text.endswith(want) and len(text) - len(want) <= 2:
                    ranked.append((1, words))
            if ranked:
                words = sorted(ranked, key=lambda r: r[0])[0][1]
                time.sleep(.4)
                g.click_client(words[-1][2], words[0][3])
                time.sleep(3.0)
                ok, title = self.on_hero_page()
                note('clicked the suggestion, title reads:', title)
                return ok
            # 2. no readable suggestion: search, so the list shows only the matches, and check each one's page
            time.sleep(.4); g.click(SEARCH_GO, 3.0)
            ok, title = self.on_hero_page()
            note('pressed Search, title reads:', title)
            if ok:
                return True                                     # the game opens the only match by itself
            for y in list(R_ROSTER)[:8]:
                self.click((2650, y), 2.0)
                ok, title = self.on_hero_page()
                if ok:
                    note('found in the filtered list at', y)
                    return True
            note('not in the filtered list')
            return False
        except Stop:
            raise
        except Exception as error:
            note('error:', repr(error))
            return False

    def reset_roster(self):
        """Put the hero list back as it was: clear a name search, and the filter back to All / All."""
        if getattr(self, 'searched', False):
            try:
                if 'cancel' in letters(self.game.text(SEARCH_BTN_BOX)):
                    time.sleep(.4); self.game.click(SEARCH_BTN, 1.5)
            except Stop:
                pass
            self.searched = False
        if not self.filtered_roster:
            return
        try:
            self.click('filter', 2.5)
            words = ' '.join(t.lower() for t, *_ in self.game.read(HERO_FILTER_BOX))
            if 'element' in words or 'class' in words:
                self.look()
                self.click(R_ELEMENT['all'], 1.5)
                self.click(R_CLASS['all'], 1.5)
                self.click('hero_filter_close', 2.0)
        except Stop:
            pass

    # -- one slot --
    def back_to_hero(self):
        self.click('back', 3.0)
        seen = {}
        def check():
            seen['r'] = self.on_hero_page(); return seen['r'][0]
        self.wait_for(check, 3.0)
        ok, title = seen['r']
        if not ok:
            raise Stop(f'Expected {self.hero}\'s page after going back, but the screen reads "{title}".')

    def unequip_slot(self, i, name, state, want):
        """Take a piece off (stepping back to a time the slot was empty). Only the piece the plan names is
        removed: if the slot wears something else by now, it is left alone."""
        g = self.game
        popup_open = lambda: 'change' in g.text(POPUP_AREA).lower()
        if state == 'equip':                                 # the Equip screen opened: the slot is empty already
            self.back_to_hero()
            return self.say(f'{name}: already empty', i, status='already')
        time.sleep(.3)
        if not contains(panel_values(g, POPUP_DETAIL), want):
            self.click('popup_close', 2.0)
            self.wait_for(lambda: self.on_hero_page()[0] and not popup_open(), 2.0)
            return self.say(f'{name}: wears a different piece now, so it was left alone', i, status='kept')
        if self.dry:
            self.click('popup_close', 2.0)
            self.wait_for(lambda: self.on_hero_page()[0] and not popup_open(), 2.0)
            return self.say(f'{name}: found the piece to take off (test run)', i, status='found')
        spot = g.find_word(POPUP_AREA, 'Unequip')
        if spot is None:
            raise Stop(f'{name}: the Unequip button was not found.')
        self.say(f'{name}: taking the piece off', i, status='working')
        self.look()
        g.click_client(*spot)
        time.sleep(1.0)
        seen = {}
        def answered():                    # back on the hero page with the popup gone, or a prompt to confirm
            seen['spot'] = None
            if self.on_hero_page()[0] and not popup_open():
                return True
            seen['spot'] = next((p for p in (g.find_word(CONFIRM_AREA, w) for w in ('Confirm', 'OK', 'Yes')) if p), None)
            return seen['spot'] is not None
        if not self.wait_for(answered, 5.0):
            raise Stop(f'{name}: after Unequip the screen reads "{g.text(CONFIRM_AREA)[:120]}".')
        if seen.get('spot'):
            self.look()
            g.confirm_ok(name)
            g.click_client(*seen['spot'])
            time.sleep(1.0)
            if not self.wait_for(lambda: self.on_hero_page()[0] and not popup_open(), 5.0):
                raise Stop(f'{name}: after confirming, the screen reads "{g.text(CONFIRM_AREA)[:120]}".')
        return self.say(f'{name}: taken off', i, status='unequipped')

    def equip_slot(self, i, slot):
        g, name = self.game, slot['slot']
        want = fingerprint(slot)
        if name not in R_SLOT:
            return self.say(f'{name}: unknown slot', i, status='error')
        ok, title = self.on_hero_page()
        if not ok:
            raise Stop(f'Expected {self.hero}\'s page, but the screen reads "{title}".')
        self.say(f'{name}: checking what is equipped', i, status='working', wanted=want)
        self.click(R_SLOT[name], 2.0)
        state = {}
        def opened():                                        # the Equip screen (empty slot) or the piece's popup
            if self.on_equip_screen():
                state['s'] = 'equip'; return True
            if 'change' in g.text(POPUP_AREA).lower():
                state['s'] = 'popup'; return True
            return False
        if not self.wait_for(opened, 3.0):
            raise Stop(f'{name}: the slot popup did not open.')
        if slot.get('unequip'):
            return self.unequip_slot(i, name, state['s'], want)
        if state['s'] == 'popup':                            # a piece is equipped: its popup is open
            time.sleep(.3)
            if contains(panel_values(g, POPUP_DETAIL), want):
                self.click('popup_close', 2.0)
                self.wait_for(lambda: self.on_hero_page()[0], 2.0)
                return self.say(f'{name}: already wearing the planned piece', i, status='already')
            self.look()
            self.click('change', 3.0)
            if not self.wait_for(self.on_equip_screen, 3.0):
                raise Stop(f'{name}: the Equip screen did not open.')

        # Spare pieces are found fastest with "Hide Equipped" on: the list shrinks to a handful. The planner
        # says who wears each piece; if a "spare" piece is not there (worn since), look among worn gear too,
        # unless the plan is spare-gear-only.
        only_spare = bool(self.plan.get('unworn'))
        tries = [True] if only_spare else ([True, False] if not slot.get('owner') else [False])
        for n, hidden in enumerate(tries):
            if n:
                self.say(f'{name}: not in your spare gear, checking worn gear too', i)
            panel = self.find_in_list(i, slot, want, hidden)
            if not panel and not self.careful:            # a quick click may have been dropped: once more, slowly
                self.say(f'{name}: not found, checking again slowly', i)
                self.careful = True
                try:
                    panel = self.find_in_list(i, slot, want, hidden)
                finally:
                    self.careful = False
            if panel:
                return self.take(i, name, panel)
        self.back_to_hero()
        self.say(f'{name}: not found among the filtered pieces' + (' (spare gear only)' if only_spare else ''), i, status='not found')

    def find_in_list(self, i, slot, want, hidden):
        """On the Equip screen: filter the list and click through it. Returns the matching panel or None."""
        g, name = self.game, slot['slot']
        self.say(f'{name}: filtering the list', i)
        self.look()
        self.click('filter', 2.5)
        def filter_open():
            words = ' '.join(t.lower() for t, *_ in g.read(GEAR_FILTER_BOX))
            return 'hide' in words and 'equipped' in words
        if not self.wait_for(filter_open, 2.5):
            raise Stop(f'{name}: the filter did not open. Stopped before clicking inside it.')
        self.look()
        self.click('gf_reset', 1.2)
        # Hide Equipped Equipment: unticked reads about 24, ticked about 144 (recorded)
        if (g.brightness(ref(R['hide_equipped'])) > 84) != hidden:
            self.look()
            self.click('hide_equipped', 1.2)
            if (g.brightness(ref(R['hide_equipped'])) > 84) != hidden:
                raise Stop(f'{name}: could not set "Hide Equipped Equipment".')
        self.look()
        key = set_key(slot.get('set'))
        if key in R_SET:
            self.click('set_row', 2.0)
            self.click(R_SET[key], 1.2)
            self.click('set_close', 1.8)
        # Every substat in the filter: each one costs two clicks but keeps the list to a row or two,
        # and rows cost more (measured: two substats left 11-14 rows to check instead of about 2).
        stats = [sub['stat'] for sub in slot['subs'] if not sub.get('modified') and sub['stat'] in R_SUB]
        if stats:
            self.click('sub_row', 2.0)
            for stat in stats:                     # ticking icons inside the open chooser: no screen change to wait for
                self.quick(R_SUB[stat], .8)
            self.click('sub_close', 1.8)
            for _ in range(len(stats) - 1):
                self.quick('plus', .8)
        self.click('filter_close', 2.0)
        if not self.wait_for(self.on_equip_screen, 2.5):
            raise Stop(f'{name}: expected the Equip screen after filtering.')

        self.say(f'{name}: checking candidates', i)
        seen, ys = [], list(R_ROWS)
        shown = panel_values(g, PANEL_MID)                   # whatever the panel shows before the first click
        for page in range(40):
            new, ended = 0, False
            for y in ys:
                if self.careful:
                    self.click((2512, y), 1.8, watch=PANEL_MID)
                    panel = panel_values(g, PANEL_MID)
                else:
                    # Read the panel until it shows a different piece and reads the same twice running:
                    # never the previous row's stats, never a half-drawn panel.
                    g.click(ref((2512, y)))
                    time.sleep(.25)
                    end, panel, prev = time.time() + 1.5, None, None
                    while time.time() < end:
                        panel = panel_values(g, PANEL_MID)
                        if panel != shown and panel == prev:
                            break
                        prev = panel
                        time.sleep(.08)
                shown = panel
                if not 5 <= len(panel) <= 7:
                    ended = True                               # an empty spot: the list ends here
                    continue
                if panel in seen:
                    continue
                seen.append(panel); new += 1
                if contains(panel, want):
                    time.sleep(.5)                            # read it again once everything has settled
                    again = panel_values(g, PANEL_MID)
                    if contains(again, want):
                        return again
                    shown = again
            if ended or not new:
                break
            self.say(f'{name}: scrolling the list ({len(seen)} checked)', i)
            self.look()
            g.drag_client(*g.p(ref((2512, 1400))), *g.p(ref((2512, 1400 - 3 * ROW_STEP))), 450, hold=.45)
            time.sleep(1.5)
            ys = [b + 96 for b in self.list_badges() if b + 96 <= 1500]
            if not ys:
                break
        return None

    def list_badges(self):
        """Recorded-client y of the top of each red enhance badge (+15) in the gear list."""
        g = self.game
        x0, y0 = g.p(ref((2180, 380)))
        x1, y1 = g.p(ref((2340, CH - 4)))
        width, height, data = Frame(g.hwnd).rgb((x0, y0, x1, y1))
        hit = []
        for yy in range(height):
            line = data[yy * width * 3:(yy + 1) * width * 3]
            r, gg, b = line[0::3], line[1::3], line[2::3]
            hit.append(sum(1 for k in range(width) if r[k] > 180 and gg[k] < 80 and b[k] < 80) > 6)
        tops, prev = [], False
        for yy, h in enumerate(hit):
            if h and not prev:
                tops.append(yy)
            prev = h
        to_rec = lambda yy: round((y0 + yy) / g.sy * CH / REF_H)
        out = []
        for t in tops:
            y = to_rec(t)
            if not out or y - out[-1] > 120:
                out.append(y)
        return out

    def take(self, i, name, panel):
        if self.dry:
            self.back_to_hero()
            return self.say(f'{name}: found it (test run, not equipping)', i, status='found', read=panel)
        self.say(f'{name}: equipping', i)
        self.look()
        self.click('equip', 3.5 if self.careful else 1.0)     # pressed once only
        seen = {}
        def answered():                    # back on the hero page, or the "equipped by another hero" prompt
            seen['r'] = self.on_hero_page()
            if seen['r'][0]:
                return True
            seen['spot'] = next((p for p in (self.game.find_word(CONFIRM_AREA, w) for w in ('Confirm', 'OK', 'Yes')) if p), None)
            return seen['spot'] is not None
        self.wait_for(answered, .5 if self.careful else 5.0)
        ok, title = seen['r']
        if not ok:
            spot = seen.get('spot')
            if spot is None:
                raise Stop(f'{name}: after Equip the screen reads "{title}".')
            self.look()
            self.game.confirm_ok(name)
            self.game.click_client(*spot)
            time.sleep(1.0)
            self.wait_for(lambda: self.on_hero_page()[0], 4.0)
            ok, title = self.on_hero_page()
            if not ok:
                raise Stop(f'{name}: after confirming, the screen reads "{title}".')
        self.say(f'{name}: equipped', i, status='equipped', read=panel)

    # -- the artifact: equip a spare one, or replace the one that is on --
    def art_shown(self):
        """Name, Attack and Health of the artifact selected on the artifact Equip screen."""
        g = self.game
        name = ' '.join(w[0] for w in g.read(ART_TITLE)).strip()
        nums = [int(x.replace(',', '')) for x in tokens(g.read(ART_CARD_STATS)) if x.replace(',', '').isdigit()]
        return name, nums[:2]

    @staticmethod
    def art_level_ok(read, stats):
        """The level is told by the artifact's Attack and Health. The OCR often reads only one of the two (the
        other sits against the picture), so one of them matching is enough; a different level has neither."""
        return not stats or any(abs(n - s) <= 1 for n in read for s in stats)    # the game rounds; the planner may round the other way

    def art_rows(self):
        """The rows of the artifact list on screen: [(client y, name as read)], top to bottom."""
        g = self.game
        words = sorted(g.read(ART_LIST), key=lambda w: (w[2] + w[4]) / 2)
        gap = ART_ROW_PITCH * g.sy * .45
        rows = []
        for text, x0, y0, x1, y1 in words:
            y = (y0 + y1) / 2
            if rows and y - rows[-1]['y1'] < gap:
                rows[-1]['words'].append((x0, text)); rows[-1]['y1'] = y
            else:
                rows.append({'y0': y, 'y1': y, 'words': [(x0, text)]})
        out = []
        for r in rows:
            name = ' '.join(tx for _, tx in sorted(r['words'])
                            if not any(ch.isdigit() for ch in tx) and not tx.lower().startswith('lv') and '/' not in tx)
            out.append((round(r['y1']), name.strip()))
        return out

    def art_filter(self, grade):
        """Spare artifacts only, the planned grade, sorted by name."""
        g = self.game
        def is_open():
            words = ' '.join(tx.lower() for tx, *_ in g.read(ART_FILTER_BOX))
            return 'hide' in words and 'equipped' in words
        self.look()
        g.click(ART_FILTER_BTN); time.sleep(.6)
        if not self.wait_for(is_open, 3.0):
            raise Stop('Artifact: the filter did not open. Stopped before clicking inside it.')
        if g.brightness(ART_HIDE) < 45:
            g.click(ART_HIDE); time.sleep(.6)
            if g.brightness(ART_HIDE) < 45:
                raise Stop('Artifact: could not tick "Hide Equipped".')
        grade = grade if grade in ART_GRADE else 0
        if g.brightness(ART_GRADE_ON[grade], 5) < 120:
            g.click(ART_GRADE[grade]); time.sleep(.6)
            if g.brightness(ART_GRADE_ON[grade], 5) < 120:
                raise Stop('Artifact: could not choose the grade in the filter.')
        if g.brightness(ART_SORT_NAME_ON, 6) < 120:
            g.click(ART_SORT_NAME); time.sleep(.8)             # choosing an order can close the filter by itself
        if is_open():
            g.press('escape'); time.sleep(.5)
            if self.wait_for(lambda: not is_open(), 2.5) is False:
                raise Stop('Artifact: the filter did not close.')
        if not self.wait_for(self.on_equip_screen, 2.5):
            raise Stop('Artifact: expected the Equip screen after filtering.')

    def equip_artifact(self, i, art):
        g = self.game
        want = str(art.get('name') or '')
        stats = [int(art[k]) for k in ('atk', 'hp') if art.get(k) is not None]
        label = want + (f" +{art['level']}" if art.get('level') is not None else '')
        ok, title = self.on_hero_page()
        if not ok:
            raise Stop(f'Expected {self.hero}\'s page, but the screen reads "{title}".')
        self.say('Artifact: checking what is equipped', i, status='working', wanted=label)
        self.click(R_ART, 2.0)
        state = {}
        def opened():                                        # the Equip screen (no artifact on) or the artifact's popup
            if self.on_equip_screen():
                state['s'] = 'equip'; return True
            buttons = g.text(ART_BUTTONS).lower()
            if 'change' in buttons or 'unequip' in buttons:
                state['s'] = 'popup'; return True
            return False
        if not self.wait_for(opened, 3.0):
            raise Stop('Artifact: the artifact slot did not open.')
        name, nums = '', []
        if state['s'] == 'popup':
            time.sleep(.3)
            words = [w0[0] for w0 in g.read(ART_NAME)]
            name = ' '.join(x for x in words if x.lower() not in ART_GRADE_WORDS).strip()
            nums = [int(x) for x in tokens(g.read(ART_STATS)) if x.isdigit()][:2]
        if art.get('unequip'):
            return self.unequip_artifact(i, state['s'], name, want)
        if state['s'] == 'popup':
            if name_match(name, want) >= .82 and self.art_level_ok(nums, stats):
                self.look()
                self.click('popup_close', 2.0)
                self.wait_for(lambda: self.on_hero_page()[0], 2.0)
                return self.say('Artifact: already wearing the planned artifact', i, status='already')
            spot = g.find_word(ART_BUTTONS, 'Change')
            if not spot:
                raise Stop('Artifact: no Change button in the artifact popup.')
            self.look()
            g.click_client(*spot); time.sleep(.8)
            if not self.wait_for(self.on_equip_screen, 3.0):
                raise Stop('Artifact: the Equip screen did not open.')

        self.say('Artifact: filtering the list', i)
        self.art_filter(int(art.get('grade') or 0))
        self.say('Artifact: looking for ' + label, i)
        last, met, others, trace = None, False, 0, []
        self.slots[i]['trace'] = trace
        for page in range(90):
            rows = self.art_rows()
            names = tuple(n for _, n in rows)
            trace.append(['rows', page] + [list(r) for r in rows]); del trace[:-12]
            if not rows or names == last:
                break                                           # nothing moved: the end of the list
            last = names
            near = 0
            for y, text in rows:
                score = name_match(text, want)
                if score < .55 and len(letters(text)) >= 4:
                    continue                                    # clearly another artifact
                near += score >= .55
                self.look()
                g.click_client(g.p((ART_ROW_X, 0))[0], y); time.sleep(.45)
                shown = self.art_shown()
                if shown != self.art_shown():                   # still drawing: read once more
                    time.sleep(.3); shown = self.art_shown()
                trace.append(['shown', shown[0], shown[1]])
                if name_match(shown[0], want) < .82:
                    continue
                met = True
                if not self.art_level_ok(shown[1], stats):
                    others += 1
                    continue                                    # the same artifact at another level
                if not self.on_equip_screen():
                    raise Stop('Artifact: the game left the Equip screen while reading the list.')
                return self.art_take(i, label, shown)
            if met and not near:
                break                                           # sorted by name: past where it would be
            self.say(f'Artifact: scrolling the list (screen {page + 2})', i)
            self.look()
            x = g.p((ART_ROW_X, 0))[0]
            g.drag_client(x, g.p((0, 1400))[1], x, g.p((0, 1400 - 3 * ART_ROW_PITCH))[1], 450, hold=.45)
            time.sleep(1.2)
        self.back_to_hero()
        why = (f'only at another level ({others} seen)' if others else 'no spare one in the list')
        self.say(f'Artifact: {label} not found, {why}', i, status='not found')

    def unequip_artifact(self, i, state, name, want):
        """Take the artifact off (stepping back to a time the character had none). Only the artifact the plan
        names is removed: a different one is left alone."""
        g = self.game
        popup_open = lambda: any(k in g.text(ART_BUTTONS).lower() for k in ('change', 'unequip'))
        def close():
            self.look()
            self.click('popup_close', 2.0)
            self.wait_for(lambda: self.on_hero_page()[0] and not popup_open(), 2.0)
        if state == 'equip':                                 # the Equip screen opened: no artifact is on
            self.back_to_hero()
            return self.say('Artifact: already none', i, status='already')
        if want and name_match(name, want) < .82:
            close()
            return self.say('Artifact: wears a different artifact now, so it was left alone', i, status='kept')
        if self.dry:
            close()
            return self.say('Artifact: found the artifact to take off (test run)', i, status='found')
        spot = g.find_word(ART_BUTTONS, 'Unequip')
        if spot is None:
            raise Stop('Artifact: the Unequip button was not found.')
        self.say('Artifact: taking it off', i, status='working')
        self.look()
        g.click_client(*spot); time.sleep(1.0)
        seen = {}
        def answered():
            seen['spot'] = None
            if self.on_hero_page()[0] and not popup_open():
                return True
            seen['spot'] = next((p for p in (g.find_word(CONFIRM_AREA, w) for w in ('Confirm', 'OK', 'Yes')) if p), None)
            return seen['spot'] is not None
        if not self.wait_for(answered, 5.0):
            raise Stop(f'Artifact: after Unequip the screen reads "{g.text(CONFIRM_AREA)[:120]}".')
        if seen.get('spot'):
            self.look()
            g.confirm_ok('Artifact unequip')
            g.click_client(*seen['spot']); time.sleep(1.0)
            if not self.wait_for(lambda: self.on_hero_page()[0] and not popup_open(), 5.0):
                raise Stop(f'Artifact: after confirming, the screen reads "{g.text(CONFIRM_AREA)[:120]}".')
        return self.say('Artifact: taken off', i, status='unequipped')

    def art_take(self, i, label, shown):
        g = self.game
        if self.dry:
            self.back_to_hero()
            return self.say('Artifact: found it (test run, not equipping)', i, status='found', read=list(shown))
        spot = g.find_word(ART_EQUIP_BTN, 'Equip')
        if not spot:
            raise Stop('Artifact: no Equip button for the selected artifact.')
        self.say('Artifact: equipping', i)
        self.look()
        g.click_client(*spot); time.sleep(1.0)                 # pressed once only
        seen = {}
        def answered():
            seen['r'] = self.on_hero_page()
            if seen['r'][0]:
                return True
            seen['spot'] = next((p for p in (g.find_word(CONFIRM_AREA, w) for w in ('Confirm', 'OK', 'Yes')) if p), None)
            return seen['spot'] is not None
        self.wait_for(answered, 5.0)
        ok, title = seen['r']
        if not ok:
            spot = seen.get('spot')
            if spot is None:
                raise Stop(f'Artifact: after Equip the screen reads "{title}".')
            self.look()
            g.confirm_ok('Artifact equip')
            g.click_client(*spot); time.sleep(1.0)
            self.wait_for(lambda: self.on_hero_page()[0], 4.0)
            ok, title = self.on_hero_page()
            if not ok:
                raise Stop(f'Artifact: after confirming, the screen reads "{title}".')
        self.say('Artifact: equipped', i, status='equipped', read=list(shown))

    # -- pieces kept in the Equipment Storage are moved to the inventory first --
    def withdraw(self, stored):
        """stored: [(slot index, slot)]. Finds each piece in the storage by its numbers and set, and moves it to
        the inventory (choose it, the arrow, Confirm). A piece that is not there is left for the equip step, which
        looks in the inventory: it may have been taken out already."""
        g = self.game
        self.say('Opening the Equipment Storage')
        storage_open(g, self.say)
        for i, slot in stored:
            name, want = slot['slot'], fingerprint(slot)
            key = slot.get('set')
            if name not in ST_TABS:
                continue
            self.say(f'{name}: looking in the storage', i, status='working', wanted=want)
            self.look()
            g.click(ST_TABS[name]); time.sleep(1.4)
            spot = g.find_word(ST_PICKED, 'Reset')                 # something was chosen already: clear it
            if spot:
                g.click_client(*spot); time.sleep(1.0)
                if g.find_word(ST_PICKED, 'Reset'):
                    raise Stop(f'{name}: pieces are already chosen in the storage and could not be cleared. Nothing was moved.')
            found, prev, seen = None, None, 0
            for page in range(60):
                now = Frame(g.hwnd).rgb(g.box(ST_LIST), 6)[2]
                if prev is not None and len(prev) == len(now) and sum(abs(a - b) for a, b in zip(prev[::7], now[::7])) / max(1, len(now[::7])) < 2.5:
                    break                                    # the list did not move: the end
                prev = now
                for row in storage_cards(g):
                    for card in row:
                        if not card:
                            continue
                        seen += 1
                        have = [norm(v) for v in card['values']]
                        if have[:1] == want[:1] and contains(have, want) \
                                and (not key or 'set unsure' in card['flags'] or card['set'] in (key, key + 'Set')):
                            found = card; break
                    if found:
                        break
                if found:
                    break
                self.look()
                g.drag_client(*g.p(ST_DRAG[0]), *g.p(ST_DRAG[1]), 450, hold=.5)
                time.sleep(1.2)
            if not found:
                self.say(f'{name}: not in the storage ({seen} checked), looking in the inventory instead', i)
                continue
            if self.dry:
                self.say(f'{name}: found it in the storage (test run, not moving it)', i, status='found', read=found['values'], storage=True)
                continue
            self.look()
            g.click_client(*found['at']); time.sleep(.6)
            bar = {}
            def chosen():                                    # the bar slides in: "Equipment Selected 1/20"
                bar['text'] = g.text(ST_PICKED)
                return 'selected' in letters(bar['text']) or re.search(r'\d+\s*/\s*20', bar['text'])
            if not self.wait_for(chosen, 4.0):
                raise Stop(f'{name}: the piece in the storage could not be chosen (the screen reads "{bar.get("text", "")[:60]}").')
            digits = re.findall(r'(\d+)\s*/\s*20', bar['text'])
            if digits and digits[0] != '1':
                raise Stop(f'{name}: {digits[0]} pieces are chosen in the storage instead of one. Nothing was moved.')
            self.say(f'{name}: moving it to the inventory', i)
            self.look()
            g.click(ST_ARROW); time.sleep(1.0)
            spot = None
            end = time.time() + 4
            while spot is None and time.time() < end:
                spot = g.find_word(CONFIRM_AREA, 'Confirm')
                if spot is None:
                    time.sleep(.3)
            if spot is None:
                raise Stop(f'{name}: the game did not ask to confirm the move (the inventory may be full).')
            self.look()
            text = letters(g.confirm_ok(name)); self.say(f'{name}: the game asks: {g.text(CONFIRM_AREA)[:80]}', i)
            if 'inventory' not in text and 'move' not in text:
                raise Stop(f'{name}: the confirmation does not mention moving to the inventory, so I did not confirm.')
            g.click_client(*spot); time.sleep(1.5)
            end = time.time() + 5
            while time.time() < end and (g.find_word(CONFIRM_AREA, 'Confirm') or 'storage' not in letters(g.title_text())):
                time.sleep(.3)
            if g.find_word(ST_PICKED, 'Reset'):
                raise Stop(f'{name}: the piece is still chosen after the move, so it may not have gone across.')
            self.slots[i]['withdrawn'] = True
            self.say(f'{name}: moved to the inventory', i)

    def recover(self, error):
        """After a step failed: if the game is somewhere unexpected (sent back to the lobby, another screen),
        go back to the character's page so the step can be done again. False when that isn't possible or the
        stop was your own."""
        if user_stop(error) or getattr(self, 'recovered', 0) >= 3:
            return False
        self.recovered = getattr(self, 'recovered', 0) + 1
        self.careful = False
        try:
            where = Nav(self.game, self.say).settle()
            self.say(f'The game is not where it should be ({str(error)[:80]}): going back to {self.hero}')
            if where != 'heroes' or not self.on_hero_page()[0]:
                self.open_hero()
            return self.on_hero_page()[0]
        except Stop as second:
            if user_stop(second):
                raise
            return False

    def check_window(self):
        cw, chh = self.game.size
        if abs(cw / chh - 16 / 9) > .03:
            raise Stop(f'The game window is {cw} x {chh}, which is not 16:9, so the gearer\'s positions would be off. '
                       f'Resize it to a 16:9 shape (for example {round(chh * 16 / 9)} x {chh}) and try again.')
        if cw < 1200:
            raise Stop(f'The game window is only {cw} x {chh}. Make it at least 1280 x 720 so the gearer can read the gear.')

    def run(self):
        self.say('Starting')
        self.check_window()
        self.game.need_focus = bool(self.plan.get('focus', False))
        if self.game.need_focus and user.GetForegroundWindow() != self.game.hwnd:
            self.game.front(); time.sleep(1.0)
        stored = [(i, s) for i, s in enumerate(self.plan.get('slots', [])) if s.get('storage') and not s.get('unequip')]
        if stored:
            self.withdraw(stored)
        self.open_hero()
        for i, slot in enumerate(self.plan.get('slots', [])):
            if self.dry and self.slots[i].get('storage'):
                continue                                 # a test run leaves it in the storage, so it can't be found on the Equip screen
            started = time.time()
            PROF.clear(); CLICKS.clear()
            while True:
                try:
                    self.equip_slot(i, slot)             # safe to repeat: it first checks what the slot wears
                    break
                except Stop as error:
                    if not self.recover(error):
                        raise
            # Not in the inventory, and the planner didn't know it was stored (gear data from Fribbels doesn't say):
            # look in the Equipment Storage once before giving up on the piece.
            if self.slots[i].get('status') == 'not found' and not slot.get('storage') and not slot.get('unequip') and not slot.get('owner'):
                try:
                    self.withdraw([(i, slot)])
                    if self.slots[i].get('withdrawn'):
                        self.open_hero()
                        self.equip_slot(i, slot)
                    elif self.slots[i].get('status') != 'found':
                        self.open_hero()
                        self.say(f"{slot['slot']}: not in the inventory or the storage", i, status='not found')
                    else:
                        self.open_hero()
                except Stop as error:
                    if user_stop(error) or not self.recover(error):
                        raise
                    self.say(f"{slot['slot']}: not found ({str(error)[:80]})", i, status='not found')
            self.slots[i]['secs'] = round(time.time() - started)
            self.slots[i]['prof'] = {k: round(v, 1) for k, v in PROF.items()}
        if self.art:
            i, started = len(self.slots) - 1, time.time()
            while True:
                try:
                    self.equip_artifact(i, self.art)     # safe to repeat: it first checks what is on
                    break
                except Stop as error:
                    if not self.recover(error):
                        raise
            self.slots[i]['secs'] = round(time.time() - started)
        self.game.lock_watch()                           # the last click's result: nothing unlocked
        stats = tokens(self.game.read(HERO_STATS))
        self.reset_roster()
        self.game.lock_watch()
        self.say('Finished')
        return {'slots': self.slots, 'stats': stats}


    # -- read a hero as the game has them: six slots, artifact and the stat panel --
    def scan(self):
        while True:
            try:
                return self.scan_once()
            except Stop as error:                        # reading changes nothing, so it simply starts again
                if not self.recover(error):
                    raise

    def scan_once(self):
        g = self.game
        self.say('Starting')
        self.check_window()
        g.need_focus = bool(self.plan.get('focus', False))
        if g.need_focus and user.GetForegroundWindow() != g.hwnd:
            g.front(); time.sleep(1.0)
        self.open_hero()
        ok, title = self.on_hero_page()
        page = None
        if ok:                         # the hero page, for the helper to read each piece's set badge
            page = 'scan_hero.png'
            Frame(g.hwnd).save_png(os.path.join(HERE, page), (0, 0, g.size[0], g.size[1]))
        slots = []
        for name in ('Weapon', 'Helmet', 'Armor', 'Necklace', 'Ring', 'Boots'):
            ok, title = self.on_hero_page()
            if not ok:
                raise Stop(f'Expected {self.hero}\'s page, but the screen reads "{title}".')
            self.say(f'Reading the {name.lower()}')
            self.click(R_SLOT[name], 2.0)
            if self.on_equip_screen():                         # an empty slot opens the Equip screen
                slots.append({'slot': name, 'empty': True})
                self.back_to_hero()
                continue
            if 'change' not in g.text(POPUP_AREA).lower():
                raise Stop(f'{name}: the slot popup did not open.')
            image = f'scan_slot_{name.lower()}.png'          # kept for the helper: it finds gem marks on the substat lines
            try:
                Frame(g.hwnd).save_png(os.path.join(HERE, image), g.box(POPUP_DETAIL))
            except Exception:
                image = None
            slots.append({'slot': name, 'read': panel_values(g, POPUP_DETAIL), 'names': panel_names(g, POPUP_NAMES), 'image': image})
            self.look()
            self.click('popup_close', 2.0)
        self.say('Reading the artifact')
        artifact = None
        self.click(R_ART, 2.0)
        buttons = g.text(ART_BUTTONS).lower()
        if 'change' in buttons or 'unequip' in buttons:
            words = [w0[0] for w0 in g.read(ART_NAME)]
            name = ' '.join(x for x in words if x.lower() not in ART_GRADE_WORDS).strip()
            numbers = [int(t) for t in tokens(g.read(ART_STATS)) if t.isdigit()]
            artifact = {'name': name or None, 'atk': numbers[0] if numbers else None, 'hp': numbers[1] if len(numbers) > 1 else None}
            self.look()
            self.click('popup_close', 2.0)
        else:
            ok, title = self.on_hero_page()
            if not ok:
                self.back_to_hero()
        ok, title = self.on_hero_page()
        if not ok:
            raise Stop(f'Expected {self.hero}\'s page after reading the artifact, but the screen reads "{title}".')
        ee = None
        if self.plan.get('ee', True):
            self.say('Reading the exclusive equipment')
            try:
                ee = self.read_ee()
            except Stop:
                raise
            except Exception as error:
                ee = {'error': str(error)}
            ok, title = self.on_hero_page()
            if not ok:
                self.back_to_hero()
                ok, title = self.on_hero_page()
                if not ok:
                    raise Stop(f'Expected {self.hero}\'s page after reading the exclusive equipment, but the screen reads "{title}".')
        self.say('Reading the stats')
        stats = None
        for attempt in range(4):                 # a popup that has just closed can still be fading over the numbers
            stats = read_stat_panel(g)
            if stats:
                break
            time.sleep(.7)
        stats_seen = None if stats else getattr(read_stat_panel, 'last', None)
        self.reset_roster()
        self.say('Finished')
        return {'scan': {'slots': slots, 'artifact': artifact, 'ee': ee, 'stats': stats, 'page': page,
                         **({'statsSeen': stats_seen} if stats_seen else {})}}

    def read_ee(self):
        """Open the EE on the hero page and read its name and stat. None when the hero wears no EE.
        The EE popup opens in the middle of the screen, with Unequip / Change / Craft at its foot."""
        g = self.game
        self.click(R_EE, 2.0)
        buttons = letters(g.text(EE_BUTTONS))
        if not any(w in buttons for w in ('unequip', 'change', 'craft')):
            ok, _ = self.on_hero_page()
            if ok:
                return None                                   # nothing opened: no EE on this hero
            self.back_to_hero()
            return None
        found, name, text, icon = None, None, '', None
        try:
            # the value alone is a short word far from its label, which Windows OCR often skips: digits first
            vals = [v for v in panel_values(g, EE_VALUE) if re.fullmatch(r'\d{1,2}%?', v)]
            label = letters(g.text(EE_LABEL))
            key = next((k for lab, k in EE_LABELS if letters(lab) in label), None)
            if vals and key and 4 <= int(vals[0].rstrip('%')) <= 20:
                found = {'type': key, 'value': int(vals[0].rstrip('%')), 'pct': vals[0].endswith('%')}
            for box in (() if found else (EE_STAT_ROW, EE_POPUP)):
                words = g.read(box)
                rows = []
                for wd in sorted(words, key=lambda t: ((t[2] + t[4]) / 2, t[1])):
                    mid = (wd[2] + wd[4]) / 2
                    if rows and abs(rows[-1][0] - mid) < max(8, (wd[4] - wd[2]) * .6):
                        rows[-1][1].append(wd)
                    else:
                        rows.append([mid, [wd]])
                lines = [' '.join(x[0] for x in sorted(r[1], key=lambda x: x[1])) for r in rows]
                text = ' | '.join(lines)
                for line in lines:
                    low = line.lower()
                    for label, key in EE_LABELS:
                        i = low.find(label)
                        if i < 0:
                            continue
                        m = re.search(r'(\d{1,2})(?:[.,]\d)?\s*(%?)', line[i + len(label):])
                        if m and 4 <= int(m.group(1)) <= 20:
                            found = {'type': key, 'value': int(m.group(1)), 'pct': bool(m.group(2))}
                        break
                    if found:
                        break
                if found:
                    break
            icon = None
            if Image is not None:
                try:
                    import base64, io
                    b = g.box(EE_ICON)
                    w0, h0, data = Frame(g.hwnd).rgb(b)
                    im = Image.frombytes('RGB', (w0, h0), data).resize((96, round(96 * h0 / w0)), Image.LANCZOS)
                    buf = io.BytesIO(); im.save(buf, 'PNG')
                    icon = 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode()
                except Exception:
                    icon = None
            head = [w[0] for w in g.read(EE_HEAD)]
            words = [x for x in head if x.lower() not in ('exclusive', 'equipment')]
            name = ' '.join(words).strip() or None
        finally:
            self.look()
            self.click('popup_close', 2.0)                    # "Tap to close"
        if not found:
            return {'name': name, 'unread': True, 'text': text[:400], 'icon': icon}
        return dict(found, name=name, icon=icon)


def read_stat_panel(game):
    """Hero page stat column: attack, defense, health, speed, crit chance, crit damage, effectiveness,
    effect resistance (dual attack below is ignored). Only full-height glyphs count, which drops the
    decimal point and % sign: 15.0% reads 150, so percentages are divided by 10."""
    b = game.box(STAT_COL)
    width, height, data = Frame(game.hwnd).rgb(b)
    im = Image.frombytes('RGB', (width, height), data)
    if abs(game.sx - 1) > .02:
        im = im.resize((round(width / game.sx), round(height / game.sy)), Image.BILINEAR)
    lines = []
    for n, glyphs in enumerate(_value_glyphs(im, right_frac=0.98, red=True)):
        tall = max(g.height for g in glyphs)
        if n >= 4:
            # percentages: the % sign splits into pieces, the first of them clearly shorter than a digit; drop it and what follows
            cut = next((i for i, g in enumerate(glyphs) if i and g.height < .82 * tall), len(glyphs))
            glyphs = glyphs[:cut]
        text = ''.join(_glyph_label(g) for g in glyphs if g.height >= .85 * tall)
        if n >= 4:
            # over a bright background the % sign can come through whole, as tall as a digit: keep the digits before it
            text = re.match(r'\d*', text).group(0)
        lines.append(text)
    keys = ['atk', 'def', 'hp', 'spd', 'cr', 'cd', 'eff', 'res']
    read_stat_panel.last = lines
    if len(lines) < 8 or not all(re.fullmatch(r'\d+', v) for v in lines[:8]):
        return None
    return {k: int(v) / 10 if k in ('cr', 'cd', 'eff', 'res') else int(v) for k, v in zip(keys, lines)}


def run_scan(game, plan, ident=0):
    try:
        return Gearer(game, plan, ident).scan()
    finally:
        game.need_focus = False


# ---- Inventory scan: save the gear and artifact inventory screens for the planner's reader ----
# Reference-frame points (measured at 1549 x 871 and scaled by 2882 / 1549).
_k = REF_W / 1549
_r = lambda x, y: (round(x * _k), round(y * _k))
INV_SIDE = {'gear': _r(64, 230), 'artifact': _r(64, 330), 'ee': _r(64, 426)}   # ee: Exclusive Equipment, 4th icon
INV_TABS = {'Weapon': _r(316, 143), 'Helmet': _r(410, 143), 'Armor': _r(507, 143),
            'Necklace': _r(602, 143), 'Ring': _r(698, 143), 'Boots': _r(790, 143)}
INV_ALL_TAB = _r(220, 143)
INV_TITLE = (0, 0, round(420 * _k), round(80 * _k))
INV_LIST = (round(165 * _k), round(172 * _k), round(1010 * _k), round(866 * _k))
INV_DRAG = (_r(590, 700), _r(590, 250))         # about 3 rows, so screens always overlap by a full row
ART_GRID_X = [round((223 + 118.8 * i) * _k) for i in range(7)]
ART_STAR_COL = (round(180 * _k), round(270 * _k))
ART_DRAG = (_r(580, 700), _r(580, 270))         # about 3 rows
ART_DETAIL = (round(1045 * _k), round(180 * _k), round(1500 * _k), round(610 * _k))
ART_DET_NAME = (round(1318 * _k), round(255 * _k), round(1500 * _k), round(345 * _k))   # grade line plus up to two name lines
ART_DET_STATS = (round(1318 * _k), round(395 * _k), round(1500 * _k), round(520 * _k))
SCAN_DIR = os.path.join(HERE, 'scan')
SCAN_NEW = os.path.join(HERE, 'scan_new')         # New Gear Scan: the newest pieces of each tab
# Inventory sort menu (reference frame, measured at 2379 x 1338): the button shows the current order.
INV_SORT_BTN = (2059, 242)
INV_SORT_LABEL = (1926, 212, 2217, 273)
INV_SORT_ACQ = (1749, 494)                        # "Acquisition" in the menu; clicking it again flips the order
INV_SORT_UP, INV_SORT_DOWN = (2095, 494), (2165, 494)   # the lit arrow: down = newest first, up = oldest first
INV_ROW3_CARD = _r(848, 555)                      # a card in the third row: selecting it moves the highlight
                                                  # off the top rows, which the reader can't read through


# ---- artifact grid: rows, stars and how far the list scrolled ----
ART_PITCH = 277.6        # rows of artifact cards, reference px

def art_yellow_profile(w, h, rgb, xs, half):
    """Yellow-star pixels per line, summed over a band +-half around each column x (x relative to the box)."""
    out = []
    for y in range(h):
        row = y * w * 3
        n = 0
        for cx in xs:
            for x in range(max(0, cx - half), min(w, cx + half), 2):
                i = row + x * 3
                if rgb[i] > 200 and rgb[i + 1] > 150 and rgb[i + 2] < 90:
                    n += 1
        out.append(n)
    return out

def art_star_phase(profile, pitch, band=10):
    """Line (0 <= y < pitch) where the star rows sit: rows of stars repeat every `pitch` lines."""
    h = len(profile)
    acc = [0] * (h + 1)
    for i, v in enumerate(profile):
        acc[i + 1] = acc[i] + v
    best, best_y = -1, 0
    for p in range(int(pitch)):
        s, y = 0, p
        while y < h:
            a, b = int(y), min(h, int(y) + band)
            s += acc[b] - acc[a]
            y += pitch
        if s > best:
            best, best_y = s, p
    return best_y + band / 2, best

def art_column_counts(w, h, rgb, xs, half, y, band=12):
    """Yellow pixels per column around line y (an empty slot has none)."""
    out = []
    for cx in xs:
        n = 0
        for yy in range(max(0, int(y - band)), min(h, int(y + band))):
            row = yy * w * 3
            for x in range(max(0, cx - half), min(w, cx + half), 2):
                i = row + x * 3
                if rgb[i] > 200 and rgb[i + 1] > 150 and rgb[i + 2] < 90:
                    n += 1
        out.append(n)
    return out

def art_list_shift(a, b, min_overlap=.22):
    """a, b: (w, h, grey bytes) of the list before and after a scroll. Returns (shift, score):
    the content moved up by `shift` lines (b[y] == a[y + shift]); score is the mean difference there."""
    w, h, pa = a
    _, _, pb = b
    top = h - int(h * min_overlap)
    best = (None, 1e9)
    cols = range(0, w, 2)
    for s in range(0, top + 1):
        diff = n = 0
        for y in range(0, h - s, 2):
            ra, rb = (y + s) * w, y * w
            for x in cols:
                diff += abs(pa[ra + x] - pb[rb + x])
            n += len(cols)
        if n and diff / n < best[1]:
            best = (s, diff / n)
    return best

def art_grey(w, h, rgb):
    return w, h, bytes((rgb[i] * 3 + rgb[i + 1] * 6 + rgb[i + 2]) // 10 for i in range(0, len(rgb), 3))

def art_shrink(w, h, rgb, step):
    """Box-free subsample (every step-th pixel) of rgb bytes."""
    out = bytearray()
    nw = 0
    for y in range(0, h, step):
        row = rgb[y * w * 3:(y + 1) * w * 3]
        r, g, b = row[0::3 * step], row[1::3 * step], row[2::3 * step]
        nw = len(r)
        line = bytearray(nw * 3)
        line[0::3], line[1::3], line[2::3] = r, g, b
        out += line
    return nw, (h + step - 1) // step, bytes(out)

class ArtRows:
    """Which rows of the (long) artifact list have been read, across screens.
    Rows are numbered from the top of the list: row i's stars sit at content line base + i * pitch."""
    def __init__(self, pitch):
        self.pitch, self.offset, self.base, self.done, self.prev = pitch, 0, None, set(), None

    def screen(self, grey_small, step, phase, top, bottom, card_above, card_below):
        """New screen. grey_small: list area sampled every `step` px; phase: a star line measured on this
        screen (list-relative y). Returns [(row index, list-relative star y)] for full rows not read yet,
        plus 'end' True if the list did not move."""
        end = False
        if self.prev is not None:
            s, score = art_list_shift(self.prev, grey_small)
            if s == 0:
                end = True
            self.offset += s * step
        self.prev = grey_small
        if self.base is None:
            self.base = phase                       # row 0 is the first full row on the first screen
            while self.base - self.pitch - card_above >= top:
                self.base -= self.pitch
        else:                                       # snap the estimate to the stars actually seen
            pred = (self.base - self.offset - phase) % self.pitch
            delta = pred if pred < self.pitch / 2 else pred - self.pitch
            if abs(delta) < self.pitch * .2:
                self.base -= delta
        rows = []
        i = 0
        while True:
            y = self.base + i * self.pitch - self.offset
            if y + card_below > bottom:
                break
            if y - card_above >= top and i not in self.done:
                rows.append((i, y))
            i += 1
        return rows, end


BLANK_BLOCKS = 40          # blank white squares (see InvScan.unloaded) that mean pictures are missing from a screen


def plural(slot):
    """'weapons', 'boots'."""
    return 'armor' if slot == 'Armor' else slot.lower().rstrip('s') + 's'


# ---- Equipment Storage (Inventory, bottom-left button): stored pieces on the left, the inventory on the right ----
# Reference-frame points, measured at 1175 x 661 and scaled by 2882 / 1175.
_k2 = REF_W / 1175
_s = lambda x, y: (round(x * _k2), round(y * _k2))
ST_BTN = _s(50, 615)                              # the storage button at the bottom of the Inventory's side bar
ST_TABS = {'Weapon': _s(214, 101), 'Helmet': _s(269, 101), 'Armor': _s(324, 101),
           'Necklace': _s(380, 101), 'Ring': _s(435, 101), 'Boots': _s(490, 101)}
ST_LIST = _s(120, 178) + _s(650, 661)             # the stored pieces
ST_DRAG = (_s(390, 545), _s(390, 295))            # two rows, so screens overlap by a full row
ST_ARROW = _s(694, 383)                           # moves the chosen pieces across
ST_PICKED = _s(95, 592) + _s(650, 661)            # "Equipment Selected 1/20" and Reset, shown once a piece is chosen
ST_COUNT = _s(395, 135) + _s(520, 170)            # "73/200"


def storage_reader():
    """inv_reader.py (in the app folder) reads the storage cards. It needs numpy and Pillow."""
    app = os.path.dirname(HERE)
    if app not in sys.path:
        sys.path.insert(0, app)
    try:
        import inv_reader
    except Exception as error:
        raise Stop(f'Reading the Equipment Storage needs numpy and Pillow for this Python ({error}). '
                   'Run "Start E7 planner.bat" once, which installs them.')
    if not hasattr(storage_reader, 'T'):
        storage_reader.T = inv_reader.Templates(os.path.join(app, 'inv_templates.json'))
    return inv_reader, storage_reader.T


def storage_open(game, say):
    """Open the Equipment Storage from wherever the game is."""
    is_open = lambda: 'storage' in letters(game.title_text())
    if is_open():
        return
    nav = Nav(game, say)
    for _ in range(4):
        where = nav.settle()
        if where == 'storage':
            return
        if where == 'inventory':
            time.sleep(.4); game.click(ST_BTN); time.sleep(2.2)
        elif where in ('heroes', 'lobby'):
            game.click(TOP_INVENTORY, 4.0)                 # the game may reopen the Inventory straight on the storage
        else:
            nav.to('inventory')
    if not is_open():
        raise Stop('The Equipment Storage did not open from the Inventory.')


def storage_cards(game):
    """The stored pieces on screen now: rows of [card or None] * 3, each card with 'at' (client x, y)."""
    reader, T = storage_reader()
    from PIL import Image as _Image
    w, h, data = Frame(game.hwnd).rgb((0, 0, game.size[0], game.size[1]))
    return reader.read_storage_screen(T, _Image.frombytes('RGB', (w, h), bytes(data)))


class InvScan:
    def __init__(self, game, plan, ident):
        self.game, self.plan, self.ident = game, plan, ident
        self.info = {'pages': {}, 'artifacts': []}
        self.newest = bool(plan.get('newest'))
        self.base = SCAN_NEW if self.newest else SCAN_DIR

    def say(self, step):
        print('  ' + step, flush=True)
        _write_atomic(PROGRESS, json.dumps({'id': self.ident, 'hero': 'inventory', 'done': False, 'step': step,
                                            'slots': [], 'pages': self.info['pages'], 'count': len(self.info['artifacts']),
                                            'blank': self.info.get('blank', 0), 'screens': self.info.get('screens', 0)}).encode())

    def stop_requested(self):
        if os.path.exists(STOP_FLAG):
            raise Stop('Stopped.')

    def sample(self, box):
        """Cheap fingerprint of a region, to see when scrolling stops."""
        return Frame(self.game.hwnd).rgb(self.game.box(box), 6)[2]

    def same(self, a, b):
        if len(a) != len(b):
            return False
        diff = sum(abs(x - y) for x, y in zip(a[::7], b[::7])) / max(1, len(a[::7]))
        return diff < 2.5

    def unloaded(self, box=None):
        """How many small squares of the list are still blank white: pictures the game hasn't drawn yet.
        Just after a scroll the game shows white boxes where gear art and portraits will be."""
        g = self.game
        step = max(2, round(4.9 * g.sx))
        w, h, data = Frame(g.hwnd).rgb(g.box(box or INV_LIST), step)
        white = [[min(data[(y * w + x) * 3:(y * w + x) * 3 + 3]) >= 250 for x in range(w)] for y in range(h)]
        count = 0
        for y in range(0, h - 3, 4):
            for x in range(0, w - 3, 4):
                if all(white[y + j][x + i] for j in range(4) for i in range(4)):
                    count += 1
        return count

    def wait_loaded(self, timeout=6.0, stalled=1.0):
        """Wait until every picture in the list has been drawn, so no screen is saved half-loaded. The game
        sometimes leaves pictures blank for minutes (it is still fetching them), so the wait ends as soon as
        nothing more has appeared for `stalled` seconds; the reader copes with the blanks that remain."""
        start = moved = time.time()
        left = self.unloaded()
        while left and time.time() - start < timeout and time.time() - moved < stalled:
            time.sleep(.2)
            now = self.unloaded()
            if now != left:
                left, moved = now, time.time()
        if left:
            self.info['unloaded'] = self.info.get('unloaded', 0) + 1     # the reader treats blank portraits as unread
        if left >= BLANK_BLOCKS:                              # whole pictures missing, not a pale patch of artwork
            self.info['blank'] = self.info.get('blank', 0) + 1
        self.info['screens'] = self.info.get('screens', 0) + 1
        return not left

    def page(self, folder, name):
        g = self.game
        self.wait_loaded()
        path = os.path.join(self.base, folder, name + '.png')
        Frame(g.hwnd).save_png(path, (0, 0, g.size[0], g.size[1]))
        return path

    def in_inventory(self):
        return 'inventory' in letters(self.game.text(INV_TITLE))

    def drill(self, part, n):
        """Practice for being thrown out of the Inventory: a bridge command (never the planner) can ask for the
        game to be sent to the lobby once, at screen `at` of one part, to prove the scan finds its way back."""
        d = self.plan.get('drill')
        if isinstance(d, dict) and d.get('part') == part and d.get('at') == n and not getattr(self, 'drilled', False):
            self.drilled = True
            self.say(f'Drill: leaving for the lobby during the {part}')
            Nav(self.game, lambda step: None).to('lobby')

    def open_section(self, which):
        g = self.game
        if not self.in_inventory():
            Nav(g, self.say).to('inventory')             # from the lobby, the character screen or anywhere with a way back
        g.click(INV_SIDE[which]); time.sleep(2.0)
        if not self.in_inventory():
            raise Stop('The Inventory did not stay open. Close any message in the game and start again.')

    def part(self, name, fn):
        """Run one part of the scan. If the game leaves the Inventory part-way (sent back to the lobby, a message),
        go back in and do that part again from its start, so no screens are missing."""
        for attempt in range(3):
            try:
                out = fn()
                if self.in_inventory():
                    return out
                error = Stop(f'The game left the Inventory while reading the {name}.')
            except Stop as stop:
                if user_stop(stop):
                    raise
                error = stop
            if attempt == 2:
                raise error
            self.say(f'The game left the Inventory ({str(error)[:70]}): going back to read the {name} again')
            Nav(self.game, self.say).to('inventory')
        raise error

    def sort_newest(self):
        """Inventory order: Acquisition, newest first. Checked by reading the button and the lit arrow."""
        g = self.game
        if 'acquisition' not in letters(g.text(INV_SORT_LABEL)):
            time.sleep(.4); g.click(INV_SORT_BTN); time.sleep(2.0)
            time.sleep(.2); g.click(INV_SORT_ACQ); time.sleep(2.0)          # choosing it closes the menu
            if 'acquisition' not in letters(g.text(INV_SORT_LABEL)):
                raise Stop('Could not sort the inventory by Acquisition. Open the Inventory and try again.')
        time.sleep(.4); g.click(INV_SORT_BTN); time.sleep(2.0)
        up, down = g.brightness(INV_SORT_UP), g.brightness(INV_SORT_DOWN)
        if up > down + 30:                                                # oldest first: flip it
            time.sleep(.2); g.click(INV_SORT_ACQ); time.sleep(2.0)
            time.sleep(.4); g.click(INV_SORT_BTN); time.sleep(2.0)
            up, down = g.brightness(INV_SORT_UP), g.brightness(INV_SORT_DOWN)
        if not down > up + 30:
            raise Stop('Could not set the inventory to newest first.')
        time.sleep(.4); g.click(INV_SORT_BTN); time.sleep(1.5)            # close the menu

    def newest_gear(self):
        """New Gear Scan: newest first, one screen of each gear tab (the reader takes the top rows)."""
        g = self.game
        self.open_section('gear')
        self.say('Sorting by acquisition, newest first')
        self.sort_newest()
        for slot in INV_TABS:
            self.stop_requested()
            self.say(f'New gear: {plural(slot)}')
            time.sleep(.3); g.click(INV_TABS[slot]); time.sleep(2.0)
            if 'acquisition' not in letters(g.text(INV_SORT_LABEL)):
                self.sort_newest()
            time.sleep(.4); g.click(INV_ROW3_CARD); time.sleep(1.2)
            self.page('gear', f'{slot}_000')
            self.info['pages'][slot] = 1

    def gear(self):
        if self.newest:
            return self.part('new gear', self.newest_gear)
        for slot in INV_TABS:
            self.part(plural(slot), lambda slot=slot: self.gear_tab(slot))

    def gear_tab(self, slot):
        g = self.game
        self.open_section('gear')
        self.stop_requested()
        g.click(INV_TABS[slot]); time.sleep(2.0)
        n, prev = 0, None
        while n < 120:
            self.stop_requested()
            self.say(f'Gear: {plural(slot)}, screen {n + 1}')
            self.drill(slot, n)
            if n % 4 == 0 and not self.in_inventory():
                raise Stop(f'The game left the Inventory while reading the {plural(slot)}.')
            self.wait_loaded()
            now = self.sample(INV_LIST)
            if prev is not None and self.same(prev, now):
                break                                   # the list did not move: this was the last screen
            self.page('gear', f'{slot}_{n:03d}')
            self.info['pages'][slot] = n + 1
            if n == 0:
                # The game highlights the first card, and a highlighted card is drawn too differently to read. Save the
                # first screen a second time with the highlight moved down, so the reader has every card on it.
                time.sleep(.3); g.click(INV_ROW3_CARD); time.sleep(1.2)
                self.page('gear', f'{slot}_000b')
                now = self.sample(INV_LIST)
            prev = now; n += 1
            time.sleep(.3)
            g.drag_client(*g.p(INV_DRAG[0]), *g.p(INV_DRAG[1]), 450, hold=.5)
            time.sleep(1.2)
        # the last saved screen repeats when the list stops; that's fine, the reader skips repeats

    def strip(self, frame, left, right, y):
        """A small grey thumbnail of one card row (from above the star line), with a few pixels' margin."""
        g = self.game
        top = round(y - 100 * g.sy)
        w, h, data = frame.rgb((left, top, right, round(y + 10 * g.sy)), 4)
        return (w, h, bytes((data[i] * 3 + data[i + 1] * 6 + data[i + 2]) // 10 for i in range(0, len(data), 3)))

    def strip_match(self, a, b):
        """Same row of cards? Allows the star line to be found a few pixels higher or lower."""
        wa, ha, pa = a
        wb, hb, pb = b
        if wa != wb:
            return False
        best = 1e9
        for dy in (-2, -1, 0, 1, 2):
            rows = range(max(0, -dy) + 2, min(ha, hb - dy) - 2)
            diff = n = 0
            for r in rows:
                ra, rb = r * wa, (r + dy) * wb
                for x in range(0, wa, 3):
                    diff += abs(pa[ra + x] - pb[rb + x]); n += 1
            if n:
                best = min(best, diff / n)
        return best < 9

    def artifacts(self):
        """Every artifact, row by row. Each screen is matched to the one before it (how far the list really
        moved), so every row of cards is read once: none twice, none skipped, whatever the scroll does."""
        g = self.game
        self.open_section('artifact')
        g.click(INV_ALL_TAB); time.sleep(2.0)
        self.info['artifacts'] = []; self.info.pop('artifactRowsMissed', None)      # a fresh start when this part is redone
        os.makedirs(os.path.join(SCAN_DIR, 'artifact'), exist_ok=True)
        x0, y0 = g.p((INV_LIST[0], INV_LIST[1]))
        x1, y1 = g.p((INV_LIST[2], INV_LIST[3]))
        xs = [g.p((gx, 0))[0] - x0 for gx in ART_GRID_X]
        half, pitch = round(45 * g.sy / .8255), ART_PITCH * g.sy
        above, below = 150 * g.sy / .8255, 40 * g.sy / .8255
        step = max(2, round(6 * g.sy / .8255))
        rows_seen = ArtRows(pitch)
        n = 0
        for page in range(80):
            self.stop_requested()
            self.drill('artifact', page)
            if not self.in_inventory():
                raise Stop('The game left the Inventory while reading the artifacts.')
            self.wait_loaded()
            frame = Frame(g.hwnd)
            frame.save_png(os.path.join(SCAN_DIR, 'artifact', f'grid_{page:03d}.png'), (0, 0, g.size[0], g.size[1]))
            w, h, rgb = frame.rgb((x0, y0, x1, y1))
            phase, _ = art_star_phase(art_yellow_profile(w, h, rgb, xs, half), pitch)
            rows, end = rows_seen.screen(art_grey(*art_shrink(w, h, rgb, step)), step, phase, 0, h, above, below)
            self.info['pages']['artifact'] = page + 1
            if end:
                break
            if not rows and page:
                self.say(f'Artifacts: {n} read (screen {page + 1} had no new row)')
            for ri, ys in rows:
                counts = art_column_counts(w, h, rgb, xs, half, ys)
                for ci, gx in enumerate(ART_GRID_X):
                    if counts[ci] < 8:
                        continue                                   # an empty slot after the last artifact
                    self.stop_requested()
                    cx, cy = g.p((gx, 0))[0], round(y0 + ys - 70 * g.sy / .8255)
                    before = self.sample(ART_DETAIL)
                    g.click_client(cx, cy)
                    t0 = time.time()
                    time.sleep(.5)
                    while time.time() - t0 < 2.0 and self.same(before, self.sample(ART_DETAIL)):
                        time.sleep(.2)                              # wait for the card's details to show
                    time.sleep(.3)
                    rec = {'page': page, 'row': ri, 'col': ci, 'y': round(y0 + ys - 73 * g.sy / .8255)}   # the reader finds the wearer's portrait from y
                    words = [w0[0] for w0 in g.read(ART_DET_NAME)]
                    rec['name'] = ' '.join(x for x in words if x.lower() not in ART_GRADE_WORDS) or None
                    nums = [int(t) for t in tokens(g.read(ART_DET_STATS)) if t.isdigit()]
                    rec['atk'], rec['hp'] = (nums + [None, None])[:2]
                    path = os.path.join(SCAN_DIR, 'artifact', f'detail_{ri:03d}_{ci}.png')
                    Frame(g.hwnd).save_png(path, g.box(ART_DETAIL))
                    rec['image'] = os.path.basename(path)
                    self.info['artifacts'].append(rec)
                    n += 1
                    self.say(f'Artifacts: {n} read (row {ri + 1})')
                rows_seen.done.add(ri)
                if any(counts[c] < 8 for c in range(len(counts))) and counts[0] >= 8:
                    end = True                                      # a part-filled row is the last one
            if end:
                break
            time.sleep(.3)
            g.drag_client(*g.p(ART_DRAG[0]), *g.p(ART_DRAG[1]), 450, hold=.5)
            time.sleep(1.2)
        missing = [i for i in range(max(rows_seen.done, default=-1) + 1) if i not in rows_seen.done]
        if missing:
            self.info['artifactRowsMissed'] = missing

    def ees(self):
        """Exclusive Equipment: every screen of the list (All tab). The reader finds the worn ones by the
        owner's portrait on each card and reads the stat under it, so no card needs opening."""
        g = self.game
        self.open_section('ee')
        g.click(INV_ALL_TAB); time.sleep(2.0)
        n, prev = 0, None
        while n < 160:
            self.stop_requested()
            self.say(f'Exclusive equipment: screen {n + 1}')
            self.drill('ee', n)
            if n % 4 == 0 and not self.in_inventory():
                raise Stop('The game left the Inventory while reading the exclusive equipment.')
            self.wait_loaded()
            now = self.sample(INV_LIST)
            if prev is not None and self.same(prev, now):
                break
            self.page('ee', f'page_{n:03d}')
            self.info['pages']['ee'] = n + 1
            prev = now; n += 1
            time.sleep(.3)
            g.drag_client(*g.p(INV_DRAG[0]), *g.p(INV_DRAG[1]), 450, hold=.5)
            time.sleep(1.2)

    def storage(self):
        """Every stored piece: each gear tab of the Equipment Storage, screen by screen."""
        g = self.game
        for attempt in range(3):
            try:
                for slot in ST_TABS:
                    if self.info['pages'].get('storage:' + slot + ':done'):
                        continue
                    self.storage_tab(slot)
                    self.info['pages']['storage:' + slot + ':done'] = 1
                break
            except Stop as stop:
                if user_stop(stop) or attempt == 2:
                    raise
                self.say(f'The game left the Equipment Storage ({str(stop)[:70]}): going back')
        for slot in ST_TABS:
            self.info['pages'].pop('storage:' + slot + ':done', None)
        count = re.search(r'(\d+)\s*/\s*(\d+)', g.text(ST_COUNT).replace(' ', ''))
        if count:
            self.info['stored'] = int(count.group(1))
        Nav(g, self.say).to('inventory')                 # leave the storage, so the game doesn't reopen on it

    def storage_tab(self, slot):
        g = self.game
        storage_open(g, self.say)
        self.stop_requested()
        time.sleep(.3); g.click(ST_TABS[slot]); time.sleep(1.6)
        n, prev = 0, None
        while n < 60:
            self.stop_requested()
            self.say(f'Storage: {plural(slot)}, screen {n + 1}')
            if 'storage' not in letters(g.title_text()):
                raise Stop(f'The game left the Equipment Storage while reading the {plural(slot)}.')
            time.sleep(.5)
            now = self.sample(ST_LIST)
            if prev is not None and self.same(prev, now):
                break                                   # the list did not move: this was the last screen
            path = os.path.join(self.base, 'storage', f'{slot}_{n:03d}.png')
            Frame(g.hwnd).save_png(path, (0, 0, g.size[0], g.size[1]))
            self.info['pages']['storage ' + slot] = n + 1
            prev = now; n += 1
            time.sleep(.3)
            g.drag_client(*g.p(ST_DRAG[0]), *g.p(ST_DRAG[1]), 450, hold=.5)
            time.sleep(1.2)

    def run(self):
        import shutil
        what = self.plan.get('what', ['gear', 'artifact'])
        g = self.game
        g.need_focus = bool(self.plan.get('focus', False))
        if self.newest:
            what = ['gear']
        for sub in what:
            shutil.rmtree(os.path.join(self.base, sub), ignore_errors=True)
            os.makedirs(os.path.join(self.base, sub), exist_ok=True)
        if 'gear' in what:
            self.gear()
        if 'artifact' in what:
            self.part('artifacts', self.artifacts)
        if 'ee' in what:
            self.part('exclusive equipment', self.ees)
        if 'storage' in what:
            self.storage()
        info = dict(self.info, client=list(g.size), time=int(time.time() * 1000), what=what, newest=self.newest,
                    rows=int(self.plan.get('rows') or 2) if self.newest else None)
        # Parts read on an earlier run stay on disk, so their index is kept too: "Read last capture" can still
        # read the artifacts after a gear-only scan.
        info['have'] = list(what)
        try:
            with open(os.path.join(self.base, 'scan.json'), encoding='utf-8') as f:
                old = json.load(f)
        except (OSError, ValueError):
            old = {}
        if not self.newest and old.get('client') == info['client']:
            kept = [w for w in old.get('have', old.get('what', [])) if w not in what and os.path.isdir(os.path.join(self.base, w))]
            info['have'] = list(what) + kept
            info['pages'] = dict(old.get('pages') or {}, **info['pages']) if kept else info['pages']
            if 'artifact' in kept:
                info['artifacts'] = old.get('artifacts') or []
        with open(os.path.join(self.base, 'scan.json'), 'w', encoding='utf-8') as f:
            json.dump(info, f)
        self.say('Finished')
        return {'invscan': {'pages': self.info['pages'], 'artifacts': len(self.info['artifacts'])}}


PROF = {}
CLICKS = []          # (click, seconds, how it ended, looks, moving looks) for the current slot


def _timed(name, fn):
    def wrap(*a, **k):
        if threading.current_thread() is not threading.main_thread():
            return fn(*a, **k)
        t = time.perf_counter()
        try:
            return fn(*a, **k)
        finally:
            PROF[name] = PROF.get(name, 0) + time.perf_counter() - t
    return wrap


def install_timers():
    """Time the run's waiting, screen captures, OCR and digit reading (shown per slot in the progress)."""
    global panel_values
    if getattr(time.sleep, '_timed', False):
        return
    time.sleep = _timed('wait', time.sleep); time.sleep._timed = True
    Frame.__init__ = _timed('capture', Frame.__init__)
    Ocr.words = _timed('ocr', Ocr.words)
    panel_values = _timed('digits', panel_values)


def run_invscan(game, plan, ident=0):
    try:
        return InvScan(game, plan, ident).run()
    finally:
        game.need_focus = False


def run_plan(game, plan, ident=0, dry=False):
    try:
        return Gearer(game, plan, ident, dry).run()
    finally:
        game.need_focus = False


def run_actions(game, actions):
    log = []
    for action in actions[:40]:
        kind, args = action[0], action[1:]
        if kind == 'click':   # ["click", x, y] or ["click", x, y, hold_seconds]
            game.click_client(int(args[0]), int(args[1]), min(max(float(args[2]), .03), 1.5) if len(args) > 2 else .08)
        elif kind == 'openhero':    # ["openhero", name, element, role]: open that hero's page and stay there
            Gearer(game, {'hero': args[0], 'element': args[1] if len(args) > 1 else '',
                          'role': args[2] if len(args) > 2 else '', 'slots': []}, 0).open_hero()
            log.append({'openhero': args[0]})
        elif kind == 'lockstate':   # ["lockstate"]: the screen and each gear panel's lock as the guard sees it. No click.
            states = guard.lock_states(game._rgb_frame(Frame(game.hwnd)))
            log.append({'screen': guard.screen_of(game.title_text()), 'title': game.title_text()[:40],
                        'locks': {k: v[0] for k, v in states.items()}})
        elif kind == 'guardtest':   # ["guardtest", x, y]: would the guard allow a click here? Nothing is clicked.
            try:
                game.guard(int(args[0]), int(args[1]))
                log.append({'guard': [args[0], args[1]], 'allowed': True})
            except Stop as error:
                log.append({'guard': [args[0], args[1]], 'allowed': False, 'why': str(error)[:160]})
        elif kind == 'drag':
            game.drag_client(*[int(v) for v in args[:4]], int(args[4]) if len(args) > 4 else 1200,
                             float(args[5]) if len(args) > 5 else .06)   # ["drag", x1, y1, x2, y2, ms, hold_seconds]
        elif kind == 'wait':
            time.sleep(min(max(float(args[0]), 0), 10))
        elif kind == 'values':   # ["values", x0, y0, x1, y1]: digit reader on a panel
            box = tuple(int(v) for v in args[:4])
            log.append({'values': box, 'read': panel_values(game, box)})
            continue
        elif kind == 'crop':   # ["crop", x0, y0, x1, y1, "name"]: full-resolution PNG in bridge/crops
            box = game.box(tuple(int(v) for v in args[:4]))
            os.makedirs(os.path.join(HERE, 'crops'), exist_ok=True)
            name = re.sub(r'[^\w-]', '', str(args[4]) if len(args) > 4 else 'crop') or 'crop'
            Frame(game.hwnd).save_png(os.path.join(HERE, 'crops', name + '.png'), box)
        elif kind == 'front':    # give the game keyboard focus (the pointer is not moved)
            game.front()
            log.append({'front': bool(user.GetForegroundWindow() == game.hwnd)})
            continue
        elif kind == 'type':     # ["type", "text"] or ["type", "text", seconds_between_letters]
            game.type_text(str(args[0])[:80], min(max(float(args[1]), .02), .5) if len(args) > 1 else .05)
        elif kind == 'react':    # ["react", x, y, "label"]: click (client px), then time how long the game takes
            box = (0, 0, game.size[0], game.size[1])
            before = game.sample(box); time.sleep(.35)
            t0 = time.perf_counter(); game.click_client(int(args[0]), int(args[1]))
            first = settled = None; last = None; looks = 0
            while time.perf_counter() - t0 < 5:
                now = game.sample(box); looks += 1; dt = time.perf_counter() - t0
                if first is None and game.changed(before, now):
                    first = dt
                if first is not None and last is not None and not game.changed(last, now):
                    settled = dt; break
                last = now
            log.append({'react': str(args[2]) if len(args) > 2 else '', 'changed': round(first, 2) if first else None,
                        'settled': round(settled, 2) if settled else None, 'looks': looks})
            continue
        elif kind == 'ptype':    # ["ptype", "text"]: posted characters, no focus needed
            game.post_text(str(args[0])[:80])
        elif kind == 'key':
            game.press(str(args[0]), args[1] if len(args) > 1 else 1)
        elif kind == 'procs':       # ["procs"]: running bridges (to catch duplicates)
            out = subprocess.run(['powershell', '-NoProfile', '-Command',
                                  "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*e7_bridge.py*' } | "
                                  "ForEach-Object { \"$($_.ProcessId) $($_.CommandLine)\" }"], capture_output=True, text=True, timeout=30)
            log.append({'me': os.getpid(), 'bridges': [x for x in out.stdout.splitlines() if x.strip()]})
            continue
        elif kind == 'restarthelper':   # ["restarthelper"] or ["restarthelper", "clean"]: stop the planner helper and start it again
            # The old helper's console window is closed with it, and the planner window already open is reused, so a
            # restart never leaves a window behind. "clean" also closes every planner window and opens one fresh.
            clean = bool(args) and args[0] == 'clean'
            ps = ("$all = Get-CimInstance Win32_Process; "
                  "$all | Where-Object { $_.Name -eq 'cmd.exe' -and $_.CommandLine -like '*Start E7 planner.bat*' } | "
                  "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; "
                  + ("$all | Where-Object { $_.Name -eq 'msedge.exe' -and $_.CommandLine -like '*--app=http://127.0.0.1:*' -and $_.CommandLine -like '*E7 Gear Planner*window*' } | "
                     "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; " if clean else "")
                  + "$all | Where-Object { $_.CommandLine -like '*planner_helper.py*' -and $_.Name -ne 'powershell.exe' } | "
                  "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; \"$($_.ProcessId)\" }")
            out = subprocess.run(['powershell', '-NoProfile', '-Command', ps], capture_output=True, text=True, timeout=30)
            time.sleep(1.5)
            bat = os.path.join(os.path.dirname(HERE), 'Start E7 planner.bat')
            if not os.path.exists(bat):                     # the start file sits above the app folder
                bat = os.path.join(os.path.dirname(os.path.dirname(HERE)), 'Start E7 planner.bat')
            if not clean:                                   # tells the start file not to open another planner window
                with open(os.path.join(HERE, 'restart.flag'), 'w') as f:
                    f.write('1')
            subprocess.Popen(['explorer.exe', bat])      # explorer starts it as the normal user, not admin
            log.append({'stopped': [x for x in out.stdout.split() if x.strip()], 'started': bat, 'clean': clean})
            continue
        elif kind == 'pyinfo':      # ["pyinfo"]: which Python and libraries the bridge has
            info = {'python': sys.version.split()[0], 'exe': sys.executable}
            for mod in ('numpy', 'PIL'):
                try:
                    m = __import__(mod); info[mod] = getattr(m, '__version__', 'yes')
                except ImportError:
                    info[mod] = None
            log.append(info)
            continue
        elif kind == 'nav':         # ["nav", "where" | "lobby" | "heroes" | "inventory"]
            nav = Nav(game)
            if game.ocr is None:
                game.ocr = Ocr()
            if args and args[0] != 'where':
                nav.to(str(args[0]))
            log.append({'nav': args[0] if args else 'where', 'screen': nav.screen(), 'title': nav.title})
            continue
        elif kind == 'stats':       # ["stats"]: the hero page stat column
            log.append({'stats': read_stat_panel(game)})
            continue
        elif kind == 'window':      # ["window"]: report size and style
            log.append(json.dumps(window_info(game.hwnd)))
            continue
        elif kind == 'resizable':   # ["resizable"]: add a sizing border
            log.append('changed' if make_resizable(game.hwnd) else 'already resizable')
            continue
        elif kind == 'size':        # ["size", client_w, client_h]
            set_client_size(game.hwnd, int(args[0]), int(args[1])); time.sleep(.5); game.refresh()
            log.append(json.dumps(window_info(game.hwnd)))
            continue
        elif kind == 'ocr':   # ["ocr", x0, y0, x1, y1, zoom, threshold, raw, invert]
            box = tuple(int(v) for v in args[:4])
            if len(args) > 6 and args[6]:   # raw: one exact attempt, no fallback
                if game.ocr is None:
                    game.ocr = Ocr()
                b = game.box(box)
                words = game.ocr.words(Frame(game.hwnd), b, int(args[4]), int(args[5]),
                                       invert=bool(args[7]) if len(args) > 7 else False)
            else:
                words = game.read(box, int(args[4]) if len(args) > 4 and args[4] else None,
                                  int(args[5]) if len(args) > 5 else 150)
            log.append({'ocr': box, 'words': [[w0[0]] + [int(v) for v in w0[1:]] for w0 in words],
                        'tokens': tokens(words)})
            continue
        elif kind != 'shot':  # every command ends with a screenshot anyway
            raise Stop(f'Unknown action: {kind}')
        log.append(' '.join(str(v) for v in action))
    return log


def write_result(data):
    _write_atomic(RESULT, json.dumps(data).encode('utf-8'))


BEAT = {'game': False, 'busy': False}


def heartbeat(game_ok, busy=False):
    BEAT['game'], BEAT['busy'] = game_ok, busy
    _beat()


def _beat():
    game_ok, busy = BEAT['game'], BEAT['busy']
    try:
        _write_atomic(os.path.join(HERE, 'status.json'), json.dumps(
            {'time': int(time.time() * 1000), 'version': 3, 'game': game_ok, 'busy': busy}).encode())
    except OSError:
        pass


def no_quick_edit():
    """Clicking in a console with QuickEdit on pauses the program; switch it off for this window."""
    try:
        handle = kernel.GetStdHandle(-10)
        mode = w.DWORD()
        if kernel.GetConsoleMode(handle, ctypes.byref(mode)):
            kernel.SetConsoleMode(handle, (mode.value & ~0x0040) | 0x0080)   # clear QUICK_EDIT, keep EXTENDED_FLAGS
    except Exception:
        pass


RELOAD_CODE, ALREADY_CODE = 3, 2
_MUTEX = None


def single_instance():
    """Only one bridge may run: two would both act on every command."""
    global _MUTEX
    kernel = ctypes.windll.kernel32
    kernel.CreateMutexW.restype = w.HANDLE
    for _ in range(25):                 # a bridge that is reloading may still be closing
        _MUTEX = kernel.CreateMutexW(None, False, 'Local\\E7GearPlannerBridge')
        if kernel.GetLastError() != 183:   # ERROR_ALREADY_EXISTS
            return True
        kernel.CloseHandle(_MUTEX); _MUTEX = None
        time.sleep(.2)
    return False


def main():
    install_timers()
    if os.name != 'nt':
        sys.exit('This bridge runs on Windows only.')
    no_quick_edit()
    if not ctypes.windll.shell32.IsUserAnAdmin():
        sys.exit('Run this from an administrator terminal: the game runs elevated.')
    if not single_instance():
        print('Another E7 bridge is already running, so this one is closing. Use that one, or close it and start again.', flush=True)
        sys.exit(ALREADY_CODE)
    dpi_aware()
    for path in (CMD, STOP_FLAG):
        if os.path.exists(path):
            os.remove(path)
    waited = False
    while True:      # wait for the game instead of giving up
        try:
            game = Game()
            shot = game.shot()
            break
        except Stop as error:
            if not waited:
                print(f'{error} Waiting for Epic Seven...', flush=True)
                waited = True
            heartbeat(False)
            time.sleep(3)
    write_result({'id': 0, 'ok': True, 'ready': True, 'version': 3, 'client': list(game.size), 'shot': shot})
    print(('Background input: your mouse and keyboard stay free (keep the pointer off the game window). '
           'Press F8 to stop a run.') if BACKGROUND else 'Mouse mode: move the mouse to stop a run.', flush=True)
    print(f'Bridge v3 ready. Game window {game.size[0]} x {game.size[1]}. '
          f'Screenshots: {"JPEG" if Image else "PNG (pip install pillow for JPEG)"}. '
          'Move the mouse to stop a run; Ctrl+C to quit.', flush=True)
    last, beat = 0, 0

    def keep_beating():                     # runs and clicks can take minutes; the helper must still see us
        while True:
            time.sleep(1)
            _beat()
    threading.Thread(target=keep_beating, daemon=True).start()
    try:
        while True:
            time.sleep(.2)
            if time.time() - beat > 1:
                heartbeat(True); beat = time.time()
            try:
                with open(CMD, encoding='utf-8') as handle:
                    command = json.load(handle)
                ident = command['id']
            except (OSError, ValueError, KeyError, TypeError):
                continue
            if ident == last:
                continue
            last = ident
            print(f'Command {ident}', flush=True)
            if command.get('reload'):
                # Restart with the newest e7_bridge.py on disk (stays elevated).
                write_result({'id': ident, 'ok': True, 'reloading': True})
                print('Reloading the bridge...', flush=True)
                if game.ocr:
                    game.ocr.close()
                # Exit with RELOAD_CODE: "Start bridge.bat" restarts it at once with the new file. (os.execv on
                # Windows starts a second process instead of replacing this one, which left extra bridges running.)
                sys.exit(RELOAD_CODE)
            home = cursor()
            game.expected = None
            result = {'id': ident, 'ok': True}
            try:
                game.refresh()
                result['client'] = list(game.size)
                if 'plan' in command or 'equip' in command:
                    heartbeat(True, True)
                    result.update(run_plan(game, command.get('equip') or command['plan'], ident, bool(command.get('dry'))))
                elif 'scanhero' in command or 'invscan' in command:
                    heartbeat(True, True)
                    game.watch_locks = False                   # scans only look; the button guard stays on
                    try:
                        result.update(run_scan(game, command['scanhero'], ident) if 'scanhero' in command
                                      else run_invscan(game, command['invscan'], ident))
                    finally:
                        game.watch_locks = True
                else:
                    result['log'] = run_actions(game, command.get('actions', []))
            except Stop as error:
                result.update(ok=False, error=str(error))
                print('  stopped: ' + str(error), flush=True)
            except (IndexError, ValueError, TypeError, KeyError) as error:
                result.update(ok=False, error=f'Bad command: {error!r}')
            except Exception as error:   # a bug in a run must not close the bridge
                import traceback
                traceback.print_exc()
                where = ' <- '.join(f'{f.name}:{f.lineno}' for f in reversed(traceback.extract_tb(error.__traceback__)[-4:]))
                result.update(ok=False, error=f'Internal error: {error!r} at {where}')
            finally:
                if game.expected is not None and cursor() == game.expected:
                    user.SetCursorPos(*home)  # give the pointer back
                game.expected = None
            try:
                time.sleep(.3)
                result['shot'] = game.shot()
            except Stop as error:
                result['shot_error'] = str(error)
            write_result(result)
            if 'plan' in command or 'equip' in command or 'scanhero' in command or 'invscan' in command:      # tell the planner the run is over
                try:
                    with open(PROGRESS, encoding='utf-8') as f:
                        progress = json.load(f)
                except (OSError, ValueError):
                    progress = {'id': ident, 'slots': []}
                progress.update(done=True, ok=result['ok'], error=result.get('error'), stats=result.get('stats'))
                if result.get('slots'):
                    progress['slots'] = result['slots']
                if result.get('scan'):
                    progress['scan'] = result['scan']
                if result.get('invscan'):
                    progress['invscan'] = result['invscan']
                _write_atomic(PROGRESS, json.dumps(progress).encode())
    finally:
        if game.ocr:
            game.ocr.close()


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        print('Bridge stopped.')
