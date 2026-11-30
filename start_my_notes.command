#!/bin/bash
# mac용 실행 파일. 더블클릭하면 '내 자료 보기'가 브라우저로 열린다. 강사만 보는 화면이고 이 PC에서만 열린다.
cd "$(dirname "$0")" || exit 1
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
if command -v uv >/dev/null 2>&1; then
  nohup uv run --no-project my_notes.pyw "$@" >/dev/null 2>&1 &
elif command -v python3 >/dev/null 2>&1; then
  nohup python3 my_notes.pyw "$@" >/dev/null 2>&1 &
else
  echo "uv 또는 Python을 찾을 수 없습니다. https://docs.astral.sh/uv/ 에서 uv를 설치해 주세요."
  read -r -p "Enter를 누르면 닫힙니다."
  exit 1
fi
echo "내 자료 보기를 브라우저로 열었습니다. 이 터미널 창은 닫아도 됩니다."
