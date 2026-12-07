"""워크플로 YAML 구조 시험(텍스트 기준, 외부 패키지 없음): 배포 App 비밀이 호출자 훅이 있는 잡에 닿지 않는지 등."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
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
SHA = "a" * 40
FAKE_PY = """import json, os, subprocess, sys
if sys.argv[1:2] == ["-c"]:
    sys.exit(subprocess.run([REAL, *sys.argv[1:]], check=False).returncode)
with open(os.environ["ARGV_LOG"], "w", encoding="utf-8") as f:
    json.dump(sys.argv[1:], f)
print(json.dumps({"ok": os.environ["FAKE_RC"] == "0", "staging_sha": os.environ["FAKE_SHA"]}))
sys.exit(int(os.environ["FAKE_RC"]))
"""


def _run_publish_step(tmp_path, branch_files, fake_sha, fake_rc=0):
    """dist-publish 복사 단계 셸을 가짜 python3(PATH 앞)로 실행."""
    step = next(s for s in steps(jobs()["dist-publish"]) if "publish_dist.py publish" in s)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "python3"
    fake.write_text(f"#!{sys.executable}\nREAL = {sys.executable!r}\n" + FAKE_PY, encoding="utf-8")
    fake.chmod(0o755)
    out, log = tmp_path / "out", tmp_path / "argv.json"
    out.write_text("", encoding="utf-8")
    env = {
        "PATH": f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}", "GITHUB_OUTPUT": str(out),
        "RUNNER_TEMP": str(tmp_path), "GITHUB_REPOSITORY": "o/app", "DIST_REPO": "o/app-dist",
        "DIST_EXPECT": "app-*.whl", "DIST_SMOKE": "curl x", "TAG": "v1.0.0",
        "DIST_BRANCH_FILES": branch_files, "FAKE_SHA": fake_sha, "FAKE_RC": str(fake_rc), "ARGV_LOG": str(log),
    }
    result = subprocess.run(
        [BASH, "-c", _run_block(step)], cwd=tmp_path, env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=30, check=False,
    )
    argv = json.loads(log.read_text(encoding="utf-8")) if log.exists() else None
    return result, out.read_text(encoding="utf-8"), argv


@pytest.mark.skipif(BASH is None or os.name == "nt", reason="bash·셔뱅 실행 필요(복사 단계는 Linux 러너 bash)")
def test_publish_step_outputs_staging_sha_and_splits_branch_files(tmp_path):
    result, out, argv = _run_publish_step(tmp_path, "install.sh  dist-README.md=README.md\n*", SHA)
    assert result.returncode == 0, result.stderr
    assert out == f"staging_sha={SHA}\n"
    flags = [argv[i + 1] for i, a in enumerate(argv) if a == "--branch-files"]
    assert flags == ["install.sh", "dist-README.md=README.md", "*"]  # set -f: * 를 파일 이름으로 풀지 않음
    assert argv[argv.index("--latest") + 1] == "false"


@pytest.mark.skipif(BASH is None or os.name == "nt", reason="bash·셔뱅 실행 필요(복사 단계는 Linux 러너 bash)")
def test_publish_step_empty_staging_sha_gives_empty_output(tmp_path):
    result, out, argv = _run_publish_step(tmp_path, "", "")
    assert result.returncode == 0, result.stderr
    assert out == "staging_sha=\n"
    assert "--branch-files" not in argv


@pytest.mark.skipif(BASH is None or os.name == "nt", reason="bash·셔뱅 실행 필요(복사 단계는 Linux 러너 bash)")
def test_publish_step_fails_when_script_fails(tmp_path):
    result, out, _ = _run_publish_step(tmp_path, "install.sh", "", fake_rc=1)
    assert result.returncode == 1
    assert '"ok": false' in result.stdout  # 실패 JSON 도 로그에 남김
    assert out == ""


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


@pytest.mark.skipif(BASH is None, reason="bash 없음(입력 검증 단계는 bash 스크립트)")
@pytest.mark.parametrize(("sha", "ok"), [("", True), (SHA, True), ("abc", False), ("A" * 40, False)])
def test_dist_smoke_input_check_accepts_empty_or_full_sha(tmp_path, sha, ok):
    text = (WF.parent / "dist-smoke.yml").read_text(encoding="utf-8")
    step = next(s for s in re.split(r"^      - ", code(text), flags=re.M)[1:] if "name: 입력 검증" in s)
    env = {"PATH": os.environ.get("PATH", ""), "DIST_REPO": "o/app-dist", "TAG": "v1.0.0", "STAGING_SHA": sha}
    result = subprocess.run(
        [BASH, "-c", _run_block(step)], env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=30, check=False,
    )
    assert (result.returncode == 0) is ok, result.stderr
