"""rust-ci.yml 구조·보안·그래프 시험."""

from __future__ import annotations

import re

import pytest
import workflow_graph as graph

TEXT = (graph.WF_DIR / "rust-ci.yml").read_text(encoding="utf-8")
JOBS = graph.jobs("rust-ci")
CALLER = {
    "contents": "read",
    "pull-requests": "write",
    "issues": "write",
    "statuses": "write",
    "actions": "write",
}


def steps(job):
    return re.split(r"^      - ", JOBS[job].split("    steps:\n", 1)[1], flags=re.MULTILINE)[1:]


def run(pr_number="", *, run_ci="true", auto_merge="true", fail=()):
    values = {"inputs.pr_number": pr_number}
    outputs = {"prepare": {"run_ci": run_ci, "auto_merge": auto_merge}}
    result = graph.simulate("rust-ci", values, fail=fail, outputs=outputs)
    return {j for j, r in result.items() if r == "success"}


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
    assert graph.permission_excess("rust-ci", CALLER) == []


def test_check_job_is_read_only_and_uses_isolated_dirs():
    assert graph.granted(JOBS["check"]) == graph.granted(JOBS["plan"]) == {"contents": "read"}
    for name in ("plan", "check"):
        paths = re.findall(r"^          path: (.*)$", JOBS[name], flags=re.MULTILINE)
        assert paths == [".workflows", "app"], name
        assert JOBS[name].count("persist-credentials: false") == 2, name


def test_rust_ci_steps_and_no_hardcoded_infra():
    code = graph.code(TEXT)
    assert "cargo fmt" in code
    assert "cargo clippy" in code
    assert "cargo test" in code
    assert "cargo build" in code
    assert "git_mirror.py" in code
    assert "default: v2" in code
    assert "CARGO_NET_GIT_FETCH_WITH_CLI: 'true'" in code
    assert "arc-linux" not in code
    assert "vm-windows" not in code
    assert "192.168." not in code
