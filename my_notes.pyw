"""내 자료 보기 - 강사가 자기 수업 자료를 이 PC에서만 본다.

    uv run --no-project my_notes.pyw            마지막에 본 폴더를 연다 (처음에는 폴더를 묻는다)
    uv run --no-project my_notes.pyw <폴더>     그 폴더를 연다
    uv run --no-project my_notes.pyw --pick     폴더를 다시 고른다

학생 공유(live_code_app.pyw)와 따로 돈다. 127.0.0.1에만 열어서 다른 PC에서는 접속되지 않고,
창 없이 브라우저 탭 하나로 본다. 끝낼 때는 화면 왼쪽 아래의 "끝내기"를 누른다.
"""
import sys

import live_code

live_code.main(["--private", "--open", *sys.argv[1:]])
