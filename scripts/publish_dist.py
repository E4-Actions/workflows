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
  `--branch-files <첨부>[=<브랜치 경로>]`(여러 번): 그 첨부를 배포 저장소 `staging` 브랜치에 한 커밋(부모 main)으로 쓴다(git data API).
  expect 패턴에 안 맞는 브랜치 첨부는 브랜치 전용(Release 업로드·SHA256SUMS·검사 제외). 가장 높은 정식판이 아니면 staging 미변경.
  출력 `staging_sha`(main 과 tree 가 같으면 main sha, 브랜치 첨부가 없거나 옛 판이면 빈 값).
- `mark-latest`: 그 태그가 배포 저장소 정식판 중 가장 높을 때만 latest 로 표시한다(아니면 아무것도 안 하고 성공).
  `--promote <staging_sha>`: latest 표시 뒤 main 을 그 커밋으로 fast-forward(빈 값이면 생략, fast-forward 불가면 실패).

토큰: 소스 쪽 `gh` 호출은 환경 변수 `GH_TOKEN`(또는 `gh` 로그인), 배포 저장소 쪽 호출은 `DIST_GH_TOKEN`(없으면 `GH_TOKEN`)을 쓴다.
Release 제목·노트는 고정 문구뿐이다(소스 노트·`--generate-notes` 는 비공개 커밋 제목이 샐 수 있어 쓰지 않는다).
태그는 배포 저장소 기본 브랜치 기준으로 만든다(`--target` 에 소스 sha 를 주지 않음).

예: publish_dist.py publish --source owner/app --dist owner/app-dist --tag v1.2.3 --expect expect.txt
      --branch-files install.sh --branch-files dist-README.md=README.md
    publish_dist.py mark-latest --dist owner/app-dist --tag v1.2.3 --promote <staging_sha>
