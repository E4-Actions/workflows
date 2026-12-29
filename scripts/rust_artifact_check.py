#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Rust 배포 바이너리 보안·역공학 방어 검사(표준 라이브러리 전용).

ELF(Linux x86_64·aarch64) 및 PE(Windows x86_64) 바이너리를 직접 파싱해 다음 항목을 검사:
- 아키텍처 일치(`--arch x86_64|aarch64`)
- 디버그 섹션(`.debug_*`, `.zdebug_*`, `.stab*`) 및 정적 심볼 테이블(`.symtab` / COFF 심볼) 미존재
- PE Debug Directory 내 CodeView/PDB(RSDS) 기록 및 인접 `.pdb` 파일 미존재
- 로컬 빌드 경로 문자열(`/home/<user>/`, `C:\\Users\\<user>\\`, `_work\\`, `/root/.cargo/` 등) 및 `--forbid` 문자열 미존재

예:
  uv run --script rust_artifact_check.py dist/app --arch x86_64 --format elf
  uv run --script rust_artifact_check.py dist/app.exe --arch x86_64 --format pe --forbid example.com/org/private
출력: stdout JSON 한 줄(`ok`·`file`·`format`·`arch`·`errors`·`warnings`), 진단은 stderr.
종료 코드: 0 통과, 1 검사 실패, 2 사용법 오류.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import struct
import sys
from pathlib import Path

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2

ELF_MAGIC = b"\x7fELF"
ELF_MACHINES = {
    62: "x86_64",
    183: "aarch64",
}
SHT_SYMTAB = 2

PE_MACHINES = {
    0x8664: "x86_64",
    0xAA64: "aarch64",
}
IMAGE_DIRECTORY_ENTRY_DEBUG = 6
IMAGE_DEBUG_TYPE_CODEVIEW = 2

LEAK_PATTERNS: tuple[tuple[str, re.Pattern[bytes]], ...] = (
    ("unix_home", re.compile(rb"/home/[A-Za-z0-9_.-]+/")),
    ("win_users", re.compile(rb"[A-Za-z]:\\Users\\[^\\\x00\r\n\t \"']+\\")),
    ("win_users_slash", re.compile(rb"[A-Za-z]:/Users/[^/\x00\r\n\t \"']+/")),
    ("actions_work", re.compile(rb"(?<![A-Za-z0-9])_work[\\/]")),
    ("root_cargo", re.compile(rb"/root/\.(?:cargo|rustup)/")),
)

MAX_LEAK_HITS_PER_RULE = 5


def _add(
    bucket: list[dict[str, object]], check: str, message: str, **extra: object
) -> None:
    entry: dict[str, object] = {"check": check, "message": message}
    entry.update(extra)
    bucket.append(entry)


def _read_cstr(blob: bytes, offset: int) -> str:
    if offset < 0 or offset >= len(blob):
        return ""
    end = blob.find(b"\x00", offset)
    raw = blob[offset:] if end == -1 else blob[offset:end]
    return raw.decode("utf-8", errors="replace")


