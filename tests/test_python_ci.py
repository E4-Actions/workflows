"""python-ci.yml v2: PR 직접 진입·작업 브랜치 검사 갈림, 토큰 나눔, PR 코드 격리, App 토큰 직렬 병합."""

from __future__ import annotations

import os
import re
import shutil
import subprocess

import pytest
import workflow_graph as graph

TEXT = (graph.WF_DIR / "python-ci.yml").read_text(encoding="utf-8")
JOBS = graph.jobs("python-ci")
CALLER = {
    "contents": "read",
    "pull-requests": "write",
    "issues": "write",
    "statuses": "write",
    "actions": "write",
}
MERGE_HEAD = graph.WF_DIR.parent.parent / "scripts" / "merge_head.sh"
BASH = shutil.which("bash")


def steps(job):
    """step 본문 목록(앞의 `- ` 포함)."""
    return re.split(
        r"^      - ", JOBS[job].split("    steps:\n", 1)[1], flags=re.MULTILINE
    )[1:]


def step(job, name):
    return next(s for s in steps(job) if f"name: {name}" in s)


def script(body):
    block = re.search(
        r"^ +run: (?:\|\n((?:          .*\n|\n)+)|(.*))",
        body + "\n",
        flags=re.MULTILINE,
    )
    return (
        re.sub(r"^ {10}", "", block.group(1), flags=re.MULTILINE)
        if block.group(1)
        else block.group(2)
    )


def bash(text, cwd, **env):
    return subprocess.run(
        [BASH, "-c", text],
        cwd=cwd,
        env=os.environ | env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )


def run(pr_number="", *, run_ci="true", auto_merge="true", fail=()):
    values = {"inputs.pr_number": pr_number}
    outputs = {"prepare": {"run_ci": run_ci, "auto_merge": auto_merge}}
    result = graph.simulate("python-ci", values, fail=fail, outputs=outputs)
    return {j for j, r in result.items() if r == "success"}


def test_ci_wake_is_removed():
    assert not (graph.WF_DIR / "ci-wake.yml").exists()


def test_pr_event_runs_full_pipeline_and_serial_merge():
    assert run("12") == {"prepare", "plan", "check", "merge"}


def test_draft_pr_skips_merge_when_ci_passes():
    assert run("12", auto_merge="false") == {"prepare", "plan", "check"}


def test_fork_pr_skips_plan_check_and_merge_when_prepare_succeeds():
    assert run("12", run_ci="false", auto_merge="false") == {"prepare"}


def test_manual_branch_dispatch_only_runs_plan_and_check():
    assert run("") == {"plan", "check"}


@pytest.mark.parametrize("broken", ["prepare", "plan", "check"])
def test_failure_still_runs_merge_to_record_status(broken):
    assert "merge" in run("12", fail=(broken,))


def test_permissions_fit_documented_caller():
    assert graph.permission_excess("python-ci", CALLER) == []


def test_only_the_check_job_runs_pr_code_and_it_can_only_read():
    assert graph.granted(JOBS["check"]) == graph.granted(JOBS["plan"]) == {
        "contents": "read"
    }
    for name in ("prepare", "merge"):
        checkouts = [s for s in steps(name) if "actions/checkout" in s]
        assert checkouts and all(
            "repository: E4-Actions/workflows" in s for s in checkouts
        ), name
        assert (
            "app_config" not in JOBS[name]
            and "merge_head" not in JOBS[name]
            and "uv " not in JOBS[name]
        ), name
    ran = [
        script(s)
        for s in steps("plan")
        if re.search(r"^ +run:", s, flags=re.MULTILINE)
    ]
    assert ran and all(
        re.match(r"(bash|python3 -I) \.workflows/scripts/", r) for r in ran
    )


def test_result_comes_from_trusted_jobs_not_from_pr_code():
    assert "outputs:" not in JOBS["check"].split("steps:")[0]
    assert "group: merge-main" in JOBS["merge"]
    assert "cancel-in-progress: false" in JOBS["merge"]
    assert "require_merge_token: 'true'" in step("merge", "결과 기록·병합")


def test_helpers_and_pr_files_live_in_separate_folders():
    for name in ("plan", "check"):
        paths = re.findall(r"^          path: (.*)$", JOBS[name], flags=re.MULTILINE)
        assert paths == [".workflows", "app"], name
        assert JOBS[name].count("persist-credentials: false") == 2, name


def test_each_secret_is_visible_in_one_place():
    where = {
        (job, re.search(r"name: (.*)", s).group(1), secret)
        for job in JOBS
        if "    steps:\n" in JOBS[job]
        for s in steps(job)
        for secret in re.findall(r"secrets\.(\w+)", s)
    }
    assert where == {
        ("prepare", "병합용 App secret 확인", "dist_app_id"),
        ("prepare", "병합용 App secret 확인", "dist_app_private_key"),
        ("check", "비공개 의존 받기", "git_credentials"),
        ("merge", "병합용 App 토큰 발급", "dist_app_id"),
        ("merge", "병합용 App 토큰 발급", "dist_app_private_key"),
    }


def _git(repo, *args):
    r = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return r.stdout.strip()


@pytest.mark.skipif(BASH is None, reason="bash 필요")
def test_merge_head_merges_or_stops_on_conflict(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    (repo / "a.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD")

    _git(repo, "checkout", "-b", "feat")
    (repo / "b.txt").write_text("feat\n", encoding="utf-8")
    _git(repo, "add", "b.txt")
    _git(repo, "commit", "-m", "feat")
    head = _git(repo, "rev-parse", "HEAD")

    _git(repo, "checkout", "main")
    out = tmp_path / "out"
    r = bash(f"bash {MERGE_HEAD} {repo} {head}", tmp_path, GITHUB_OUTPUT=str(out))
    assert r.returncode == 0, r.stderr
    assert f"base_sha={base}" in out.read_text(encoding="utf-8")
    assert f"head_sha={head}" in out.read_text(encoding="utf-8")
