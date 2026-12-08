"""scripts/setup-gh.sh 시험: 실제 다운로드 대신 file:// 가짜 릴리스를 쓴다."""

from __future__ import annotations

import hashlib
import io
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "setup-gh.sh"
TOOLS = ["bash", "curl", "tar", "sha256sum", "uname", "mktemp", "cut", "sleep", "rm", "mkdir", "cp", "chmod", "cat", "gzip"]

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or shutil.which("curl") is None, reason="Linux + curl 필요"
)


def make_release(root: Path, version: str = "9.9.9", arch: str = "amd64") -> tuple[str, str]:
    """가짜 릴리스 폴더를 만들고 (base_url, sha256) 을 돌려준다."""
    name = f"gh_{version}_linux_{arch}"
    rel = root / "rel"
    rel.mkdir()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        data = b"#!/bin/sh\necho gh version fake\n"
        info = tarfile.TarInfo(f"{name}/bin/gh")
        info.size = len(data)
        info.mode = 0o755
        tar.addfile(info, io.BytesIO(data))
    blob = buf.getvalue()
    (rel / f"{name}.tar.gz").write_bytes(blob)
    return rel.as_uri(), hashlib.sha256(blob).hexdigest()


def run(
    tmp: Path, *, with_gh: bool, env_extra: dict[str, str], machine: str | None = None
) -> tuple[subprocess.CompletedProcess, Path, Path]:
    bindir = tmp / "tools"
    bindir.mkdir()
    for tool in TOOLS:
        found = shutil.which(tool)
        assert found, tool
        (bindir / tool).symlink_to(found)
    if machine is not None:
        # uname -m 만 바꾼 가짜(arch 고르기 분기 시험용)
        (bindir / "uname").unlink()
        (bindir / "uname").write_text(f'#!/bin/sh\nif [ "$1" = -m ]; then echo {machine}; else echo Linux; fi\n')
        (bindir / "uname").chmod(0o755)
    if with_gh:
        (bindir / "gh").write_text("#!/bin/sh\necho gh preinstalled\n")
        (bindir / "gh").chmod(0o755)
    runner_temp = tmp / "runner"
    runner_temp.mkdir()
    gh_path = tmp / "github_path"
    gh_path.write_text("")
    env = {"PATH": str(bindir), "RUNNER_TEMP": str(runner_temp), "GITHUB_PATH": str(gh_path), **env_extra}
    result = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True)
    return result, runner_temp, gh_path


def test_skips_when_gh_exists(tmp_path: Path) -> None:
    result, runner_temp, gh_path = run(tmp_path, with_gh=True, env_extra={})
    assert result.returncode == 0, result.stderr
    assert not (runner_temp / "gh").exists()
    assert gh_path.read_text() == ""


def test_installs_and_adds_path(tmp_path: Path) -> None:
    base, digest = make_release(tmp_path)
    env = {"SETUP_GH_VERSION": "9.9.9", "SETUP_GH_BASE_URL": base, "SETUP_GH_SHA256": digest, "SETUP_GH_ARCH": "amd64"}
    result, runner_temp, gh_path = run(tmp_path, with_gh=False, env_extra=env)
    assert result.returncode == 0, result.stderr
    gh = runner_temp / "gh" / "bin" / "gh"
    assert os.access(gh, os.X_OK)
    assert gh_path.read_text().split() == [str(runner_temp / "gh" / "bin")]
    assert not list(runner_temp.glob("setup-gh.*"))


def test_checksum_mismatch_fails(tmp_path: Path) -> None:
    base, _ = make_release(tmp_path)
    env = {"SETUP_GH_VERSION": "9.9.9", "SETUP_GH_BASE_URL": base, "SETUP_GH_SHA256": "0" * 64, "SETUP_GH_ARCH": "amd64"}
    result, runner_temp, gh_path = run(tmp_path, with_gh=False, env_extra=env)
    assert result.returncode != 0
    assert "sha256 불일치" in result.stderr
    assert not (runner_temp / "gh").exists()
    assert gh_path.read_text() == ""


def test_download_failure_fails(tmp_path: Path) -> None:
    env = {
        "SETUP_GH_VERSION": "9.9.9",
        "SETUP_GH_BASE_URL": (tmp_path / "none").as_uri(),
        "SETUP_GH_ARCH": "amd64",
    }
    result, _, _ = run(tmp_path, with_gh=False, env_extra=env)
    assert result.returncode != 0
    assert "받지 못했다" in result.stderr


def test_unsupported_arch_fails(tmp_path: Path) -> None:
    result, _, _ = run(tmp_path, with_gh=False, env_extra={"SETUP_GH_ARCH": "riscv"})
    assert result.returncode != 0
    assert "지원하지 않는 arch" in result.stderr


# 공식 gh_2.106.1_checksums.txt 의 값. 스크립트 상수를 바꾸거나 arch 끼리 뒤바꾸면 여기서 잡힌다
@pytest.mark.parametrize(
    ("machine", "arch", "want"),
    [
        ("x86_64", "amd64", "1bbab1a7006c882dcfb729ea48dd592958b0a681b38da26692018f941955266d"),
        ("aarch64", "arm64", "b661012cb007e5bb27ddc95946c1a4280d266f93af0c99cae7623b7480b72024"),
    ],
)
def test_default_hash_follows_uname(tmp_path: Path, machine: str, arch: str, want: str) -> None:
    base, _ = make_release(tmp_path, arch=arch)
    env = {"SETUP_GH_VERSION": "9.9.9", "SETUP_GH_BASE_URL": base}
    result, _, gh_path = run(tmp_path, with_gh=False, env_extra=env, machine=machine)
    assert result.returncode != 0
    assert f"기대 {want}" in result.stderr
    assert gh_path.read_text() == ""
