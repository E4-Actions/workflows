#!/usr/bin/env python3
"""개발판 산출물의 판 번호만 정식판으로 교체: wheel 파일(`wheel`)과 설치된 패키지(`installed`).

판 번호는 컴파일된 코드가 아니라 패키지 정보란(`*.dist-info`)에만 있어 다시 빌드하지 않고 바꾼다. 바꾸는 것:
- `METADATA` 머리말의 `Version:` 한 줄(본문에 같은 글이 있어도 그대로)
- `*.dist-info`·`*.data` 폴더 이름과 그 이름이 적힌 `RECORD`(`METADATA` 의 해시·크기 포함)
- wheel 은 파일 이름도
그 밖의 파일이 바이트까지 같은지 바꾼 뒤 다시 확인하고 다르면 실패. 원본이 자기 `RECORD` 와 다를 때도 실패.

- `wheel`: zip 항목의 순서·시각·권한 비트를 보존해 `--out` 폴더에 새 파일을 만듦(원본은 그대로).
- `installed`: 이 파이썬의 site-packages(또는 `--site`)를 제자리에서 고침. 이미지의 새 계층에서 돌리는 용도라
  표준 라이브러리만 쓰고, 빌드 때 지운 파일(RECORD 에만 있음)은 허용함.

예: python3 promote_wheel.py wheel --from 0.3.1.dev1 --to 0.3.1 --out promoted wheels/*.whl
    python -B -I promote_wheel.py installed --dist my_app --from 0.3.1.dev1 --to 0.3.1
종료 코드: 0 성공, 1 검사 실패, 2 사용법 오류. Python 3.10 이상.
"""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import importlib
import importlib.metadata
import io
import json
import os
import re
import shutil
import sys
import zipfile
from pathlib import Path

VERSION_RE = re.compile(r"[0-9]+(\.[0-9]+)*(\.dev[0-9]+)?")
VERSION_LINE_RE = re.compile(rb"^Version:[ \t]*([^\r\n]*?)[ \t]*(?=\r?$)", re.MULTILINE | re.IGNORECASE)
SIGNATURES = ("RECORD.jws", "RECORD.p7s")


class PromoteError(Exception):
    """판 교체를 멈춰야 하는 상태."""


def digest(data: bytes) -> str:
    """`RECORD` 표기의 sha256."""
    return "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")


def normalized(name: str) -> str:
    return re.sub(r"[-_.]+", "_", name).lower()


def replace_metadata(data: bytes, old: str, new: str) -> bytes:
    """`METADATA` 머리말(첫 빈 줄 앞)의 `Version:` 값만 교체."""
    end = re.search(rb"\r?\n\r?\n", data)
    cut = end.start() if end else len(data)
    head, body = data[:cut], data[cut:]
    found = list(VERSION_LINE_RE.finditer(head))
    if len(found) != 1:
        raise PromoteError(f"METADATA 머리말의 Version 줄이 {len(found)}개(기대 1개)")
    got = found[0].group(1).decode("utf-8", errors="replace")
    if got != old:
        raise PromoteError(f"METADATA 의 판이 다름: {got}(기대 {old})")
    start, stop = found[0].span(1)
    return head[:start] + new.encode("ascii") + head[stop:] + body


def read_record(data: bytes) -> list[list[str]]:
    rows = [row for row in csv.reader(io.StringIO(data.decode("utf-8"), newline="")) if row]
    if any(len(row) != 3 for row in rows):
        raise PromoteError("RECORD 형식 오류: 항목마다 경로·해시·크기 세 칸이어야 함")
    return rows


def write_record(rows: list[list[str]], like: bytes) -> bytes:
    """줄바꿈 종류를 원본과 맞춘 RECORD 바이트."""
    out = io.StringIO(newline="")
    csv.writer(out, lineterminator="\r\n" if b"\r\n" in like else "\n").writerows(rows)
    return out.getvalue().encode("utf-8")


def check_hash(path: str, want: str, size: str, data: bytes) -> None:
    """RECORD 한 줄과 실제 내용 대조(해시가 없는 줄은 크기만)."""
    if want:
        algorithm, _, value = want.partition("=")
        if algorithm not in ("sha256", "sha384", "sha512"):
            raise PromoteError(f"RECORD 해시 종류 미지원: {want}({path})")
        got = base64.urlsafe_b64encode(hashlib.new(algorithm, data).digest()).rstrip(b"=").decode("ascii")
        if got != value:
            raise PromoteError(f"RECORD 해시와 내용이 다름: {path}")
    if size and int(size) != len(data):
        raise PromoteError(f"RECORD 크기와 내용이 다름: {path}")


