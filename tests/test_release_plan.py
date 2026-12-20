"""release_plan.py: 시작 조건별로 개발판·정식판·확인만·할 일 없음을 고르는 규칙."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import release_plan

WORKFLOW = ".github/workflows/release.yml"
BASE = {
    "EVENT": "push", "REF": "refs/heads/main", "DEFAULT_BRANCH": "main", "DRY_RUN": "false",
    "NEXT": "0.3.1", "PYTHON": "0.3.1.dev2", "LABEL": "0.3.1.dev2-gbbbbbbb", "IS_RELEASE": "false",
}
TAGGED = {"NEXT": "0.3.0", "PYTHON": "0.3.0", "LABEL": "0.3.0", "IS_RELEASE": "true"}
DISPATCH = {"EVENT": "workflow_dispatch"}


@pytest.fixture
def repo(tmp_path):
    """main 과 받아 온 origin/main 이 같은 저장소. `repo(*명령)` 은 git 실행."""
    folder = tmp_path / "repo"

    def git(*args):
        done = subprocess.run(
            ["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
            check=True, timeout=30, capture_output=True, text=True, encoding="utf-8",
        )
        return done.stdout.strip()

    (folder / WORKFLOW).parent.mkdir(parents=True)
    (folder / WORKFLOW).write_text("a\n", encoding="utf-8")
    git("init", "-q", "-b", "main")
    git("add", "-A")
    git("commit", "-q", "-m", "a")
    git("tag", "v0.3.0")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    return git


@pytest.fixture
def run(tmp_path, repo, monkeypatch, capsys):
    def call(**changes):
        for key, value in (BASE | {"SHA": repo("rev-parse", "HEAD")} | changes).items():
            monkeypatch.setenv(key, value)
        out, summary = tmp_path / "out", tmp_path / "summary"
        rc = release_plan.main(["--repo", str(tmp_path / "repo"), "--github-output", str(out), "--summary", str(summary)])
        got = capsys.readouterr()
        if rc:
            return rc, got.err
        plan = json.loads(got.out)
        assert dict(line.split("=", 1) for line in out.read_text(encoding="utf-8").splitlines()) == plan
        assert plan["why"] in summary.read_text(encoding="utf-8")
        return rc, plan

    return call


@pytest.mark.parametrize(
    ("changes", "want"),
    [
        ({}, {"mode": "dev", "channel": "dev", "version": "0.3.1.dev2", "tag": "v0.3.1.dev2-gbbbbbbb", "reuse": "false", "create_tag": "false"}),
        (DISPATCH | {"DRY_RUN": "true"}, {"mode": "dry", "channel": "", "tag": "v0.3.1", "reuse": "false", "create_tag": "false"}),
        # dry run 은 작업 브랜치에서도 됨
        (DISPATCH | {"DRY_RUN": "true", "REF": "refs/heads/feat/x"}, {"mode": "dry", "channel": ""}),
        (DISPATCH, {
            "mode": "release", "channel": "release", "version": "0.3.1", "tag": "v0.3.1", "reuse": "true", "create_tag": "true",
            "dev_label": "v0.3.1.dev2-gbbbbbbb", "dev_version": "0.3.1.dev2",
        }),
        (DISPATCH | {"FORCE_FULL_BUILD": "true"}, {
            "mode": "release", "channel": "release", "version": "0.3.1", "tag": "v0.3.1", "reuse": "false", "create_tag": "true",
        }),
        (DISPATCH | {"REF": "refs/heads/release/0.3"}, {"mode": "release", "tag": "v0.3.1", "reuse": "false", "create_tag": "true"}),
        # 손으로 단 태그: 태그가 이미 있으므로 만들지 않음
        (TAGGED | {"REF": "refs/tags/v0.3.0"}, {"mode": "release", "channel": "release", "version": "0.3.0", "tag": "v0.3.0", "reuse": "false", "create_tag": "false"}),
        ({"REF": "refs/tags/v0.3.1-rc1"}, {"mode": "none", "channel": ""}),
        (TAGGED | {"REF": "refs/tags/v9.9.9"}, {"mode": "none"}),
        ({"REF": "refs/heads/feat/x"}, {"mode": "none"}),
        (TAGGED, {"mode": "none"}),
        ({"EVENT": "schedule"}, {"mode": "none"}),
    ],
)
def test_mode(run, changes, want):
    rc, plan = run(**changes)
    assert rc == 0, plan
    assert {k: plan[k] for k in want} == want


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        (DISPATCH | {"REF": "refs/heads/feat/x"}, "refs/heads/feat/x"),
        (DISPATCH | TAGGED | {"REF": "refs/tags/v0.3.0"}, "refs/tags/v0.3.0"),
        (DISPATCH | TAGGED, "이미 정식판"),
        (DISPATCH | {"REF": "refs/heads/release/0.2", "NEXT": "0.3.0"}, "v0.3.0"),
    ],
)
def test_release_is_refused(run, changes, reason):
    rc, err = run(**changes)
    assert rc == 1 and reason in err


def test_missing_environment_is_usage_error(monkeypatch):
    for key in release_plan.ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    assert release_plan.main([]) == 2


# --- 워크플로 파일이 기본 브랜치와 다른 커밋 ---


def move_main(repo, tmp_path, change):
    """지금 커밋은 두고 origin/main 만 한 커밋 앞으로. 원래 커밋의 sha 를 돌려줌."""
    folder = tmp_path / "repo" / ".github" / "workflows"
    target = repo("rev-parse", "HEAD")
    if change == "added":
        (folder / "new.yml").write_text("b\n", encoding="utf-8")
    elif change == "modified":
        (folder / "release.yml").write_text("b\n", encoding="utf-8")
    elif change == "deleted":
        (folder / "release.yml").unlink()
    else:
        (tmp_path / "repo" / "other.txt").write_text("b\n", encoding="utf-8")
    repo("add", "-A")
    repo("commit", "-q", "-m", "b")
    repo("update-ref", "refs/remotes/origin/main", "HEAD")
    repo("reset", "-q", "--hard", target)
    return target


CHANGES = ["added", "modified", "deleted"]
RELEASE_REFS = ["refs/heads/main", "refs/heads/release/0.3"]


@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("ref", RELEASE_REFS)
def test_different_workflows_stop_release_with_commands(run, repo, tmp_path, change, ref):
    sha = move_main(repo, tmp_path, change)
    rc, err = run(**DISPATCH, REF=ref)
    assert rc == 1
    commands = [f"git tag -a v0.3.1 {sha} -m v0.3.1", "git push origin v0.3.1"]
    assert len(err.splitlines()) == 1  # 주석 명령은 한 줄이어야 모두 보임
    shown = err.replace("%0A", "\n").splitlines()
    assert [line.strip() for line in shown if line.startswith("    ")] == commands
    written = (tmp_path / "summary").read_text(encoding="utf-8").splitlines()
    assert [line.strip() for line in written if line.startswith("    ")] == commands
    assert not (tmp_path / "out").exists()


def test_other_changes_on_main_do_not_stop_release(run, repo, tmp_path):
    move_main(repo, tmp_path, "unrelated")
    assert run(**DISPATCH)[0] == 0


@pytest.mark.parametrize("change", CHANGES)
def test_dry_run_only_leaves_the_guide(run, repo, tmp_path, change):
    sha = move_main(repo, tmp_path, change)
    rc, plan = run(**DISPATCH, DRY_RUN="true")
    assert rc == 0 and plan["mode"] == "dry"
    assert f"    git tag -a v0.3.1 {sha} -m v0.3.1\n" in (tmp_path / "summary").read_text(encoding="utf-8")


def test_dry_run_on_work_branch_does_not_suggest_tagging(run, repo, tmp_path):
    move_main(repo, tmp_path, "modified")
    assert run(**DISPATCH, DRY_RUN="true", REF="refs/heads/feat/x")[0] == 0
    text = (tmp_path / "summary").read_text(encoding="utf-8")
    assert "403" in text and "git tag" not in text


def test_dry_run_with_same_workflows_has_no_guide(run, tmp_path):
    assert run(**DISPATCH, DRY_RUN="true")[0] == 0
    assert "403" not in (tmp_path / "summary").read_text(encoding="utf-8")


@pytest.mark.parametrize("change", CHANGES)
def test_pushes_are_not_affected(run, repo, tmp_path, change):
    move_main(repo, tmp_path, change)
    rc, plan = run(**TAGGED, REF="refs/tags/v0.3.0")
    assert rc == 0 and plan["mode"] == "release"
    rc, plan = run()
    assert rc == 0 and plan["mode"] == "dev"


def test_unknown_default_branch_is_not_treated_as_same(run, repo):
    repo("update-ref", "-d", "refs/remotes/origin/main")
    assert run(**DISPATCH)[0] == 1
