#!/bin/bash
# mac용 실행 파일. 더블클릭하면 Live Code 창이 뜬다. 폴더를 이 파일 위로 끌어다 놓으면 그 폴더가 미리 골라진다.
cd "$(dirname "$0")" || exit 1
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
if command -v uv >/dev/null 2>&1; then
  nohup uv run --no-project live_code_app.pyw "$@" >/dev/null 2>&1 &
elif command -v python3 >/dev/null 2>&1; then
  nohup python3 live_code_app.pyw "$@" >/dev/null 2>&1 &
else
  echo "uv 또는 Python을 찾을 수 없습니다. https://docs.astral.sh/uv/ 에서 uv를 설치해 주세요."
  read -r -p "Enter를 누르면 닫힙니다."
  exit 1
fi
echo "Live Code 창을 열었습니다. 이 터미널 창은 닫아도 됩니다."
