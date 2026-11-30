# Live Code

강사가 폴더에 저장한 코드를 학생 브라우저에 실시간으로 보여주는 읽기 전용 뷰어. 실제 수업에서 쓰고 있다.

이 문서는 Windows에서 개발하던 내용을 mac으로 넘기면서 쓴 인계 문서다(2026-11-30 기준). mac에서 이어서 개발할 때 먼저 읽는다.

## 파일

| 파일 | 역할 |
|---|---|
| `live_code.py` | 서버. 폴더 감시, HTTP, 학생 화면(HTML/CSS/JS가 `PAGE` 문자열에 통째로 들어 있음) |
| `live_code_app.pyw` | 실행 창(tkinter). 폴더 선택, 시작/중지, 접속 주소·QR, 일시정지, 접속 학생 목록 |
| `start_live_code.bat` | Windows용 실행 파일. `uvw`로 실행 창을 콘솔 없이 띄운다 |
| `test_live_code.py` | 자동 테스트(unittest). 서버를 실제로 띄우는 테스트 포함 |

## 실행과 테스트

```sh
uv run --no-project live_code_app.pyw            # 실행 창
uv run --no-project live_code.py <폴더> --port 8000   # 콘솔에서 서버만
uv run --no-project python -m unittest test_live_code # 테스트 (26개, 10초쯤)
```

서버를 콘솔에서 띄우면 강사용 주소(`http://localhost:8000/#admin=...`)가 출력된다. 이 주소로 열어야 일시정지와 "여기 보세요"가 보인다.

## 지켜 온 원칙

- **표준 라이브러리만 쓴다.** `uv run` 한 줄로 어디서든 돌아가야 한다. QR 코드, 아이콘 파일, 트레이 아이콘도 직접 구현했다. 의존성을 추가하지 말 것.
- **서버는 파일 하나.** 학생 화면도 `live_code.py` 안의 `PAGE`에 둔다.
- **주석과 화면 문구는 한국어.**
- **`PAGE`를 고치면 JS 문법을 확인한다.** `<script>` 안을 파일로 빼서 `node --check`로 본다. 린터가 없어서 오타가 그대로 나간다.
- **고친 뒤에는 테스트를 돌리고, 화면은 브라우저에서 직접 본다.**

## 구조 요약

- **감시**: `watcher()`가 0.3초마다 `scan()`으로 폴더를 훑는다. 저장 중인 파일과 반쪽짜리 노트북은 다 써질 때까지 알리지 않는다.
- **저장 이력**: `hist[경로] = [Version...]`. 자동 저장이 잦으면 30초 간격으로 솎는다(`add_version`, `place`). 디스크에는 `journal.jsonl`로 덧붙여 적고 시작할 때 다시 읽는다(`load_history`). 30일 보관.
- **바뀐 줄**: 최신본은 1분쯤 전 저장본과 비교한다(`pick_base`, `diff_lines`). 노트북은 셀 단위 + 셀 안 줄 단위(`mark_cells`).
- **노트북**: `parse_nb()`가 화면에 필요한 것만 남기고, 이미지는 `put_blob()`으로 떼어 `/api/blob`으로 따로 준다. 학생 화면은 내용이 같은 셀을 다시 그리지 않는다(`renderNb`).
- **실시간 알림**: `/events`(SSE). 파일 변경은 `state["version"]`, 접속자·일시정지·가리키기는 `state["vseq"]`로 알린다.
- **강사 권한**: `ADMIN` 토큰. 실행 창이 환경변수 `LIVE_CODE_ADMIN`으로 넘기고, 요청은 `X-Admin` 헤더로 확인한다. 터널을 쓰면 모든 요청이 localhost에서 오므로 IP로는 구분할 수 없다.
- **라이브러리**: highlight.js, marked, DOMPurify, turndown, KaTeX, qrcode-generator를 `/lib/...`로 준다. 서버가 CDN에서 한 번 받아 디스크에 두고(`lib_bytes`), 허용 목록(`LIBS`)에 있는 경로만 준다.
- **실행 창**: 서버를 별도 프로세스로 띄우고 1초마다 `/api/status`를 묻는다.

## 저장 위치

| 내용 | Windows | 그 밖 |
|---|---|---|
| 라이브러리, 저장 이력 | `%LOCALAPPDATA%\live_code` | `$XDG_CACHE_HOME/live_code` 또는 `~/.cache/live_code` |
| 실행 창 설정(최근 폴더, 포트), 아이콘 | `%APPDATA%\live_code` | `~/.config/live_code` |

## mac에서 할 일

