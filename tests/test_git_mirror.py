"""git_mirror.py: 비공개 의존을 토큰으로 받아 토큰 없는 로컬 사본으로 바꾸기."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "git_mirror.py"
TOKEN = "tok-abc123"


def git(*args, cwd=None, env=None):
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@invalid", *args], cwd=cwd, env=os.environ | (env or {}),
        capture_output=True, text=True, encoding="utf-8", timeout=30, check=False,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


@pytest.fixture
def server(tmp_path):
    """`<서버>/o/dep` 저장소 하나. 커밋 두 개(첫 커밋은 브랜치 끝이 아님)."""
    repo = tmp_path / "server" / "o" / "dep"
    repo.mkdir(parents=True)
    git("init", "-q", "-b", "main", cwd=repo)
    for n in ("1", "2"):
        (repo / "f").write_text(n, encoding="utf-8")
        git("add", "f", cwd=repo)
        git("commit", "-qm", n, cwd=repo)
    return (tmp_path / "server").as_uri()


def run(tmp_path, credentials, server="https://github.invalid"):
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "--dest", str(tmp_path / "m"), "--server", server],
        env=os.environ | {"GIT_CREDENTIALS": credentials}, capture_output=True, text=True, encoding="utf-8",
        timeout=60, check=False,
    )


def test_original_address_reads_the_local_copy_without_token(tmp_path, server):
    done = run(tmp_path, f"\n o/dep={TOKEN} \n", server)
    assert done.returncode == 0, done.stderr
    old = git("rev-parse", "main~1", cwd=tmp_path / "server/o/dep")
    (tmp_path / "server").rename(tmp_path / "gone")
    config = {"GIT_CONFIG_GLOBAL": str(tmp_path / "m" / "gitconfig")}
    work = tmp_path / "work"
    git("init", "-q", str(work))
    for address in (f"{server}/o/dep", f"{server}/o/dep.git"):
        git("fetch", "-q", address, old, cwd=work, env=config)  # 브랜치 끝이 아닌 커밋
    assert git("show", f"{old}:f", cwd=work) == "1"


def test_token_is_masked_and_never_written(tmp_path, server):
    done = run(tmp_path, f"o/dep={TOKEN}", server)
    masks = [line.removeprefix("::add-mask::") for line in done.stdout.splitlines()]
    assert masks[0] == TOKEN and len(masks) == 2
    assert not any(secret in done.stderr for secret in masks)
    for path in (tmp_path / "m").rglob("*"):
        if path.is_file():
            assert not any(secret.encode() in path.read_bytes() for secret in masks), path


def test_no_credentials_gives_empty_config(tmp_path):
    assert run(tmp_path, "").returncode == 0
    assert (tmp_path / "m" / "gitconfig").read_text(encoding="utf-8") == ""


@pytest.mark.parametrize(
    "line", ["o/dep=", "o/dep", f"dep={TOKEN}", f"../x/dep={TOKEN}", f"o/dep={TOKEN} x", f"o/dep={TOKEN}\no/dep={TOKEN}"]
)
def test_bad_line_fails_without_showing_the_token(tmp_path, line):
    done = run(tmp_path, line)
    assert done.returncode == 1 and "git_credentials" in done.stderr
    assert TOKEN not in done.stdout + done.stderr


def test_unreachable_repo_names_the_repo_only(tmp_path, server):
    done = run(tmp_path, f"o/none={TOKEN}", server)
    assert done.returncode == 1 and "o/none" in done.stderr and TOKEN not in done.stderr
