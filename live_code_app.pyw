#!/usr/bin/env python3
# /// script
# requires-python = ">=3.9"
# dependencies = []
# ///
"""Live Code 실행 창. 폴더를 고르고 버튼으로 공유를 켜고 끈다.

실행:
    Windows: start_live_code.bat 더블클릭
    mac:     start_live_code.command 더블클릭
    또는  uv run --no-project live_code_app.pyw [폴더] [--start]

같은 폴더의 live_code.py를 따로 띄워서 쓴다. 공유 중에 창을 닫으면 창만 숨고 공유는 계속된다
(Windows는 알림 영역 아이콘, mac은 Dock 아이콘으로 다시 연다).
표준 라이브러리만 쓴다(QR 코드도 여기서 직접 만든다).
"""
import argparse
import base64
import glob
import json
import os
import queue
import re
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import webbrowser
import zlib
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, font as tkfont, messagebox, ttk

HERE = Path(__file__).resolve().parent
SERVER = HERE / "live_code.py"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
CONF = (Path(os.environ.get("APPDATA") or Path.home() / ".config") / "live_code" / "settings.json")
MAX_RECENT = 8
ICON = CONF.parent / "live_code.ico"
ICON_PNG = CONF.parent / "live_code.png"
WIN, MAC = sys.platform == "win32", sys.platform == "darwin"
MONO = "Consolas" if WIN else "Menlo" if MAC else "DejaVu Sans Mono"      # 주소를 적는 고정폭 글꼴
OK, BAD, MUTED, WARN = "#1a7f37", "#c62828", "#6b7280", "#9a6700"


# ---------------------------------------------------------------- QR 코드

# 버전 1~9, 오류 정정 수준 M: (블록당 오류 정정 바이트, [(블록 수, 블록당 데이터 바이트), ...])
QR_BLOCKS = {1: (10, [(1, 16)]), 2: (16, [(1, 28)]), 3: (26, [(1, 44)]), 4: (18, [(2, 32)]),
             5: (24, [(2, 43)]), 6: (16, [(4, 27)]), 7: (18, [(4, 31)]),
             8: (22, [(2, 38), (2, 39)]), 9: (22, [(3, 36), (2, 37)])}
QR_ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34],
            7: [6, 22, 38], 8: [6, 24, 42], 9: [6, 26, 46]}
GF_EXP, GF_LOG = [0] * 512, [0] * 256
_x = 1
for _i in range(255):
    GF_EXP[_i], GF_LOG[_x] = _x, _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    GF_EXP[_i] = GF_EXP[_i - 255]


def rs_remainder(data, n):
    """리드-솔로몬 오류 정정 바이트 n개."""
    gen = [1]
    for i in range(n):
        nxt = [0] * (len(gen) + 1)
        for j, g in enumerate(gen):
            nxt[j] ^= g
            if g:
                nxt[j + 1] ^= GF_EXP[GF_LOG[g] + i]
        gen = nxt
    rem = [0] * n
    for b in data:
        factor = b ^ rem[0]
        rem = rem[1:] + [0]
        if factor:
            for j in range(n):
                if gen[j + 1]:
                    rem[j] ^= GF_EXP[GF_LOG[gen[j + 1]] + GF_LOG[factor]]
    return rem


