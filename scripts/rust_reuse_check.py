#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Rust 정식판 승격 시 동일 커밋 개발판 아카이브·이미지 검증·바이너리 추출.

재빌드를 막기 위해 개발판 Release 의 커밋(40자)·플랫폼별 아카이브 SHA256·이미지 라벨을 검증하고,
아카이브에서 실행 바이너리를 아티팩트 폴더(`bin-Linux`, `bin-Linux-arm64`, `bin-Windows`)로 풀음.
개발판이 없거나 불일치하면 종료 코드 1로 즉시 중단.

인증: 환경 변수 GH_TOKEN(gh), 이미지는 docker 로그인. 저장소는 GITHUB_REPOSITORY.
예: CONFIG='{...}' python3 rust_reuse_check.py check --sha <40자> --label v0.2.0.dev3-gabc1234 --out reuse
종료 코드: 0 성공, 1 개발판 미존재·불일치, 2 사용법 오류.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tarfile
import zipfile
from collections.abc import Callable
from pathlib import Path

REVISION = "org.opencontainers.image.revision"
VERSION = "org.opencontainers.image.version"

Runner = Callable[[list[str]], str]


class NotReusable(Exception):
    """재사용 불가 사유."""


def run_command(args: list[str]) -> str:
    """외부 명령 stdout. 실패 시 NotReusable."""
    try:
        done = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise NotReusable(f"{args[0]} 실행 실패: {exc}") from exc
    if done.returncode != 0:
        detail = (done.stderr.strip() or done.stdout.strip()).splitlines()
        raise NotReusable(
            f"{' '.join(args[:4])} 실패: {detail[-1] if detail else done.returncode}"
        )
    return done.stdout


def parse_json(text: str, what: str) -> dict:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise NotReusable(f"{what} 응답 JSON 파싱 실패: {exc}") from exc
    if not isinstance(data, dict):
        raise NotReusable(f"{what} 응답 형식 오류")
    return data


def gh_json(run: Runner, path: str) -> dict:
    return parse_json(run(["gh", "api", path]), path)


def check_release(run: Runner, repo: str, sha: str, label: str) -> list[dict]:
    """개발판 Release 첨부 목록. 태그 커밋이 40자 SHA 와 같아야 함."""
    release = gh_json(run, f"repos/{repo}/releases/tags/{label}")
    if release.get("draft") or not release.get("prerelease"):
        raise NotReusable(f"{label} 개발판(프리릴리스) Release 아님")
    commit = gh_json(run, f"repos/{repo}/commits/refs/tags/{label}").get("sha")
    if commit != sha:
        raise NotReusable(f"개발판 {label} 커밋 불일치: {commit}")
    return [a for a in release.get("assets", []) if a.get("state") == "uploaded"]


def pick_archives(assets: list[dict], config: dict, label: str) -> dict[str, dict]:
    """아티팩트 이름 → 첨부. 플랫폼마다 정확히 1개."""
    binary = config["binary"]
    picked: dict[str, dict] = {}
    for artifact, suffix in config["archive_tags"].items():
        expected = f"{binary}-{label}-{suffix}"
        found = [a for a in assets if a.get("name") == expected]
        if len(found) != 1:
            raise NotReusable(
                f"개발판 Release 아카이브 {expected} 개수 {len(found)}개(기대 1개)"
            )
        picked[artifact] = found[0]
    return picked


def _safe_member_name(name: str) -> str:
    pure = Path(name)
    if pure.is_absolute() or ".." in pure.parts:
        raise NotReusable(f"안전하지 않은 아카이브 경로: {name}")
    return pure.name


def extract_binary(
    archive: Path, dest_dir: Path, binary: str, is_windows: bool
) -> Path:
    """tar.gz 또는 zip 아카이브에서 실행 바이너리 단일 파일 추출."""
    want_name = f"{binary}.exe" if is_windows else binary
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / want_name

    if archive.name.endswith(".tar.gz"):
        with tarfile.open(archive, "r:gz") as tf:
            members = [
                m
                for m in tf.getmembers()
                if m.isfile() and _safe_member_name(m.name) == want_name
            ]
            if len(members) != 1:
                raise NotReusable(
                    f"아카이브 {archive.name} 내 {want_name} 개수 {len(members)}개(기대 1개)"
                )
            extracted = tf.extractfile(members[0])
            if extracted is None:
                raise NotReusable(f"아카이브 {archive.name} 내 {want_name} 추출 실패")
            target.write_bytes(extracted.read())
        mode = target.stat().st_mode
        target.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        return target

    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as zf:
            names = [
                n
                for n in zf.namelist()
                if not n.endswith("/") and _safe_member_name(n) == want_name
            ]
            if len(names) != 1:
                raise NotReusable(
                    f"아카이브 {archive.name} 내 {want_name} 개수 {len(names)}개(기대 1개)"
                )
            target.write_bytes(zf.read(names[0]))
        return target

    raise NotReusable(f"지원하지 않는 아카이브 형식: {archive.name}")


def download_and_extract(
    run: Runner,
    repo: str,
    label: str,
    archives: dict[str, dict],
    binary: str,
    out: Path,
) -> None:
    downloads = out / "_archives"
    downloads.mkdir(parents=True, exist_ok=True)
    for artifact, asset in archives.items():
        name = asset["name"]
        run(
            [
                "gh",
                "release",
                "download",
                label,
                "--repo",
                repo,
                "--pattern",
                name,
                "--dir",
                str(downloads),
                "--clobber",
            ]
        )
        archive_path = downloads / name
        if not archive_path.is_file():
            raise NotReusable(f"개발판 아카이브 내려받기 실패: {name}")
        want = asset.get("digest") or ""
        got = f"sha256:{hashlib.sha256(archive_path.read_bytes()).hexdigest()}"
        if want.startswith("sha256:") and want != got:
            raise NotReusable(f"개발판 아카이브 해시 불일치: {name}")
        extract_binary(
            archive_path, out / artifact, binary, is_windows=name.endswith(".zip")
        )


