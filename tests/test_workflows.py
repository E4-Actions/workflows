"""워크플로 YAML 구조 시험(텍스트 기준, 외부 패키지 없음): 배포 App 비밀이 호출자 훅이 있는 잡에 닿지 않는지 등."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

WF = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "python-wheels.yml"
TEXT = WF.read_text(encoding="utf-8")
COND = ("inputs.channel == 'release'", "inputs.dist_repo != ''")
SECRET_MARKS = ("dist_app", "DIST_GH_TOKEN", "create-github-app-token", "dist-token", "dist_token")


def jobs() -> dict[str, str]:
    body = TEXT.split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([a-z][a-z0-9-]*):\n", body, flags=re.M)
    return {parts[i]: parts[i + 1] for i in range(1, len(parts), 2)}


def code(text: str) -> str:
    """주석 줄 제거."""
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def steps(job: str) -> list[str]:
    return re.split(r"^      - ", code(job), flags=re.M)[1:]


def test_jobs_with_caller_hooks_have_no_dist_secrets():
    j = jobs()
    for name in ("build", "test", "release"):
        for mark in SECRET_MARKS + ("secrets.dist",):
            assert mark not in j[name], f"{name} 잡에 {mark}"
        assert "dist_repo" not in j[name], f"{name} 잡이 dist_repo 를 다룸"


def test_hook_jobs_are_the_ones_running_caller_hooks():
    j = jobs()
    hooks = [n for n, body in j.items() if "inputs.pre_build" in body or "inputs.prepare_assets" in body or "inputs.post_install" in body or "inputs.smoke_command" in body]
    assert set(hooks) <= {"test", "release"}
    assert hooks, "훅 잡을 못 찾음"


def test_dist_publish_is_separate_job_without_caller_code():
    job = jobs()["dist-publish"]
    assert "needs: release" in job
    assert all(c in job.split("steps:")[0] for c in COND)
    assert "contents: read" in job
    assert "ref: ${{ inputs.ref }}" not in job  # 호출자 저장소 checkout 없음
    for hook in ("pre_build", "prepare_assets", "post_install", "smoke_command", "attach_files"):
        assert f"inputs.{hook}" not in job
    assert "publish_dist.py publish" in job


def test_dist_jobs_and_steps_are_gated_by_release_and_dist_repo():
    j = jobs()
    for name in ("dist-publish", "dist-smoke", "dist-latest"):
        header = j[name].split("steps:")[0]
        assert all(c in header for c in COND), name
    for step in steps(j["check-inputs"]):
        if any(m in step for m in SECRET_MARKS + ("secrets.dist",)) or "dist_expect" in step:
            assert "if: inputs.channel == 'release' && inputs.dist_repo != ''" in step


def test_smoke_has_no_token_and_ordering():
    j = jobs()
    smoke = code(j["dist-smoke"])
    assert "permissions: {}" in smoke
    for bad in ("secrets.", "GH_TOKEN", "GITHUB_TOKEN", "github.token"):
        assert bad not in smoke
    assert "DIST_TAG_URL" in smoke and "needs: dist-publish" in smoke
    assert "dist-smoke" in re.search(r"needs: (.*)", j["dist-latest"]).group(1)
    assert "uses:" not in smoke.split("steps:")[0]  # 중첩 호출 아님


def test_dist_token_only_in_publish_steps_env():
    for name in ("dist-publish", "dist-latest"):
        for step in steps(jobs()[name]):
            if "DIST_GH_TOKEN:" in step:
                assert "publish_dist.py" in step


def test_key_jobs_all_run_on_runner_dist():
    j = jobs()
    keyed = [n for n, body in j.items() if "secrets.dist_app" in code(body)]
    assert sorted(keyed) == ["check-inputs", "dist-latest", "dist-publish"]
    for name in keyed:
        assert "runs-on: ${{ inputs.runner_dist }}" in j[name], name


def _smoke_step(text: str) -> str:
    step = next(s for s in re.split(r"^      - ", text, flags=re.M)[1:] if "name: 시험 명령" in s)
    return code(step).strip()


def test_inline_smoke_step_matches_dist_smoke_workflow():
    inline = _smoke_step(jobs()["dist-smoke"])
    other = (WF.parent / "dist-smoke.yml").read_text(encoding="utf-8")
    inline = (
        inline.replace("inputs.release_tag", "inputs.tag")
        .replace("inputs.dist_smoke", "inputs.command")
        .replace("needs.dist-publish.outputs.staging_sha", "inputs.staging_sha")
    )
    assert inline == _smoke_step(other)


# --- dist_branch_files: staging → main 승격 배선 ---

def test_staging_sha_flows_from_publish_to_smoke_and_latest():
    j = jobs()
    publish = code(j["dist-publish"])
    assert "staging_sha: ${{ inputs.dist_branch_files != '' && steps.publish.outputs.staging_sha || '' }}" in publish
    step = next(s for s in steps(j["dist-publish"]) if "publish_dist.py publish" in s)
    assert "id: publish" in step and "--branch-files" in step and 'staging_sha=$sha" >> "$GITHUB_OUTPUT"' in step
    smoke = code(j["dist-smoke"])
    assert "format('https://github.com/{0}/raw/{1}', inputs.dist_repo, needs.dist-publish.outputs.staging_sha)" in smoke
    latest = next(s for s in steps(j["dist-latest"]) if "mark-latest" in s)
    assert "STAGING_SHA: ${{ needs.dist-publish.outputs.staging_sha }}" in latest
    assert '--promote "$STAGING_SHA"' in latest
    assert "dist-publish" in re.search(r"needs: (.*)", j["dist-latest"]).group(1)


def _run_block(step: str) -> str:
    """단계의 `run: |` 블록 본문(들여쓰기 제거)."""
    lines = step.split("run: |\n", 1)[1].splitlines()
    indent = len(lines[0]) - len(lines[0].lstrip())
    return "\n".join(line[indent:] for line in lines if line.strip())


BASH = shutil.which("bash")


@pytest.mark.skipif(BASH is None, reason="bash 없음(check-inputs 단계는 bash 스크립트)")
@pytest.mark.parametrize(
    ("branch_files", "smoke", "ok"),
    [
        ("", "", True),
        ("install.sh dist-README.md=README.md", "curl x", True),
        ("install.sh dist-README.md=README.md", "", False),
        ("install.sh", "  \n", False),
        ("  \n", "", True),
    ],
)
def test_check_inputs_requires_smoke_with_branch_files(tmp_path, branch_files, smoke, ok):
    step = next(s for s in steps(jobs()["check-inputs"]) if "name: 배포 저장소 입력 검증" in s)
    out = tmp_path / "out"
    env = {
        "PATH": os.environ.get("PATH", ""), "GITHUB_OUTPUT": str(out),
        "DIST_REPO": "o/app-dist", "DIST_EXPECT": "app-*.whl", "APP_ID": "1", "APP_KEY": "k",
        "DIST_SMOKE": smoke, "DIST_BRANCH_FILES": branch_files,
    }
    result = subprocess.run(
        [BASH, "-c", _run_block(step)], env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, check=False
    )
    assert (result.returncode == 0) is ok, result.stderr
    if not ok:
        assert "dist_smoke" in result.stderr