출력: stdout 한 줄 JSON. 종료 코드: 0 성공, 1 실패, 2 사용법 오류.
"""

from __future__ import annotations

import argparse
import base64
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
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
MAIN_BRANCH = "main"
STAGING_BRANCH = "staging"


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


def gh_api(method: str, path: str, body: dict | None = None, *, work: Path | None = None) -> tuple[int, dict, str]:
    """배포 저장소 REST 호출. 본문은 JSON 파일로(`--input`, 큰 base64 도 인자 길이 제한 없음). (종료 코드, 응답 JSON, stderr)."""
    args = ["api", "-X", method, path]
    if body is not None:
        if work is None:
            raise ValueError("본문 있는 호출에는 work 폴더 필요")
        work.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=work, suffix=".json", delete=False) as f:
            json.dump(body, f)
        args += ["--input", f.name]
    result = gh(args, dist=True, check=False)
    data = json.loads(result.stdout) if result.returncode == 0 and result.stdout.strip() else {}
    return result.returncode, data, result.stderr.strip()


def api_ok(method: str, path: str, body: dict | None = None, *, work: Path | None = None) -> dict:
    """gh_api 와 같되 실패면 DistError."""
    code, data, err = gh_api(method, path, body, work=work)
    if code != 0:
        raise DistError(f"gh api {method} {path} 실패: {err}")
    return data


def set_ref(dist: str, branch: str, sha: str, *, work: Path) -> None:
    """브랜치 ref 를 sha 로 강제 갱신, 없으면 생성."""
    code, _, err = gh_api("GET", f"repos/{dist}/git/ref/heads/{branch}")
    if code == 0:
        api_ok("PATCH", f"repos/{dist}/git/refs/heads/{branch}", {"sha": sha, "force": True}, work=work)
    elif "HTTP 404" in err:
        api_ok("POST", f"repos/{dist}/git/refs", {"ref": f"refs/heads/{branch}", "sha": sha}, work=work)
    else:  # 404 가 아닌 실패(인증·네트워크)는 만들지 않고 멈춘다
        raise DistError(f"gh api GET git/ref/heads/{branch} 실패: {err}")


def write_staging(dist: str, tag: str, entries: list[tuple[Path, str]], work: Path) -> str:
    """entries(로컬 파일, 브랜치 경로)를 main 기준 한 커밋으로 staging 에 쓰고 그 sha. main 과 tree 가 같으면 main sha.

    blob 은 base64 로 올려 BOM·줄바꿈 바이트를 그대로 둔다. 파일 수가 몇 개뿐이라 blob 은 차례로 올린다.
    """
    main_sha = api_ok("GET", f"repos/{dist}/git/ref/heads/{MAIN_BRANCH}")["object"]["sha"]
    base_tree = api_ok("GET", f"repos/{dist}/git/commits/{main_sha}")["tree"]["sha"]
    items = []
    for src, path in entries:
        content = base64.b64encode(src.read_bytes()).decode("ascii")
        blob = api_ok("POST", f"repos/{dist}/git/blobs", {"content": content, "encoding": "base64"}, work=work)
        items.append({"path": path, "mode": "100644", "type": "blob", "sha": blob["sha"]})
    tree = api_ok("POST", f"repos/{dist}/git/trees", {"base_tree": base_tree, "tree": items}, work=work)["sha"]
    if tree == base_tree:
        sha = main_sha
    else:
        commit = {"message": f"{tag} 배포 파일", "tree": tree, "parents": [main_sha]}
        sha = api_ok("POST", f"repos/{dist}/git/commits", commit, work=work)["sha"]
    set_ref(dist, STAGING_BRANCH, sha, work=work)
    return sha


def publish(args: argparse.Namespace) -> dict:
    patterns = load_expect(args.expect)
    if not patterns:
        raise DistError("--expect 패턴이 비어 있음")
    work = Path(args.work) if args.work else Path(tempfile.mkdtemp(prefix="publish-dist-"))
    assets_dir = work / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    gh(["release", "download", args.tag, "-R", args.source, "-D", str(assets_dir), "--clobber"])
    downloaded = {p.name: p for p in assets_dir.iterdir() if p.is_file() and p.name != SUMS_NAME}
    branch_files = args.branch_files or []
    missing = [name for name, _ in branch_files if name not in downloaded]
    if missing:
        raise DistError(f"소스 Release 에 브랜치 첨부 없음: {missing}")
    # expect 에 안 맞는 브랜치 첨부는 브랜치 전용: Release 업로드·SHA256SUMS·검사에서 뺀다
    branch_only = {name for name, _ in branch_files if not any(fnmatch.fnmatchcase(name, p) for p in patterns)}
    files = sorted((p for n, p in downloaded.items() if n not in branch_only), key=lambda p: p.name)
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

    # 옛 판 재복사면 latest 도 staging 도 건드리지 않는다(같은 기준)
    highest = (args.latest == "auto" or bool(branch_files)) and is_highest(args.tag, dist_release_tags(args.dist))
    latest = args.latest == "auto" and highest
    staging_sha = ""
    if branch_files and highest:  # 공개 전에 써서 실패하면 draft 로 남긴다
        entries = [(downloaded[name], path) for name, path in branch_files]
        staging_sha = write_staging(args.dist, args.tag, entries, work / "api")
    gh(["release", "edit", args.tag, "-R", args.dist, "--draft=false", f"--latest={'true' if latest else 'false'}"], dist=True)

    info = json.loads(gh(["release", "view", args.tag, "-R", args.dist, "--json", "isDraft"], dist=True).stdout)
    if info.get("isDraft"):
        raise DistError("Release 가 아직 draft")
    return {
        "ok": True, "tag": args.tag, "dist": args.dist, "assets": len(files) + 1, "latest": latest,
        "staging_sha": staging_sha,
    }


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
    if not is_highest(args.tag, tags):  # 더 높은 판이 있으면 main 도 옮기지 않는다
        return {"ok": True, "tag": args.tag, "dist": args.dist, "action": "skipped", "promoted": ""}
    gh(["release", "edit", args.tag, "-R", args.dist, "--latest"], dist=True)
    promoted = ""
    if args.promote:
        work = Path(tempfile.mkdtemp(prefix="publish-dist-"))
        body = {"sha": args.promote, "force": False}  # fast-forward 만(아니면 GitHub 이 422 로 거부)
        api_ok("PATCH", f"repos/{args.dist}/git/refs/heads/{MAIN_BRANCH}", body, work=work)
        promoted = args.promote
    return {"ok": True, "tag": args.tag, "dist": args.dist, "action": "marked", "promoted": promoted}


def release_tag(value: str) -> str:
    if not tag_key(value):
        raise argparse.ArgumentTypeError(f"정식판 태그(vX.Y.Z)만 허용: {value}")
    return value


def repo_name(value: str) -> str:
    if not REPO_RE.match(value):
        raise argparse.ArgumentTypeError(f"owner/repo 형식이 아님: {value}")
    return value


def branch_file(value: str) -> tuple[str, str]:
    """`<첨부>[=<브랜치 경로>]` → (첨부 이름, 브랜치 경로). 경로는 저장소 상대, `..`·`.github/` 아래 금지."""
    name, sep, path = value.partition("=")
    if not sep:
        path = name
    if not name or "/" in name or "\\" in name or name in (".", "..", SUMS_NAME):
        raise argparse.ArgumentTypeError(f"첨부 이름은 파일 이름 하나(SHA256SUMS 제외): {value!r}")
    parts = path.split("/")
    if "\\" in path or any(part in ("", ".", "..") for part in parts):
        raise argparse.ArgumentTypeError(f"브랜치 경로는 저장소 상대 경로(절대 경로·`..`·빈 구간 금지): {value!r}")
    if parts[0].lower() == ".github":
        raise argparse.ArgumentTypeError(f"브랜치 경로가 .github/ 아래: {value!r}")
    return name, path


def sha_or_empty(value: str) -> str:
    if value and not SHA_RE.match(value):
        raise argparse.ArgumentTypeError(f"40자 커밋 sha 또는 빈 값만 허용: {value}")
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
    pub.add_argument(
        "--branch-files", action="append", type=branch_file, metavar="첨부[=경로]",
        help="staging 브랜치에 한 커밋으로 쓸 소스 첨부(경로 생략 시 같은 이름). 여러 번 가능. expect 밖 첨부는 브랜치 전용",
    )
    pub.set_defaults(func=publish)
    mark = sub.add_parser("mark-latest", help="가장 높은 정식판일 때만 latest 로 표시")
    mark.add_argument("--dist", type=repo_name, required=True)
    mark.add_argument("--tag", type=release_tag, required=True)
    mark.add_argument(
        "--promote", type=sha_or_empty, default="", metavar="STAGING_SHA",
        help="latest 표시 뒤 main 을 이 커밋으로 fast-forward(빈 값이면 생략)",
    )
    mark.set_defaults(func=mark_latest)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    targets = [path for _, path in getattr(args, "branch_files", None) or []]
    if len(targets) != len(set(targets)):
        parser.error(f"--branch-files 브랜치 경로 중복: {sorted(t for t in set(targets) if targets.count(t) > 1)}")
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
