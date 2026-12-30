"""Live Code 강사 막대. PlayLab 위에 늘 떠 있는 작은 창이다. 표준 라이브러리만 쓴다.

PlayLab은 확장에 단축키도, 옆 막대 밖의 화면도 주지 않는다. 그래서 강사용 확장이 공유를 시작할 때
이 창을 따로 띄운다. 창은 확장의 다리(127.0.0.1)에 말을 걸고, 일은 확장이 한다.

    여기 보세요   편집기에서 보여 줄 부분을 복사(⌘C / Ctrl+C)한 뒤 누른다
    지우기        여기 보세요를 지운다
    일시정지      학생 화면을 멈춘다 / 다시 보낸다
    팝업          글, 투표, 문제(객관식·주관식)를 접속자 전체에 띄운다. 결과는 작은 창에 바로 보인다
    따라가기      편집기에서 파일을 옮기면 학생에게 알린다
    명단          실명제 학생 명단에 이름을 추가하고, 고치고, 삭제한다

단축키로 쓰려면 이 파일을 --do 로 부른다. 막대가 떠 있는 동안만 된다.

    python3 host_bar.pyw --do point     여기 보세요(복사한 부분)
    python3 host_bar.pyw --do clear     지우기
    python3 host_bar.pyw --do pause     일시정지 켜고 끄기

Windows에서는 막대가 떠 있는 동안 Ctrl+Alt+H(여기 보세요), Ctrl+Alt+J(지우기), Ctrl+Alt+P(일시정지)를 직접 받는다.
"""
import json
import os
import queue
import signal
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

WIN = sys.platform == "win32"
MAC = sys.platform == "darwin"
TITLE = "Live Code"
DO = {"point": ("point", {}), "clear": ("point", {"clear": True}), "pause": ("pause", {"toggle": True})}


def conf_dir() -> Path:
    """실행 창(live_code_app.pyw)과 같은 설정 자리. 시험할 때는 LIVE_CODE_BAR_DIR로 바꾼다."""
    if os.environ.get("LIVE_CODE_BAR_DIR"):
        return Path(os.environ["LIVE_CODE_BAR_DIR"])
    if WIN:
        return Path(os.environ.get("APPDATA") or Path.home()) / "live_code"
    return Path.home() / ".config" / "live_code"


def info_file() -> Path:
    return conf_dir() / "bar.json"


