#!/usr/bin/env python3
"""교차 컴파일한 wheel 에 manylinux 플랫폼 태그를 붙이는 도구(표준 라이브러리 + `wheel` 패키지).

x86_64 의 auditwheel 은 aarch64 대상(`--plat manylinux_2_28_aarch64`)을 거부하므로 repair 대신 태그만 바꾼다.
태그를 바꾸기 전에 wheel 안 모든 `.so` 를 `readelf` 로 확인한다.
- `.so` 가 하나도 없으면 실패(확장 모듈 wheel 이 아님).
- 외부 공유 라이브러리(DT_NEEDED)는 libc 계열(libc·libm·libdl·librt·libpthread·libutil·ld-linux*)뿐이어야 한다.
- 요구 glibc 심볼 버전(GLIBC_x.y)의 최댓값이 대상 태그의 glibc 판 이하여야 한다.

예: python3 retag_wheels.py --plat manylinux_2_28_aarch64 --out dist/wheels-arm64 dist/plain/aarch64/*.whl
종료 코드: 0 성공, 1 검사 실패, 2 사용법 오류.
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

LIBC_RE = re.compile(r"^(libc|libm|libdl|librt|libpthread|libutil|ld-linux[A-Za-z0-9_.-]*)\.so(\.[0-9]+)*$")
PLAT_RE = re.compile(r"^manylinux_([0-9]+)_([0-9]+)_[a-z0-9_]+$")
NEEDED_RE = re.compile(r"\(NEEDED\).*\[(.*)\]")
GLIBC_RE = re.compile(r"GLIBC_([0-9]+(?:\.[0-9]+)*)")


def version_tuple(text: str) -> tuple[int, ...]:
    return tuple(int(p) for p in text.split("."))


def glibc_limit(plat: str) -> tuple[int, ...]:
    """`manylinux_2_28_aarch64` → (2, 28)."""
    m = PLAT_RE.match(plat)
    if not m:
        raise ValueError(f"manylinux_<major>_<minor>_<cpu> 형식이 아님: {plat}")
    return (int(m.group(1)), int(m.group(2)))


def readelf(args: list[str], so: Path) -> str:
    done = subprocess.run(["readelf", *args, str(so)], capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise RuntimeError(f"readelf {' '.join(args)} 실패({so.name}): {done.stderr.strip()}")
    return done.stdout


def problems(so: Path, limit: tuple[int, ...]) -> list[str]:
    """`.so` 하나의 위반 목록(빈 목록이면 통과)."""
    found: list[str] = []
    extra = [n for n in NEEDED_RE.findall(readelf(["-d"], so)) if not LIBC_RE.match(n)]
    if extra:
        found.append(f"libc 계열이 아닌 외부 라이브러리 {extra}: {so.name}")
    versions = [version_tuple(v) for v in GLIBC_RE.findall(readelf(["-V"], so))]
    if versions and max(versions) > limit:
        need = ".".join(map(str, max(versions)))
        found.append(f"glibc {need} 요구가 {'.'.join(map(str, limit))} 보다 높음: {so.name}")
    return found


def check_wheel(wheel: Path, limit: tuple[int, ...]) -> list[str]:
    with tempfile.TemporaryDirectory() as tmp:
        with zipfile.ZipFile(wheel) as zf:
            zf.extractall(tmp)
        sos = sorted(Path(tmp).rglob("*.so*"))
        sos = [p for p in sos if p.is_file() and (p.suffix == ".so" or ".so." in p.name)]
        if not sos:
            return [f".so 가 없음(확장 모듈 wheel 이 아님): {wheel.name}"]
        return [f"{wheel.name}: {m}" for so in sos for m in problems(so, limit)]


def retag(wheel: Path, out: Path, plat: str) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    target = out / wheel.name
    shutil.copy2(wheel, target)
    subprocess.run(
        [sys.executable, "-m", "wheel", "tags", "--platform-tag", plat, "--remove", str(target)],
        check=True,
        capture_output=True,
        text=True,
    )
    return next(p for p in out.glob("*.whl") if p.name.endswith(f"-{plat}.whl") and p.name.startswith(wheel.name.rsplit("-", 1)[0]))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], epilog="종료 코드: 0 성공, 1 검사 실패, 2 사용법 오류")
    parser.add_argument("--plat", required=True, help="대상 태그(예 manylinux_2_28_aarch64)")
    parser.add_argument("--out", required=True, type=Path, help="태그를 바꾼 wheel 을 둘 폴더")
    parser.add_argument("wheels", nargs="+", type=Path)
    args = parser.parse_args(argv)
    try:
        limit = glibc_limit(args.plat)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    bad: list[str] = []
    for w in args.wheels:
        if not w.is_file():
            print(f"wheel 이 없음: {w}", file=sys.stderr)
            return 2
        bad += check_wheel(w, limit)
    if bad:
        print("\n".join(bad), file=sys.stderr)
        return 1
    for w in args.wheels:
        print(retag(w, args.out, args.plat))
    return 0


if __name__ == "__main__":
    sys.exit(main())