def qr_matrix(text: str):
    """text를 담은 QR 코드를 True(검정)/False 2차원 목록으로 돌려준다. 너무 길면 None."""
    data = text.encode("utf-8")
    ver = next((v for v, (_, groups) in QR_BLOCKS.items()
                if 4 + 8 + 8 * len(data) <= 8 * sum(n * k for n, k in groups)), None)
    if ver is None:
        return None
    ec_len, groups = QR_BLOCKS[ver]
    total = sum(n * k for n, k in groups)
    bits = [0, 1, 0, 0] + [(len(data) >> i) & 1 for i in range(7, -1, -1)]
    for b in data:
        bits += [(b >> i) & 1 for i in range(7, -1, -1)]
    bits += [0] * min(4, total * 8 - len(bits))
    bits += [0] * (-len(bits) % 8)
    words = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    words += [(0xEC, 0x11)[i % 2] for i in range(total - len(words))]
    blocks, pos = [], 0
    for n, k in groups:
        for _ in range(n):
            blocks.append(words[pos:pos + k])
            pos += k
    ecs = [rs_remainder(b, ec_len) for b in blocks]
    stream = [b[i] for i in range(max(map(len, blocks))) for b in blocks if i < len(b)]
    stream += [e[i] for i in range(ec_len) for e in ecs]

    size = 17 + 4 * ver
    m = [[False] * size for _ in range(size)]
    fn = [[False] * size for _ in range(size)]      # 데이터가 들어가지 않는 자리

    def put(x, y, dark):
        m[y][x], fn[y][x] = bool(dark), True

    for i in range(size):                            # 타이밍 패턴
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):          # 위치 찾기 패턴
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                x, y = cx + dx, cy + dy
                if 0 <= x < size and 0 <= y < size:
                    put(x, y, max(abs(dx), abs(dy)) not in (2, 4))
    al = QR_ALIGN[ver]
    for i, cy in enumerate(al):                      # 정렬 패턴
        for j, cx in enumerate(al):
            if (i, j) in ((0, 0), (0, len(al) - 1), (len(al) - 1, 0)):
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    put(cx + dx, cy + dy, max(abs(dx), abs(dy)) != 1)

    def put_format(mask):
        d = mask                                     # 수준 M의 표시 비트는 00
        rem = d
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        f = ((d << 10) | rem) ^ 0x5412
        bit = lambda i: (f >> i) & 1
        for i in range(6):
            put(8, i, bit(i))
        put(8, 7, bit(6))
        put(8, 8, bit(7))
        put(7, 8, bit(8))
        for i in range(9, 15):
            put(14 - i, 8, bit(i))
        for i in range(8):
            put(size - 1 - i, 8, bit(i))
        for i in range(8, 15):
            put(8, size - 15 + i, bit(i))
        put(8, size - 8, True)

    put_format(0)                                    # 자리만 먼저 잡아 둔다
    if ver >= 7:
        rem = ver
        for _ in range(12):
            rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
        v = (ver << 12) | rem
        for i in range(18):
            a, b = size - 11 + i % 3, i // 3
            put(a, b, (v >> i) & 1)
            put(b, a, (v >> i) & 1)

    i, right = 0, size - 1                           # 오른쪽 아래부터 지그재그로 채운다
    while right >= 1:
        if right == 6:
            right = 5
        for vert in range(size):
            for j in range(2):
                x = right - j
                y = size - 1 - vert if ((right + 1) & 2) == 0 else vert
                if not fn[y][x] and i < len(stream) * 8:
                    m[y][x] = bool((stream[i >> 3] >> (7 - (i & 7))) & 1)
                    i += 1
        right -= 2

    masks = [lambda x, y: (x + y) % 2 == 0, lambda x, y: y % 2 == 0, lambda x, y: x % 3 == 0,
             lambda x, y: (x + y) % 3 == 0, lambda x, y: (x // 3 + y // 2) % 2 == 0,
             lambda x, y: x * y % 2 + x * y % 3 == 0, lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
             lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0]

    def apply(k):
        for y in range(size):
            for x in range(size):
                if not fn[y][x] and masks[k](x, y):
                    m[y][x] = not m[y][x]

    def penalty():
        p = 0
        for rows in (m, list(zip(*m))):              # 같은 색이 길게 이어진 줄
            for row in rows:
                run = 1
                for a, b in zip(row, row[1:]):
                    run = run + 1 if a == b else 1
                    if run == 5:
                        p += 3
                    elif run > 5:
                        p += 1
        for y in range(size - 1):                    # 2x2 덩어리
            for x in range(size - 1):
                if m[y][x] == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1]:
                    p += 3
        dark = sum(map(sum, m))
        return p + 10 * (abs(dark * 20 - size * size * 10) // (size * size))

    best, best_p = 0, None
    for k in range(8):
        apply(k)
        put_format(k)
        p = penalty()
        if best_p is None or p < best_p:
            best, best_p = k, p
        apply(k)                                     # 같은 마스크를 다시 걸면 원래대로 돌아간다
    apply(best)
    put_format(best)
    return m


def draw_qr(canvas: tk.Canvas, text: str, px: int):
    canvas.delete("all")
    canvas.configure(width=px, height=px)
    m = qr_matrix(text) if text else None
    if not m:
        return
    n = len(m)
    cell = max(1, px // (n + 8))
    off = (px - cell * n) // 2
    canvas.create_rectangle(0, 0, px, px, fill="#fff", outline="")
    for y, row in enumerate(m):
        x = 0
        while x < n:                                 # 가로로 이어진 검정 칸은 한 번에 그린다
            if row[x]:
                x2 = x
                while x2 < n and row[x2]:
                    x2 += 1
                canvas.create_rectangle(off + x * cell, off + y * cell, off + x2 * cell, off + (y + 1) * cell,
                                        fill="#000", outline="")
                x = x2
            else:
                x += 1


# ---------------------------------------------------------------- 설정, 도우미

def load_conf():
    try:
        c = json.loads(CONF.read_text(encoding="utf-8-sig"))
        return c if isinstance(c, dict) else {}
    except (OSError, ValueError):
        return {}


def save_conf(c):
    try:
        CONF.parent.mkdir(parents=True, exist_ok=True)
        CONF.write_text(json.dumps(c, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def port_free(port: int) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        s.bind(("0.0.0.0", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def kill(proc):
    if proc and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            try:
                proc.kill()
            except OSError:
                pass


# ---------------------------------------------------------------- 아이콘, 바로가기, 알림 영역

def icon_rows(size: int):
    """파란 둥근 사각형에 흰 < > 를 그린 아이콘. 위에서부터 줄마다 (r, g, b, a) 목록으로 돌려준다."""
    def seg(u, v, ax, ay, bx, by):
        dx, dy = bx - ax, by - ay
        t = max(0.0, min(1.0, ((u - ax) * dx + (v - ay) * dy) / (dx * dx + dy * dy)))
        return ((u - ax - t * dx) ** 2 + (v - ay - t * dy) ** 2) ** 0.5

    def pixel(u, v):
        r = 0.22
        dx, dy = max(abs(u - 0.5) - (0.5 - r), 0), max(abs(v - 0.5) - (0.5 - r), 0)
        if dx * dx + dy * dy > r * r:
            return 0, 0, 0, 0
        d = min(seg(u, v, .42, .30, .24, .50), seg(u, v, .24, .50, .42, .70),
                seg(u, v, .58, .30, .76, .50), seg(u, v, .76, .50, .58, .70))
        return (255, 255, 255, 255) if d < 0.055 else (37, 99, 235, 255)

    rows = []
    for y in range(size):
        row = []
        for x in range(size):
            acc = [0, 0, 0, 0]
            for sy in range(3):
                for sx in range(3):
                    r, g, b, a = pixel((x + (sx + .5) / 3) / size, (y + (sy + .5) / 3) / size)
                    acc[0] += r * a
                    acc[1] += g * a
                    acc[2] += b * a
                    acc[3] += a
            a = acc[3]
            row.append((acc[0] // a, acc[1] // a, acc[2] // a, a // 9) if a else (0, 0, 0, 0))
        rows.append(row)
    return rows


def make_icon(path: Path):
    """Windows용 아이콘 파일(.ico)을 만든다."""
    images = []
    for size in (16, 24, 32, 48, 64):
        xor = bytearray()
        for row in reversed(icon_rows(size)):        # 비트맵은 아래 줄부터 적는다
            for r, g, b, a in row:
                xor += bytes((b, g, r, a))
        mask = bytes(((size + 31) // 32) * 4) * size
        images.append((size, struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, len(xor) + len(mask), 0, 0, 0, 0)
                       + bytes(xor) + mask))
    out, offset = struct.pack("<HHH", 0, 1, len(images)), 6 + 16 * len(images)
    for size, dib in images:
        out += struct.pack("<BBBBHHII", size, size, 0, 0, 1, 32, len(dib), offset)
        offset += len(dib)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(out + b"".join(dib for _, dib in images))


def make_png(path: Path, size: int = 256):
    """mac·리눅스 창 아이콘으로 쓸 PNG 파일을 만든다(.ico는 Windows에서만 읽힌다)."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    raw = b"".join(b"\x00" + bytes(v for px in row for v in px) for row in icon_rows(size))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def make_shortcut():
    """바탕화면에 'Live Code' 바로가기를 만든다. 성공하면 만든 경로를 돌려준다."""
    if not WIN:
        return None
    script = HERE / "live_code_app.pyw"
    uvw = shutil.which("uvw")
    if uvw:
        target, args = uvw, f'run --no-project "{script}"'
    else:
        target, args = sys.executable, f'"{script}"'
    q = lambda s: "'" + str(s).replace("'", "''") + "'"
    ps = ("$p=Join-Path ([Environment]::GetFolderPath('Desktop')) 'Live Code.lnk';"
          "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($p);"
          f"$s.TargetPath={q(target)};$s.Arguments={q(args)};$s.WorkingDirectory={q(HERE)};"
          f"$s.IconLocation={q(ICON)};$s.Description='Live Code';$s.Save();[Console]::Out.Write($p)")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
                           capture_output=True, timeout=30, creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return None
    out = r.stdout.decode("mbcs", "replace").strip()
    return out if r.returncode == 0 and out else None


class Tray:
    """작업 표시줄 알림 영역 아이콘(윈도우 전용). 자기 스레드에서 메시지를 받아 emit으로 알린다."""

    def __init__(self, ico, tip, emit):
        self.ico, self.tip, self.emit = str(ico), tip, emit
        self.ok, self.hwnd = False, None
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()
        self.ready.wait(3)

    def run(self):
        try:
            self.loop()
        except Exception:        # 아이콘이 없어도 창은 그대로 쓸 수 있어야 한다
            self.ok = False
        finally:
            self.ready.set()

    def loop(self):
        import ctypes
        from ctypes import wintypes as wt
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        s32 = ctypes.WinDLL("shell32", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        LRESULT = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

        class WNDCLASS(ctypes.Structure):
            _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                        ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                        ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
                        ("lpszClassName", wt.LPCWSTR)]

        class NID(ctypes.Structure):
            _fields_ = [("cbSize", wt.DWORD), ("hWnd", wt.HWND), ("uID", wt.UINT), ("uFlags", wt.UINT),
                        ("uCallbackMessage", wt.UINT), ("hIcon", wt.HICON), ("szTip", wt.WCHAR * 128),
                        ("dwState", wt.DWORD), ("dwStateMask", wt.DWORD), ("szInfo", wt.WCHAR * 256),
                        ("uVersion", wt.UINT), ("szInfoTitle", wt.WCHAR * 64), ("dwInfoFlags", wt.DWORD),
                        ("guidItem", ctypes.c_byte * 16), ("hBalloonIcon", wt.HICON)]

        def sig(fn, res, *args):
            fn.restype, fn.argtypes = res, list(args)

        sig(u32.DefWindowProcW, LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
        sig(u32.RegisterClassW, wt.ATOM, ctypes.POINTER(WNDCLASS))
        sig(u32.CreateWindowExW, wt.HWND, wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID)
        sig(u32.LoadImageW, wt.HANDLE, wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT)
        sig(u32.PostMessageW, wt.BOOL, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
        sig(u32.GetMessageW, ctypes.c_int, ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT)
        sig(u32.TranslateMessage, wt.BOOL, ctypes.POINTER(wt.MSG))
        sig(u32.DispatchMessageW, LRESULT, ctypes.POINTER(wt.MSG))
        sig(u32.CreatePopupMenu, wt.HMENU)
        sig(u32.AppendMenuW, wt.BOOL, wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR)
        sig(u32.TrackPopupMenu, ctypes.c_int, wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wt.HWND, wt.LPVOID)
        sig(u32.DestroyMenu, wt.BOOL, wt.HMENU)
        sig(u32.GetCursorPos, wt.BOOL, ctypes.POINTER(wt.POINT))
        sig(u32.SetForegroundWindow, wt.BOOL, wt.HWND)
        sig(u32.PostQuitMessage, None, ctypes.c_int)
        sig(k32.GetModuleHandleW, wt.HMODULE, wt.LPCWSTR)
        sig(s32.Shell_NotifyIconW, wt.BOOL, wt.DWORD, ctypes.POINTER(NID))
        WM_TRAY, nid = 0x8001, NID()

        def proc(hwnd, msg, wp, lp):
            if msg == WM_TRAY:
                ev = lp & 0xFFFF
                if ev in (0x202, 0x203):                 # 왼쪽 클릭, 더블클릭
                    self.emit("open")
                elif ev == 0x205:                        # 오른쪽 클릭
                    menu, pt = u32.CreatePopupMenu(), wt.POINT()
                    u32.AppendMenuW(menu, 0, 1, "창 열기")
                    u32.AppendMenuW(menu, 0x800, 0, None)
                    u32.AppendMenuW(menu, 0, 2, "끝내기")
                    u32.GetCursorPos(ctypes.byref(pt))
                    u32.SetForegroundWindow(hwnd)
                    cmd = u32.TrackPopupMenu(menu, 0x182, pt.x, pt.y, 0, hwnd, None)
                    u32.DestroyMenu(menu)
                    if cmd in (1, 2):
                        self.emit("open" if cmd == 1 else "quit")
                return 0
            if msg == 0x0002:                            # WM_DESTROY
                s32.Shell_NotifyIconW(2, ctypes.byref(nid))
                u32.PostQuitMessage(0)
                return 0
            return u32.DefWindowProcW(hwnd, msg, wp, lp)

        self._proc = WNDPROC(proc)                       # 지워지지 않게 잡아 둔다
        hinst = k32.GetModuleHandleW(None)
        wc = WNDCLASS()
        wc.lpfnWndProc, wc.hInstance, wc.lpszClassName = self._proc, hinst, "LiveCodeTray"
        u32.RegisterClassW(ctypes.byref(wc))
        self.hwnd = u32.CreateWindowExW(0, "LiveCodeTray", "Live Code", 0, 0, 0, 0, 0, None, None, hinst, None)
        if not self.hwnd:
            return
        nid.cbSize, nid.hWnd, nid.uID, nid.uFlags, nid.uCallbackMessage = ctypes.sizeof(NID), self.hwnd, 1, 7, WM_TRAY
        nid.hIcon = u32.LoadImageW(None, self.ico, 1, 0, 0, 0x50)
        nid.szTip = self.tip
        self._nid, self._s32, self._u32 = nid, s32, u32
        self.ok = bool(s32.Shell_NotifyIconW(0, ctypes.byref(nid)))
        self.ready.set()
        msg = wt.MSG()
        while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            u32.TranslateMessage(ctypes.byref(msg))
            u32.DispatchMessageW(ctypes.byref(msg))

    def notify(self, title, text):
        if not self.ok:
            return
        import ctypes
        n = self._nid
        n.uFlags, n.szInfoTitle, n.szInfo, n.dwInfoFlags = 7 | 0x10, title, text, 1
        self._s32.Shell_NotifyIconW(1, ctypes.byref(n))
        n.uFlags = 7

    def stop(self):
        if self.hwnd:
            self._u32.PostMessageW(self.hwnd, 0x0010, 0, 0)      # WM_CLOSE
            self.thread.join(1.5)


# ---------------------------------------------------------------- 창

class App:
    def __init__(self, root: tk.Tk, folder: str, autostart: bool):
        self.root = root
        self.conf = load_conf()
        self.q = queue.Queue()
        self.proc = self.tunnel = None
        self.port = None
        self.lan = self.ext = ""
        self.ready = self.paused = self.moved = False
        self.alive = True
        self.token = ""
        self.names_shown = None
        self.tray = None
        self.told = False        # 알림 영역으로 숨는다는 안내를 한 번만 한다
        try:
            if WIN:
                if not ICON.is_file():
                    make_icon(ICON)
                root.iconbitmap(str(ICON))
                self.tray = Tray(ICON, "Live Code", lambda ev: self.q.put(("tray", None, ev)))
            else:
                if not ICON_PNG.is_file():
                    make_png(ICON_PNG)
                self.icon_img = tk.PhotoImage(data=base64.b64encode(ICON_PNG.read_bytes()))    # 지워지지 않게 잡아 둔다
                root.iconphoto(True, self.icon_img)
        except (OSError, tk.TclError):
            pass
        if MAC:
            # 창을 숨긴 뒤 Dock 아이콘을 누르면 다시 열고, Cmd+Q는 서버까지 멈추고 끝낸다
            try:
                root.createcommand("tk::mac::ReopenApplication", self.show)
                root.createcommand("tk::mac::Quit", self.quit)
            except tk.TclError:
                pass
        self.scale = root.winfo_fpixels("1i") / 96
        self.build(folder)
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(100, self.pump)
        threading.Thread(target=self.poll_loop, daemon=True).start()
        self.refresh()
        if autostart:
            root.after(200, self.start)
        if MAC:
            root.after(100, self.show)      # 터미널에서 띄우면 창이 뒤에 깔린 채 열린다

    # ---- 화면
    def build(self, folder):
        root, s = self.root, self.scale
        root.title("Live Code")
        root.minsize(int(440 * s), int(300 * s))
        base = tkfont.nametofont("TkDefaultFont")
        base.configure(size=10)
        fam = base.actual("family")
        self.f_title = tkfont.Font(family=fam, size=16, weight="bold")
        self.f_url = tkfont.Font(family=MONO, size=15, weight="bold")
        st = ttk.Style()
        st.configure("Main.TButton", font=(fam, 11, "bold"), padding=(14, 7))
        st.configure("Muted.TLabel", foreground=MUTED)
        pad = int(18 * s)
        f = ttk.Frame(root, padding=pad)
        f.pack(fill="both", expand=True)
        f.columnconfigure(0, weight=1)

        ttk.Label(f, text="Live Code", font=self.f_title).grid(row=0, column=0, sticky="w")
        ttk.Label(f, text="저장한 코드를 학생 화면에 실시간으로 보여줍니다", style="Muted.TLabel").grid(
            row=1, column=0, sticky="w", pady=(0, 14))

        ttk.Label(f, text="공유할 폴더").grid(row=2, column=0, sticky="w")
        row = ttk.Frame(f)
        row.grid(row=3, column=0, sticky="ew", pady=(4, 10))
        row.columnconfigure(0, weight=1)
        recent = [p for p in self.conf.get("recent", []) if isinstance(p, str)]
        self.folder = tk.StringVar(value=folder or (recent[0] if recent else ""))
        self.combo = ttk.Combobox(row, textvariable=self.folder, values=recent)
        self.combo.grid(row=0, column=0, sticky="ew")
        self.browse_btn = ttk.Button(row, text="찾아보기…", command=self.browse)
        self.browse_btn.grid(row=0, column=1, padx=(6, 0))

        row = ttk.Frame(f)
        row.grid(row=4, column=0, sticky="ew")
        row.columnconfigure(2, weight=1)
        self.pause_btn = ttk.Button(row, text="잠깐 멈춤", command=self.toggle_pause)
        ttk.Label(row, text="포트").grid(row=0, column=0)
        self.port_var = tk.StringVar(value=str(self.conf.get("port", 8000)))
        self.port_box = ttk.Spinbox(row, from_=1024, to=65535, textvariable=self.port_var, width=7)
        self.port_box.grid(row=0, column=1, padx=(8, 0))
        self.main_btn = ttk.Button(row, text="공유 시작", style="Main.TButton", command=self.toggle)
        self.main_btn.grid(row=0, column=4)

        self.status = ttk.Label(f, text="", wraplength=int(400 * s), justify="left")
        self.status.grid(row=5, column=0, sticky="w", pady=(12, 0))

        # 공유 중일 때만 보이는 부분
        self.live = ttk.Frame(f)
        self.live.columnconfigure(0, weight=1)
        ttk.Separator(self.live).grid(row=0, column=0, sticky="ew", pady=(12, 12))
        self.which = tk.StringVar(value="lan")
        self.pick = ttk.Frame(self.live)
        ttk.Radiobutton(self.pick, text="같은 Wi-Fi 주소", value="lan", variable=self.which,
                        command=self.refresh).pack(side="left")
        ttk.Radiobutton(self.pick, text="외부 주소", value="ext", variable=self.which,
                        command=self.refresh).pack(side="left", padx=(14, 0))
        self.url_var = tk.StringVar()
        bg = ttk.Style().lookup("TFrame", "background") or root.cget("bg")
        self.url_box = tk.Entry(self.live, textvariable=self.url_var, font=self.f_url, justify="center",
                                relief="flat", bd=0, state="readonly", readonlybackground=bg,
                                highlightthickness=0)
        self.url_box.grid(row=2, column=0, sticky="ew", pady=(2, 10))
        self.qr = tk.Canvas(self.live, highlightthickness=0, bg=bg, cursor="hand2")
        self.qr.grid(row=3, column=0)
        self.qr.bind("<Button-1>", lambda e: self.big())
        row = ttk.Frame(self.live)
        row.grid(row=4, column=0, pady=(12, 0))
        self.copy_btn = ttk.Button(row, text="주소 복사", command=self.copy)
        self.copy_btn.pack(side="left")
        ttk.Button(row, text="브라우저로 열기", command=self.open_browser).pack(side="left", padx=6)
        ttk.Button(row, text="크게 보기", command=self.big).pack(side="left")
        self.info = ttk.Label(self.live, text="", style="Muted.TLabel", wraplength=int(400 * s), justify="center")
        self.info.grid(row=5, column=0, pady=(12, 0))
        self.names_box = ttk.Frame(self.live)
        self.names_box.columnconfigure(0, weight=1)
        self.names = tk.Listbox(self.names_box, height=4, activestyle="none", exportselection=False,
                                highlightthickness=0, relief="solid", bd=1)
        bar = ttk.Scrollbar(self.names_box, command=self.names.yview)
        self.names.configure(yscrollcommand=bar.set)
        self.names.grid(row=0, column=0, sticky="ew")
        bar.grid(row=0, column=1, sticky="ns")
        ttk.Separator(self.live).grid(row=7, column=0, sticky="ew", pady=(12, 10))
        row = ttk.Frame(self.live)
        row.grid(row=8, column=0, sticky="ew")
        row.columnconfigure(1, weight=1)
        self.tun_btn = ttk.Button(row, text="외부 주소 만들기", command=self.toggle_tunnel)
        self.tun_btn.grid(row=0, column=0)
        self.tun_msg = ttk.Label(row, text="", style="Muted.TLabel", wraplength=int(250 * s), justify="left")
        self.tun_msg.grid(row=0, column=1, sticky="w", padx=(10, 0))

        if WIN:
            foot = ttk.Frame(f)
            foot.grid(row=7, column=0, sticky="e", pady=(12, 0))
            ttk.Button(foot, text="바탕화면에 바로가기 만들기", command=self.shortcut).pack()
        self.combo.bind("<Return>", lambda e: self.toggle())

    def set_status(self, text, color=MUTED):
        self.status.configure(text=text, foreground=color)

    def url(self):
        return self.ext if self.ext and self.which.get() == "ext" else self.lan

    def refresh(self):
        """지금 상태에 맞게 화면을 다시 맞춘다."""
        running = self.proc is not None
        self.main_btn.configure(text="공유 중지" if running else "공유 시작")
        state = "disabled" if running else "normal"
        self.combo.configure(state=state)
        self.browse_btn.configure(state=state)
        self.port_box.configure(state=state)
        if running and self.ready:
            self.pause_btn.grid(row=0, column=3, padx=(0, 6))
            self.pause_btn.configure(text="다시 공유" if self.paused else "잠깐 멈춤")
        else:
            self.pause_btn.grid_remove()
        if running and self.ready:
            self.live.grid(row=6, column=0, sticky="ew")
            if self.ext:
                self.pick.grid(row=1, column=0, pady=(0, 6))
            else:
                self.pick.grid_remove()
                self.which.set("lan")
            self.url_var.set(self.url())
            draw_qr(self.qr, self.url(), int(210 * self.scale))
            has = shutil.which("cloudflared")
            if self.tunnel is None:
                self.tun_btn.configure(text="외부 주소 만들기", state="normal" if has else "disabled")
                if not has:
                    how = ("winget install Cloudflare.cloudflared" if WIN else "brew install cloudflared" if MAC
                           else "developers.cloudflare.com 의 설치 안내 참고")
                    self.tun_msg.configure(text="cloudflared를 설치하면 쓸 수 있습니다\n" + how)
                elif not self.tun_msg.cget("text"):
                    self.tun_msg.configure(text="다른 네트워크의 학생도 접속할 수 있게 합니다")
            else:
                self.tun_btn.configure(text="외부 주소 끄기", state="normal")
        else:
            self.live.grid_remove()
        if not running:
            if not self.status.cget("text"):
                self.set_status("폴더를 고르고 공유 시작을 누르세요")

    # ---- 동작
    def browse(self):
        cur = self.folder.get().strip()
        d = filedialog.askdirectory(parent=self.root, title="공유할 폴더 고르기",
                                    initialdir=cur if os.path.isdir(cur) else None)
        if d:
            self.folder.set(os.path.normpath(d))

    def toggle(self):
        if self.proc is None:
            self.start()
        else:
            self.stop()
            self.set_status("공유를 멈췄습니다")

    def start(self):
        if self.proc is not None:
            return
        folder = self.folder.get().strip().strip('"')
        if not folder or not os.path.isdir(folder):
            messagebox.showwarning("Live Code", "공유할 폴더를 골라 주세요.", parent=self.root)
            return
        folder = os.path.normpath(os.path.abspath(folder))
        try:
            want = int(self.port_var.get())
            if not 1024 <= want <= 65535:
                raise ValueError
        except ValueError:
            messagebox.showwarning("Live Code", "포트는 1024에서 65535 사이 숫자로 적어 주세요.", parent=self.root)
            return
        port = next((p for p in range(want, min(want + 20, 65536)) if port_free(p)), None)
        if port is None:
            messagebox.showerror("Live Code", f"{want}번부터 20개 포트가 모두 사용 중입니다. 다른 번호를 적어 주세요.",
                                 parent=self.root)
            return
        if not SERVER.is_file():
            messagebox.showerror("Live Code", f"live_code.py를 찾을 수 없습니다.\n{SERVER}", parent=self.root)
            return
        self.token = secrets.token_urlsafe(9)
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1", LIVE_CODE_ADMIN=self.token)
        try:
            self.proc = subprocess.Popen(
                [sys.executable, str(SERVER), folder, "--port", str(port)], cwd=str(HERE), env=env,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
        except OSError as e:
            messagebox.showerror("Live Code", f"서버를 시작하지 못했습니다.\n{e}", parent=self.root)
            return
        self.port, self.ready, self.lan, self.ext = port, False, "", ""
        self.moved, self.paused, self.names_shown = port != want, False, None
        threading.Thread(target=self.read_output, args=(self.proc, "server"), daemon=True).start()
        recent = [folder] + [p for p in self.conf.get("recent", []) if p != folder]
        self.conf.update(recent=recent[:MAX_RECENT], port=want)
        save_conf(self.conf)
        self.folder.set(folder)
        self.combo.configure(values=self.conf["recent"])
        self.tun_msg.configure(text="")
        self.set_status("시작하는 중…")
        self.refresh()

    def stop(self):
        kill(self.tunnel)
        kill(self.proc)
        self.proc = self.tunnel = None
        self.ready, self.ext, self.paused = False, "", False
        for p in glob.glob(os.path.join(tempfile.gettempdir(), "live_code_*.zip")):
            try:
                os.remove(p)     # 서버가 내려받기용으로 만들어 둔 임시 파일
            except OSError:
                pass
        self.set_status("")
        self.refresh()

    def toggle_tunnel(self):
        if self.tunnel is not None:
            kill(self.tunnel)
            self.tunnel, self.ext = None, ""
            self.tun_msg.configure(text="외부 주소를 껐습니다")
            return self.refresh()
        exe = shutil.which("cloudflared")
        if not exe or self.proc is None:
            return
        try:
            self.tunnel = subprocess.Popen(
                [exe, "tunnel", "--url", f"http://127.0.0.1:{self.port}", "--no-autoupdate"],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
        except OSError as e:
            self.tun_msg.configure(text=f"cloudflared를 실행하지 못했습니다: {e}")
            return
        threading.Thread(target=self.read_output, args=(self.tunnel, "tunnel"), daemon=True).start()
        self.tun_msg.configure(text="외부 주소를 만드는 중… (10초쯤 걸립니다)")
        self.refresh()

    def copy(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.url())
        self.copy_btn.configure(text="복사됨")
        self.root.after(1200, lambda: self.copy_btn.configure(text="주소 복사"))

    def open_browser(self):
        # 강사용 주소로 연다. 이 화면에서는 일시정지와 "여기 보세요"를 쓸 수 있다
        webbrowser.open(f"http://localhost:{self.port}/#admin={self.token}")

    def toggle_pause(self):
        """학생 화면을 지금 상태로 멈추거나 다시 흐르게 한다."""
        if self.proc is None:
            return
        want, port, token = not self.paused, self.port, self.token

        def send():
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/pause", data=json.dumps({"on": want}).encode(),
                headers={"X-Admin": token, "Content-Type": "application/json"}, method="POST")
            try:
                urllib.request.urlopen(req, timeout=2).close()
            except OSError:
                pass

        threading.Thread(target=send, daemon=True).start()

    def shortcut(self):
        path = make_shortcut()
        if path:
            messagebox.showinfo("Live Code", f"바탕화면에 바로가기를 만들었습니다.\n{path}", parent=self.root)
        else:
            messagebox.showerror("Live Code", "바로가기를 만들지 못했습니다.", parent=self.root)

    def show(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def big(self):
        """교실 화면에 띄워 둘 큰 QR."""
        if not self.url():
            return
        top = tk.Toplevel(self.root, bg="#fff")
        top.title("Live Code 접속 주소")
        try:
            if MAC:
                top.update()             # mac에서는 창이 화면에 뜬 뒤라야 최대화된다
            top.state("zoomed")
        except tk.TclError:
            top.geometry("1000x700")
        tk.Label(top, text="이 주소로 접속하세요", bg="#fff", fg="#444", font=(self.f_title.actual("family"), 22)).pack(pady=(30, 0))
        cv = tk.Canvas(top, bg="#fff", highlightthickness=0)
        cv.pack(expand=True)
        url = tk.Label(top, text=self.url(), bg="#fff", fg="#000", font=(MONO, 34, "bold"))
        url.pack(pady=(0, 40))

        def redraw(_=None):
            h, w = top.winfo_height(), top.winfo_width()
            url.configure(text=self.url(), wraplength=max(200, w - 80))
            draw_qr(cv, self.url(), max(160, min(w - 80, h - int(260 * self.scale))))

        top.bind("<Configure>", lambda e: redraw() if e.widget is top else None)
        top.bind("<Escape>", lambda e: top.destroy())
        top.after(50, redraw)
        top.focus_set()

    # ---- 뒤에서 도는 일
    def read_output(self, proc, kind):
        tail = []
        for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").rstrip()
            tail = (tail + [line])[-12:]
            if kind == "tunnel":
                found = re.search(r"https://[-a-z0-9]+\.trycloudflare\.com", line)
                if found:
                    self.q.put(("tunnel_url", proc, found.group(0)))
        proc.wait()
        self.q.put((kind + "_exit", proc, "\n".join(tail)))

    def poll_loop(self):
        while self.alive:
            proc, port = self.proc, self.port
            if proc is not None and proc.poll() is None:
                try:
                    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/status",
                                                 headers={"X-Admin": self.token})
                    with urllib.request.urlopen(req, timeout=1.5) as r:
                        self.q.put(("status", proc, json.loads(r.read().decode("utf-8"))))
                except (OSError, ValueError):
                    pass
            time.sleep(1.0 if self.ready else 0.25)

    def pump(self):
        if not self.alive:
            return
        try:
            while True:
                kind, proc, data = self.q.get_nowait()
                if kind == "tray":
                    if data == "open":
                        self.show()
                    else:
                        return self.quit()
                elif kind == "status" and proc is self.proc:
                    self.on_status(data)
                elif kind == "server_exit" and proc is self.proc:
                    self.stop()
                    self.show()
                    self.set_status("서버가 멈췄습니다.\n" + (data.strip().splitlines() or ["원인을 알 수 없습니다"])[-1], BAD)
                elif kind == "tunnel_url" and proc is self.tunnel:
                    self.ext = data
                    self.which.set("ext")
                    self.tun_msg.configure(text="주소를 아는 사람은 누구나 볼 수 있습니다")
                    self.refresh()
                elif kind == "tunnel_exit" and proc is self.tunnel:
                    self.tunnel, self.ext = None, ""
                    self.tun_msg.configure(text="외부 주소 연결이 끊겼습니다")
                    self.refresh()
        except queue.Empty:
            pass
        self.root.after(150, self.pump)

    def on_status(self, d):
        paused = bool(d.get("paused"))
        if not self.ready or paused != self.paused:
            self.ready, self.paused = True, paused
            self.lan = d.get("join") or f"http://localhost:{self.port}"
            note = f"  ({self.port_var.get()}번이 사용 중이라 {self.port}번으로 열었습니다)" if self.moved else ""
            if paused:
                self.set_status("Ⅱ 잠깐 멈춤. 학생 화면은 멈추기 전 상태 그대로입니다", WARN)
            else:
                self.set_status("● 공유 중" + note, OK)
            self.refresh()
        text = f"접속 {d.get('viewers', 0)}명  ·  파일 {d.get('files', 0)}개"
        text += "  ·  " + ("학생은 인터넷 없이도 볼 수 있음" if d.get("offline") else "화면 라이브러리 받는 중")
        if d.get("last") and d.get("last_ms"):
            text += f"\n마지막 저장: {d['last']}  ({time.strftime('%H:%M:%S', time.localtime(d['last_ms'] / 1000))})"
        if self.info.cget("text") != text:
            self.info.configure(text=text)
        names = [f"{v.get('name') or '이름 없음'}   ({v.get('ip', '')})" for v in d.get("names") or []
                 if v.get("name") != "(강사 화면)"]
        if names != self.names_shown:
            self.names_shown = names
            self.names.delete(0, "end")
            for n in names:
                self.names.insert("end", n)
            if names:
                self.names_box.grid(row=6, column=0, sticky="ew", pady=(10, 0))
            else:
                self.names_box.grid_remove()

    def close(self):
        """공유 중에 창을 닫으면 창만 숨긴다(Windows는 알림 영역, mac은 Dock). 공유 중이 아니면 끝낸다."""
        if self.proc is not None and self.tray and self.tray.ok:
            self.root.withdraw()
            if not self.told:
                self.told = True
                self.tray.notify("Live Code", "공유는 계속됩니다. 아이콘을 누르면 창이 다시 열립니다.")
            return
        if self.proc is not None and MAC:
            if not self.told:
                self.told = True
                messagebox.showinfo("Live Code", "창을 닫아도 공유는 계속됩니다.\n\nDock의 아이콘을 누르면 창이 다시 열립니다.\n"
                                    "완전히 끝내려면 ⌘Q를 누르세요.", parent=self.root)
            self.root.withdraw()
            return
        self.quit()

    def quit(self):
        if not self.alive:
            return
        self.alive = False
        self.stop()
        if self.tray:
            self.tray.stop()
        self.root.destroy()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("folder", nargs="?", default="")
    ap.add_argument("--start", action="store_true", help="창을 열자마자 공유를 시작한다")
    ap.add_argument("--make-shortcut", action="store_true", help="바탕화면에 바로가기만 만들고 끝낸다")
    a = ap.parse_args()
    if a.make_shortcut:
        if not ICON.is_file():
            make_icon(ICON)
        sys.exit(0 if make_shortcut() else 1)
    if WIN:
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)     # 고해상도 화면에서 글자가 흐려지지 않게
        except (AttributeError, OSError):
            pass
    root = tk.Tk()
    App(root, a.folder.strip('"'), a.start)
    root.mainloop()


if __name__ == "__main__":
    main()
