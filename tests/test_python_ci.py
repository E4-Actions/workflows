"""python-ci.yml·ci-wake.yml: 큐와 작업 브랜치 실행의 갈림, 토큰 나눔, PR 코드 격리, 다음 차례 깨우기."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import workflow_graph as graph

TEXT = (graph.WF_DIR / "python-ci.yml").read_text(encoding="utf-8")
JOBS = graph.jobs("python-ci")
WAKE = graph.jobs("ci-wake")["wake"]
CALLER = {"contents": "read", "pull-requests": "write", "statuses": "write", "actions": "write"}
MERGE_HEAD = graph.WF_DIR.parent.parent / "scripts" / "merge_head.sh"
BASH = shutil.which("bash")


def steps(job):
    """step 본문 목록(앞의 `- ` 포함)."""
    return re.split(r"^      - ", JOBS[job].split("    steps:\n", 1)[1], flags=re.MULTILINE)[1:]


def step(job, name):
    return next(s for s in steps(job) if f"name: {name}" in s)


def script(body):
    block = re.search(r"^ +run: (?:\|\n((?:          .*\n|\n)+)|(.*))", body + "\n", flags=re.MULTILINE)  # 파일 끝 줄바꿈은 graph.code 가 뗌
    return re.sub(r"^ {10}", "", block.group(1), flags=re.MULTILINE) if block.group(1) else block.group(2)


def bash(text, cwd, **env):
    return subprocess.run(
        [BASH, "-c", text], cwd=cwd, env=os.environ | env, capture_output=True, text=True, encoding="utf-8",
        timeout=30, check=False,
    )


def run(ref="main", *, ref_type="branch", action="none", number="", fail=(), finish_next="false", pick_next="false"):
    values = {"github.ref_type": ref_type, "github.ref_name": ref, "github.event.repository.default_branch": "main"}
    outputs = {
        "pick": {"action": action, "number": number, "next": pick_next},
        "finish": {"next": finish_next},
    }
    result = graph.simulate("python-ci", values, fail=fail, outputs=outputs)
    return {j for j, r in result.items() if r == "success"}


def test_default_branch_goes_through_the_queue():
    assert run(action="check", number="7") == {"pick", "plan", "check", "finish"}


@pytest.mark.parametrize("where", [{"ref": "feat/x"}, {"ref": "main", "ref_type": "tag"}])
def test_other_refs_only_check(where):
    assert run(**where) == {"plan", "check"}


def test_already_checked_pr_is_merged_without_another_check():
    assert run(action="merge", number="7") == {"pick", "finish"}


def test_nothing_to_do():
    assert run() == {"pick"}
    assert run(pick_next="true") == {"pick", "next"}


@pytest.mark.parametrize("broken", ["plan", "check"])
def test_failed_check_is_still_recorded_and_next_pr_continues(broken):
    assert {"finish", "next"} <= run(action="check", number="7", fail=(broken,), finish_next="true")


def test_failed_pick_stops_everything():
    assert run(action="check", number="7", fail=("pick",)) == set()


def test_permissions_fit_documented_caller():
    assert graph.permission_excess("python-ci", CALLER) == []
    assert graph.permission_excess("ci-wake", {"actions": "write"}) == []


def test_only_the_check_job_runs_pr_code_and_it_can_only_read():
    assert graph.granted(JOBS["check"]) == graph.granted(JOBS["plan"]) == {"contents": "read"}
    for name in ("pick", "finish"):
        checkouts = [s for s in steps(name) if "actions/checkout" in s]
        assert checkouts and all("repository: E4-Actions/workflows" in s for s in checkouts), name
        assert "app_config" not in JOBS[name] and "merge_head" not in JOBS[name] and "uv " not in JOBS[name], name
    assert "checkout" not in JOBS["next"] + WAKE
    # 준비 job 은 합친 파일을 읽기만 한다: 실행하는 것은 모두 공용 저장소의 사본
    ran = [script(s) for s in steps("plan") if re.search(r"^ +run:", s, flags=re.MULTILINE)]
    assert ran and all(re.match(r"(bash|python3 -I) \.workflows/scripts/", r) for r in ran)


def test_result_comes_from_the_trusted_job_not_from_pr_code():
    assert "outputs:" not in JOBS["check"].split("steps:")[0]
    record = step("finish", "결과 기록·병합")
    assert "CI_HEAD: ${{ needs.plan.outputs.head_sha }}" in record
    assert "CI_BASE: ${{ needs.plan.outputs.base_sha }}" in record


def test_helpers_and_pr_files_live_in_separate_folders():
    for name in ("plan", "check"):
        paths = re.findall(r"^          path: (.*)$", JOBS[name], flags=re.MULTILINE)
        assert paths == [".workflows", "app"], name
        assert JOBS[name].count("persist-credentials: false") == 2, name


def test_each_secret_is_visible_in_one_place():
    where = {
        (job, re.search(r"name: (.*)", s).group(1), secret)
        for job in JOBS if "    steps:\n" in JOBS[job]
        for s in steps(job)
        for secret in re.findall(r"secrets\.(\w+)", s)
    }
    assert where == {
        ("pick", "병합용 App secret 확인", "dist_app_id"),
        ("pick", "병합용 App secret 확인", "dist_app_private_key"),
        ("check", "비공개 의존 받기", "git_credentials"),
        ("finish", "병합용 App 토큰 발급", "dist_app_id"),
        ("finish", "병합용 App 토큰 발급", "dist_app_private_key"),
    }
    assert not re.search(r"secrets\.", "".join(b.split("    steps:\n")[0] for b in JOBS.values()))
    assert "secrets: inherit" not in graph.code(TEXT)
    # 첫머리 확인은 값이 아니라 있는지만 본다
    assert "HAS_APP: ${{ secrets.dist_app_id != '' && secrets.dist_app_private_key != '' }}" in JOBS["pick"]


def test_private_tokens_are_gone_before_pr_code_runs():
    names = [re.search(r"(?:name|uses): (.*)", s).group(1) for s in steps("check")]
    fetch = names.index("비공개 의존 받기")
    code_steps = [names.index(n) for n in ("의존성 설치", "프로젝트 설치", "ruff check", "pytest", "wheel 빌드 확인")]
    assert fetch < min(code_steps) and code_steps == sorted(code_steps)
    for s in steps("check")[fetch + 1:]:
        assert "secrets." not in s and "github.token" not in s
    install = script(step("check", "의존성 설치"))
    assert "--no-install-project" in install and 'rm -rf "$RUNNER_TEMP/git-mirrors"' in install
    assert "enable-cache: false" in JOBS["check"]


def test_checks_match_the_program_repositories():
    """옮기기 전 프로그램 저장소 ci.yml 의 검사가 빠지지 않는다."""
    commands = [script(s) for s in steps("check") if "run:" in s]
    for wanted in (
        "uv run --no-sync ruff check .", "uv run --no-sync ruff format --check .",
        'uv run --no-sync pytest -q -p no:cacheprovider -m "$MARKERS"', 'uv run --script "$BUILD_SCRIPT" --out dist/wheels',
    ):
        assert wanted in commands
    assert "command -v cc" in JOBS["check"]


def test_app_token_is_narrow_and_only_for_merging():
    token = step("finish", "병합용 App 토큰 발급")
    assert re.findall(r"permission-([\w-]+): (\w+)", token) == [("contents", "write")]
    # 적지 않으면 이 저장소 하나. owner 만 적으면 조직 전체가 된다
    assert "owner:" not in token and "repositories:" not in token
    assert "steps.app-token" not in "".join(b for n, b in JOBS.items() if n != "finish")
    assert TEXT.count("steps.app-token.outputs.token") == 1
    assert "--require-merge-token" in script(step("finish", "결과 기록·병합"))
    assert graph.granted(JOBS["finish"])["contents"] == "read"  # 기본 토큰으로는 병합할 수 없다


@pytest.mark.skipif(BASH is None, reason="bash 필요")
@pytest.mark.parametrize(("has", "ok"), [("true", True), ("false", False)])
def test_missing_app_secret_is_a_clear_error_before_picking(tmp_path, has, ok):
    assert "병합용 App secret 확인" in steps("pick")[0]
    done = bash(script(steps("pick")[0]), tmp_path, HAS_APP=has)
    assert (done.returncode == 0) is ok
    assert ok or ("::error" in done.stderr and "dist_app_id" in done.stderr)


def test_untrusted_values_never_reach_shell_text():
    for name in ("python-ci", "ci-wake"):
        for body in graph.jobs(name).values():
            for block in re.findall(r"run: (?:\|\n((?:          .*\n)+)|(.*))", body + "\n"):
                assert "${{" not in "".join(block)
    assert "github.event.pull_request" not in TEXT and "github.head_ref" not in TEXT


def test_every_job_has_timeout_and_no_runner_label():
    for body in [*JOBS.values(), WAKE]:
        assert "timeout-minutes:" in body or "    uses: ./" in body
    assert set(re.findall(r"runs-on: (.*)", graph.code(TEXT) + WAKE)) == {
        "${{ vars.RUNNER_LIGHT }}", "${{ needs.plan.outputs.runner_linux }}",
    }


def test_queue_runs_one_at_a_time_without_cancelling():
    assert "group: python-ci-${{ github.ref }}" in TEXT and "cancel-in-progress: false" in TEXT


@pytest.mark.skipif(BASH is None or os.name == "nt" or not shutil.which("jq"), reason="bash·jq·셔뱅 필요")
@pytest.mark.parametrize(
    ("workflow", "attempt", "want"),
    [("ci.yml", "", {"ref": "main"}), ("queue.yml", "2", {"ref": "main", "inputs": {"attempt": "2"}}), ("../x", "", None)],
)
def test_wake_starts_the_given_workflow(tmp_path, workflow, attempt, want):
    log = tmp_path / "log"
    fake = tmp_path / "bin" / "curl"
    fake.parent.mkdir()
    fake.write_text('#!/bin/sh\nfor a in "$@"; do printf "%s\\n" "$a" >> "$LOG"; done\n', encoding="utf-8")
    fake.chmod(0o755)
    done = bash(
        script(WAKE.split("    steps:\n")[1]), tmp_path, PATH=f"{fake.parent}{os.pathsep}{os.environ['PATH']}", LOG=str(log),
        GH_TOKEN="t", REPO="o/r", REF="main", WORKFLOW=workflow, ATTEMPT=attempt,
    )
    if want is None:
        assert done.returncode != 0 and not log.exists()
        return
    assert done.returncode == 0, done.stderr
    sent = log.read_text(encoding="utf-8").splitlines()
    assert f"https://api.github.com/repos/o/r/actions/workflows/{workflow}/dispatches" in sent
    assert json.loads(sent[-1]) == want


def test_next_turn_wakes_the_callers_workflow():
    assert "uses: ./.github/workflows/ci-wake.yml" in JOBS["next"]
    assert "workflow: ${{ inputs.wake_workflow }}" in JOBS["next"]
    head = TEXT.split("\njobs:\n")[0]
    assert re.search(r"wake_workflow:\n(?:        .*\n)*        default: ci\.yml\n", head)


@pytest.fixture
def repo(tmp_path):
    """main 과 갈라진 feat 브랜치. (폴더, main 커밋, feat 커밋)"""
    folder = tmp_path / "app"
    folder.mkdir()

    def git(*args):
        done = subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@invalid", *args], cwd=folder, capture_output=True, text=True,
            encoding="utf-8", timeout=30, check=False,
        )
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    def commit(name, text):
        (folder / name).write_text(text, encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", name)
        return git("rev-parse", "HEAD")

    git("init", "-q", "-b", "main")
    commit("a", "1")
    git("checkout", "-q", "-b", "feat")
    head = commit("b", "feat")
    git("checkout", "-q", "main")
    base = commit("c", "main")
    return folder, base, head


def merge_head(folder, head, out: Path):
    return bash(f'bash "{MERGE_HEAD.as_posix()}" app {head}', folder.parent, GITHUB_OUTPUT=str(out))


@pytest.mark.skipif(BASH is None, reason="bash 필요")
def test_check_runs_on_the_merged_state(repo, tmp_path):
    folder, base, head = repo
    out = tmp_path / "out"
    assert merge_head(folder, head, out).returncode == 0
    assert {p.name for p in folder.iterdir()} >= {"a", "b", "c"}
    assert out.read_text(encoding="utf-8").splitlines() == [f"base_sha={base}", f"head_sha={head}"]


@pytest.mark.skipif(BASH is None, reason="bash 필요")
def test_conflict_or_unknown_commit_fails_without_output(repo, tmp_path):
    folder, _, head = repo
    out = tmp_path / "out"
    assert merge_head(folder, "f" * 40, out).returncode == 1
    assert merge_head(folder, "main", out).returncode == 2
    (folder / "b").write_text("other", encoding="utf-8")
    for args in (["add", "b"], ["-c", "user.name=t", "-c", "user.email=t@invalid", "commit", "-qm", "b"]):
        subprocess.run(["git", *args], cwd=folder, check=True, timeout=30)
    assert merge_head(folder, head, out).returncode == 1
    assert not out.exists()