def inspect(run: Runner, ref: str, field: str) -> dict:
    return parse_json(
        run(
            [
                "docker",
                "buildx",
                "imagetools",
                "inspect",
                ref,
                "--format",
                f"{{{{json .{field}}}}}",
            ]
        ),
        f"이미지 {ref}",
    )


def image_config(run: Runner, ref: str) -> dict:
    data = inspect(run, ref, "Image")
    if "architecture" not in data and len(data) == 1:
        data = next(iter(data.values()))
    return data


def check_image(
    run: Runner, config: dict, sha: str, label: str, accepted_versions: set[str]
) -> dict[str, str]:
    """플랫폼 → digest. 플랫폼 목록·커밋 라벨·판 라벨 일치 확인."""
    image = config["image"]
    manifest = inspect(run, f"{image}:{label}", "Manifest")
    digests = [m["digest"] for m in manifest.get("manifests") or []] or [
        manifest["digest"]
    ]
    found: dict[str, str] = {}
    for digest in digests:
        data = image_config(run, f"{image}@{digest}")
        labels = (data.get("config") or {}).get("Labels") or {}
        if labels.get(REVISION) != sha:
            raise NotReusable(
                f"개발판 이미지 라벨 {REVISION} 불일치: {labels.get(REVISION)}"
            )
        if labels.get(VERSION) not in accepted_versions:
            raise NotReusable(
                f"개발판 이미지 라벨 {VERSION} 불일치: {labels.get(VERSION)}(기대 {sorted(accepted_versions)})"
            )
        found[f"{data.get('os')}/{data.get('architecture')}"] = digest
    want_platforms = config["image_platforms"].split(",")
    if sorted(found) != sorted(want_platforms) or len(digests) != len(found):
        raise NotReusable(
            f"개발판 이미지 플랫폼 불일치: {sorted(found)}(기대 {want_platforms})"
        )
    return {p: found[p] for p in want_platforms}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser(
        "check",
        help="개발판 아카이브·이미지 확인 및 바이너리 추출(환경 변수 CONFIG 필요)",
    )
    check.add_argument("--sha", required=True, help="정식판을 낼 커밋(40자)")
    check.add_argument(
        "--label", required=True, help="개발판 태그(vX.Y.Z.devN-g<sha7>)"
    )
    check.add_argument(
        "--version", default="", help="허용할 이미지 판 라벨(예: X.Y.Z-dev.N+g<sha7>)"
    )
    check.add_argument("--out", type=Path, required=True, help="추출 폴더")
    check.add_argument("--github-output", type=Path, help="`<이름>=<값>` 덧붙일 파일")
    check.add_argument("--summary", type=Path, help="요약 덧붙일 파일")
    return parser


def main(argv: list[str] | None = None, run: Runner = run_command) -> int:
    args = build_parser().parse_args(argv)
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if not re.fullmatch(r"[0-9a-f]{40}", args.sha) or not repo:
        print("--sha 는 40자 커밋, 환경 변수 GITHUB_REPOSITORY 필요", file=sys.stderr)
        return 2
    result = {"reuse": "true", "reason": "", "image_sources": "{}"}
    exit_code = 0
    try:
        config = json.loads(os.environ["CONFIG"])
        archives = pick_archives(
            check_release(run, repo, args.sha, args.label), config, args.label
        )
        accepted = {v for v in (args.label, args.version) if v}
        sources = (
            check_image(run, config, args.sha, args.label, accepted)
            if config.get("image")
            else {}
        )
        download_and_extract(
            run, repo, args.label, archives, config["binary"], args.out
        )
        result |= {
            "reason": f"main 개발판 {args.label} 재사용",
            "image_sources": json.dumps(sources),
        }
    except NotReusable as exc:
        detail = " ".join(str(exc).split())
        reason = (
            f"개발판({args.label}) 확인 실패({detail}) — "
            "개발판 실행 완료 여부 확인. 전체 빌드 필요 시 force_full_build=true 또는 vX.Y.Z 태그 push 사용"
        )
        result |= {"reuse": "false", "reason": reason}
        exit_code = 1
    except KeyError as exc:
        reason = f"응답·설정 항목 누락: {exc}"
        result |= {"reuse": "false", "reason": reason}
        exit_code = 1
    if exit_code != 0:
        print(f"::error title=rust-reuse-check::{result['reason']}", file=sys.stderr)
    if args.github_output:
        with args.github_output.open("a", encoding="utf-8") as out:
            out.writelines(f"{key}={value}\n" for key, value in result.items())
    if args.summary:
        line = result["reason"] if exit_code == 0 else f"승격 중단: {result['reason']}"
        with args.summary.open("a", encoding="utf-8") as out:
            out.write(f"- {line}\n")
    print(json.dumps(result, ensure_ascii=False))
    return exit_code


def _utf8_streams() -> None:
    """표준 스트림 UTF-8 고정(한글 Windows cp949 깨짐 방지)."""
    os.environ["PYTHONIOENCODING"] = "utf-8"
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


if __name__ == "__main__":
    _utf8_streams()
    sys.exit(main())