class Renamer:
    """`<이름>-<개발판>.{dist-info,data}` 로 시작하는 경로를 정식판 이름으로 바꾸는 규칙."""

    def __init__(self, info_dir: str, old: str, new: str) -> None:
        stem = info_dir.removesuffix(f"-{old}.dist-info")
        if stem == info_dir:
            raise PromoteError(f"정보란 폴더의 판이 다름: {info_dir}(기대 {old})")
        self.old_info, self.new_info = info_dir, f"{stem}-{new}.dist-info"
        self._folders = {self.old_info: self.new_info, f"{stem}-{old}.data": f"{stem}-{new}.data"}

    def __call__(self, path: str) -> str:
        first, sep, rest = path.partition("/")
        return self._folders.get(first, first) + sep + rest


def promoted_record(rows: list[list[str]], rename: Renamer, metadata: bytes, like: bytes) -> bytes:
    """새 이름·새 `METADATA` 해시를 적은 RECORD."""
    target = f"{rename.old_info}/METADATA"
    if [row[0] for row in rows].count(target) != 1:
        raise PromoteError(f"RECORD 에 {target} 가 한 번 있어야 함")
    fresh = [digest(metadata), str(len(metadata))]
    return write_record([[rename(p), *(fresh if p == target else [h, s])] for p, h, s in rows], like)


# --- wheel 파일 ---


def read_wheel(path: Path) -> dict[str, tuple[zipfile.ZipInfo, bytes]]:
    """항목 이름 → (정보, 내용). 순서 보존."""
    with zipfile.ZipFile(path) as archive:
        items = {info.filename: (info, archive.read(info)) for info in archive.infolist()}
        if len(items) != len(archive.infolist()):
            raise PromoteError(f"zip 안에 같은 이름이 두 번 있음: {path.name}")
    return items


def info_folder(names: list[str], wheel: Path) -> str:
    found = {n.split("/", 1)[0] for n in names if n.split("/", 1)[0].endswith(".dist-info")}
    if len(found) != 1:
        raise PromoteError(f"정보란 폴더가 {len(found)}개(기대 1개): {wheel.name}")
    return found.pop()


def check_record(items: dict[str, tuple[zipfile.ZipInfo, bytes]], info_dir: str) -> list[list[str]]:
    """wheel 의 모든 파일이 RECORD 에 있고 내용이 같은지 확인한 뒤 RECORD 줄을 돌려줌."""
    for name in ("METADATA", "RECORD"):
        if f"{info_dir}/{name}" not in items:
            raise PromoteError(f"{info_dir}/{name} 없음")
    if any(f"{info_dir}/{name}" in items for name in SIGNATURES):
        raise PromoteError("서명된 wheel 은 판을 바꿀 수 없음(서명이 깨짐)")
    record = f"{info_dir}/RECORD"
    rows = read_record(items[record][1])
    files = {n for n, (info, _) in items.items() if not info.is_dir()}
    listed = [row[0] for row in rows]
    if len(set(listed)) != len(listed) or set(listed) | {record} != files:
        raise PromoteError(f"RECORD 목록과 실제 파일이 다름: {sorted((set(listed) | {record}) ^ files)}")
    for path, want, size in rows:
        if path == record:
            continue
        if not want:
            raise PromoteError(f"RECORD 에 해시가 없음: {path}")
        check_hash(path, want, size, items[path][1])
    return rows