def call(port: int, key: str, op: str, body=None, timeout: float = 6.0) -> dict:
    """확장의 다리에 묻는다. 안 되면 확장이 준 문구로 RuntimeError."""
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(f"http://127.0.0.1:{port}/__lc/host/{op}", data=data, method="GET" if data is None else "POST",
                                 headers={"X-LC-Key": key, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode("utf-8")).get("message") or ""
        except Exception:
            msg = ""
        raise RuntimeError(msg or f"확장 응답 {e.code}") from None
    except OSError:
        raise RuntimeError("PlayLab의 Live Code 강사용 확장에 닿지 않습니다") from None


def do(name: str) -> int:
    """단축키용. 떠 있는 막대가 적어 둔 주소로 한 가지 일을 시킨다."""
    if name not in DO:
        print("쓸 수 있는 것: " + ", ".join(DO))
        return 2
    try:
        info = json.loads(info_file().read_text(encoding="utf-8"))
    except Exception:
        print("막대가 떠 있지 않습니다. PlayLab에서 공유를 먼저 시작해 주세요")
        return 1
    op, body = DO[name]
    try:
        print(call(int(info["port"]), str(info["key"]), op, body).get("message") or "됐습니다")
        return 0
    except RuntimeError as e:
        print(e)
        return 1


def poll_body(question: str, options: str, minutes: str, seconds: str, multi: bool, kind: str = "poll"):
    """적은 것을 보낼 투표나 문제(quiz 객관식, short 주관식)로 만든다. (보낼 것, None) 또는 (None, 고칠 점)"""
    opts = list(dict.fromkeys(" ".join(o.split()) for o in options.splitlines() if o.strip()))
    if not question.strip():
        return None, "질문을 적어 주세요" if kind == "poll" else "문제를 적어 주세요"
    if kind == "short":
        opts, multi = [], False
    elif len(opts) < 2:
        return None, "서로 다른 항목을 두 개 이상 적어 주세요"
    try:
        secs = int(minutes.strip() or 0) * 60 + int(seconds.strip() or 0)
    except ValueError:
        return None, "제한 시간은 숫자로 적어 주세요"
    if secs and not 5 <= secs <= 86400:
        return None, "제한 시간은 5초부터 24시간까지 됩니다"
    return {"kind": kind, "text": question, "opts": opts, "multi": bool(multi), "secs": secs}, None


def left_text(ms) -> str:
    s = max(0, int(-(-ms // 1000)))
    return f"{s // 60}분 {s % 60}초" if s >= 60 else f"{s}초"


# ── 한글 입력 ────────────────────────────────────────────────────────────────
# Tk는 조합 중인 글자를 이렇게 다룬다(Tk 9.0의 tkMacOSXKeyEvent.c, tkWinX.c를 읽고 안 것).
#  · mac: 조합 중에 Enter를 누르면 글자만 확정하고 Enter는 버린다. ⌘Enter도 마찬가지다.
#  · mac·Windows: 확정된 글자는 그때 눌려 있던 ⌘·Ctrl이 붙은 키 입력으로 들어와서 글 칸이 버린다.
# 그래서 팝업 창이 확정된 글자를 직접 넣고, 버려진 Enter를 대신 한다.

def return_down():
    """mac에서 Enter 키가 지금 눌려 있는지. 알 수 없으면 None"""
    try:
        import ctypes
        import ctypes.util
        cg = ctypes.CDLL(ctypes.util.find_library("ApplicationServices"))
        f = cg.CGEventSourceKeyState
        f.restype, f.argtypes = ctypes.c_bool, [ctypes.c_int32, ctypes.c_uint16]
        return bool(f(0, 36) or f(0, 76))    # 36 Enter, 76 숫자판 Enter
    except Exception:
        return None


def ime_finish():
    """Windows에서 조합 중인 글자를 확정시킨다"""
    try:
        import ctypes
        user, imm = ctypes.windll.user32, ctypes.windll.imm32
        user.GetFocus.restype = ctypes.c_void_p
        imm.ImmGetContext.restype = ctypes.c_void_p
        imm.ImmGetContext.argtypes = [ctypes.c_void_p]
        imm.ImmNotifyIME.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32]
        imm.ImmReleaseContext.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        hwnd = user.GetFocus()
        himc = imm.ImmGetContext(hwnd) if hwnd else None
        if himc:
            imm.ImmNotifyIME(himc, 0x15, 1, 0)       # NI_COMPOSITIONSTR, CPS_COMPLETE
            imm.ImmReleaseContext(hwnd, himc)
    except Exception:
        pass


def from_ime(e):
    """이 키 입력이 입력기가 확정해 보낸 글자인지"""
    ch = e.char or ""
    if len(ch) != 1 or ord(ch) < 0x80:
        return False
    if MAC:
        return ((e.keycode >> 24) & 0xFF) in (0x80, 0x81)
    return bool(e.send_event)



def work_area(x: int, y: int):
    """그 점이 있는 모니터에서 작업 표시줄을 뺀 영역 (왼쪽, 위, 오른쪽, 아래). 알 수 없으면 None.
    Tk는 주 모니터의 크기만 알려 줘서, 모니터가 둘 이상일 때는 OS에 직접 묻는다."""
    if not WIN:
        return None
    try:
        import ctypes
        from ctypes import wintypes as wt

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]
        u = ctypes.WinDLL("user32")
        u.MonitorFromPoint.restype, u.MonitorFromPoint.argtypes = wt.HMONITOR, [wt.POINT, wt.DWORD]
        u.GetMonitorInfoW.restype, u.GetMonitorInfoW.argtypes = wt.BOOL, [wt.HMONITOR, ctypes.POINTER(MONITORINFO)]
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        if not u.GetMonitorInfoW(u.MonitorFromPoint(wt.POINT(int(x), int(y)), 2), ctypes.byref(mi)):   # 2: 가장 가까운 모니터
            return None
        r = mi.rcWork
        return r.left, r.top, r.right, r.bottom
    except Exception:
        return None


def bar_spot(area, width: int, top: int = 48):
    """막대를 그 모니터의 위쪽 가운데에 놓을 자리."""
    left, up, right, _ = area
    return left + max(0, (right - left - width) // 2), up + top


def popup_spot(bar, size, area, gap: int = 6, title: int = 32):
    """팝업 창을 막대 바로 아래에 놓을 자리. 막대가 있는 모니터 밖으로 나가지 않게 한다.
    bar는 막대의 (x, y, 너비, 높이), size는 팝업의 (너비, 높이), area는 그 모니터의 영역(없으면 그대로 둔다)."""
    bx, by, _bw, bh = bar
    w, h = size
    x, y = bx, by + bh + gap
    if area:
        left, up, right, down = area
        if y + h + title > down:                 # 아래에 자리가 없으면 막대 위로
            y = by - h - title - gap
        x = max(left, min(x, right - w))
        y = max(up, min(y, down - h - title))
    return x, y


def must_raise(topmost: bool, front, me, mine: bool, cls: str) -> bool:
    """막대를 다시 맨 위로 올려야 하는가. 항상 위가 풀렸거나, 다른 프로그램의 항상 위 창이 덮었을 때다.
    내 창(팝업 메시지)이나 펼쳐진 메뉴·풍선 도움말이 잠깐 덮은 것은 그대로 둔다."""
    if not topmost:
        return True
    if not front or front == me or mine:
        return False
    return cls not in ("#32768", "tooltips_class32")


def keep_on_top(widget) -> bool:
    """(Windows) 막대의 '항상 위'를 지킨다. 올렸으면 True.
    다른 프로그램이 항상 위를 풀거나(전체 화면 전환 등) 뒤에 뜬 항상 위 창이 덮으면 Tk는 스스로 돌아오지 못한다."""
    if not WIN:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        user = ctypes.windll.user32
        user.GetAncestor.restype = user.WindowFromPoint.restype = ctypes.c_void_p
        user.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        user.WindowFromPoint.argtypes = [wintypes.POINT]
        user.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
        user.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
        user.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p] + [ctypes.c_int] * 4 + [ctypes.c_uint]
        me = user.GetAncestor(widget.winfo_id(), 2)                    # GA_ROOT
        if not me:
            return False
        topmost = bool(user.GetWindowLongW(me, -20) & 0x8)              # GWL_EXSTYLE, WS_EX_TOPMOST
        at = wintypes.POINT(widget.winfo_rootx() + widget.winfo_width() // 2, widget.winfo_rooty() + widget.winfo_height() // 2)
        front = user.GetAncestor(user.WindowFromPoint(at), 2)
        mine, cls = False, ""
        if front and front != me:
            pid, buf = wintypes.DWORD(0), ctypes.create_unicode_buffer(64)
            user.GetWindowThreadProcessId(front, ctypes.byref(pid))
            user.GetClassNameW(front, buf, 64)
            mine, cls = pid.value == os.getpid(), buf.value
        if not must_raise(topmost, front, me, mine, cls):
            return False
        # HWND_TOPMOST, 자리·크기는 그대로, 글자판(포커스)은 뺏지 않는다
        user.SetWindowPos(me, -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
        return True
    except Exception:
        return False


def hotkeys_windows(out: "queue.Queue") -> None:
    """Windows 전역 단축키. 다른 프로그램이 이미 쓰는 조합은 건너뛴다."""
    import ctypes
    from ctypes import wintypes
    user = ctypes.windll.user32
    keys = {1: ("point", ord("H")), 2: ("clear", ord("J")), 3: ("pause", ord("P"))}
    for i, (_, vk) in keys.items():
        user.RegisterHotKey(None, i, 0x0001 | 0x0002 | 0x4000, vk)   # Alt + Ctrl, 누르고 있어도 한 번만
    msg = wintypes.MSG()
    while user.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        if msg.message == 0x0312 and msg.wParam in keys:              # WM_HOTKEY
            out.put(("do", keys[msg.wParam][0]))


def main() -> int:
    if len(sys.argv) >= 3 and sys.argv[1] == "--do":
        return do(sys.argv[2])
    try:
        port, key = int(os.environ["LIVE_CODE_BAR_PORT"]), os.environ["LIVE_CODE_BAR_KEY"]
    except (KeyError, ValueError):
        print("이 창은 PlayLab의 Live Code 강사용 확장이 띄웁니다. 단축키용은 --do point|clear|pause")
        return 2

    import tkinter as tk
    from tkinter import font as tkfont, ttk

    q: "queue.Queue" = queue.Queue()
    st = {"paused": False, "follow": False, "fails": 0, "note_at": 0, "err": False}

    def work(fn, *a):
        threading.Thread(target=fn, args=a, daemon=True).start()

    def ask(op, body):                       # 단추를 눌렀을 때. 화면이 멈추지 않게 다른 줄기에서 묻는다
        try:
            q.put(("said", call(port, key, op, body).get("message") or "", "ok"))
        except RuntimeError as e:
            q.put(("said", str(e), "err"))
        poll()

    def ask_poll(body):                      # 투표는 서버가 받아 준 뒤에 창을 닫는다. 적은 것이 사라지지 않게
        try:
            q.put(("poll_sent", True, call(port, key, "msg", body).get("message") or ""))
        except RuntimeError as e:
            q.put(("poll_sent", False, str(e)))

    def ask_roster(body=None):               # 명단을 읽거나(None) 고친 뒤 다시 읽는다
        try:
            text = call(port, key, "roster", body).get("message") if body else ""
            q.put(("roster", call(port, key, "roster", timeout=3), text or "", "ok"))
        except RuntimeError as e:
            q.put(("roster", None, str(e), "err"))

    def get_poll():
        try:
            q.put(("poll", call(port, key, "poll", timeout=3).get("poll")))
        except RuntimeError:
            pass

    def poll():
        try:
            q.put(("state", call(port, key, "state", timeout=3)))
        except RuntimeError:
            q.put(("lost",))

    if WIN:                                  # 배율이 100%가 아닌 화면에서 흐릿하게 늘어나지 않게 한다. 창을 만들기 전에 해야 한다
        try:
            import ctypes
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(1)
            except Exception:
                ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
    # Windows는 제목 줄이 두껍고 색이 튀어서 제목 줄 없이 그린다(끌어서 옮기기와 닫기를 직접 만든다)
    BARE = WIN or os.environ.get("LIVE_CODE_BAR_BARE") == "1"
    root = tk.Tk()
    root.withdraw()
    root.title(TITLE)
    root.resizable(False, False)
    root.attributes("-topmost", True)
    try:                                     # 화면 배율. 글자와 여백을 여기에 맞춘다(mac은 Tk가 알아서 한다)
        K = max(1.0, root.winfo_fpixels("1i") / 96.0) if WIN else 1.0
    except tk.TclError:
        K = 1.0

    def px(n):
        return int(round(n * K))
    # 제목 줄을 얇게: mac은 팔레트 창(안 되면 보통 창 그대로)
    if BARE:
        root.overrideredirect(True)
        root.attributes("-topmost", True)
    elif MAC:
        try:
            root.tk.call("::tk::unsupported::MacWindowStyle", "style", root._w, "utility", "closeBox")
        except tk.TclError:
            pass
    BG, FG, DIM, HOV, ACC, ACCH = "#1f222a", "#e7e9ee", "#8b91a0", "#30343f", "#6c5ce7", "#7f71f0"
    GREEN, AMBER, RED = "#3fbf7f", "#e0a030", "#ff6b6b"
    base = tkfont.nametofont("TkDefaultFont")
    f_ui = base.copy(); f_ui.configure(size=-px(12))         # 화면 점(px) 기준. OS가 달라도 크기가 같다
    f_b = base.copy(); f_b.configure(size=-px(12), weight="bold")
    if WIN:                                  # 한글이 또렷한 글꼴로
        for f in (f_ui, f_b):
            f.configure(family="Malgun Gothic")
    EDGE = "#3d4250"
    root.configure(bg=EDGE if BARE else BG)
    body = tk.Frame(root, bg=BG)
    body.pack(padx=1 if BARE else 0, pady=1 if BARE else 0)    # 제목 줄이 없을 때는 가는 테두리
    row = tk.Frame(body, bg=BG, padx=px(6), pady=px(4))
    row.pack()

    def flat(text, cmd, primary=False):      # 납작한 단추. mac의 기본 단추는 색과 크기를 바꿀 수 없어서 글자 딱지로 만든다
        n, h = (ACC, ACCH) if primary else (BG, HOV)
        w = tk.Label(row, text=text, bg=n, fg="#ffffff" if primary else FG, font=f_b if primary else f_ui, padx=px(8), pady=px(2), cursor="hand2")
        w.colors = [n, h]
        w.bind("<Enter>", lambda _e: w.config(bg=w.colors[1]))
        w.bind("<Leave>", lambda _e: w.config(bg=w.colors[0]))
        w.bind("<ButtonRelease-1>", lambda _e: cmd())
        w.invoke = cmd                       # 시험에서 누를 때 쓴다
        w.pack(side="left", padx=1)
        return w

    who = tk.Label(row, text="● 0", bg=BG, fg=GREEN, font=f_b, padx=px(4))
    who.pack(side="left", padx=(0, px(3)))
    b_point = flat("여기 보세요", lambda: work(ask, "point", {}), primary=True)
    b_clear = flat("지우기", lambda: work(ask, "point", {"clear": True}))
    b_pause = flat("일시정지", lambda: work(ask, "pause", {"toggle": True}))
    b_msg = flat("팝업", lambda: popup())
    b_follow = flat("따라가기", lambda: work(ask, "follow", {"on": not st["follow"]}))
    flat("명단", lambda: roster())

    note = None
    if BARE:
        b_x = tk.Label(row, text="✕", bg=BG, fg=DIM, font=f_ui, padx=px(6), pady=px(2), cursor="hand2")
        b_x.bind("<Enter>", lambda _e: b_x.config(bg="#c0392b", fg="#ffffff"))
        b_x.bind("<Leave>", lambda _e: b_x.config(bg=BG, fg=DIM))
        b_x.bind("<ButtonRelease-1>", lambda _e: root.destroy())
        b_x.pack(side="left", padx=(px(6), 0))
        note = tk.Label(body, text="", bg=BG, fg=DIM, font=f_ui, anchor="w", padx=px(10), pady=px(3))
        grab = {}

        def drag_from(e):
            grab["x"], grab["y"] = e.x_root - root.winfo_x(), e.y_root - root.winfo_y()

        def drag(e):
            if grab:
                root.geometry(f"+{e.x_root - grab['x']}+{e.y_root - grab['y']}")
        for w in (row, who, note):           # 빈 곳이나 접속자 수를 잡고 끌면 옮겨진다
            w.bind("<ButtonPress-1>", drag_from)
            w.bind("<B1-Motion>", drag)
        who.config(cursor="fleur")

    def paint():                             # 켜진 것은 색으로 보인다
        who.config(fg=RED if st["err"] else AMBER if st["paused"] else GREEN)
        b_pause.config(text="공유 재개" if st["paused"] else "일시정지", fg=AMBER if st["paused"] else FG)
        b_follow.config(fg=GREEN if st["follow"] else FG, font=f_b if st["follow"] else f_ui)

    back = {"t": None}

    def calm():
        back["t"], st["err"] = None, False
        root.title(TITLE)
        if note is not None:
            note.pack_forget()
        paint()

    def say(text, kind="ok"):                # 방금 한 일은 제목 줄에 잠깐 보인다. 창이 얇게 남는다
        line = (("⚠ " if kind == "err" else "") + text)[:60]
        root.title(line or TITLE)
        if note is not None:                 # 제목 줄이 없으면 단추 아래에 한 줄이 잠깐 나온다
            if line:
                note.config(text=line, fg=RED if kind == "err" else DIM)
                note.pack(fill="x")
            else:
                note.pack_forget()
        st["err"] = kind == "err"              # 안 됐으면 점이 빨갛게 된다
        paint()
        if back["t"]:
            root.after_cancel(back["t"])
        back["t"] = root.after(9000 if kind == "err" else 5000, calm)

    pop = {"w": None, "fail": None}
    res = {"w": None, "sig": None, "data": None, "end": None, "list": None}

    def place(w):
        # 막대가 있는 모니터에, 막대 바로 아래에 띄운다. 자리를 정하지 않으면 Windows는 늘 주 모니터에 띄운다
        w.update_idletasks()
        bar = (root.winfo_rootx(), root.winfo_rooty(), root.winfo_width(), root.winfo_height())
        x, y = popup_spot(bar, (w.winfo_reqwidth(), w.winfo_reqheight()),
                          work_area(bar[0] + bar[2] // 2, bar[1] + bar[3] // 2), gap=px(6), title=px(32))
        w.geometry(f"+{x}+{y}")

    def results():                           # 가장 최근 투표의 결과 창. tick이 새 결과를 가져온다
        if res["w"] is not None and res["w"].winfo_exists():
            res["w"].lift()
        else:
            w = res["w"] = tk.Toplevel(root)
            w.title("결과")
            w.attributes("-topmost", True)
            w.withdraw()
            w.resizable(False, False)
            w.bind("<Escape>", lambda _e: w.destroy())
            res.update(sig=None, data=None, end=None, who=tk.BooleanVar(w, False), box=None, info=None, list=None)
        work(get_poll)

    def paint_left():
        w, p = res["w"], res["data"]
        if w is None or not w.winfo_exists() or not p:
            return
        asked = p["kind"] != "poll"
        text = "진행 중" if p["open"] else "문제가 끝났습니다" if asked else "투표가 끝났습니다"
        text += f" · {p.get('voters', 0)}명 " + ("제출" if asked else "참여")
        if p["open"] and res["end"]:
            text += " · 남은 시간 " + left_text((res["end"] - time.monotonic()) * 1000)
        if res["info"].cget("text") != text:
            res["info"].config(text=text)

    def paint_poll(p):
        w = res["w"]
        if w is None or not w.winfo_exists():
            return
        if not p:                            # 지웠거나 아직 보낸 투표가 없다
            w.destroy()
            say("보낸 투표나 문제가 없습니다", "err")
            return
        res["data"], names = p, res["who"].get()
        res["end"] = time.monotonic() + p["left"] / 1000 if p.get("left") is not None else None
        sig = json.dumps([p["id"], p["open"], p.get("who"), p.get("answers"), p.get("rest"), names])
        if sig != res["sig"]:
            first, res["sig"] = res["sig"] is None, sig
            seen, asked = res["list"].yview()[0] if res["list"] is not None else 0, p["kind"] != "poll"
            if res["box"] is not None:
                res["box"].destroy()
            res["list"] = None
            wide = px(340)
            box = res["box"] = ttk.Frame(w, padding=px(10))
            box.pack(fill="both", expand=True)
            ttk.Label(box, text=p["text"][:300], font=f_ui if asked else f_b, wraplength=wide, justify="left").pack(anchor="w")
            res["info"] = ttk.Label(box, font=f_ui)
            res["info"].pack(anchor="w", pady=(px(2), px(6)))
            for i, o in enumerate(p["opts"]):
                n = p["counts"][i]
                rate = n / p["voters"] if p.get("voters") else 0
                line = ttk.Frame(box)
                line.pack(fill="x", pady=(px(4), 0))
                ttk.Label(line, text=f"{n}명 · {round(rate * 100)}%", font=f_b).pack(side="right", anchor="n")
                ttk.Label(line, text=o, font=f_ui, wraplength=wide - px(90), justify="left").pack(side="left")
                c = tk.Canvas(box, width=wide, height=px(6), bg="#d5d8e0", highlightthickness=0)
                c.pack(anchor="w", pady=(px(2), 0))
                if n:
                    c.create_rectangle(0, 0, int(wide * rate), px(6), fill=ACC, width=0)
                if names and n:
                    ttk.Label(box, text=", ".join(p["who"][i]), font=f_ui, wraplength=wide, justify="left").pack(anchor="w")
            if p.get("answers"):             # 주관식 답. 많으면 이 칸 안에서 넘겨 본다
                area = ttk.Frame(box)
                area.pack(fill="both", expand=True)
                lines = sum(len(a["text"]) // 30 + a["text"].count("\n") + 1 + bool(names) for a in p["answers"])
                li = res["list"] = tk.Text(area, width=44, height=min(16, max(3, lines + len(p["answers"]) // 2)), wrap="word", font=f_ui,
                                           padx=px(6), pady=px(4), relief="flat", highlightthickness=1)
                bar_y = ttk.Scrollbar(area, command=li.yview)
                li.config(yscrollcommand=bar_y.set)
                bar_y.pack(side="right", fill="y")
                li.pack(side="left", fill="both", expand=True)
                li.tag_config("a", spacing1=px(5))
                li.tag_config("n", foreground="#7d8590")
                for i, a in enumerate(p["answers"]):
                    li.insert("end", ("\n" if i else "") + a["text"], "a")
                    if names:
                        li.insert("end", "\n" + a["name"], "n")
                li.config(state="disabled")
                li.yview_moveto(seen)            # 답이 새로 들어와도 읽던 자리에 둔다
            if names and p.get("rest"):
                ttk.Label(box, text=f"아직 {'제출' if asked else '투표'}하지 않음: " + ", ".join(p["rest"]), font=f_ui, wraplength=wide,
                          justify="left").pack(anchor="w", pady=(px(8), 0))
            foot = ttk.Frame(box)
            foot.pack(fill="x", pady=(px(10), 0))
            ttk.Checkbutton(foot, text="제출자 보기" if asked else "누가 골랐는지 보기", variable=res["who"], command=lambda: paint_poll(res["data"])).pack(side="left")
            if p["open"]:
                b = ttk.Button(foot, text="문제 끝내기" if asked else "투표 끝내기", command=lambda: work(ask, "pollend", {"id": p["id"]}))
            else:
                b = ttk.Button(foot, text="닫기", command=w.destroy)
            b.pack(side="right")
            if first:
                place(w)
                w.deiconify()
                w.lift()
        paint_left()

    ros = {"w": None, "paint": None}

    def roster():                            # 학생 명단 창
        if ros["w"] is not None and ros["w"].winfo_exists():
            ros["w"].lift()
            return work(ask_roster)
        w = ros["w"] = tk.Toplevel(root)
        w.title("학생 명단")
        w.attributes("-topmost", True)
        w.withdraw()
        w.resizable(False, False)
        d = {"names": [], "on": [], "sure": None, "clear": False}
        box = ttk.Frame(w, padding=px(10))
        box.pack(fill="both", expand=True)
        info = ttk.Label(box, font=f_ui, wraplength=px(300), justify="left")
        info.pack(anchor="w")
        area = ttk.Frame(box)
        area.pack(fill="both", expand=True, pady=px(6))
        li = tk.Listbox(area, height=12, font=f_ui, activestyle="none", exportselection=False, highlightthickness=1, relief="flat")
        sb = ttk.Scrollbar(area, command=li.yview)
        li.config(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        li.pack(side="left", fill="both", expand=True)
        e = ttk.Entry(box, font=f_ui)
        e.pack(fill="x")
        foot = ttk.Frame(box)
        foot.pack(fill="x", pady=(px(6), 0))
        said = tk.Label(box, text="", font=f_ui, anchor="w", justify="left", wraplength=px(300))
        said.pack(fill="x", pady=(px(4), 0))

        def tell(text, bad=False):
            said.config(text=text, fg="#c0392b" if bad else "#2c7a51")

        def picked():
            s = li.curselection()
            return d["names"][s[0]] if s else None

        def calm_del():
            d["sure"] = None
            b_del.config(text="삭제")

        def choose(_=None):                  # 고른 이름을 아래 칸에 넣는다. 고쳐서 "이름 수정"을 누른다
            calm_del()
            if picked():
                e.delete(0, "end")
                e.insert(0, picked())

        def later(fn):                       # 조합 중이던 마지막 글자가 들어올 틈을 준 뒤에 읽는다
            if WIN:
                ime_finish()
            w.after(80, lambda: fn() if w.winfo_exists() else None)

        def add():
            calm_del()
            if not e.get().strip():
                return tell("추가할 이름을 적어 주세요 (여러 명은 쉼표로)", True)
            d["clear"] = True
            work(ask_roster, {"add": e.get()})

        def rename():
            calm_del()
            if not picked():
                return tell("고칠 이름을 목록에서 고르세요", True)
            d["clear"] = True
            work(ask_roster, {"rename": [picked(), e.get()]})

        def delete():
            n = picked()
            if not n:
                return tell("삭제할 이름을 목록에서 고르세요", True)
            if d["sure"] != n:               # 두 번 눌러야 지운다
                d["sure"] = n
                b_del.config(text="정말 삭제")
                return tell(f"{n}: 접속 중인 학생입니다. 삭제하면 이름을 다시 골라야 합니다" if n in d["on"] else f"{n}: 한 번 더 누르면 삭제합니다", True)
            calm_del()
            d["clear"] = True
            work(ask_roster, {"del": n})

        def paint_names(data, text, how):
            if not w.winfo_exists():
                return
            if data is not None:
                at, was = li.yview()[0], picked()
                more = len(data["names"]) > len(d["names"]) > 0
                d["names"], d["on"] = list(data["names"]), list(data.get("on") or [])
                li.delete(0, "end")
                for n in d["names"]:
                    li.insert("end", n + ("   ● 접속 중" if n in d["on"] else ""))
                if d["clear"]:
                    e.delete(0, "end")
                elif was in d["names"]:
                    li.selection_set(d["names"].index(was))
                li.yview_moveto(1 if more else at)
                info.config(text=f"{len(d['names'])}명 · 실명제 켬" if d["names"] else
                            "실명제 꺼짐. 이름을 넣으면 켜지고, 접속 중인 학생도 자기 이름을 골라야 합니다")
            d["clear"] = False
            if text:
                tell(text, how == "err")
            if not w.winfo_viewable():
                place(w)
                w.deiconify()
                w.lift()
                e.focus_set()
        ros["paint"] = paint_names
        ttk.Button(foot, text="추가", command=lambda: later(add)).pack(side="left")
        ttk.Button(foot, text="이름 수정", command=lambda: later(rename)).pack(side="left", padx=px(4))
        b_del = ttk.Button(foot, text="삭제", command=delete)
        b_del.pack(side="left")
        li.bind("<<ListboxSelect>>", choose)
        e.bind("<Return>", lambda _e: later(rename if picked() else add))
        w.bind("<Escape>", lambda _e: w.destroy())
        work(ask_roster)

    def popup():                             # 팝업 메시지를 적는 작은 창
        if pop["w"] is not None and pop["w"].winfo_exists():
            pop["w"].lift()
            return
        w = pop["w"] = tk.Toplevel(root)
        w.title("팝업 메시지")
        w.attributes("-topmost", True)
        w.withdraw()                             # 자리를 정한 뒤에 보인다(아래 place_popup)
        t = tk.Text(w, width=46, height=7, undo=True, font=f_ui, padx=px(6), pady=px(6))
        kind = tk.StringVar(w, "text")
        head = ttk.Frame(w)
        head.pack(fill="x", padx=px(8), pady=(px(8), 0))
        for name, value in (("메시지", "text"), ("투표", "poll"), ("객관식", "quiz"), ("주관식", "short")):
            ttk.Radiobutton(head, text=name, value=value, variable=kind, command=lambda: switch()).pack(side="left", padx=(0, px(12)))
        ask_l = ttk.Label(w, text="질문", font=f_ui)
        t.pack(padx=px(8), pady=px(4), fill="both", expand=True)
        # 투표나 문제를 골랐을 때만 보이는 칸
        pf = ttk.Frame(w)
        to_l = ttk.Label(pf, text="항목 (한 줄에 하나씩)", font=f_ui)
        to_l.pack(anchor="w")
        to = tk.Text(pf, width=46, height=5, undo=True, font=f_ui, padx=px(6), pady=px(6))
        to.pack(fill="both", expand=True, pady=(px(2), px(4)))
        opt = ttk.Frame(pf)
        opt.pack(fill="x")
        multi = tk.BooleanVar(w, False)
        c_multi = ttk.Checkbutton(opt, text="중복 선택 허용", variable=multi)
        c_multi.pack(side="left")
        e_min, e_sec = ttk.Entry(opt, width=4, font=f_ui, justify="right"), ttk.Entry(opt, width=3, font=f_ui, justify="right")
        for x in (ttk.Label(opt, text="초 (비우면 없음)", font=f_ui), e_sec, ttk.Label(opt, text="분", font=f_ui), e_min,
                  ttk.Label(opt, text="제한 시간", font=f_ui)):
            x.pack(side="right", padx=(px(3), 0))
        low = ttk.Frame(pf)
        low.pack(fill="x", pady=(px(4), 0))
        ttk.Button(low, text="최근 결과", command=lambda: results()).pack(side="right")
        err = tk.Label(low, text="", fg="#c0392b", font=f_ui, wraplength=px(230), justify="left")
        err.pack(side="left")
        foot = ttk.Frame(w)

        def switch():
            k = kind.get()
            if k != "text":
                t.config(height=3 if k == "poll" else 8)
                ask_l.config(text="질문" if k == "poll" else "문제 (마크다운으로 적으면 학생 화면에 그려집니다)")
                for x in (to_l, to, c_multi):
                    x.pack_forget()
                if k != "short":                 # 주관식에는 항목이 없다
                    to_l.pack(before=opt, anchor="w")
                    to.pack(before=opt, fill="both", expand=True, pady=(px(2), px(4)))
                    c_multi.pack(side="left")
                ask_l.pack(before=t, anchor="w", padx=px(8), pady=(px(6), 0))
                pf.pack(before=foot, fill="both", expand=True, padx=px(8), pady=(0, px(4)))
            else:
                t.config(height=7)
                ask_l.pack_forget()
                pf.pack_forget()
            w.geometry("")                       # 내용에 맞는 크기로 되돌린다
            place(w)
            t.focus_set()

        def fail(text):
            if w.winfo_exists():
                err.config(text=text)
                b_send.config(state="normal")
        pop["fail"] = fail
        foot.pack(fill="x", padx=px(8), pady=(0, px(8)))
        ttk.Label(foot, text=("⌘" if MAC else "Ctrl+") + "Enter로 보내기", font=f_ui).pack(side="left")

        ime = {"mark": False, "at": 0.0, "cmd": 0.0, "down": False, "busy": False}

        def really():
            ime["busy"] = False
            if not w.winfo_exists():
                return
            text = t.get("1.0", "end-1c")
            if kind.get() != "text":
                if str(b_send.cget("state")) == "disabled":      # 이미 보내는 중
                    return
                body, why = poll_body(text, to.get("1.0", "end-1c"), e_min.get(), e_sec.get(), multi.get(), kind.get())
                if why:
                    return fail(why)
                err.config(text="")
                b_send.config(state="disabled")
                return work(ask_poll, body)
            if not text.strip():
                return
            w.destroy()
            work(ask, "msg", {"text": text})

        def send(_=None):
            # 조합 중이던 마지막 글자가 들어올 틈을 준 뒤에 읽는다
            ime["down"] = True
            if not ime["busy"]:
                ime["busy"] = True
                if WIN:
                    ime_finish()
                w.after(80, really)
            return "break"

        def newline(box):
            if box.winfo_exists():
                box.insert("insert", "\n")
                box.see("insert")

        def lost_return(cmd, box):
            # mac이 버린 Enter를 대신 한다. Enter가 눌려 있는 것이 확인될 때만 한다
            if not MAC:
                return
            down = return_down()
            if down:
                ime["down"] = True
                box.after(1, send if cmd else lambda: newline(box))
            elif down is None:                   # 알 수 없으면 Enter를 뗄 때 본다(ret_up)
                ime["cmd" if cmd else "at"] = time.monotonic()

        # 모두 선택·복사·붙여넣기. Tk의 글 칸은 Windows에서 Ctrl+A가 "줄 맨 앞으로"이고,
        # 한글 입력 상태나 Caps Lock이 켜진 때에는 단축키를 알아듣지 못한다. 그래서 직접 받는다
        HAN = {"ㅁ": "a", "ㅊ": "c", "ㅍ": "v", "ㅌ": "x", "ㅋ": "z"}
        MACKEY = {0: "a", 8: "c", 9: "v", 7: "x", 6: "z"}
        ACT = {"c": "<<Copy>>", "v": "<<Paste>>", "x": "<<Cut>>", "z": "<<Undo>>"}

        def keys(e):
            if from_ime(e):                      # ⌘·Ctrl을 누른 채 확정된 글자. 글 칸이 버리므로 직접 넣는다
                e.widget.insert("insert", e.char)
                lost_return(True, e.widget)
                return "break"
            k, plain = (e.keysym or "").lower(), True
            if not (len(k) == 1 and "a" <= k <= "z"):
                plain = False
                k = HAN.get(e.char or "") or (MACKEY.get((e.keycode >> 24) & 0xFF) if MAC and e.keycode > 0xFFFFFF else None)
            if k == "a":
                e.widget.tag_add("sel", "1.0", "end-1c")
                e.widget.mark_set("insert", "end-1c")
                return "break"
            if k in ACT and (not plain or e.keysym != k):       # 보통 때는 Tk가 알아서 한다. 못 알아듣는 때만 대신 한다
                e.widget.event_generate(ACT[k])
                return "break"
            return None

        def typed(e):
            if e.keysym in ("Return", "KP_Enter"):
                ime["down"] = True
            elif MAC and not ime["mark"] and from_ime(e):       # 조합이 끝나 확정된 글자(이 뒤에 글 칸이 넣는다)
                lost_return(False, e.widget)

        def ret_up(e):
            # Enter가 눌려 있는지 알 수 없었던 때의 대비. 누른 것은 못 보고 뗀 것만 봤으면 mac이 버린 것이다
            seen, now = ime["down"], time.monotonic()
            ime["down"] = False
            if not MAC or seen:
                return
            if now - ime["cmd"] < 1.5:
                send()
            elif now - ime["at"] < 1.5:
                newline(e.widget)
            ime["cmd"] = ime["at"] = 0.0

        def mark(on):
            ime["mark"] = on
        enter = "<Command-Return>" if MAC else "<Control-Return>"

        def tab(e):                              # 투표와 문제에서는 Tab으로 다음 칸에 간다. 문제 글에는 코드가 들어가니 그대로 둔다
            if kind.get() == "poll" or kind.get() != "text" and e.widget is not t:
                e.widget.tk_focusNext().focus_set()
                return "break"
            return None
        for box in (t, to):
            box.bind("<<TkStartIMEMarkedText>>", lambda _e: mark(True), add="+")
            box.bind("<<TkEndIMEMarkedText>>", lambda _e: mark(False), add="+")
            box.bind("<KeyPress>", typed)
            box.bind("<KeyRelease-Return>", ret_up)
            box.bind("<KeyRelease-KP_Enter>", ret_up)
            box.bind("<Command-KeyPress>" if MAC else "<Control-KeyPress>", keys)
            box.bind("<Tab>", tab)
            box.bind(enter, send)
        for box in (e_min, e_sec):
            box.bind(enter, send)
        b_send = ttk.Button(foot, text="보내기", command=send)
        b_send.pack(side="right")
        ttk.Button(foot, text="취소", command=w.destroy).pack(side="right", padx=4)
        w.bind("<Escape>", lambda _e: w.destroy())
        place(w)
        w.deiconify()
        w.lift()
        t.focus_set()

    def pump():
        try:
            while True:
                m = q.get_nowait()
                if m[0] == "quit":           # 확장이 끄라고 했다(공유 중지)
                    return root.destroy()
                if m[0] == "said":
                    say(m[1], m[2])
                elif m[0] == "poll_sent":
                    if m[1]:
                        say(m[2])
                        if pop["w"] is not None and pop["w"].winfo_exists():
                            pop["w"].destroy()
                        results()
                    elif pop["fail"]:
                        pop["fail"](m[2])
                elif m[0] == "roster":
                    if ros["paint"]:
                        ros["paint"](*m[1:])
                elif m[0] == "poll":
                    paint_poll(m[1])
                elif m[0] == "do":           # Windows 단축키
                    work(ask, *DO[m[1]])
                elif m[0] == "lost":
                    st["fails"] += 1
                    if st["fails"] >= 4:     # 확장이 내려갔다. 혼자 남지 않는다
                        return root.destroy()
                elif m[0] == "state":
                    s = m[1]
                    st["fails"] = 0
                    if not s.get("on"):      # 공유가 끝났다
                        return root.destroy()
                    who.config(text=f"● {s.get('viewers', 0)}")
                    st["paused"], st["follow"] = bool(s.get("paused")), bool(s.get("follow"))
                    paint()
                    n = s.get("note") or {}
                    if n.get("at") and n["at"] != st["note_at"]:   # 단축키나 옆 막대에서 한 일도 여기에 보인다
                        st["note_at"] = n["at"]
                        say(str(n.get("text") or ""), str(n.get("kind") or "ok"))
        except queue.Empty:
            pass
        paint_left()
        root.after(120, pump)

    def tick():
        work(poll)
        if res["w"] is not None and res["w"].winfo_exists():
            work(get_poll)
        if root.winfo_viewable():
            keep_on_top(root)                # 항상 위가 풀렸거나 덮였으면 다시 올린다
        root.after(1500, tick)

    # 단축키용 주소를 적어 둔다. 나만 읽을 수 있게 하고, 끝날 때 지운다
    f = info_file()
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"port": port, "key": key, "pid": os.getpid()}), encoding="utf-8")
        if not WIN:
            os.chmod(f, 0o600)
    except OSError:
        pass
    if WIN:
        work(hotkeys_windows, q)
    else:                                    # 확장이 끌 때도 위의 파일을 지우고 끝내도록
        signal.signal(signal.SIGTERM, lambda *_: q.put(("quit",)))

    root.update_idletasks()
    # 화면 위쪽 가운데. 모니터가 여럿이면 마우스가 있는 모니터에 놓는다(공유를 시작한 PlayLab 창이 있는 쪽)
    area = work_area(*root.winfo_pointerxy()) or (0, 0, root.winfo_screenwidth(), root.winfo_screenheight())
    x, y = bar_spot(area, root.winfo_reqwidth())
    root.geometry(f"+{x}+{y}")
    root.deiconify()
    pump()
    tick()
    try:
        root.mainloop()
    finally:
        try:
            if json.loads(f.read_text(encoding="utf-8")).get("pid") == os.getpid():
                f.unlink()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
