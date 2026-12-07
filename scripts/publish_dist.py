#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""정식판 wheel Release 를 공개 배포 저장소(`<owner>/<이름>-dist`)로 복사한다(표준 라이브러리 + `gh` CLI).

서브명령:
- `publish`: 소스 Release 첨부를 모두 받아 `SHA256SUMS` 를 만들고 배포 저장소에 같은 태그 Release 로 올린다.
  draft 로 만들고 첨부를 올린 뒤 공개한다. `SHA256SUMS` 는 항상 마지막에 올린다. 올린 뒤 첨부 목록을 스스로 검사한다.
  이미 Release 가 있으면 `gh release upload --clobber` 로 덮어쓴다(재실행·지난 판 복사 모두 같은 명령).
  첨부 검사는 공개(·latest 변경) 전에 한다. 검사에 실패하면 draft 는 draft 로, 공개된 Release 는 latest 표시를 건드리지 않고 남긴다.
- `mark-latest`: 그 태그가 배포 저장소 정식판 중 가장 높을 때만 latest 로 표시한다(아니면 아무것도 안 하고 성공).

토큰: 소스 쪽 `gh` 호출은 환경 변수 `GH_TOKEN`(또는 `gh` 로그인), 배포 저장소 쪽 호출은 `DIST_GH_TOKEN`(없으면 `GH_TOKEN`)을 쓴다.
Release 제목·노트는 고정 문구뿐이다(소스 노트·`--generate-notes` 는 비공개 커밋 제목이 샐 수 있어 쓰지 않는다).
태그는 배포 저장소 기본 브랜치 기준으로 만든다(`--target` 에 소스 sha 를 주지 않음).

예: publish_dist.py publish --source owner/app --dist owner/app-dist --tag v1.2.3 --expect expect.txt
출력: stdout 한 줄 JSON. 종료 코드: 0 성공, 1 실패, 2 사용법 오류.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

SUMS_NAME = "SHA256SUMS"
TAG_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SUMS_LINE_RE = re.compile(r"^([0-9a-fA-F]{64}) [ *](.+)$")


class DistError(Exception):
    """복사 실패(종료 코드 1)."""


def tag_key(tag: str) -> tuple[int, int, int] | None:
    """정식판 태그 vX.Y.Z 의 정렬 키. 정식판이 아니면 None."""
    match = TAG_RE.match(tag)
    if not match:
        return None
    return tuple(int(part) for part in match.groups())  # type: ignore[return-value]


def is_highest(tag: str, others: list[str]) -> bool:
    """tag 가 others 의 정식판 태그 중 가장 높거나 같은지(정식판이 아닌 이름은 무시)."""
    key = tag_key(tag)
    if key is None:
        return False
    return all(key >= k for k in map(tag_key, others) if k is not None)


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def format_sums(files: list[Path]) -> str:
    """`sha256sum` 출력과 같은 형식(`<해시64>  <파일명>`, 공백 둘). 파일명 순."""
    lines = [f"{sha256_of(p)}  {p.name}" for p in sorted(files, key=lambda p: p.name)]
    return "\n".join(lines) + "\n"


def parse_sums(text: str) -> dict[str, str]:
    """SHA256SUMS 읽기: 파일명 → 소문자 해시. 파일명 앞 `*`(바이너리 표시)도 허용."""
    result: dict[str, str] = {}
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip("\r")
        if not line.strip():
            continue
        match = SUMS_LINE_RE.match(line)
        if not match:
            raise DistError(f"SHA256SUMS {number}번째 줄 형식 오류: {line!r}")
        result[match.group(2)] = match.group(1).lower()
    return result


def load_expect(values: list[str]) -> list[str]:
    """--expect 값 → 패턴 목록. 값이 파일이면 줄마다 한 패턴(빈 줄·# 주석 제외), 아니면 그 자체(줄바꿈 구분 허용)."""
    patterns: list[str] = []
    for value in values:
        text = Path(value).read_text(encoding="utf-8") if os.path.isfile(value) else value
        for line in text.splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                patterns.append(line)
    return patterns


def check_expect(names: list[str], patterns: list[str]) -> list[str]:
    """첨부 이름(SHA256SUMS 제외) 목록이 패턴과 맞는지. 패턴마다 정확히 하나 매칭, 매칭 안 된 첨부 없음. 오류 문구 목록."""
    errors = []
    for pattern in patterns:
        hits = [n for n in names if fnmatch.fnmatchcase(n, pattern)]
        if len(hits) != 1:
            errors.append(f"패턴 {pattern!r} 매칭 {len(hits)}개(기대 1개): {hits}")
    for name in names:
        if not any(fnmatch.fnmatchcase(name, p) for p in patterns):
            errors.append(f"어느 패턴에도 안 맞는 첨부: {name}")
    return errors