def compare_wheels(source: Path, promoted: Path, old: str, new: str) -> int:
    """정보란의 판 외에 달라진 것이 없는지 두 파일을 다시 읽어 대조. 바이트까지 같은 파일 수를 돌려줌."""
    before, after = read_wheel(source), read_wheel(promoted)
    rename = Renamer(info_folder(list(before), source), old, new)
    if [rename(n) for n in before] != list(after):
        raise PromoteError(f"파일 목록·순서가 달라짐: {promoted.name}")
    changed = {f"{rename.old_info}/METADATA", f"{rename.old_info}/RECORD"}
    same = 0
    for name, (info, data) in before.items():
        new_info, new_data = after[rename(name)]
        if (info.external_attr, info.create_system, info.date_time) != (
            new_info.external_attr, new_info.create_system, new_info.date_time,
        ):
            raise PromoteError(f"권한·시각이 달라짐: {name}")
        if name not in changed:
            if data != new_data:
                raise PromoteError(f"정보란 밖 내용이 달라짐: {name}")
            same += not info.is_dir()
    metadata = f"{rename.old_info}/METADATA"
    if after[rename(metadata)][1] != replace_metadata(before[metadata][1], old, new):
        raise PromoteError("METADATA 에서 Version 줄 외의 내용이 달라짐")
    rows = check_record(before, rename.old_info)
    new_rows = check_record(after, rename.new_info)
    untouched = [[rename(p), h, s] for p, h, s in rows if p not in changed]
    if untouched != [row for row in new_rows if row[0] not in {rename(c) for c in changed}]:
        raise PromoteError("RECORD 에서 판과 상관없는 줄이 달라짐")
    return same


def promote_wheel(source: Path, out: Path, old: str, new: str) -> Path:
    """판을 바꾼 wheel 을 `out` 에 만들고 원본과 대조."""
    parts = source.name.split("-")
    if source.suffix != ".whl" or len(parts) not in (5, 6) or parts[1] != old:
        raise PromoteError(f"판이 {old} 인 wheel 파일 이름이 아님: {source.name}")
    items = read_wheel(source)
    rename = Renamer(info_folder(list(items), source), old, new)
    if normalized(rename.old_info.removesuffix(f"-{old}.dist-info")) != normalized(parts[0]):
        raise PromoteError(f"파일 이름과 정보란 폴더의 이름이 다름: {source.name}, {rename.old_info}")
    rows = check_record(items, rename.old_info)
    metadata = replace_metadata(items[f"{rename.old_info}/METADATA"][1], old, new)
    record_data = items[f"{rename.old_info}/RECORD"][1]
    fresh = {
        f"{rename.old_info}/METADATA": metadata,
        f"{rename.old_info}/RECORD": promoted_record(rows, rename, metadata, record_data),
    }
    out.mkdir(parents=True, exist_ok=True)
    target = out / "-".join([parts[0], new, *parts[2:]])
    partial = target.with_name(target.name + ".part")
    with zipfile.ZipFile(partial, "w") as archive:
        for name, (info, data) in items.items():
            entry = zipfile.ZipInfo(rename(name), info.date_time)
            entry.external_attr = info.external_attr
            entry.create_system = info.create_system
            entry.compress_type = info.compress_type
            archive.writestr(entry, fresh.get(name, data))
    compare_wheels(source, partial, old, new)
    os.replace(partial, target)
    return target


# --- 설치된 패키지 ---


def find_site(dist: str, old: str, sites: list[Path]) -> tuple[Path, str]:
    """`<dist>-<old>.dist-info` 가 있는 site-packages 와 폴더 이름. 정확히 하나여야 함."""
    found = [
        (site, folder.name)
        for site in dict.fromkeys(p.resolve() for p in sites if p.is_dir())
        for folder in sorted(site.glob("*.dist-info"))
        if normalized(folder.name.removesuffix(".dist-info").rsplit("-", 1)[0]) == normalized(dist)
    ]
    if len(found) != 1 or not found[0][1].endswith(f"-{old}.dist-info"):
        raise PromoteError(f"{dist} {old} 의 설치 정보가 하나가 아님: {[str(s / n) for s, n in found]}")
    return found[0]


def installed_state(site: Path, rows: list[list[str]], info_dir: str) -> dict[str, str | None]:
    """RECORD 에 적힌 정보란 밖 파일 → 해시(빌드 때 지운 파일은 None). 적힌 해시와도 대조."""
    state: dict[str, str | None] = {}
    for path, want, size in rows:
        if path.startswith(f"{info_dir}/"):
            continue
        target = site / path
        if not target.is_file():
            state[path] = None
            continue
        data = target.read_bytes()
        check_hash(path, want, size, data)
        state[path] = digest(data)
    if not any(state.values()):
        raise PromoteError("정보란 밖에 설치된 파일이 없음")
    return state


