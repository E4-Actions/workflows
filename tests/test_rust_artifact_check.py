"""rust_artifact_check.py 단위 테스트: ELF64·PE32+ 심볼/디버그/경로 누출 검사."""

from __future__ import annotations

import json
import struct
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "rust_artifact_check.py"
sys.path.insert(0, str(SCRIPT.parent))

import rust_artifact_check as checker


def make_elf64(
    *,
    machine: int = 62,
    sections: list[tuple[str, int]] = ((".text", 1), (".rodata", 1)),
    payload: bytes = b"hello world\x00",
) -> bytes:
    """최소 유효 ELF64 리틀엔디언 바이너리 합성."""
    header_size = 64
    shstr_data = bytearray(b"\x00")
    sec_entries: list[tuple[int, int, int, int]] = [(0, 0, 0, 0)]  # NULL 섹션
    for name, sh_type in sections:
        name_off = len(shstr_data)
        shstr_data.extend(name.encode("ascii") + b"\x00")
        sec_entries.append((name_off, sh_type, 0, 0))
    shstr_name_off = len(shstr_data)
    shstr_data.extend(b".shstrtab\x00")

    payload_off = header_size
    shstr_off = payload_off + len(payload)
    sh_off = shstr_off + len(shstr_data)
    sec_entries.append((shstr_name_off, 3, shstr_off, len(shstr_data)))

    e_shnum = len(sec_entries)
    e_shstrndx = e_shnum - 1
    e_ident = b"\x7fELF\x02\x01\x01" + b"\x00" * 9
    ehdr = e_ident + struct.pack(
        "<HHIQQQIHHHHHH",
        3,
        machine,
        1,
        0,
        0,
        sh_off,
        0,
        header_size,
        0,
        0,
        64,
        e_shnum,
        e_shstrndx,
    )
    shdrs = b"".join(
        struct.pack("<IIQQQQIIQQ", name_off, sh_type, 0, 0, off, size, 0, 0, 1, 0)
        for name_off, sh_type, off, size in sec_entries
    )
    return ehdr + payload + bytes(shstr_data) + shdrs


