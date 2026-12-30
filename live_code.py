#!/usr/bin/env python3
# /// script
# requires-python = ">=3.9"
# dependencies = []
# ///
"""폴더를 감시하다가 저장된 코드를 학생 브라우저에 실시간으로 보여주는 읽기 전용 뷰어.

사용법:
    start_live_code.bat 더블클릭 (실행 창 live_code_app.pyw가 이 파일을 띄운다)
    또는  uv run live_code.py <공유할 폴더> [--port 8000]

학생은 http://<강사PC IP>:8000 을 연다. 외부망이면:
    cloudflared tunnel --url http://localhost:8000
표준 라이브러리만 쓴다.

- 저장할 때마다 바뀐 줄을 표시하고, 파일별 저장 이력을 디스크에 보관한다(30일).
- 노트북의 출력 이미지는 따로 떼어 보내므로 학생 브라우저는 한 번만 내려받는다.
- 화면에 쓰는 라이브러리는 강사 PC가 한 번 받아 두고 직접 나눠 준다. 학생 쪽은 인터넷이 없어도 된다.
- 시작할 때 출력되는 강사용 주소로 열면 일시정지, "여기 보세요", 팝업 메시지를 쓸 수 있다.
"""
import argparse
import atexit
import base64
import difflib
import gzip
import hashlib
import hmac
import json
import os
import re
import secrets
import select
import socket
import struct
import tempfile
import threading
import time
import urllib.request
import zipfile
from collections import OrderedDict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

EXCLUDE_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".idea",
                ".vscode", ".ipynb_checkpoints", ".mypy_cache", ".pytest_cache"}
EXCLUDE_NAMES = {".env", ".DS_Store", "credentials.json", "secrets.json"}
EXCLUDE_SUFFIX = {".pem", ".key", ".pyc", ".zip",
                  ".db", ".sqlite", ".pkl", ".pt", ".bin", ".ico", ".pdf"}
MAX_BYTES = 300_000
# 표 자료는 크기 제한이 따로 있다. MAX_BYTES를 넘으면 화면에는 앞부분만 보이고, 받으면 전체를 준다
DATA_SUFFIX = {".csv", ".tsv"}
DATA_MAX_BYTES = 20_000_000
DATA_HEAD = 200_000         # 큰 표에서 화면에 보여 줄 글자 수
# 그림. 학생 공유에서는 목록에도 나온다(1.8.0부터). 내 자료 보기의 목록에는 넣지 않고 md에 넣은 것만 보여 준다
IMG_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
             ".webp": "image/webp", ".svg": "image/svg+xml", ".bmp": "image/bmp"}
IMG_MAX_BYTES = 20_000_000
# 엑셀. 목록에 나오고 받을 수 있지만 화면에서는 볼 수 없다. 저장해도 따라가는 학생 화면을 옮기지 않는다(그림과 같다)
XLS_SUFFIX = {".xlsx", ".xls", ".xlsm", ".xlsb"}
XLS_MAX_BYTES = 100_000_000
QUIET_SUFFIX = XLS_SUFFIX | IMG_TYPES.keys()
NB_MAX_BYTES = 15_000_000   # 노트북은 출력 이미지 때문에 크다
MAX_HITS = 200

MAX_VERSIONS = 80           # 파일 하나당 보관할 저장본 수
MIN_GAP = 30                # 자동 저장이 잦을 때 저장본 사이 최소 간격(초)
RECENT = 60                 # 이 시간(초) 안의 변경을 "방금 바뀐 줄"로 묶어 보여준다
KEEP_DAYS = 30              # 디스크에 둔 저장 이력을 보관하는 기간
HIST_MAX_BYTES = 300_000_000
BLOB_MAX_BYTES = 400_000_000
OUT_MAX = 100_000           # 출력 텍스트 한 덩어리의 최대 길이
HTML_MAX = 300_000

# 화면에서 쓰는 라이브러리. 처음 요청받을 때 CDN에서 받아 디스크에 두고 그 뒤로는 직접 준다
CDN = "https://cdnjs.cloudflare.com/ajax/libs/"
LIBS = ["highlight.js/11.9.0/highlight.min.js", "highlight.js/11.9.0/styles/github-dark.min.css",
        "highlight.js/11.9.0/styles/github.min.css", "marked/12.0.2/marked.min.js",
        "dompurify/3.1.6/purify.min.js", "turndown/7.2.0/turndown.min.js",
        "qrcode-generator/1.4.4/qrcode.min.js", "KaTeX/0.16.9/katex.min.js", "KaTeX/0.16.9/katex.min.css"]
LIBS += ["KaTeX/0.16.9/fonts/KaTeX_%s.woff2" % n for n in (
    "AMS-Regular Caligraphic-Bold Caligraphic-Regular Fraktur-Bold Fraktur-Regular Main-Bold Main-BoldItalic "
    "Main-Italic Main-Regular Math-BoldItalic Math-Italic SansSerif-Bold SansSerif-Italic SansSerif-Regular "
    "Script-Regular Size1-Regular Size2-Regular Size3-Regular Size4-Regular Typewriter-Regular").split()]
