"""artifact_check.py 테스트: 임시 폴더에 설치본·wheel 을 만들어 CLI 계약을 검증."""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "artifact_check.py"
spec = importlib.util.spec_from_file_location("artifact_check", SCRIPT)
assert spec and spec.loader
artifact_check = importlib.util.module_from_spec(spec)
sys.modules["artifact_check"] = artifact_check
spec.loader.exec_module(artifact_check)


def make_install(root: Path, *, extra: dict[str, bytes] | None = None) -> None:
    """확장 모듈만 든 정상 설치본(패키지 `mypkg` + dist-info)."""
    pkg = root / "mypkg"
    pkg.mkdir(parents=True)
    (pkg / "core.cpython-315-x86_64-linux-gnu.so").write_bytes(
        b"binary-without-secrets"
    )
    info = root / "mypkg-1.0.0.dist-info"
    info.mkdir()
    (info / "WHEEL").write_text(
        "Wheel-Version: 1.0\nRoot-Is-Purelib: false\n", encoding="utf-8"
    )
    (info / "RECORD").write_text(
        "mypkg/core.cpython-315-x86_64-linux-gnu.so,sha256=x,1\n", encoding="utf-8"
    )
    for name, data in (extra or {}).items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


def run_tree(root: Path, capsys, *args: str) -> tuple[int, dict]:
    code = artifact_check.main(["tree", str(root), "--package", "mypkg", *args])
    return code, json.loads(capsys.readouterr().out)


def kinds(result: dict, bucket: str = "errors") -> set[str]:
    return {e["check"] for e in result[bucket]}


def test_given_clean_install_when_tree_then_ok(tmp_path: Path, capsys) -> None:
    make_install(tmp_path)
    code, out = run_tree(tmp_path, capsys)
    assert code == 0
    assert out["ok"] is True
    assert out["extensions"] == {"mypkg": 1}


def test_given_leaked_py_when_tree_then_leak_error(tmp_path: Path, capsys) -> None:
    make_install(tmp_path, extra={"mypkg/core.py": b"def f(): pass\n"})
    code, out = run_tree(tmp_path, capsys)
    assert code == 1
    assert "leak" in kinds(out)


def test_given_only_py_when_tree_then_no_extension_error(
    tmp_path: Path, capsys
) -> None:
    pkg = tmp_path / "mypkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    code, out = run_tree(tmp_path, capsys)
    assert code == 1
    assert {"leak", "extension"} <= kinds(out)


def test_given_build_artifact_when_tree_then_leftover_error(
    tmp_path: Path, capsys
) -> None:
    make_install(tmp_path, extra={"mypkg/core.pdb": b"x", "mypkg/core.lib": b"x"})
    code, out = run_tree(tmp_path, capsys)
    assert code == 1
    assert "leftover" in kinds(out)


def test_given_forbidden_text_in_binary_when_tree_then_string_error(
    tmp_path: Path, capsys
) -> None:
    make_install(tmp_path)
    so = tmp_path / "mypkg" / "core.cpython-315-x86_64-linux-gnu.so"
    so.write_bytes(b"\x00git+https://example.test/org/private-repo\x00")
    code, out = run_tree(tmp_path, capsys, "--forbid", "org/private-repo")
    assert code == 1
    assert "string" in kinds(out)


def test_given_docstring_left_in_binary_when_tree_with_source_then_error(
    tmp_path: Path, capsys
) -> None:
    make_install(tmp_path)
    src = tmp_path / "src"
    src.mkdir()
    (src / "mod.py").write_text('"""재접속 대기 워커 모듈 설명."""\n', encoding="utf-8")
    so = tmp_path / "mypkg" / "core.cpython-315-x86_64-linux-gnu.so"
    so.write_bytes("재접속 대기 워커 모듈 설명.".encode())
    code, out = run_tree(tmp_path, capsys, "--source", str(src))
    assert code == 1
    assert "string" in kinds(out)


def test_given_direct_url_when_tree_then_dist_info_error(
    tmp_path: Path, capsys
) -> None:
    make_install(tmp_path, extra={"mypkg-1.0.0.dist-info/direct_url.json": b"{}"})
    code, out = run_tree(tmp_path, capsys)
    assert code == 1
    assert "dist-info" in kinds(out)


