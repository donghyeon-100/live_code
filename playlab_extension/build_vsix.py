"""PlayLab 확장을 .vsix로 묶는다. 표준 라이브러리만 쓴다.

    uv run --no-project playlab_extension/build_vsix.py

두 개가 나온다.
  live-code-viewer-<버전>.vsix       학생용. 강사 주소에 접속해 보고, 내 실습 폴더에 받는다
  live-code-instructor-<버전>.vsix   강사용. 위에 더해 PlayLab 안에서 공유를 켜고 끈다(서버 live_code.py가 같이 들어간다)

.vsix는 파일을 extension/ 아래에 넣은 zip이다. 둘은 같은 확장(id가 같다)이라 하나를 깔면 다른 하나를 덮어쓴다.
시험·미리보기 스크립트, 화면 캡처, 예전 .vsix는 넣지 않는다.
"""
import json
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKIP_END = (".vsix", ".jpg", ".png", ".pyc")


def build(meta: dict, files: list, instructor: bool) -> None:
    out = HERE / f"live-code-{'instructor' if instructor else 'viewer'}-{meta['version']}.vsix"
    pkg = dict(meta)
    if instructor:
        pkg["displayName"] = "Live Code (강사용)"
        pkg["liveCode"] = {"instructor": True}          # extension.js가 이것을 보고 공유 켜고 끄기를 연다
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("extension/package.json", json.dumps(pkg, ensure_ascii=False, indent=2) + "\n")
        for p in files:
            z.write(p, "extension/" + p.relative_to(HERE).as_posix())
        if instructor:
            # 서버는 저장소의 것을 그대로 넣는다. 서버를 고치면 다시 묶어야 한다
            z.write(HERE.parent / "live_code.py", "extension/server/live_code.py")
        n = len(z.namelist())
    print(f"{out.name}  파일 {n}개  {out.stat().st_size // 1024}KB")


def main() -> None:
    meta = json.loads((HERE / "package.json").read_text(encoding="utf-8"))
    meta.pop("liveCode", None)
    files = [p for p in sorted(HERE.rglob("*")) if p.is_file() and p.name != "package.json"
             and not p.name.startswith((".", "test_", "build_", "dev_"))
             and not p.name.endswith(SKIP_END) and "__pycache__" not in p.parts and "server" not in p.relative_to(HERE).parts]
    for old in HERE.glob("live-code-*.vsix"):
        old.unlink()
    build(meta, files, False)
    build(meta, files, True)


if __name__ == "__main__":
    main()
