#!/usr/bin/env python3
"""정식판을 낼 커밋의 개발판(main 빌드)을 다시 쓸 수 있는지 판정, wheel·이미지 고정.

- `wait`: 같은 커밋의 개발판 실행이 돌고 있으면 끝나길 기다림(상한 초과면 재사용 안 함).
- `check`: 개발판 Release 의 커밋(40자)·플랫폼별 wheel, 이미지의 플랫폼·커밋 라벨·판 라벨을 확인하고 wheel 을 받음.
  개발판은 시험을 통과해야만 올라가므로 있다는 것이 통과 증거.
어느 하나라도 없거나 조회에 실패하면 오류가 아니라 `reuse=false` 와 이유를 내고 성공(전체 빌드로 진행).

인증: 환경 변수 GH_TOKEN(gh), 이미지는 docker 로그인. 저장소는 GITHUB_REPOSITORY.
예: python3 reuse_check.py wait --run-id 1 --sha <40자> --branch main --limit-minutes 45
    CONFIG='{...}' python3 reuse_check.py check --sha <40자> --label 0.3.1.dev1-gabc1234 --version 0.3.1.dev1 --out reuse
종료 코드: 0 판정 끝(재사용 여부는 출력), 2 사용법 오류.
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
import time
from collections.abc import Callable
from pathlib import Path

POLL_SECONDS = 30
# 부르는 job 의 제한 시간(120분)보다 짧아야 전체 빌드로 넘어갈 수 있음
MAX_WAIT_MINUTES = 110
# 조회가 이만큼 잇달아 실패하면 기다리기를 그만둠
MAX_FAILURES = 3
REVISION = "org.opencontainers.image.revision"
VERSION = "org.opencontainers.image.version"

Runner = Callable[[list[str]], str]
sleep = time.sleep
clock = time.monotonic


class NotReusable(Exception):
    """재사용하지 않는 이유."""


def run_command(args: list[str]) -> str:
    """외부 명령의 stdout. 실패하면 NotReusable(전체 빌드로 진행)."""
    try:
        done = subprocess.run(
            args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise NotReusable(f"{args[0]} 실행 실패: {exc}") from exc
    if done.returncode != 0:
        detail = (done.stderr.strip() or done.stdout.strip()).splitlines()
        raise NotReusable(f"{' '.join(args[:4])} 실패: {detail[-1] if detail else done.returncode}")
    return done.stdout


def parse_json(text: str, what: str) -> dict:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise NotReusable(f"{what} 응답이 JSON 이 아님: {exc}") from exc
    if not isinstance(data, dict):
        raise NotReusable(f"{what} 응답 형식 오류")
    return data


def gh_json(run: Runner, path: str) -> dict:
    return parse_json(run(["gh", "api", path]), path)


# --- wait ---


def wait_for_dev(run: Runner, repo: str, run_id: str, sha: str, branch: str, limit: float) -> str:
    """같은 워크플로·같은 커밋의 push 실행이 모두 끝날 때까지 대기. 결과 설명을 돌려줌."""
    workflow = gh_json(run, f"repos/{repo}/actions/runs/{run_id}")["workflow_id"]
    url = f"repos/{repo}/actions/workflows/{workflow}/runs?event=push&branch={branch}&head_sha={sha}&per_page=20"
    start, failures = clock(), 0
    while True:
        try:
            runs = gh_json(run, url).get("workflow_runs", [])
            failures = 0
        except NotReusable:
            failures += 1
            if failures >= MAX_FAILURES:
                raise
            runs = None
        if runs is not None:
            active = [r for r in runs if r.get("status") != "completed"]
            if not active:
                return "기다릴 개발판 실행 없음" if not runs else f"개발판 실행 끝남({runs[0].get('conclusion')})"
            print(f"개발판 실행 대기: {active[0].get('id')} {active[0].get('status')}", file=sys.stderr, flush=True)
        if clock() - start + POLL_SECONDS > limit:
            raise NotReusable(f"개발판 실행이 {limit / 60:g}분 안에 끝나지 않음")
        sleep(POLL_SECONDS)


# --- check ---


def check_release(run: Runner, repo: str, sha: str, label: str) -> list[dict]:
    """개발판 Release 의 첨부 목록. 태그가 가리키는 커밋이 40자까지 같아야 함."""
    release = gh_json(run, f"repos/{repo}/releases/tags/{label}")
    if release.get("draft") or not release.get("prerelease"):
        raise NotReusable(f"{label} 이 개발판(프리릴리스) Release 가 아님")
    commit = gh_json(run, f"repos/{repo}/commits/refs/tags/{label}").get("sha")
    if commit != sha:
        raise NotReusable(f"개발판 {label} 의 커밋이 다름: {commit}")
    return [a for a in release.get("assets", []) if a.get("state") == "uploaded"]


def pick_wheels(assets: list[dict], config: dict, version: str) -> dict[str, dict]:
    """아티팩트 이름 → 첨부. 플랫폼마다 정확히 하나."""
    picked = {}
    for artifact, tag in config["wheel_tags"].items():
        pattern = f"{config['dist_name']}-{version}-*-{tag}.whl"
        found = [a for a in assets if fnmatch.fnmatchcase(a["name"], pattern)]
        if len(found) != 1:
            raise NotReusable(f"개발판 Release 의 {pattern} 이 {len(found)}개(기대 1개)")
        picked[artifact] = found[0]
    return picked


def download_wheels(run: Runner, repo: str, label: str, wheels: dict[str, dict], out: Path) -> None:
    for artifact, asset in wheels.items():
        folder = out / artifact
        folder.mkdir(parents=True, exist_ok=True)
        run(["gh", "release", "download", label, "--repo", repo, "--pattern", asset["name"], "--dir", str(folder), "--clobber"])
        target = folder / asset["name"]
        if not target.is_file():
            raise NotReusable(f"개발판 wheel 을 받지 못함: {asset['name']}")
        want = asset.get("digest") or ""
        got = f"sha256:{hashlib.sha256(target.read_bytes()).hexdigest()}"
        if want.startswith("sha256:") and want != got:
            raise NotReusable(f"받은 wheel 의 해시가 다름: {asset['name']}")


def inspect(run: Runner, ref: str, field: str) -> dict:
    return parse_json(
        run(["docker", "buildx", "imagetools", "inspect", ref, "--format", f"{{{{json .{field}}}}}"]), f"이미지 {ref}"
    )


def image_config(run: Runner, ref: str) -> dict:
    """digest 하나의 이미지 설정. buildx 판에 따라 플랫폼을 키로 한 번 더 감싸기도 함."""
    data = inspect(run, ref, "Image")
    if "architecture" not in data and len(data) == 1:
        data = next(iter(data.values()))
    return data


def check_image(run: Runner, config: dict, sha: str, label: str, version: str) -> dict[str, str]:
    """플랫폼 → digest. 플랫폼 목록과 커밋·판 라벨이 모두 맞아야 함."""
    image = config["image"]
    manifest = inspect(run, f"{image}:{label}", "Manifest")
    digests = [m["digest"] for m in manifest.get("manifests") or []] or [manifest["digest"]]
    found: dict[str, str] = {}
    for digest in digests:
        data = image_config(run, f"{image}@{digest}")
        labels = (data.get("config") or {}).get("Labels") or {}
        for key, want in ((REVISION, sha), (VERSION, version)):
            if labels.get(key) != want:
                raise NotReusable(f"개발판 이미지의 라벨 {key} 이 다름: {labels.get(key)}")
        found[f"{data.get('os')}/{data.get('architecture')}"] = digest
    want_platforms = config["image_platforms"].split(",")
    if sorted(found) != sorted(want_platforms) or len(digests) != len(found):
        raise NotReusable(f"개발판 이미지의 플랫폼이 다름: {sorted(found)}(기대 {want_platforms})")
    return {p: found[p] for p in want_platforms}


# --- 입구 ---


def wait_minutes(text: str) -> float:
    value = float(text)
    if not 0 <= value <= MAX_WAIT_MINUTES:
        raise argparse.ArgumentTypeError(f"0~{MAX_WAIT_MINUTES} 분이어야 함: {text}")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--sha", required=True, help="정식판을 낼 커밋(40자)")
    common.add_argument("--github-output", type=Path, help="`<이름>=<값>` 을 덧붙일 파일")
    common.add_argument("--summary", type=Path, help="실행 요약을 덧붙일 파일")
    sub = parser.add_subparsers(dest="command", required=True)
    wait = sub.add_parser("wait", parents=[common], help="같은 커밋의 개발판 실행이 끝나길 대기")
    wait.add_argument("--run-id", required=True, help="지금 실행 id(같은 워크플로를 찾는 데 씀)")
    wait.add_argument("--branch", required=True, help="개발판을 만드는 기본 브랜치")
    wait.add_argument("--limit-minutes", type=wait_minutes, default=45, help="기다릴 상한(분, 기본 45, 최대 110)")
    check = sub.add_parser("check", parents=[common], help="개발판 확인·wheel 받기(환경 변수 CONFIG 필요)")
    check.add_argument("--label", required=True, help="개발판 표기(X.Y.Z.devN-g<sha7>)")
    check.add_argument("--version", required=True, help="개발판 판(X.Y.Z.devN)")
    check.add_argument("--out", type=Path, required=True, help="wheel 을 아티팩트 이름별 폴더로 받을 곳")
    return parser


def main(argv: list[str] | None = None, run: Runner = run_command) -> int:
    args = build_parser().parse_args(argv)
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if not re.fullmatch(r"[0-9a-f]{40}", args.sha) or not repo:
        print("--sha 는 40자 커밋, 환경 변수 GITHUB_REPOSITORY 필요", file=sys.stderr)
        return 2
    result = {"reuse": "true", "reason": "", "image_sources": "{}"}
    try:
        if args.command == "wait":
            result["reason"] = wait_for_dev(run, repo, args.run_id, args.sha, args.branch, args.limit_minutes * 60)
        else:
            config = json.loads(os.environ["CONFIG"])
            wheels = pick_wheels(check_release(run, repo, args.sha, args.label), config, args.version)
            sources = check_image(run, config, args.sha, args.label, args.version) if config["image"] else {}
            download_wheels(run, repo, args.label, wheels, args.out)
            result |= {"reason": f"main 빌드 {args.label} 재사용", "image_sources": json.dumps(sources)}
    except NotReusable as exc:
        result |= {"reuse": "false", "reason": " ".join(str(exc).split())}
    except KeyError as exc:
        result |= {"reuse": "false", "reason": f"응답·설정에 항목 없음: {exc}"}
    if args.github_output:
        with args.github_output.open("a", encoding="utf-8") as out:
            out.writelines(f"{key}={value}\n" for key, value in result.items())
    if args.summary and (result["reuse"] == "false" or args.command == "check"):
        line = result["reason"] if result["reuse"] == "true" else f"전체 빌드로 진행: {result['reason']}"
        with args.summary.open("a", encoding="utf-8") as out:
            out.write(f"- {line}\n")
    print(json.dumps(result, ensure_ascii=False))
    return 0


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
