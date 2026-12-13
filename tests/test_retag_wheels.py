"""retag_wheels.py 시험: readelf 판정(정상·외부 라이브러리·glibc 초과·.so 없음)과 실물 aarch64 wheel."""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import os
import shutil
import stat
import sys
import zipfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "retag_wheels.py"
spec = importlib.util.spec_from_file_location("retag_wheels_tool", SCRIPT)
assert spec and spec.loader
rt = importlib.util.module_from_spec(spec)
sys.modules["retag_wheels_tool"] = rt
spec.loader.exec_module(rt)

PLAT = "manylinux_2_28_aarch64"
HAS_WHEEL = importlib.util.find_spec("wheel") is not None
needs_bash = pytest.mark.skipif(os.name == "nt" or shutil.which("bash") is None, reason="가짜 readelf 는 셸 스크립트")


def fake_readelf(tmp_path: Path, monkeypatch, needed: list[str], glibc: list[str]) -> None:
    """PATH 앞에 readelf 를 흉내 내는 셸 스크립트를 둔다(-d: NEEDED 줄, -V: GLIBC 버전 줄)."""
    d = ' 0x0000000000000001 (NEEDED)             Shared library: [%s]\n'
    dyn = "".join(d % n for n in needed)
    ver = "".join(f"  000c: Name: GLIBC_{v}  Flags: none\n" for v in glibc)
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    exe = bindir / "readelf"
    exe.write_text(f"#!/bin/sh\ncase \"$1\" in\n-d) printf '%s' '{dyn}';;\n-V) printf '%s' '{ver}';;\nesac\n", encoding="utf-8")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")


def make_wheel(tmp_path: Path, with_so: bool = True) -> Path:
    path = tmp_path / "pkg-1.0-cp315-cp315-linux_aarch64.whl"
    files = {
        "pkg/__init__.py": b"",
        "pkg-1.0.dist-info/WHEEL": b"Wheel-Version: 1.0\nGenerator: t\nRoot-Is-Purelib: false\nTag: cp315-cp315-linux_aarch64\n",
        "pkg-1.0.dist-info/METADATA": b"Metadata-Version: 2.1\nName: pkg\nVersion: 1.0\n",
    }
    if with_so:
        files["pkg/_core.cpython-315-aarch64-linux-gnu.so"] = b"\x7fELF"
    record = "".join(
        f"{n},sha256={base64.urlsafe_b64encode(hashlib.sha256(c).digest()).decode().rstrip('=')},{len(c)}\n"
        for n, c in files.items()
    ) + "pkg-1.0.dist-info/RECORD,,\n"
    with zipfile.ZipFile(path, "w") as zf:
        for n, c in files.items():
            zf.writestr(n, c)
        zf.writestr("pkg-1.0.dist-info/RECORD", record)
    return path


def test_glibc_limit_parses_tag():
    assert rt.glibc_limit(PLAT) == (2, 28)
    with pytest.raises(ValueError):
        rt.glibc_limit("linux_aarch64")


@needs_bash
def test_ok_wheel_passes_check(tmp_path, monkeypatch):
    fake_readelf(tmp_path, monkeypatch, ["libc.so.6", "libm.so.6", "ld-linux-aarch64.so.1"], ["2.17", "2.28"])
    assert rt.check_wheel(make_wheel(tmp_path), (2, 28)) == []


@needs_bash
def test_external_library_is_rejected(tmp_path, monkeypatch):
    fake_readelf(tmp_path, monkeypatch, ["libc.so.6", "libavcodec.so.60"], ["2.17"])
    bad = rt.check_wheel(make_wheel(tmp_path), (2, 28))
    assert len(bad) == 1 and "libavcodec.so.60" in bad[0]


@needs_bash
def test_glibc_above_limit_is_rejected_by_version_not_text(tmp_path, monkeypatch):
    # 2.4 > 2.28 이 문자열 비교로는 반대가 되므로 숫자로 비교해야 한다
    fake_readelf(tmp_path, monkeypatch, ["libc.so.6"], ["2.4", "2.34"])
    bad = rt.check_wheel(make_wheel(tmp_path), (2, 28))
    assert len(bad) == 1 and "2.34" in bad[0]
    fake_readelf(tmp_path, monkeypatch, ["libc.so.6"], ["2.4", "2.28"])
    assert rt.check_wheel(make_wheel(tmp_path), (2, 28)) == []


def test_wheel_without_so_is_rejected(tmp_path):
    bad = rt.check_wheel(make_wheel(tmp_path, with_so=False), (2, 28))
    assert len(bad) == 1 and ".so 가 없음" in bad[0]


@needs_bash
def test_main_fails_without_writing_when_check_fails(tmp_path, monkeypatch, capsys):
    fake_readelf(tmp_path, monkeypatch, ["libz.so.1"], ["2.17"])
    out = tmp_path / "out"
    assert rt.main(["--plat", PLAT, "--out", str(out), str(make_wheel(tmp_path))]) == 1
    assert not out.exists()
    assert "libz.so.1" in capsys.readouterr().err


def test_main_usage_errors(tmp_path):
    assert rt.main(["--plat", "linux_aarch64", "--out", str(tmp_path / "o"), str(make_wheel(tmp_path))]) == 2
    assert rt.main(["--plat", PLAT, "--out", str(tmp_path / "o"), str(tmp_path / "none.whl")]) == 2


@needs_bash
@pytest.mark.skipif(not HAS_WHEEL, reason="wheel 패키지 필요(uv run --with wheel)")
def test_main_retags_ok_wheel(tmp_path, monkeypatch, capsys):
    fake_readelf(tmp_path, monkeypatch, ["libc.so.6"], ["2.17"])
    out = tmp_path / "out"
    assert rt.main(["--plat", PLAT, "--out", str(out), str(make_wheel(tmp_path))]) == 0
    assert [p.name for p in out.glob("*.whl")] == [f"pkg-1.0-cp315-cp315-{PLAT}.whl"]
    assert capsys.readouterr().out.strip().endswith(f"{PLAT}.whl")


REAL = sorted(Path.home().glob(".cache/arm64-cross/out3/aarch64/rtsp_endpoint*linux_aarch64.whl"))


@pytest.mark.skipif(not (REAL and HAS_WHEEL and shutil.which("readelf")), reason="실물 aarch64 wheel·readelf·wheel 필요")
def test_real_cross_compiled_wheel_is_retagged(tmp_path):
    src = tmp_path / REAL[0].name
    shutil.copy2(REAL[0], src)
    out = tmp_path / "out"
    assert rt.main(["--plat", PLAT, "--out", str(out), str(src)]) == 0
    names = [p.name for p in out.glob("*.whl")]
    assert len(names) == 1 and names[0].endswith(f"-{PLAT}.whl")
