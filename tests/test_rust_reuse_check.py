"""rust_reuse_check.py 단위 테스트: 개발판 아카이브·이미지 검증 및 안전 추출."""

from __future__ import annotations

import hashlib
import json
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "rust_reuse_check.py"
sys.path.insert(0, str(SCRIPT.parent))

import rust_reuse_check as rc_mod

SHA = "a" * 40
LABEL = "v0.2.0.dev3-gaaaaaaa"
CONFIG = {
    "binary": "my-app",
    "image": "ghcr.io/o/my-app",
    "image_platforms": "linux/amd64,linux/arm64",
    "archive_tags": {
        "bin-Linux": "linux-x86_64.tar.gz",
        "bin-Linux-arm64": "linux-arm64.tar.gz",
        "bin-Windows": "windows-x86_64.zip",
    },
}


def _make_tar(path: Path, member: str, data: bytes) -> str:
    tmp_file = path.parent / "_tmp_member"
    tmp_file.write_bytes(data)
    with tarfile.open(path, "w:gz") as tf:
        tf.add(tmp_file, arcname=member)
    tmp_file.unlink()
    return f"sha256:{hashlib.sha256(path.read_bytes()).hexdigest()}"


def _make_zip(path: Path, member: str, data: bytes) -> str:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(member, data)
    return f"sha256:{hashlib.sha256(path.read_bytes()).hexdigest()}"


def test_extract_binary_tar_and_zip(tmp_path):
    tgz = tmp_path / "my-app-v1-linux-x86_64.tar.gz"
    _make_tar(tgz, "my-app", b"\x7fELFbin")
    out_linux = rc_mod.extract_binary(tgz, tmp_path / "out-linux", "my-app", is_windows=False)
    assert out_linux.read_bytes() == b"\x7fELFbin"

    zpath = tmp_path / "my-app-v1-windows-x86_64.zip"
    _make_zip(zpath, "my-app.exe", b"MZbin")
    out_win = rc_mod.extract_binary(zpath, tmp_path / "out-win", "my-app", is_windows=True)
    assert out_win.read_bytes() == b"MZbin"


def test_extract_binary_rejects_traversal(tmp_path):
    tgz = tmp_path / "evil.tar.gz"
    _make_tar(tgz, "../my-app", b"bad")
    with pytest.raises(rc_mod.NotReusable, match="안전하지 않은"):
        rc_mod.extract_binary(tgz, tmp_path / "out", "my-app", is_windows=False)


def test_main_succeeds_with_matching_dev_release_and_image(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/my-app")
    monkeypatch.setenv("CONFIG", json.dumps(CONFIG))

    src = tmp_path / "src"
    src.mkdir()
    d_x64 = _make_tar(src / f"my-app-{LABEL}-linux-x86_64.tar.gz", "my-app", b"\x7fELFx64")
    d_arm = _make_tar(src / f"my-app-{LABEL}-linux-arm64.tar.gz", "my-app", b"\x7fELFarm")
    d_win = _make_zip(src / f"my-app-{LABEL}-windows-x86_64.zip", "my-app.exe", b"MZwin")

    assets = [
        {"name": f"my-app-{LABEL}-linux-x86_64.tar.gz", "state": "uploaded", "digest": d_x64},
        {"name": f"my-app-{LABEL}-linux-arm64.tar.gz", "state": "uploaded", "digest": d_arm},
        {"name": f"my-app-{LABEL}-windows-x86_64.zip", "state": "uploaded", "digest": d_win},
    ]

    def fake_run(cmd: list[str]) -> str:
        if cmd[:3] == ["gh", "api", f"repos/o/my-app/releases/tags/{LABEL}"]:
            return json.dumps({"draft": False, "prerelease": True, "assets": assets})
        if cmd[:3] == ["gh", "api", f"repos/o/my-app/commits/refs/tags/{LABEL}"]:
            return json.dumps({"sha": SHA})
        if cmd[:3] == ["gh", "release", "download"]:
            name = cmd[cmd.index("--pattern") + 1]
            dest = Path(cmd[cmd.index("--dir") + 1])
            (dest / name).write_bytes((src / name).read_bytes())
            return ""
        if cmd[:4] == ["docker", "buildx", "imagetools", "inspect"]:
            ref = cmd[4]
            if ref == f"ghcr.io/o/my-app:{LABEL}":
                return json.dumps({"manifests": [{"digest": "sha256:amd"}, {"digest": "sha256:arm"}]})
            if ref == "ghcr.io/o/my-app@sha256:amd":
                return json.dumps(
                    {
                        "os": "linux",
                        "architecture": "amd64",
                        "config": {"Labels": {rc_mod.REVISION: SHA, rc_mod.VERSION: "0.2.0-dev.3+gaaaaaaa"}},
                    }
                )
            if ref == "ghcr.io/o/my-app@sha256:arm":
                return json.dumps(
                    {
                        "os": "linux",
                        "architecture": "arm64",
                        "config": {"Labels": {rc_mod.REVISION: SHA, rc_mod.VERSION: "0.2.0-dev.3+gaaaaaaa"}},
                    }
                )
        raise AssertionError(f"unexpected cmd: {cmd}")

    out_dir = tmp_path / "out"
    code = rc_mod.main(
        ["check", "--sha", SHA, "--label", LABEL, "--version", "0.2.0-dev.3+gaaaaaaa", "--out", str(out_dir)],
        run=fake_run,
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["reuse"] == "true"
    assert json.loads(payload["image_sources"]) == {"linux/amd64": "sha256:amd", "linux/arm64": "sha256:arm"}
    assert (out_dir / "bin-Linux" / "my-app").read_bytes() == b"\x7fELFx64"
    assert (out_dir / "bin-Linux-arm64" / "my-app").read_bytes() == b"\x7fELFarm"
    assert (out_dir / "bin-Windows" / "my-app.exe").read_bytes() == b"MZwin"


def test_main_fails_on_commit_mismatch(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/my-app")
    monkeypatch.setenv("CONFIG", json.dumps(CONFIG))

    def fake_run(cmd: list[str]) -> str:
        if "releases/tags" in cmd[2]:
            return json.dumps({"draft": False, "prerelease": True, "assets": []})
        return json.dumps({"sha": "b" * 40})

    code = rc_mod.main(["check", "--sha", SHA, "--label", LABEL, "--out", str(tmp_path / "out")], run=fake_run)
    assert code == 1