def gh(args: list[str], *, dist: bool = False, check: bool = True) -> subprocess.CompletedProcess:
    """gh 호출. dist=True 면 DIST_GH_TOKEN 이 있을 때 그 토큰으로."""
    env = dict(os.environ)
    if dist and env.get("DIST_GH_TOKEN"):
        env["GH_TOKEN"] = env["DIST_GH_TOKEN"]
    env.pop("DIST_GH_TOKEN", None)
    result = subprocess.run(
        ["gh", *args], capture_output=True, text=True, encoding="utf-8", env=env
    )
    if check and result.returncode != 0:
        raise DistError(f"gh {' '.join(args[:2])} 실패: {result.stderr.strip()}")
    return result


def dist_release_tags(dist: str) -> list[str]:
    """배포 저장소의 공개(draft 아님) Release 태그."""
    out = gh(
        ["api", "--paginate", f"repos/{dist}/releases?per_page=100", "--jq", ".[] | select(.draft | not) | .tag_name"],
        dist=True,
    ).stdout
    return [line.strip() for line in out.splitlines() if line.strip()]


def release_notes(dist: str, tag: str, names: list[str]) -> str:
    """고정 문구 노트. 설치 스크립트 첨부가 있을 때만 한 줄 설치 안내를 넣는다."""
    base = f"https://github.com/{dist}/releases/download/{tag}"
    lines = [f"{dist.split('/')[1].removesuffix('-dist')} {tag}", ""]
    if "install.sh" in names:
        lines += ["Linux:", "", "```", f"curl -fsSL {base}/install.sh | bash", "```", ""]
    if "install.ps1" in names:
        ps = (
            f"iwr {base}/install.ps1 -OutFile $env:TEMP\\install.ps1 -UseBasicParsing; "
            "if ($?) { powershell -ExecutionPolicy Bypass -File $env:TEMP\\install.ps1 }"
        )
        lines += ["Windows (PowerShell):", "", "```", ps, "```", ""]
    lines.append(f"무결성: `{SUMS_NAME}` 의 해시(`sha256sum -c {SUMS_NAME} --ignore-missing`).")
    return "\n".join(lines) + "\n"


def publish(args: argparse.Namespace) -> dict:
    patterns = load_expect(args.expect)
    if not patterns:
        raise DistError("--expect 패턴이 비어 있음")
    work = Path(args.work) if args.work else Path(tempfile.mkdtemp(prefix="publish-dist-"))
    assets_dir = work / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    gh(["release", "download", args.tag, "-R", args.source, "-D", str(assets_dir), "--clobber"])
    files = sorted(
        (p for p in assets_dir.iterdir() if p.is_file() and p.name != SUMS_NAME),
        key=lambda p: p.name,
    )
    names = [p.name for p in files]
    errors = check_expect(names, patterns)
    if errors:  # 올리기 전에 막는다
        raise DistError("소스 첨부가 expect 와 다름: " + "; ".join(errors))

    sums_path = assets_dir / SUMS_NAME
    sums_text = format_sums(files)
    sums_path.write_text(sums_text, encoding="utf-8", newline="\n")

    probe = gh(["release", "view", args.tag, "-R", args.dist], dist=True, check=False)
    if probe.returncode == 0:
        exists = True
    elif "release not found" in probe.stderr.lower():
        exists = False
    else:  # 404 가 아닌 실패(인증·네트워크)는 새로 만들지 않고 멈춘다
        raise DistError(f"gh release view 실패: {probe.stderr.strip()}")
    if not exists:
        gh(
            ["release", "create", args.tag, "-R", args.dist, "--draft", "--title", args.tag,
             "--notes", release_notes(args.dist, args.tag, names)],
            dist=True,
        )
    gh(["release", "upload", args.tag, *map(str, files), "-R", args.dist, "--clobber"], dist=True)
    # SHA256SUMS 는 마지막: 재빌드된 wheel 과 옛 SHA256SUMS 가 어긋나는 순간을 줄인다
    gh(["release", "upload", args.tag, str(sums_path), "-R", args.dist, "--clobber"], dist=True)

    # 공개·latest 변경 전에 첨부를 검사한다(실패하면 draft 는 draft 로, 공개본은 latest 를 건드리지 않음)
    sizes = {p.name: p.stat().st_size for p in [*files, sums_path]}
    verify(args.dist, args.tag, patterns, sums_text, sizes)

    latest = args.latest == "auto" and is_highest(args.tag, dist_release_tags(args.dist))
    gh(["release", "edit", args.tag, "-R", args.dist, "--draft=false", f"--latest={'true' if latest else 'false'}"], dist=True)

    info = json.loads(gh(["release", "view", args.tag, "-R", args.dist, "--json", "isDraft"], dist=True).stdout)
    if info.get("isDraft"):
        raise DistError("Release 가 아직 draft")
    return {"ok": True, "tag": args.tag, "dist": args.dist, "assets": len(files) + 1, "latest": latest}