def _safe_preview(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace")[:80]


def detect_format(data: bytes) -> str | None:
    """바이너리 매직 바이트로 포맷 판별."""
    if data.startswith(ELF_MAGIC):
        return "elf"
    if data.startswith(b"MZ") and len(data) >= 0x40:
        return "pe"
    return None


def inspect_elf(
    data: bytes,
    *,
    expect_arch: str | None,
    errors: list[dict[str, object]],
    warnings: list[dict[str, object]],
) -> str:
    """ELF32/ELF64 헤더·섹션 테이블 검사 → 감지 아키텍처."""
    if len(data) < 52:
        _add(errors, "format", "ELF 헤더 손상: 파일 크기 부족")
        return "unknown"
    ei_class = data[4]
    ei_data = data[5]
    if ei_class not in (1, 2) or ei_data not in (1, 2):
        _add(errors, "format", f"ELF 헤더 비정상: class={ei_class}, endian={ei_data}")
        return "unknown"
    endian = "<" if ei_data == 1 else ">"
    e_machine = struct.unpack_from(f"{endian}H", data, 18)[0]
    arch = ELF_MACHINES.get(e_machine, f"unknown({e_machine})")
    if expect_arch and arch != expect_arch:
        _add(errors, "arch", f"ELF 아키텍처 불일치: 실제 {arch}, 기대 {expect_arch}")

    if ei_class == 2:
        if len(data) < 64:
            _add(errors, "format", "ELF64 헤더 손상: 파일 크기 부족")
            return arch
        e_shoff = struct.unpack_from(f"{endian}Q", data, 40)[0]
        e_shentsize, e_shnum, e_shstrndx = struct.unpack_from(f"{endian}HHH", data, 58)
        sh_fmt = f"{endian}IIQQQQIIQQ"
        sh_name_idx, sh_type_idx, sh_off_idx, sh_size_idx = 0, 1, 4, 5
        min_shentsize = 64
    else:
        e_shoff = struct.unpack_from(f"{endian}I", data, 32)[0]
        e_shentsize, e_shnum, e_shstrndx = struct.unpack_from(f"{endian}HHH", data, 46)
        sh_fmt = f"{endian}IIIIIIIIII"
        sh_name_idx, sh_type_idx, sh_off_idx, sh_size_idx = 0, 1, 4, 5
        min_shentsize = 40

    if e_shoff == 0 or e_shnum == 0:
        return arch
    if e_shentsize < min_shentsize or e_shoff + e_shentsize * e_shnum > len(data):
        _add(errors, "format", "ELF 섹션 테이블 범위 초과")
        return arch

    # 확장 섹션 번호(SHN_XINDEX): ELF 명세상 실제 문자열 테이블 인덱스는 섹션 0 의 sh_link(인덱스 6)
    sections = [
        struct.unpack_from(sh_fmt, data, e_shoff + i * e_shentsize)
        for i in range(e_shnum)
    ]
    shstr_index = sections[0][6] if e_shstrndx == 0xFFFF else e_shstrndx
    if shstr_index >= len(sections):
        _add(warnings, "format", f"ELF 섹션 문자열 테이블 인덱스 오류: {shstr_index}")
        shstr = b""
    else:
        st_off = sections[shstr_index][sh_off_idx]
        st_size = sections[shstr_index][sh_size_idx]
        shstr = (
            data[st_off : st_off + st_size] if st_off + st_size <= len(data) else b""
        )

    debug_sections: list[str] = []
    symtab_sections: list[str] = []
    for sec in sections:
        name = _read_cstr(shstr, sec[sh_name_idx]) if shstr else ""
        sh_type = sec[sh_type_idx]
        if sh_type == SHT_SYMTAB or name == ".symtab":
            symtab_sections.append(name or ".symtab")
        if name.startswith((".debug_", ".zdebug_", ".stab")) or name in (
            ".debug",
            ".strtab",
        ):
            if name == ".strtab" and not symtab_sections:
                continue
            debug_sections.append(name)

    if symtab_sections:
        _add(
            errors,
            "symbols",
            f"정적 심볼 테이블 잔존: {', '.join(sorted(set(symtab_sections)))} (CARGO_PROFILE_RELEASE_STRIP=symbols 적용 필요)",
        )
    if debug_sections:
        bad = [s for s in debug_sections if s != ".strtab"]
        if bad:
            _add(
                errors,
                "debug",
                f"디버그 섹션 잔존: {', '.join(sorted(set(bad)))} (debug=0 및 strip=symbols 적용 필요)",
            )
    return arch


def _rva_to_offset(
    rva: int, sections: list[tuple[str, int, int, int, int]]
) -> int | None:
    """PE RVA → 파일 오프셋."""
    for _, vaddr, vsize, raw_ptr, raw_size in sections:
        span = max(vsize, raw_size)
        if vaddr <= rva < vaddr + span:
            rel = rva - vaddr
            if rel < raw_size:
                return raw_ptr + rel
    return None


def inspect_pe(
    data: bytes,
    path: Path,
    *,
    expect_arch: str | None,
    errors: list[dict[str, object]],
    warnings: list[dict[str, object]],
) -> str:
    """PE/COFF 헤더·섹션·심볼·디버그 디렉터리 검사 → 감지 아키텍처."""
    pe_offset = struct.unpack_from("<I", data, 0x3C)[0]
    if pe_offset + 24 > len(data) or data[pe_offset : pe_offset + 4] != b"PE\x00\x00":
        _add(errors, "format", "PE 서명 오류: 유효하지 않은 Windows 실행 파일")
        return "unknown"

    machine, num_sections, _, sym_ptr, num_symbols, opt_size, _ = struct.unpack_from(
        "<HHIIIHH", data, pe_offset + 4
    )
    arch = PE_MACHINES.get(machine, f"unknown({hex(machine)})")
    if expect_arch and arch != expect_arch:
        _add(errors, "arch", f"PE 아키텍처 불일치: 실제 {arch}, 기대 {expect_arch}")

    if sym_ptr != 0 or num_symbols != 0:
        _add(
            errors,
            "symbols",
            f"COFF 심볼 테이블 잔존: count={num_symbols}, offset={sym_ptr} (strip=symbols 적용 필요)",
        )

    opt_offset = pe_offset + 24
    sec_table_offset = opt_offset + opt_size
    if sec_table_offset + num_sections * 40 > len(data):
        _add(errors, "format", "PE 섹션 테이블 범위 초과")
        return arch

    sections: list[tuple[str, int, int, int, int]] = []
    debug_sections: list[str] = []
    for i in range(num_sections):
        off = sec_table_offset + i * 40
        raw_name = data[off : off + 8]
        name = raw_name.split(b"\x00", 1)[0].decode("ascii", errors="replace")
        vsize, vaddr, raw_size, raw_ptr = struct.unpack_from("<IIII", data, off + 8)
        sections.append((name, vaddr, vsize, raw_ptr, raw_size))
        if name.startswith((".debug", ".stab")):
            debug_sections.append(name)

    if debug_sections:
        _add(
            errors,
            "debug",
            f"PE 디버그 섹션 잔존: {', '.join(sorted(set(debug_sections)))}",
        )

    # Optional Header Debug Directory 점검 (CodeView / RSDS PDB 참조 검출)
    if opt_size >= 2 and opt_offset + 2 <= len(data):
        opt_magic = struct.unpack_from("<H", data, opt_offset)[0]
        if opt_magic == 0x20B:  # PE32+
            rva_count_off, dd_off = opt_offset + 108, opt_offset + 112
        elif opt_magic == 0x10B:  # PE32
            rva_count_off, dd_off = opt_offset + 92, opt_offset + 96
        else:
            rva_count_off, dd_off = 0, 0

        if dd_off and rva_count_off + 4 <= opt_offset + opt_size:
            num_rvas = struct.unpack_from("<I", data, rva_count_off)[0]
            if num_rvas > IMAGE_DIRECTORY_ENTRY_DEBUG:
                entry_off = dd_off + IMAGE_DIRECTORY_ENTRY_DEBUG * 8
                if entry_off + 8 <= opt_offset + opt_size:
                    dbg_rva, dbg_size = struct.unpack_from("<II", data, entry_off)
                    if dbg_rva and dbg_size:
                        file_off = _rva_to_offset(dbg_rva, sections)
                        if file_off is None:
                            _add(
                                warnings,
                                "debug",
                                f"PE Debug Directory 오프셋 확인 불가: RVA={hex(dbg_rva)}",
                            )
                        else:
                            for pos in range(
                                file_off, min(file_off + dbg_size, len(data) - 27), 28
                            ):
                                _, _, _, _, dbg_type, size_of_data, _, ptr_raw = (
                                    struct.unpack_from("<IIHHIIII", data, pos)
                                )
                                if dbg_type == IMAGE_DEBUG_TYPE_CODEVIEW:
                                    _add(
                                        errors,
                                        "debug",
                                        "PE CodeView(PDB) 디버그 정보 잔존(CARGO_PROFILE_RELEASE_DEBUG=0 적용 필요)",
                                    )
                                elif (
                                    ptr_raw
                                    and size_of_data >= 4
                                    and ptr_raw + 4 <= len(data)
                                    and data[ptr_raw : ptr_raw + 4] == b"RSDS"
                                ):
                                    _add(
                                        errors, "debug", "PE RSDS PDB 참조 데이터 잔존"
                                    )

    pdb_sidecar = path.with_suffix(".pdb")
    if pdb_sidecar.exists():
        _add(errors, "debug", f"인접 PDB 디버그 파일 존재: {pdb_sidecar.name}")

    return arch


def check_leaks(
    data: bytes,
    *,
    forbid: list[str],
    allow_patterns: list[re.Pattern[bytes]],
    errors: list[dict[str, object]],
) -> None:
    """로컬 빌드 경로 및 금지 문자열 바이트 스캔."""
    for rule_name, pattern in LEAK_PATTERNS:
        hits = 0
        for match in pattern.finditer(data):
            sample = match.group(0)
            if any(allow.search(sample) for allow in allow_patterns):
                continue
            hits += 1
            if hits <= MAX_LEAK_HITS_PER_RULE:
                _add(
                    errors,
                    "path",
                    f"빌드 경로 문자열 노출({rule_name}): {_safe_preview(sample)} (--remap-path-prefix 확인 필요)",
                    offset=match.start(),
                    rule=rule_name,
                )
        if hits > MAX_LEAK_HITS_PER_RULE:
            _add(
                errors,
                "path",
                f"빌드 경로 문자열 추가 노출({rule_name}): 외 {hits - MAX_LEAK_HITS_PER_RULE}건",
                rule=rule_name,
            )

    for text in forbid:
        if not text:
            continue
        needle = text.encode("utf-8")
        pos = data.find(needle)
        if pos != -1:
            _add(
                errors,
                "string",
                f"금지 문자열 노출: {text[:40]}",
                offset=pos,
            )


def check_binary(
    path: Path,
    *,
    expect_arch: str | None = None,
    expect_format: str = "auto",
    forbid: list[str] | None = None,
    allow_paths: list[str] | None = None,
) -> dict[str, object]:
    """Rust 빌드 바이너리 단일 파일 보안·심볼·경로 검사."""
    errors: list[dict[str, object]] = []
    warnings: list[dict[str, object]] = []
    data = path.read_bytes()
    if not data:
        _add(errors, "format", "빈 바이너리 파일")
        return {
            "ok": False,
            "file": str(path),
            "format": "unknown",
            "arch": "unknown",
            "errors": errors,
            "warnings": warnings,
        }

    detected = detect_format(data)
    if detected is None:
        _add(errors, "format", "지원하지 않는 바이너리 형식(ELF 또는 PE 필요)")
        return {
            "ok": False,
            "file": str(path),
            "format": "unknown",
            "arch": "unknown",
            "errors": errors,
            "warnings": warnings,
        }
    if expect_format != "auto" and detected != expect_format:
        _add(
            errors,
            "format",
            f"바이너리 형식 불일치: 실제 {detected}, 기대 {expect_format}",
        )

    if detected == "elf":
        arch = inspect_elf(
            data, expect_arch=expect_arch, errors=errors, warnings=warnings
        )
    else:
        arch = inspect_pe(
            data, path, expect_arch=expect_arch, errors=errors, warnings=warnings
        )

    allow_compiled = [re.compile(p.encode("utf-8")) for p in (allow_paths or []) if p]
    check_leaks(data, forbid=forbid or [], allow_patterns=allow_compiled, errors=errors)

    return {
        "ok": not errors,
        "file": str(path),
        "format": detected,
        "arch": arch,
        "errors": errors,
        "warnings": warnings,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("binary", type=Path, help="검사할 Rust 실행 바이너리 경로")
    parser.add_argument(
        "--arch", choices=["x86_64", "aarch64"], help="기대 CPU 아키텍처"
    )
    parser.add_argument(
        "--format",
        choices=["auto", "elf", "pe"],
        default="auto",
        help="기대 바이너리 형식(기본 auto)",
    )
    parser.add_argument(
        "--forbid", action="append", default=[], help="노출 금지 문자열(반복 가능)"
    )
    parser.add_argument(
        "--allow-path",
        action="append",
        default=[],
        help="예외 허용 경로 정규식(반복 가능)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.binary.is_file():
        print(f"바이너리 파일 없음: {args.binary}", file=sys.stderr)
        return EXIT_USAGE
    try:
        allow_paths = args.allow_path
        for pattern in allow_paths:
            re.compile(pattern.encode("utf-8"))
        result = check_binary(
            args.binary,
            expect_arch=args.arch,
            expect_format=args.format,
            forbid=args.forbid,
            allow_paths=allow_paths,
        )
    except re.error as exc:
        print(f"--allow-path 정규식 오류: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except OSError as exc:
        print(f"바이너리 읽기 실패: {exc}", file=sys.stderr)
        return EXIT_FAILED
    print(json.dumps(result, ensure_ascii=False))
    if not result["ok"]:
        for err in result["errors"]:
            print(
                f"::error title=rust-artifact-check::{err['check']}: {err['message']}",
                file=sys.stderr,
            )
        return EXIT_FAILED
    return EXIT_OK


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
