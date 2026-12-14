"""release_plan.py: 시작 조건별로 개발판·정식판·확인만·할 일 없음을 고르는 규칙."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import release_plan

SHA = "b" * 40
BASE = {
    "EVENT": "push", "REF": "refs/heads/main", "DEFAULT_BRANCH": "main", "DRY_RUN": "false", "SHA": SHA,
    "NEXT": "0.3.1", "PYTHON": "0.3.1.dev2", "LABEL": "0.3.1.dev2-gbbbbbbb", "IS_RELEASE": "false",
}
TAGGED = {"NEXT": "0.3.0", "PYTHON": "0.3.0", "LABEL": "0.3.0", "IS_RELEASE": "true"}
DISPATCH = {"EVENT": "workflow_dispatch"}


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    repo = tmp_path / "repo"
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(["git", "init", "-q", str(repo)], check=True, timeout=30)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "a"], check=True, timeout=30)
    subprocess.run([*git, "tag", "v0.3.0"], check=True, timeout=30)

    def call(**changes):
        for key, value in (BASE | changes).items():
            monkeypatch.setenv(key, value)
        out, summary = tmp_path / "out", tmp_path / "summary"
        rc = release_plan.main(["--repo", str(repo), "--github-output", str(out), "--summary", str(summary)])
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
        ({}, {"mode": "dev", "channel": "dev", "version": "0.3.1.dev2", "tag": "0.3.1.dev2-gbbbbbbb", "reuse": "false", "create_tag": "false"}),
        (DISPATCH | {"DRY_RUN": "true"}, {"mode": "dry", "channel": "", "tag": "v0.3.1", "reuse": "false", "create_tag": "false"}),
        # dry run 은 작업 브랜치에서도 됨
        (DISPATCH | {"DRY_RUN": "true", "REF": "refs/heads/feat/x"}, {"mode": "dry", "channel": ""}),
        (DISPATCH, {
            "mode": "release", "channel": "release", "version": "0.3.1", "tag": "v0.3.1", "reuse": "true", "create_tag": "true",
            "dev_label": "0.3.1.dev2-gbbbbbbb", "dev_version": "0.3.1.dev2",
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
    for key in BASE:
        monkeypatch.delenv(key, raising=False)
    assert release_plan.main([]) == 2