def verify(dist: str, tag: str, patterns: list[str], sums_text: str, sizes: dict[str, int]) -> None:
    """올린 첨부 검사: 첨부 = expect 패턴 + SHA256SUMS, SHA256SUMS 줄 수 = 첨부 수 - 1, 첨부 크기 = 로컬 크기."""
    info = json.loads(gh(["release", "view", tag, "-R", dist, "--json", "assets"], dist=True).stdout)
    names = [a["name"] for a in info["assets"]]
    errors = []
    for asset in info["assets"]:
        want = sizes.get(asset["name"])
        if want is not None and asset.get("size") != want:
            errors.append(f"{asset['name']} 크기 {asset.get('size')} (로컬 {want})")
    if names.count(SUMS_NAME) != 1:
        errors.append(f"{SUMS_NAME} 첨부 {names.count(SUMS_NAME)}개(기대 1개)")
    wheels = [n for n in names if n != SUMS_NAME]
    errors += check_expect(wheels, patterns)
    sums = parse_sums(sums_text)
    if set(sums) != set(wheels):
        errors.append(f"{SUMS_NAME} 항목 {sorted(sums)} 이 첨부 {sorted(wheels)} 와 다름")
    if len(sums_text.splitlines()) != len(names) - 1:
        errors.append(f"{SUMS_NAME} 줄 수 {len(sums_text.splitlines())} (기대 첨부 수 - 1 = {len(names) - 1})")
    if errors:
        raise DistError("배포 Release 검사 실패: " + "; ".join(errors))


def mark_latest(args: argparse.Namespace) -> dict:
    tags = dist_release_tags(args.dist)
    if args.tag not in tags:
        raise DistError(f"배포 저장소에 공개된 Release {args.tag} 가 없음")
    if not is_highest(args.tag, tags):
        return {"ok": True, "tag": args.tag, "dist": args.dist, "action": "skipped"}
    gh(["release", "edit", args.tag, "-R", args.dist, "--latest"], dist=True)
    return {"ok": True, "tag": args.tag, "dist": args.dist, "action": "marked"}


def release_tag(value: str) -> str:
    if not tag_key(value):
        raise argparse.ArgumentTypeError(f"정식판 태그(vX.Y.Z)만 허용: {value}")
    return value


def repo_name(value: str) -> str:
    if not REPO_RE.match(value):
        raise argparse.ArgumentTypeError(f"owner/repo 형식이 아님: {value}")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    pub = sub.add_parser("publish", help="소스 Release 를 배포 저장소로 복사")
    pub.add_argument("--source", type=repo_name, required=True, help="소스 저장소 owner/repo")
    pub.add_argument("--dist", type=repo_name, required=True, help="배포 저장소 owner/repo")
    pub.add_argument("--tag", type=release_tag, required=True, help="정식판 태그 vX.Y.Z")
    pub.add_argument(
        "--expect", action="append", required=True,
        help="첨부 이름 fnmatch 패턴(SHA256SUMS 제외). 패턴 파일 경로 또는 패턴 자체, 여러 번 가능",
    )
    pub.add_argument("--latest", choices=["auto", "false"], default="auto", help="auto: 가장 높은 판일 때만 latest(기본)")
    pub.add_argument("--work", help="내려받는 작업 폴더(기본: 임시 폴더)")
    pub.set_defaults(func=publish)
    mark = sub.add_parser("mark-latest", help="가장 높은 정식판일 때만 latest 로 표시")
    mark.add_argument("--dist", type=repo_name, required=True)
    mark.add_argument("--tag", type=release_tag, required=True)
    mark.set_defaults(func=mark_latest)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = args.func(args)
    except DistError as exc:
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
