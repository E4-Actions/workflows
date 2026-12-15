#!/usr/bin/env python3
"""커밋 기록으로 다음 판을 계산하는 도구(표준 라이브러리만 사용).

기준 태그는 정식 `vX.Y.Z` 중 `ref` 의 조상(또는 `ref` 자신)인 가장 높은 판이다.
이동 태그(`v1`)·후보 태그(`next`)·`-rc` 같은 접미사 태그는 무시한다.
출력(stdout 한 줄 JSON, `--github-output` 이면 그 파일에도 `key=value`):
`next`(다음 정식판), `label`(공통 표기), `python`(PEP 440 판), `count`(기준 태그 뒤 커밋 수),
`sha`(전체 40자), `is_release`(`ref` 가 정식 태그 자체면 true).

예: python3 version.py --repo . --ref HEAD
종료 코드: 0 성공, 1 계산 실패(얕은 clone 등), 2 사용법 오류.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

TAG_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
HEADER_RE = re.compile(r"^(?P<type>[a-z]+)(\([^)]*\))?(?P<bang>!)?:")
GIT_TIMEOUT_SEC = 60

Version = tuple[int, int, int]


class VersionError(Exception):
    """판 계산 실패(입력 상태가 잘못됨)."""


def git(repo: Path, *args: str) -> str:
    """git 실행 결과의 stdout(앞뒤 공백 제거)."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=GIT_TIMEOUT_SEC,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise VersionError(
            f"git {args[0]} 실행 실패: {GIT_TIMEOUT_SEC}초 초과"
        ) from exc
    if proc.returncode != 0:
        raise VersionError(f"git {' '.join(args)} 실패: {proc.stderr.strip()}")
    return proc.stdout.strip()


def release_versions(tags: list[str]) -> list[tuple[Version, str]]:
    """정식 `vX.Y.Z` 태그만 (판, 태그 이름) 으로 걸러 낸다."""
    found = []
    for tag in tags:
        match = TAG_RE.match(tag)
        if match:
            found.append((tuple(int(part) for part in match.groups()), tag))
    return sorted(found)


def bump_level(commits: list[tuple[str, str]], base: Version) -> str:
    """커밋 (제목, 본문) 으로 올릴 자리를 정한다: major·minor·patch."""
    breaking = False
    feature = False
    for subject, body in commits:
        match = HEADER_RE.match(subject)
        if match and match.group("bang"):
            breaking = True
        if re.search(r"^BREAKING[ -]CHANGE:", body, re.MULTILINE):
            breaking = True
        if match and match.group("type") == "feat":
            feature = True
    if breaking:
        return "minor" if base[0] == 0 else "major"
    if feature:
        return "minor"
    # fix 든 chore·docs·ci 뿐이든 최소 patch: dev 판이 나온 정식판보다 낮아지지 않게
    return "patch"


def apply_bump(base: Version, level: str) -> Version:
    major, minor, patch = base
    if level == "major":
        return (major + 1, 0, 0)
    if level == "minor":
        return (major, minor + 1, 0)
    return (major, minor, patch + 1)


def compute(repo: Path, ref: str) -> dict[str, object]:
    if git(repo, "rev-parse", "--is-shallow-repository") == "true":
        raise VersionError(
            "얕은 clone 에서는 판을 계산할 수 없음: actions/checkout 에 `fetch-depth: 0` 을 지정"
        )
    sha = git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}")
    merged = git(repo, "tag", "--merged", sha).splitlines()
    releases = release_versions(merged)
    if not releases:
        count = int(git(repo, "rev-list", "--count", sha))
        next_version: Version = (0, 1, 0)
        return result(next_version, count, sha, is_release=False)
    base, tag = releases[-1]
    count = int(git(repo, "rev-list", f"{tag}..{sha}", "--count"))
    if count == 0:
        return result(base, 0, sha, is_release=True)
    raw = git(repo, "log", "--format=%s%x1f%b%x1e", f"{tag}..{sha}")
    commits = []
    for entry in raw.split("\x1e"):
        entry = entry.strip("\n")
        if not entry.strip():
            continue
        subject, _, body = entry.partition("\x1f")
        commits.append((subject.strip(), body))
    return result(
        apply_bump(base, bump_level(commits, base)), count, sha, is_release=False
    )


def result(
    next_version: Version, count: int, sha: str, *, is_release: bool
) -> dict[str, object]:
    text = ".".join(str(part) for part in next_version)
    if is_release:
        label = python = text
    else:
        python = f"{text}.dev{count}"
        label = f"{python}-g{sha[:7]}"
    return {
        "next": text,
        "label": label,
        "python": python,
        "count": count,
        "sha": sha,
        "is_release": is_release,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--repo", default=".", help="git 저장소 경로(기본 현재 폴더)")
    parser.add_argument("--ref", default="HEAD", help="판을 계산할 커밋(기본 HEAD)")
    parser.add_argument(
        "--github-output", help="`key=value` 를 덧붙일 파일(GITHUB_OUTPUT)"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        data = compute(Path(args.repo), args.ref or "HEAD")
    except VersionError as exc:
        print(f"판 계산 실패: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(data, ensure_ascii=False))
    if args.github_output:
        with open(args.github_output, "a", encoding="utf-8") as handle:
            for key, value in data.items():
                text = str(value).lower() if isinstance(value, bool) else value
                handle.write(f"{key}={text}\n")
    return 0


def _utf8_streams() -> None:
    """stdin·stdout·stderr UTF-8 고정, 자식 파이썬 출력도 UTF-8. 한글 Windows(cp949)의 인코딩 오류·글자 깨짐 방지."""
    os.environ["PYTHONIOENCODING"] = "utf-8"
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


if __name__ == "__main__":
    _utf8_streams()
    sys.exit(main())
