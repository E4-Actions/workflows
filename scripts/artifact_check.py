#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""컴파일(Cython) 배포 산출물 검사: 설치본 폴더(`tree`)와 wheel 폴더(`wheels`).

`tree`: site-packages 같은 폴더에서 패키지 폴더가 확장 모듈(.so·.pyd)로만 이뤄졌는지, 소스·부산물·
docstring·금지 문자열·직접 설치 기록(direct_url.json)·심볼 테이블이 남지 않았는지 본다.
`wheels`: Release 에 올릴 wheel 폴더의 개수·이름·태그·섞여 든 의존 wheel·소스 누출을 본다.
이미지는 `docker cp <컨테이너>:<site-packages> <폴더>` 로 꺼내 `tree` 에 넘긴다.
결과는 stdout 한 줄 JSON(`ok`·`errors`·`warnings`·`skipped`), 오류가 있으면 종료 코드 1.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2

SOURCE_SUFFIXES = (".py", ".c", ".pyc", ".pyi")
BUILD_SUFFIXES = (".pdb", ".lib", ".exp", ".obj", ".o")
EXT_RE = re.compile(r"\.(?:so|pyd)$")
HOME_RE = re.compile(rb"/home/[A-Za-z0-9_.-]+/|[A-Za-z]:\\Users\\[^\\\s]+\\")
MIN_PROBE = 8

# 테스트에서 바꾸는 조회 지점(공유 모듈 속성을 직접 바꾸지 않기 위해)
which = shutil.which
run_process = subprocess.run


def add(bucket: list[dict[str, str]], check: str, message: str, file: str = "") -> None:
    bucket.append({"check": check, "file": file, "message": message})