LIB_TYPES = {".js": "application/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".woff2": "font/woff2"}

# 버전과 업데이트 내역. 새 버전을 낼 때 VERSION을 올리고 RELEASES 맨 위에 한 덩어리를 더한다.
# 화면의 "업데이트 내역"과 GitHub 릴리즈 글(--release-notes)이 모두 이 목록에서 나온다
VERSION = "1.12.0"
RELEASES = [
    {"v": "1.12.0", "date": "2026-12-31", "title": "엑셀 파일 공유", "items": [
        "엑셀 파일(xlsx, xls, xlsm, xlsb)이 100MB까지 목록에 나오고 받을 수 있습니다. 전에는 300KB가 넘으면 빠졌습니다",
        "화면에서 볼 수 없는 파일을 누르면 내려받기 단추가 나옵니다",
    ]},
    {"v": "1.11.0", "date": "2026-12-30", "title": "학생 명단 추가·수정", "items": [
        "학생 명단에서 이름을 한 명씩 추가, 수정, 삭제할 수 있습니다. 강사 화면 왼쪽 아래의 접속 인원을 누르면 나옵니다",
        "이름을 고쳐도 접속 중인 학생은 끊기지 않고, 낸 투표와 답도 그대로 남습니다",
    ]},
    {"v": "1.10.0", "date": "2026-12-30", "title": "즉석 객관식·주관식 문제", "items": [
        "문제: 팝업 메시지에서 객관식이나 주관식 문제를 냅니다. 문제는 마크다운으로 적고, 학생 화면에는 코드·표·수식이 그려져 보입니다",
        "학생은 문제가 끝나기 전까지 답을 고쳐서 다시 낼 수 있습니다",
        "학생에게는 제출한 인원수와 자기 답만 보입니다. 모인 답과 제출자 명단은 강사만 봅니다",
    ]},
    {"v": "1.9.0", "date": "2026-12-29", "title": "실명제와 투표", "items": [
        "실명제: 강사가 학생 명단을 넣으면 학생은 접속할 때 자기 이름을 고릅니다. 명단은 강사 화면 왼쪽 아래의 접속 인원을 눌러 고칩니다",
        "같은 이름이 이미 접속 중이면 이전 연결을 종료하고 새로 연결할지 묻습니다",
        "투표: 팝업 메시지에서 질문과 항목을 보냅니다. 제한 시간과 중복 선택을 정할 수 있습니다",
        "투표 결과는 강사 화면에 바로 보이고, 학생에게는 투표가 끝난 뒤에 보입니다",
    ]},
    {"v": "1.8.0", "date": "2026-12-23", "title": "이미지와 큰 CSV도 보이게", "items": [
        "이미지 파일(png, jpg, gif, webp, bmp, svg)이 학생 목록에 나오고, 화면에서 보고 받을 수 있습니다",
        "노트북과 md 설명 글에 넣은 이미지 파일도 학생 화면에 보입니다",
        "300KB가 넘는 CSV와 TSV도 20MB까지 목록에 나옵니다. 화면에는 앞부분만 보이고, 받으면 전체가 들어 있습니다",
    ]},
    {"v": "1.7.0", "date": "2026-12-22", "title": "폴더 받기, 좁은 화면의 단추", "items": [
        "폴더 하나만 받을 수 있습니다. 파일 목록의 폴더 줄 오른쪽 단추를 누르거나, 폴더를 고른 뒤 내려받기 메뉴에서 받습니다",
        "내려받기 단추가 화면 너비와 상관없이 오른쪽 위에 늘 보입니다",
        "화면이 좁아 자리가 없는 단추는 가려지지 않고 오른쪽 위의 점 세 개 메뉴에 모입니다",
    ]},
    {"v": "1.6.0", "date": "2026-12-07", "title": "여기 보세요 알림을 얇게, 자동으로 숨기기", "items": [
        "여기 보세요 알림이 얇아졌습니다",
        "학생 화면의 보기 메뉴에서 알림이 10초나 30초 뒤에 사라지게 정할 수 있습니다. 줄 강조는 그대로 남습니다",
    ]},
    {"v": "1.5.0", "date": "2026-12-06", "title": "업데이트 내역 보기", "items": [
        "화면 왼쪽 위의 버전 번호를 누르면 업데이트 내역이 나옵니다",
        "버전이 바뀐 뒤 처음 열면 강사 화면과 내 자료 보기의 버전 번호 옆에 점이 뜹니다",
        "콘솔에서 --version으로 버전을, --release-notes로 업데이트 내역을 볼 수 있습니다",
    ]},
    {"v": "1.4.0", "date": "2026-12-06", "title": "학생 화면: 팝업 메시지와 여기 보세요 알림", "items": [
        "팝업 메시지: 강사가 링크, 코드, 마크다운, 글을 접속한 학생 모두에게 띄웁니다. 학생은 복사 버튼으로 가져가고, 팝업을 꺼 두면 종 모양에 안 읽은 개수만 뜹니다",
        "여기 보세요: 학생 화면을 옮기지 않고 알림만 띄웁니다. 알림을 누르면 그 줄로 갑니다",
        "학생이 코드를 드래그하는 동안에는 새로 저장된 내용을 미뤄 두었다가 선택이 풀리면 반영합니다",
        "글자 크기 버튼을 오른쪽 위에 늘 보이게 꺼냈습니다",
        "폴더 모두 접기 버튼이 학생 화면에도 보입니다",
    ]},
    {"v": "1.3.0", "date": "2026-12-06", "title": "내 자료 보기: 자료 받기와 모두 접기", "items": [
        "자료 받기: 보고 있는 폴더가 git 저장소이면 화면에서 최신 자료를 받습니다(git pull). 이 PC에서 고친 파일과 겹치면 받지 않고 이유를 알립니다",
        "열린 폴더를 한 번에 접는 모두 접기 버튼",
        "Windows에서 같은 포트에 서버가 여러 개 겹쳐 뜨던 문제를 고쳤습니다",
    ]},
    {"v": "1.2.0", "date": "2026-12-01", "title": "내 자료 보기", "items": [
        "내 자료 보기: 강사가 자기 수업 자료를 이 PC에서만 봅니다. 다른 PC에서는 접속되지 않고, 내 자료로 연 폴더는 학생 공유로 시작할 수 없습니다",
        "화면에서 폴더를 바꿀 수 있습니다",
        "마크다운의 콜아웃을 상자로 그리고, 옵시디언 링크([[문서]], ![[그림]])를 알아봅니다",
        "같은 폴더 안의 문서를 가리키는 링크는 화면 안에서 엽니다",
        "내 자료 보기에서는 md에 넣은 그림이 보이고 큰 교안(2MB까지)도 열립니다",
    ]},
    {"v": "1.1.0", "date": "2026-11-30", "title": "mac 지원", "items": [
        "mac에서 실행 창이 돌아갑니다. start_live_code.command를 더블클릭해 실행합니다",
        "공유 중에 창을 닫으면 창만 숨기고, Dock 아이콘으로 다시 엽니다",
    ]},
    {"v": "1.0.0", "date": "2026-11-30", "title": "첫 버전", "items": [
        "강사가 폴더에 저장한 코드를 학생 브라우저에 실시간으로 보여주는 읽기 전용 뷰어",
        "바뀐 줄 표시, 저장 이력, 노트북(.ipynb), 검색, 내려받기",
        "실행 창: 폴더 선택, 접속 주소와 QR, 일시정지, 접속 학생 목록",
    ]},
]


def release_notes(ver=""):
    """업데이트 내역을 마크다운으로. ver를 주면 그 버전의 항목만(GitHub 릴리즈 본문용), 없으면 전체."""
    ver = ver.lstrip("v")
    if ver:
        hit = [r for r in RELEASES if r["v"] == ver]
        return "\n".join("- " + i for i in hit[0]["items"]) if hit else ""
    return "\n\n".join(f"## v{r['v']} · {r['date']} · {r['title']}\n\n" + "\n".join("- " + i for i in r["items"])
                       for r in RELEASES)


ROOT: Path
JOIN_URL = ""
ADMIN = ""                       # 강사만 아는 값. 일시정지, "여기 보세요", 팝업 메시지에 필요하다
PRIVATE = False                  # 내 자료 보기: 이 PC의 브라우저에서만 열린다. 학생에게는 닿지 않는다
PRIV_PORT = 8790                 # 내 자료 보기의 기본 포트. 학생 공유(8000)와 겹치지 않게 멀리 둔다
DATA_DIR = None                  # 라이브러리와 저장 이력을 두는 곳
SHARE_ENV = False                # .env 파일도 보일지. 강사가 켤 때만 켜지고, 서버를 다시 띄우면 꺼진다
HIST_DIR = None                  # 이 공유 폴더의 저장 이력. None이면 디스크에 남기지 않는다
state = {"version": 0, "files": {}, "dirs": [], "last": None, "vseq": 0,
         "paused": False, "point": None, "offline": False, "mseq": 0, "pseq": 0}
log = deque(maxlen=100)          # (version, [(바뀐 파일, mtime ms)], 구조가 바뀌었는지)
cond = threading.Condition()
viewers = {}                     # 브라우저 id -> {"n": 열린 연결 수, "name", "ip", "since"}
msgs = deque(maxlen=20)          # 강사가 보낸 팝업 메시지. 메모리에만 두고 디스크에 남기지 않는다
ASK_KINDS = ("quiz", "short")    # 문제: 객관식, 주관식. 투표와 달리 학생에게는 끝난 뒤에도 제출한 인원수만 준다
MSG_KINDS = ("link", "code", "md", "text", "poll") + ASK_KINDS
votes = {}                       # 투표·문제 id -> {낸 사람: {"name", "pick": [항목 순번]}}. 주관식은 pick 대신 "text"
ANSWER_MAX = 2000                # 주관식 답의 최대 글자 수
POLL_OPTS = 20                   # 투표 항목의 최대 개수
ROSTER = ()                      # 실명제 명단. 비어 있으면 실명제가 꺼진 것이다
claims = {}                      # 이름 -> 그 이름으로 들어온 브라우저 id
kicked = {}                      # 같은 이름으로 다시 접속해서 끊긴 브라우저 id -> 이름
teachers = set()                 # 강사 토큰을 보여 준 브라우저 id
MSG_MAX = 100_000                # 팝업 메시지 한 개의 최대 글자 수

hist = {}                        # 경로 -> [Version, ...] 오래된 것부터
hist_bytes = 0
hist_lock = threading.RLock()
load_lock = threading.Lock()     # 같은 파일을 여러 요청이 동시에 읽지 않게
blobs = OrderedDict()            # 해시 -> (mime, bytes, 너비, 높이)
blob_bytes = 0
ver_seq = 0
journal = None                   # 저장 이력을 덧붙여 적는 파일
journal_bytes = 0

lib_lock = threading.Lock()
lib_cache = {}                   # 경로 -> (bytes, gzip)
lib_failed = {}                  # 경로 -> 마지막으로 실패한 시각

big_lock = threading.Lock()
big_file = (None, b"", "")       # 마지막으로 받아 간 큰 파일: ((경로, 시각, 크기), 내용, sha256)
zip_lock = threading.Lock()
pick_lock = threading.Lock()     # 폴더 고르기 창은 한 번에 하나만
zip_cache = {"version": None, "path": None}
zip_trash = []


# ---------------------------------------------------------------- 파일 감시

def is_env(name: str) -> bool:
    return name.startswith(".env")


def suffix(name: str) -> str:
    return os.path.splitext(name)[1].lower()


def name_ok(name: str) -> bool:
    if is_env(name):             # 강사가 켰을 때만 보인다(share_env). 키·인증서 파일은 켜도 빠진다
        return SHARE_ENV
    if name in EXCLUDE_NAMES or name.startswith("~$"):      # ~$는 엑셀·워드가 파일을 여는 동안 만드는 임시 파일
        return False
    ext = suffix(name)
    if PRIVATE and ext in (".png", ".jpg", ".jpeg", ".gif"):
        return False
    return ext not in EXCLUDE_SUFFIX


def size_limit(name: str) -> int:
    ext = suffix(name)
    if ext == ".ipynb":
        return NB_MAX_BYTES
    if ext in IMG_TYPES:
        return IMG_MAX_BYTES
    if ext in XLS_SUFFIX:
        return XLS_MAX_BYTES
    return DATA_MAX_BYTES if ext in DATA_SUFFIX else MAX_BYTES


def newest(files):
    """처음에 보여 줄, 가장 최근에 저장한 파일. 그림과 엑셀은 다른 파일이 없을 때만 고른다."""
    return max(files, key=lambda k: (suffix(k) not in QUIET_SUFFIX, files[k][0]), default=None)


def scan():
    """경로 -> (mtime_ns, 크기). scandir가 주는 stat을 그대로 써서 파일마다 따로 묻지 않는다."""
    files, dirs = {}, []
    stack = [("", str(ROOT))]
    while stack:
        prefix, path = stack.pop()
        try:
            it = os.scandir(path)
        except OSError:
            continue
        with it:
            for e in it:
                name = e.name
                try:
                    if e.is_dir(follow_symlinks=False):
                        if name not in EXCLUDE_DIRS:
                            dirs.append(prefix + name)
                            stack.append((prefix + name + "/", e.path))
                    elif e.is_file() and name_ok(name):
                        st = e.stat()
                        if st.st_size <= size_limit(name):
                            files[prefix + name] = (st.st_mtime_ns, st.st_size)
                except OSError:
                    continue
    dirs.sort()
    return files, dirs


def stat_sig(rel: str):
    try:
        st = os.stat(ROOT / rel)
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def watcher():
    base = 1.5 if PRIVATE else 0.3      # 내 자료는 자주 바뀌지 않으니 느긋하게 본다
    interval = base
    tries = {}                   # 아직 못 읽은 파일 -> 시도 횟수
    while True:
        time.sleep(interval)
        if state["paused"]:      # 일시정지 중에는 디스크를 보지 않는다. 풀리면 그동안의 변경이 한꺼번에 나간다
            continue
        t0 = time.perf_counter()
        env = SHARE_ENV
        files, dirs = scan()
        if env != SHARE_ENV:     # 훑는 사이에 .env 공유가 바뀌었다. 옛 규칙으로 본 것은 버린다
            continue
        # 폴더가 커서 훑는 데 오래 걸리면 그만큼 천천히 돈다
        interval = min(3.0, max(base, (time.perf_counter() - t0) * 10))
        with cond:
            old, old_dirs = state["files"], state["dirs"]
        if files == old and dirs == old_dirs:
            continue
        changed = [k for k, v in files.items() if old.get(k) != v]
        if changed:
            time.sleep(0.05)
        for k in list(changed):
            # 저장이 끝나지 않았거나 반쪽짜리 노트북이면 이번에는 알리지 않고 다음에 다시 본다
            n = tries.get(k, 0)
            ok = stat_sig(k) == files[k] and ensure(k, files[k], strict=n < 6) is not None
            if ok or n >= 10:
                tries.pop(k, None)
                continue
            tries[k] = n + 1
            changed.remove(k)
            if k in old:
                files[k] = old[k]
            else:
                del files[k]
        if files == old and dirs == old_dirs:
            continue
        changed.sort(key=lambda k: files[k][0])
        with cond:
            if state["paused"] or env != SHARE_ENV:  # 훑는 사이에 멈춤이 걸렸거나 .env 공유가 바뀌었으면 내보내지 않는다
                continue
            structure = files.keys() != old.keys() or dirs != old_dirs
            state["files"], state["dirs"] = files, dirs
            state["version"] += 1
            docs = [k for k in changed if suffix(k) not in QUIET_SUFFIX]
            if docs:             # 그림이나 엑셀이 저장됐다고(plt.savefig, to_excel 등) 따라가는 학생 화면을 옮기지 않는다
                state["last"] = docs[-1]
            log.append((state["version"], [(k, files[k][0] // 1_000_000) for k in changed], structure))
            cond.notify_all()


def share_env(on: bool):
    """.env 파일을 학생에게 보일지 바꾼다. 끄면 목록에서 바로 빼고, 읽어 둔 내용도 버린다."""
    global SHARE_ENV, hist_bytes
    with cond:
        SHARE_ENV = bool(on)
        gone = [] if SHARE_ENV else [k for k in state["files"] if is_env(k.rsplit("/", 1)[-1])]
        if gone:
            state["files"] = {k: v for k, v in state["files"].items() if k not in gone}
            state["version"] += 1
            if state["last"] in gone:
                state["last"] = None
            if state["point"] and state["point"]["path"] in gone:
                state["point"] = None
            log.append((state["version"], [], True))
        bump()
    if not SHARE_ENV:
        with hist_lock:
            for k in [k for k in hist if is_env(k.rsplit("/", 1)[-1])]:
                hist_bytes -= sum(v.size for v in hist.pop(k))


def warm(files):
    """수업 전 상태를 미리 읽어 둔다. 첫 저장부터 바뀐 줄을 보여주려면 필요하다."""
    for rel in sorted(files, key=lambda k: files[k][0], reverse=True):
        if hist_bytes > HIST_MAX_BYTES // 2:
            break
        ensure(rel, files[rel], strict=False)


# ---------------------------------------------------------------- 읽기

def safe_path(rel: str):
    try:
        p = (ROOT / rel).resolve()
    except (OSError, ValueError):
        return None
    if ROOT not in p.parents or not p.is_file():
        return None
    parts = p.relative_to(ROOT).parts
    if any(part in EXCLUDE_DIRS for part in parts[:-1]) or not name_ok(p.name):
        return None
    return p


def image_path(rel: str, name: str = ""):
    """md에 넣은 그림 파일을 찾는다. 공유 폴더 밖, 제외 폴더, 그림이 아닌 파일은 주지 않는다."""
    def ok(p):
        try:
            p = p.resolve()
        except (OSError, ValueError):
            return None
        if ROOT not in p.parents or p.suffix.lower() not in IMG_TYPES or not p.is_file():
            return None
        if any(part in EXCLUDE_DIRS for part in p.relative_to(ROOT).parts[:-1]):
            return None
        return p

    name = name.replace("\\", "/")
    for cand in (rel, name.lstrip("/")):          # 문서 기준 경로, 그다음 폴더 맨 위 기준 경로
        hit = ok(ROOT / cand) if cand else None
        if hit:
            return hit
    base = os.path.basename(name or rel)          # 옵시디언은 파일 이름만 적어도 보관함 어디서든 찾는다
    if os.path.splitext(base)[1].lower() in IMG_TYPES:
        for d, dirs, files in os.walk(ROOT):
            dirs[:] = [x for x in dirs if x not in EXCLUDE_DIRS]
            if base in files:
                return ok(Path(d) / base)
    return None


def decode(data: bytes):
    """텍스트면 본문을, 아니면 None을 돌려준다."""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):        # 파워셸의 > 는 UTF-16으로 쓴다
        try:
            return data.decode("utf-16").replace("\r\n", "\n")
        except UnicodeDecodeError:
            return None
    if b"\0" in data:
        return None
    # 윈도우에서 저장한 파일은 BOM 붙은 UTF-8이나 CP949(ANSI)일 수 있다
    for enc in ("utf-8-sig", "cp949"):
        try:
            return data.decode(enc).replace("\r\n", "\n")
        except UnicodeDecodeError:
            continue
    return None


def sha(s: str, n=16) -> str:
    return hashlib.sha1(s.encode("utf-8", "surrogatepass")).hexdigest()[:n]


def join(x) -> str:
    if isinstance(x, list):
        return "".join(s for s in x if isinstance(s, str))
    return x if isinstance(x, str) else ""


ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
BLOB_EXT = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp",
            "image/svg+xml": "svg"}
IMG_MIMES = tuple(BLOB_EXT)


def clean_text(s: str) -> str:
    s = ANSI.sub("", s)
    if "\r" in s:                # tqdm 같은 진행 막대는 마지막 상태만 남긴다
        s = "\n".join(line.rsplit("\r", 1)[-1] for line in s.replace("\r\n", "\n").split("\n"))
    if len(s) > OUT_MAX:
        s = s[:OUT_MAX * 2 // 3] + "\n… (중간 생략) …\n" + s[-OUT_MAX // 3:]
    return s


def keep_blob(h, mime, data, w, ht):
    global blob_bytes
    with hist_lock:
        if h not in blobs:
            blobs[h] = (mime, data, w, ht)
            blob_bytes += len(data)
            while blob_bytes > BLOB_MAX_BYTES and len(blobs) > 1:
                _, old = blobs.popitem(last=False)
                blob_bytes -= len(old[1])


def put_blob(src: str, mime: str):
    """이미지를 따로 보관하고 (해시, 너비, 높이)를 돌려준다. 같은 그림은 한 번만 저장된다."""
    h = sha(src, 20)
    with hist_lock:
        b = blobs.get(h)
        if b:
            blobs.move_to_end(h)
            return h, b[2], b[3]
    if mime == "image/svg+xml":
        data = src.encode("utf-8", "replace")
    else:
        try:
            data = base64.b64decode(src)
        except ValueError:
            data = b""
    w = ht = None
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        w, ht = struct.unpack(">II", data[16:24])
    keep_blob(h, mime, data, w, ht)
    if HIST_DIR is not None:     # 저장 이력과 함께 디스크에도 둔다
        f = HIST_DIR / "blobs" / f"{h}.{BLOB_EXT.get(mime, 'bin')}"
        try:
            if not f.exists():
                f.write_bytes(data)
        except OSError:
            pass
    return h, w, ht


def get_blob(h: str):
    with hist_lock:
        b = blobs.get(h)
    if b is None and HIST_DIR is not None and re.fullmatch(r"[0-9a-f]{20}", h):
        for mime, ext in BLOB_EXT.items():
            try:
                data = (HIST_DIR / "blobs" / f"{h}.{ext}").read_bytes()
            except OSError:
                continue
            keep_blob(h, mime, data, None, None)
            return mime, data
    return (b[0], b[1]) if b else None


def conv_output(o):
    if not isinstance(o, dict):
        return None
    t = o.get("output_type")
    if t == "stream":
        return {"k": "s", "e": 1 if o.get("name") == "stderr" else 0, "x": clean_text(join(o.get("text")))}
    if t == "error":
        tb = "\n".join(s for s in (o.get("traceback") or []) if isinstance(s, str))
        return {"k": "e", "x": clean_text(tb or f"{o.get('ename')}: {o.get('evalue')}")}
    data = o.get("data")
    if not isinstance(data, dict):
        return None
    meta = o.get("metadata") if isinstance(o.get("metadata"), dict) else {}
    for mime in IMG_MIMES:
        src = join(data.get(mime))
        if not src:
            continue
        h, w, ht = put_blob(src, mime)
        m = meta.get(mime) if isinstance(meta.get(mime), dict) else {}
        mw, mh = m.get("width"), m.get("height")
        if isinstance(mw, (int, float)) and mw > 0:      # 레티나 그림은 표시 크기가 따로 적혀 있다
            if isinstance(mh, (int, float)) and mh > 0:
                w, ht = mw, mh
            elif w and ht:
                w, ht = mw, round(ht * mw / w)
        out = {"k": "i", "h": h}
        if w and ht:
            out["w"], out["ht"] = w, ht
        return out
    plain = clean_text(join(data.get("text/plain")))
    html = join(data.get("text/html"))
    if html and len(html) <= HTML_MAX:
        return {"k": "h", "x": html, "p": plain}
    md = join(data.get("text/markdown")) or join(data.get("text/latex"))    # 수식 출력은 마크다운처럼 그린다
    if md:
        return {"k": "m", "x": md[:OUT_MAX]}
    return {"k": "t", "x": plain} if plain else None


def parse_nb(text: str):
    """노트북을 화면에 필요한 것만 남긴 셀 목록으로 바꾼다. 이미지는 put_blob으로 빠진다."""
    nb = json.loads(text)
    if not isinstance(nb, dict):
        raise ValueError("not a notebook")
    meta = nb.get("metadata") if isinstance(nb.get("metadata"), dict) else {}
    lang = ((meta.get("kernelspec") or {}).get("language")
            or (meta.get("language_info") or {}).get("name") or "python")
    cells = []
    for c in nb.get("cells") or []:
        if not isinstance(c, dict):
            continue
        src = join(c.get("source"))
        t = {"markdown": "md", "code": "code"}.get(c.get("cell_type"), "raw")
        cell = {"t": t, "s": src}
        if t == "code":
            n = c.get("execution_count")
            if isinstance(n, int):
                cell["n"] = n
            outs = []
            for o in c.get("outputs") or []:
                r = conv_output(o)
                if not r:
                    continue
                if r["k"] == "s" and outs and outs[-1]["k"] == "s" and outs[-1]["e"] == r["e"]:
                    outs[-1]["x"] = clean_text(outs[-1]["x"] + r["x"])
                else:
                    outs.append(r)
            if outs:
                cell["o"] = outs
        elif t == "md" and isinstance(c.get("attachments"), dict):
            att = {}
            for name, d in c["attachments"].items():
                if isinstance(d, dict):
                    for mime in IMG_MIMES:
                        if join(d.get(mime)):
                            att[name] = put_blob(join(d[mime]), mime)[0]
                            break
            if att:
                cell["a"] = att
        cell["h"] = sha(json.dumps(cell, sort_keys=True, ensure_ascii=False))
        cell["sh"] = sha(t + "\0" + src)
        cells.append(cell)
    return str(lang), cells


# ---------------------------------------------------------------- 저장 이력

class Version:
    __slots__ = ("id", "ts", "sig", "kind", "text", "cells", "lang", "key", "size", "at", "low", "resp")

    def __init__(self, sig, kind, text="", cells=None, lang=""):
        global ver_seq
        with hist_lock:
            ver_seq += 1
            self.id = ver_seq
        self.ts = sig[0] / 1e9
        self.sig, self.kind, self.text, self.cells, self.lang = sig, kind, text, cells, lang
        self.at = None           # 바로 앞 저장본과 처음 달라지는 줄(셀)
        self.resp = None         # (기준 저장본 id, 응답, gzip 응답, sig)
        if kind == "nb":
            self.key = sha("".join(c["h"] for c in cells))
            self.low = "\n".join(c["s"] for c in cells).lower()
            self.size = sum(len(c["s"]) + sum(len(o.get("x", "")) for o in c.get("o", ())) for c in cells)
        else:
            self.key = sha(text)
            self.low = text.lower()
            self.size = len(text)

    def lines(self):
        t = self.text.split("\n")
        if len(t) > 1 and t[-1] == "":
            t.pop()
        return t

    def flat(self):
        """비교 화면용 줄 목록. 노트북은 셀 본문만 이어 붙인다."""
        if self.kind != "nb":
            return self.lines()
        out = []
        for c in self.cells:
            out.append({"code": "▌ 코드 셀", "md": "▌ 마크다운 셀"}.get(c["t"], "▌ 셀"))
            out += c["s"].split("\n")
            out.append("")
        return out

    def record(self):
        d = {"ts": self.ts, "sig": list(self.sig), "kind": self.kind, "at": self.at}
        if self.kind == "nb":
            d["cells"], d["lang"] = self.cells, self.lang
        elif self.kind == "text":
            d["text"] = self.text
        return d


def is_cut(rel: str, sig) -> bool:
    return suffix(rel) in DATA_SUFFIX and sig[1] > MAX_BYTES


def build(rel: str, sig, strict: bool):
    p = safe_path(rel)
    if p is None:
        return None
    if suffix(rel) in IMG_TYPES:
        return Version(sig, "img")
    if suffix(rel) in XLS_SUFFIX:
        return Version(sig, "x")
    try:
        data = p.read_bytes()
    except OSError:              # 편집기가 쓰는 중이면 윈도우에서는 잠겨 있을 수 있다
        return None
    text = decode(data)
    if text is None:
        return Version(sig, "x")
    if rel.lower().endswith(".ipynb"):
        try:
            lang, cells = parse_nb(text)
            return Version(sig, "nb", cells=cells, lang=lang)
        except (ValueError, TypeError, AttributeError, KeyError):
            if strict:
                return None
    if is_cut(rel, sig):         # 큰 표는 앞부분만 들고 있는다. 줄 중간에서 자르지 않는다
        text = text[:DATA_HEAD]
        text = text[:text.rfind("\n") + 1] or text
    return Version(sig, "text", text=text)


def first_diff(a: Version, b: Version):
    if a.kind != b.kind:
        return 1
    if b.kind == "nb":
        have = {c["h"] for c in a.cells}
        return next((i for i, c in enumerate(b.cells, 1) if c["h"] not in have), None)
    x, y = a.lines(), b.lines()
    p = 0
    while p < len(x) and p < len(y) and x[p] == y[p]:
        p += 1
    return max(1, min(p + 1, len(y)))


def place(vs, ver, replace):
    """저장본을 목록에 넣는다. 디스크에서 다시 읽을 때도 같은 규칙을 쓴다."""
    global hist_bytes
    hist_bytes += ver.size
    if replace and vs:
        hist_bytes -= vs[-1].size
        vs[-1] = ver
    else:
        vs.append(ver)
    if len(vs) > MAX_VERSIONS:
        hist_bytes -= vs.pop(1).size                          # 처음 상태는 남긴다


def add_version(rel: str, ver: Version) -> Version:
    with hist_lock:
        vs = hist.setdefault(rel, [])
        if not vs:
            place(vs, ver, False)
            journal_write("a", rel, ver)
            return ver
        last = vs[-1]
        if last.kind == ver.kind and last.key == ver.key:     # 내용은 그대로, 저장 시각만 바뀜
            last.sig = ver.sig
            last.resp = None
            return last
        ver.ts = time.time()
        ver.at = first_diff(last, ver)
        replace = len(vs) >= 2 and last.ts - vs[-2].ts < MIN_GAP
        place(vs, ver, replace)
        journal_write("r" if replace else "a", rel, ver)
        return ver


def ensure(rel: str, sig, strict=False):
    """sig 시점의 저장본을 돌려준다. 없으면 파일을 읽어 이력에 넣는다."""
    with hist_lock:
        vs = hist.get(rel)
        if vs and vs[-1].sig == sig:
            return vs[-1]
    with load_lock:
        with hist_lock:
            vs = hist.get(rel)
            if vs and vs[-1].sig == sig:
                return vs[-1]
            if state["paused"]:  # 멈춘 동안에는 디스크의 새 내용을 읽어 내보내지 않는다
                return vs[-1] if vs else None
        ver = build(rel, sig, strict)
        if ver is None:
            return None
        ver = add_version(rel, ver)
        if PRIVATE:
            trim_cache(rel)
        return ver


def trim_cache(keep: str):
    """내 자료 보기: 열어 본 문서를 메모리에 오래 쌓아 두지 않는다. 오래전에 연 것부터 버린다."""
    global hist_bytes
    with hist_lock:
        while hist_bytes > HIST_MAX_BYTES and len(hist) > 1:
            rel = next(k for k in hist if k != keep)
            hist_bytes -= sum(v.size for v in hist.pop(rel))


def peek(rel: str, sig):
    """검색용. 이미 읽어 둔 것이 있으면 쓰고, 없으면 읽기만 하고 남기지 않는다."""
    with hist_lock:
        vs = hist.get(rel)
        if vs and vs[-1].sig == sig:
            return vs[-1]
    return build(rel, sig, False)


def find_version(rel: str, vid: str):
    with hist_lock:
        return next((v for v in hist.get(rel, []) if str(v.id) == vid), None)


def pick_base(rel: str, ver: Version):
    """ver와 견줄 저장본. 최신본은 1분쯤 전 것과, 옛 저장본은 바로 앞 것과 견준다."""
    with hist_lock:
        vs = hist.get(rel) or []
        try:
            i = vs.index(ver)
        except ValueError:
            return None
        if i == 0:
            return None
        if i < len(vs) - 1:
            return vs[i - 1]
        base = vs[0]
        for v in vs[:i]:
            if v.ts <= ver.ts - RECENT:
                base = v
        return base


def diff_lines(a, b):
    """b에서 바뀌거나 새로 생긴 줄 구간과, 줄이 지워진 자리(그 줄 바로 위)를 돌려준다. 1부터 센다."""
    n, m = len(a), len(b)
    p = 0
    while p < n and p < m and a[p] == b[p]:
        p += 1
    s = 0
    while s < n - p and s < m - p and a[n - 1 - s] == b[m - 1 - s]:
        s += 1
    a2, b2 = a[p:n - s], b[p:m - s]
    if not a2 and not b2:
        return [], []
    if not b2:
        return [], [p + 1]
    if not a2 or len(a2) * len(b2) > 1_000_000:
        return [[p + 1, p + len(b2)]], []
    chg, dels = [], []
    for tag, _, _, j1, j2 in difflib.SequenceMatcher(None, a2, b2, autojunk=False).get_opcodes():
        if tag in ("replace", "insert"):
            chg.append([p + j1 + 1, p + j2])
        elif tag == "delete":
            dels.append(p + j1 + 1)
    return chg, dels


def mark_cells(base_cells, cells):
    """바뀐 셀에 표시를 단다. c=1 본문이 바뀜(cl/cd: 셀 안에서 바뀐 줄), c=2 출력만 바뀜."""
    src = {c["sh"] for c in base_cells}
    full = {c["h"] for c in base_cells}
    pairs = {}                   # 지금 셀 순번 -> 고치기 전 셀
    sm = difflib.SequenceMatcher(None, [c["sh"] for c in base_cells], [c["sh"] for c in cells], autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "replace":
            for k in range(min(i2 - i1, j2 - j1)):
                pairs[j1 + k] = base_cells[i1 + k]
    out = []
    for j, c in enumerate(cells):
        if c["sh"] not in src:
            c = dict(c, c=1)
            old = pairs.get(j)
            if old is not None and old["t"] == c["t"]:
                c["cl"], c["cd"] = diff_lines(old["s"].split("\n"), c["s"].split("\n"))
        elif c["h"] not in full:
            c = dict(c, c=2)
        out.append(c)
    return out


def doc_payload(ver: Version, base, cut=False):
    key = base.id if base else 0
    cached = ver.resp
    if cached and cached[0] == key and cached[3] == ver.sig:
        return cached[1], cached[2]
    d = {"kind": ver.kind, "v": ver.id, "ts": int(ver.ts * 1000), "mt": ver.sig[0] // 1_000_000,
         "at": ver.at, "base": int(base.ts * 1000) if base else None}
    if ver.kind == "nb":
        d["lang"] = ver.lang
        d["cells"] = mark_cells(base.cells, ver.cells) if base and base.kind == "nb" else ver.cells
    elif ver.kind == "x":        # 화면에서 볼 수 없는 파일. 크기만 알려 준다
        d["size"] = ver.sig[1]
    elif ver.kind == "text":
        d["text"] = ver.text
        if cut:
            d["cut"] = ver.sig[1]
        if base and base.kind == "text":
            d["chg"], d["del"] = diff_lines(base.lines(), ver.lines())
    raw = json.dumps(d, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace")
    gz = gzip.compress(raw, 5) if len(raw) > 1024 else None
    ver.resp = (key, raw, gz, ver.sig)
    return raw, gz


def unified(a, b, ctx=3):
    """두 줄 목록의 차이를 [표시, a 줄 번호, b 줄 번호, 내용] 목록으로. 표시는 ' ', '+', '-', '@'(같은 줄 생략)."""
    if len(a) * len(b) > 25_000_000:
        return [["-", i, None, s] for i, s in enumerate(a, 1)] + [["+", None, j, s] for j, s in enumerate(b, 1)]
    rows, done = [], 0
    for group in difflib.SequenceMatcher(None, a, b, autojunk=False).get_grouped_opcodes(ctx):
        if group[0][3] > done:
            rows.append(["@", None, None, group[0][3] - done])
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                rows += [[" ", i1 + k + 1, j1 + k + 1, a[i1 + k]] for k in range(i2 - i1)]
            else:
                rows += [["-", i + 1, None, a[i]] for i in range(i1, i2)]
                rows += [["+", None, j + 1, b[j]] for j in range(j1, j2)]
        done = group[-1][4]
    if rows and done < len(b):
        rows.append(["@", None, None, len(b) - done])
    return rows


def search(q: str):
    ql = q.lower()
    with cond:
        files = sorted(state["files"].items())
    hits = []
    for rel, sig in files:
        ver = peek(rel, sig) if PRIVATE else ensure(rel, sig)
        if ver is None or ver.kind in ("x", "img") or ql not in ver.low:
            continue
        if ver.kind == "nb":     # 노트북은 셀 본문만 보고 번호는 셀 순번이다
            lines = [(i, line) for i, c in enumerate(ver.cells, 1) for line in c["s"].split("\n")]
        else:
            lines = enumerate(ver.lines(), 1)
        for n, line in lines:
            if ql in line.lower():
                hits.append({"path": rel, "line": n, "cell": ver.kind == "nb", "text": line.strip()[:200]})
                if len(hits) >= MAX_HITS:
                    return hits, True
    return hits, False


# ---------------------------------------------------------------- 저장 이력을 디스크에

def journal_write(op, rel, ver):
    """저장본 하나를 이력 파일 끝에 적는다. hist_lock을 잡은 채로 부른다."""
    global journal_bytes
    if journal is None or is_env(rel.rsplit("/", 1)[-1]):     # .env의 내용은 디스크에 남기지 않는다
        return
    line = json.dumps(dict(ver.record(), op=op, rel=rel), ensure_ascii=False) + "\n"
    try:
        journal.write(line)
        journal.flush()
    except (OSError, ValueError):
        return
    journal_bytes += len(line)
    if journal_bytes > 50_000_000 and journal_bytes > 3 * hist_bytes:   # 덮어쓴 저장본이 쌓였으면 정리
        journal_compact()


def journal_compact():
    """메모리에 있는 이력만 남기고 이력 파일을 다시 쓴다."""
    global journal, journal_bytes
    path, tmp = HIST_DIR / "journal.jsonl", HIST_DIR / "journal.tmp"
    with hist_lock:
        try:
            if journal is not None:
                journal.close()
            journal = None
            n = 0
            with open(tmp, "w", encoding="utf-8") as f:
                for rel, vs in hist.items():
                    if is_env(rel.rsplit("/", 1)[-1]):
                        continue
                    for v in vs:
                        n += f.write(json.dumps(dict(v.record(), op="a", rel=rel), ensure_ascii=False) + "\n")
            os.replace(tmp, path)
            journal, journal_bytes = open(path, "a", encoding="utf-8"), n
        except OSError:
            journal = None


def load_history():
    """지난번에 남긴 저장 이력을 읽어 들이고, 오래된 것과 안 쓰는 그림을 치운다."""
    global hist_bytes
    try:
        (HIST_DIR / "blobs").mkdir(parents=True, exist_ok=True)
        f = open(HIST_DIR / "journal.jsonl", encoding="utf-8")
    except FileNotFoundError:
        f = None
    except OSError:
        return False
    with hist_lock:
        for line in f or ():
            try:
                d = json.loads(line)
                ver = Version(tuple(d["sig"]), d["kind"], d.get("text", ""), d.get("cells"), d.get("lang", ""))
                ver.ts, ver.at = float(d["ts"]), d.get("at")
                place(hist.setdefault(d["rel"], []), ver, d.get("op") == "r")
            except (ValueError, KeyError, TypeError):
                continue         # 쓰다 만 줄은 건너뛴다
        if f:
            f.close()
        cutoff = time.time() - KEEP_DAYS * 86400
        used = set()
        for vs in hist.values():
            while len(vs) > 1 and vs[0].ts < cutoff:
                hist_bytes -= vs.pop(0).size
            for v in vs:
                for c in v.cells or ():
                    used.update(o["h"] for o in c.get("o", ()) if o.get("k") == "i")
                    used.update(c.get("a", {}).values())
    try:
        for p in (HIST_DIR / "blobs").iterdir():
            if p.stem not in used:
                p.unlink()
    except OSError:
        pass
    journal_compact()
    return journal is not None


# ---------------------------------------------------------------- 라이브러리, 내려받기

def lib_bytes(path: str):
    """화면용 라이브러리 파일. 디스크에 없으면 CDN에서 한 번 받아 둔다."""
    if path not in LIBS:
        return None
    hit = lib_cache.get(path)
    if hit:
        return hit
    with lib_lock:
        hit = lib_cache.get(path)
        if hit:
            return hit
        f = DATA_DIR / "lib" / path if DATA_DIR else None
        data = None
        try:
            data = f.read_bytes() if f else None
        except OSError:
            pass
        if not data:
            if time.time() - lib_failed.get(path, 0) < 60:       # 인터넷이 없을 때 매번 기다리지 않게
                return None
            try:
                req = urllib.request.Request(CDN + path, headers={"User-Agent": "live-code"})
                with urllib.request.urlopen(req, timeout=8) as r:
                    data = r.read()
            except (OSError, ValueError):
                lib_failed[path] = time.time()
                return None
            try:
                f.parent.mkdir(parents=True, exist_ok=True)
                tmp = f.with_name(f.name + ".tmp")
                tmp.write_bytes(data)
                os.replace(tmp, f)
            except (OSError, AttributeError):
                pass
        hit = lib_cache[path] = (data, None if path.endswith(".woff2") else gzip.compress(data, 6))
        return hit


def prefetch():
    """인터넷이 될 때 라이브러리를 모두 받아 둔다. 다 있으면 학생 쪽은 인터넷이 필요 없다."""
    state["offline"] = all([lib_bytes(p) is not None for p in LIBS])


def read_shared(p: Path):
    """받아 갈 파일의 (내용, sha256). 큰 파일은 하나만 메모리에 두고 같이 쓴다. 여럿이 한꺼번에 받아도 그만큼 늘어나지 않는다.
    파일을 연 채로 보내지 않는다. Windows에서는 그동안 강사가 저장하지 못할 수 있다."""
    global big_file
    with big_lock:
        st = p.stat()
        key = (str(p), st.st_mtime_ns, st.st_size)
        if big_file[0] == key:
            return big_file[1:]
        data = p.read_bytes()
        got = (data, hashlib.sha256(data).hexdigest())
        if len(data) > 1_000_000:
            big_file = (key, *got)
        return got


def write_zip(items) -> str:
    """(공유 폴더 기준 경로, zip 안의 이름)들을 임시 zip으로 묶는다. 공유에서 빠지는 파일은 safe_path가 거른다."""
    fd, tmp = tempfile.mkstemp(prefix="live_code_", suffix=".zip")
    with os.fdopen(fd, "wb") as f, zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED) as z:
        for rel, name in items:
            p = safe_path(rel)
            if p is None:
                continue
            try:                 # 그림과 엑셀은 이미 압축돼 있다. 또 압축하면 시간만 걸린다
                z.write(p, arcname=name, compress_type=zipfile.ZIP_STORED if suffix(rel) in QUIET_SUFFIX else None)
            except (OSError, ValueError):
                pass
    return tmp


def build_zip() -> str:
    with cond:
        version, files = state["version"], sorted(state["files"])
    with zip_lock:
        if zip_cache["version"] == version and zip_cache["path"] and os.path.exists(zip_cache["path"]):
            return zip_cache["path"]
        tmp = write_zip((rel, f"{ROOT.name}/{rel}") for rel in files)
        if zip_cache["path"]:
            zip_trash.append(zip_cache["path"])
        zip_cache["version"], zip_cache["path"] = version, tmp
        clean_zips()
        return tmp


def clean_zips(everything=False):
    for p in list(zip_trash) + ([zip_cache["path"]] if everything and zip_cache["path"] else []):
        try:
            os.remove(p)         # 누가 내려받는 중이면 윈도우에서는 실패한다. 다음에 다시 지운다
        except FileNotFoundError:
            pass
        except OSError:
            continue
        if p in zip_trash:
            zip_trash.remove(p)


git_lock = threading.Lock()


def git_run(*args, timeout=90):
    """보고 있는 폴더에서 git을 돌린다. (종료 코드, 출력)을 돌려주고 git이 없으면 코드가 None이다."""
    import subprocess
    # 로그인 창이 뜨면 아무도 못 보는 곳에서 멈춰 있게 된다. 묻지 말고 실패하게 한다
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never", LC_ALL="C")
    try:
        r = subprocess.run(["git", "-C", str(ROOT), "-c", "core.quotepath=false", *args], capture_output=True,
                           timeout=timeout, env=env, stdin=subprocess.DEVNULL,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except FileNotFoundError:
        return None, ""
    except subprocess.TimeoutExpired:
        return -1, "시간이 너무 오래 걸려 멈췄습니다."
    except OSError as e:
        return -1, str(e)
    return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace").strip()


def git_info():
    """보고 있는 폴더가 git 저장소인지. 저장소일 때만 화면에 "자료 받기"가 보인다."""
    code, out = git_run("rev-parse", "--abbrev-ref", "HEAD", timeout=10)
    return {"repo": code == 0, "branch": out.splitlines()[-1] if code == 0 and out else ""}


def git_pull():
    """보고 있는 폴더에서 git pull을 한다. 내 것을 덮어쓰지 않도록 빨리 감기(--ff-only)만 한다."""
    if not git_lock.acquire(blocking=False):
        return {"ok": False, "msg": "이미 받는 중입니다."}
    try:
        code, before = git_run("rev-parse", "HEAD", timeout=10)
        if code is None:
            return {"ok": False, "msg": "이 PC에 git이 설치되어 있지 않습니다."}
        if code != 0:
            return {"ok": False, "msg": "이 폴더는 git 저장소가 아닙니다."}
        code, out = git_run("pull", "--ff-only")
        if code != 0:
            low = out.lower()
            if "overwritten" in low or "local changes" in low:
                why = "이 PC에서 고친 파일이 받을 내용과 겹칩니다. 고친 내용을 정리한 뒤 다시 받으세요."
            elif "fast-forward" in low or "diverg" in low:
                why = "이 PC에만 있는 커밋이 있어 그대로 받을 수 없습니다. git에서 직접 합쳐야 합니다."
            elif "could not resolve host" in low or "unable to access" in low or "timed out" in low:
                why = "저장소에 연결하지 못했습니다. 인터넷 연결을 확인하세요."
            elif "authentication" in low or "terminal prompts disabled" in low or "permission denied" in low:
                why = "로그인이 필요합니다. 터미널에서 git pull을 한 번 해서 로그인해 두세요."
            else:
                why = "받지 못했습니다."
            return {"ok": False, "msg": why, "detail": out[-600:]}
        _, after = git_run("rev-parse", "HEAD", timeout=10)
        if after == before:
            return {"ok": True, "msg": "이미 최신입니다.", "files": []}
        _, names = git_run("diff", "--name-only", before, after, timeout=20)
        files = [n for n in names.splitlines() if n]
        return {"ok": True, "msg": f"파일 {len(files)}개를 받았습니다.", "files": files[:30], "more": max(0, len(files) - 30)}
    finally:
        git_lock.release()


def add_msg(body):
    """팝업 메시지를 하나 더하거나({"kind", "text", "lang"}) 지운다({"del": id}). 잘못된 값이면 오류 문구를 돌려준다."""
    with cond:
        if "del" in body:
            for m in list(msgs):
                if m["id"] == body["del"]:
                    msgs.remove(m)
                    votes.pop(m["id"], None)
            state["mseq"] += 1
            bump()
            return None
        if "end" in body:        # 투표·문제 끝내기
            for m in msgs:
                if m["id"] == body["end"] and m["id"] in votes:
                    m["closed"] = True
            state["mseq"] += 1
            bump()
            return None
        kind, text, lang = body.get("kind"), body.get("text"), body.get("lang") or ""
        if kind not in MSG_KINDS or not isinstance(text, str) or not isinstance(lang, str):
            return "잘못된 요청입니다."
        text = text.strip("\r\n") if kind in ("code", "md") + ASK_KINDS else text.strip()   # 코드는 첫 줄 들여쓰기를 살린다
        if not text.strip():
            return "보낼 내용이 없습니다."
        if len(text) > MSG_MAX:
            return f"너무 깁니다. {MSG_MAX:,}자까지 보낼 수 있습니다."
        if kind == "link" and not re.fullmatch(r"https?://[^\s<>\"]{1,2000}", text):
            return "링크는 http:// 나 https:// 로 시작하는 주소 하나만 보낼 수 있습니다."
        lang = lang.strip().lower() if re.fullmatch(r"\s*[\w+#.-]{0,20}\s*", lang) else ""
        # id는 밀리초 시각. 서버를 다시 띄워도 학생 브라우저가 기억한 "읽은 메시지"와 겹치지 않는다
        mid = max(int(time.time() * 1000), msgs[-1]["id"] + 1 if msgs else 0)
        m = {"id": mid, "kind": kind, "text": text, "lang": lang if kind == "code" else ""}
        if kind == "poll" or kind in ASK_KINDS:
            opts, secs = [] if kind == "short" else body.get("opts"), body.get("secs") or 0
            if not isinstance(opts, list) or not all(isinstance(o, str) for o in opts):
                return "잘못된 요청입니다."
            opts = list(dict.fromkeys(" ".join(o.split()) for o in opts if o.strip()))
            if kind != "short" and not 2 <= len(opts) <= POLL_OPTS:
                return f"항목은 서로 다르게 2개부터 {POLL_OPTS}개까지 넣을 수 있습니다."
            if any(len(o) > 200 for o in opts):
                return "항목 하나는 200자까지 넣을 수 있습니다."
            if type(secs) is not int or not (secs == 0 or 5 <= secs <= 86400):
                return "제한 시간은 5초부터 24시간까지 정할 수 있습니다."
            m.update(opts=opts, multi=bool(body.get("multi")), closed=False,
                     until=time.time() + secs if secs else 0)
            votes[mid] = {}
        msgs.append(m)
        for old in votes.keys() - {x["id"] for x in msgs}:       # 목록에서 밀려난 투표·문제
            del votes[old]
        state["mseq"] += 1
        bump()
    return None


def poll_open(m):
    return not m["closed"] and not (m["until"] and time.time() >= m["until"])


def msg_view(m, voter, admin):
    """화면에 줄 메시지. 투표 결과는 강사에게는 바로, 학생에게는 끝난 뒤에 준다. 누가 골랐는지는 강사만 본다.
    문제(객관식·주관식)는 학생에게 제출한 인원수와 자기 답만 준다. 끝난 뒤에도 같다."""
    if m["id"] not in votes:
        return m
    asked = m["kind"] in ASK_KINDS
    got, is_open = votes[m["id"]], poll_open(m)
    d = {k: m[k] for k in ("id", "kind", "text", "lang", "opts", "multi")}
    d["open"] = is_open
    # 학생 PC의 시계가 틀릴 수 있으니 끝나는 시각이 아니라 남은 시간을 준다
    d["left"] = max(0, int((m["until"] - time.time()) * 1000)) if is_open and m["until"] else None
    d["mine"] = got[voter]["text" if m["kind"] == "short" else "pick"] if voter in got else None
    if admin or asked or not is_open:
        d["voters"] = len(got)
    if m["kind"] == "short":
        if admin:
            d["answers"] = [{"name": v["name"], "text": v["text"]} for v in got.values()]
            d["rest"] = [n for n in ROSTER if n not in got]
        return d
    if admin or not (asked or is_open):
        d["counts"] = [sum(i in v["pick"] for v in got.values()) for i in range(len(m["opts"]))]
    if admin:
        d["who"] = [[v["name"] for v in got.values() if i in v["pick"]] for i in range(len(m["opts"]))]
        d["rest"] = [n for n in ROSTER if n not in got]
    return d


def voter_key(cid):
    """한 사람이 한 표를 갖게 하는 값. 실명제면 이름이고(이름을 못 골랐으면 None), 아니면 브라우저 id다."""
    return name_of(cid) if ROSTER else ("c:" + cid if cid else None)


def add_vote(body):
    """투표하거나 문제의 답을 낸다. 끝나기 전에 다시 내면 앞의 것을 바꾼다. 잘못되면 오류 문구를 돌려준다."""
    cid, pick, text = str(body.get("c") or "")[:40], body.get("pick"), body.get("text")
    with cond:
        m = next((m for m in msgs if m["id"] == body.get("id") and m["id"] in votes), None)
        what = "문제" if m and m["kind"] in ASK_KINDS else "투표"
        if m is None:
            return "지워진 투표나 문제입니다."
        if not poll_open(m):
            return f"끝난 {what}입니다."
        who = voter_key(cid)
        if who is None:
            return "이름을 먼저 골라 주세요."
        if m["kind"] == "short":
            if not isinstance(text, str) or not text.strip():
                return "답을 적어 주세요."
            text = text.replace("\r\n", "\n").strip("\n").rstrip()      # 코드로 답할 수 있으니 첫 줄 들여쓰기는 살린다
            if len(text) > ANSWER_MAX:
                return f"답은 {ANSWER_MAX:,}자까지 낼 수 있습니다."
            answer = {"text": text}
        elif (not isinstance(pick, list) or not all(type(i) is int and 0 <= i < len(m["opts"]) for i in pick)
                or not pick or (len(set(pick)) > 1 and not m["multi"])):
            return "항목을 골라 주세요."
        else:
            answer = {"pick": sorted(set(pick))}
        got = votes[m["id"]]
        if who not in got and len(got) >= 1000:
            return "더 받을 수 없습니다."
        got[who] = {"name": who if ROSTER else (viewers.get(cid) or {}).get("name") or "이름 없음", **answer}
        state["pseq"] += 1
        bump()
    return None


def name_of(cid):
    return next((n for n, c in claims.items() if c == cid), None)


def online(cid):
    return viewers.get(cid, {}).get("n", 0) > 0


def join_as(cid, name, force):
    """실명제에서 이름을 차지한다. 다른 브라우저가 그 이름으로 접속 중이면 force일 때만 그쪽을 끊고 들어간다."""
    with cond:
        if not cid or name not in ROSTER:
            return {"ok": False, "why": "list"}
        old = claims.get(name)
        if old and old != cid:
            if online(old):
                if not force:
                    return {"ok": False, "why": "taken"}
                if len(kicked) > 500:
                    kicked.clear()
                kicked[old] = name
        for n in [n for n, c in claims.items() if c == cid]:
            del claims[n]
        claims[name] = cid
        kicked.pop(cid, None)
        bump()
        return {"ok": True}


def roster_file() -> Path:
    return DATA_DIR / "roster.json"


def clean_roster(names):
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        return ()
    return tuple(dict.fromkeys(n for n in (" ".join(x.split())[:30] for x in names) if n))[:200]


def load_roster():
    """실명제 명단을 읽는다. 학생 실명이라 코드(공개 저장소)에 넣지 않고 이 PC의 설정 자리에만 둔다."""
    global ROSTER
    try:
        ROSTER = clean_roster(json.loads(roster_file().read_text(encoding="utf-8-sig")).get("names"))
    except FileNotFoundError:
        ROSTER = ()
    except (OSError, ValueError, AttributeError):
        ROSTER = ()
        print(f"학생 명단을 읽지 못했습니다. 실명제 없이 시작합니다: {roster_file()}")


def set_roster(names):
    global ROSTER
    new = clean_roster(names)
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = roster_file().with_suffix(".tmp")
        tmp.write_text(json.dumps({"names": new}, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, roster_file())
    except OSError:
        return "명단을 저장하지 못했습니다."
    with cond:
        ROSTER = new
        for n in [n for n in claims if n not in new]:
            del claims[n]
        bump()
    return None


def edit_roster(body):
    """명단에서 한 사람씩 고친다. {"add": 이름들} | {"rename": [전, 뒤]} | {"del": 이름}. (알릴 말, 오류) 중 하나만 채워 돌려준다."""
    with cond:
        if "add" in body:
            new = clean_roster(re.split(r"[\n,]", body["add"]) if isinstance(body["add"], str) else None)
            if not new:
                return None, "추가할 이름을 적어 주세요."
            fresh = [n for n in new if n not in ROSTER]
            if not fresh:
                return None, "이미 명단에 있는 이름입니다."
            if len(ROSTER) + len(fresh) > 200:
                return None, "명단은 200명까지 넣을 수 있습니다."
            err = set_roster([*ROSTER, *fresh])
            return (None, err) if err else (f"{', '.join(fresh)} 추가했습니다" if len(fresh) < 4 else f"{len(fresh)}명을 추가했습니다", None)
        if "del" in body:
            if body["del"] not in ROSTER:
                return None, "명단에 없는 이름입니다."
            err = set_roster([n for n in ROSTER if n != body["del"]])
            return (None, err) if err else (f"{body['del']} 삭제했습니다", None)
        pair = body.get("rename")
        if not isinstance(pair, list) or len(pair) != 2 or pair[0] not in ROSTER:
            return None, "명단에 없는 이름입니다."
        old, new = pair[0], clean_roster([pair[1]])
        if not new:
            return None, "새 이름을 적어 주세요."
        new = new[0]
        if new == old:
            return "그대로입니다", None
        if new in ROSTER:
            return None, "이미 명단에 있는 이름입니다."
        # 접속 중인 학생이 끊기지 않고, 낸 표와 답도 그 사람 것으로 남도록 이름표를 함께 바꾼다
        cid = claims.get(old)
        if cid:
            claims[new] = cid
        err = set_roster([new if n == old else n for n in ROSTER])
        if err:
            claims.pop(new, None)
            return None, err
        for mid, got in votes.items():
            votes[mid] = {new if k == old else k: dict(v, name=new) if k == old else v for k, v in got.items()}
        for c in [c for c, n in kicked.items() if n == old]:
            kicked[c] = new
        state["pseq"] += 1
        bump()
        return f"{old} → {new} 고쳤습니다", None


def viewer_list():
    with cond:
        return sorted(({"name": v["name"], "ip": v["ip"], "since": int(v["since"] * 1000)} for v in viewers.values()),
                      key=lambda v: v["since"])


def bump():
    """접속자, 일시정지, 가리키기 상태가 바뀌었음을 모든 화면에 알린다. cond를 잡은 채로 부른다."""
    state["vseq"] += 1
    cond.notify_all()


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 75                 # 끊긴 연결이 스레드를 붙잡고 있지 않게

    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="text/plain; charset=utf-8", gz=None, headers=(), cache="no-store"):
        data = body.encode("utf-8") if isinstance(body, str) else body
        zipped = False
        if "gzip" in self.headers.get("Accept-Encoding", ""):
            if gz is None and len(data) > 1024 and ctype.startswith(("text/", "application/json")):
                gz = gzip.compress(data, 5)
            if gz is not None:
                data, zipped = gz, True
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        if zipped:
            self.send_header("Content-Encoding", "gzip")
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, obj):
        self.send(200, json.dumps(obj, ensure_ascii=False, separators=(",", ":")),
                  "application/json; charset=utf-8")

    def not_found(self):
        self.send(404, "not found")

    def is_admin(self):
        return bool(ADMIN) and hmac.compare_digest(self.headers.get("X-Admin", "").encode(), ADMIN.encode())

    def client_ip(self):
        ip = self.client_address[0]
        if ip in ("127.0.0.1", "::1"):                  # 터널을 거치면 원래 주소가 머리말에 온다
            ip = self.headers.get("Cf-Connecting-Ip", ip)
        return ip[:45]

    def allowed(self):
        """내 자료 보기는 이 PC의 브라우저가 localhost로 연 요청만 받는다.
        터널을 거쳤거나 다른 이름으로 들어온 요청은 거절한다."""
        if not PRIVATE:
            return True
        port = self.server.server_address[1]
        ok = (self.client_address[0] == "127.0.0.1"
              and self.headers.get("Host", "") in (f"localhost:{port}", f"127.0.0.1:{port}")
              and not any(self.headers.get(h) for h in ("Cf-Connecting-Ip", "X-Forwarded-For", "Forwarded")))
        if not ok:
            self.close_connection = True
            self.send(403, "이 PC에서만 열 수 있습니다")
        return ok

    def do_GET(self):
        if not self.allowed():
            return
        u = urlparse(self.path)
        qs = parse_qs(u.query)
        arg = lambda k: qs.get(k, [""])[0]
        route = u.path
        if route == "/":
            return self.send(200, PAGE_RAW, "text/html; charset=utf-8", gz=PAGE_GZ)
        if route.startswith("/lib/"):
            hit = lib_bytes(route[5:])
            if hit is None:
                return self.not_found()
            return self.send(200, hit[0], LIB_TYPES.get(os.path.splitext(route)[1], "application/octet-stream"),
                             gz=hit[1], cache="public, max-age=31536000, immutable")
        if route == "/api/state":
            with cond:
                body = {"version": state["version"], "root": ROOT.name, "join": JOIN_URL,
                        "files": [[k, v[0] // 1_000_000] for k, v in sorted(state["files"].items())],
                        "dirs": state["dirs"], "last": state["last"], "viewers": len(viewers),
                        "paused": state["paused"], "point": state["point"], "private": PRIVATE,
                        "mseq": state["mseq"], "ver": VERSION, "env": SHARE_ENV}
            return self.send_json(body)
        if route == "/api/status":   # 실행 창(live_code_app.pyw)이 1초마다 묻는다
            with cond:
                last = state["last"]
                sig = state["files"].get(last)
                body = {"root": ROOT.name, "join": JOIN_URL, "viewers": len(viewers),
                        "files": len(state["files"]), "last": last, "paused": state["paused"],
                        "offline": state["offline"], "saved": HIST_DIR is not None,
                        "last_ms": sig[0] // 1_000_000 if sig else None, "private": PRIVATE, "ver": VERSION,
                        "env": SHARE_ENV}
            if PRIVATE:
                body["path"] = str(ROOT)
            if self.is_admin():
                body["names"] = viewer_list()
            return self.send_json(body)
        if route == "/api/admin":
            return self.send_json({"ok": self.is_admin()})
        if route == "/api/releases":
            return self.send_json({"version": VERSION, "releases": RELEASES})
        if route == "/api/folders" and PRIVATE:
            return self.send_json(self.folders())
        if route == "/api/git" and PRIVATE:
            return self.send_json(git_info())
        if route == "/api/msgs" and not PRIVATE:
            with cond:
                who, admin = voter_key(arg("c")[:40]), self.is_admin()
                return self.send_json({"msgs": [msg_view(m, who, admin) for m in msgs], "mseq": state["mseq"]})
        if route == "/api/roster" and not PRIVATE:
            with cond:
                return self.send_json({"names": ROSTER, "on": [n for n, c in claims.items() if online(c)]})
        if route == "/api/viewers":
            if not self.is_admin():
                return self.send(403, "forbidden")
            return self.send_json({"viewers": viewer_list()})
        if route == "/api/doc":
            return self.doc(arg("path"), arg("v"))
        if route == "/api/diff":
            return self.diff(arg("path"), arg("a"), arg("b"))
        if route == "/api/history":
            with hist_lock:
                vs = [{"v": v.id, "ts": int(v.ts * 1000)} for v in hist.get(arg("path"), []) if v.kind not in ("x", "img")]
            return self.send_json({"versions": vs})
        if route == "/api/blob":
            return self.blob(arg("h"), arg("path"))
        if route == "/api/img":
            return self.img(arg("path"), arg("name"))
        if route == "/api/raw":
            return self.raw(arg("path"))
        if route == "/api/sum":
            return self.raw(arg("path"), only_sum=True)
        if route == "/api/zip":
            return self.zip()
        if route == "/api/dirzip":     # /api/zip으로 시작하면 옛 확장이 "전체 받기"로 알아듣는다. 이름을 바꾸지 말 것
            return self.dirzip(arg("dir"))
        if route == "/api/search":
            q = arg("q").strip()
            if len(q) < 2:
                return self.send_json({"hits": [], "more": False})
            hits, more = search(q)
            return self.send_json({"hits": hits, "more": more})
        if route == "/events":
            return self.events(arg("c"), arg("n"), arg("a") == "1")
        self.not_found()

    def do_POST(self):
        if not self.allowed():
            return
        if PRIVATE and urlparse(self.path).path == "/api/quit" and self.headers.get("X-Live-Code") == "1":
            self.close_connection = True          # 화면의 "끝내기". 다른 사이트는 이 머리말을 붙여 보낼 수 없다
            self.send_json({"ok": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        route = urlparse(self.path).path
        if not 0 <= n <= (MSG_MAX * 4 if route == "/api/msg" else 30_000 if route == "/api/vote" else 10_000):   # 팝업 메시지와 주관식 답은 길 수 있다
            self.close_connection = True
            return self.send(413, "too large")
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            body = {}
        if PRIVATE and route == "/api/folder" and self.headers.get("X-Live-Code") == "1" and isinstance(body, dict):
            return self.folder(body)
        if PRIVATE and route == "/api/git/pull" and self.headers.get("X-Live-Code") == "1":
            return self.send_json(git_pull())     # 화면의 "자료 받기"
        if route in ("/api/join", "/api/vote") and not PRIVATE and isinstance(body, dict):    # 학생도 보내는 것
            if route == "/api/vote":
                err = add_vote(body)
                return self.send_json({"ok": not err, "msg": err or ""})
            cid = str(body.get("c") or "")[:40]
            if self.is_admin() and cid:
                with cond:
                    teachers.add(cid)
                return self.send_json({"ok": True})
            return self.send_json(join_as(cid, str(body.get("name") or ""), body.get("force") is True))
        if not self.is_admin() or not isinstance(body, dict):
            return self.send(403, "forbidden")
        if route == "/api/roster" and not PRIVATE:
            done, err = ("저장했습니다", set_roster(body["names"])) if "names" in body else edit_roster(body)
            with cond:
                return self.send_json({"ok": not err, "msg": err or done, "names": ROSTER, "on": [n for n, c in claims.items() if online(c)]})
        if route == "/api/pause":
            with cond:
                state["paused"] = bool(body.get("on"))
                bump()
            return self.send_json({"paused": state["paused"]})
        if route == "/api/env" and not PRIVATE:
            share_env(bool(body.get("on")))
            return self.send_json({"env": SHARE_ENV})
        if route == "/api/point":
            rel, n = body.get("path"), body.get("n")
            with cond:
                if isinstance(rel, str) and rel in state["files"] and isinstance(n, int) and 0 < n < 10_000_000:
                    state["point"] = {"id": state["vseq"] + 1, "path": rel, "n": n}
                else:
                    state["point"] = None
                bump()
            return self.send_json({"point": state["point"]})
        if route == "/api/msg" and not PRIVATE:
            err = add_msg(body)
            return self.send_json({"ok": not err, "msg": err or ""})
        self.not_found()

    def folders(self, msg=""):
        cur = str(ROOT)
        seen = dict.fromkeys([cur] + [str(f) for f in private_folders()])
        return {"current": cur, "msg": msg,
                "recent": [{"path": f, "name": Path(f).name or f, "parent": str(Path(f).parent),
                            "ok": f == cur or Path(f).is_dir()} for f in seen]}

    def folder(self, body):
        """내 자료 보기에서 폴더를 바꾸거나, 새로 고르거나, 목록에서 지운다."""
        known = [f for f in private_folders()]
        if body.get("forget"):
            gone = Path(str(body["forget"]))
            if gone != ROOT:
                save_private([f for f in known if f != gone])
            return self.send_json(self.folders())
        if body.get("pick"):
            if not pick_lock.acquire(blocking=False):
                return self.send_json(self.folders("폴더 고르기 창이 이미 열려 있습니다"))
            try:
                path = tk_ask(ASK_FOLDER)
            finally:
                pick_lock.release()
            if not path:
                return self.send_json(self.folders())
            new = Path(path).expanduser().resolve()
        else:
            new = Path(str(body.get("path") or ""))
            if new not in known:                  # 화면에서는 목록에 있는 폴더로만 바꿀 수 있다
                return self.send_json(self.folders("목록에 없는 폴더입니다"))
        if not new.is_dir():
            return self.send_json(self.folders("폴더를 찾을 수 없습니다"))
        if new != ROOT:
            switch_root(new)
        self.send_json(self.folders())

    def current(self, rel):
        with cond:
            sig = state["files"].get(rel)
        return ensure(rel, sig) if sig is not None else None

    def doc(self, rel, vid):
        ver = find_version(rel, vid) if vid else self.current(rel)
        with cond:
            shared = rel in state["files"]
        if ver is None or not shared:
            return self.not_found()
        raw, gz = doc_payload(ver, pick_base(rel, ver), is_cut(rel, ver.sig))
        self.send(200, raw, "application/json; charset=utf-8", gz=gz)

    def diff(self, rel, a, b):
        old = find_version(rel, a)
        new = find_version(rel, b) if b else self.current(rel)
        with cond:
            shared = rel in state["files"]
        if old is None or new is None or not shared or {"x", "img"} & {old.kind, new.kind}:
            return self.not_found()
        self.send_json({"kind": "diff", "nb": new.kind == "nb", "a": int(old.ts * 1000), "b": int(new.ts * 1000),
                        "ts": int(new.ts * 1000), "mt": new.sig[0] // 1_000_000,
                        "rows": unified(old.flat(), new.flat())})

    def blob(self, h, rel):
        b = get_blob(h)
        if b is None and rel and not state["paused"]:   # 메모리에서 밀려났으면 지금 파일에서 다시 꺼낸다
            p = safe_path(rel)
            if p is not None and rel.lower().endswith(".ipynb"):
                try:
                    parse_nb(decode(p.read_bytes()) or "")
                except (OSError, ValueError, TypeError, AttributeError, KeyError):
                    pass
                b = get_blob(h)
        if b is None:
            return self.not_found()
        self.send(200, b[1], b[0], cache="public, max-age=31536000, immutable",
                  headers=(("X-Content-Type-Options", "nosniff"),
                           ("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'")))

    def img(self, rel, name):
        if state["paused"]:
            return self.send(423, "일시정지 중에는 볼 수 없습니다")
        p = image_path(rel, name)
        try:
            if p is None or p.stat().st_size > IMG_MAX_BYTES:
                return self.not_found()
            data = p.read_bytes()
        except OSError:
            return self.not_found()
        self.send(200, data, IMG_TYPES[p.suffix.lower()], cache="private, max-age=60",
                  headers=(("X-Content-Type-Options", "nosniff"),
                           ("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'")))

    def attach(self, name):
        return ("Content-Disposition", "attachment; filename*=UTF-8''" + quote(name))

    def raw(self, rel, only_sum=False):
        """파일을 그대로 준다. only_sum이면 내용 대신 sha256만 준다(확장이 내 파일과 같은지 볼 때)."""
        if state["paused"]:
            return self.send(423, "일시정지 중에는 내려받을 수 없습니다")
        p = safe_path(rel)
        try:
            if p is None or p.stat().st_size > size_limit(p.name):
                return self.not_found()
            data, digest = read_shared(p)
        except OSError:
            return self.not_found()
        if only_sum:
            return self.send_json({"sha256": digest, "size": len(data)})
        self.send(200, data, "application/octet-stream", headers=(self.attach(p.name),))

    def zip(self):
        if state["paused"]:
            return self.send(423, "일시정지 중에는 내려받을 수 없습니다")
        try:
            f = open(build_zip(), "rb")
        except OSError:
            return self.send(500, "zip failed")
        self.send_zip(f, ROOT.name)

    def dirzip(self, d):
        """고른 폴더 하나(하위 폴더 포함)만 zip으로 준다. 목록에 있는 파일만 담는다."""
        if state["paused"]:
            return self.send(423, "일시정지 중에는 내려받을 수 없습니다")
        d = d.strip("/")
        with cond:
            files = sorted(f for f in state["files"] if d and f.startswith(d + "/"))
        if not files:
            return self.not_found()
        name = d.rsplit("/", 1)[-1]
        tmp = None
        try:
            tmp = write_zip((rel, name + rel[len(d):]) for rel in files)
            self.send_zip(open(tmp, "rb"), name)
        finally:
            if tmp:
                try:
                    os.remove(tmp)
                except OSError:
                    pass

    def send_zip(self, f, name):
        with f:
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Length", str(os.fstat(f.fileno()).st_size))
            self.send_header("Cache-Control", "no-store")
            self.send_header(*self.attach(name + ".zip"))
            self.end_headers()
            while True:
                chunk = f.read(1 << 16)
                if not chunk:
                    break
                self.wfile.write(chunk)

    def turned_away(self, cid, teacher):
        """실명제에서 이 연결을 끊어야 하면 화면에 알릴 말을, 아니면 None을 돌려준다. cond를 잡은 채로 부른다."""
        if not ROSTER or teacher or name_of(cid):
            return None
        return {"kicked": kicked[cid]} if cid in kicked else {"need": True}

    def events(self, cid, name, teacher=False):
        cid = cid[:40] or f"conn-{id(self)}"
        teacher = teacher and cid in teachers
        name = " ".join(name.split())[:30]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        # 강사 화면과 학생 화면을 한 브라우저에서 같이 열어도 따로 센다
        key = cid + "#t" if teacher else cid
        with cond:
            away = self.turned_away(cid, teacher)
            if not away:
                if ROSTER and not teacher:
                    name = name_of(cid)
                v = viewers.setdefault(key, {"n": 0, "name": name, "ip": self.client_ip(), "since": time.time()})
                v["n"] += 1
                v["name"] = name
                bump()
        if away:
            try:
                self.wfile.write(("data: " + json.dumps(away, ensure_ascii=False) + "\n\n").encode("utf-8"))
            except OSError:
                pass
            return
        seen = vseen = None
        quiet = 0
        try:
            while True:
                with cond:
                    cond.wait_for(lambda: state["version"] != seen or state["vseq"] != vseen, timeout=4)
                    msg = {}
                    away = self.turned_away(cid, teacher)
                    if ROSTER and not teacher and not away and key in viewers:
                        viewers[key]["name"] = name_of(cid)      # 이름을 바꿨거나 실명제가 켜졌다
                    v = state["version"]
                    if v != seen:
                        changed, structure = {}, False
                        if seen is None:
                            msg["init"] = True
                        else:
                            for ver, ch, st in log:
                                if ver > seen:
                                    changed.update(ch)
                                    structure = structure or st
                        msg.update(v=v, changed=list(changed.items()), structure=structure,
                                   last=state["last"] if changed or seen is None else None)
                        seen = v
                    if state["vseq"] != vseen:
                        vseen = state["vseq"]
                        msg.update(viewers=len(viewers), paused=state["paused"], point=state["point"], mseq=state["mseq"],
                                   env=SHARE_ENV)
                        # 문제에 답한 인원수. 학생 화면이 숫자만 바꾸면 되도록 메시지 전체를 다시 받게 하지 않는다
                        msg["subs"] = {m["id"]: len(votes[m["id"]]) for m in msgs if m["kind"] in ASK_KINDS and m["id"] in votes}
                        if ROSTER and not teacher:
                            msg["you"] = name_of(cid)            # 강사가 이름을 고치면 학생 화면의 이름도 따라 바뀐다
                        if teacher:
                            msg["pseq"] = state["pseq"]
                if away:
                    self.wfile.write(("data: " + json.dumps(away, ensure_ascii=False) + "\n\n").encode("utf-8"))
                    return
                # 학생이 탭을 닫았는지 본다. 읽을 것이 있는데 비어 있으면 끊긴 연결이다
                if select.select([self.connection], [], [], 0)[0] and not self.connection.recv(1024):
                    return
                if msg:
                    self.wfile.write(("data: " + json.dumps(msg, ensure_ascii=False) + "\n\n").encode("utf-8"))
                else:
                    quiet += 1
                    if quiet % 4:
                        continue
                    self.wfile.write(b": ping\n\n")
                self.wfile.flush()
        except OSError:
            return
        finally:
            with cond:
                v = viewers.get(key)
                if v:
                    v["n"] -= 1
                    if v["n"] <= 0:
                        del viewers[key]
                bump()


PAGE = r"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Live Code</title>
<link id="hl-dark" rel="stylesheet" href="/lib/highlight.js/11.9.0/styles/github-dark.min.css">
<link id="hl-light" rel="stylesheet" href="/lib/highlight.js/11.9.0/styles/github.min.css" disabled>
<script defer src="/lib/highlight.js/11.9.0/highlight.min.js"></script>
<style>
:root{--bg:#0f1115;--panel:#151821;--hover:#1c202b;--line:#242937;--fg:#d7dae0;--mut:#7d8590;--acc:#4c8dff;--accbg:#4c8dff22;--ok:#3fb950;--bad:#f85149;--warn:#d29922;--hit:#f2cc6033;--hitln:#38321c;--chg:#13261b;--rem:#2d1619;--ptbg:#1b2c4d;--chgsoft:#3fb95014;--fs:14px;--lh:22px;--sw:280px;
--mono:ui-monospace,SFMono-Regular,"Cascadia Code",Consolas,"D2Coding",monospace}
:root[data-theme=light]{--bg:#fff;--panel:#f6f7f9;--hover:#eceef2;--line:#e1e4ea;--fg:#1f2328;--mut:#6b7280;--acc:#1f6feb;--accbg:#1f6feb1a;--ok:#1a7f37;--warn:#9a6700;--hit:#fff3b0;--hitln:#fff3b0;--chg:#e6ffec;--rem:#ffebe9;--ptbg:#ddeaff;--chgsoft:#1a7f3712}
*{box-sizing:border-box}
html,body{height:100%}
body{margin:0;background:var(--bg);color:var(--fg);font:13px/1.5 -apple-system,"Segoe UI","Malgun Gothic",sans-serif;display:flex;overflow:hidden}
button{font:inherit;color:var(--fg);background:transparent;border:1px solid var(--line);border-radius:6px;height:28px;padding:0 10px;cursor:pointer;white-space:nowrap;flex-shrink:0}
button:hover{background:var(--hover)}
button:focus-visible,a:focus-visible,input:focus-visible{outline:2px solid var(--acc);outline-offset:1px}
button.on{background:var(--accbg);border-color:var(--acc);color:var(--acc)}
button.icon{width:28px;padding:0}
aside{width:var(--sw);flex-shrink:0;background:var(--panel);display:flex;flex-direction:column;min-height:0}
#grip{width:5px;margin:0 -2px;flex-shrink:0;cursor:col-resize;z-index:6;border-left:1px solid var(--line);background-clip:content-box}
#grip:hover,#grip.drag{background:var(--acc)}
body.noside aside,body.noside #grip{display:none}
.brand{display:flex;align-items:center;gap:8px;padding:12px 12px 8px;font-weight:600;letter-spacing:.02em}
.brand span.name{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.dot{width:8px;height:8px;border-radius:50%;background:var(--ok);flex-shrink:0}
.dot.off{background:var(--bad)}
body.paused .dot:not(.off){background:var(--warn)}
.conn{font-weight:400;font-size:11px;color:var(--mut);white-space:nowrap}
#ver{position:relative;height:20px;padding:0 6px;font-size:11px;font-weight:400;color:var(--mut);letter-spacing:0}
#ver:hover{color:var(--fg)}
#ver.new::after{content:"";position:absolute;top:-3px;right:-3px;width:7px;height:7px;border-radius:50%;background:var(--acc)}
#rbody{overflow:auto;min-height:0;flex:1 1 auto}
.rel{padding:12px 0;border-top:1px solid var(--line)}
.rel:first-child{border-top:0;padding-top:0}
.rel h3{margin:0 0 6px;font-size:14px;display:flex;gap:8px;align-items:baseline;flex-wrap:wrap}
.rel h3 b{font-family:var(--mono)}
.rel h3 i{font-style:normal;font-weight:400;font-size:12px;color:var(--mut)}
.rel h3 em{font-style:normal;font-weight:600;font-size:11px;color:var(--acc);border:1px solid var(--acc);border-radius:10px;padding:0 7px}
.rel ul{margin:0;padding-left:20px;line-height:1.6;font-size:13.5px}
.search{padding:0 12px 10px;position:relative}
.search input,.card input{width:100%;height:30px;border-radius:6px;border:1px solid var(--line);background:var(--bg);color:var(--fg);padding:0 26px 0 10px;font:inherit;outline:none}
.search input:focus,.card input:focus{border-color:var(--acc)}
.search b{position:absolute;right:56px;top:5px;color:var(--mut);cursor:pointer;display:none;font-weight:400}
.search{display:flex;gap:6px}
.search input{flex:1;min-width:0}
#collapse{display:inline-flex;align-items:center;justify-content:center;width:30px;height:30px;color:var(--mut)}
#collapse:hover{color:var(--fg)}
#nav{flex:1;overflow:auto;padding-bottom:12px;font-size:13px}
.foot{display:flex;align-items:center;gap:6px;padding:8px 12px;border-top:1px solid var(--line);color:var(--mut);font-size:12px}
.foot #viewers{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
body.admin #viewers{cursor:pointer;text-decoration:underline dotted}
#me{max-width:110px;overflow:hidden;text-overflow:ellipsis}
.row{display:flex;align-items:center;gap:4px;height:26px;padding-right:10px;cursor:pointer;white-space:nowrap;user-select:none}
.row:hover{background:var(--hover)}
.row.on{background:var(--accbg);color:var(--acc)}
.row .car{width:14px;text-align:center;color:var(--mut);font-size:10px;flex-shrink:0}
.row .nm{overflow:hidden;text-overflow:ellipsis}
.row.dir .nm{font-weight:600}
.row.sel{box-shadow:inset 2px 0 var(--acc)}
.dz{margin-left:auto;display:none;align-items:center;justify-content:center;width:24px;height:22px;border-radius:5px;color:var(--mut);flex-shrink:0}
.dz:hover{background:var(--accbg);color:var(--acc)}
.row.dir:hover .dz,.row.sel .dz,.dz:focus-visible{display:inline-flex}
.row .new+.dz{margin-left:0}
body.paused .dz{display:none!important}
.row .new{width:6px;height:6px;border-radius:50%;background:var(--ok);margin-left:auto;flex-shrink:0}
.sec{padding:10px 12px 4px;font-size:11px;color:var(--mut);text-transform:uppercase;letter-spacing:.06em}
.hitf{padding:6px 12px 2px;font-family:var(--mono);font-size:12px;color:var(--mut);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hit{display:flex;gap:8px;padding:2px 12px 2px 20px;cursor:pointer;font-family:var(--mono);font-size:12px;white-space:nowrap}
.hit:hover{background:var(--hover)}
.hit i{color:var(--mut);font-style:normal;min-width:28px;text-align:right;flex-shrink:0}
.hit span{overflow:hidden;text-overflow:ellipsis}
mark{background:var(--hit);color:inherit;border-radius:2px}
.empty{padding:16px 12px;color:var(--mut)}
main{flex:1;min-width:0;display:flex;flex-direction:column}
header{display:flex;align-items:center;gap:6px;height:44px;padding:0 10px;border-bottom:1px solid var(--line);flex-shrink:0;overflow-x:auto;overflow-y:hidden;scrollbar-width:none}
header::-webkit-scrollbar{display:none}
#pin{display:flex;align-items:center;gap:6px;flex-shrink:0;position:sticky;right:-10px;margin-right:-10px;padding:0 10px 0 6px;height:100%;background:var(--bg);box-shadow:-10px 0 10px -6px var(--bg)}
.fsg{display:inline-flex;align-items:center;border:1px solid var(--line);border-radius:6px;height:28px;flex-shrink:0}
.fsg button{border:0;height:26px;width:30px;padding:0;font-size:12px;border-radius:5px}
.fsg b{min-width:22px;text-align:center;font-weight:400;color:var(--mut);font-size:12px}
#mbox{position:relative;width:32px;padding:0;display:inline-flex;align-items:center;justify-content:center}
#mcount{position:absolute;top:-1px;right:-4px;min-width:15px;height:15px;border-radius:8px;background:var(--bad);color:#fff;font-size:10px;line-height:15px;padding:0 3px;display:none;font-weight:700}
.ov{display:none!important}
#more{display:none;width:30px;padding:0;font-weight:700}
#dl{display:inline-flex;align-items:center;gap:5px}
#mbox.ring{animation:ring .5s 4}
@keyframes ring{0%,100%{transform:rotate(0)}25%{transform:rotate(-14deg)}75%{transform:rotate(14deg)}}
#mtog:not(.on){color:var(--mut)}
#msend{display:none}
body.admin #msend{display:inline-block}
body.admin #mtog{display:none}
body.private #mtog,body.private #mbox,body.private #msend{display:none!important}
#crumb{flex:1;min-width:60px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-family:var(--mono);color:var(--mut)}
#crumb b{color:var(--fg)}
#when{color:var(--mut);font-size:12px;border-color:transparent;padding:0 6px;display:none}
#when:hover{border-color:var(--line)}
#priv,#quit,#privnote,#fold,#gitpull{display:none}
body.private .foot{flex-wrap:wrap}
body.private.git #privnote{flex-basis:100%}
body.private.git #gitpull{display:inline-block}
.gitout{max-width:300px;white-space:pre-wrap;word-break:break-all;font-family:var(--mono);font-size:11px;color:var(--mut);padding:4px 10px 6px}
body.private{--acc:#e8a13a;--accbg:#e8a13a22;border-top:4px solid var(--acc)}
:root[data-theme=light] body.private{--acc:#b45309;--accbg:#b453091a}
body.private #viewers,body.private #me,body.private #join,body.private #follow,body.private #pause,body.private #envb{display:none!important}
body.private #priv{display:inline-block;color:var(--acc);border:1px solid var(--acc);background:var(--accbg);border-radius:999px;padding:1px 10px;font-size:12px;font-weight:600;white-space:nowrap;flex-shrink:0}
body.private #privnote{display:block;flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
body.private #quit,body.private #fold{display:inline-block}
.mi.gone span{color:var(--mut);text-decoration:line-through}
body.private .brand .name::before{content:"내 자료 · ";color:var(--acc)}
#pchip{display:none;color:var(--warn);border:1px solid var(--warn);border-radius:999px;padding:1px 10px;font-size:12px;white-space:nowrap;flex-shrink:0}
body.paused #pchip{display:inline-block}
#pause,#envb{display:none}
body.admin #envb{display:inline-block}
body.env #envb{border-color:var(--bad);color:var(--bad)}
body.admin #pause{display:inline-block}
body.paused #pause{border-color:var(--warn);color:var(--warn)}
#pic{display:none;padding:14px;text-align:center}
#pic .nov{margin:12vh auto 0;max-width:420px;padding:28px 20px;border:1px solid var(--line);border-radius:10px;background:var(--panel)}
#pic .nov b{display:block;font-size:16px;word-break:break-all}
#pic .nov p{color:var(--mut);margin:8px 0 18px}
#pic .nov a.big{height:40px;padding:0 22px;font-weight:700}
#pic img{max-width:100%;height:auto;background:#fff;border-radius:4px}
#code .cut{position:sticky;left:0;width:max-content;max-width:80vw;white-space:normal;padding:12px 16px;color:var(--mut);font-family:inherit}
#banner{display:none;align-items:center;gap:10px;padding:6px 12px;background:var(--accbg);border-bottom:1px solid var(--line);font-size:12px}
#banner span{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#banner button{height:24px}
.codebox{flex:1;min-height:0;position:relative;display:flex}
#scroll{flex:1;overflow:auto;position:relative}
#code{min-width:max-content;min-height:100%;padding:12px 0;font-family:var(--mono);font-size:var(--fs);line-height:var(--lh);tab-size:var(--tab,4);white-space:pre;--gd:2}
.ln{position:relative;padding-right:24px;min-height:var(--lh)}
.ln::before{content:attr(data-n);position:sticky;left:0;display:inline-block;width:calc(var(--gd)*1ch + 28px);padding-right:12px;margin-right:4px;text-align:right;color:var(--mut);background:var(--bg);user-select:none;-webkit-user-select:none}
#code.wrap{min-width:0;white-space:pre-wrap;overflow-wrap:anywhere}
#code.wrap .ln{padding-left:calc(var(--gd)*1ch + 32px)}
#code.wrap .ln::before{position:absolute;left:0;margin:0}
body.admin #code:not(.diff) .ln::before{cursor:pointer}
body.admin #code:not(.diff) .ln:hover::before{color:var(--acc)}
.ln.chg,.ln.chg::before,.ln.add,.ln.add::before{background:var(--chg)}
.ln.chg::before,.ln.add::before{color:var(--ok);box-shadow:inset 3px 0 var(--ok)}
.ln.rem,.ln.rem::before{background:var(--rem)}
.ln.rem::before{color:var(--bad);box-shadow:inset 3px 0 var(--bad)}
.ln.gap{color:var(--mut);font-style:italic;background:var(--panel)}
.ln.gap::before{background:var(--panel)}
.ln.hit,.ln.hit::before{background:var(--hitln)}
.ln.point,.ln.point::before{background:var(--ptbg)}
.ln.point::before{color:var(--acc);box-shadow:inset 4px 0 var(--acc);font-weight:700}
.ln.del::after,.ln.delb::after,.l.del::after,.l.delb::after{content:"";position:absolute;left:0;right:0;top:0;height:2px;background:var(--bad);opacity:.75}
.ln.delb::after,.l.delb::after{top:auto;bottom:0}
@keyframes pulse{0%,100%{box-shadow:0 0 0 0 transparent}50%{box-shadow:0 0 0 5px var(--accbg)}}
#pill{position:absolute;right:20px;bottom:20px;background:var(--acc);color:#fff;border:0;border-radius:999px;height:34px;padding:0 16px;box-shadow:0 4px 16px #0006;display:none;z-index:5;max-width:80%;overflow:hidden;text-overflow:ellipsis}
#pill:hover{background:var(--acc);filter:brightness(1.1)}
#nb{display:none;max-width:1000px;padding:16px 24px 80px}
.cell{margin-bottom:14px;border-left:3px solid transparent;padding-left:8px}
.cell.flash{border-left-color:var(--acc);background:var(--hit)}
.cell.chg1{border-left-color:var(--ok);background:var(--chgsoft)}
.cell.chgl{border-left-color:var(--ok)}
.cell.chg2{border-left-color:var(--acc)}
.cell.point{border-left-color:var(--acc);background:var(--ptbg);border-radius:0 6px 6px 0;animation:pulse 1s 3}
.cell.code{display:flex;gap:8px}
.cnt{width:44px;flex-shrink:0;text-align:right;color:var(--mut);font-family:var(--mono);font-size:12px;padding-top:9px}
body.admin .cnt{cursor:pointer}
body.admin .cnt:hover{color:var(--acc)}
.cbody{flex:1;min-width:0}
.src{position:relative;background:var(--panel);border:1px solid var(--line);border-radius:6px}
.src pre,pre.out,pre.plain{margin:0;font-family:var(--mono);font-size:var(--fs);line-height:var(--lh);tab-size:4}
.src pre{tab-size:var(--tab,4)}
.src pre{padding:8px 0;overflow-x:auto;min-height:calc(var(--lh) + 16px)}
.ls{display:block;min-width:max-content;font:inherit}
.l{position:relative;padding:0 12px}
.l.chg{background:var(--chg);box-shadow:inset 3px 0 var(--ok)}
.cc,.pt{position:absolute;top:5px;right:6px;height:22px;padding:0 8px;font-size:11px;background:var(--panel);opacity:0;z-index:1}   /* 코드 줄(.l)이 위치를 잡고 있어, 올리지 않으면 첫 줄이 단추를 덮는다 */
.src:hover .cc,.cell.md:hover>.cc,.cc:focus-visible{opacity:1}
.cell.md{position:relative}
.cell.md>.cc{top:0;right:0;font-family:inherit;line-height:1.5}
.pt{display:none;left:8px;right:auto;top:2px;font-family:inherit;line-height:1.5}
body.admin .cell.md>.pt{display:block}
body.admin .cell.md:hover>.pt,.pt:focus-visible{opacity:1}
@media (hover:none){.cc,.pt{opacity:1}.dz{display:inline-flex}}
.out{padding:6px 12px;overflow:auto;max-height:420px}
pre.out,pre.plain{white-space:pre-wrap;word-break:break-word}
.out.err{color:var(--bad)}
.out img{max-width:100%;height:auto;background:#fff;border-radius:4px}
.cell.md{padding-left:60px;font-size:calc(var(--fs) + 1px);line-height:1.7}
.cell.md.doc{padding-left:8px}
.cell.md h1,.cell.md h2,.cell.md h3,.cell.md h4{margin:.9em 0 .4em;line-height:1.3}
.cell.md p,.cell.md ul,.cell.md ol{margin:.4em 0}
.cell.md code,.out code{font-family:var(--mono);background:var(--panel);border:1px solid var(--line);border-radius:4px;padding:0 4px;font-size:.92em}
.cell.md pre,.out pre{background:var(--panel);border:1px solid var(--line);border-radius:6px;padding:8px 12px;overflow-x:auto;line-height:1.55}
.cell.md pre code,.out pre code{border:0;padding:0;background:none}
.cell.md img{max-width:100%;height:auto}
.cell.md a{color:var(--acc)}
.cell.md blockquote{margin:.4em 0;padding-left:12px;border-left:3px solid var(--line);color:var(--mut)}
.callout{--co:#4c8dff;margin:.6em 0;border:1px solid var(--line);border-left:4px solid var(--co);border-radius:6px;background:color-mix(in srgb,var(--co) 7%,transparent)}
.co-g{--co:#8b949e}.co-c{--co:#39c5cf}.co-p{--co:#a371f7}.co-k{--co:#3fb950}.co-w{--co:#d29922}.co-r{--co:#f85149}
.co-t{padding:6px 12px;font-weight:600;color:var(--co)}
summary.co-t{cursor:pointer}
.co-t a{color:inherit}
.co-b{padding:0 12px 6px}
.co-b>:first-child{margin-top:0}
.co-b>:last-child{margin-bottom:0}
.callout:not([open])>.co-b:empty{display:none}
.katex-display{overflow-x:auto;overflow-y:hidden;padding:2px 0}
#nb table{border-collapse:collapse;font-size:12.5px;margin:.4em 0}
#nb th,#nb td{padding:4px 10px;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap}
#nb th{background:var(--panel)}
#pop{position:fixed;z-index:30;display:none;background:var(--panel);border:1px solid var(--line);border-radius:8px;box-shadow:0 8px 28px #0007;padding:6px;min-width:190px;max-height:70vh;overflow:auto}
.ph{padding:4px 10px 6px;font-size:11px;color:var(--mut);letter-spacing:.04em;max-width:280px;white-space:normal}
.mi{display:flex;align-items:center;gap:10px;padding:6px 10px;border-radius:6px;cursor:pointer;white-space:nowrap;color:var(--fg);text-decoration:none}
.mi:hover{background:var(--hover)}
.mi.on{color:var(--acc)}
.mi.plain{cursor:default}
.mi span{flex:1}
.mi i{font-style:normal;color:var(--mut);font-size:11px}
.mi .ck{width:14px;color:var(--acc)}
.mi button{height:22px;padding:0 8px;font-size:11px}
.modal{position:fixed;inset:0;z-index:40;display:none;align-items:center;justify-content:center;background:#000a;padding:16px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:24px;max-width:min(92vw,460px);width:100%;text-align:center}
.card h2{margin:0 0 4px;font-size:16px}
.card p{margin:0 0 14px;color:var(--mut)}
.card input{height:36px;padding:0 12px;margin-bottom:14px;text-align:center;font-size:15px}
.card .btns{display:flex;gap:8px;justify-content:center}
#jurl{font-family:var(--mono);font-size:clamp(16px,4.6vw,24px);font-weight:600;word-break:break-all;user-select:all;margin-bottom:16px}
#qr{margin:0 auto 16px;width:min(70vw,300px)}
#qr svg{display:block;width:100%;height:auto;border-radius:8px}
#shade{display:none}
/* 선택 중이라 미뤄 둔 새 저장 내용 */
#defer{display:none;align-items:center;gap:10px;padding:6px 12px;background:color-mix(in srgb,var(--warn) 16%,var(--bg));border-bottom:1px solid var(--warn);font-size:13px}
#defer span{flex:1;min-width:0}
#defer button{height:26px;border-color:var(--warn);color:var(--warn);font-weight:600}
/* "여기 보세요" 알림 */
#ptoast{position:absolute;top:10px;left:50%;transform:translateX(-50%);z-index:6;display:none;align-items:center;gap:8px;max-width:calc(100% - 24px);background:var(--acc);color:#fff;border-radius:9px;padding:3px 4px 3px 12px;box-shadow:0 4px 16px #0008;font-size:13px;font-weight:600;line-height:1.3;cursor:pointer;animation:ptin .25s ease-out,ptpulse 1.1s .25s 3}
#pttext{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#ptoast button{border:0;flex-shrink:0}
#ptgo{background:#fff;color:#1f2937;height:22px;padding:0 10px;font-size:12px;font-weight:700;border-radius:6px}
#ptgo:hover{background:#fff;filter:brightness(.94)}
#ptx{color:#fff;width:22px;height:22px;padding:0;font-size:12px}
#ptx:hover{background:#fff3}
@keyframes ptin{from{opacity:0;transform:translate(-50%,-12px)}to{opacity:1;transform:translate(-50%,0)}}
@keyframes ptpulse{0%,100%{box-shadow:0 6px 24px #0009,0 0 0 0 transparent}50%{box-shadow:0 6px 24px #0009,0 0 0 8px var(--accbg)}}
/* 팝업 메시지 */
.card.wide{max-width:min(94vw,860px);text-align:left;display:flex;flex-direction:column;gap:12px;max-height:88vh}
.mhead{display:flex;align-items:center;gap:10px}
.mhead h2{margin:0}
.mhead span{color:var(--mut);font-size:12px;flex:1}
#mbody{overflow:auto;min-height:0;flex:1 1 auto}
.mlink{display:block;font-size:clamp(16px,3vw,20px);font-weight:600;color:var(--acc);word-break:break-all;padding:18px;border:1px solid var(--line);border-radius:8px;background:var(--bg)}
pre.mcode{margin:0;background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:12px 14px;font-family:var(--mono);font-size:var(--fs);line-height:var(--lh);tab-size:4;overflow:auto;white-space:pre}
pre.mtext{margin:0;white-space:pre-wrap;word-break:break-word;font:inherit;font-size:15px;line-height:1.6}
pre.mtext a{color:var(--acc)}
#mbody .cell.md{margin:0;padding-left:0}
.mbtns{display:flex;gap:8px;justify-content:flex-end;flex-wrap:wrap}
.mbtns .big{height:40px;padding:0 22px;font-size:15px;font-weight:700}
a.big{display:inline-flex;align-items:center;border-radius:6px;text-decoration:none;background:var(--acc);color:#fff;border:1px solid var(--acc)}
a.big:hover{filter:brightness(1.1)}
button.big.on{background:var(--acc);color:#fff}
.seg{display:flex;gap:6px;flex-wrap:wrap}
#ctext{width:100%;min-height:240px;resize:vertical;background:var(--bg);color:var(--fg);border:1px solid var(--line);border-radius:6px;padding:10px;font-family:var(--mono);font-size:13px;line-height:1.5;tab-size:4;outline:none}
#ctext:focus{border-color:var(--acc)}
.crow{display:flex;gap:10px;align-items:center;min-height:30px}
.card #clang{width:260px;height:30px;margin:0;text-align:left;font-size:13px;padding:0 10px}
#cerr{color:var(--bad);font-size:13px;flex:1}
/* 투표 */
#cpoll{display:none;flex-direction:column;gap:8px}
#copt{width:100%;min-height:120px;resize:vertical;background:var(--bg);color:var(--fg);border:1px solid var(--line);border-radius:6px;padding:10px;font:inherit;font-size:14px;line-height:1.6;outline:none}
#copt:focus{border-color:var(--acc)}
.crow label{display:inline-flex;align-items:center;gap:6px;cursor:pointer}
.card .crow input[type=number]{width:64px;height:30px;margin:0;font-size:13px;padding:0 6px}
.card input[type=checkbox],.card input[type=radio]{width:17px;height:17px;margin:0;padding:0;flex-shrink:0;accent-color:var(--acc)}
.pq{font-weight:600}
.popts{display:flex;flex-direction:column;gap:8px;margin-top:14px}
.popt{display:flex;align-items:center;gap:10px;padding:10px 12px;border:1px solid var(--line);border-radius:8px;background:var(--bg);font-size:15px;cursor:pointer;word-break:break-word}
.popt:hover,.popt:has(input:checked){border-color:var(--acc)}
.pres{position:relative;padding:10px 12px;border:1px solid var(--line);border-radius:8px;background:var(--bg);font-size:15px;overflow:hidden}
.pres.mine{border-color:var(--acc)}
.pres .bar{position:absolute;inset:0 auto 0 0;background:var(--accbg)}
.pres .t{position:relative;display:flex;gap:10px;word-break:break-word}
.pres .t span{flex:1}
.pres small{position:relative;display:block;color:var(--mut);font-size:12px;margin-top:4px}
.pinfo{margin:12px 0 0!important;font-size:13px}
/* 문제(객관식·주관식) */
#aq{padding-bottom:2px}
#aq p{color:inherit;font-size:inherit}
#aq table{border-collapse:collapse;margin:.6em 0}
#aq th,#aq td{border:1px solid var(--line);padding:4px 12px}
.popt .oh,.pres .oh{flex:1;min-width:0}
.oh code{font-family:var(--mono);background:var(--panel);border:1px solid var(--line);border-radius:4px;padding:0 4px;font-size:.92em}
.pans{width:100%;min-height:110px;resize:vertical;margin-top:14px;background:var(--bg);color:var(--fg);border:1px solid var(--line);border-radius:8px;padding:10px 12px;font:inherit;font-size:15px;line-height:1.6;outline:none}
.pans:focus{border-color:var(--acc)}
.ans{white-space:pre-wrap;word-break:break-word}
/* 실명제: 이름 고르기 */
#glist{display:grid;grid-template-columns:repeat(auto-fill,minmax(110px,1fr));gap:8px;max-height:50vh;overflow:auto;margin-bottom:14px}
#glist:empty{display:none}
#glist button{height:44px;font-size:15px;padding:0 4px;display:flex;flex-direction:column;align-items:center;justify-content:center;line-height:1.2}
#glist button.busy{color:var(--mut)}
#glist small{font-size:10px;color:var(--ok)}
#gmodal{z-index:50}
.rrow{display:flex;gap:8px;align-items:center;padding:4px 0}
.rrow>span{flex:1;min-width:0;word-break:break-word}
.rrow small{color:var(--ok);font-size:11px;margin-left:8px}
.card .rrow input{flex:1;min-width:0;height:32px;margin:0;text-align:left;font-size:14px;padding:0 10px}
.rrow button{height:30px;flex-shrink:0}
#rlist{max-height:46vh;overflow:auto;margin-top:6px}
#rlist .rrow{border-top:1px solid var(--line)}
#rlist button.sure{color:var(--bad);border-color:var(--bad)}
#rnames{width:100%;min-height:260px;resize:vertical;background:var(--bg);color:var(--fg);border:1px solid var(--line);border-radius:6px;padding:10px;font:inherit;font-size:14px;line-height:1.6;outline:none}
.mi .mprev{max-width:340px;overflow:hidden;text-overflow:ellipsis}
.mi b.new{color:var(--bad);font-size:10px}
@media (max-width:760px){
  aside{position:absolute;z-index:10;top:0;bottom:0;left:0;width:min(62%,280px);box-shadow:0 0 24px #0008}
  #grip{display:none}
  body:not(.noside) #shade{display:block;position:fixed;inset:0;z-index:9;background:#0003}
  .dirp,#dl span{display:none}
  #dl{width:32px;padding:0;justify-content:center}
  #nb{padding:12px 10px 80px}.cnt{display:none}.cell.md{padding-left:8px}
}
</style></head><body>
<aside>
  <div class="brand"><span class="dot" id="dot"></span><span class="name" id="root">Live Code</span><span class="conn" id="conn"></span><button id="ver" title="업데이트 내역" aria-label="업데이트 내역" style="display:none"></button></div>
  <div class="search"><input id="q" placeholder="파일·내용 검색  (Ctrl+K)" autocomplete="off" spellcheck="false" aria-label="파일·내용 검색"><b id="qx">✕</b><button class="icon" id="collapse" title="열린 폴더 모두 접기" aria-label="열린 폴더 모두 접기"><svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 2.5l4 4 4-4M4 13.5l4-4 4 4"/></svg></button></div>
  <div id="nav"></div>
  <div class="foot"><span id="viewers"></span><button id="me" title="강사에게 보이는 내 이름 바꾸기">이름 입력</button><button id="join" title="학생에게 보여줄 접속 주소와 QR 코드">접속 QR</button><span id="privnote" title="이 PC의 브라우저에서만 열립니다">학생에게 공유 안 됨</span><button id="gitpull" title="이 폴더에서 git pull을 해서 최신 자료를 받습니다">자료 받기</button><button id="fold" title="볼 폴더를 바꿉니다">폴더 바꾸기</button><button id="quit" title="내 자료 보기를 끝냅니다">끝내기</button></div>
</aside>
<div id="grip" title="끌어서 폭 조절"></div>
<div id="shade"></div>
<main>
  <header>
    <button class="icon" id="side" title="파일 목록 열기/닫기" aria-label="파일 목록 열기/닫기">☰</button>
    <div id="crumb">파일을 고르세요</div>
    <span id="priv" title="이 PC의 브라우저에서만 열립니다. 다른 PC에서는 접속되지 않습니다">내 자료 · 이 PC에서만 보임</span>
    <span id="pchip" title="강사가 공유를 잠시 멈췄습니다. 다시 시작하면 그동안 바뀐 내용이 한꺼번에 보입니다">일시정지됨</span>
    <button id="when" title="저장 이력 보기"></button>
    <button id="mdp" style="display:none" title="마크다운을 문서처럼 보기">미리보기</button>
    <button id="pause" title="학생 화면을 지금 상태로 멈춰 둡니다">일시정지</button>
    <button id="envb" title=".env 파일을 학생에게 보일지 정합니다. 보통은 꺼 둡니다(키·인증서 파일은 켜도 보이지 않습니다)">.env 숨김</button>
    <button id="msend" title="접속한 학생 모두에게 링크, 코드, 마크다운을 팝업으로 보냅니다">팝업 메시지</button>
    <button id="follow" class="on" title="강사가 저장한 파일과 바뀐 자리로 자동 이동">강사 따라가기</button>
    <button id="view" title="줄바꿈, 바뀐 곳 표시, 화면 밝기">보기</button>
    <button id="copy">복사</button>
    <div id="pin">
      <button id="more" title="자리가 없어 안 보이는 단추들" aria-label="단추 더 보기">⋯</button>
      <button id="dl" title="파일, 고른 폴더, 전체를 내려받기" aria-label="내려받기"><svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 2v8M4.5 7L8 10.5 11.5 7M2.5 13.5h11"/></svg><span>내려받기</span></button>
      <button id="mtog" class="on">팝업 켬</button>
      <button id="mbox" title="받은 팝업 메시지" aria-label="받은 팝업 메시지"><svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 11V7a4 4 0 0 1 8 0v4l1.2 1.5H2.8L4 11zM6.5 14a1.6 1.6 0 0 0 3 0"/></svg><b id="mcount"></b></button>
      <span class="fsg"><button id="fsm" title="글자 작게" aria-label="글자 작게">A-</button><b id="fsv"></b><button id="fsp" title="글자 크게" aria-label="글자 크게">A+</button></span>
    </div>
  </header>
  <div id="banner"><span id="bantext"></span><button id="latest">최신 보기</button></div>
  <div id="defer"><span>새로 저장된 내용이 있습니다. 선택을 풀거나 복사하면 반영됩니다.</span><button id="defergo">지금 반영</button></div>
  <div class="codebox">
    <div id="scroll"><div id="code"></div><div id="nb"></div><div id="pic"></div></div>
    <button id="pill"></button>
    <div id="ptoast" role="status" title="눌러서 강사가 가리키는 곳으로 이동"><span aria-hidden="true">👉</span><span id="pttext"></span><button id="ptgo">보러 가기</button><button id="ptx" title="알림 닫기" aria-label="알림 닫기">✕</button></div>
  </div>
</main>
<div id="pop"></div>
<div class="modal" id="modal"><div class="card"><h2>이 주소로 접속하세요</h2><p id="jsub"></p><div id="qr"></div><div id="jurl"></div><button id="jclose">닫기</button></div></div>
<div class="modal" id="mmodal"><div class="card wide" role="dialog" aria-label="팝업 메시지"><div class="mhead"><h2 id="mh">팝업 메시지</h2><span id="mtime"></span><button class="icon" id="mx" title="닫기" aria-label="닫기">✕</button></div><div id="mbody"></div><div class="mbtns" id="mbtns"></div></div></div>
<div class="modal" id="cmodal"><div class="card wide" role="dialog" aria-label="팝업 메시지 보내기"><div class="mhead"><h2>팝업 메시지 보내기</h2><span>접속한 학생 모두에게 바로 뜹니다</span></div>
<div class="seg" id="ckind"><button data-k="link">링크</button><button data-k="code">코드</button><button data-k="md">마크다운</button><button data-k="text">글</button><button data-k="poll">투표</button><button data-k="quiz">객관식</button><button data-k="short">주관식</button></div>
<textarea id="ctext" spellcheck="false" placeholder="링크, 코드, 마크다운을 붙여 넣으세요. 종류는 내용을 보고 고르고, 위에서 바꿀 수 있습니다." aria-label="보낼 내용"></textarea>
<div id="cpoll"><textarea id="copt" spellcheck="false" placeholder="항목을 한 줄에 하나씩 적으세요&#10;예) 이해했어요&#10;한 번 더 설명해 주세요" aria-label="투표 항목"></textarea>
<div class="crow" style="flex-wrap:wrap"><label id="cmultiL"><input type="checkbox" id="cmulti">중복 선택 허용</label><span style="flex:1"></span><span>제한 시간</span><label><input type="number" id="cmin" min="0" max="1440" inputmode="numeric">분</label><label><input type="number" id="csec" min="0" max="59" inputmode="numeric">초</label><span style="color:var(--mut);font-size:12px">비우면 제한 없음</span></div></div>
<div class="crow"><input id="clang" placeholder="코드 언어 (예: python) · 비우면 자동" autocomplete="off" spellcheck="false" aria-label="코드 언어"><span id="cerr"></span></div>
<div class="mbtns"><button id="ccancel">취소</button><button id="csend" class="big on">보내기 (Ctrl+Enter)</button></div></div></div>
<div class="modal" id="rmodal"><div class="card wide" role="dialog" aria-label="업데이트 내역"><div class="mhead"><h2>업데이트 내역</h2><span id="rsub"></span><button class="icon" id="rx" title="닫기" aria-label="닫기">✕</button></div><div id="rbody"></div></div></div>
<div class="modal" id="lmodal"><div class="card wide" style="max-width:min(94vw,460px)" role="dialog" aria-label="학생 명단"><div class="mhead"><h2>학생 명단</h2><span id="rcount"></span><button class="icon" id="rclose" title="닫기" aria-label="닫기">✕</button></div>
<div id="rone"><div class="rrow"><input id="radd" placeholder="추가할 이름 (여러 명은 쉼표로)" autocomplete="off" spellcheck="false" aria-label="추가할 이름"><button id="raddb" class="on">추가</button></div><div id="rlist"></div></div>
<textarea id="rnames" spellcheck="false" aria-label="학생 명단. 한 줄에 한 명"></textarea>
<p style="margin:0" id="rhint">명단이 있으면 학생은 자기 이름을 고릅니다. 첫 이름을 넣으면 접속 중인 학생도 골라야 하고, 모두 비우면 실명제가 꺼집니다. 명단은 이 PC에만 저장됩니다.</p>
<div class="crow"><span id="lerr" style="color:var(--bad);flex:1"></span></div><div class="mbtns"><button id="rbulk"></button><button id="lsave" class="big on">저장</button></div></div></div>
<div class="modal" id="gmodal"><div class="card" role="dialog" aria-labelledby="gh"><h2 id="gh"></h2><p id="gsub"></p><div id="glist"></div><div class="btns" id="gbtn"></div></div></div>
<div class="modal" id="nmodal"><div class="card"><h2>이름을 알려 주세요</h2><p>강사 화면의 접속 목록에 표시됩니다</p><input id="nin" maxlength="30" autocomplete="name" aria-label="이름"><div class="btns"><button id="nok" class="on">확인</button><button id="nskip">건너뛰기</button></div></div></div>
<script>
const $=id=>document.getElementById(id);
const esc=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const enc=encodeURIComponent;
const store={get(k,d){try{return localStorage.getItem(k)??d}catch(e){return d}},set(k,v){try{localStorage.setItem(k,v)}catch(e){}}};
const flag=(k,d)=>store.get(k,d?'1':'0')==='1';
const LANG={yml:'yaml',htm:'html',txt:null,log:null,csv:null,env:null};
const priv=document.body.classList.contains('private'),APP=priv?'내 자료':'Live Code';   // 내 자료 보기: 이 PC에서만 열리는 화면
let S={files:[],dirs:[],last:null,viewers:0,join:'',paused:false,point:null},mt={},cur=null,curV=null,doc=null,mode='text',recent={},follow=true,
    fs=+store.get('fs',14)||14,sw=+store.get('sw',280)||280,wrap=flag('wrap',0),showChg=flag('chg',1),mdPrev=flag('mdp',priv),
    q='',hits=null,qTimer=0,qSeq=0,pillPath=null,started=false,copySrc='',copyUnit=0,loadSeq=0,srcOnce=false,popFor=null,closed,
    isAdmin=false,myName=store.get('name',null),es=null,pending=null,ptrDown=false,kickT=0;
try{closed=new Set(JSON.parse(store.get('closed','[]')))}catch(e){closed=new Set()}
let cid=store.get('cid','');if(!cid){cid=Math.random().toString(36).slice(2)+Date.now().toString(36);store.set('cid',cid)}
// 강사용 주소(#admin=...)로 들어오면 값을 기억해 두고 주소창에서는 지운다
const hm=/[#&]admin=([^&]+)/.exec(location.hash);
if(hm){store.set('adm',hm[1]);try{history.replaceState(null,'',location.pathname)}catch(e){}}
addEventListener('hashchange',()=>{if(/[#&]admin=/.test(location.hash))location.reload()});   // 이미 열린 탭에 강사용 주소를 넣은 경우
const adm=store.get('adm',''),ah=()=>adm?{'X-Admin':adm}:{};
const post=(url,body)=>fetch(url,{method:'POST',headers:{...ah(),'Content-Type':'application/json'},body:JSON.stringify(body)}).catch(()=>{});
const libs={};
function lib(u){return libs[u]||(libs[u]=new Promise(res=>{const s=document.createElement('script');s.src='/lib/'+u;s.onload=()=>res(true);s.onerror=()=>res(false);document.head.appendChild(s)}))}
const mdLibs=()=>{lib('turndown/7.2.0/turndown.min.js');return Promise.all([lib('marked/12.0.2/marked.min.js'),lib('dompurify/3.1.6/purify.min.js')])};
function mathLib(){
  if(!libs.katexcss){libs.katexcss=1;const l=document.createElement('link');l.rel='stylesheet';l.href='/lib/KaTeX/0.16.9/katex.min.css';document.head.appendChild(l)}
  return lib('KaTeX/0.16.9/katex.min.js');
}
const clean=h=>DOMPurify.sanitize(h,{FORBID_TAGS:['style','form','input','button']});
const blobUrl=h=>'/api/blob?h='+h+'&path='+enc(cur);
function fmt(ms,full){
  const d=new Date(ms),t=d.toLocaleTimeString('ko-KR');
  return full||d.toDateString()!==new Date().toDateString()?d.toLocaleDateString('ko-KR',{month:'numeric',day:'numeric'})+' '+t:t;
}

function setFs(n){fs=Math.min(28,Math.max(10,n));const r=document.documentElement.style;r.setProperty('--fs',fs+'px');r.setProperty('--lh',Math.round(fs*1.55)+'px');store.set('fs',fs);$('fsv').textContent=fs}
function setSw(n){sw=Math.min(Math.max(180,n),Math.max(240,innerWidth*.6));document.documentElement.style.setProperty('--sw',sw+'px')}
function setTheme(t){document.documentElement.dataset.theme=t;$('hl-dark').disabled=t==='light';$('hl-light').disabled=t!=='light';store.set('theme',t)}
// 들여쓰기 폭. 0이면 파일에 적힌 그대로, 2·4면 그 칸 수로 다시 그린다. 복사 단추도 보이는 칸 수로 준다(내려받기와 PlayLab 받기는 원문)
let ind=[2,4].includes(+store.get('ind','0'))?+store.get('ind','0'):0;
function setInd(v){ind=v;store.set('ind',String(v));document.documentElement.style.setProperty('--tab',v||4)}
// 이 글이 몇 칸 들여쓰기인지. 앞줄보다 더 들어간 폭이 2칸인 줄과 4칸인 줄을 세어 많은 쪽으로 본다.
// 줄 앞 공백의 길이만 보면 괄호 안에서 맞춰 쓴 줄(6칸, 10칸…) 때문에 4칸짜리를 2칸으로 잘못 본다
function indUnit(text){
  let d2=0,d4=0,prev=0;
  for(const l of text.split('\n')){
    if(!l.trim())continue;
    const k=/^ */.exec(l)[0].length,d=k-prev;prev=k;
    if(d===2)d2++;else if(d===4)d4++;
  }
  return d2>d4?2:4;
}
function reSp(ws,unit){return ' '.repeat(Math.floor(ws.length/unit)*ind+ws.length%unit)}
function reind(lines,unit){
  if(!ind||unit===ind)return lines;
  return lines.map(l=>l.replace(/^((?:<span[^>]*>)*)( +)/,(m,sp,ws)=>sp+reSp(ws,unit)));
}
function reindT(text,unit){return !ind||!unit||unit===ind?text:text.replace(/^ +/gm,ws=>reSp(ws,unit))}   // 복사할 글
function setWrap(v){wrap=v;$('code').classList.toggle('wrap',v);store.set('wrap',v?'1':'0')}
function setFollow(v){follow=v;$('follow').classList.toggle('on',v);if(v)hidePill()}
function hidePill(){$('pill').style.display='none';pillPath=null}
function showPill(path,text){pillPath=path;$('pill').textContent=text;$('pill').style.display='block'}
function saveClosed(){store.set('closed',JSON.stringify([...closed].slice(0,5000)))}
// 파일 탐색기에서 열려 있는 폴더를 한 번에 모두 접는다
function collapseAll(){S.dirs.forEach(d=>closed.add(d));saveClosed();renderNav();$('nav').scrollTop=0}

function pop(btn,html,onclick){
  const p=$('pop');p.innerHTML=html;p.style.display='block';popFor=btn;p.onclick=onclick;
  const r=(btn.classList.contains('ov')?$('more'):btn).getBoundingClientRect();     // ⋯ 메뉴에 들어간 단추면 ⋯ 아래에 연다
  p.style.top=Math.min(r.bottom+6,innerHeight-p.offsetHeight-8)+'px';
  p.style.left=Math.max(8,Math.min(r.left,innerWidth-p.offsetWidth-8))+'px';
}
function closePop(){$('pop').style.display='none';popFor=null}
const toggled=btn=>{if(popFor===btn){closePop();return true}return false};

// 머리줄이 좁으면 덜 급한 단추부터 ⋯ 메뉴로 옮긴다. 가려져서 못 찾는 단추가 없게 하려는 것이다
const HEAD=['when','view','envb','mtog','follow','mdp','pause','msend','copy'];
function fitHead(){
  const h=document.querySelector('header'),more=$('more');
  HEAD.forEach(i=>$(i).classList.remove('ov'));more.style.display='none';
  for(const i of HEAD){
    if(h.scrollWidth<=h.clientWidth)break;
    if(getComputedStyle($(i)).display==='none')continue;
    more.style.display='inline-block';$(i).classList.add('ov');
  }
  headMo.takeRecords();
}
const headMo=new MutationObserver(fitHead);
function moreMenu(){
  if(toggled($('more')))return;
  pop($('more'),HEAD.filter(i=>$(i).classList.contains('ov')).reverse().map(i=>`<div class="mi" data-h="${i}" title="${esc($(i).title)}"><b class="ck">${$(i).classList.contains('on')?'✓':''}</b><span>${esc($(i).textContent.replace(' ▾',''))}</span></div>`).join(''),async e=>{
    const m=e.target.closest('[data-h]');if(!m)return;
    if(m.dataset.h==='copy'){m.querySelector('span').textContent=await doCopy()?'복사됨':'복사 실패';return setTimeout(()=>{if(popFor===$('more'))closePop()},900)}
    closePop();$(m.dataset.h).click();
  });
}
// 받을 폴더: 목록에서 마지막으로 누른 폴더, 없으면 보고 있는 파일이 든 폴더. 맨 위면 빈 글이다
let selDir=null;
const dirOf=p=>p&&p.includes('/')?p.slice(0,p.lastIndexOf('/')):'';
function pickedDir(){
  const d=selDir!==null?selDir:dirOf(cur);
  return d&&S.files.some(f=>f[0].startsWith(d+'/'))?d:'';
}
const DZ='<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 2v8M4.5 7L8 10.5 11.5 7M2.5 13.5h11"/></svg>';

function tree(){
  const root={d:{},f:[]};
  const dir=p=>{let n=root;if(p)for(const s of p.split('/'))n=n.d[s]||(n.d[s]={d:{},f:[]});return n};
  S.dirs.forEach(dir);
  S.files.forEach(([p])=>{const i=p.lastIndexOf('/');dir(i<0?'':p.slice(0,i)).f.push(p)});
  return root;
}
function isNew(p){return recent[p]&&Date.now()-recent[p]<300000}
function renderConn(){
  $('root').textContent=S.root||'Live Code';
  $('conn').textContent=S.paused?'일시정지됨':S.files.length+'개 파일';
  $('viewers').textContent=S.viewers?'접속 '+S.viewers+'명':'';
  document.body.classList.toggle('paused',!!S.paused);
  $('pause').textContent=S.paused?'공유 재개':'일시정지';
  document.body.classList.toggle('env',!!S.env);$('envb').textContent=S.env?'.env 공유 중':'.env 숨김';
  $('me').style.display=isAdmin?'none':'';$('me').textContent=myName||'이름 입력';
  if($('modal').style.display==='flex')$('jsub').textContent=S.viewers?'지금 '+S.viewers+'명 접속 중':'';
}
function renderNav(){
  const nav=$('nav');
  if(q){return renderResults()}
  if(!S.files.length&&!S.dirs.length){nav.innerHTML='<div class="empty">아직 파일이 없습니다</div>';return}
  const out=[],fresh=Object.keys(recent).filter(isNew);
  const cmp=(a,b)=>a.localeCompare(b,'ko',{numeric:true});
  (function walk(n,prefix,depth){
    Object.keys(n.d).sort(cmp).forEach(name=>{
      const path=prefix+name,shut=closed.has(path);
      out.push(`<div class="row dir${path===selDir?' sel':''}" data-d="${esc(path)}" style="padding-left:${8+depth*14}px"><span class="car">${shut?'▸':'▾'}</span><span class="nm">${esc(name)}</span>${shut&&fresh.some(p=>p.startsWith(path+'/'))?'<span class="new"></span>':''}<a class="dz" href="/api/dirzip?dir=${enc(path)}" download title="이 폴더만 받기" aria-label="${esc(name)} 폴더 받기">${DZ}</a></div>`);
      if(!shut)walk(n.d[name],path+'/',depth+1);
    });
    n.f.sort(cmp).forEach(p=>{
      out.push(`<div class="row${p===cur?' on':''}" data-p="${esc(p)}" title="${esc(p)}" style="padding-left:${8+depth*14}px"><span class="car"></span><span class="nm">${esc(p.slice(prefix.length))}</span>${isNew(p)?'<span class="new"></span>':''}</div>`);
    });
  })(tree(),'',0);
  nav.innerHTML=out.join('');
}
function hl(text,term){
  const i=text.toLowerCase().indexOf(term.toLowerCase());
  return i<0?esc(text):esc(text.slice(0,i))+'<mark>'+esc(text.slice(i,i+term.length))+'</mark>'+esc(text.slice(i+term.length));
}
function renderResults(){
  const out=[],names=S.files.map(f=>f[0]).filter(p=>p.toLowerCase().includes(q.toLowerCase())).slice(0,50);
  out.push(`<div class="sec">파일 이름 ${names.length}</div>`);
  names.forEach(p=>out.push(`<div class="row${p===cur?' on':''}" data-p="${esc(p)}" title="${esc(p)}" style="padding-left:12px"><span class="nm">${hl(p,q)}</span></div>`));
  if(q.length<2)out.push('<div class="empty">내용 검색은 두 글자부터</div>');
  else if(!hits)out.push('<div class="empty">검색 중…</div>');
  else{
    out.push(`<div class="sec">내용 ${hits.hits.length}${hits.more?'+':''}</div>`);
    let last=null;
    hits.hits.forEach(h=>{
      if(h.path!==last){out.push(`<div class="hitf">${esc(h.path)}</div>`);last=h.path}
      out.push(`<div class="hit" data-p="${esc(h.path)}" data-l="${h.line}"><i>${h.cell?'#':''}${h.line}</i><span>${hl(h.text,q)}</span></div>`);
    });
    if(!hits.hits.length)out.push('<div class="empty">일치하는 내용이 없습니다</div>');
  }
  $('nav').innerHTML=out.join('');
}
function runSearch(){
  q=$('q').value.trim();$('qx').style.display=q?'block':'none';hits=null;clearTimeout(qTimer);renderNav();
  if(q.length<2)return;
  const seq=++qSeq,term=q;
  qTimer=setTimeout(async()=>{
    try{const r=await (await fetch('/api/search?q='+enc(term))).json();if(seq===qSeq){hits=r;renderNav()}}catch(e){}
  },200);
}

// 강조된 HTML을 줄 단위로 나눈다. 여러 줄에 걸친 span은 줄마다 다시 열고 닫는다
function splitHl(html){
  const out=[],open=[],re=/<span[^>]*>|<\/span>/g;
  for(const line of html.split('\n')){
    const pre=open.join('');let m;
    re.lastIndex=0;
    while((m=re.exec(line)))m[0][1]==='/'?open.pop():open.push(m[0]);
    out.push(pre+line+'</span>'.repeat(open.length));
  }
  return out;
}
function hlLines(text,lang){
  if(lang&&text.length<200000&&window.hljs&&hljs.getLanguage(lang)){try{return splitHl(hljs.highlight(text,{language:lang}).value)}catch(e){}}
  return text.split('\n').map(esc);
}
function paintText(d){
  const t=d.text,ext=cur.includes('.')?cur.split('.').pop().toLowerCase():'';
  const c=$('code'),lines=reind(hlLines(t,ext in LANG?LANG[ext]:ext),indUnit(t));
  if(lines.length>1&&t.endsWith('\n'))lines.pop();
  const n=lines.length,cls=new Array(n+1).fill('');
  if(showChg){
    (d.chg||[]).forEach(([a,b])=>{for(let i=a;i<=b&&i<=n;i++)cls[i]+=' chg'});
    (d.del||[]).forEach(i=>{if(i<=n)cls[i]+=' del';else cls[n]+=' delb'});
  }
  c.classList.remove('diff');c.style.setProperty('--gd',String(n).length);
  c.innerHTML=lines.map((l,i)=>`<div class="ln${cls[i+1]}" data-n="${i+1}">${l||'\n'}</div>`).join('')   // 빈 줄도 드래그 복사에 남게
    +(d.cut?`<div class="cut">파일이 커서(${(d.cut/1e6).toFixed(1)}MB) 앞부분 ${n}줄만 보입니다. 전체는 내려받아서 보세요</div>`:'');
}
// 두 저장본 비교: 지워진 줄은 빨강, 새로 생긴 줄은 초록, 같은 부분은 접어 둔다
function paintDiff(d){
  const c=$('code');let max=1;
  d.rows.forEach(r=>{max=Math.max(max,r[1]||0,r[2]||0)});
  c.classList.add('diff');c.style.setProperty('--gd',d.nb?1:String(max).length);
  if(!d.rows.length){c.innerHTML='<div class="empty">두 저장본의 내용이 같습니다</div>';return}
  c.innerHTML=d.rows.map(([t,a,b,s])=>t==='@'?`<div class="ln gap" data-n="">⋯ 같은 줄 ${s}개</div>`:
    `<div class="ln${t==='+'?' add':t==='-'?' rem':''}" data-n="${d.nb?(t===' '?'':t):(t==='-'?a:b)}">${esc(s)||'\n'}</div>`).join('');
}
function outputs(os){
  const h=[],pure=window.DOMPurify;
  os.forEach(o=>{
    if(o.k==='s')h.push(`<pre class="out${o.e?' err':''}">${esc(o.x)}</pre>`);
    else if(o.k==='e')h.push(`<pre class="out err">${esc(o.x)}</pre>`);
    else if(o.k==='i')h.push(`<div class="out"><img loading="lazy" alt="출력 이미지" src="${blobUrl(o.h)}"${o.w?` width="${+o.w}" height="${+o.ht}"`:''}></div>`);
    else if(o.k==='h'&&pure)h.push(`<div class="out">${clean(o.x)}</div>`);
    else if(o.k==='m'){const m=mdHtml(o.x);h.push(m===null?`<pre class="out">${esc(o.x)}</pre>`:`<div class="out">${m}</div>`)}
    else if(o.k==='h'){if(o.p)h.push(`<pre class="out">${esc(o.p)}</pre>`)}
    else h.push(`<pre class="out">${esc(o.x)}</pre>`);
  });
  return h.join('');
}
// 수식: $...$, $$...$$, \(...\), \[...\], \begin{}...\end{}. 코드 안의 것은 건드리지 않는다
const MATH_RE=/\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\]|(\\begin\{([a-zA-Z]+\*?)\}[\s\S]+?\\end\{\4\})|\\\(([\s\S]+?)\\\)|\$(?!\s)((?:\\.|[^$\\\n])*?[^\s$\\])\$(?!\d)/g;
const hasMath=s=>/\$|\\\(|\\\[|\\begin\{/.test(s);
function texHtml(tex,disp){
  if(window.katex){try{return katex.renderToString(tex,{displayMode:disp,throwOnError:false})}catch(e){}}
  return esc(disp?'$$'+tex+'$$':'$'+tex+'$');
}
// 옵시디언 문법 ![[그림|설명]], [[문서|이름]]을 보통 마크다운으로 바꾼다
const QUIET_EXT=/\.(png|jpe?g|gif|webp|svg|bmp|xls[xmb]?)$/i;      // 저장돼도 화면을 옮기지 않는 파일(그림, 엑셀)
const IMG_EXT=/\.(png|jpe?g|gif|webp|svg|bmp)$/i;
const obs=s=>s.replace(/(!?)\[\[([^\[\]\n]+?)\]\]/g,(m,bang,body)=>{
  const k=body.search(/\\?\|/),t=(k<0?body:body.slice(0,k)).trim(),label=k<0?'':body.slice(k).replace(/^\\?\|/,'').trim();
  if(!t)return m;
  const dest='<'+t.replace(/[<>]/g,'')+'>';
  if(bang&&IMG_EXT.test(t))return '!['+(/^\d+(x\d+)?$/.test(label)?'':label)+']('+dest+')';
  return '['+(label||t.replace(/^.*\//,''))+']('+dest+')';
});
const CO={note:'b',info:'b',todo:'b',notion:'g',quote:'g',cite:'g',abstract:'c',summary:'c',tldr:'c',theory:'p',example:'p',
  tip:'k',hint:'k',important:'k',success:'k',check:'k',done:'k',answer:'k',question:'w',help:'w',faq:'w',warning:'w',caution:'w',
  attention:'w',failure:'r',fail:'r',missing:'r',danger:'r',error:'r',bug:'r'};
// > [!note] 제목 꼴의 인용문을 상자로 바꾼다. 뒤에 -가 붙으면 접힌 채로, +면 펼친 채로 접을 수 있게 한다
function callouts(el){
  el.querySelectorAll('blockquote').forEach(q=>{
    const p=q.firstElementChild;
    if(!p||p.tagName!=='P')return;
    const m=/^\s*\[!([\w-]+)\]([-+]?)[ \t]*([^\n]*)(?:\n([\s\S]*))?$/.exec(p.innerHTML);
    if(!m)return;
    const kind=m[1].toLowerCase(),box=document.createElement(m[2]?'details':'div'),
      head=document.createElement(m[2]?'summary':'div'),body=document.createElement('div');
    box.className='callout co-'+(CO[kind]||'b');if(m[2]==='+')box.open=true;
    head.className='co-t';head.innerHTML=m[3].trim()||esc(kind[0].toUpperCase()+kind.slice(1));
    body.className='co-b';
    if(m[4]&&m[4].trim())p.innerHTML=m[4];else p.remove();
    body.append(...q.childNodes);
    if(!body.children.length)body.textContent='';
    box.append(head,body);q.replaceWith(box);
  });
}
const relUrl=u=>!!u&&!/^([a-z][a-z0-9+.-]*:|\/|#)/i.test(u);
function resolveRel(base,u){      // base 문서가 있는 폴더를 기준으로 상대 경로를 푼다
  try{u=decodeURIComponent(u)}catch(e){}
  const out=base.split('/').slice(0,-1);
  u.replace(/\\/g,'/').split('#')[0].split('/').forEach(p=>{if(p==='..')out.pop();else if(p&&p!=='.')out.push(p)});
  return out.join('/');
}
function findDoc(u){              // 링크가 가리키는 문서가 이 폴더 안에 있으면 그 경로를 준다
  const p=resolveRel(cur,u),name=p.split('/').pop();
  return [p,p+'.md',p+'.ipynb'].find(x=>x in mt)||Object.keys(mt).find(k=>[name,name+'.md'].includes(k.split('/').pop()));
}
function mdHtml(s,inline){           // inline: 문제의 항목 한 줄. 목록·제목으로 바꾸지 않고 <class 'int'> 같은 글도 그대로 보인다
  if(!(window.marked&&window.DOMPurify))return null;
  const math=[];
  const noTag=t=>inline?t.replace(/</g,'&lt;'):t;
  const src=s.split(/(```[\s\S]*?(?:```|$)|~~~[\s\S]*?(?:~~~|$)|`[^`\n]*`)/).map((part,i)=>i%2?part:noTag(obs(part).replace(MATH_RE,(m,d1,d2,env,_n,i1,i2)=>{
    const disp=d1!=null||d2!=null||env!=null;
    math.push([env!=null?env:(d1??d2??i1??i2),disp]);
    return (disp?'\n\n':'')+''+(math.length-1)+''+(disp?'\n\n':'');
  }))).join('');
  let h;try{h=clean(inline?marked.parseInline(src):marked.parse(src))}catch(e){return null}
  return math.length?h.replace(/(\d+)/g,(m,i)=>texHtml(...math[+i])):h;
}
// 그려진 뒤 손보는 것: 링크는 새 탭으로, ```python 같은 코드 블록은 언어에 맞게 색칠
function polish(el){
  callouts(el);
  el.querySelectorAll('a[href]').forEach(a=>{
    const u=a.getAttribute('href'),hit=cur&&relUrl(u)?findDoc(u):null;
    if(hit){a.title=hit;a.onclick=e=>{e.preventDefault();setFollow(false);load(hit)}}    // 같은 폴더 안의 문서는 여기서 연다
    else{a.target='_blank';a.rel='noopener noreferrer'}
  });
  if(cur)el.querySelectorAll('img').forEach(im=>{      // md에 넣은 그림 파일은 서버에서 받아 온다
    const u=im.getAttribute('src');
    if(!relUrl(u))return;
    let name=u;try{name=decodeURIComponent(u)}catch(e){}
    im.loading='lazy';im.src='/api/img?path='+enc(resolveRel(cur,u))+'&name='+enc(name);
  });
  if(!window.hljs)return;
  el.querySelectorAll('pre code[class*="language-"]').forEach(c=>{
    const lang=(/language-([\w+#-]+)/.exec(c.className)||[])[1];
    if(lang&&hljs.getLanguage(lang)){try{c.innerHTML=hljs.highlight(c.textContent,{language:lang}).value}catch(e){}}
  });
}
// 그려진 마크다운을 드래그하면 #, ** 같은 문법이 빠진다. 원문을 그대로 복사하는 버튼을 단다
function srcBtn(el,s){
  if(!s.trim())return;
  const b=document.createElement('button');b.className='cc';b.textContent='원문 복사';b.title='마크다운 문법 그대로 복사';
  const p=document.createElement('button');p.className='pt';p.textContent='여기';p.title='학생 화면을 이 셀로 옮기고 강조합니다';
  el._src=s;el.append(b,p);
}
let nbUnit=4;      // 노트북 전체의 코드 셀을 보고 정한 들여쓰기 칸 수. 셀마다 따로 보면 짧은 셀에서 틀린다
function makeCell(c,lang){
  const el=document.createElement('div');el.dataset.h=c.h;
  if(c.t==='md'){
    let s=c.s;
    if(c.a)s=s.replace(/attachment:([^\s)"'>]+)/g,(m,n)=>{let k=n;try{k=decodeURIComponent(n)}catch(e){}return c.a[k]?blobUrl(c.a[k]):m});
    const h=mdHtml(s);
    el._base='cell md';el.innerHTML=h===null?'<pre class="plain">'+esc(c.s)+'</pre>':h;polish(el);srcBtn(el,c.s);
  }else if(c.t==='code'){
    el._base='cell code';el._src=c.s;el._u=nbUnit;
    el.innerHTML=`<div class="cnt" title="${c.n==null?'':'실행 순서 '+c.n}">[${c.n==null?' ':c.n}]</div><div class="cbody"><div class="src"><button class="cc">복사</button><pre><code class="ls">${reind(hlLines(c.s,lang),nbUnit).map(l=>`<div class="l">${l}\n</div>`).join('')}</code></pre></div>${outputs(c.o||[])}</div>`;
    polish(el);
  }else{el._base='cell md';el.innerHTML='<pre class="plain">'+esc(c.s)+'</pre>';srcBtn(el,c.s)}
  return el;
}
// 셀 안에서 바뀐 줄 표시. 셀을 다시 그리지 않고 줄의 표시만 바꾼다
function markLines(el,c){
  const ls=el.querySelector('.ls');if(!ls)return;
  const key=showChg&&c.cl?JSON.stringify([c.cl,c.cd]):'';
  if((el._lk||'')===key)return;
  el._lk=key;
  for(const x of ls.children)x.className='l';
  if(!key)return;
  c.cl.forEach(([a,b])=>{for(let i=a;i<=b;i++)if(ls.children[i-1])ls.children[i-1].classList.add('chg')});
  (c.cd||[]).forEach(i=>{const x=ls.children[i-1];if(x)x.classList.add('del');else if(ls.lastElementChild)ls.lastElementChild.classList.add('delb')});
}
// 내용이 그대로인 셀은 화면에 있던 것을 다시 쓴다. 바뀐 셀만 새로 그린다
function renderNb(d){
  const nb=$('nb'),pool=new Map();
  nbUnit=indUnit(d.cells.filter(c=>c.t==='code').map(c=>c.s).join('\n'));
  for(const el of nb.children){const h=el.dataset.h;if(h){if(!pool.has(h))pool.set(h,[]);pool.get(h).push(el)}}
  const els=d.cells.map((c,i)=>{
    const same=pool.get(c.h);let el=same&&same.shift();
    if(!el||(ind&&el._u!==undefined&&el._u!==nbUnit))el=makeCell(c,d.lang);     // 칸 수 판단이 바뀌었으면 다시 그린다
    el.dataset.c=i+1;el.className=el._base+(showChg&&c.c?(c.c===1&&c.cl?' chgl':' chg'+c.c):'');
    markLines(el,c);
    return el;
  });
  if(!els.length){nb.innerHTML='<div class="empty">빈 노트북입니다</div>';return}
  let ref=nb.firstChild;
  for(const el of els){if(el===ref)ref=ref.nextSibling;else nb.insertBefore(el,ref)}
  while(ref){const n=ref.nextSibling;ref.remove();ref=n}
}
function renderMd(d){
  const el=document.createElement('div'),h=mdHtml(d.text);
  el.className='cell md doc';el._base='cell md';el._src=d.text;el.innerHTML=h===null?'<pre class="plain">'+esc(d.text)+'</pre>':h;polish(el);
  $('nb').replaceChildren(el);
}
// 그려진 마크다운을 드래그해 복사하면 문법을 되살려 클립보드에 넣는다.
// 셀을 통째로 골랐으면 원문 그대로, 일부만 골랐으면 고른 부분을 마크다운으로 되돌린다
let tdSvc=null;
function turndown(){
  if(tdSvc||!window.TurndownService)return tdSvc;
  tdSvc=new TurndownService({headingStyle:'atx',codeBlockStyle:'fenced',bulletListMarker:'-',emDelimiter:'*',hr:'---'});
  tdSvc.addRule('li',{filter:'li',replacement:(c,node,o)=>{      // 기본 규칙은 "-   항목"처럼 칸을 넓게 띄운다
    const ol=node.parentNode.nodeName==='OL',i=[].indexOf.call(node.parentNode.children,node);
    const pre=ol?(+(node.parentNode.getAttribute('start')||1)+i)+'. ':o.bulletListMarker+' ';
    c=c.replace(/^\n+/,'').replace(/\n+$/,'\n').replace(/\n/gm,'\n'+' '.repeat(pre.length));
    return pre+c+(node.nextSibling&&!/\n$/.test(c)?'\n':'');
  }});
  tdSvc.addRule('math',{filter:n=>n.nodeName==='SPAN'&&n.classList.contains('katex'),replacement:(c,n)=>{   // 수식은 TeX 원문으로
    const a=n.querySelector('annotation'),tex=a?a.textContent:'';
    return n.parentNode&&n.parentNode.classList&&n.parentNode.classList.contains('katex-display')?'\n\n$$'+tex+'$$\n\n':'$'+tex+'$';
  }});
  tdSvc.addRule('del',{filter:['del','s'],replacement:c=>'~~'+c+'~~'});
  tdSvc.addRule('table',{filter:'table',replacement:(c,node)=>{
    const rows=[...node.querySelectorAll('tr')].map(tr=>[...tr.children].map(x=>x.textContent.trim().replace(/\|/g,'\\|').replace(/\s*\n\s*/g,' ')));
    if(!rows.length)return '';
    const line=r=>'| '+r.join(' | ')+' |';
    return '\n\n'+[line(rows[0]),line(rows[0].map(()=>'---')),...rows.slice(1).map(line)].join('\n')+'\n\n';
  }});
  return tdSvc;
}
function bare(node){const c=node.cloneNode(true);c.querySelectorAll('.cc,.pt,.cnt').forEach(x=>x.remove());return c}
function copyAsSource(e){
  const sel=getSelection();
  if(!sel.rangeCount||sel.isCollapsed)return;
  const range=sel.getRangeAt(0),cells=[...$('nb').children].filter(el=>el._base&&sel.containsNode(el,true));
  if(!cells.some(el=>el._base==='cell md'))return;
  const td=turndown();
  const parts=cells.map(el=>{
    const r=document.createRange();r.selectNodeContents(el);
    if(range.compareBoundaryPoints(Range.START_TO_START,r)>0)r.setStart(range.startContainer,range.startOffset);
    if(range.compareBoundaryPoints(Range.END_TO_END,r)<0)r.setEnd(range.endContainer,range.endOffset);
    const div=document.createElement('div');div.appendChild(r.cloneContents());
    const part=bare(div);
    if(el._base==='cell md'){
      if(el._src&&part.textContent.trim()===bare(el).textContent.trim())return el._src;
      if(!td||part.querySelector('pre.plain'))return part.textContent;
      try{return td.turndown(part)}catch(err){return part.textContent}
    }
    const blocks=[...part.querySelectorAll('.src pre,.out')];
    return blocks.length?blocks.map(b=>b.textContent.replace(/\s+$/,'')).join('\n'):part.textContent;
  }).map(s=>s.replace(/\s+$/,'')).filter(Boolean);
  if(!parts.length)return;
  e.clipboardData.setData('text/plain',parts.join('\n\n'));e.preventDefault();
}
function needsMath(d,isMd){
  if(d.kind==='nb')return d.cells.some(c=>(c.t==='md'&&hasMath(c.s))||(c.o||[]).some(o=>o.k==='m'));
  return isMd&&hasMath(d.text);
}
async function render(){
  const d=doc,noView=d.kind==='x',isImg=d.kind==='img'||noView,isMd=d.kind==='text'&&/\.(md|markdown)$/i.test(cur);
  $('mdp').style.display=isMd?'':'none';$('mdp').classList.toggle('on',mdPrev);
  $('pic').style.display=isImg?'block':'none';
  if(isImg){
    mode='img';$('nb').style.display=$('code').style.display='none';copySrc='';
    $('pic').innerHTML=noView?`<div class="nov"><b>${esc(cur.split('/').pop())}</b><p>화면에서는 볼 수 없는 파일입니다. 받아서 여세요. (${d.size<1e6?Math.max(1,Math.round(d.size/1e3))+'KB':(d.size/1e6).toFixed(1)+'MB'})</p><a class="big" href="/api/raw?path=${enc(cur)}" download>내려받기</a></div>`:`<img alt="${esc(cur)}" src="/api/img?path=${enc(cur)}&t=${d.mt}">`;
  }else if(d.kind==='nb'||(isMd&&mdPrev&&!srcOnce)){
    await Promise.all([mdLibs(),needsMath(d,isMd)?mathLib():0]);
    if(d!==doc)return;
    mode='nb';$('code').style.display='none';$('nb').style.display='block';
    if(d.kind==='nb'){renderNb(d);copySrc=d.cells.filter(c=>c.t==='code').map(c=>reindT(c.s,nbUnit)).join('\n\n');copyUnit=0}
    else{renderMd(d);copySrc=d.text;copyUnit=0}
  }else{
    mode=d.kind==='diff'?'diff':'text';$('nb').style.display='none';$('code').style.display='block';
    if(d.kind==='diff'){paintDiff(d);copySrc=''}else{paintText(d);copySrc=d.text;copyUnit=indUnit(d.text)}
  }
  $('banner').style.display=curV?'flex':'none';
  if(d.kind==='diff')$('bantext').textContent=fmt(d.a)+' 저장본과 최신을 비교하는 중입니다. 빨강은 지워진 줄, 초록은 새로 생긴 줄입니다.';
  else if(curV)$('bantext').textContent=fmt(d.ts)+' 저장본을 보는 중입니다. 바로 앞 저장본과 달라진 곳이 표시됩니다.';
  applyPoint();
}
function crumb(){
  const path=cur,i=path.lastIndexOf('/');
  $('crumb').innerHTML=(i<0?'':'<span class="dirp">'+esc(path.slice(0,i+1)).replace(/\//g,' / ')+'</span>')+'<b>'+esc(path.slice(i+1))+'</b>';
  $('crumb').title=path;
  $('when').style.display='inline-block';$('when').textContent=fmt(doc.ts)+' 저장 ▾';
  document.title=path.slice(i+1)+' · '+APP;
}
function target(n){
  if(!n||mode==='diff'||mode==='img')return null;
  return mode==='nb'?$('nb').querySelector('[data-c="'+n+'"]'):$('code').children[n-1];
}
function topOf(el){const sc=$('scroll');return el.getBoundingClientRect().top-sc.getBoundingClientRect().top+sc.scrollTop}
function jump(line){
  const el=target(line);if(!el)return;
  el.classList.add(mode==='nb'?'flash':'hit');
  $('scroll').scrollTop=Math.max(0,topOf(el)-$('scroll').clientHeight/3);
}
// 강사가 방금 고친 자리가 화면 밖이면 그리로 옮긴다
function reveal(){
  const sc=$('scroll');
  const el=target(doc.at)||(mode==='nb'?$('nb').querySelector('.chg1,.chgl,.chg2'):$('code').querySelector('.chg,.del,.delb'));
  if(!el)return;
  const r=el.getBoundingClientRect(),s=sc.getBoundingClientRect();
  if(r.top>=s.top&&r.top<=s.bottom-80)return;
  sc.scrollTop=Math.max(0,topOf(el)-sc.clientHeight/4);
}
// "여기 보세요": 강사가 가리킨 줄이나 셀에 표시를 한다
function applyPoint(){
  document.querySelectorAll('.point').forEach(x=>x.classList.remove('point'));
  const p=S.point;
  if(!p||p.path!==cur||curV||!doc)return null;
  if((doc.kind==='nb')!==(mode==='nb'))return null;     // 마크다운 미리보기에서는 줄을 짚을 수 없다
  const el=target(p.n);
  if(el)el.classList.add('point');
  return el;
}
function sendPoint(n){
  if(!isAdmin||!cur||curV||!n)return;
  const same=S.point&&S.point.path===cur&&S.point.n===n;
  post('/api/point',same?{}:{path:cur,n});
}
async function load(path,o={}){
  const seq=++loadSeq,v=o.v||null;
  pending=null;$('defer').style.display='none';
  let d;
  try{
    const r=await fetch(o.diff?'/api/diff?path='+enc(path)+'&a='+o.diff:'/api/doc?path='+enc(path)+(v?'&v='+v:''));
    if(!r.ok)return;d=await r.json();
  }catch(e){return}
  if(seq!==loadSeq)return;
  const sc=$('scroll'),key=o.diff?'d'+o.diff:v,y=sc.scrollTop,same=path===cur&&key===curV;
  cur=path;curV=key;doc=d;srcOnce=!!o.line||!!o.point;
  await render();
  if(seq!==loadSeq)return;
  crumb();
  if(o.line)jump(o.line);
  else if(o.point){const el=applyPoint();if(el)sc.scrollTop=Math.max(0,topOf(el)-sc.clientHeight/3)}
  else{sc.scrollTop=o.keep&&same?y:0;if(o.reveal)reveal()}
  if(!o.keep){let p='';path.split('/').slice(0,-1).forEach(s=>{p+=(p?'/':'')+s;closed.delete(p)});saveClosed()}
  if(pillPath===path&&!key)hidePill();
  renderNav();
}
async function getState(){
  const keep={viewers:S.viewers,paused:S.paused,point:S.point,env:S.env};
  S=Object.assign(await (await fetch('/api/state')).json(),started?keep:{});
  mt={};S.files.forEach(([p,m])=>mt[p]=m);paintVer();
}
function clearView(){
  loadSeq++;cur=null;curV=null;doc=null;copySrc='';mode='text';
  $('nb').replaceChildren();$('pic').replaceChildren();$('nb').style.display=$('pic').style.display='none';$('code').style.display='block';$('code').innerHTML='';
  $('crumb').textContent='파일을 고르세요';$('when').style.display='none';$('mdp').style.display='none';$('banner').style.display='none';
  document.title=APP;
}
async function onFiles(d){
  $('dot').classList.remove('off');
  const now=Date.now(),ch=d.changed||[];
  if(d.init||d.structure||!started){try{await getState()}catch(e){return}}
  ch.forEach(([p,m])=>{recent[p]=now;if(p in mt)mt[p]=m});
  if(d.last)S.last=d.last;
  renderConn();
  if(cur&&!(cur in mt))clearView();
  if(!started){started=true;const first=S.last||(S.files[0]&&S.files[0][0]);if(first)return load(first,{reveal:true});return renderNav()}
  if(d.init){if(cur&&!curV&&doc&&mt[cur]!==doc.mt)return refresh(cur,{keep:true});return renderNav()}
  if(!ch.length)return renderNav();
  if(ch.every(c=>QUIET_EXT.test(c[0])))d.last=null;                      // 그림이나 엑셀만 바뀌었으면 화면을 옮기거나 알리지 않는다
  if(follow&&d.last)return refresh(d.last,{keep:true,reveal:true});
  if(d.last&&(d.last!==cur||curV))showPill(d.last,(priv?'바뀐 파일: ':'강사가 수정 중: ')+d.last+'  →');
  if(cur&&!curV&&ch.some(c=>c[0]===cur))return refresh(cur,{keep:true});
  renderNav();
}
// 강사가 가리키면 화면을 옮기지 않고 알림만 띄운다. 알림을 누르면 그 자리로 간다
let ptT=null,ptSec=[0,10,30].includes(+store.get('ptsec','0'))?+store.get('ptsec','0'):0;
function onPoint(){
  const p=S.point;
  applyPoint();
  if(!p||isAdmin||!started||priv||!(p.path in mt)){$('ptoast').style.display='none';return}
  $('pttext').textContent='강사가 가리키는 곳: '+p.path.split('/').pop()+' · '+p.n+(p.path.endsWith('.ipynb')?'번째 셀':'번째 줄');
  const t=$('ptoast');t.style.display='none';void t.offsetWidth;t.style.display='flex';     // 새로 가리킬 때마다 다시 눈에 띄게
  clearTimeout(ptT);if(ptSec)ptT=setTimeout(()=>{t.style.display='none'},ptSec*1000);       // 보기 메뉴에서 정한 시간이 지나면 알림만 숨긴다(줄 강조는 남는다)
}
function goPoint(){
  const p=S.point;$('ptoast').style.display='none';
  if(p&&p.path in mt)load(p.path,{keep:true,point:true});
}
// 학생이 코드를 드래그해 고르는 중에 다시 그리면 고른 자리가 사라진다. 고르는 동안은 새 내용을 미뤄 둔다
function selecting(){
  if(ptrDown)return true;
  const s=getSelection();
  return !!s&&s.rangeCount>0&&!s.isCollapsed&&($('scroll').contains(s.anchorNode)||$('scroll').contains(s.focusNode));
}
function refresh(path,o){
  if(!selecting())return load(path,o);
  pending=[path,{...(pending&&pending[0]===path?pending[1]:{}),...o}];
  $('defer').style.display='flex';
  renderNav();
}
function flush(){const p=pending;if(p)load(p[0],p[1])}
function kick(){       // 선택이 풀리면 잠깐 뒤에 반영한다
  if(!pending)return;
  clearTimeout(kickT);kickT=setTimeout(()=>{if(pending&&!selecting())flush()},300);
}
async function onEvent(d){
  if(d.kicked!=null||d.need)return away(d);
  let pt=false;
  if(d.viewers!=null)S.viewers=d.viewers;
  if('paused' in d)S.paused=d.paused;
  if(d.you&&d.you!==myName){myName=d.you;store.set('name',myName)}
  if('env' in d)S.env=d.env;
  if('point' in d){pt=(d.point&&d.point.id)!==(S.point&&S.point.id);S.point=d.point}
  renderConn();
  if(d.v!=null)await onFiles(d);
  if(pt)onPoint();
  if(d.mseq!=null&&d.mseq!==mseq&&!priv){const first=mseq===null;mseq=d.mseq;await onMsgs(first)}
  else if(d.pseq!=null&&d.pseq!==pseq&&mseq!==null){pseq=d.pseq;await onMsgs(false)}     // 강사 화면: 누가 투표했다
  if(d.subs)M.forEach(m=>{if(d.subs[m.id]!=null){m.voters=d.subs[m.id];if(m.id===mShown&&$('pn'))$('pn').textContent=m.voters}});     // 문제에 답한 인원수
}
function connect(){
  if(es)es.close();
  es=new EventSource('/events?c='+enc(cid)+'&n='+enc(priv?'(내 자료)':isAdmin?'(강사 화면)':myName||'')+(isAdmin?'&a=1':''));
  let chain=Promise.resolve();
  es.onmessage=e=>{const d=JSON.parse(e.data);chain=chain.then(()=>onEvent(d)).catch(()=>{})};
  es.onerror=()=>{$('dot').classList.add('off');$('conn').textContent='연결 끊김, 재시도 중'};
}
// 실명제: 명단이 있으면 이름을 고른 뒤에만 연결한다. 같은 이름이 이미 있는지는 서버가 정한다
let roster=[];
function gate(h,sub,list,btns){
  $('gh').textContent=h;$('gsub').textContent=sub;$('glist').innerHTML=list||'';
  $('gbtn').replaceChildren(...btns.map(([t,fn,on])=>{const b=document.createElement('button');b.textContent=t;if(on)b.className='on';b.onclick=fn;return b}));
  $('gmodal').style.display='flex';
}
const ungate=()=>{$('gmodal').style.display='none'};
async function getRoster(){try{const r=await fetch('/api/roster');if(r.ok){const d=await r.json();roster=d.names;return d}}catch(e){}return null}
async function join(b){try{const r=await fetch('/api/join',{method:'POST',headers:{...ah(),'Content-Type':'application/json'},body:JSON.stringify({c:cid,...b})});if(r.ok)return await r.json()}catch(e){}return null}
async function enter(){
  if(priv)return connect();
  if(isAdmin){await join({});return connect()}
  const d=await getRoster();
  if(!d)return setTimeout(enter,2000);
  if(!roster.length){ungate();connect();if(myName===null)nameModal();return}      // 실명제가 아니면 예전처럼 처음에만 이름을 묻는다
  $('nmodal').style.display='none';
  if(myName&&roster.includes(myName))return joinAs(myName);
  pickName();
}
async function pickName(err){
  const d=await getRoster()||{on:[]};
  if(!roster.length)return nameModal();
  gate('이름을 선택하세요',err||'강사 화면의 접속 목록과 투표에 이 이름으로 표시됩니다',
    roster.map(n=>`<button data-n="${esc(n)}"${d.on.includes(n)?' class="busy"':''}>${esc(n)}${d.on.includes(n)?`<small>${es&&n===myName?'지금 나':'접속 중'}</small>`:''}</button>`).join(''),
    es?[['닫기',ungate]]:[]);
}
async function joinAs(name,force){
  const r=await join({name,force:!!force});
  if(!r)return pickName('연결하지 못했습니다. 잠시 뒤 다시 골라 주세요');
  if(r.ok){myName=name;store.set('name',name);ungate();renderConn();return connect()}
  if(r.why!=='taken')return pickName('명단에 없는 이름입니다. 다시 골라 주세요');
  gate(`'${name}' 이름으로 이미 접속 중입니다`,'이전 연결을 종료하고 새로 연결하시겠습니까?','',[['취소',()=>pickName()],['확인',()=>joinAs(name,true),1]]);
}
// 서버가 연결을 끊었다: 같은 이름으로 다른 곳에서 접속했거나(kicked), 이름을 아직 고르지 않았다(need. 서버를 다시 띄운 뒤에도 온다)
function away(d){
  if(es){es.close();es=null}
  if(d.need)return setTimeout(enter,isAdmin?2000:300);
  closePop();closeMsg();$('dot').classList.add('off');$('conn').textContent='연결 종료됨';
  gate('연결이 종료되었습니다',`다른 곳에서 '${d.kicked}' 이름으로 접속했습니다.`,'',[['이름 선택',()=>pickName()],['다시 연결',()=>joinAs(d.kicked),1]]);
}
// 학생 명단: 한 명씩 추가·수정·삭제하면 바로 저장된다. "한꺼번에 고치기"는 글로 통째로 고친다
let rOn=[],rEdit=null,rSure=null;
async function rosterModal(){
  const d=await getRoster();if(!d)return;
  rOn=d.on;rEdit=rSure=null;$('lerr').textContent='';$('radd').value='';rosterBulk(false);$('lmodal').style.display='flex';$('radd').focus();
}
function rosterBulk(v){
  $('rone').style.display=v?'none':'';$('rnames').style.display=$('lsave').style.display=v?'':'none';
  $('rbulk').textContent=v?'돌아가기':'한꺼번에 고치기';$('lmodal')._bulk=v;$('lerr').textContent='';
  if(v){$('rnames').value=roster.join('\n');$('rnames').focus()}
  paintRoster();
}
function paintRoster(){
  $('rcount').textContent=$('lmodal')._bulk?'한 줄에 한 명':roster.length?roster.length+'명 · 실명제 켬':'실명제 끔';
  $('rlist').innerHTML=roster.map((n,i)=>`<div class="rrow" data-i="${i}">`+(rEdit===n?
    `<input id="redit" value="${esc(n)}" maxlength="30" autocomplete="off" spellcheck="false" aria-label="새 이름"><button data-r="save" class="on">저장</button><button data-r="no">취소</button>`:
    `<span>${esc(n)}${rOn.includes(n)?'<small>접속 중</small>':''}</span><button data-r="edit">수정</button><button data-r="del"${rSure===n?' class="sure"':''}>${rSure===n?'정말 삭제':'삭제'}</button>`)+'</div>').join('');
  const e=$('redit');if(e){e.focus();e.select()}
}
async function rosterDo(body){
  let r=null;try{r=await (await fetch('/api/roster',{method:'POST',headers:{...ah(),'Content-Type':'application/json'},body:JSON.stringify(body)})).json()}catch(e){}
  const ok=!!(r&&r.ok);$('lerr').textContent=r?r.msg:'저장하지 못했습니다';$('lerr').style.color=ok?'var(--ok)':'var(--bad)';
  if(ok){roster=r.names;rOn=r.on;rEdit=rSure=null;paintRoster()}
  return ok;
}
async function rosterAdd(){if(await rosterDo({add:$('radd').value})){$('radd').value='';$('rlist').scrollTop=1e6}$('radd').focus()}
async function saveRoster(){if(await rosterDo({names:$('rnames').value.split(/[\n,]/)}))$('lmodal').style.display='none'}
async function copyText(t){
  try{if(navigator.clipboard&&window.isSecureContext){await navigator.clipboard.writeText(t);return true}}catch(e){}
  const ta=document.createElement('textarea');ta.value=t;ta.style.cssText='position:fixed;opacity:0';document.body.appendChild(ta);ta.select();
  let ok=false;try{ok=document.execCommand('copy')}catch(e){}ta.remove();return ok;
}

function viewMenu(){
  const ck=v=>`<span class="ck">${v?'✓':''}</span>`,light=document.documentElement.dataset.theme==='light';
  pop($('view'),`<div class="mi" data-a="wrap">${ck(wrap)}<span>긴 줄 줄바꿈</span></div>
<div class="mi" data-a="chg">${ck(showChg)}<span>바뀐 곳 표시</span></div>
<div class="mi" data-a="theme">${ck(light)}<span>밝은 화면</span></div>
<div class="mi" data-a="ind" title="코드의 들여쓰기를 몇 칸으로 보일지. 복사 단추도 이 칸 수로 줍니다. 내려받는 파일은 원문 그대로입니다">${ck(ind)}<span>들여쓰기: ${ind?ind+'칸':'원래대로'}</span></div>`+(isAdmin||priv?'':`
<div class="mi" data-a="pt" title="강사가 '여기 보세요'를 눌렀을 때 뜨는 알림">${ck(ptSec)}<span>여기 보세요 알림: ${ptSec?ptSec+'초 뒤 숨김':'계속 보임'}</span></div>`),e=>{
    const a=(e.target.closest('[data-a]')||{dataset:{}}).dataset.a;if(!a)return;
    if(a==='wrap')setWrap(!wrap);
    else if(a==='theme')setTheme(light?'dark':'light');
    else if(a==='ind'){setInd({0:2,2:4,4:0}[ind]);$('nb').replaceChildren();if(doc)render()}   // 누를 때마다 원래대로 → 2칸 → 4칸
    else if(a==='chg'){showChg=!showChg;store.set('chg',showChg?'1':'0');if(doc)render()}
    else if(a==='pt'){ptSec={0:10,10:30,30:0}[ptSec];store.set('ptsec',String(ptSec))}   // 누를 때마다 계속 → 10초 → 30초
    viewMenu();
  });
}
async function histMenu(){
  const btn=$('when'),path=cur;if(!path||toggled(btn))return;
  let vs;try{vs=(await (await fetch('/api/history?path='+enc(path))).json()).versions}catch(e){return}
  if(path!==cur)return;
  const last=vs.length-1;
  const items=vs.map((v,i)=>`<div class="mi${(curV?v.v===curV:i===last)?' on':''}" data-v="${i===last?0:v.v}"><span>${esc(fmt(v.ts))}</span><i>${i===last?'최신':i===0?'처음':''}</i>${i===last?'':`<button data-c="${v.v}" title="이 저장본에서 지금까지 달라진 곳 보기">비교</button>`}</div>`).reverse().join('');
  pop(btn,'<div class="ph">저장 이력</div>'+items+(vs.length<2?'<div class="ph">저장할 때마다 여기에 쌓입니다</div>':''),e=>{
    const c=e.target.closest('[data-c]'),m=e.target.closest('.mi');if(!m)return;
    closePop();setFollow(false);
    if(c)return load(path,{diff:+c.dataset.c});
    load(path,{v:+m.dataset.v||null,keep:true});
  });
}
// 팝업 메시지: 강사가 보낸 링크, 코드, 마크다운을 학생 화면에 띄운다
let M=[],mseq=null,pseq=0,pollNew=false,pollWho=false,pollErr='',pollPick={},askText={},pollT=null,mSeen=+store.get('mseen',0)||0,mOn=flag('mpop',1),mShown=null,mRaw=false,cKind='code',cPicked=false;
const KIND={link:'링크',code:'코드',md:'마크다운',text:'글',poll:'투표',quiz:'객관식',short:'주관식'};
const isAsk=k=>k==='quiz'||k==='short',isPoll=k=>k==='poll'||isAsk(k);      // 문제 / 답을 받는 메시지 전체
function setMOn(v){
  mOn=v;store.set('mpop',v?'1':'0');
  $('mtog').classList.toggle('on',v);$('mtog').textContent=v?'팝업 켬':'팝업 끔';
  $('mtog').title=v?'팝업 메시지가 오면 바로 엽니다. 누르면 끕니다':'팝업 메시지가 와도 열지 않고 종 모양에 개수만 표시합니다. 누르면 켭니다';
}
function renderMCount(){
  const n=isAdmin?0:M.filter(m=>m.id>mSeen).length;
  $('mcount').textContent=n>9?'9+':n;$('mcount').style.display=n?'block':'none';
}
function markRead(){if(M.length){mSeen=Math.max(mSeen,M[M.length-1].id);store.set('mseen',mSeen)}renderMCount()}
async function onMsgs(first){
  let r;try{r=await (await fetch('/api/msgs?c='+enc(cid),{headers:ah()})).json()}catch(e){return}
  M=r.msgs||[];
  M.forEach(m=>{if(m.left!=null)m.endAt=Date.now()+m.left});
  if(mShown){                                           // 강사가 지운 메시지는 닫고, 투표는 새 결과로 다시 그린다
    const m=M.find(m=>m.id===mShown);
    if(!m)closeMsg();else if(isPoll(m.kind))paintMsg(m);
  }
  if(pollNew&&M.length&&isPoll(M[M.length-1].kind)){pollNew=false;return showMsg(M[M.length-1])}     // 강사가 방금 보낸 투표는 결과 창을 연다
  const fresh=M.filter(m=>m.id>mSeen),last=fresh[fresh.length-1];
  renderMCount();
  if(!last||isAdmin)return;
  if(first&&Date.now()-last.id>600000)return;            // 들어오기 한참 전에 온 것은 개수만 보여준다
  if(mOn)return showMsg(last);
  const b=$('mbox');b.classList.remove('ring');void b.offsetWidth;b.classList.add('ring');
}
const linkify=t=>esc(t).replace(/https?:\/\/[^\s<>"]+/g,u=>`<a href="${u}" target="_blank" rel="noopener noreferrer">${u}</a>`);
function hlCode(t,lang){
  if(window.hljs&&t.length<100000){try{
    if(lang&&hljs.getLanguage(lang))return hljs.highlight(t,{language:lang}).value;
    if(!lang&&t.length<20000)return hljs.highlightAuto(t).value;
  }catch(e){}}
  return esc(t);
}
async function showMsg(m){
  mShown=m.id;mRaw=pollWho=false;pollErr='';markRead();
  if(m.kind==='md')await mdLibs();
  if(isAsk(m.kind))await Promise.all([mdLibs(),/\$|\\[(\[]|\\begin/.test(m.text+m.opts.join(' '))?mathLib():0]);
  if(mShown!==m.id)return;
  $('mh').textContent=isAsk(m.kind)?'문제':'팝업 메시지';$('mtime').textContent=KIND[m.kind]+' · '+fmt(m.id);
  paintMsg(m);closePop();$('mmodal').style.display='flex';
  const b=$('pans')||$('mbtns').querySelector('.big');if(b)b.focus();
}
// 투표: 학생은 끝나기 전까지 고르고 바꿀 수 있고, 결과는 끝난 뒤에 본다. 강사는 바로 본다
const leftText=ms=>{const s=Math.max(0,Math.ceil(ms/1000));return s>=3600?Math.floor(s/3600)+'시간 '+Math.floor(s%3600/60)+'분':s>=60?Math.floor(s/60)+'분 '+s%60+'초':s+'초'};
function pollTick(){
  const m=M.find(x=>x.id===mShown),el=$('pleft');
  if(!m||!isPoll(m.kind)||!m.open||!m.endAt)return clearInterval(pollT);
  if(el)el.textContent='남은 시간 '+leftText(m.endAt-Date.now())+' · ';
  if(Date.now()>m.endAt+200){clearInterval(pollT);onMsgs(false)}
}
function paintPoll(m){
  const q='<pre class="mtext pq">'+linkify(m.text)+'</pre>',left='<span id="pleft"></span>';
  let btn='';
  if(!isAdmin&&m.open){
    const pick=pollPick[m.id]||(pollPick[m.id]=new Set(m.mine||[]));
    $('mbody').innerHTML=q+'<div class="popts">'+m.opts.map((o,i)=>`<label class="popt"><input type="${m.multi?'checkbox':'radio'}" name="pv" value="${i}"${pick.has(i)?' checked':''}><span>${esc(o)}</span></label>`).join('')+
      `</div><p class="pinfo">${left}${m.multi?'여러 개 고를 수 있습니다':'하나만 고를 수 있습니다'} · 강사에게는 누가 무엇을 골랐는지 보입니다</p>`+
      (pollErr?`<p class="pinfo" style="color:var(--bad)">${esc(pollErr)}</p>`:m.mine?'<p class="pinfo" style="color:var(--ok)">투표했습니다. 끝나기 전까지 바꿀 수 있습니다</p>':'');
    btn=`<button class="big on" data-a="vote">${m.mine?'다시 투표하기':'투표하기'}</button>`;
  }else{
    $('mbody').innerHTML=q+'<div class="popts">'+m.opts.map((o,i)=>{
      const n=m.counts[i],p=m.voters?Math.round(n*100/m.voters):0;
      return `<div class="pres${(m.mine||[]).includes(i)?' mine':''}"><div class="bar" style="width:${p}%"></div><div class="t"><span>${esc(o)}</span><b>${n}명 · ${p}%</b></div>${pollWho&&m.who?`<small>${esc(m.who[i].join(', ')||'없음')}</small>`:''}</div>`}).join('')+
      `</div><p class="pinfo">${left}${m.open?'진행 중':'투표가 끝났습니다'} · ${m.voters}명 참여${m.multi?' · 중복 선택':''}</p>`+
      (pollWho&&m.rest&&m.rest.length?`<p class="pinfo">아직 투표하지 않음: ${esc(m.rest.join(', '))}</p>`:'');
    if(isAdmin)btn=`<button data-a="who">${pollWho?'이름 숨기기':'누가 골랐는지 보기'}</button>`+(m.open?'<button class="big on" data-a="end">투표 끝내기</button>':'');
  }
  $('mbtns').innerHTML=btn;
  clearInterval(pollT);if(m.open&&m.endAt){pollTick();pollT=setInterval(pollTick,500)}
}
// 문제: 질문은 마크다운으로 그린다. 학생에게는 끝난 뒤에도 제출한 인원수와 자기 답만 보인다(서버가 그것만 준다)
const optHtml=o=>{const h=mdHtml(o,true);return '<span class="oh">'+(h===null?esc(o):h)+'</span>'};
function askNote(m){          // 학생: 제출했는지, 고친 답을 아직 안 냈는지
  const el=$('pst');if(!el)return;
  const same=m.kind==='short'?(askText[m.id]||'').trim()===(m.mine||'').trim():[...pollPick[m.id]||[]].sort().join()===[...m.mine||[]].sort().join();
  const [t,c]=pollErr?[pollErr,'bad']:m.mine==null?['','mut']:same?['제출했습니다. 문제가 끝나기 전까지 고칠 수 있습니다','ok']:['고친 답은 아직 제출되지 않았습니다','warn'];
  el.textContent=t;el.style.color='var(--'+c+')';
}
function paintAsk(m){
  let q=$('aq'),box=$('ares');
  if(!q||q._id!==m.id){            // 질문은 한 번만 그린다. 답이 들어올 때마다 다시 그리면 읽던 자리와 드래그가 풀린다
    const h=mdHtml(m.text);
    $('mbody').innerHTML='<div id="aq" class="cell md doc">'+(h===null?'<pre class="mtext">'+esc(m.text)+'</pre>':h)+'</div><div id="ares"></div>';
    q=$('aq');box=$('ares');q._id=m.id;polish(q);
  }
  const left='<span id="pleft"></span>',num='<span id="pn">'+m.voters+'</span>명 제출',mine=m.mine;
  let h='',btn='';
  if(isAdmin){
    if(m.kind==='short')h='<div class="popts">'+m.answers.map(a=>`<div class="pres"><div class="ans">${esc(a.text)}</div>${pollWho?`<small>${esc(a.name)}</small>`:''}</div>`).join('')+'</div>';
    else h='<div class="popts">'+m.opts.map((o,i)=>{
      const n=m.counts[i],p=m.voters?Math.round(n*100/m.voters):0;
      return `<div class="pres"><div class="bar" style="width:${p}%"></div><div class="t">${optHtml(o)}<b>${n}명 · ${p}%</b></div>${pollWho?`<small>${esc(m.who[i].join(', ')||'없음')}</small>`:''}</div>`}).join('')+'</div>';
    h+=`<p class="pinfo">${left}${m.open?'진행 중':'문제가 끝났습니다'} · ${num}${m.multi?' · 여러 개 선택':''}</p>`+
      (pollWho&&m.rest.length?`<p class="pinfo">아직 제출하지 않음: ${esc(m.rest.join(', '))}</p>`:'');
    btn=`<button data-a="who">${pollWho?'제출자 숨기기':'제출자 보기'}</button>`+(m.kind==='short'&&m.answers.length?'<button data-a="answers">답 모두 복사</button>':'')+
      (m.open?'<button class="big on" data-a="end">문제 끝내기</button>':'');
  }else if(m.open){
    if(m.kind==='short'){
      if(askText[m.id]==null)askText[m.id]=mine||'';
      h=`<textarea id="pans" class="pans" maxlength="2000" placeholder="답을 적으세요" aria-label="답">${esc(askText[m.id])}</textarea>`;
    }else{
      const pick=pollPick[m.id]||(pollPick[m.id]=new Set(mine||[]));
      h='<div class="popts">'+m.opts.map((o,i)=>`<label class="popt"><input type="${m.multi?'checkbox':'radio'}" name="pv" value="${i}"${pick.has(i)?' checked':''}>${optHtml(o)}</label>`).join('')+'</div>';
    }
    h+=`<p class="pinfo">${left}${num}${m.kind==='short'?'':m.multi?' · 여러 개 고를 수 있습니다':' · 하나만 고를 수 있습니다'} · 누가 어떤 답을 냈는지는 강사만 봅니다</p><p class="pinfo" id="pst"></p>`;
    btn=`<button class="big on" data-a="vote">${mine==null?'제출하기':'다시 제출하기'}</button>`;
  }else{
    h=(m.kind==='short'?(mine==null?'':`<div class="popts"><div class="pres mine"><div class="ans">${esc(mine)}</div><small>내가 낸 답</small></div></div>`):
      '<div class="popts">'+m.opts.map((o,i)=>`<div class="pres${(mine||[]).includes(i)?' mine':''}"><div class="t">${optHtml(o)}${(mine||[]).includes(i)?'<b>내 답</b>':''}</div></div>`).join('')+'</div>')+
      `<p class="pinfo">문제가 끝났습니다 · ${num}${mine==null?' · 답을 제출하지 않았습니다':''}</p>`;
  }
  // 학생이 답을 적는 중에 칸을 다시 그리면 커서와 조합 중인 한글이 풀린다. 달라진 것이 있을 때만 그린다
  const sig=isAdmin?h:m.open?'open':JSON.stringify(['end',mine]);
  if(box._sig!==sig){box._sig=sig;box.innerHTML=h}else if($('pn'))$('pn').textContent=m.voters;
  if($('mbtns')._h!==btn||!$('mbtns').children.length)$('mbtns').innerHTML=btn;
  $('mbtns')._h=btn;
  askNote(m);
  clearInterval(pollT);if(m.open&&m.endAt){pollTick();pollT=setInterval(pollTick,500)}
}
async function sendVote(m){
  const pick=[...pollPick[m.id]||[]],text=askText[m.id]||'',short=m.kind==='short';
  if(short?!text.trim():!pick.length){pollErr=short?'답을 적어 주세요':'항목을 골라 주세요';return paintMsg(m)}
  let r=null;try{r=await (await fetch('/api/vote',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(short?{c:cid,id:m.id,text}:{c:cid,id:m.id,pick})})).json()}catch(e){}
  pollErr=!r?'보내지 못했습니다. 다시 눌러 주세요':r.ok?'':r.msg;
  await onMsgs(false);
}
function paintMsg(m){
  if(isAsk(m.kind))return paintAsk(m);
  $('mbtns')._h=null;
  if(m.kind==='poll')return paintPoll(m);
  const b=$('mbody'),btn=[];
  if(m.kind==='link'&&/^https?:\/\//i.test(m.text)){
    const u=esc(m.text);
    b.innerHTML=`<a class="mlink" href="${u}" target="_blank" rel="noopener noreferrer">${u}</a>`;
    btn.push('<button data-a="copy">주소 복사</button>',`<a class="big" href="${u}" target="_blank" rel="noopener noreferrer">새 탭에서 열기</a>`);
  }else{
    if(m.kind==='code')b.innerHTML='<pre class="mcode"><code>'+hlCode(m.text,m.lang)+'</code></pre>';
    else if(m.kind==='md'&&!mRaw){
      const h=mdHtml(m.text);
      b.innerHTML='<div class="cell md doc">'+(h===null?'<pre class="mtext">'+esc(m.text)+'</pre>':h)+'</div>';
      polish(b);
      b.querySelectorAll('a[href]:not([target])').forEach(a=>a.addEventListener('click',closeMsg));   // 폴더 안 문서 링크는 창을 닫고 연다
    }
    else if(m.kind==='md')b.innerHTML='<pre class="mcode">'+esc(m.text)+'</pre>';
    else b.innerHTML='<pre class="mtext">'+linkify(m.text)+'</pre>';
    if(m.kind==='md')btn.push(`<button data-a="raw">${mRaw?'그려진 모습 보기':'원문 보기'}</button>`);
    btn.push('<button class="big on" data-a="copy">'+(m.kind==='md'?'원문 복사':'복사')+'</button>');
  }
  $('mbtns').innerHTML=btn.join('');
}
function closeMsg(){$('mmodal').style.display='none';mShown=null}
function msgMenu(){
  if(toggled($('mbox')))return;
  const rows=M.slice().reverse().map(m=>`<div class="mi" data-m="${m.id}"><b class="ck new">${!isAdmin&&m.id>mSeen?'●':''}</b><span class="mprev">${esc(m.text.replace(/\s+/g,' ').slice(0,80))}</span><i>${KIND[m.kind]} · ${esc(fmt(m.id))}</i>${isAdmin?`<button data-del="${m.id}" title="학생 화면의 목록에서도 지웁니다">지우기</button>`:''}</div>`).join('');
  pop($('mbox'),'<div class="ph">팝업 메시지</div>'+(rows||'<div class="ph">아직 받은 팝업 메시지가 없습니다</div>')+
    (isAdmin?'':`<div class="mi" data-tog="1" style="border-top:1px solid var(--line);margin-top:4px"><b class="ck">${mOn?'✓':''}</b><span>팝업 메시지 바로 열기</span></div>`),e=>{
    const d=e.target.closest('[data-del]');
    if(d){closePop();return post('/api/msg',{del:+d.dataset.del})}
    if(e.target.closest('[data-tog]')){setMOn(!mOn);closePop();return msgMenu()}
    const r=e.target.closest('[data-m]'),m=r&&M.find(x=>x.id===+r.dataset.m);
    if(m)showMsg(m);
  });
}
function guessKind(t){
  t=t.trim();
  if(/^https?:\/\/\S+$/i.test(t))return 'link';
  if(/^#{1,6}\s|^```|^\s*[-*+]\s|^>\s|\[[^\]\n]+\]\([^)\n]+\)|^\|.*\|\s*$/m.test(t))return 'md';
  return 'code';
}
function setKind(k){cKind=k;$('ckind').querySelectorAll('button').forEach(b=>b.classList.toggle('on',b.dataset.k===k));$('clang').style.visibility=k==='code'?'':'hidden';
  const p=isPoll(k),a=isAsk(k);$('cpoll').style.display=p?'flex':'none';$('copt').style.display=$('cmultiL').style.display=k==='short'?'none':'';
  $('copt').placeholder=a?'항목을 한 줄에 하나씩 적으세요. 항목에도 `코드`, **굵게**, $수식$을 쓸 수 있습니다':'항목을 한 줄에 하나씩 적으세요\n예) 이해했어요\n한 번 더 설명해 주세요';
  $('ctext').style.minHeight=a?'150px':p?'80px':'';$('ctext').placeholder=a?'문제를 마크다운으로 적으세요. 코드 블록, 표, 수식도 그려서 보입니다':p?'투표 질문을 적으세요':'링크, 코드, 마크다운을 붙여 넣으세요. 종류는 내용을 보고 고르고, 위에서 바꿀 수 있습니다.'}
function composeModal(){$('cerr').textContent='';setKind(cPicked?cKind:guessKind($('ctext').value));$('cmodal').style.display='flex';$('ctext').focus()}
async function sendMsg(){
  const text=$('ctext').value;
  if(!text.trim()){$('cerr').textContent='보낼 내용을 넣으세요.';return}
  if(text.length>100000){$('cerr').textContent='너무 깁니다. 100,000자까지 보낼 수 있습니다.';return}
  const body={kind:cKind,text,lang:$('clang').value};
  if(isPoll(cKind)){
    if(cKind!=='short'){body.opts=$('copt').value.split('\n').filter(x=>x.trim());body.multi=$('cmulti').checked}
    body.secs=Math.round((+$('cmin').value||0)*60+(+$('csec').value||0));
    if(body.opts&&body.opts.length<2){$('cerr').textContent='항목을 두 개 이상 적으세요.';return}
    if($('cmin').validity.badInput||$('csec').validity.badInput||body.secs<0){$('cerr').textContent='제한 시간은 숫자로 적으세요.';return}
  }
  $('csend').disabled=true;pollNew=isPoll(cKind);
  let r=null;
  try{r=await (await fetch('/api/msg',{method:'POST',headers:{...ah(),'Content-Type':'application/json'},body:JSON.stringify(body)})).json()}catch(e){}
  $('csend').disabled=false;if(!r||!r.ok)pollNew=false;
  if(!r){$('cerr').textContent='보내지 못했습니다. 강사용 주소로 열었는지, 연결은 괜찮은지 확인하세요.';return}
  if(!r.ok){$('cerr').textContent=r.msg;return}
  $('ctext').value=$('clang').value=$('copt').value=$('cmin').value=$('csec').value='';$('cmulti').checked=false;cPicked=false;$('cmodal').style.display='none';
}
async function viewerMenu(){
  if(!isAdmin||toggled($('viewers')))return;
  let vs;try{vs=(await (await fetch('/api/viewers',{headers:ah()})).json()).viewers}catch(e){return}
  await getRoster();
  const rest=roster.filter(n=>!vs.some(v=>v.name===n));
  pop($('viewers'),'<div class="ph">접속 중 '+vs.length+'명</div>'+vs.map(v=>`<div class="mi plain"><span>${esc(v.name||'이름 없음')}</span><i>${esc(v.ip)} · ${esc(fmt(v.since))}</i></div>`).join('')+
    (rest.length?`<div class="ph" style="max-width:340px;white-space:normal">미접속 ${rest.length}명: ${esc(rest.join(', '))}</div>`:'')+
    `<div class="mi" data-r="1" style="border-top:1px solid var(--line);margin-top:4px"><span>학생 명단 추가·수정 (실명제 ${roster.length?'켬 · '+roster.length+'명':'끔'})</span></div>`,e=>{if(e.target.closest('[data-r]')){closePop();rosterModal()}});
}
async function joinModal(){
  const local=['localhost','127.0.0.1','[::1]'].includes(location.hostname),url=local&&S.join?S.join:location.origin;
  $('jurl').textContent=url;$('qr').innerHTML='';$('modal').style.display='flex';renderConn();
  if(!(await lib('qrcode-generator/1.4.4/qrcode.min.js'))||!window.qrcode)return;
  const qr=qrcode(0,'M');qr.addData(url);qr.make();
  const n=qr.getModuleCount();let p='';
  for(let r=0;r<n;r++)for(let c=0;c<n;c++)if(qr.isDark(r,c))p+=`M${c+4},${r+4}h1v1h-1z`;
  $('qr').innerHTML=`<svg viewBox="0 0 ${n+8} ${n+8}" shape-rendering="crispEdges" role="img" aria-label="접속 주소 QR 코드"><rect width="100%" height="100%" fill="#fff"/><path d="${p}" fill="#000"/></svg>`;
}
// 업데이트 내역. 버전 번호는 누구에게나 보이고, 새 버전 점은 강사 화면과 내 자료 보기에만 띄운다
function paintVer(){
  if(!S||!S.ver)return;
  const b=$('ver');b.textContent='v'+S.ver;b.style.display='';
  b.classList.toggle('new',(isAdmin||priv)&&store.get('verseen','')!==S.ver);
}
async function relModal(){
  let d;try{d=await (await fetch('/api/releases')).json()}catch(e){return}
  $('rsub').textContent='지금 버전 v'+d.version;
  $('rbody').innerHTML=d.releases.map(r=>`<div class="rel"><h3><b>v${esc(r.v)}</b><span>${esc(r.title)}</span>${r.v===d.version?'<em>지금 버전</em>':''}<i>${esc(r.date)}</i></h3><ul>${r.items.map(i=>`<li>${esc(i)}</li>`).join('')}</ul></div>`).join('');
  $('rmodal').style.display='flex';$('rbody').scrollTop=0;
  store.set('verseen',d.version);$('ver').classList.remove('new');
}
function nameModal(){$('nin').value=myName||'';$('nmodal').style.display='flex';$('nin').focus()}
function setName(v){
  const was=myName;myName=v.replace(/\s+/g,' ').trim().slice(0,30);store.set('name',myName);
  $('nmodal').style.display='none';renderConn();
  if(myName!==(was||''))connect();
}

$('nav').onclick=e=>{
  if(e.target.closest('.dz'))return;                  // 폴더 받기 링크
  const r=e.target.closest('[data-d],[data-p]');if(!r)return;
  if(r.dataset.d!==undefined){const d=selDir=r.dataset.d;closed.has(d)?closed.delete(d):closed.add(d);saveClosed();return renderNav()}
  selDir=dirOf(r.dataset.p);
  setFollow(false);load(r.dataset.p,{line:+r.dataset.l||0});
  if(innerWidth<=760)document.body.classList.add('noside');
};
$('nb').onclick=async e=>{
  const p=e.target.closest('.pt,.cnt');
  if(p&&isAdmin)return sendPoint(+p.closest('.cell').dataset.c);
  const b=e.target.closest('.cc');if(!b)return;
  const cell=b.closest('.cell'),ok=await copyText(cell._base==='cell code'?reindT(cell._src||'',nbUnit):cell._src||''),was=b._label||(b._label=b.textContent);b.textContent=ok?'복사됨':'실패';setTimeout(()=>b.textContent=was,1200);
};
$('code').onclick=e=>{       // 강사 화면에서 줄 번호를 누르면 학생들에게 그 줄을 가리킨다
  if(!isAdmin||mode!=='text')return;
  const ln=e.target.closest('.ln');if(!ln)return;
  const gw=parseFloat(getComputedStyle(ln,'::before').width)||40;
  if(e.clientX-$('scroll').getBoundingClientRect().left<=gw+4)sendPoint(+ln.dataset.n);
};
$('nb').addEventListener('copy',copyAsSource);
$('q').oninput=runSearch;
$('qx').onclick=()=>{$('q').value='';runSearch();$('q').focus()};
const doCopy=()=>copyText(reindT(copySrc,copyUnit));
$('copy').onclick=async()=>{const ok=await doCopy();$('copy').textContent=ok?'복사됨':'복사 실패';setTimeout(()=>$('copy').textContent='복사',1200)};
$('view').onclick=()=>{if(!toggled($('view')))viewMenu()};
$('when').onclick=histMenu;
$('viewers').onclick=viewerMenu;
$('pause').onclick=()=>post('/api/pause',{on:!S.paused});
$('envb').onclick=()=>{
  if(!S.env&&!confirm('.env 파일의 내용이 접속한 학생 모두에게 보이고 내려받기에도 들어갑니다. 실제 키나 비밀번호가 들어 있지 않은지 확인하세요. 켤까요?'))return;
  post('/api/env',{on:!S.env});
};
$('dl').onclick=()=>{
  if(toggled($('dl')))return;
  if(S.paused)return pop($('dl'),'<div class="ph">일시정지 중에는 내려받을 수 없습니다</div>',()=>{});
  const d=pickedDir();
  pop($('dl'),(cur?`<a class="mi" href="/api/raw?path=${enc(cur)}" download><span>이 파일</span><i>${esc(cur.split('/').pop())}</i></a>`:'')+(d?`<a class="mi" href="/api/dirzip?dir=${enc(d)}" download title="${esc(d)}"><span>고른 폴더 (zip)</span><i>${esc(d.split('/').pop())}</i></a>`:'')+'<a class="mi" href="/api/zip" download><span>전체 (zip)</span></a>',()=>setTimeout(closePop,0));
};
$('mdp').onclick=()=>{mdPrev=!mdPrev;store.set('mdp',mdPrev?'1':'0');srcOnce=false;if(doc)render()};
$('more').onclick=moreMenu;
new ResizeObserver(fitHead).observe(document.querySelector('header'));
headMo.observe(document.querySelector('header'),{childList:true,characterData:true,subtree:true,attributes:true,attributeFilter:['style']});
headMo.observe(document.body,{attributes:true,attributeFilter:['class']});
$('side').onclick=()=>document.body.classList.toggle('noside');
$('shade').onclick=()=>document.body.classList.add('noside');
$('follow').onclick=()=>{setFollow(!follow);if(follow&&S.last&&(S.last!==cur||curV))load(S.last,{reveal:true})};
$('latest').onclick=()=>{if(cur)load(cur,{keep:true})};
$('pill').onclick=()=>{const p=pillPath;setFollow(true);if(p)load(p,{reveal:true})};
$('ptoast').onclick=e=>{if(e.target.closest('#ptx'))$('ptoast').style.display='none';else goPoint()};
$('defergo').onclick=flush;
$('scroll').addEventListener('pointerdown',e=>{if(e.button===0)ptrDown=true});
addEventListener('pointerup',()=>{ptrDown=false;kick()});
addEventListener('pointercancel',()=>{ptrDown=false;kick()});
addEventListener('blur',()=>{ptrDown=false});
document.addEventListener('selectionchange',kick);
document.addEventListener('copy',()=>{if(pending)setTimeout(flush,1000)});     // 복사했으면 1초 뒤 반영
$('fsm').onclick=()=>setFs(fs-1);
$('fsp').onclick=()=>setFs(fs+1);
$('mtog').onclick=()=>setMOn(!mOn);
$('mbox').onclick=msgMenu;
$('mx').onclick=closeMsg;
$('mmodal').onclick=e=>{if(e.target===$('mmodal'))closeMsg()};
$('mbtns').onclick=async e=>{
  const a=e.target.closest('[data-a]'),m=M.find(x=>x.id===mShown);if(!a||!m)return;
  if(a.dataset.a==='vote')return sendVote(m);
  if(a.dataset.a==='who'){pollWho=!pollWho;return paintMsg(m)}
  if(a.dataset.a==='end')return post('/api/msg',{end:m.id});
  if(a.dataset.a==='answers'){      // 주관식 답을 한 번에. 제출자를 보이게 해 둔 때만 이름도 넣는다
    const l=m.answers.map(x=>(pollWho?x.name+': ':'')+x.text),ok=await copyText(l.join(l.some(x=>x.includes('\n'))?'\n\n':'\n'));
    a.textContent=ok?'복사됨 ✓':'복사 실패';setTimeout(()=>{a.textContent='답 모두 복사'},1500);return;
  }
  if(a.dataset.a==='raw'){mRaw=!mRaw;return paintMsg(m)}
  const was=a.dataset.l||(a.dataset.l=a.textContent),ok=await copyText(m.text);    // 두 번 눌러도 원래 이름으로 돌아오게
  a.textContent=ok?'복사됨 ✓':'복사 실패';clearTimeout(a._t);a._t=setTimeout(()=>{a.textContent=was},1500);
};
$('mbody').onchange=e=>{
  if(e.target.name!=='pv')return;
  pollPick[mShown]=new Set([...$('mbody').querySelectorAll('input[name=pv]:checked')].map(i=>+i.value));
  askChanged();
};
$('mbody').oninput=e=>{if(e.target.id==='pans'){askText[mShown]=e.target.value;askChanged()}};
function askChanged(){const m=M.find(x=>x.id===mShown);pollErr='';if(m&&isAsk(m.kind))askNote(m)}
$('glist').onclick=e=>{const b=e.target.closest('[data-n]');if(b){if(es&&b.dataset.n===myName)return ungate();joinAs(b.dataset.n)}};
$('rclose').onclick=()=>$('lmodal').style.display='none';
$('rbulk').onclick=()=>rosterBulk(!$('lmodal')._bulk);
$('raddb').onclick=rosterAdd;
$('radd').onkeydown=e=>{if(e.key==='Enter'&&!e.isComposing)rosterAdd()};      // 한글을 조합하는 중의 Enter는 글자를 끝내는 것이다
$('rlist').onkeydown=e=>{
  if(e.target.id!=='redit')return;
  if(e.key==='Enter'&&!e.isComposing)rosterDo({rename:[rEdit,e.target.value]});
  else if(e.key==='Escape'){e.stopPropagation();rEdit=null;paintRoster()}
};
$('rlist').onclick=e=>{
  const b=e.target.closest('[data-r]');if(!b)return;
  const n=roster[+b.closest('[data-i]').dataset.i],a=b.dataset.r;
  if(a==='save')return rosterDo({rename:[rEdit,$('redit').value]});
  if(a==='del'&&rSure===n)return rosterDo({del:n});
  $('lerr').textContent=a==='del'&&rOn.includes(n)?'접속 중인 학생입니다. 삭제하면 이름을 다시 골라야 합니다':'';$('lerr').style.color='var(--warn)';
  rEdit=a==='edit'?n:null;rSure=a==='del'?n:null;paintRoster();
};
$('lsave').onclick=saveRoster;
$('copt').onkeydown=e=>{if(e.key==='Enter'&&(e.ctrlKey||e.metaKey)){e.preventDefault();sendMsg()}};
$('msend').onclick=composeModal;
$('ckind').onclick=e=>{const b=e.target.closest('[data-k]');if(b){cPicked=true;setKind(b.dataset.k)}};
$('ctext').oninput=()=>{if(!cPicked)setKind(guessKind($('ctext').value));$('cerr').textContent=''};
$('ctext').onkeydown=e=>{
  if(e.key==='Enter'&&(e.ctrlKey||e.metaKey)){e.preventDefault();sendMsg()}
  else if(e.key==='Tab'&&!e.shiftKey){e.preventDefault();document.execCommand('insertText',false,'\t')}    // 코드 들여쓰기
};
$('csend').onclick=sendMsg;
$('ccancel').onclick=()=>$('cmodal').style.display='none';
$('join').onclick=joinModal;
$('ver').onclick=relModal;
$('rx').onclick=()=>$('rmodal').style.display='none';
$('rmodal').onclick=e=>{if(e.target===$('rmodal'))$('rmodal').style.display='none'};
$('jclose').onclick=()=>$('modal').style.display='none';
$('modal').onclick=e=>{if(e.target===$('modal'))$('modal').style.display='none'};
$('me').onclick=()=>pickName();                       // 실명제가 아니면 이름을 적는 창이 열린다
$('nok').onclick=()=>setName($('nin').value);
$('nskip').onclick=()=>setName(myName||'');
$('nin').onkeydown=e=>{if(e.key==='Enter')setName($('nin').value)};
$('grip').onpointerdown=e=>{
  e.preventDefault();$('grip').classList.add('drag');
  const mv=ev=>setSw(ev.clientX);
  addEventListener('pointermove',mv);
  addEventListener('pointerup',()=>{removeEventListener('pointermove',mv);$('grip').classList.remove('drag');store.set('sw',Math.round(sw))},{once:true});
};
document.addEventListener('pointerdown',e=>{if(popFor&&!e.target.closest('#pop')&&!popFor.contains(e.target))closePop()});
document.addEventListener('keydown',e=>{
  if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='k'){e.preventDefault();document.body.classList.remove('noside');$('q').focus();$('q').select()}
  else if(e.key==='Escape'){
    if(popFor)closePop();
    else if($('mmodal').style.display==='flex')closeMsg();
    else if($('cmodal').style.display==='flex')$('cmodal').style.display='none';
    else if($('lmodal').style.display==='flex')$('lmodal').style.display='none';
    else if($('rmodal').style.display==='flex')$('rmodal').style.display='none';
    else if($('modal').style.display==='flex')$('modal').style.display='none';
    else if(document.activeElement===$('q')){$('q').value='';runSearch();$('q').blur()}
  }
});
setFs(fs);setSw(sw);setWrap(wrap);setInd(ind);setTheme(store.get('theme','dark'));setMOn(mOn);
if(innerWidth<=760)document.body.classList.add('noside');
$('quit').onclick=async()=>{
  if(!confirm('내 자료 보기를 끝낼까요?'))return;
  try{await fetch('/api/quit',{method:'POST',headers:{'X-Live-Code':'1'}})}catch(e){}
  if(es)es.close();
  document.body.innerHTML='<div style="margin:auto;color:var(--mut)">내 자료 보기를 끝냈습니다. 이 탭은 닫아도 됩니다.</div>';
};
async function folderMenu(){
  let d;try{d=await (await fetch('/api/folders')).json()}catch(e){return}
  const rows=d.recent.map(f=>{
    const on=f.path===d.current;
    return `<div class="mi${on?' on':''}${f.ok?'':' gone'}" data-f="${esc(f.path)}" title="${esc(f.path)}"><b class="ck">${on?'✓':''}</b><span>${esc(f.name)}</span><i>${esc(f.parent.split(/[\\/]/).filter(Boolean).pop()||'')}</i>${on?'':`<button data-x="${esc(f.path)}" title="이 목록에서만 지웁니다. 폴더는 그대로 있습니다">지우기</button>`}</div>`}).join('');
  pop($('fold'),'<div class="ph">볼 폴더</div>'+rows+'<div class="mi" data-pick="1"><b class="ck"></b><span>다른 폴더 고르기…</span></div>',async e=>{
    const x=e.target.closest('[data-x]'),m=e.target.closest('.mi');
    if(!m)return;
    if(!x&&m.dataset.f===d.current)return closePop();
    const body=x?{forget:x.dataset.x}:m.dataset.pick?{pick:true}:{path:m.dataset.f};
    if(!x)closePop();
    let r=null;
    try{r=await (await fetch('/api/folder',{method:'POST',headers:{'X-Live-Code':'1','Content-Type':'application/json'},body:JSON.stringify(body)})).json()}catch(e){}
    if(x)return folderMenu();
    if(r&&r.msg)alert(r.msg);
    if(r&&r.current!==d.current)location.reload();
  });
}
$('collapse').onclick=collapseAll;
// 자료 받기: 보고 있는 폴더에서 git pull. 바뀐 파일은 폴더 감시가 곧 화면에 반영한다
$('gitpull').onclick=async()=>{
  const b=$('gitpull');if(b.disabled)return;
  if(popFor===b)return closePop();
  b.disabled=true;b.textContent='받는 중…';
  let r=null;
  try{r=await (await fetch('/api/git/pull',{method:'POST',headers:{'X-Live-Code':'1','Content-Type':'application/json'},body:'{}'})).json()}catch(e){}
  b.disabled=false;b.textContent='자료 받기';
  if(!r)r={ok:false,msg:'받지 못했습니다. 내 자료 보기가 떠 있는지 확인하세요.'};
  const files=(r.files||[]).map(f=>`<div class="mi" data-g="${esc(f)}" title="${esc(f)}"><span>${esc(f)}</span></div>`).join('');
  pop(b,`<div class="ph" style="color:var(--${r.ok?'fg':'bad'});font-size:13px">${esc(r.msg)}</div>`+files+(r.more?`<div class="ph">그 밖에 ${r.more}개</div>`:'')+(r.detail?`<div class="gitout">${esc(r.detail)}</div>`:''),e=>{
    const m=e.target.closest('[data-g]');if(!m)return;     // 받은 파일을 누르면 바로 연다
    closePop();if(m.dataset.g in mt)load(m.dataset.g);
  });
};
$('fold').onclick=()=>popFor===$('fold')?closePop():folderMenu();
if(priv){setFollow(false);document.title=APP;fetch('/api/git').then(r=>r.json()).then(g=>{document.body.classList.toggle('git',!!g.repo);if(g.branch)$('gitpull').title+=' ('+g.branch+')'}).catch(()=>{})}
(async()=>{
  if(adm){try{isAdmin=!!(await (await fetch('/api/admin',{headers:ah()})).json()).ok}catch(e){}}
  document.body.classList.toggle('admin',isAdmin);paintVer();
  renderMCount();
  enter();
})();
</script></body></html>"""

PAGE_RAW = PAGE.encode("utf-8")
PAGE_GZ = gzip.compress(PAGE_RAW, 9)


def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def default_data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    return Path(base) / "live_code"


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128     # 학생들이 한꺼번에 접속해도 연결이 거절되지 않게
    # 윈도우에서는 SO_REUSEADDR가 켜져 있으면 이미 쓰는 포트에도 또 열린다. 그러면 같은 포트에
    # 서버가 여러 개 겹쳐 떠서 "이미 떠 있으면 그 화면을 다시 연다"가 동작하지 않는다
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def handle_error(self, request, client_address):
        import sys
        if isinstance(sys.exc_info()[1], OSError):      # 학생이 탭을 닫은 경우
            return
        super().handle_error(request, client_address)


def tk_ask(code: str) -> str:
    """폴더 고르기 같은 창을 잠깐 띄운다. 따로 띄우고 끝내므로 Tk가 메모리에 남지 않는다."""
    import subprocess
    import sys
    fd, out = tempfile.mkstemp(suffix=".txt")
    os.close(fd)
    try:
        subprocess.run([sys.executable, "-c", code, out], timeout=600,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return Path(out).read_text(encoding="utf-8").strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""
    finally:
        try:
            os.unlink(out)
        except OSError:
            pass


ASK_FOLDER = """import sys, tkinter as tk
from tkinter import filedialog
r = tk.Tk(); r.withdraw(); r.attributes('-topmost', True)
d = filedialog.askdirectory(parent=r, title='내 자료 보기 - 볼 폴더를 고르세요')
open(sys.argv[1], 'w', encoding='utf-8').write(d or '')
"""


def private_conf() -> Path:
    return DATA_DIR / "private.json"


MAX_PRIVATE = 12                 # 내 자료 보기가 기억하는 폴더 수


def private_folders():
    """내 자료 보기로 열었던 폴더들. 가장 최근 것이 앞이다. 학생 공유에서 이 폴더들을 막는 데도 쓴다."""
    try:
        d = json.loads(private_conf().read_text(encoding="utf-8"))
        seen = [d.get("folder")] + list(d.get("recent") or [])
        return [Path(x) for x in dict.fromkeys(x for x in seen if isinstance(x, str) and x)]
    except (OSError, ValueError, AttributeError, TypeError):
        return []


def save_private(folders):
    folders = [str(f) for f in folders][:MAX_PRIVATE]
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        private_conf().write_text(json.dumps({"folder": folders[0] if folders else "", "recent": folders},
                                             ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def remember_private(root: Path):
    save_private([root] + [f for f in private_folders() if f != root])


def switch_root(new: Path):
    """내 자료 보기에서 보는 폴더를 바꾼다. 읽어 둔 것을 모두 버리고 새 폴더를 훑는다."""
    global ROOT, hist_bytes, blob_bytes
    with load_lock, hist_lock:
        ROOT = new
        hist.clear()
        blobs.clear()
        hist_bytes = blob_bytes = 0
    files, dirs = scan()
    with cond:
        state["files"], state["dirs"], state["last"], state["point"] = files, dirs, None, None
        state["version"] += 1
        log.append((state["version"], [], True))
        cond.notify_all()
    remember_private(new)


def running_private(port: int):
    """그 포트에 내 자료 보기가 이미 떠 있으면 보고 있는 폴더를 돌려준다."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=1.5) as r:
            d = json.loads(r.read().decode("utf-8"))
        return d.get("path") if d.get("private") else None
    except (OSError, ValueError, AttributeError):
        return None


def open_private(a, port: int):
    """내 자료 보기용 서버를 연다. 이미 떠 있으면 그 화면을 다시 열고 (None, 포트)를 돌려준다."""
    for p in range(port, port + 10):
        try:
            return Server(("127.0.0.1", p), Handler), p
        except OSError:
            seen = running_private(p)
            if seen is None:
                continue                            # 다른 프로그램이 쓰는 포트
            if a.folder is None or Path(seen) == ROOT:
                return None, p
            try:                                    # 다른 폴더를 보고 있으면 끝내고 이 폴더로 다시 연다
                urllib.request.urlopen(urllib.request.Request(
                    f"http://127.0.0.1:{p}/api/quit", data=b"{}", headers={"X-Live-Code": "1"}), timeout=3).read()
            except OSError:
                pass
            for _ in range(30):
                time.sleep(0.1)
                try:
                    return Server(("127.0.0.1", p), Handler), p
                except OSError:
                    pass
    raise SystemExit(f"{port}번부터 열 수 있는 포트가 없습니다.")


def main(argv=None):
    global ROOT, JOIN_URL, ADMIN, DATA_DIR, HIST_DIR, PRIVATE, PAGE_RAW, PAGE_GZ
    global HIST_MAX_BYTES, BLOB_MAX_BYTES, MAX_VERSIONS
    ap = argparse.ArgumentParser()
    ap.add_argument("folder", nargs="?")
    ap.add_argument("--port", type=int)
    ap.add_argument("--data-dir", help="라이브러리와 저장 이력을 둘 곳")
    ap.add_argument("--no-save", action="store_true", help="저장 이력을 디스크에 남기지 않는다")
    ap.add_argument("--private", action="store_true",
                    help="내 자료 보기. 이 PC의 브라우저에서만 열리고 저장 이력을 남기지 않는다")
    ap.add_argument("--pick", action="store_true", help="내 자료 보기에서 폴더를 다시 고른다")
    ap.add_argument("--open", action="store_true", help="시작하면 브라우저로 연다")
    ap.add_argument("--version", action="version", version="Live Code " + VERSION)
    ap.add_argument("--release-notes", nargs="?", const="", metavar="버전",
                    help="업데이트 내역을 마크다운으로 찍고 끝낸다. 버전을 적으면 그 버전 것만")
    a = ap.parse_args(argv)
    if a.release_notes is not None:
        text = release_notes(a.release_notes)
        if not text:
            raise SystemExit(f"그런 버전이 없습니다: {a.release_notes}")
        print(text)
        return
    PRIVATE = a.private
    DATA_DIR = Path(a.data_dir).expanduser().resolve() if a.data_dir else default_data_dir()
    folder = a.folder
    if PRIVATE and not folder:
        last = None if a.pick else next(iter(private_folders()), None)
        folder = str(last) if last and last.is_dir() else tk_ask(ASK_FOLDER)
        if not folder:
            raise SystemExit("폴더를 고르지 않았습니다.")
    if not folder:
        ap.error("공유할 폴더를 적어 주세요")
    ROOT = Path(folder).expanduser().resolve()
    if not ROOT.is_dir():
        raise SystemExit(f"폴더가 없습니다: {ROOT}")
    port = a.port or (PRIV_PORT if PRIVATE else 8000)
    if PRIVATE:
        return serve_private(a, port)
    mine = next((f for f in private_folders() if f == ROOT or f in ROOT.parents or ROOT in f.parents), None)
    if mine:
        # 실수로 강사 자료를 학생에게 여는 일을 막는다
        raise SystemExit(f"'내 자료 보기'로 쓰는 폴더({mine})와 겹쳐서 학생에게 공유하지 않습니다. 다른 폴더를 고르세요.")
    ADMIN = os.environ.get("LIVE_CODE_ADMIN") or secrets.token_urlsafe(9)
    if not a.no_save:
        HIST_DIR = DATA_DIR / "history" / sha(str(ROOT), 12)
        if not load_history():
            HIST_DIR = None
    load_roster()
    files, dirs = scan()
    state["files"], state["dirs"] = files, dirs
    state["last"] = newest(files)
    try:
        server = Server(("0.0.0.0", port), Handler)
    except OSError:
        raise SystemExit(f"{port}번 포트를 이미 다른 프로그램이 쓰고 있습니다. --port 8001 처럼 바꿔 실행하세요.")
    JOIN_URL = f"http://{lan_ip()}:{port}"
    atexit.register(clean_zips, True)
    threading.Thread(target=warm, args=(dict(files),), daemon=True).start()
    threading.Thread(target=watcher, daemon=True).start()
    threading.Thread(target=prefetch, daemon=True).start()
    print(f"공유 폴더: {ROOT}")
    print(f"강사용 주소:  http://localhost:{port}/#admin={ADMIN}  (일시정지, 여기 보세요, 팝업 메시지)")
    print(f"학생 접속용:  {JOIN_URL}  (같은 Wi-Fi)")
    print("저장 이력: " + (str(HIST_DIR) if HIST_DIR else "디스크에 남기지 않음"))
    print("종료: Ctrl+C", flush=True)
    if a.open:
        import webbrowser
        webbrowser.open(f"http://localhost:{port}/#admin={ADMIN}")
    if os.environ.get("LIVE_CODE_WITH_PARENT") == "1":
        threading.Thread(target=with_parent, args=(server,), daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


def with_parent(server):
    """띄운 쪽(PlayLab 확장)이 끝나면 같이 끝난다. 띄운 쪽이 표준 입력에 관을 꽂아 두고, 그쪽이 어떻게 끝나든
    (강제 종료 포함) 관이 닫히면 여기서 읽기가 끝난다. Windows에서는 uv를 PID로 꺼도 그 아래 python이 남아서
    8000번을 계속 쥐고 있었다. LIVE_CODE_WITH_PARENT=1일 때만 쓴다(표준 입력이 비어 있으면 바로 끝나 버리므로)."""
    import sys
    try:
        while sys.stdin.buffer.read(4096):
            pass
    except Exception:
        return                                   # 표준 입력이 없다. 지켜볼 수 없으니 그냥 둔다
    t = threading.Timer(3, os._exit, (0,))       # 열려 있는 연결 때문에 안 끝나면 그냥 끝낸다
    t.daemon = True
    t.start()
    server.shutdown()


def serve_private(a, port: int):
    """내 자료 보기. 127.0.0.1에만 열어서 다른 PC에서는 접속 자체가 되지 않는다.
    저장 이력을 디스크에 남기지 않고, 파일은 열 때만 읽고, 메모리에 쌓는 양도 작게 잡는다."""
    global PAGE_RAW, PAGE_GZ, HIST_MAX_BYTES, BLOB_MAX_BYTES, MAX_VERSIONS, MAX_BYTES
    import webbrowser
    HIST_MAX_BYTES, BLOB_MAX_BYTES, MAX_VERSIONS = 20_000_000, 40_000_000, 2
    MAX_BYTES = 2_000_000        # 교안 md는 300KB를 넘는 것이 많다. 학생 공유의 상한은 그대로 둔다
    server, port = open_private(a, port)
    url = f"http://localhost:{port}"
    if server is None:
        print(f"이미 열려 있습니다: {url}", flush=True)
        webbrowser.open(url)
        return
    remember_private(ROOT)
    PAGE_RAW = PAGE.replace("<body>", '<body class="private">', 1).encode("utf-8")
    PAGE_GZ = gzip.compress(PAGE_RAW, 9)
    files, dirs = scan()
    state["files"], state["dirs"] = files, dirs
    atexit.register(clean_zips, True)
    threading.Thread(target=watcher, daemon=True).start()
    threading.Thread(target=prefetch, daemon=True).start()
    print(f"내 자료 보기: {ROOT}")
    print(f"주소: {url}  (이 PC에서만 열립니다)")
    print("종료: 화면의 끝내기 또는 Ctrl+C", flush=True)
    if a.open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
