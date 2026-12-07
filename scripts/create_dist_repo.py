#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""공개 배포 저장소 `<owner>/<이름>-dist` 를 만든다(표준 라이브러리 + `gh`·`git`).

`templates/dist/README.md`·`LICENSE`(자리표시 `{name}`·`{owner}`·`{year}`)로 첫 커밋을 올리고 Issues·Wiki·Projects 를 끈다.
이미 저장소가 있으면 아무것도 바꾸지 않고 건너뛴다. `--dry-run` 은 `gh` 를 부르지 않고 계획만 출력한다.
`--library`: 설치 스크립트가 없는 라이브러리용(README 에 설치 절 대신 wheel·SHA256SUMS 받기 안내).
LICENSE 문구는 사용자 확인 전 초안이다(`templates/dist/LICENSE`).

예: create_dist_repo.py --owner E4-Actions --name rtsp-endpoint --dry-run
출력: stdout 한 줄 JSON. 종료 코드: 0 성공, 1 실패, 2 사용법 오류.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "templates" / "dist"
NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
FILES = ("README.md", "LICENSE")


def render_readme(text: str, library: bool) -> str:
    """쓰지 않는 절(설치/라이브러리)을 지우고 표지 줄을 제거."""
    drop = "install" if library else "library"
    text = re.sub(rf"<!-- {drop}:start -->.*?<!-- {drop}:end -->\n", "", text, flags=re.S)
    return re.sub(r"<!-- \w+:(start|end) -->\n", "", text)


def render(owner: str, name: str, library: bool, year: int) -> dict[str, str]:
    values = {"owner": owner, "name": name, "year": year}
    out = {}
    for filename in FILES:
        text = (TEMPLATE_DIR / filename).read_text(encoding="utf-8")
        if filename == "README.md":
            text = render_readme(text, library)
        out[filename] = text.format(**values)
    return out


def run(cmd: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", cwd=cwd)


def create(owner: str, name: str, visibility: str, library: bool) -> dict:
    repo = f"{owner}/{name}-dist"
    if run(["gh", "repo", "view", repo]).returncode == 0:
        return {"ok": True, "repo": repo, "action": "skipped(exists)"}
    files = render(owner, name, library, datetime.date.today().year)
    with tempfile.TemporaryDirectory(prefix="dist-repo-") as tmp:
        root = Path(tmp)
        for filename, text in files.items():
            (root / filename).write_text(text, encoding="utf-8", newline="\n")
        steps = [
            ["git", "init", "-q", "-b", "main"],
            ["git", "add", "."],
            ["git", "commit", "-q", "-m", "docs: 배포 저장소 README·LICENSE 추가"],
            ["gh", "repo", "create", repo, f"--{visibility}", "--source", ".", "--push",
             "--description", f"{name} 공개 배포 저장소(배포 파일만)"],
        ]
        for step in steps:
            result = run(step, cwd=root)
            if result.returncode != 0:
                raise RuntimeError(f"{' '.join(step[:3])} 실패: {result.stderr.strip()}")
    edit = run(["gh", "repo", "edit", repo, "--enable-issues=false", "--enable-wiki=false", "--enable-projects=false"])
    if edit.returncode != 0:
        raise RuntimeError(f"gh repo edit 실패: {edit.stderr.strip()}")
    return {"ok": True, "repo": repo, "action": "created", "visibility": visibility}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--owner", required=True, help="소유자(사용자·조직)")
    parser.add_argument("--name", required=True, help="프로그램 이름(저장소는 <이름>-dist)")
    parser.add_argument("--visibility", choices=["public", "private"], default="public")
    parser.add_argument("--library", action="store_true", help="설치 스크립트 없는 라이브러리용 README")
    parser.add_argument("--dry-run", action="store_true", help="만들지 않고 계획만 출력")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    for label, value in (("owner", args.owner), ("name", args.name)):
        if not NAME_RE.match(value):
            parser.error(f"--{label} 형식 오류: {value}")
    if args.dry_run:
        files = render(args.owner, args.name, args.library, datetime.date.today().year)
        plan = {
            "ok": True, "dry_run": True, "repo": f"{args.owner}/{args.name}-dist",
            "visibility": args.visibility, "files": {k: len(v) for k, v in files.items()},
            "settings": "issues·wiki·projects 끔",
        }
        print(json.dumps(plan, ensure_ascii=False))
        return 0
    try:
        result = create(args.owner, args.name, args.visibility, args.library)
    except RuntimeError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


def _utf8_streams() -> None:
    """stdin·stdout·stderr UTF-8 고정. 한글 Windows(cp949)의 인코딩 오류·글자 깨짐 방지."""
    os.environ["PYTHONIOENCODING"] = "utf-8"
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


if __name__ == "__main__":
    _utf8_streams()
    sys.exit(main())