def copy_owned(source: Path, target: Path) -> None:
    """내용·권한·시각·소유자를 보존하는 파일 복사."""
    shutil.copy2(source, target)
    if hasattr(os, "chown"):
        stat = source.stat()
        os.chown(target, stat.st_uid, stat.st_gid)


def promote_installed(dist: str, old: str, new: str, sites: list[Path]) -> dict[str, object]:
    """설치된 패키지 정보란의 판 교체. 정보란 밖 파일의 전후 해시를 대조."""
    site, info_name = find_site(dist, old, sites)
    rename = Renamer(info_name, old, new)
    old_dir, new_dir = site / rename.old_info, site / rename.new_info
    if new_dir.exists():
        raise PromoteError(f"정식판 정보란이 이미 있음: {new_dir}")
    if any((old_dir / name).exists() for name in SIGNATURES):
        raise PromoteError("서명된 패키지는 판을 바꿀 수 없음(서명이 깨짐)")
    record_data = (old_dir / "RECORD").read_bytes()
    rows = read_record(record_data)
    original = (old_dir / "METADATA").read_bytes()
    for path, want, size in rows:
        if path == f"{info_name}/METADATA":
            check_hash(path, want, size, original)
    metadata = replace_metadata(original, old, new)
    record = promoted_record(rows, rename, metadata, record_data)
    before = installed_state(site, rows, info_name)

    # 폴더 이름 바꾸기(rename)는 이미지 계층(overlayfs)의 아래 계층 폴더에서 실패하므로 새로 만들고 옛것을 지움
    new_dir.mkdir()
    for item in sorted(old_dir.rglob("*")):
        target = new_dir / item.relative_to(old_dir)
        if item.is_dir():
            target.mkdir()
            shutil.copystat(item, target)
        else:
            copy_owned(item, target)
    (new_dir / "METADATA").write_bytes(metadata)
    (new_dir / "RECORD").write_bytes(record)
    shutil.copystat(old_dir, new_dir)
    if hasattr(os, "chown"):
        stat = old_dir.stat()
        os.chown(new_dir, stat.st_uid, stat.st_gid)
    shutil.rmtree(old_dir)

    if installed_state(site, rows, info_name) != before:
        raise PromoteError("정보란 밖 파일이 달라짐")
    importlib.invalidate_caches()
    versions = [d.version for d in importlib.metadata.distributions(name=dist, path=[str(site)])]
    if versions != [new]:
        raise PromoteError(f"바꾼 뒤 읽은 판이 다름: {versions}(기대 {new})")
    return {
        "dist": dist, "version": new, "site": str(site),
        "unchanged": sum(v is not None for v in before.values()), "absent": sum(v is None for v in before.values()),
    }


def version_text(text: str) -> str:
    if not VERSION_RE.fullmatch(text):
        raise argparse.ArgumentTypeError(f"판 형식 오류: {text}")
    return text


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--from", dest="old", type=version_text, required=True, help="지금 판(개발판)")
    common.add_argument("--to", dest="new", type=version_text, required=True, help="바꿀 판(정식판)")
    sub = parser.add_subparsers(dest="command", required=True)
    wheel = sub.add_parser("wheel", parents=[common], help="wheel 파일의 판 교체")
    wheel.add_argument("--out", type=Path, required=True, help="새 wheel 을 둘 폴더")
    wheel.add_argument("wheels", nargs="+", type=Path)
    installed = sub.add_parser("installed", parents=[common], help="설치된 패키지의 판 교체(제자리)")
    installed.add_argument("--dist", required=True, help="배포 이름")
    installed.add_argument("--site", type=Path, help="site-packages 폴더(기본: 이 파이썬의 import 경로)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.old == args.new:
        print(f"바꿀 판이 지금 판과 같음: {args.old}", file=sys.stderr)
        return 2
    try:
        if args.command == "wheel":
            missing = [str(w) for w in args.wheels if not w.is_file()]
            if missing:
                print(f"wheel 없음: {', '.join(missing)}", file=sys.stderr)
                return 2
            done: object = [str(promote_wheel(w, args.out, args.old, args.new)) for w in args.wheels]
        else:
            sites = [args.site] if args.site else [Path(p) for p in sys.path if p]
            done = promote_installed(args.dist, args.old, args.new, sites)
    except (PromoteError, OSError, UnicodeDecodeError, zipfile.BadZipFile, ValueError) as exc:
        print(f"판 교체 실패: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(done, ensure_ascii=False))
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
