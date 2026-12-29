#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Cargo 판 번호 변환·동기화 도구.

`actions/version` 의 판 표기를 Cargo SemVer(`MAJOR.MINOR.PATCH[-PRE][+BUILD]`)로 바꾸고,
`Cargo.toml` 의 `[workspace.package]` 또는 `[package]` 절 `version` 항목만 안전하게 교체.

예:
  uv run --script rust_version.py semver --channel dev --label 0.2.0.dev3-gabc1234
  uv run --script rust_version.py sync --manifest Cargo.toml --version 0.2.0
종료 코드: 0 성공, 1 변환·파일 오류, 2 사용법 오류.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from pathlib import Path

RELEASE_RE = re.compile(r"^v?(\d+\.\d+\.\d+)$")
DEV_LABEL_RE = re.compile(r"^v?(\d+\.\d+\.\d+)\.dev(\d+)-g([0-9a-f]+)$")
SEMVER_RE = re.compile(
    r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)
SECTION_RE = re.compile(r"^\s*\[([^\[\]]+)\]\s*(?:#.*)?$")
VERSION_LINE_RE = re.compile(r'^(\s*version\s*=\s*")([^"]*)(".*)$')
WORKSPACE_REF_RE = re.compile(r"^\s*version\.workspace\s*=\s*true\s*(?:#.*)?$")


class VersionError(Exception):
    """판 변환·동기화 오류."""


def to_cargo_semver(*, channel: str, version: str = "", label: str = "") -> str:
    """`actions/version` 출력 → Cargo 호환 SemVer 문자열."""
    if channel == "release":
        raw = version or label
        match = RELEASE_RE.fullmatch(raw)
        if not match:
            raise VersionError(f"정식판 SemVer 변환 실패: 형식 오류 ({raw})")
        return match.group(1)
    if channel == "dev":
        raw = label or version
        match = DEV_LABEL_RE.fullmatch(raw)
        if not match:
            raise VersionError(f"개발판 SemVer 변환 실패: 형식 오류 ({raw})")
        base, count, sha = match.groups()
        return f"{base}-dev.{count}+g{sha}"
    raise VersionError(f"채널 오류: {channel}(가능: dev, release)")


def _find_target_line(lines: list[str], section_name: str) -> int | None:
    """지정 TOML 절 내부의 리터럴 `version = "..."` 줄 인덱스."""
    in_section = False
    for idx, line in enumerate(lines):
        header = SECTION_RE.match(line)
        if header:
            in_section = header.group(1).strip() == section_name
            continue
        if not in_section:
            continue
        if WORKSPACE_REF_RE.match(line):
            return None
        if VERSION_LINE_RE.match(line):
            return idx
    return None


def replace_manifest_version(text: str, new_version: str) -> tuple[str, str]:
    """`Cargo.toml` 본문에서 대상 절의 version 만 교체 → (새 본문, 갱신 절 이름)."""
    if not SEMVER_RE.fullmatch(new_version):
        raise VersionError(f"Cargo SemVer 형식 오류: {new_version}")
    lines = text.splitlines(keepends=True)
    for section in ("workspace.package", "package"):
        idx = _find_target_line(lines, section)
        if idx is None:
            continue
        raw = lines[idx]
        ending = (
            "\r\n" if raw.endswith("\r\n") else ("\n" if raw.endswith("\n") else "")
        )
        body = raw[: len(raw) - len(ending)]
        match = VERSION_LINE_RE.match(body)
        if match is None:
            continue
        lines[idx] = f"{match.group(1)}{new_version}{match.group(3)}{ending}"
        return "".join(lines), section
    raise VersionError(
        "Cargo.toml 갱신 실패: [workspace.package] 또는 [package] 절에 리터럴 version 항목 없음"
    )


def sync_manifest(
    manifest: Path, new_version: str, *, dry_run: bool = False
) -> dict[str, object]:
    """`Cargo.toml` 파일의 판 번호 원자적 갱신."""
    if not manifest.is_file():
        raise VersionError(f"Cargo.toml 없음: {manifest}")
    original = manifest.read_text(encoding="utf-8")
    updated, section = replace_manifest_version(original, new_version)
    changed = updated != original
    if changed and not dry_run:
        fd, tmp_name = tempfile.mkstemp(
            dir=manifest.parent, prefix=".cargo-ver-", suffix=".tmp"
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
                handle.write(updated)
            os.replace(tmp_path, manifest)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
    return {
        "ok": True,
        "manifest": str(manifest),
        "section": section,
        "version": new_version,
        "changed": changed,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)

    semver = sub.add_parser("semver", help="actions/version 표기 → Cargo SemVer 계산")
    semver.add_argument("--channel", choices=["dev", "release"], required=True)
    semver.add_argument("--version", default="", help="정식판 번호(X.Y.Z)")
    semver.add_argument(
        "--label", default="", help="공통 표기(vX.Y.Z.devN-g<sha7> 또는 vX.Y.Z)"
    )
    semver.add_argument(
        "--github-output", type=Path, help="`cargo_version=<값>` 추가 파일"
    )

    sync = sub.add_parser("sync", help="Cargo.toml version 항목 원자적 교체")
    sync.add_argument(
        "--manifest", type=Path, default=Path("Cargo.toml"), help="Cargo.toml 경로"
    )
    sync.add_argument("--version", required=True, help="주입할 Cargo SemVer")
    sync.add_argument(
        "--dry-run", action="store_true", help="파일 변경 없이 계획만 출력"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "semver":
            value = to_cargo_semver(
                channel=args.channel, version=args.version, label=args.label
            )
            if args.github_output:
                with args.github_output.open("a", encoding="utf-8") as handle:
                    handle.write(f"cargo_version={value}\n")
            print(json.dumps({"ok": True, "cargo_version": value}, ensure_ascii=False))
            return 0
        result = sync_manifest(args.manifest, args.version, dry_run=args.dry_run)
    except VersionError as exc:
        print(f"::error title=rust-version::{exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"::error title=rust-version::파일 처리 실패: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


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
