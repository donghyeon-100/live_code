"""Live Code 자동 테스트. 표준 라이브러리만 쓴다.

실행:
    uv run --no-project python -m unittest -v test_live_code
"""
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import live_code as lc  # noqa: E402


def load_app():
    loader = importlib.machinery.SourceFileLoader("live_code_app", str(HERE / "live_code_app.pyw"))
    spec = importlib.util.spec_from_loader("live_code_app", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def notebook(cells):
    out = []
    for kind, src, *outs in cells:
        c = {"cell_type": kind, "metadata": {}, "source": src}
        if kind == "code":
            c.update(execution_count=1, outputs=list(outs))
        out.append(c)
    return json.dumps({"cells": out, "metadata": {"kernelspec": {"language": "python"}}, "nbformat": 4,
                       "nbformat_minor": 5}, ensure_ascii=False)


class DiffTest(unittest.TestCase):
    def test_changed_and_inserted_lines(self):
        self.assertEqual(lc.diff_lines(list("abcd"), list("abXd")), ([[3, 3]], []))
        self.assertEqual(lc.diff_lines(list("ab"), list("aXYb")), ([[2, 3]], []))

    def test_deleted_lines_point_at_the_next_line(self):
        self.assertEqual(lc.diff_lines(list("abcd"), list("ad")), ([], [2]))
        self.assertEqual(lc.diff_lines(list("abc"), list("ab")), ([], [3]))      # 맨 끝이 지워진 경우

    def test_no_change(self):
        self.assertEqual(lc.diff_lines(list("abc"), list("abc")), ([], []))

    def test_separate_edits(self):
        a = [str(i) for i in range(20)]
        b = list(a)
        b[2], b[15] = "x", "y"
        self.assertEqual(lc.diff_lines(a, b), ([[3, 3], [16, 16]], []))

    def test_unified_marks_and_folds(self):
        a = [str(i) for i in range(30)]
        b = list(a)
        b[10] = "changed"
        rows = lc.unified(a, b)
        self.assertEqual([r for r in rows if r[0] in "+-"], [["-", 11, None, "10"], ["+", None, 11, "changed"]])
        self.assertEqual(rows[0], ["@", None, None, 7])          # 앞의 같은 줄 7개는 접힌다
        self.assertEqual(rows[-1][0], "@")
        self.assertEqual(lc.unified(a, a), [])


class ReadTest(unittest.TestCase):
    def test_decode_handles_windows_encodings(self):
        self.assertEqual(lc.decode("가\r\n나".encode("utf-8-sig")), "가\n나")
        self.assertEqual(lc.decode("한글".encode("cp949")), "한글")
        self.assertEqual(lc.decode("한글".encode("utf-16")), "한글")
        self.assertIsNone(lc.decode(b"\x00\x01\x02binary"))

    def test_clean_text_keeps_last_progress_state(self):
        self.assertEqual(lc.clean_text("10%\r50%\r100%\ndone"), "100%\ndone")
        self.assertEqual(lc.clean_text("\x1b[31mred\x1b[0m"), "red")

    def test_excluded_names(self):
        for name in (".env", ".env.local", "credentials.json", "id.pem"):
            self.assertFalse(lc.name_ok(name), name)
        self.assertTrue(lc.name_ok("photo.PNG"))          # 이미지는 1.8.0부터 보인다
        self.assertTrue(lc.name_ok("app.py"))


class NotebookTest(unittest.TestCase):
    def setUp(self):
        lc.blobs.clear()
        lc.HIST_DIR = None

    def test_images_are_pulled_out(self):
        png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
        text = notebook([("code", "plot()", {"output_type": "display_data", "metadata": {},
                                             "data": {"image/png": png, "text/plain": "<Figure>"}})])
        lang, cells = lc.parse_nb(text)
        out = cells[0]["o"][0]
        self.assertEqual((lang, out["k"], out["w"], out["ht"]), ("python", "i", 1, 1))
        self.assertNotIn(png, json.dumps(cells))
        self.assertEqual(lc.get_blob(out["h"])[0], "image/png")

    def test_latex_output_is_rendered_as_markdown(self):
        text = notebook([("code", "x", {"output_type": "execute_result", "metadata": {},
                                        "data": {"text/latex": "$x^2$", "text/plain": "x**2"}})])
        self.assertEqual(lc.parse_nb(text)[1][0]["o"], [{"k": "m", "x": "$x^2$"}])

    def test_changed_lines_inside_a_cell(self):
        old = lc.parse_nb(notebook([("markdown", "# 제목"), ("code", "a = 1\nb = 2\nc = 3"), ("code", "keep()")]))[1]
        new = lc.parse_nb(notebook([("markdown", "# 제목"), ("code", "a = 1\nb = 20\nc = 3"), ("code", "keep()"),
                                    ("code", "brand_new()")]))[1]
        marked = lc.mark_cells(old, new)
        self.assertNotIn("c", marked[0])
        self.assertEqual((marked[1]["c"], marked[1]["cl"], marked[1]["cd"]), (1, [[2, 2]], []))
        self.assertNotIn("c", marked[2])
        self.assertEqual(marked[3]["c"], 1)
        self.assertNotIn("cl", marked[3])                        # 새 셀은 셀 전체를 표시한다

    def test_output_only_change(self):
        def nb(text):
            return lc.parse_nb(notebook([("code", "run()", {"output_type": "stream", "name": "stdout", "text": text})]))[1]
        self.assertEqual(lc.mark_cells(nb("1\n"), nb("2\n"))[0]["c"], 2)


class HistoryTest(unittest.TestCase):
    def setUp(self):
        lc.hist.clear()
        lc.hist_bytes = 0
        lc.journal = None

    def add(self, text, ts):
        ver = lc.add_version("f.py", lc.Version((int(ts * 1e9), len(text)), "text", text=text))
        ver.ts = ts
        return ver

    def test_same_content_is_not_a_new_version(self):
        self.add("a", 100)
        self.add("a", 200)
        self.assertEqual(len(lc.hist["f.py"]), 1)

    def test_frequent_saves_are_thinned(self):
        self.add("v0", 0)
        for i in range(1, 62):                                   # 1초마다 61번 저장
            self.add(f"v{i}", 1000 + i)
        times = [v.ts for v in lc.hist["f.py"]]
        self.assertLess(len(times), 8)
        self.assertEqual(lc.hist["f.py"][-1].text, "v61")        # 최신본은 항상 남는다
        self.assertEqual(lc.hist["f.py"][0].text, "v0")          # 처음 상태도 남는다
        gaps = [b - a for a, b in zip(times[1:-1], times[2:-1])]
        self.assertTrue(all(g >= lc.MIN_GAP for g in gaps), gaps)

    def test_latest_is_compared_with_a_minute_ago(self):
        self.add("v0", 0)
        self.add("v1", 1000)
        self.add("v2", 1040)
        last = self.add("v3", 1100)
        self.assertEqual(lc.pick_base("f.py", last).text, "v2")  # 60초보다 오래된 것 중 가장 최근
        first = lc.hist["f.py"][0]
        self.assertIsNone(lc.pick_base("f.py", first))

    def test_first_changed_line(self):
        self.add("a\nb\nc\n", 0)
        self.assertEqual(self.add("a\nB\nc\n", 100).at, 2)


class ReleaseTest(unittest.TestCase):
    def test_newest_first_and_matches_version(self):
        vs = [tuple(map(int, r["v"].split("."))) for r in lc.RELEASES]
        self.assertEqual(vs, sorted(vs, reverse=True))
        self.assertEqual(len(set(vs)), len(vs))
        self.assertEqual(lc.RELEASES[0]["v"], lc.VERSION)
        for r in lc.RELEASES:
            self.assertRegex(r["date"], r"^\d{4}-\d{2}-\d{2}$")
            self.assertTrue(r["title"] and r["items"])

    def test_notes_for_github(self):
        one = lc.release_notes("v" + lc.VERSION)
        self.assertEqual(one.count("\n") + 1, len(lc.RELEASES[0]["items"]))
        self.assertTrue(one.startswith("- "))
        self.assertEqual(lc.release_notes("0.0.1"), "")
        self.assertEqual(lc.release_notes().count("## v"), len(lc.RELEASES))


class AppTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = load_app()

    def test_qr_matches_verified_output(self):
        # 이 값은 QR 해독기(jsQR)로 읽어 주소가 그대로 나오는 것을 확인한 결과다
        m = self.app.qr_matrix("http://192.168.0.180:8000")
        bits = "".join("1" if c else "0" for row in m for c in row)
        self.assertEqual(len(m), 25)
        self.assertEqual(hashlib.sha1(bits.encode()).hexdigest(), QR_SHA1)

    def test_qr_structure(self):
        for text in ("a", "http://10.0.0.1:8000", "https://example.com/" + "x" * 150):
            m = self.app.qr_matrix(text)
            n = len(m)
            self.assertEqual((n - 17) % 4, 0)
            for ox, oy in ((0, 0), (n - 7, 0), (0, n - 7)):      # 세 모서리의 위치 찾기 패턴
                self.assertTrue(all(m[oy][ox + i] and m[oy + 6][ox + i] and m[oy + i][ox] and m[oy + i][ox + 6]
                                    for i in range(7)))
                self.assertTrue(all(m[oy + 2 + j][ox + 2 + i] for i in range(3) for j in range(3)))
        self.assertIsNone(self.app.qr_matrix("x" * 500))

    def test_icon_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.ico"
            self.app.make_icon(p)
            data = p.read_bytes()
            self.assertEqual(data[:6], b"\x00\x00\x01\x00\x05\x00")
            self.assertGreater(len(data), 5000)

    def test_icon_png(self):
        # mac·리눅스 창 아이콘. 조각마다 CRC가 맞아야 Tk가 읽는다
        import struct
        import zlib
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.png"
            self.app.make_png(p, 32)
            data = p.read_bytes()
        self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
        pos, kinds, idat = 8, [], b""
        while pos < len(data):
            n, kind = struct.unpack(">I4s", data[pos:pos + 8])
            body = data[pos + 8:pos + 8 + n]
            self.assertEqual(struct.unpack(">I", data[pos + 8 + n:pos + 12 + n])[0], zlib.crc32(kind + body) & 0xFFFFFFFF)
            kinds.append(kind)
            idat += body if kind == b"IDAT" else b""
            pos += 12 + n
        self.assertEqual(kinds, [b"IHDR", b"IDAT", b"IEND"])
        raw = zlib.decompress(idat)
        self.assertEqual(len(raw), 32 * (1 + 32 * 4))
        self.assertEqual(raw[1:5], b"\x00\x00\x00\x00")                          # 모서리는 투명
        mid = 16 * (1 + 32 * 4) + 1 + 4 * 4
        self.assertEqual(raw[mid:mid + 4], bytes((37, 99, 235, 255)))             # 안쪽은 파란 바탕


QR_SHA1 = "4388cbf495d75a97ace204fa19cc23403e380373"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class ServerTest(unittest.TestCase):
    """서버를 실제로 띄워서 확인한다."""
    TOKEN = "test-admin-token"

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name) / "share"
        cls.data = Path(cls.tmp.name) / "data"
        (cls.root / "src").mkdir(parents=True)
        (cls.root / "src" / "app.py").write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8")
        (cls.root / ".env").write_text("SECRET=1", encoding="utf-8")
        (cls.root / "nb.ipynb").write_text(notebook([("markdown", "# 제목"), ("code", "x = 1")]), encoding="utf-8")
        cls.proc = None
        cls.start()

    @classmethod
    def start(cls):
        cls.port = free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"
        env = dict(os.environ, LIVE_CODE_ADMIN=cls.TOKEN, PYTHONIOENCODING="utf-8")
        cls.proc = subprocess.Popen(
            [sys.executable, str(HERE / "live_code.py"), str(cls.root), "--port", str(cls.port),
             "--data-dir", str(cls.data)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cls.wait(lambda: cls.get("/api/status")[0] == 200, "서버가 뜨지 않았습니다")

    @classmethod
    def stop(cls):
        if cls.proc:
            cls.proc.terminate()
            cls.proc.wait(10)
            cls.proc = None

    @classmethod
    def tearDownClass(cls):
        cls.stop()
        cls.tmp.cleanup()

    @classmethod
    def get(cls, path, admin=False, body=None):
        headers = {"X-Admin": cls.TOKEN} if admin else {}
        data = None
        if body is not None:
            data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
        try:
            with urllib.request.urlopen(urllib.request.Request(cls.base + path, data=data, headers=headers), timeout=5) as r:
                raw = r.read()
                return r.status, json.loads(raw) if "json" in r.headers.get("Content-Type", "") else raw
        except urllib.error.HTTPError as e:
            return e.code, None
        except OSError:
            return 0, None

    @staticmethod
    def wait(cond, msg, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            try:
                if cond():
                    return
            except (KeyError, TypeError, IndexError):
                pass
            time.sleep(0.1)
        raise AssertionError(msg)

    def test_0_release_info(self):
        code, d = self.get("/api/releases")
        self.assertEqual(code, 200)
        self.assertEqual(d["version"], lc.VERSION)
        self.assertEqual([r["v"] for r in d["releases"]], [r["v"] for r in lc.RELEASES])
        self.assertEqual(self.get("/api/state")[1]["ver"], lc.VERSION)
        self.assertEqual(self.get("/api/status")[1]["ver"], lc.VERSION)
        out = subprocess.run([sys.executable, str(HERE / "live_code.py"), "--release-notes", lc.VERSION],
                             capture_output=True, env=dict(os.environ, PYTHONIOENCODING="utf-8"), timeout=20)
        self.assertEqual(out.returncode, 0)
        # Windows에서는 print가 줄 끝을 \r\n으로 쓴다
        self.assertEqual(out.stdout.decode("utf-8").replace("\r\n", "\n").strip(), lc.release_notes(lc.VERSION))

    def test_images_and_big_csv_for_students(self):
        listed = lambda: {f[0] for f in self.get("/api/state")[1]["files"]}
        png = b"\x89PNG\r\n\x1a\n" + b"0" * 400_000
        last = self.get("/api/state")[1]["last"]
        (self.root / "pic.png").write_bytes(png)
        self.wait(lambda: "pic.png" in listed(), "그림이 목록에 없습니다")
        self.assertEqual(self.get("/api/state")[1]["last"], last)            # 그림 때문에 학생 화면이 옮겨 가지 않는다
        self.assertEqual(self.get("/api/doc?path=pic.png")[1]["kind"], "img")
        self.assertEqual(self.get("/api/img?path=pic.png")[1], png)
        self.assertEqual(self.get("/api/raw?path=pic.png")[1], png)
        self.assertEqual(self.get("/api/history?path=pic.png")[1]["versions"], [])
        self.get("/api/search?q=needle")
        rows = "a,b\n" + "".join(f"{i},값{i}\n" for i in range(60_000))
        (self.root / "big.csv").write_bytes(rows.encode("utf-8"))
        (self.root / "big.txt").write_bytes(rows.encode("utf-8"))            # 표가 아닌 큰 글 파일은 그대로 빠진다
        (self.root / "key.pem").write_text("x")
        self.wait(lambda: "big.csv" in listed(), "큰 CSV가 목록에 없습니다")
        d = self.get("/api/doc?path=big.csv")[1]
        self.assertEqual(d["cut"], len(rows.encode("utf-8")))
        self.assertTrue(rows.startswith(d["text"]) and d["text"].endswith("\n") and len(d["text"]) <= lc.DATA_HEAD)
        self.assertEqual(self.get("/api/raw?path=big.csv")[1], rows.encode("utf-8"))
        self.assertFalse({"big.txt", "key.pem"} & listed())
        self.get("/api/pause", admin=True, body={"on": True})
        self.assertEqual(self.get("/api/img?path=pic.png")[0], 423)
        self.get("/api/pause", admin=True, body={"on": False})

    def test_excel_for_students(self):
        listed = lambda: {f[0]: f[1] for f in self.get("/api/state")[1]["files"]}
        last = self.get("/api/state")[1]["last"]
        data = b"PK\x03\x04" + os.urandom(2_000_000)                         # 엑셀은 글이 아니고 300KB를 쉽게 넘는다
        (self.root / "~$sales.xlsx").write_bytes(b"lock")                    # 엑셀이 파일을 여는 동안 만드는 임시 파일
        (self.root / "sales.xlsx").write_bytes(data)
        (self.root / "old.xls").write_bytes(b"\xd0\xcf\x11\xe0" + b"\0" * 100)
        self.wait(lambda: {"sales.xlsx", "old.xls"} <= listed().keys(), "엑셀이 목록에 없습니다")
        self.assertNotIn("~$sales.xlsx", listed())
        self.assertEqual(self.get("/api/state")[1]["last"], last)            # 엑셀 때문에 학생 화면이 옮겨 가지 않는다
        d = self.get("/api/doc?path=sales.xlsx")[1]
        self.assertEqual((d["kind"], d["size"]), ("x", len(data)))
        self.assertEqual(self.get("/api/raw?path=sales.xlsx")[1], data)
        self.assertEqual(self.get("/api/sum?path=sales.xlsx")[1]["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(self.get("/api/raw?path=~$sales.xlsx")[0], 404)
        self.assertEqual(self.get("/api/sum?path=../x.xlsx")[0], 404)
        was, new = listed()["sales.xlsx"], data + b"1"                       # 다시 저장하면 새 내용을 준다
        (self.root / "sales.xlsx").write_bytes(new)
        self.wait(lambda: listed()["sales.xlsx"] != was, "바뀐 엑셀이 알려지지 않았습니다")
        self.assertEqual(self.get("/api/doc?path=sales.xlsx")[1]["size"], len(new))
        self.assertEqual(self.get("/api/raw?path=sales.xlsx")[1], new)
        self.get("/api/pause", admin=True, body={"on": True})
        self.assertEqual([self.get(f"/api/{r}?path=sales.xlsx")[0] for r in ("raw", "sum")], [423, 423])
        self.get("/api/pause", admin=True, body={"on": False})

    def write(self, text, name="src/app.py"):
        time.sleep(0.05)
        (self.root / name).write_text(text, encoding="utf-8")

    def doc(self, name="src/app.py", extra=""):
        return self.get("/api/doc?path=" + name + extra)[1]

    def setUp(self):
        self.get("/api/pause", admin=True, body={"on": False})

    def test_1_lists_files_and_hides_secrets(self):
        files = [f[0] for f in self.get("/api/state")[1]["files"]]
        self.assertEqual(sorted(files), ["nb.ipynb", "src/app.py"])
        self.assertEqual(self.get("/api/doc?path=.env")[0], 404)
        self.assertEqual(self.get("/api/raw?path=.env")[0], 404)
        self.assertEqual(self.get("/api/raw?path=../data/x")[0], 404)
        self.assertEqual(self.get("/lib/evil.js")[0], 404)
        self.assertEqual(self.get("/lib/../live_code.py")[0], 404)

    def test_2_save_shows_changed_lines(self):
        self.write("a = 1\nb = 20\nc = 3\nd = 4\n")
        self.wait(lambda: "b = 20" in self.doc()["text"], "저장이 반영되지 않았습니다")
        d = self.doc()
        self.assertEqual((d["chg"], d["del"], d["at"]), ([[2, 2], [4, 4]], [], 2))
        versions = self.get("/api/history?path=src/app.py")[1]["versions"]
        self.assertEqual(len(versions), 2)
        rows = self.get(f"/api/diff?path=src/app.py&a={versions[0]['v']}")[1]["rows"]
        self.assertEqual([r[0] + r[3] for r in rows if r[0] != " "], ["-b = 2", "+b = 20", "+d = 4"])
        old = self.doc(extra=f"&v={versions[0]['v']}")
        self.assertEqual(old["text"], "a = 1\nb = 2\nc = 3\n")

    def test_3_pause_needs_admin_and_holds_changes(self):
        self.wait(lambda: self.doc()["text"], "문서를 읽지 못했습니다")
        before = self.doc()["text"]
        self.assertEqual(self.get("/api/pause", body={"on": True})[0], 403)
        self.assertEqual(self.get("/api/pause", admin=True, body={"on": True})[1], {"paused": True})
        self.write(before + "secret_answer = 42\n")
        time.sleep(1.2)
        self.assertEqual(self.doc()["text"], before)
        self.assertEqual(self.get("/api/raw?path=src/app.py")[0], 423)
        self.assertEqual(self.get("/api/zip")[0], 423)
        self.assertTrue(self.get("/api/status")[1]["paused"])
        self.get("/api/pause", admin=True, body={"on": False})
        self.wait(lambda: "secret_answer" in self.doc()["text"], "재개 뒤에 반영되지 않았습니다")

    def test_4_point_is_broadcast(self):
        self.assertEqual(self.get("/api/point", body={"path": "src/app.py", "n": 2})[0], 403)
        p = self.get("/api/point", admin=True, body={"path": "src/app.py", "n": 2})[1]["point"]
        self.assertEqual((p["path"], p["n"]), ("src/app.py", 2))
        self.assertEqual(self.get("/api/state")[1]["point"]["n"], 2)
        self.assertIsNone(self.get("/api/point", admin=True, body={"path": "nope.py", "n": 1})[1]["point"])

    def test_5_viewer_names_are_for_the_teacher_only(self):
        url = self.base + "/events?c=student1&n=" + urllib.request.quote("홍길동")
        with urllib.request.urlopen(url, timeout=5) as stream:
            first = json.loads(stream.readline().decode()[6:])
            self.assertTrue(first["init"])
            self.assertEqual(first["viewers"], 1)
            self.assertEqual(self.get("/api/viewers")[0], 403)
            names = [v["name"] for v in self.get("/api/viewers", admin=True)[1]["viewers"]]
            self.assertEqual(names, ["홍길동"])
            self.assertNotIn("names", self.get("/api/status")[1])
        self.wait(lambda: self.get("/api/status")[1]["viewers"] == 0, "접속자 수가 줄지 않았습니다", 20)

    def test_55_popup_messages(self):
        send = lambda body, admin=True: self.get("/api/msg", admin=admin, body=body)
        self.assertEqual(send({"kind": "code", "text": "print(1)"}, admin=False)[0], 403)
        before = self.get("/api/state")[1]["mseq"]
        # 링크는 http(s) 주소 하나만, 너무 긴 것과 빈 것은 받지 않는다
        for bad in ({"kind": "link", "text": "javascript:alert(1)"}, {"kind": "link", "text": "https://a.b c"},
                    {"kind": "code", "text": " \n "}, {"kind": "nope", "text": "x"},
                    {"kind": "text", "text": "a" * 100_001}):
            r = send(bad)
            self.assertEqual(r[0], 200)
            self.assertFalse(r[1]["ok"], bad["text"][:30])
        self.assertEqual(self.get("/api/state")[1]["mseq"], before)
        url = self.base + "/events?c=student2&n=x"
        with urllib.request.urlopen(url, timeout=5) as stream:
            self.assertEqual(json.loads(stream.readline().decode()[6:])["mseq"], before)
            stream.readline()
            self.assertTrue(send({"kind": "code", "text": "\n    x = 1\n", "lang": "Python"})[1]["ok"])
            while True:                                      # 접속자 수 알림이 먼저 올 수 있다
                line = stream.readline().decode()
                if line.startswith("data: ") and json.loads(line[6:]).get("mseq") == before + 1:
                    break
        self.assertTrue(send({"kind": "link", "text": "https://example.com/a?b=1&c=2"})[1]["ok"])
        ms = self.get("/api/msgs")[1]["msgs"]               # 학생도 읽을 수 있다
        self.assertEqual([(m["kind"], m["text"], m["lang"]) for m in ms[-2:]],
                         [("code", "    x = 1", "python"), ("link", "https://example.com/a?b=1&c=2", "")])
        self.assertLess(ms[-2]["id"], ms[-1]["id"])
        send({"del": ms[-1]["id"]})
        self.assertEqual([m["id"] for m in self.get("/api/msgs")[1]["msgs"]], [m["id"] for m in ms[:-1]])

    def events(self, cid, extra=""):
        s = urllib.request.urlopen(self.base + f"/events?c={cid}{extra}", timeout=8)
        self.addCleanup(s.close)
        return s

    @staticmethod
    def until(stream, key):
        while True:
            line = stream.readline().decode()
            if not line:
                return None
            if line.startswith("data: ") and key in json.loads(line[6:]):
                return json.loads(line[6:])

    def test_58_real_names(self):
        join = lambda c, name, **k: self.get("/api/join", body=dict(k, c=c, name=name))[1]
        self.assertEqual(self.get("/api/roster", body={"names": ["가나다"]})[0], 403)       # 학생은 명단을 못 바꾼다
        self.assertTrue(self.get("/api/roster", admin=True, body={"names": [" 가나다 ", "라마바", "가나다", ""]})[1]["ok"])
        self.addCleanup(self.get, "/api/roster", True, {"names": []})
        self.assertEqual(self.get("/api/roster")[1], {"names": ["가나다", "라마바"], "on": []})
        self.assertEqual(json.loads((self.data / "roster.json").read_text(encoding="utf-8"))["names"], ["가나다", "라마바"])
        self.assertIsNotNone(self.until(self.events("r1", "&n=x&a=1"), "need"))              # 이름을 안 골랐고 강사도 아니다
        self.assertEqual(join("r1", "모르는이름")["why"], "list")
        self.assertTrue(join("r1", "가나다")["ok"])
        a = self.events("r1")
        self.assertIsNotNone(self.until(a, "init"))
        self.assertEqual(self.get("/api/roster")[1]["on"], ["가나다"])
        self.assertTrue(join("r1", "가나다")["ok"])                                          # 같은 브라우저는 다시 들어와도 된다
        self.assertEqual(join("r2", "가나다"), {"ok": False, "why": "taken"})
        self.assertIsNotNone(self.until(self.events("r2"), "need"))
        self.assertTrue(join("r2", "가나다", force=True)["ok"])
        self.assertEqual(self.until(a, "kicked"), {"kicked": "가나다"})                       # 이전 연결은 끊긴다
        self.assertEqual(a.read().strip(), b"")
        b = self.events("r2")
        self.assertIsNotNone(self.until(b, "init"))
        self.assertEqual(self.until(self.events("r1"), "kicked"), {"kicked": "가나다"})       # 끊긴 쪽이 저절로 다시 붙지 못한다
        self.assertEqual(join("r1", "가나다")["why"], "taken")
        self.assertTrue(self.get("/api/join", admin=True, body={"c": "t9"})[1]["ok"])
        self.assertIn("pseq", self.until(self.events("t9", "&n=T&a=1"), "init"))             # 강사는 이름 없이 들어온다
        self.assertIn("가나다", [v["name"] for v in self.get("/api/viewers", admin=True)[1]["viewers"]])
        # 한 사람이 한 표. 이름을 안 고른 브라우저는 투표하지 못한다
        self.assertTrue(self.get("/api/msg", admin=True, body={"kind": "poll", "text": "q", "opts": ["1", "2"]})[1]["ok"])
        pid = self.get("/api/msgs")[1]["msgs"][-1]["id"]
        self.assertFalse(self.get("/api/vote", body={"c": "r1", "id": pid, "pick": [0]})[1]["ok"])
        self.assertTrue(self.get("/api/vote", body={"c": "r2", "id": pid, "pick": [0]})[1]["ok"])
        m = self.get("/api/msgs", admin=True)[1]["msgs"][-1]
        self.assertEqual((m["who"], m["rest"]), ([["가나다"], []], ["라마바"]))
        self.get("/api/roster", admin=True, body={"names": ["라마바"]})                      # 명단에서 빠지면 다시 골라야 한다
        self.assertIsNotNone(self.until(b, "need"))

    def test_58b_edit_roster_one_by_one(self):
        edit = lambda **k: self.get("/api/roster", admin=True, body=k)[1]
        self.addCleanup(self.get, "/api/roster", True, {"names": []})
        self.assertEqual(self.get("/api/roster", body={"add": "가"})[0], 403)                # 학생은 못 고친다
        self.assertEqual(edit(add="하나, 둘\n하나")["names"], ["하나", "둘"])
        self.assertEqual(edit(add="둘,셋")["names"], ["하나", "둘", "셋"])                    # 있는 이름은 건너뛴다
        for bad in ({"add": " , "}, {"add": "둘"}, {"add": 3}, {"del": "없음"}, {"rename": ["없음", "가"]}, {"rename": ["하나", "둘"]},
                    {"rename": ["하나", " "]}, {"rename": "하나"}, {"add": ",".join(map(str, range(198)))}, {}):
            r = edit(**bad)
            self.assertFalse(r["ok"], bad)
            self.assertTrue(r["msg"])
            self.assertEqual(r["names"], ["하나", "둘", "셋"])
        # 이름을 고쳐도 접속 중인 학생은 끊기지 않고, 낸 답도 그 사람 것으로 남는다
        self.assertTrue(self.get("/api/join", body={"c": "e1", "name": "하나"})[1]["ok"])
        s = self.events("e1")
        self.assertEqual(self.until(s, "you")["you"], "하나")
        self.assertTrue(self.get("/api/msg", admin=True, body={"kind": "short", "text": "q"})[1]["ok"])
        pid = self.get("/api/msgs")[1]["msgs"][-1]["id"]
        self.assertTrue(self.get("/api/vote", body={"c": "e1", "id": pid, "text": "답"})[1]["ok"])
        r = edit(rename=["하나", "하나 A"])
        self.assertEqual((r["ok"], r["names"], r["on"]), (True, ["하나 A", "둘", "셋"], ["하나 A"]))
        while self.until(s, "you")["you"] != "하나 A":
            pass
        self.assertIn("하나 A", [v["name"] for v in self.get("/api/viewers", admin=True)[1]["viewers"]])
        m = self.get("/api/msgs", admin=True)[1]["msgs"][-1]
        self.assertEqual((m["answers"], m["rest"]), ([{"name": "하나 A", "text": "답"}], ["둘", "셋"]))
        self.assertEqual(self.get("/api/msgs?c=e1")[1]["msgs"][-1]["mine"], "답")
        self.assertEqual(json.loads((self.data / "roster.json").read_text(encoding="utf-8"))["names"], ["하나 A", "둘", "셋"])
        self.assertEqual(edit(**{"del": "하나 A"})["names"], ["둘", "셋"])                    # 지우면 다시 골라야 한다
        self.assertIsNotNone(self.until(s, "need"))

    def test_59_polls(self):
        send = lambda **k: self.get("/api/msg", admin=True, body=dict({"kind": "poll", "text": "질문", "opts": ["가", "나", "다"]}, **k))[1]
        last = lambda c="", admin=False: self.get("/api/msgs?c=" + c, admin=admin)[1]["msgs"][-1]
        vote = lambda c, pick, pid: self.get("/api/vote", body={"c": c, "id": pid, "pick": pick})[1]["ok"]
        for bad in ({"opts": ["가"]}, {"opts": ["가", " 가 "]}, {"opts": "가나"}, {"opts": ["a", 1]}, {"secs": 1}, {"secs": "9"},
                    {"text": " "}, {"opts": [str(i) for i in range(21)]}):
            self.assertFalse(send(**bad)["ok"], bad)
        self.assertTrue(send()["ok"])
        pid = last()["id"]
        for bad in ([], [0, 1], [3], [-1], [True], "0", None):                               # 하나만 고르는 투표
            self.assertFalse(vote("p1", bad, pid), bad)
        self.assertTrue(vote("p1", [0], pid) and vote("p1", [1], pid) and vote("p2", [1], pid))   # 바꿔도 한 표
        m = last("p1")
        self.assertEqual((m["mine"], m["open"], m["left"]), ([1], True, None))
        self.assertFalse({"counts", "who", "voters"} & m.keys())                             # 끝나기 전에는 학생에게 결과를 주지 않는다
        self.assertEqual((last(admin=True)["counts"], last(admin=True)["voters"]), ([0, 2, 0], 2))
        self.assertEqual(self.get("/api/msg", body={"end": pid})[0], 403)
        self.get("/api/msg", admin=True, body={"end": pid})
        m = last("p3")
        self.assertEqual((m["open"], m["counts"], m["mine"]), (False, [0, 2, 0], None))
        self.assertNotIn("who", m)                                                           # 누가 골랐는지는 강사만 본다
        self.assertFalse(vote("p3", [0], pid))
        self.assertTrue(send(multi=True, secs=5)["ok"])                                      # 중복 선택과 제한 시간
        pid = last()["id"]
        self.assertTrue(vote("p1", [2, 0, 2], pid))
        self.assertTrue(0 < last()["left"] <= 5000)
        self.wait(lambda: not last()["open"], "제한 시간이 지나도 끝나지 않습니다", 8)
        self.assertEqual(last("p1")["counts"], [1, 0, 1])
        self.assertFalse(vote("p2", [0], pid))
        self.get("/api/msg", admin=True, body={"del": pid})
        self.assertFalse(vote("p2", [0], pid))

    def test_59b_questions(self):
        send = lambda **k: self.get("/api/msg", admin=True, body=dict({"text": "## 문제\n`x`는?"}, **k))[1]
        last = lambda c="", admin=False: self.get("/api/msgs?c=" + c, admin=admin)[1]["msgs"][-1]
        answer = lambda c, pid, **k: self.get("/api/vote", body=dict(k, c=c, id=pid))[1]["ok"]
        secret = {"counts", "who", "rest", "answers"}
        self.assertEqual(self.get("/api/msg", body={"kind": "short", "text": "q"})[0], 403)    # 학생은 문제를 못 낸다
        self.assertFalse(send(kind="quiz", opts=["가"])["ok"])
        # 객관식: 끝나기 전에도 뒤에도 학생에게는 제출한 인원수와 자기 답만 준다
        self.assertTrue(send(kind="quiz", opts=["가", "나"])["ok"])
        pid = last()["id"]
        self.assertFalse(answer("q1", pid, pick=[0, 1]) or answer("q1", pid, text="가"))
        self.assertTrue(answer("q1", pid, pick=[0]) and answer("q1", pid, pick=[1]) and answer("q2", pid, pick=[1]))
        for end in (False, True):
            if end:
                self.get("/api/msg", admin=True, body={"end": pid})
            m = last("q1")
            self.assertEqual((m["text"], m["open"], m["voters"], m["mine"]), ("## 문제\n`x`는?", not end, 2, [1]))
            self.assertFalse(secret & m.keys())
            self.assertEqual((last(admin=True)["counts"], len(last(admin=True)["who"][1])), ([0, 2], 2))
        self.assertFalse(answer("q1", pid, pick=[0]))
        # 주관식: 고친 답이 앞의 답을 바꾸고, 모인 답은 강사만 본다. 인원수는 실시간으로 모두에게 간다
        self.assertTrue(send(kind="short")["ok"])
        pid = last()["id"]
        for bad in ({"text": " \n"}, {"text": 3}, {"pick": [0]}, {"text": "a" * 2001}):
            self.assertFalse(answer("q1", pid, **bad), bad)
        s = self.events("q2")
        self.assertTrue(answer("q1", pid, text="처음 답"))
        self.assertTrue(answer("q1", pid, text="\r\n    고친 답\r\n둘째 줄\n"))
        while (self.until(s, "subs")["subs"].get(str(pid))) != 1:
            pass
        self.assertTrue(answer("q2", pid, text="가" * 2000))
        for end in (False, True):
            if end:
                self.get("/api/msg", admin=True, body={"end": pid})
            m = last("q1")
            self.assertEqual((m["open"], m["voters"], m["mine"]), (not end, 2, "    고친 답\n둘째 줄"))
            self.assertFalse(secret & m.keys())
            self.assertIsNone(last("q3")["mine"])
            self.assertEqual([a["text"] for a in last(admin=True)["answers"]], ["    고친 답\n둘째 줄", "가" * 2000])
        self.assertFalse(answer("q1", pid, text="늦은 답"))

    def test_56_env_files_only_when_the_teacher_turns_it_on(self):
        names = lambda: [f[0] for f in self.get("/api/state")[1]["files"]]
        self.assertEqual(self.get("/api/env", body={"on": True})[0], 403)                 # 학생은 켤 수 없다
        self.assertFalse(self.get("/api/state")[1]["env"])
        (self.root / "id.pem").write_text("KEY", encoding="utf-8")
        self.assertEqual(self.get("/api/env", admin=True, body={"on": True})[1], {"env": True})
        self.wait(lambda: ".env" in names(), ".env가 목록에 나오지 않음")
        self.assertEqual(self.doc(".env")["text"], "SECRET=1")
        self.assertEqual(self.get("/api/raw?path=.env")[1], b"SECRET=1")
        self.assertNotIn("id.pem", names())                                                 # 키 파일은 켜도 빠진다
        self.assertEqual(self.get("/api/raw?path=id.pem")[0], 404)
        self.get("/api/point", admin=True, body={"path": ".env", "n": 1})
        self.get("/api/pause", admin=True, body={"on": True})                             # 멈춘 중에 꺼도 바로 빠져야 한다
        self.assertEqual(self.get("/api/env", admin=True, body={"on": False})[1], {"env": False})
        st = self.get("/api/state")[1]
        self.assertNotIn(".env", [f[0] for f in st["files"]])
        self.assertIsNone(st["point"])
        self.assertEqual(self.get("/api/doc?path=.env")[0], 404)
        self.assertEqual(self.get("/api/history?path=.env")[1]["versions"], [])
        self.get("/api/pause", admin=True, body={"on": False})
        self.assertEqual(self.get("/api/raw?path=.env")[0], 404)
        time.sleep(1)
        self.assertNotIn(".env", names())
        for f in self.data.rglob("journal.jsonl"):                                          # 내용을 디스크에 남기지 않는다
            self.assertNotIn("SECRET=1", f.read_text(encoding="utf-8"))

    def test_56_folder_zip(self):
        import io
        import zipfile
        d = self.root / "src" / "하위 폴더"
        d.mkdir()
        (d / "x.py").write_text("x = 1\n", encoding="utf-8")
        (d / "secrets.json").write_text("{}", encoding="utf-8")
        (self.root / "src2").mkdir()
        (self.root / "src2" / "no.py").write_text("n = 1\n", encoding="utf-8")
        names = lambda q: sorted(zipfile.ZipFile(io.BytesIO(self.get("/api/dirzip?dir=" + urllib.request.quote(q))[1])).namelist())
        self.wait(lambda: {"src/하위 폴더/x.py", "src2/no.py"} <= {f[0] for f in self.get("/api/state")[1]["files"]}, "새 폴더가 안 보입니다")
        self.assertEqual(names("src"), ["src/app.py", "src/하위 폴더/x.py"])     # 이름이 비슷한 src2와 빠지는 파일은 없다
        self.assertEqual(names("src/하위 폴더"), ["하위 폴더/x.py"])
        for bad in ("", "/", "..", "src/..", "nope", "src/app.py"):
            self.assertEqual(self.get("/api/dirzip?dir=" + bad)[0], 404, bad)
        self.get("/api/pause", admin=True, body={"on": True})
        self.assertEqual(self.get("/api/dirzip?dir=src")[0], 423)
        self.get("/api/pause", admin=True, body={"on": False})

    def test_6_notebook_cell_lines(self):
        self.wait(lambda: self.doc("nb.ipynb")["cells"], "노트북을 읽지 못했습니다")
        self.write(notebook([("markdown", "# 제목"), ("code", "x = 1\ny = 2")]), "nb.ipynb")
        self.wait(lambda: "y = 2" in self.doc("nb.ipynb")["cells"][1]["s"], "노트북 저장이 반영되지 않았습니다")
        cell = self.doc("nb.ipynb")["cells"][1]
        self.assertEqual((cell["c"], cell["cl"]), (1, [[2, 2]]))

    def test_7_history_survives_restart(self):
        before = len(self.get("/api/history?path=src/app.py")[1]["versions"])
        self.assertGreaterEqual(before, 2)
        self.stop()
        self.start()
        self.wait(lambda: self.doc()["text"], "다시 띄운 서버가 문서를 주지 않습니다")
        after = self.get("/api/history?path=src/app.py")[1]["versions"]
        self.assertEqual(len(after), before)
        self.assertTrue(self.get("/api/status")[1]["saved"])


class PrivateTest(unittest.TestCase):
    """내 자료 보기(--private). 이 PC에서만 열리고 학생 공유와 섞이지 않아야 한다."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name).resolve() / "notes"
        cls.data = Path(cls.tmp.name).resolve() / "data"
        (cls.root / "unit").mkdir(parents=True)
        (cls.root / "unit" / "plan.md").write_text("# 교안\n", encoding="utf-8")
        cls.port = free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.proc = subprocess.Popen(
            [sys.executable, str(HERE / "live_code.py"), "--private", str(cls.root), "--port", str(cls.port),
             "--data-dir", str(cls.data)], env=dict(os.environ, PYTHONIOENCODING="utf-8"),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        ServerTest.wait(lambda: cls.req("/api/status")[0] == 200, "서버가 뜨지 않았습니다")

    @classmethod
    def tearDownClass(cls):
        if cls.proc.poll() is None:
            cls.proc.terminate()
        cls.proc.wait(10)
        cls.tmp.cleanup()

    @classmethod
    def req(cls, path, headers=None, data=None):
        try:
            with urllib.request.urlopen(urllib.request.Request(cls.base + path, data=data, headers=headers or {}),
                                        timeout=5) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, b""
        except OSError:
            return 0, b""

    def test_1_local_only(self):
        code, raw = self.req("/api/state")
        self.assertEqual(code, 200)
        st = json.loads(raw)
        self.assertTrue(st["private"])
        self.assertEqual(st["join"], "")                    # 학생에게 알려 줄 주소가 없다
        self.assertIn(b'<body class="private">', self.req("/")[1])
        self.assertEqual(self.req("/api/msgs")[0], 404)       # 팝업 메시지는 학생 공유에서만 쓴다
        self.assertEqual(json.loads(self.req("/api/releases")[1])["version"], lc.VERSION)
        # 터널이나 다른 이름으로 들어온 요청은 받지 않는다
        self.assertEqual(self.req("/api/state", {"Host": f"example.com:{self.port}"})[0], 403)
        self.assertEqual(self.req("/api/state", {"Cf-Connecting-Ip": "1.2.3.4"})[0], 403)
        self.assertEqual(self.req("/api/state", {"X-Forwarded-For": "1.2.3.4"})[0], 403)
        self.assertEqual(self.req("/", {"Host": f"example.com:{self.port}"})[0], 403)

    def test_2_bound_to_loopback(self):
        import socket
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
        except OSError:
            self.skipTest("네트워크가 없어 확인할 수 없습니다")
        finally:
            s.close()
        if ip.startswith("127."):
            self.skipTest("네트워크가 없어 확인할 수 없습니다")
        with self.assertRaises(OSError):                    # 같은 네트워크의 주소로는 연결 자체가 안 된다
            socket.create_connection((ip, self.port), timeout=2).close()

    def test_3_no_history_on_disk(self):
        self.assertEqual(self.req("/api/doc?path=unit/plan.md")[0], 200)
        self.assertFalse((self.data / "history").exists())

    def test_35_images(self):
        # md에 넣은 그림은 내 자료 보기에서만 준다
        png = b"\x89PNG\r\n\x1a\n" + b"0" * 20
        (self.root / "unit" / "img").mkdir()
        (self.root / "unit" / "img" / "a.png").write_bytes(png)
        (self.root / ".git").mkdir()
        (self.root / ".git" / "x.png").write_bytes(png)
        (self.root.parent / "out.png").write_bytes(png)
        code, raw = self.req("/api/img?path=unit/img/a.png")
        self.assertEqual((code, raw), (200, png))
        self.assertEqual(self.req("/api/img?path=nowhere/a.png&name=a.png")[1], png)     # 파일 이름만으로도 찾는다
        self.assertEqual(self.req("/api/img?path=../out.png")[0], 404)                  # 폴더 밖
        self.assertEqual(self.req("/api/img?path=x&name=../out.png")[0], 404)
        self.assertEqual(self.req("/api/img?path=.git/x.png")[0], 404)                  # 제외 폴더
        self.assertEqual(self.req("/api/img?path=unit/plan.md")[0], 404)                # 그림이 아닌 파일
        self.assertEqual(self.req("/api/raw?path=unit/img/a.png")[0], 404)              # 다른 길로는 여전히 안 준다

    def test_4_share_refused(self):
        # 내 자료로 쓰는 폴더, 그 안쪽, 그 바깥쪽 모두 학생 공유로는 열리지 않는다
        for folder in (self.root, self.root / "unit", self.root.parent):
            r = subprocess.run(
                [sys.executable, str(HERE / "live_code.py"), str(folder), "--port", str(free_port()),
                 "--data-dir", str(self.data)], env=dict(os.environ, PYTHONIOENCODING="utf-8"),
                capture_output=True, timeout=20)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("내 자료 보기", r.stderr.decode("utf-8"))

    def folder(self, body):
        code, raw = self.req("/api/folder", {"X-Live-Code": "1"}, json.dumps(body).encode())
        self.assertEqual(code, 200)
        return json.loads(raw)

    def test_4b_switch_folder(self):
        other = self.root.parent / "notes2"
        other.mkdir()
        (other / "b.md").write_text("# 둘째\n", encoding="utf-8")
        self.assertEqual(self.req("/api/folder", data=b'{"path":"x"}')[0], 403)     # 머리말 없이는 못 바꾼다
        d = self.folder({"path": str(other)})                # 연 적 없는 폴더는 화면에서 바로 열 수 없다
        self.assertEqual(d["current"], str(self.root))
        self.assertTrue(d["msg"])
        conf = self.data / "private.json"
        conf.write_text(json.dumps({"folder": str(self.root), "recent": [str(self.root), str(other)]}), encoding="utf-8")
        d = self.folder({"path": str(other)})
        self.assertEqual(d["current"], str(other))
        self.assertEqual([r["path"] for r in d["recent"]], [str(other), str(self.root)])
        files = [f[0] for f in json.loads(self.req("/api/state")[1])["files"]]
        self.assertEqual(files, ["b.md"])
        self.assertEqual(self.req("/api/doc?path=unit/plan.md")[0], 404)            # 앞 폴더의 파일은 더 이상 주지 않는다
        self.assertEqual(self.req("/api/doc?path=b.md")[0], 200)
        # 열었던 폴더는 모두 학생 공유가 막힌다
        r = subprocess.run([sys.executable, str(HERE / "live_code.py"), str(self.root), "--port", str(free_port()),
                            "--data-dir", str(self.data)], env=dict(os.environ, PYTHONIOENCODING="utf-8"),
                           capture_output=True, timeout=20)
        self.assertNotEqual(r.returncode, 0)
        d = self.folder({"forget": str(other)})              # 보고 있는 폴더는 목록에서 못 지운다
        self.assertIn(str(other), [r["path"] for r in d["recent"]])
        d = self.folder({"forget": str(self.root)})
        self.assertEqual([r["path"] for r in d["recent"]], [str(other)])

    def test_5_quit(self):
        self.assertEqual(self.req("/api/quit", data=b"{}")[0], 403)     # 머리말 없이는 끝낼 수 없다
        self.assertIsNone(self.proc.poll())
        self.assertEqual(self.req("/api/quit", {"X-Live-Code": "1"}, b"{}")[0], 200)
        self.assertEqual(self.proc.wait(10), 0)


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
                           *args], cwd=str(cwd), capture_output=True, check=True)


@unittest.skipUnless(__import__("shutil").which("git"), "git이 없어 확인할 수 없습니다")
class GitPullTest(unittest.TestCase):
    """내 자료 보기의 "자료 받기". 보고 있는 폴더에서 git pull을 하고 화면에 반영한다."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        top = Path(cls.tmp.name).resolve()
        cls.remote, cls.author, cls.root = top / "remote.git", top / "author", top / "notes"
        git(top, "init", "-q", "--bare", "-b", "main", str(cls.remote))
        git(top, "clone", "-q", str(cls.remote), str(cls.author))
        (cls.author / "plan.md").write_text("# 1주차\n", encoding="utf-8")
        cls.push("처음")
        git(top, "clone", "-q", str(cls.remote), str(cls.root))
        cls.port = free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.proc = subprocess.Popen(
            [sys.executable, str(HERE / "live_code.py"), "--private", str(cls.root), "--port", str(cls.port),
             "--data-dir", str(top / "data")], env=dict(os.environ, PYTHONIOENCODING="utf-8"),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        ServerTest.wait(lambda: cls.req("/api/status")[0] == 200, "서버가 뜨지 않았습니다")

    @classmethod
    def tearDownClass(cls):
        if cls.proc.poll() is None:
            cls.proc.terminate()
        cls.proc.wait(10)
        cls.tmp.cleanup()

    @classmethod
    def push(cls, msg):
        git(cls.author, "add", "-A")
        git(cls.author, "commit", "-q", "-m", msg)
        git(cls.author, "push", "-q", "origin", "HEAD:main")

    req = classmethod(PrivateTest.req.__func__)

    def pull(self):
        code, raw = self.req("/api/git/pull", {"X-Live-Code": "1"}, b"{}")
        self.assertEqual(code, 200)
        return json.loads(raw)

    def test_1_button_only_for_repos(self):
        info = json.loads(self.req("/api/git")[1])
        self.assertEqual((info["repo"], info["branch"]), (True, "main"))
        self.assertEqual(self.req("/api/git/pull", data=b"{}")[0], 403)        # 머리말 없이는 받을 수 없다
        self.assertEqual(self.pull(), {"ok": True, "msg": "이미 최신입니다.", "files": []})

    def test_2_pull_brings_new_material(self):
        (self.author / "plan.md").write_text("# 1주차\n\n새로 쓴 내용\n", encoding="utf-8")
        (self.author / "2주차.md").write_text("# 2주차\n", encoding="utf-8")
        self.push("2주차 추가")
        r = self.pull()
        self.assertTrue(r["ok"], r)
        self.assertEqual(sorted(r["files"]), ["2주차.md", "plan.md"])
        ServerTest.wait(lambda: "새로 쓴 내용" in json.loads(self.req("/api/doc?path=plan.md")[1])["text"],
                        "받은 내용이 화면에 반영되지 않았습니다")
        ServerTest.wait(lambda: "2주차.md" in [f[0] for f in json.loads(self.req("/api/state")[1])["files"]],
                        "새 파일이 목록에 나타나지 않았습니다")

    def test_3_local_edits_are_not_overwritten(self):
        (self.root / "plan.md").write_text("이 PC에서 고친 내용\n", encoding="utf-8")
        (self.author / "plan.md").write_text("# 1주차\n\n저쪽에서 또 고침\n", encoding="utf-8")
        self.push("또 고침")
        r = self.pull()
        self.assertFalse(r["ok"])
        self.assertIn("겹칩니다", r["msg"])
        self.assertEqual((self.root / "plan.md").read_text(encoding="utf-8"), "이 PC에서 고친 내용\n")


class BarPlacementTest(unittest.TestCase):
    """강사 막대와 팝업 메시지 창의 자리. 모니터가 둘 이상일 때 주 모니터로 튀지 않아야 한다."""

    @classmethod
    def setUpClass(cls):
        loader = importlib.machinery.SourceFileLoader("host_bar", str(HERE / "playlab_extension" / "host_bar.pyw"))
        spec = importlib.util.spec_from_loader("host_bar", loader)
        cls.bar = importlib.util.module_from_spec(spec)
        loader.exec_module(cls.bar)

    SECOND = (1920, 4, 3840, 1036)           # 주 모니터 오른쪽에 붙은 둘째 모니터
    LEFT = (-1920, 0, 0, 1040)               # 주 모니터 왼쪽에 붙은 모니터(좌표가 음수)

    def test_bar_goes_to_the_given_monitor(self):
        self.assertEqual(self.bar.bar_spot((0, 0, 1920, 1032), 416), (752, 48))
        self.assertEqual(self.bar.bar_spot(self.SECOND, 416), (2672, 52))
        self.assertEqual(self.bar.bar_spot(self.LEFT, 416), (-1168, 48))

    def test_popup_opens_under_the_bar_on_the_same_monitor(self):
        x, y = self.bar.popup_spot((2672, 52, 416, 33), (352, 164), self.SECOND)
        self.assertEqual((x, y), (2672, 91))
        x, y = self.bar.popup_spot((-1168, 48, 416, 33), (352, 164), self.LEFT)
        self.assertEqual((x, y), (-1168, 87))

    def test_popup_stays_inside_the_monitor(self):
        left, up, right, down = self.SECOND
        x, y = self.bar.popup_spot((3700, 52, 416, 33), (352, 164), self.SECOND)       # 막대가 오른쪽 끝에 걸쳐 있다
        self.assertEqual(x, right - 352)
        x, y = self.bar.popup_spot((2000, 980, 416, 33), (352, 164), self.SECOND)      # 아래에 자리가 없으면 막대 위로
        self.assertLess(y + 164, 980)
        self.assertGreaterEqual(y, up)

    def test_bar_comes_back_on_top(self):
        up = self.bar.must_raise
        self.assertTrue(up(False, 10, 10, False, ""))                    # 항상 위가 풀렸다
        self.assertFalse(up(True, 10, 10, False, ""))                    # 맨 위에 잘 있다
        self.assertTrue(up(True, 20, 10, False, "Chrome_WidgetWin_1"))   # 다른 프로그램의 창이 덮었다
        self.assertFalse(up(True, 20, 10, True, "TkTopLevel"))           # 내 팝업 메시지 창
        self.assertFalse(up(True, 20, 10, False, "#32768"))              # 펼쳐진 메뉴
        self.assertFalse(up(True, None, 10, False, ""))                  # 알 수 없으면 건드리지 않는다

    def test_poll_body(self):
        make = self.bar.poll_body
        self.assertEqual(make("질문", " 가 \n\n나\n가", "1", "30", True),
                         ({"kind": "poll", "text": "질문", "opts": ["가", "나"], "multi": True, "secs": 90}, None))
        self.assertEqual(make("q", "a\nb", "", " ", False)[0]["secs"], 0)
        self.assertEqual(make("# 문제", "a\nb", "", "", False, "quiz")[0]["kind"], "quiz")
        self.assertIsNone(make("# 문제", "a", "", "", False, "quiz")[0])
        self.assertEqual(make("# 문제", "남은 글", "", "", True, "short"),
                         ({"kind": "short", "text": "# 문제", "opts": [], "multi": False, "secs": 0}, None))
        for bad in ((" ", "a\nb", "", ""), ("q", "a\na", "", ""), ("q", "a\nb", "x", ""), ("q", "a\nb", "", "3"), ("q", "a\nb", "-1", "")):
            body, why = make(*bad, False)
            self.assertIsNone(body, bad)
            self.assertTrue(why)
        self.assertEqual((self.bar.left_text(59_100), self.bar.left_text(20), self.bar.left_text(-5)), ("1분 0초", "1초", "0초"))

    def test_popup_follows_the_bar_when_monitor_is_unknown(self):
        self.assertEqual(self.bar.popup_spot((5000, 300, 416, 33), (352, 164), None), (5000, 339))   # mac 등


class NoGitFolderTest(unittest.TestCase):
    def test_plain_folder_is_not_a_repo(self):
        with tempfile.TemporaryDirectory() as d:
            old, lc.ROOT = getattr(lc, "ROOT", None), Path(d)
            try:
                self.assertFalse(lc.git_info()["repo"])
                self.assertFalse(lc.git_pull()["ok"])
            finally:
                lc.ROOT = old


class WithParentTest(unittest.TestCase):
    """띄운 쪽(PlayLab 확장)이 끝나면 서버도 끝난다. 안 그러면 8000번을 계속 쥐고 있다."""

    def run_server(self, tmp, **more):
        port = free_port()
        env = dict(os.environ, PYTHONIOENCODING="utf-8", **more)
        proc = subprocess.Popen(
            [sys.executable, str(HERE / "live_code.py"), tmp, "--port", str(port), "--no-save"],
            env=env, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=1).read()
                return proc
            except OSError:
                time.sleep(0.1)
        proc.kill()
        self.fail("서버가 뜨지 않았습니다")

    def test_server_ends_when_the_pipe_closes(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = self.run_server(tmp, LIVE_CODE_WITH_PARENT="1")
            try:
                time.sleep(0.5)
                self.assertIsNone(proc.poll(), "관이 열려 있는데 끝났다")
                proc.stdin.close()
                proc.wait(10)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(10)

    def test_server_stays_without_the_switch(self):
        """실행 창이나 콘솔에서 띄운 서버는 표준 입력이 닫혀도 그대로 돈다."""
        with tempfile.TemporaryDirectory() as tmp:
            proc = self.run_server(tmp)
            try:
                proc.stdin.close()
                time.sleep(4)
                self.assertIsNone(proc.poll(), "스위치가 없는데 끝났다")
            finally:
                proc.kill()
                proc.wait(10)


if __name__ == "__main__":
    unittest.main()