def docstring_probes(source_dir: Path, skipped: list[dict[str, str]]) -> list[str]:
    """원본 소스의 모듈·클래스·함수 docstring 첫 줄(바이너리 누출 검사용)."""
    probes: set[str] = set()
    for path in sorted(source_dir.rglob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        except (SyntaxError, UnicodeDecodeError, OSError, ValueError):
            add(
                skipped,
                "docstring",
                "소스를 읽거나 파싱하지 못해 docstring 검사 제외",
                path.name,
            )
            continue
        for node in [tree, *ast.walk(tree)]:
            if not isinstance(
                node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
            ):
                continue
            doc = ast.get_docstring(node)
            if doc:
                first = doc.strip().splitlines()[0].strip()
                if len(first) >= MIN_PROBE:
                    probes.add(first)
    return sorted(probes)


def read_symbols(path: Path, errors: list, skipped: list, tools: dict) -> None:
    """ELF 확장 모듈에 .symtab·.debug_ 섹션이 남았는지(readelf 없으면 건너뜀)."""
    with path.open("rb") as handle:
        if handle.read(4) != b"\x7fELF":
            return
    if tools.get("readelf") is None:
        tools["readelf"] = which("readelf") or ""
    if not tools["readelf"]:
        if not any(s["check"] == "symbols" for s in skipped):
            add(skipped, "symbols", "readelf 없음: 심볼 테이블 검사 생략")
        return
    try:
        proc = run_process(
            [tools["readelf"], "-S", "-W", str(path)],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
    except subprocess.TimeoutExpired:
        add(skipped, "symbols", "readelf 시간 초과: 심볼 검사 제외", path.name)
        return
    if re.search(r"\.symtab|\.debug_", proc.stdout):
        add(
            errors,
            "symbols",
            "심볼·디버그 섹션이 남음(strip --strip-unneeded 필요)",
            path.name,
        )


def check_tree(
    root: Path, packages: list[str], forbid: list[str], source: Path | None
) -> dict[str, object]:
    """설치본 폴더 검사."""
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    skipped: list[dict[str, str]] = []
    tools: dict[str, str | None] = {}
    forbidden = [(t, t.encode("utf-8")) for t in forbid if t]
    needles = list(forbidden)
    if (
        source is not None
    ):  # docstring 첫 줄은 바이너리에서만 찾는다(README 와 겹칠 수 있음)
        needles += [(t, t.encode("utf-8")) for t in docstring_probes(source, skipped)]
    counts: dict[str, int] = {}
    for package in packages:
        folder = root / package
        if not folder.is_dir():
            add(errors, "package", f"패키지 폴더 없음: {package}", package)
            continue
        extensions: list[Path] = []
        for path in sorted(folder.rglob("*")):
            if path.is_dir() and path.name == "__pycache__":
                add(
                    errors,
                    "leak",
                    "__pycache__ 남음",
                    path.relative_to(root).as_posix(),
                )
            elif path.is_file():
                shown = path.relative_to(root).as_posix()
                if path.name.endswith(SOURCE_SUFFIXES):
                    add(errors, "leak", "소스·바이트코드·스텁 파일이 남음", shown)
                elif path.name.endswith(BUILD_SUFFIXES):
                    add(errors, "leftover", "빌드 부산물이 남음", shown)
                if EXT_RE.search(path.name):
                    extensions.append(path)
        counts[package] = len(extensions)
        if not extensions:
            add(errors, "extension", f"확장 모듈이 하나도 없음: {package}", package)
        for ext in extensions:
            data = ext.read_bytes()
            for text, raw in needles:
                if raw in data:
                    add(
                        errors,
                        "string",
                        f"금지·docstring 문자열이 바이너리에 남음: {text[:40]}",
                        ext.name,
                    )
            if HOME_RE.search(data):
                add(
                    warnings,
                    "path",
                    "사용자 홈 절대 경로처럼 보이는 문자열이 있음",
                    ext.name,
                )
            read_symbols(ext, errors, skipped, tools)
    check_dist_info(root, packages, forbidden, errors)
    return {
        "ok": not errors,
        "extensions": counts,
        "errors": errors,
        "warnings": warnings,
        "skipped": skipped,
    }


def check_dist_info(root: Path, packages: list[str], needles, errors: list) -> None:
    """dist-info 의 직접 설치 기록·RECORD 의 지운 파일 줄·WHEEL 의 purelib 표시·금지 문자열."""
    for info in sorted(root.glob("*.dist-info")):
        shown = info.name
        if (info / "direct_url.json").exists():
            add(
                errors,
                "dist-info",
                "direct_url.json 남음(설치 출처 주소·커밋 노출)",
                shown,
            )
        record = info / "RECORD"
        if record.exists():
            for line in record.read_text(
                encoding="utf-8", errors="replace"
            ).splitlines():
                name = line.split(",", 1)[0]
                top = name.split("/", 1)[0]
                if (
                    top in packages
                    and name.endswith(SOURCE_SUFFIXES)
                    and not (root / name).exists()
                ):
                    add(errors, "dist-info", f"RECORD 에 지운 소스 줄: {name}", shown)
        wheel = info / "WHEEL"
        if wheel.exists() and any((root / p).is_dir() for p in packages):
            owns = record.exists() and any(
                ln.split(",", 1)[0].split("/", 1)[0] in packages
                for ln in record.read_text(
                    encoding="utf-8", errors="replace"
                ).splitlines()
            )
            if owns and "Root-Is-Purelib: false" not in wheel.read_text(
                encoding="utf-8"
            ):
                add(
                    errors,
                    "dist-info",
                    "확장 모듈 패키지인데 Root-Is-Purelib: false 가 아님",
                    shown,
                )
        for path in info.iterdir():
            if not path.is_file():
                continue
            data = path.read_bytes()
            for text, raw in needles:
                if raw in data:
                    add(
                        errors,
                        "string",
                        f"금지 문자열이 dist-info 에 남음: {text[:40]}",
                        f"{shown}/{path.name}",
                    )


def wheel_tags(name: str) -> list[str]:
    parts = name[: -len(".whl")].split("-")
    return parts[-3:] if len(parts) >= 5 else []


def check_wheels(
    folder: Path,
    expect: int | None,
    python_tag: str | None,
    platform: str | None,
    forbid_name: list[str],
    compiled: bool,
) -> dict[str, object]:
    """wheel 폴더 검사: 개수·의존 wheel 섞임·python 태그·플랫폼·소스 누출."""
    errors: list[dict[str, str]] = []
    wheels = sorted(folder.glob("*.whl"))
    if expect is not None and len(wheels) != expect:
        add(errors, "count", f"wheel 수 {len(wheels)}개(기대 {expect}개)")
    for wheel in wheels:
        name = wheel.name
        for prefix in forbid_name:
            if name.lower().startswith(prefix.lower().replace("-", "_") + "-"):
                add(errors, "mixed", f"내 산출물이 아닌 wheel 이 섞임: {prefix}", name)
        tags = wheel_tags(name)
        if not tags:
            add(errors, "tag", "wheel 이름 형식 오류", name)
            continue
        if python_tag and tags[0] != python_tag:
            add(errors, "tag", f"python 태그 {tags[0]} ≠ {python_tag}", name)
        plat = tags[2]
        if platform == "linux" and "manylinux" not in plat:
            add(errors, "tag", f"manylinux 태그가 아님: {plat}", name)
        if platform == "windows" and plat != "win_amd64":
            add(errors, "tag", f"win_amd64 태그가 아님: {plat}", name)
        if compiled:
            check_wheel_leak(wheel, errors)
    return {"ok": not errors, "wheels": [w.name for w in wheels], "errors": errors}


def check_wheel_leak(wheel: Path, errors: list[dict[str, str]]) -> None:
    """컴파일 wheel 안에 소스가 남았는지(dist-info 밖의 .py·.c·.pyi·.pyc)."""
    try:
        with zipfile.ZipFile(wheel) as zf:
            names = zf.namelist()
    except zipfile.BadZipFile:
        add(errors, "zip", "wheel 을 열 수 없음", wheel.name)
        return
    leaked = [
        n
        for n in names
        if ".dist-info/" not in n and n.endswith(SOURCE_SUFFIXES + BUILD_SUFFIXES)
    ]
    for n in leaked:
        add(errors, "leak", f"소스·부산물이 wheel 안에 있음: {n}", wheel.name)
    if not any(EXT_RE.search(n) for n in names):
        add(errors, "extension", "확장 모듈이 wheel 안에 없음", wheel.name)


def build_parser() -> argparse.ArgumentParser:
    """명령행 인자 정의."""
    parser = argparse.ArgumentParser(
        description="컴파일(Cython) 배포 산출물 검사",
        epilog=(
            "예: uv run --script artifact_check.py tree /opt/venv/lib/python3.15/site-packages "
            "--package my_pkg --forbid example.com/org/private-repo\n"
            "    uv run --script artifact_check.py wheels dist/wheels --expect 1 "
            "--python-tag cp315 --platform linux --compiled\n"
            "종료 코드: 0 통과, 1 오류, 2 사용법 오류"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    tree = sub.add_parser("tree", help="설치본 폴더(site-packages 등) 검사")
    tree.add_argument("root", type=Path, help="패키지 폴더들이 든 폴더")
    tree.add_argument(
        "--package", action="append", required=True, help="검사할 패키지, 반복 가능"
    )
    tree.add_argument(
        "--forbid", action="append", default=[], help="바이너리에 있으면 안 되는 문자열"
    )
    tree.add_argument(
        "--source", type=Path, help="원본 소스 폴더(docstring 첫 줄 누출 검사)"
    )
    wheels = sub.add_parser("wheels", help="wheel 폴더 검사")
    wheels.add_argument("folder", type=Path)
    wheels.add_argument("--expect", type=int, help="기대하는 wheel 수")
    wheels.add_argument("--python-tag", help="기대하는 python 태그(예: cp315)")
    wheels.add_argument(
        "--platform", choices=["linux", "windows"], help="기대하는 플랫폼"
    )
    wheels.add_argument(
        "--forbid-name",
        action="append",
        default=[],
        help="섞이면 안 되는 wheel 이름 접두",
    )
    wheels.add_argument(
        "--compiled", action="store_true", help="소스 누출·확장 모듈 유무도 검사"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """검사를 실행하고 JSON 을 출력."""
    args = build_parser().parse_args(argv)
    target = args.root if args.cmd == "tree" else args.folder
    if not target.is_dir():
        print(f"폴더 없음: {target}", file=sys.stderr)
        return EXIT_USAGE
    if args.cmd == "tree":
        result = check_tree(args.root, args.package, args.forbid, args.source)
    else:
        result = check_wheels(
            args.folder,
            args.expect,
            args.python_tag,
            args.platform,
            args.forbid_name,
            args.compiled,
        )
    json.dump(result, sys.stdout, ensure_ascii=False)
    sys.stdout.write("\n")
    return EXIT_OK if result["ok"] else EXIT_FAILED


def _utf8_streams() -> None:
    """표준 스트림 UTF-8 고정(한글 Windows 인코딩 오류 방지)."""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


if __name__ == "__main__":
    _utf8_streams()
    sys.exit(main())
