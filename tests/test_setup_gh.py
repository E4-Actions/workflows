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


def run(tmp: Path, *, with_gh: bool, env_extra: dict[str, str]) -> tuple[subprocess.CompletedProcess, Path, Path]:
    bindir = tmp / "tools"
    bindir.mkdir()
    for tool in TOOLS:
        found = shutil.which(tool)
        assert found, tool
        (bindir / tool).symlink_to(found)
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