def test_given_record_lists_removed_source_when_tree_then_error(
    tmp_path: Path, capsys
) -> None:
    make_install(tmp_path)
    record = tmp_path / "mypkg-1.0.0.dist-info" / "RECORD"
    record.write_text(
        record.read_text(encoding="utf-8") + "mypkg/core.py,sha256=y,2\n", "utf-8"
    )
    code, out = run_tree(tmp_path, capsys)
    assert code == 1
    assert any("RECORD" in e["message"] for e in out["errors"])


def test_given_purelib_true_when_tree_then_error(tmp_path: Path, capsys) -> None:
    make_install(tmp_path)
    wheel = tmp_path / "mypkg-1.0.0.dist-info" / "WHEEL"
    wheel.write_text("Root-Is-Purelib: true\n", encoding="utf-8")
    code, out = run_tree(tmp_path, capsys)
    assert code == 1
    assert any("Purelib" in e["message"] for e in out["errors"])


def test_given_missing_package_when_tree_then_error(tmp_path: Path, capsys) -> None:
    code, out = run_tree(tmp_path, capsys)
    assert code == 1
    assert "package" in kinds(out)


def test_given_missing_folder_when_run_then_usage_error(tmp_path: Path, capsys) -> None:
    code = artifact_check.main(["tree", str(tmp_path / "none"), "--package", "mypkg"])
    assert code == 2
    assert capsys.readouterr().out == ""


@pytest.mark.skipif(
    not (shutil.which("gcc") and shutil.which("strip") and shutil.which("readelf")),
    reason="gcc·strip·readelf 필요(ELF 심볼 검사)",
)
def test_given_real_elf_when_tree_then_symtab_detected_until_stripped(
    tmp_path: Path, capsys
) -> None:
    if sys.platform != "linux":
        pytest.skip("ELF 는 Linux 에서만")
    make_install(tmp_path)
    c_file = tmp_path / "x.c"
    c_file.write_text("int answer(void){return 42;}\n", encoding="utf-8")
    so = tmp_path / "mypkg" / "core.cpython-315-x86_64-linux-gnu.so"
    subprocess.run(
        ["gcc", "-shared", "-fPIC", "-g", "-o", str(so), str(c_file)],
        check=True,
        timeout=120,
    )
    code, out = run_tree(tmp_path, capsys)
    assert code == 1
    assert "symbols" in kinds(out)
    subprocess.run(["strip", "--strip-unneeded", str(so)], check=True, timeout=60)
    code, out = run_tree(tmp_path, capsys)
    assert code == 0, out


