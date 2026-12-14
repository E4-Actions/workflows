"""promote_wheel.py: 개발판 → 정식판 판 번호 교체(wheel 파일·설치된 패키지)와 변조 감지."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "promote_wheel.py"
sys.path.insert(0, str(SCRIPT.parent))

import promote_wheel

DEV, REL = "0.3.1.dev2", "0.3.1"
# 본문에도 같은 문자열을 둠: 머리말만 바뀌어야 함
METADATA = f"Metadata-Version: 2.4\nName: my-app\nVersion: {DEV}\nSummary: x\n\n# 설명\nVersion: {DEV}\n".encode()
INFO = f"my_app-{DEV}.dist-info"
NAME = f"my_app-{DEV}-py3-none-any.whl"


def make_wheel(folder: Path, *, metadata: bytes = METADATA, extra: dict[str, bytes] | None = None, folders: bool = True) -> Path:
    """실행 파일·폴더 항목·data 폴더가 든 wheel. 시각과 권한은 항목마다 다르게."""
    files = {
        "my_app/__init__.py": b"import importlib.metadata as m\nVERSION = m.version('my-app')\n",
        "my_app/tool.sh": b"#!/bin/sh\n",
        f"my_app-{DEV}.data/data/share/my_app.txt": b"share\r\n",
        f"{INFO}/WHEEL": b"Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        f"{INFO}/METADATA": metadata,
    } | (extra or {})
    record = [[n, promote_wheel.digest(d), str(len(d))] for n, d in files.items()] + [[f"{INFO}/RECORD", "", ""]]
    files[f"{INFO}/RECORD"] = promote_wheel.write_record(record, b"\n")
    path = folder / NAME
    with zipfile.ZipFile(path, "w") as archive:
        if folders:
            entry = zipfile.ZipInfo("my_app/", (2026, 1, 2, 3, 4, 6))
            entry.external_attr = 0o40755 << 16 | 0x10
            archive.writestr(entry, b"")
        for i, (name, data) in enumerate(files.items()):
            entry = zipfile.ZipInfo(name, (2026, 1, 2, 3, 4, 2 * i))
            entry.external_attr = (0o100755 if name.endswith(".sh") else 0o100644) << 16
            entry.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(entry, data)
    return path


def rewrite(source: Path, target: Path, changes: dict[str, bytes] | None = None, mode: dict[str, int] | None = None) -> Path:
    """일부 항목의 내용·권한만 바꾼 사본(변조 흉내)."""
    with zipfile.ZipFile(source) as old, zipfile.ZipFile(target, "w") as new:
        for info in old.infolist():
            data = (changes or {}).get(info.filename, old.read(info))
            if info.filename in (mode or {}):
                info.external_attr = mode[info.filename] << 16
            new.writestr(info, data)
    return target


def promote(wheel: Path, out: Path) -> int:
    return promote_wheel.main(["wheel", "--from", DEV, "--to", REL, "--out", str(out), str(wheel)])


@pytest.mark.parametrize("folders", [True, False])
def test_only_version_changes(tmp_path, capsys, folders):
    source = make_wheel(tmp_path, folders=folders)
    before = source.read_bytes()
    assert promote(source, tmp_path / "out") == 0
    target = Path(json.loads(capsys.readouterr().out)[0])
    assert target.name == "my_app-0.3.1-py3-none-any.whl"
    assert source.read_bytes() == before
    with zipfile.ZipFile(source) as old, zipfile.ZipFile(target) as new:
        assert [n.replace(f"-{DEV}.", f"-{REL}.", 1) for n in old.namelist()] == new.namelist()
        for a, b in zip(old.infolist(), new.infolist(), strict=True):
            assert (a.external_attr, a.date_time, a.compress_type) == (b.external_attr, b.date_time, b.compress_type)
            if not a.filename.endswith(("METADATA", "RECORD")):
                assert old.read(a) == new.read(b)
        got = new.read("my_app-0.3.1.dist-info/METADATA").decode()
    assert got == f"Metadata-Version: 2.4\nName: my-app\nVersion: {REL}\nSummary: x\n\n# 설명\nVersion: {DEV}\n"


def test_crlf_metadata_keeps_line_endings(tmp_path):
    assert promote(make_wheel(tmp_path, metadata=METADATA.replace(b"\n", b"\r\n")), tmp_path / "out") == 0
    with zipfile.ZipFile(tmp_path / "out" / "my_app-0.3.1-py3-none-any.whl") as archive:
        assert b"\r\nVersion: 0.3.1\r\nSummary" in archive.read("my_app-0.3.1.dist-info/METADATA")


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"metadata": METADATA.replace(b"Version: 0.3.1.dev2\nSummary", b"Summary")}, "0개"),
        ({"metadata": METADATA.replace(b"Summary: x", b"Version: 0.3.1.dev2")}, "2개"),
        ({"metadata": METADATA.replace(b"dev2\nSummary", b"dev3\nSummary")}, "0.3.1.dev3"),
        ({"extra": {f"{INFO}/RECORD.jws": b"{}"}}, "서명"),
        ({"extra": {"other-1.0.dist-info/METADATA": b""}}, "2개"),
    ],
)
def test_unexpected_wheel_is_refused(tmp_path, capsys, kwargs, reason):
    assert promote(make_wheel(tmp_path, **kwargs), tmp_path / "out") == 1
    assert reason in capsys.readouterr().err
    assert not list((tmp_path / "out").glob("*.whl"))


def test_source_not_matching_its_record_is_refused(tmp_path, capsys):
    broken = tmp_path / "broken"
    broken.mkdir()
    bad = rewrite(make_wheel(tmp_path), broken / NAME, {"my_app/tool.sh": b"#!/bin/ba\n"})
    assert promote(bad, tmp_path / "out") == 1
    assert "my_app/tool.sh" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("changes", "mode"),
    [
        ({"my_app/tool.sh": b"#!/bin/xx\n"}, None),
        (None, {"my_app/tool.sh": 0o100644}),
        ({f"my_app-{REL}.dist-info/METADATA": METADATA}, None),
        ({f"my_app-{REL}.dist-info/RECORD": b"my_app/__init__.py,,\n"}, None),
    ],
)
def test_compare_detects_tampering(tmp_path, changes, mode):
    source = make_wheel(tmp_path)
    assert promote(source, tmp_path / "out") == 0
    good = tmp_path / "out" / "my_app-0.3.1-py3-none-any.whl"
    assert promote_wheel.compare_wheels(source, good, DEV, REL) == 4
    bad = rewrite(good, tmp_path / "bad.whl", changes, mode)
    with pytest.raises(promote_wheel.PromoteError):
        promote_wheel.compare_wheels(source, bad, DEV, REL)


def test_usage_errors(tmp_path):
    wheel = make_wheel(tmp_path)
    assert promote_wheel.main(["wheel", "--from", DEV, "--to", DEV, "--out", str(tmp_path / "o"), str(wheel)]) == 2
    assert promote(tmp_path / "none.whl", tmp_path / "o") == 2


# --- 설치된 패키지 ---


def install(wheel: Path, site: Path) -> None:
    """설치 도구로 실제 설치(파일 배치·RECORD 를 흉내 내지 않음)."""
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv 없음")
    subprocess.run(
        [uv, "pip", "install", "--quiet", "--offline", "--no-deps", "--python", sys.executable, "--target", str(site), str(wheel)],
        check=True, capture_output=True, timeout=60,
    )


def installed_version(site: Path) -> str:
    code = "import sys; sys.path.insert(0, sys.argv[1]); import my_app; print(my_app.VERSION)"
    done = subprocess.run(
        [sys.executable, "-B", "-c", code, str(site)], capture_output=True, text=True, encoding="utf-8", timeout=30, check=True
    )
    return done.stdout.strip()


def promote_site(site: Path) -> subprocess.CompletedProcess[str]:
    """이미지 안에서와 같은 실행 방식(`-B -I`)."""
    return subprocess.run(
        [sys.executable, "-B", "-I", str(SCRIPT), "installed", "--dist", "my-app", "--from", DEV, "--to", REL, "--site", str(site)],
        capture_output=True, text=True, encoding="utf-8", timeout=30, check=False,
    )


@pytest.fixture
def site(tmp_path):
    folder = tmp_path / "site"
    install(make_wheel(tmp_path), folder)
    return folder


def test_promoted_wheel_installs_as_release(tmp_path):
    assert promote(make_wheel(tmp_path), tmp_path / "out") == 0
    install(next((tmp_path / "out").glob("*.whl")), tmp_path / "site")
    assert installed_version(tmp_path / "site") == REL


def test_installed_package_becomes_release(site):
    assert installed_version(site) == DEV
    outside = {p: p.read_bytes() for p in site.rglob("*") if p.is_file() and ".dist-info" not in str(p)}
    done = promote_site(site)
    assert done.returncode == 0, done.stderr
    assert installed_version(site) == REL
    assert {p: p.read_bytes() for p in site.rglob("*") if p.is_file() and ".dist-info" not in str(p)} == outside
    info = site / f"my_app-{REL}.dist-info"
    assert [p.name for p in site.glob("*.dist-info")] == [info.name]
    rows = {p: (h, s) for p, h, s in promote_wheel.read_record((info / "RECORD").read_bytes())}
    metadata = (info / "METADATA").read_bytes()
    assert rows[f"{info.name}/METADATA"] == (promote_wheel.digest(metadata), str(len(metadata)))
    assert not any(DEV in path for path in rows)


def test_installed_file_changed_after_install_is_refused(site):
    (site / "my_app" / "tool.sh").write_bytes(b"#!/bin/xx\n")
    done = promote_site(site)
    assert done.returncode == 1 and "tool.sh" in done.stderr
    assert (site / INFO).is_dir()


def test_file_removed_by_image_build_is_allowed(site):
    (site / "my_app" / "tool.sh").unlink()
    done = promote_site(site)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)["absent"] == 1


def test_installed_version_must_match(site):
    assert promote_site(site).returncode == 0
    again = promote_site(site)  # 이미 정식판
    assert again.returncode == 1 and (site / f"my_app-{REL}.dist-info").is_dir()
