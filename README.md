# Live Code

강사가 폴더에 저장한 코드를 학생 화면에 실시간으로 보여주는 읽기 전용 뷰어입니다. 강사가 저장하면 학생 화면이 바로 바뀌고, 바뀐 줄이 표시됩니다.

쓰는 방법은 두 가지입니다.

| | 웹 버전 | PlayLab 확장 |
|---|---|---|
| 강사 | 실행 창에서 폴더를 골라 공유 시작 | PlayLab 옆 막대에서 폴더를 골라 공유 시작 |
| 학생 | 브라우저로 주소(QR)에 접속 | PlayLab 안에서 보고 실습 폴더에 바로 받기 |
| 설치 | [uv](https://docs.astral.sh/uv/)만 있으면 됨 | `.vsix` 파일을 PlayLab에 설치 |

## 받기

[릴리즈 목록](https://github.com/donghyeon-100/live_code/releases)에서 제목 앞의 표시를 보고 고릅니다.

- **[웹 버전]**: `live-code-<버전>.zip`. 압축을 풀고 Windows는 `start_live_code.bat`, mac은 `start_live_code.command`를 실행합니다.
- **[PlayLab 확장]**: 학생은 `live-code-viewer-<버전>.vsix`, 강사는 `live-code-instructor-<버전>.vsix`. PlayLab 확장 탭의 `…` → "VSIX 파일로 설치"로 넣습니다. 0.8.0부터는 새 버전이 나오면 확장이 스스로 업데이트합니다.

## 주요 기능

- 코드, 마크다운, 노트북(표·그림·수식)을 보여주고 저장 이력과 바뀐 줄을 표시
- 강사: 일시정지, "여기 보세요"(줄·셀 가리키기), 팝업 메시지(링크·코드·글·투표), 즉석 문제(객관식·주관식), 접속자 보기, 실명제(학생 명단 추가·수정)
- 내 자료 보기: 강사만 이 PC에서 보는 교안 뷰어(`start_my_notes`)
- `.env`, 키 파일, `.git` 같은 것은 공유에서 자동으로 빠짐 (`.env`는 강사가 켜면 보임. 기본은 꺼짐)

## 소스에서 실행

```sh
uv run --no-project live_code_app.pyw                  # 실행 창
uv run --no-project live_code.py <폴더> --port 8000    # 서버만
uv run --no-project python -m unittest test_live_code  # 테스트
node playlab_extension/test_extension.js               # 확장 테스트
```

서버는 Python 표준 라이브러리만 씁니다. 구조와 개발 메모는 [CLAUDE.md](CLAUDE.md)에 있습니다.

## 주의

주소를 아는 사람은 누구나 볼 수 있습니다. 같은 네트워크 안에서 쓰고, 외부 주소를 만들면 인터넷 전체에 열립니다.
