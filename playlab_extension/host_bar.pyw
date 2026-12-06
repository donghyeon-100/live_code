"""Live Code 강사 막대. PlayLab 위에 늘 떠 있는 작은 창이다. 표준 라이브러리만 쓴다.

PlayLab은 확장에 단축키도, 옆 막대 밖의 화면도 주지 않는다. 그래서 강사용 확장이 공유를 시작할 때
이 창을 따로 띄운다. 창은 확장의 다리(127.0.0.1)에 말을 걸고, 일은 확장이 한다.

    여기 보세요   편집기에서 보여 줄 부분을 복사(⌘C / Ctrl+C)한 뒤 누른다
    지우기        여기 보세요를 지운다
    일시정지      학생 화면을 멈춘다 / 다시 보낸다
    팝업          글을 적어 접속자 전체에 띄운다
    따라가기      편집기에서 파일을 옮기면 학생에게 알린다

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

    def poll():
        try:
            q.put(("state", call(port, key, "state", timeout=3)))
        except RuntimeError:
            q.put(("lost",))

    root = tk.Tk()
    root.withdraw()
    root.title(TITLE)
    root.resizable(False, False)
    root.attributes("-topmost", True)
    # 제목 줄을 얇게: Windows는 도구 창, mac은 팔레트 창(안 되면 보통 창 그대로)
    if WIN:
        root.attributes("-toolwindow", True)
    elif MAC:
        try:
            root.tk.call("::tk::unsupported::MacWindowStyle", "style", root._w, "utility", "closeBox")
        except tk.TclError:
            pass
    BG, FG, DIM, HOV, ACC, ACCH = "#1f222a", "#e7e9ee", "#8b91a0", "#30343f", "#6c5ce7", "#7f71f0"
    GREEN, AMBER, RED = "#3fbf7f", "#e0a030", "#ff6b6b"
    base = tkfont.nametofont("TkDefaultFont")
    f_ui = base.copy(); f_ui.configure(size=-12)             # 화면 점(px) 기준. OS가 달라도 크기가 같다
    f_b = base.copy(); f_b.configure(size=-12, weight="bold")
    root.configure(bg=BG)
    row = tk.Frame(root, bg=BG, padx=6, pady=4)
    row.pack()

    def flat(text, cmd, primary=False):      # 납작한 단추. mac의 기본 단추는 색과 크기를 바꿀 수 없어서 글자 딱지로 만든다
        n, h = (ACC, ACCH) if primary else (BG, HOV)
        w = tk.Label(row, text=text, bg=n, fg="#ffffff" if primary else FG, font=f_b if primary else f_ui, padx=8, pady=2, cursor="hand2")
        w.colors = [n, h]
        w.bind("<Enter>", lambda _e: w.config(bg=w.colors[1]))
        w.bind("<Leave>", lambda _e: w.config(bg=w.colors[0]))
        w.bind("<ButtonRelease-1>", lambda _e: cmd())
        w.invoke = cmd                       # 시험에서 누를 때 쓴다
        w.pack(side="left", padx=1)
        return w

    who = tk.Label(row, text="● 0", bg=BG, fg=GREEN, font=f_b, padx=4)
    who.pack(side="left", padx=(0, 3))
    b_point = flat("여기 보세요", lambda: work(ask, "point", {}), primary=True)
    b_clear = flat("지우기", lambda: work(ask, "point", {"clear": True}))
    b_pause = flat("일시정지", lambda: work(ask, "pause", {"toggle": True}))
    b_msg = flat("팝업", lambda: popup())
    b_follow = flat("따라가기", lambda: work(ask, "follow", {"on": not st["follow"]}))

    def paint():                             # 켜진 것은 색으로 보인다
        who.config(fg=RED if st["err"] else AMBER if st["paused"] else GREEN)
        b_pause.config(text="공유 재개" if st["paused"] else "일시정지", fg=AMBER if st["paused"] else FG)
        b_follow.config(fg=GREEN if st["follow"] else FG, font=f_b if st["follow"] else f_ui)

    back = {"t": None}

    def calm():
        back["t"], st["err"] = None, False
        root.title(TITLE)
        paint()

    def say(text, kind="ok"):                # 방금 한 일은 제목 줄에 잠깐 보인다. 창이 얇게 남는다
        root.title((("⚠ " if kind == "err" else "") + text)[:60] or TITLE)
        st["err"] = kind == "err"              # 안 됐으면 점이 빨갛게 된다
        paint()
        if back["t"]:
            root.after_cancel(back["t"])
        back["t"] = root.after(9000 if kind == "err" else 5000, calm)

    pop = {"w": None}

    def popup():                             # 팝업 메시지를 적는 작은 창
        if pop["w"] is not None and pop["w"].winfo_exists():
            pop["w"].lift()
            return
        w = pop["w"] = tk.Toplevel(root)
        w.title("팝업 메시지")
        w.attributes("-topmost", True)
        t = tk.Text(w, width=46, height=7, undo=True, font=f_ui, padx=6, pady=6)
        t.pack(padx=8, pady=(8, 4), fill="both", expand=True)
        foot = ttk.Frame(w)
        foot.pack(fill="x", padx=8, pady=(0, 8))
        ttk.Label(foot, text=("⌘" if MAC else "Ctrl+") + "Enter로 보내기", font=f_ui).pack(side="left")

        def send(_=None):
            text = t.get("1.0", "end-1c")
            if not text.strip():
                return "break"
            w.destroy()
            work(ask, "msg", {"text": text})
            return "break"

        # 모두 선택·복사·붙여넣기. Tk의 글 칸은 Windows에서 Ctrl+A가 "줄 맨 앞으로"이고,
        # 한글 입력 상태나 Caps Lock이 켜진 때에는 단축키를 알아듣지 못한다. 그래서 직접 받는다
        HAN = {"ㅁ": "a", "ㅊ": "c", "ㅍ": "v", "ㅌ": "x", "ㅋ": "z"}
        MACKEY = {0: "a", 8: "c", 9: "v", 7: "x", 6: "z"}
        ACT = {"c": "<<Copy>>", "v": "<<Paste>>", "x": "<<Cut>>", "z": "<<Undo>>"}

        def keys(e):
            k, plain = (e.keysym or "").lower(), True
            if not (len(k) == 1 and "a" <= k <= "z"):
                plain = False
                k = HAN.get(e.char or "") or (MACKEY.get((e.keycode >> 16) & 0xFF) if MAC and e.keycode > 0xFFFF else None)
            if k == "a":
                t.tag_add("sel", "1.0", "end-1c")
                t.mark_set("insert", "end-1c")
                return "break"
            if k in ACT and (not plain or e.keysym != k):       # 보통 때는 Tk가 알아서 한다. 못 알아듣는 때만 대신 한다
                t.event_generate(ACT[k])
                return "break"
            return None
        t.bind("<Command-KeyPress>" if MAC else "<Control-KeyPress>", keys)
        ttk.Button(foot, text="보내기", command=send).pack(side="right")
        ttk.Button(foot, text="취소", command=w.destroy).pack(side="right", padx=4)
        t.bind("<Command-Return>" if MAC else "<Control-Return>", send)
        w.bind("<Escape>", lambda _e: w.destroy())
        t.focus_set()

    def pump():
        try:
            while True:
                m = q.get_nowait()
                if m[0] == "quit":           # 확장이 끄라고 했다(공유 중지)
                    return root.destroy()
                if m[0] == "said":
                    say(m[1], m[2])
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
        root.after(120, pump)

    def tick():
        work(poll)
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
    root.geometry(f"+{max(0, (root.winfo_screenwidth() - root.winfo_reqwidth()) // 2)}+48")   # 화면 위쪽 가운데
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
