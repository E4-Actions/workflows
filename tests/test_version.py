"""version.py 테스트: 임시 git 저장소에 커밋·태그를 만들어 CLI 계약(출력 JSON·종료 코드)을 검증."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "actions" / "version" / "version.py"
spec = importlib.util.spec_from_file_location("version_tool", SCRIPT)
assert spec and spec.loader
version_tool = importlib.util.module_from_spec(spec)
sys.modules["version_tool"] = version_tool
spec.loader.exec_module(version_tool)

GIT_BASE = [
    "git",
    "-c",
    "commit.gpgsign=false",
    "-c",
    "tag.gpgsign=false",
    "-c",
    "core.hooksPath=/dev/null",
]


def git(repo: Path, *args: str) -> str:
    env_args = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    proc = subprocess.run(
        [*GIT_BASE, *env_args, "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return proc.stdout.strip()


def commit(repo: Path, subject: str, body: str = "") -> str:
    message = subject if not body else f"{subject}\n\n{body}"
    git(repo, "commit", "--allow-empty", "-m", message)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "repo"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    return path


def run(
    repo: Path, capsys: pytest.CaptureFixture[str], ref: str = "HEAD"
) -> tuple[int, dict]:
    code = version_tool.main(["--repo", str(repo), "--ref", ref])
    out = capsys.readouterr().out
    return code, json.loads(out) if out.strip() else {}


def test_no_tag_starts_at_0_1_0(repo, capsys):
    commit(repo, "chore: 초기화")
    commit(repo, "fix: 수정")
    sha = commit(repo, "feat: 기능")
    code, data = run(repo, capsys)
    assert code == 0
    assert data == {
        "next": "0.1.0",
        "label": f"0.1.0.dev3-g{sha[:7]}",
        "python": "0.1.0.dev3",
        "count": 3,
        "sha": sha,
        "is_release": False,
    }


@pytest.mark.parametrize(
    ("tag", "subject", "body", "expected"),
    [
        ("v0.2.0", "feat: 기능", "", "0.3.0"),
        ("v0.2.0", "fix: 수정", "", "0.2.1"),
        ("v0.2.0", "feat(api)!: 호환 깨짐", "", "0.3.0"),
        ("v0.2.0", "fix: 수정", "BREAKING CHANGE: 인자 변경", "0.3.0"),
        ("v1.2.3", "feat: 기능", "", "1.3.0"),
        ("v1.2.3", "fix: 수정", "", "1.2.4"),
        ("v1.2.3", "refactor!: 구조 변경", "", "2.0.0"),
        ("v1.2.3", "fix: 수정", "BREAKING-CHANGE: 변경", "2.0.0"),
        ("v1.2.3", "chore: 잡일", "", "1.2.4"),
        ("v1.2.3", "docs: 문서", "", "1.2.4"),
        ("v1.2.3", "ci: 워크플로", "", "1.2.4"),
        ("v0.2.0", "chore: 잡일", "", "0.2.1"),
        ("v0.9.0", "feat: 기능", "", "0.10.0"),
    ],
)
def test_next_version_by_commit_kind(repo, capsys, tag, subject, body, expected):
    commit(repo, "chore: 초기화")
    git(repo, "tag", "-a", tag, "-m", tag)
    commit(repo, subject, body)
    code, data = run(repo, capsys)
    assert code == 0
    assert data["next"] == expected
    assert data["python"] == f"{expected}.dev1"
    assert data["count"] == 1
    assert data["is_release"] is False


def test_highest_feature_wins_over_fix(repo, capsys):
    commit(repo, "chore: 초기화")
    git(repo, "tag", "v1.0.0")
    commit(repo, "fix: 수정")
    commit(repo, "feat: 기능")
    commit(repo, "fix: 또 수정")
    _, data = run(repo, capsys)
    assert data["next"] == "1.1.0"
    assert data["count"] == 3


def test_ref_at_release_tag_is_release(repo, capsys):
    commit(repo, "chore: 초기화")
    sha = commit(repo, "feat: 기능")
    git(repo, "tag", "-a", "v0.4.0", "-m", "v0.4.0")
    commit(repo, "fix: 이후 커밋")
    code, data = run(repo, capsys, ref="v0.4.0")
    assert code == 0
    assert data == {
        "next": "0.4.0",
        "label": "0.4.0",
        "python": "0.4.0",
        "count": 0,
        "sha": sha,
        "is_release": True,
    }


def test_head_with_zero_commits_after_tag_is_release(repo, capsys):
    commit(repo, "chore: 초기화")
    git(repo, "tag", "v2.0.0")
    _, data = run(repo, capsys)
    assert data["is_release"] is True
    assert data["count"] == 0
    assert data["python"] == "2.0.0"


def test_moving_tag_and_prerelease_tags_are_ignored(repo, capsys):
    commit(repo, "chore: 초기화")
    git(repo, "tag", "v1.0.0")
    commit(repo, "feat: 기능")
    git(repo, "tag", "v1")
    git(repo, "tag", "v2.0.0-rc1")
    git(repo, "tag", "v1.1")
    commit(repo, "fix: 수정")
    _, data = run(repo, capsys)
    assert data["next"] == "1.1.0"
    assert data["count"] == 2
    assert data["is_release"] is False


def test_higher_tag_not_merged_into_ref_is_ignored(repo, capsys):
    commit(repo, "chore: 초기화")
    git(repo, "tag", "v1.0.0")
    git(repo, "checkout", "-q", "-b", "other")
    commit(repo, "feat: 다른 가지")
    git(repo, "tag", "v1.5.0")
    git(repo, "checkout", "-q", "main")
    commit(repo, "fix: 수정")
    _, data = run(repo, capsys)
    assert data["next"] == "1.0.1"


def test_older_ref_uses_its_own_history(repo, capsys):
    first = commit(repo, "chore: 초기화")
    git(repo, "tag", "v0.1.0")
    old = commit(repo, "fix: 수정")
    commit(repo, "feat: 기능")
    git(repo, "tag", "v0.2.0")
    _, data = run(repo, capsys, ref=old)
    assert data["next"] == "0.1.1"
    assert data["sha"] == old
    assert data["sha"] != first


def test_github_output_file_gets_key_value_lines(repo, tmp_path):
    commit(repo, "chore: 초기화")
    git(repo, "tag", "v1.0.0")
    out = tmp_path / "gh_output"
    code = version_tool.main(["--repo", str(repo), "--github-output", str(out)])
    assert code == 0
    lines = out.read_text(encoding="utf-8").splitlines()
    assert "next=1.0.0" in lines
    assert "is_release=true" in lines
    assert "count=0" in lines


def test_shallow_clone_fails(repo, tmp_path, capsys):
    commit(repo, "chore: 초기화")
    commit(repo, "feat: 기능")
    commit(repo, "fix: 수정")
    shallow = tmp_path / "shallow"
    subprocess.run(
        ["git", "clone", "-q", "--depth", "1", repo.as_uri(), str(shallow)],
        check=True,
        capture_output=True,
    )
    code = version_tool.main(["--repo", str(shallow)])
    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert "fetch-depth" in captured.err


def test_unknown_ref_fails(repo, capsys):
    commit(repo, "chore: 초기화")
    code, data = run(repo, capsys, ref="no-such-ref")
    assert code == 1
    assert data == {}


def test_move_and_candidate_tags_are_not_base(repo, capsys):
    """이동 태그 v1·후보 태그 next 가 최신 커밋에 있어도 기준 태그는 정식 vX.Y.Z 다."""
    commit(repo, "chore: 초기화")
    git(repo, "tag", "-a", "v1.8.1", "-m", "v1.8.1")
    commit(repo, "fix: 수정")
    git(repo, "tag", "v1")
    git(repo, "tag", "next")
    _, data = run(repo, capsys)
    assert data["next"] == "1.8.2"
    assert data["count"] == 1
    assert data["is_release"] is False