def make_wheel(folder: Path, name: str, members: list[str]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(folder / name, "w") as zf:
        for member in members:
            zf.writestr(member, b"x")


GOOD = "mypkg-1.0.0-cp315-cp315-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"


def run_wheels(folder: Path, capsys, *args: str) -> tuple[int, dict]:
    code = artifact_check.main(["wheels", str(folder), *args])
    return code, json.loads(capsys.readouterr().out)


def test_given_expected_wheel_when_wheels_then_ok(tmp_path: Path, capsys) -> None:
    make_wheel(tmp_path, GOOD, ["mypkg/core.so", "mypkg-1.0.0.dist-info/METADATA"])
    code, out = run_wheels(
        tmp_path,
        capsys,
        "--expect",
        "1",
        "--python-tag",
        "cp315",
        "--platform",
        "linux",
        "--compiled",
    )
    assert code == 0, out


def test_given_dependency_wheel_mixed_when_wheels_then_error(
    tmp_path: Path, capsys
) -> None:
    make_wheel(tmp_path, GOOD, ["mypkg/core.so"])
    make_wheel(tmp_path, GOOD.replace("mypkg", "other_lib"), ["other_lib/x.so"])
    code, out = run_wheels(
        tmp_path, capsys, "--expect", "1", "--forbid-name", "other-lib"
    )
    assert code == 1
    assert {"count", "mixed"} <= kinds(out)


def test_given_plain_linux_tag_when_wheels_then_manylinux_error(
    tmp_path: Path, capsys
) -> None:
    make_wheel(tmp_path, "mypkg-1.0.0-cp315-cp315-linux_x86_64.whl", ["mypkg/core.so"])
    code, out = run_wheels(tmp_path, capsys, "--platform", "linux")
    assert code == 1
    assert "tag" in kinds(out)


def test_given_wrong_python_tag_when_wheels_then_error(tmp_path: Path, capsys) -> None:
    make_wheel(tmp_path, "mypkg-1.0.0-cp314-cp314-win_amd64.whl", ["mypkg/core.pyd"])
    code, out = run_wheels(
        tmp_path, capsys, "--python-tag", "cp315", "--platform", "windows"
    )
    assert code == 1
    assert "tag" in kinds(out)


def test_given_source_in_compiled_wheel_when_wheels_then_leak_error(
    tmp_path: Path, capsys
) -> None:
    make_wheel(tmp_path, GOOD, ["mypkg/core.so", "mypkg/core.py"])
    code, out = run_wheels(tmp_path, capsys, "--compiled")
    assert code == 1
    assert "leak" in kinds(out)


def test_given_pure_python_wheel_when_compiled_then_extension_error(
    tmp_path: Path, capsys
) -> None:
    make_wheel(tmp_path, "mypkg-1.0.0-py3-none-any.whl", ["mypkg/core.py"])
    code, out = run_wheels(tmp_path, capsys, "--compiled")
    assert code == 1
    assert {"leak", "extension"} <= kinds(out)


def test_given_readelf_missing_when_tree_then_symbols_skipped(
    tmp_path: Path, capsys, monkeypatch
) -> None:
    make_install(tmp_path)
    (tmp_path / "mypkg" / "core.cpython-315-x86_64-linux-gnu.so").write_bytes(
        b"\x7fELF...."
    )
    monkeypatch.setattr(artifact_check, "which", lambda name: None)
    code, out = run_tree(tmp_path, capsys)
    assert code == 0, out
    assert {"symbols"} == kinds(out, "skipped")


def test_given_readelf_timeout_when_tree_then_symbols_skipped(
    tmp_path: Path, capsys, monkeypatch
) -> None:
    make_install(tmp_path)
    (tmp_path / "mypkg" / "core.cpython-315-x86_64-linux-gnu.so").write_bytes(
        b"\x7fELF...."
    )

    def hang(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="readelf", timeout=60)

    monkeypatch.setattr(artifact_check, "which", lambda name: "readelf")
    monkeypatch.setattr(artifact_check, "run_process", hang)
    code, out = run_tree(tmp_path, capsys)
    assert code == 0, out
    assert any("시간 초과" in s["message"] for s in out["skipped"])


def test_given_unparsable_source_when_tree_then_skipped_recorded(
    tmp_path: Path, capsys
) -> None:
    make_install(tmp_path)
    src = tmp_path / "src"
    src.mkdir()
    (src / "bad.py").write_text("def (:\n", encoding="utf-8")
    code, out = run_tree(tmp_path, capsys, "--source", str(src))
    assert code == 0, out
    assert "docstring" in kinds(out, "skipped")


def test_given_bom_source_when_tree_then_docstring_still_checked(
    tmp_path: Path, capsys
) -> None:
    make_install(tmp_path)
    src = tmp_path / "src"
    src.mkdir()
    (src / "mod.py").write_bytes(
        b"\xef\xbb\xbf" + '"""재접속 대기 워커 모듈 설명."""\n'.encode()
    )
    so = tmp_path / "mypkg" / "core.cpython-315-x86_64-linux-gnu.so"
    so.write_bytes("재접속 대기 워커 모듈 설명.".encode())
    code, out = run_tree(tmp_path, capsys, "--source", str(src))
    assert code == 1
    assert "string" in kinds(out)


def test_given_similar_prefix_wheel_when_wheels_then_not_flagged(
    tmp_path: Path, capsys
) -> None:
    make_wheel(tmp_path, GOOD, ["mypkg/core.so"])
    make_wheel(tmp_path, GOOD.replace("mypkg", "other_library"), ["x.so"])
    code, out = run_wheels(tmp_path, capsys, "--forbid-name", "other-lib")
    assert code == 0, out