def make_pe64(
    *,
    machine: int = 0x8664,
    sym_ptr: int = 0,
    num_symbols: int = 0,
    section_names: tuple[str, ...] = (".text", ".rdata"),
    payload: bytes = b"ok\x00",
    debug_type: int | None = None,
    debug_payload: bytes = b"",
) -> bytes:
    """최소 유효 PE32+ 바이너리 합성."""
    pe_off = 0x80
    mz = bytearray(pe_off)
    mz[0:2] = b"MZ"
    struct.pack_into("<I", mz, 0x3C, pe_off)

    opt_size = 240
    num_sections = len(section_names)
    sec_table_off = pe_off + 24 + opt_size
    raw_base = sec_table_off + num_sections * 40
    # 0x200 정렬
    raw_ptr = ((raw_base + 0x1FF) // 0x200) * 0x200
    body = bytearray(payload)

    dbg_dir_rva = 0
    dbg_dir_size = 0
    if debug_type is not None:
        dbg_data_off = len(body)
        body.extend(debug_payload)
        dbg_entry_off = len(body)
        ptr_raw = raw_ptr + dbg_data_off if debug_payload else 0
        body.extend(
            struct.pack(
                "<IIHHIIII",
                0,
                0,
                0,
                0,
                debug_type,
                len(debug_payload),
                0x1000 + dbg_data_off,
                ptr_raw,
            )
        )
        dbg_dir_rva = 0x1000 + dbg_entry_off
        dbg_dir_size = 28

    coff = b"PE\x00\x00" + struct.pack("<HHIIIHH", machine, num_sections, 0, sym_ptr, num_symbols, opt_size, 0x22)
    opt = bytearray(opt_size)
    struct.pack_into("<H", opt, 0, 0x20B)
    struct.pack_into("<I", opt, 108, 16)
    if dbg_dir_size:
        struct.pack_into("<II", opt, 112 + 6 * 8, dbg_dir_rva, dbg_dir_size)

    sec_headers = bytearray()
    for idx, name in enumerate(section_names):
        name_bytes = name.encode("ascii")[:8].ljust(8, b"\x00")
        if idx == 0:
            sec_headers.extend(name_bytes + struct.pack("<IIIIIIHHI", len(body), 0x1000, len(body), raw_ptr, 0, 0, 0, 0, 0))
        else:
            sec_headers.extend(name_bytes + struct.pack("<IIIIIIHHI", 0, 0x8000, 0, 0, 0, 0, 0, 0, 0))

    prefix = bytes(mz) + coff + bytes(opt) + bytes(sec_headers)
    padding = b"\x00" * (raw_ptr - len(prefix))
    return prefix + padding + bytes(body)


def test_clean_elf64_x86_64_and_aarch64_pass(tmp_path):
    for arch, machine in (("x86_64", 62), ("aarch64", 183)):
        path = tmp_path / f"app-{arch}"
        path.write_bytes(make_elf64(machine=machine, payload=b"/src/main.rs\x00"))
        res = checker.check_binary(path, expect_arch=arch, expect_format="elf")
        assert res["ok"] is True
        assert res["format"] == "elf"
        assert res["arch"] == arch
        assert res["errors"] == []


@pytest.mark.parametrize(
    ("kwargs", "expect_check"),
    [
        ({"machine": 183}, "arch"),
        ({"sections": [(".text", 1), (".symtab", 2)]}, "symbols"),
        ({"sections": [(".text", 1), (".debug_info", 1)]}, "debug"),
        ({"sections": [(".text", 1), (".zdebug_line", 1)]}, "debug"),
        ({"payload": b"panic at /home/runner/work/app/src/main.rs\x00"}, "path"),
        ({"payload": b"panic at /__w/_work/app/src/main.rs\x00"}, "path"),
        ({"payload": b"panic at /root/.cargo/registry/src/a.rs\x00"}, "path"),
        ({"payload": b"https://github.com/secret-org/private-lib\x00"}, "string"),
    ],
)
def test_elf64_failures_detected(tmp_path, kwargs, expect_check):
    path = tmp_path / "bad-elf"
    path.write_bytes(make_elf64(**kwargs))
    res = checker.check_binary(path, expect_arch="x86_64", forbid=["secret-org/private-lib"])
    assert res["ok"] is False
    assert any(err["check"] == expect_check for err in res["errors"])


def test_clean_pe64_passes(tmp_path):
    path = tmp_path / "app.exe"
    path.write_bytes(make_pe64(payload=b"\\src\\main.rs\x00"))
    res = checker.check_binary(path, expect_arch="x86_64", expect_format="pe")
    assert res["ok"] is True
    assert res["format"] == "pe"
    assert res["arch"] == "x86_64"


@pytest.mark.parametrize(
    ("kwargs", "expect_check"),
    [
        ({"sym_ptr": 128, "num_symbols": 5}, "symbols"),
        ({"section_names": (".text", ".debug")}, "debug"),
        ({"debug_type": 2, "debug_payload": b"RSDS\x00\x00\x00\x00"}, "debug"),
        ({"debug_type": 13, "debug_payload": b"RSDS1234"}, "debug"),
        ({"payload": rb"panic at C:\Users\runneradmin\app\main.rs"}, "path"),
        ({"payload": rb"panic at D:\actions-runner\_work\app\main.rs"}, "path"),
    ],
)
def test_pe64_failures_detected(tmp_path, kwargs, expect_check):
    path = tmp_path / "bad.exe"
    path.write_bytes(make_pe64(**kwargs))
    res = checker.check_binary(path, expect_arch="x86_64", expect_format="pe")
    assert res["ok"] is False
    assert any(err["check"] == expect_check for err in res["errors"])


def test_pe64_sidecar_pdb_detected(tmp_path):
    exe = tmp_path / "app.exe"
    pdb = tmp_path / "app.pdb"
    exe.write_bytes(make_pe64())
    pdb.write_bytes(b"pdb")
    res = checker.check_binary(exe, expect_arch="x86_64", expect_format="pe")
    assert res["ok"] is False
    assert any("PDB" in str(err["message"]) for err in res["errors"])


def test_allow_path_and_cli_exit_codes(tmp_path, capsys):
    exe = tmp_path / "app"
    exe.write_bytes(make_elf64(payload=b"/home/safe-example/docs\x00"))
    assert checker.main([str(exe), "--arch", "x86_64"]) == 1
    capsys.readouterr()

    assert checker.main([str(exe), "--arch", "x86_64", "--allow-path", r"/home/safe-example/"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True

    assert checker.main([str(tmp_path / "missing")]) == 2


def test_elf64_shn_xindex_uses_sh_link_not_sh_info(tmp_path):
    """e_shstrndx == 0xFFFF 일 때 섹션 0 의 sh_link(6)로 .shstrtab 을 읽는지 검증."""
    header_size = 64
    shstr = b"\x00.text\x00.debug_info\x00.shstrtab\x00"
    payload = b"ok\x00"
    shstr_off = header_size + len(payload)
    sh_off = shstr_off + len(shstr)

    # sh_link=3(.shstrtab), sh_info=99(잘못된 인덱스)
    sec0 = struct.pack("<IIQQQQIIQQ", 0, 0, 0, 0, 0, 0, 3, 99, 0, 0)
    sec1 = struct.pack("<IIQQQQIIQQ", 1, 1, 0, 0, header_size, len(payload), 0, 0, 1, 0)
    sec2 = struct.pack("<IIQQQQIIQQ", 7, 1, 0, 0, 0, 0, 0, 0, 1, 0)
    sec3 = struct.pack("<IIQQQQIIQQ", 19, 3, 0, 0, shstr_off, len(shstr), 0, 0, 1, 0)

    e_ident = b"\x7fELF\x02\x01\x01" + b"\x00" * 9
    ehdr = e_ident + struct.pack(
        "<HHIQQQIHHHHHH",
        3,
        62,
        1,
        0,
        0,
        sh_off,
        0,
        header_size,
        0,
        0,
        64,
        4,
        0xFFFF,
    )
    elf_path = tmp_path / "xindex-debug"
    elf_path.write_bytes(ehdr + payload + shstr + sec0 + sec1 + sec2 + sec3)

    res = checker.check_binary(elf_path, expect_arch="x86_64", expect_format="elf")
    assert res["ok"] is False
    assert any(err["check"] == "debug" and ".debug_info" in str(err["message"]) for err in res["errors"])
