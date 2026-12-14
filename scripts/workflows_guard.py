#!/usr/bin/env python3
"""워크플로 파일이 기본 브랜치와 다른 커밋에서 새 태그·Release 를 만들 때의 403 안내.

GitHub 은 대상 커밋의 `.github/workflows/` 가 지금 기본 브랜치와 다르면 워크플로 기본 토큰의 새 태그·Release 생성을 막음
(403 "Resource not accessible by integration". 권한 선언으로 풀 수 없음). 이미 있는 태그의 Release 는 만들 수 있음.

`run` 은 명령을 그대로 실행해 출력과 종료 코드를 보존함. 403 으로 실패했고 워크플로가 실제로 다를 때만 할 일을 덧붙임.
시작 전 검사는 release_plan.py 가 이 파일의 함수로 함. 환경 변수: GITHUB_REPOSITORY, GH_TOKEN(gh), GITHUB_STEP_SUMMARY(선택).

예: python3 workflows_guard.py run --channel release --tag v0.3.1 --sha <40자> -- bash create_tag.sh v0.3.1 <40자>
종료 코드: 실행한 명령의 종료 코드, 사용법 오류는 2.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

FOLDER = ".github/workflows"
DENIED = ("HTTP 403", "Resource not accessible by integration")
REASON = (
    f"이 커밋의 {FOLDER}/ 가 지금 기본 브랜치와 달라 GitHub 이 워크플로 토큰으로 새 태그·Release 를 만들지 못하게 막음(403)"
)


def guide(channel: str, tag: str, sha: str) -> str:
    """이유 한 줄과 할 일. 로그와 실행 요약(마크다운)에 같이 씀."""
    if channel == "dev":
        return f"{REASON}\n\n할 일: 없음. 이어지는 main 빌드가 새 개발판을 만듦(이 실행을 다시 돌려도 같은 이유로 실패)\n"
    return (
        f"{REASON}\n\n할 일: 저장소에서 아래 두 명령을 실행. 이 태그 push 가 전체 빌드로 정식판을 냄\n\n"
        f"    git tag -a {tag} {sha} -m {tag}\n    git push origin {tag}\n"
    )


def annotation(title: str, text: str) -> str:
    """여러 줄을 담은 오류 주석 명령."""
    body = text.strip().replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return f"::error title={title}::{body}"


def differs_in_git(repo: Path, sha: str, default_branch: str) -> bool:
    """받아 둔 저장소에서 비교(추가·수정·삭제·권한 모두 다름). 커밋·브랜치가 없으면 예외."""

    def tree(ref: str) -> str:
        done = subprocess.run(
            ["git", "-C", str(repo), "ls-tree", "-d", ref, FOLDER],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=True,
        )
        return done.stdout.strip()

    return tree(sha) != tree(f"refs/remotes/origin/{default_branch}")


def differs_on_github(repository: str, sha: str) -> bool:
    """GitHub 에서 비교. 조회하지 못하면 다르다고 단정하지 않음(False)."""

    def tree(query: str) -> str:
        done = subprocess.run(
            ["gh", "api", f"repos/{repository}/contents/.github{query}", "--jq", '.[] | select(.name == "workflows") | .sha'],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=True,
        )
        return done.stdout.strip()

    try:
        return tree(f"?ref={sha}") != tree("")
    except (subprocess.SubprocessError, OSError) as exc:
        print(f"워크플로 비교 실패(안내 생략): {exc}", file=sys.stderr)
        return False


def run_guarded(command: list[str], channel: str, tag: str, sha: str) -> int:
    done = subprocess.run(command, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", check=False)
    print(done.stderr, end="", file=sys.stderr, flush=True)
    denied = done.returncode != 0 and all(mark in done.stderr for mark in DENIED)
    if denied and differs_on_github(os.environ["GITHUB_REPOSITORY"], sha):
        text = guide(channel, tag, sha)
        print(annotation("workflows-differ", text), file=sys.stderr)
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as out:
                out.write(f"## {tag} 게시 실패\n\n{text}")
    return done.returncode


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="명령을 실행하고 403 이면 할 일 안내")
    run.add_argument("--channel", choices=("dev", "release"), required=True)
    run.add_argument("--tag", required=True, help="만들 태그")
    run.add_argument("--sha", required=True, help="대상 커밋(40자)")
    run.add_argument("argv", nargs="+", metavar="명령", help="`--` 뒤에 실행할 명령")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not os.environ.get("GITHUB_REPOSITORY"):
        print("환경 변수 없음: GITHUB_REPOSITORY", file=sys.stderr)
        return 2
    return run_guarded(args.argv, args.channel, args.tag, args.sha)


def _utf8_streams() -> None:
    """표준 스트림 UTF-8 고정(한글 Windows cp949 의 글자 깨짐 방지)."""
    os.environ["PYTHONIOENCODING"] = "utf-8"
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


if __name__ == "__main__":
    _utf8_streams()
    sys.exit(main())
