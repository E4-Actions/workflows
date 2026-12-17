#!/usr/bin/env python3
"""플랫폼별 오프라인 설치 번들(.zip) 생성 스크립트(표준 라이브러리만 사용).

컴파일된 앱 wheel, 의존 dist wheel, PyPI 의존 wheel, 설치/제거 스크립트를 모아
`<dist_name>-<tag>-<platform>-offline.zip` 을 만들고 내부 SHA256SUMS 를 생성한다.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

PLATFORM_SPECS: dict[str, dict[str, object]] = {
    "windows": {
        "wheel_glob": "*-win_amd64.whl",
        "pip_platforms": ["win_amd64"],
        "exclude_suffixes": (".sh",),
    },
    "linux-x86_64": {
        "wheel_glob": "*-manylinux*_x86_64.whl",
        "pip_platforms": ["manylinux_2_28_x86_64", "manylinux_2_17_x86_64", "manylinux2014_x86_64"],
        "exclude_suffixes": (".ps1",),
    },
    "linux-arm64": {
        "wheel_glob": "*-manylinux*_aarch64.whl",
        "pip_platforms": ["manylinux_2_28_aarch64", "manylinux_2_17_aarch64", "manylinux2014_aarch64"],
        "exclude_suffixes": (".ps1",),
    },
}

GIT_DEP_RE = re.compile(r"(?:^|\s)(?:git\+|https?://|file://)")


class BundleError(Exception):
    """오프라인 번들 생성 실패."""


def sha256_file(path: Path) -> str:
    """파일의 SHA-256 16진수 해시를 계산한다."""
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def filter_requirements(raw_lines: list[str]) -> list[str]:
    """`uv export` 출력에서 주석·빈 줄·직접 git/url 의존성 줄을 제거한다."""
    cleaned: list[str] = []
    for raw in raw_lines:
        line = raw.strip()
        if not line or line.startswith(("#", "-e ")):
            continue
        if " @ " in line or GIT_DEP_RE.search(line):
            continue
        cleaned.append(line)
    return cleaned


def export_requirements(repo: Path) -> list[str]:
    """`uv export` 로 프로젝트의 잠긴 PyPI 의존성 목록을 추출한다."""
    lock_file = repo / "uv.lock"
    if not lock_file.is_file():
        return []
    cmd = [
        "uv",
        "export",
        "--frozen",
        "--no-dev",
        "--no-emit-project",
        "--no-hashes",
        "--no-annotate",
    ]
    res = subprocess.run(cmd, cwd=repo, capture_output=True, text=True, check=False, timeout=120)
    if res.returncode != 0:
        raise BundleError(f"uv export 실패: {res.stderr.strip()}")
    return filter_requirements(res.stdout.splitlines())


def match_platform_wheels(directory: Path, wheel_glob: str, prefix: str = "") -> list[Path]:
    """폴더에서 플랫폼 glob(또는 any wheel)에 맞는 wheel 목록을 반환한다."""
    if not directory.is_dir():
        return []
    matched: list[Path] = []
    for p in sorted(directory.glob("*.whl")):
        if prefix and not p.name.startswith(prefix):
            continue
        if fnmatch.fnmatchcase(p.name, wheel_glob) or fnmatch.fnmatchcase(p.name, "*-none-any.whl"):
            matched.append(p)
    return matched


def check_no_app_py_leak(app_wheels: list[Path]) -> None:
    """앱 컴파일 wheel 내부에 .py 소스 파일이 포함되지 않았는지 확인한다."""
    leaks: list[str] = []
    for whl in app_wheels:
        with zipfile.ZipFile(whl) as zf:
            for member in zf.namelist():
                if member.endswith(".py"):
                    leaks.append(f"{whl.name}:{member}")
    if leaks:
        raise BundleError(f"앱 wheel 에 .py 소스가 포함됨: {', '.join(leaks[:5])}")


def download_pypi_wheels(
    reqs: list[str],
    dest: Path,
    *,
    python_version: str,
    pip_platforms: list[str],
    find_links: list[Path],
) -> None:
    """대상 플랫폼용 PyPI 바이너리 wheel 을 pip download 로 내려받는다."""
    if not reqs:
        return
    req_file = dest.parent / "reqs.txt"
    req_file.write_text("\n".join(reqs) + "\n", encoding="utf-8")
    cmd = [
        "uv",
        "run",
        "--no-project",
        "--with",
        "pip",
        "python",
        "-m",
        "pip",
        "download",
        "--only-binary=:all:",
        "--python-version",
        python_version,
        "--dest",
        str(dest),
    ]
    for plat in pip_platforms:
        cmd.extend(["--platform", plat])
    for fl in find_links:
        if fl.is_dir():
            cmd.extend(["--find-links", str(fl)])
    cmd.extend(["-r", str(req_file)])
    res = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=300)
    if res.returncode != 0:
        raise BundleError(f"의존 wheel 다운로드 실패({pip_platforms[0]}): {res.stderr.strip() or res.stdout.strip()}")


def write_sha256sums(stage_dir: Path) -> Path:
    """스테이지 디렉터리 안의 모든 파일에 대한 SHA256SUMS 를 만든다."""
    sums_path = stage_dir / "SHA256SUMS"
    lines: list[str] = []
    for path in sorted(stage_dir.rglob("*")):
        if not path.is_file() or path == sums_path:
            continue
        rel = path.relative_to(stage_dir).as_posix()
        lines.append(f"{sha256_file(path)}  {rel}")
    sums_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return sums_path


def create_platform_zip(
    *,
    platform: str,
    dist_name: str,
    tag: str,
    python_version: str,
    wheels_dir: Path,
    assets_dir: Path,
    deps_dir: Path | None,
    reqs: list[str],
    out_dir: Path,
    downloader=download_pypi_wheels,
) -> Path:
    """단일 플랫폼용 오프라인 설치 .zip 을 생성한다."""
    spec = PLATFORM_SPECS[platform]
    wheel_glob = str(spec["wheel_glob"])
    pip_platforms = list(spec["pip_platforms"])  # type: ignore[arg-type]
    exclude_suffixes = tuple(spec["exclude_suffixes"])  # type: ignore[arg-type]

    app_wheels = match_platform_wheels(wheels_dir, wheel_glob, prefix=f"{dist_name}-")
    if not app_wheels:
        raise BundleError(f"플랫폼 {platform} 용 앱 wheel({dist_name}-* / {wheel_glob}) 없음: {wheels_dir}")
    check_no_app_py_leak(app_wheels)

    with tempfile.TemporaryDirectory(prefix=f"offline-{platform}-") as tmp:
        stage = Path(tmp) / "stage"
        stage_wheels = stage / "wheels"
        stage_wheels.mkdir(parents=True, exist_ok=True)

        for whl in app_wheels:
            shutil.copy2(whl, stage_wheels / whl.name)

        find_links: list[Path] = []
        if deps_dir and deps_dir.is_dir():
            for dep_whl in match_platform_wheels(deps_dir, wheel_glob):
                shutil.copy2(dep_whl, stage_wheels / dep_whl.name)
            find_links.append(stage_wheels)

        if reqs:
            downloader(
                reqs,
                stage_wheels,
                python_version=python_version,
                pip_platforms=pip_platforms,
                find_links=find_links,
            )

        if assets_dir.is_dir():
            for item in sorted(assets_dir.iterdir()):
                if not item.is_file():
                    continue
                if item.name == "SHA256SUMS" or item.name.endswith("-offline.zip"):
                    continue
                if item.name.endswith(exclude_suffixes):
                    continue
                if item.name.endswith(".py") and item.name != "download.py":
                    continue
                shutil.copy2(item, stage / item.name)

        write_sha256sums(stage)
        out_dir.mkdir(parents=True, exist_ok=True)
        zip_path = out_dir / f"{dist_name}-{tag}-{platform}-offline.zip"
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for file_path in sorted(stage.rglob("*")):
                if file_path.is_file():
                    zf.write(file_path, arcname=file_path.relative_to(stage).as_posix())
        return zip_path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", type=Path, default=Path("."), help="프로그램 저장소 경로")
    parser.add_argument("--dist-name", required=True, help="패키지 배포 이름(예: occupancy_processor)")
    parser.add_argument("--tag", required=True, help="릴리스 태그(예: v0.1.0)")
    parser.add_argument("--python-version", default="3.15", help="대상 Python 버전(기본 3.15)")
    parser.add_argument("--wheels-dir", type=Path, required=True, help="빌드된 앱 wheel 폴더")
    parser.add_argument("--assets-dir", type=Path, required=True, help="설치 스크립트 등 첨부 폴더")
    parser.add_argument("--deps-dir", type=Path, default=None, help="비공개 의존 dist wheel 폴더(선택)")
    parser.add_argument(
        "--platforms",
        default="windows,linux-x86_64,linux-arm64",
        help="쉼표 구분 대상 플랫폼 목록",
    )
    parser.add_argument("--out-dir", type=Path, default=None, help="출력 폴더(기본 --assets-dir)")
    parser.add_argument("--dry-run", action="store_true", help="실제 생성 없이 대상만 출력")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    platforms = [p.strip() for p in args.platforms.split(",") if p.strip()]
    unknown = [p for p in platforms if p not in PLATFORM_SPECS]
    if unknown:
        print(f"지원하지 않는 플랫폼: {unknown}", file=sys.stderr)
        return 2
    out_dir = args.out_dir or args.assets_dir
    if args.dry_run:
        print(json.dumps({"ok": True, "dry_run": True, "platforms": platforms, "out_dir": str(out_dir)}))
        return 0
    try:
        reqs = export_requirements(args.repo)
        created = [
            str(
                create_platform_zip(
                    platform=plat,
                    dist_name=args.dist_name,
                    tag=args.tag,
                    python_version=args.python_version,
                    wheels_dir=args.wheels_dir,
                    assets_dir=args.assets_dir,
                    deps_dir=args.deps_dir,
                    reqs=reqs,
                    out_dir=out_dir,
                )
            )
            for plat in platforms
        ]
    except BundleError as exc:
        print(f"오프라인 번들 생성 실패: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({"ok": True, "bundles": created}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