원래 mac에서 만든 도구라 서버(`live_code.py`)는 그대로 돌 것으로 보지만, **Windows에서 다시 쓴 뒤로 mac에서는 한 번도 실행하지 않았다.** 아래는 코드를 읽고 추린 것이지 확인한 것이 아니다. 먼저 테스트부터 돌려 볼 것.

1. **실행 방법이 없다.** `.bat`은 Windows 전용이다. 더블클릭용 `start_live_code.command`(실행 권한 필요)나 `.app` 묶음을 만든다.
2. **트레이 아이콘이 없다.** `Tray` 클래스는 Windows API(ctypes)로 짰고 `sys.platform == "win32"`일 때만 만든다. mac에서는 창을 닫으면 공유 중이어도 그냥 종료된다. 메뉴 막대 아이콘은 표준 라이브러리만으로는 어렵다. 대안: 닫기 대신 Dock으로 최소화(`root.iconify()`), 또는 닫을 때 "공유를 멈출까요?" 확인.
3. **바탕화면 바로가기가 없다.** `make_shortcut()`은 PowerShell로 `.lnk`를 만든다. 버튼도 Windows에서만 보인다.
4. **창 아이콘.** `root.iconbitmap(.ico)`는 mac에서 실패한다. 지금은 예외를 삼키고 넘어가는데, 같은 `try` 안에 있어서 문제는 없는지 확인할 것. mac용은 `iconphoto`와 PNG가 필요하다(PNG도 직접 만들어야 한다).
5. **글꼴.** 주소 표시에 `Consolas`를 지정했다. mac에는 없으니 `Menlo` 같은 것으로 바꾼다. 기본 글꼴 크기(10)도 mac에서는 작게 보일 수 있다.
6. **안내 문구.** cloudflared가 없을 때 `winget install Cloudflare.cloudflared`라고 나온다. mac에서는 `brew install cloudflared`.
7. **"크게 보기".** `top.state("zoomed")`는 mac에서 실패해 1000x700 창으로 뜬다. 전체 화면으로 바꾼다.
8. **저장 위치.** 위 표대로 `~/.cache`, `~/.config`에 저장된다. 동작에는 문제없지만 mac 관례(`~/Library/...`)로 옮길지 정한다.
9. **방화벽.** 처음 실행할 때 mac 방화벽이 Python의 수신 연결 허용을 물을 수 있다. 허용하지 않으면 학생이 접속하지 못한다.

두 OS에서 계속 같이 쓸 것이므로, mac용으로 고칠 때 Windows 쪽 동작을 깨지 않게 `sys.platform`으로 나눈다.

## 직접 눌러 보지 못한 것

Windows에서도 아래는 코드와 API 호출로만 확인했다.

- 실행 창의 "잠깐 멈춤" 버튼(서버의 일시정지 API는 테스트로 확인)
- 트레이 아이콘 오른쪽 클릭 메뉴와 풍선 알림(창 숨기기와 클릭으로 다시 열기는 확인)
- 바탕화면 바로가기로 실행하는 것(바로가기 파일이 만들어지는 것까지 확인)
- "외부 주소 만들기"(그 PC에 cloudflared가 없었다)
- 실제 학생 기기에서 이름 입력 창이 어떻게 보이는지
- 수십 명이 동시에 접속한 상태

## 주의

- **수업 중일 수 있다.** 강사 PC에서 8000번 포트로 실제 공유가 돌고 있을 수 있다. 시험은 다른 포트와 연습용 폴더로 하고, 정리할 때는 자기가 띄운 프로세스만 PID로 골라서 끝낸다. 창 제목 "Live Code"로 찾아서 닫지 말 것.
- **시험하면 흔적이 남는다.** 실행 창은 최근 폴더를 설정 파일에, 서버는 저장 이력을 디스크에 쓴다. 끝나면 시험용 항목만 지운다. 테스트는 `--data-dir`로 임시 폴더를 쓰므로 흔적이 없다.
- **돌고 있는 서버는 옛 코드다.** 파일을 고쳐도 실행 창을 다시 띄우기 전까지는 반영되지 않는다.
- **공유에서 빠지는 파일.** `.env*`, `credentials.json`, `secrets.json`, `.pem`, `.key`, 이미지·PDF·zip, `.git`·`node_modules` 등은 목록에도 내려받기에도 나오지 않는다(`EXCLUDE_*`, `safe_path`). 이 규칙을 느슨하게 만들지 말 것.

## 다음에 하면 좋을 것

사용자와 이야기했지만 아직 하지 않은 것:

- 접속 코드(주소만 알면 누구나 볼 수 있다. 외부 주소를 켜면 인터넷 전체에 열린다)
- 공유 제외 설정 파일(`.livecodeignore` 같은 것)
- 헤더의 "복사" 버튼은 노트북에서 코드 셀만 모은다. 마크다운까지 넣을지는 정하지 않았다
