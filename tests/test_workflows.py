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
import workflow_graph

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
    for name in ("build", "test", "test-arm64", "release"):
        for mark in SECRET_MARKS + ("secrets.dist",):
            assert mark not in j[name], f"{name} 잡에 {mark}"
        assert "dist_repo" not in j[name], f"{name} 잡이 dist_repo 를 다룸"


def test_hook_jobs_are_the_ones_running_caller_hooks():
    j = jobs()
    hooks = [n for n, body in j.items() if "inputs.pre_build" in body or "inputs.prepare_assets" in body or "inputs.post_install" in body or "inputs.smoke_command" in body]
    assert set(hooks) <= {"test", "test-arm64", "release"}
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


# --- linux_arm64·stage·러너 필수 ---

WF_DIR = WF.parent
CALLABLE = ("python-wheels", "promote", "docker-image", "cut-release", "prune-dev", "pr-title", "dist-smoke")


def _on_block(path: Path) -> str:
    return path.read_text(encoding="utf-8").split("\njobs:\n", 1)[0]


def _input(text: str, name: str) -> str:
    m = re.search(rf"^      {name}:\n((?:        .*\n)+)", text, flags=re.M)
    assert m, name
    return m.group(1)


@pytest.mark.parametrize("name", CALLABLE)
def test_reusable_workflows_require_runner_inputs_without_github_default(name):
    text = _on_block(WF_DIR / f"{name}.yml")
    names = [n for n in re.findall(r"^      (runner[a-z_]*):\n", text, flags=re.M)]
    assert names, name
    for n in set(names):
        for block in re.findall(rf"^      {n}:\n((?:        .*\n)+)", text, flags=re.M):
            assert "required: true" in block and "default" not in block, (name, n)
    body = code((WF_DIR / f"{name}.yml").read_text(encoding="utf-8"))
    assert not re.search(r"default: (ubuntu|windows|macos)-", body), name


def test_wheels_new_inputs_and_concurrency_includes_stage():
    head = _on_block(WF)
    assert "default: all" in _input(head, "stage")
    assert "default: false" in _input(head, "linux_arm64")
    assert "linux_arm64_repair" not in head
    assert "default: manylinux_2_28_aarch64" in _input(head, "linux_arm64_platform_tag")
    group = re.search(r"^  group: (.*)$", TEXT, flags=re.M).group(1)
    assert "inputs.stage" in group and "inputs.channel" in group and "inputs.release_tag" in group


def test_build_calls_script_once_per_mode_with_arch_flags():
    build = code(jobs()["build"])
    assert '--out dist/plain --arch x86_64 --arch aarch64' in build
    assert build.count('--script "$BUILD_SCRIPT" --out dist/plain\n') == 1  # 끄면 지금처럼 한 CPU
    assert "dist/plain/x86_64/*.whl" in build and "dist/plain/aarch64/*.whl" in build
    assert '.workflows/scripts/retag_wheels.py --plat "$ARM64_PLAT" --out dist/wheels-arm64' in build
    assert "wheel==0.48.0" in build
    assert "--plat \"$ARM64_PLAT\" -w" not in build  # aarch64 는 auditwheel 로 repair 하지 않는다
    # 보조 스크립트는 빌드가 끝난 뒤 받아 호출 저장소 빌드에 영향을 주지 않는다
    assert build.index("--arch aarch64") < build.index("repository: E4-Actions/workflows")


def test_symbol_check_uses_readelf_not_nm():
    build = code(jobs()["build"])
    assert "nm " not in build and "$(nm" not in build
    assert "readelf -h" in build and "AArch64" in build and "X86-64" in build


def test_wheels_artifacts_split_by_cpu():
    build = code(jobs()["build"])
    assert "name: wheels-${{ runner.os }}" in build and "name: wheels-Linux-arm64" in build
    assert "path: dist/wheels-arm64/*.whl" in build
    assert 'check_dir dist/wheels-arm64 "$ARM64_PLAT"' in build


def test_windows_uses_uv_python_instead_of_setup_python():
    for job in ("build", "test"):
        body = code(jobs()[job])
        assert "uv python install" in body and "uv python find" in body
        for s in steps(jobs()[job]):
            if "actions/setup-python" in s:
                assert "runner.os != 'Windows'" in s, job
    assert "actions/setup-python" not in code(jobs()["build"])


WHEEL_JOBS = ("check-inputs", "build", "test", "test-arm64", "release", "dist-publish", "dist-smoke", "dist-latest")


def _wheels_run(stage, fail=(), arm64=True):
    values = {
        "inputs.stage": stage, "inputs.linux_arm64": arm64, "inputs.channel": "release",
        "inputs.dist_repo": "o/app-dist", "inputs.dist_smoke": "curl x",
    }
    return workflow_graph.simulate("python-wheels", values, fail=fail)


@pytest.mark.parametrize(
    ("stage", "ran"),
    [
        ("all", WHEEL_JOBS),
        ("build", ("check-inputs", "build")),
        ("finish", tuple(j for j in WHEEL_JOBS if j != "build")),
        ("test", ("check-inputs", "test", "test-arm64")),
        ("publish", ("check-inputs", "release", "dist-publish", "dist-smoke", "dist-latest")),
    ],
)
def test_stage_selects_jobs(stage, ran):
    result = _wheels_run(stage)
    assert tuple(j for j, r in result.items() if r == "success") == ran
    assert set(result.values()) <= {"success", "skipped"}


@pytest.mark.parametrize("stage", ["all", "finish"])
@pytest.mark.parametrize("broken", ["test", "test-arm64"])
def test_failed_test_blocks_release(stage, broken):
    result = _wheels_run(stage, fail=(broken,))
    assert result["release"] == result["dist-publish"] == "skipped"


def test_finish_without_arm64_still_releases():
    result = _wheels_run("finish", arm64=False)
    assert result["test-arm64"] == "skipped" and result["release"] == "success"


@pytest.mark.parametrize("stage", ["all", "build", "finish", "test", "publish"])
def test_bad_inputs_stop_every_stage(stage):
    result = _wheels_run(stage, fail=("check-inputs",))
    assert set(result.values()) == {"failure", "skipped"}


def test_new_options_are_off_by_default():
    head = _on_block(WF)
    for name in ("create_tag", "quick_test", "attach_all_assets"):
        block = _input(head, name)
        assert "type: boolean" in block and "default: false" in block, name


FAKE_GH = """#!/bin/sh
echo "$*" >> "$GH_LOG"
case "$1 $2" in
  "release view") exit 1 ;;
  "release list") printf '%b' "${RELEASES:-}" ;;
  "release create") if [ -n "${DENY:-}" ]; then echo "HTTP 403: Resource not accessible by integration (x)" >&2; exit 1; fi ;;
  "api "*) case "$2" in *"?ref="*) echo head ;; *) echo main ;; esac ;;
esac
"""


def _run_release_step(tmp_path, *, channel="release", create_tag="false", attach_all="false", wheels=3, deny="", real_tag_gh="", releases=""):
    """release 잡의 첨부 단계 셸을 가짜 gh·가짜 create_tag.sh 로 실행. 호출 기록을 돌려준다."""
    step = next(s for s in steps(jobs()["release"]) if "name: Release 첨부" in s)
    for folder in ("bin", "wheels", "assets", ".workflows/scripts"):
        (tmp_path / folder).mkdir(parents=True)
    for i in range(wheels):
        (tmp_path / "wheels" / f"w{i}.whl").write_bytes(b"")
    (tmp_path / "assets" / "install.sh").write_bytes(b"")
    log = tmp_path / "log"
    log.write_text("", encoding="utf-8")
    (tmp_path / "bin" / "gh").write_text(FAKE_GH.replace('case "$1 $2"', real_tag_gh + 'case "$1 $2"', 1), encoding="utf-8")
    (tmp_path / "bin" / "gh").chmod(0o755)
    (tmp_path / ".workflows/scripts/create_tag.sh").write_text('echo "create_tag $*" >> "$GH_LOG"\n', encoding="utf-8")
    names = ["workflows_guard.py"] + (["create_tag.sh"] if real_tag_gh else [])
    for name in names:
        shutil.copy(WF_DIR.parent.parent / "scripts" / name, tmp_path / ".workflows/scripts")
    env = {
        "PATH": f"{tmp_path / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}", "GH_LOG": str(log),
        "GITHUB_REPOSITORY": "o/app", "TAG": "v1.0.0", "SHA": SHA, "CHANNEL": channel, "ARM64": "true",
        "WHEELS_PER_PLATFORM": "1", "NOTES": "", "ATTACH_FILES": "", "ASSET_DIR": "assets",
        "ATTACH_ALL": attach_all, "CREATE_TAG": create_tag, "DENY": deny, "RELEASES": releases,
    }
    r = subprocess.run(
        [BASH, "-c", _run_block(step)], cwd=tmp_path, env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=30, check=False,
    )
    return r, log.read_text(encoding="utf-8").splitlines()


@pytest.mark.skipif(BASH is None or os.name == "nt", reason="bash·셔뱅 필요")
def test_release_creates_tag_right_before_release(tmp_path):
    r, calls = _run_release_step(tmp_path, create_tag="true")
    assert r.returncode == 0, r.stderr
    assert [c.split(" --", 1)[0] for c in calls[:4]] == ["release view v1.0.0", "release list", f"create_tag v1.0.0 {SHA}", "release create v1.0.0"]


@pytest.mark.skipif(BASH is None or os.name == "nt", reason="bash·셔뱅 필요")
@pytest.mark.parametrize(("channel", "create_tag"), [("release", "false"), ("dev", "true")])
def test_release_does_not_tag_unless_asked(tmp_path, channel, create_tag):
    r, calls = _run_release_step(tmp_path, channel=channel, create_tag=create_tag)
    assert r.returncode == 0, r.stderr
    assert not any(c.startswith("create_tag") for c in calls)
    create = next(c for c in calls if c.startswith("release create"))
    assert ("--verify-tag" in create) is (channel == "release")


@pytest.mark.skipif(BASH is None or os.name == "nt", reason="bash·셔뱅 필요")
@pytest.mark.parametrize(
    ("releases", "latest"),
    [("", "true"), ("v0.9.9\\n", "true"), ("v1.0.1\\nv0.9.0\\n", "false"), ("v0.10.0\\nv0.9.0\\nnightly\\n", "true"), ("v1.10.0\\n", "false")],
)
def test_only_highest_release_becomes_latest(tmp_path, releases, latest):
    """옛 판 패치(release/X.Y)가 더 높은 정식판의 latest 표시를 가져가지 않는다."""
    r, calls = _run_release_step(tmp_path, releases=releases)
    assert r.returncode == 0, r.stderr
    create = next(c for c in calls if c.startswith("release create"))
    assert f"--latest={latest}" in create.split()


@pytest.mark.skipif(BASH is None or os.name == "nt", reason="bash·셔뱅 필요")
def test_denied_dev_release_explains_and_stops(tmp_path):
    r, calls = _run_release_step(tmp_path, channel="dev", deny="1")
    assert r.returncode == 1
    assert r.stderr.startswith("HTTP 403") and "::error title=workflows-differ::" in r.stderr
    assert not any(c.startswith("release upload") for c in calls)


@pytest.mark.skipif(BASH is None or os.name == "nt", reason="bash·셔뱅 필요")
def test_denied_tag_explains_and_stops(tmp_path):
    """가짜 대신 실제 create_tag.sh 로: 태그 객체까지 만들고 ref 에서 막힘(실측한 순서)."""
    denied = """case "$*" in
  *git/matching-refs*) exit 0 ;;
  *git/refs*) echo "gh: Resource not accessible by integration (HTTP 403)" >&2; exit 1 ;;
esac
"""
    r, calls = _run_release_step(tmp_path, create_tag="true", real_tag_gh=denied)
    assert r.returncode == 1
    assert r.stderr.startswith("gh: Resource not accessible") and f"git tag -a v1.0.0 {SHA} -m v1.0.0" in r.stderr
    assert not any(c.startswith("release create") for c in calls)


@pytest.mark.skipif(BASH is None or os.name == "nt", reason="bash·셔뱅 필요")
def test_missing_wheel_leaves_no_tag_or_release(tmp_path):
    r, calls = _run_release_step(tmp_path, create_tag="true", wheels=2)
    assert r.returncode == 1 and calls == []


@pytest.mark.skipif(BASH is None or os.name == "nt", reason="bash·셔뱅 필요")
@pytest.mark.parametrize("attach_all", ["true", "false"])
def test_attach_all_assets(tmp_path, attach_all):
    r, calls = _run_release_step(tmp_path, attach_all=attach_all)
    assert r.returncode == 0, r.stderr
    assert ("assets/install.sh" in calls[-1]) is (attach_all == "true")


def test_arm64_test_runs_commands_in_docker_not_container_job():
    job = jobs()["test-arm64"]
    header = code(job).split("steps:")[0]
    assert "container:" not in header  # 잡 전체를 arm64 container 로 두지 않는다
    body = code(job)
    assert "docker run --rm --platform linux/arm64" in body
    assert "scripts/arm64_test.sh" in body
    assert "name: wheels-Linux-arm64" in body
    for var in ("PRE_BUILD", "SMOKE_COMMAND", "POST_INSTALL", "ALL_WHEELS_DIR", "RELEASE_TAG", "GH_TOKEN"):
        assert f"-e {var}" in body, var
    # 러너가 GITHUB_* 의 env: 값을 덮어쓰므로 컨테이너 안 경로는 -e 에 값으로 준다
    assert "-e GITHUB_WORKSPACE=/work" in body
    assert "binfmt 확인" in body
    for mark in SECRET_MARKS + ("secrets.dist",):
        assert mark not in body


def test_no_env_overrides_of_runner_default_variables():
    for path in sorted(WF_DIR.glob("*.yml")):
        bad = re.findall(r"^\s+(?:GITHUB|RUNNER)_[A-Z_]+:.*$", code(path.read_text(encoding="utf-8")), flags=re.M)
        assert [b for b in bad if "GITHUB_TOKEN" not in b] == [], path.name


def test_release_counts_three_cpus_when_arm64():
    rel = code(jobs()["release"])
    assert "ARM64: ${{ inputs.linux_arm64 }}" in rel and "platforms=3" in rel


def test_check_inputs_resolves_arm64_container_with_separate_output_key():
    body = code(jobs()["check-inputs"])
    assert "--output-name linux_arm64_container" in body
    assert "linux_arm64_container: ${{ steps.container-arm64.outputs.linux_arm64_container }}" in body


@pytest.mark.skipif(BASH is None, reason="bash 필요")
@pytest.mark.parametrize(
    ("stage", "ok"),
    [("all", True), ("build", True), ("finish", True), ("test", True), ("publish", True), ("x", False), ("", False)],
)
def test_check_inputs_validates_stage(tmp_path, stage, ok):
    step = next(s for s in steps(jobs()["check-inputs"]) if "name: 입력 검증" in s)
    env = {
        "PATH": os.environ.get("PATH", ""), "STAGE": stage, "REF": SHA,
        "VERSION": "1.0.0", "CHANNEL": "release", "TAG": "v1.0.0",
    }
    r = subprocess.run([BASH, "-c", _run_block(step)], env=env, capture_output=True, text=True, encoding="utf-8", check=False)
    assert (r.returncode == 0) is ok, r.stderr


def _binfmt_run(tmp_path, uname_out, rc):
    step = next(s for s in steps(jobs()["test-arm64"]) if "name: binfmt 확인" in s)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    docker = bindir / "docker"
    docker.write_text(f"#!/bin/sh\necho '{uname_out}'\nexit {rc}\n", encoding="utf-8")
    docker.chmod(0o755)
    env = {"PATH": f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}", "ARM64_IMAGE": "img"}
    return subprocess.run([BASH, "-c", _run_block(step)], env=env, capture_output=True, text=True, encoding="utf-8", check=False)


@pytest.mark.skipif(BASH is None or os.name == "nt", reason="bash·셔뱅 필요")
def test_binfmt_check_passes_on_aarch64(tmp_path):
    assert _binfmt_run(tmp_path, "aarch64", 0).returncode == 0


@pytest.mark.skipif(BASH is None or os.name == "nt", reason="bash·셔뱅 필요")
def test_binfmt_check_fails_with_reason(tmp_path):
    r = _binfmt_run(tmp_path, "exec format error", 126)
    assert r.returncode == 1
    assert "::error title=binfmt::" in r.stdout and "qemu-user-static" in r.stdout


def test_arm64_test_script_runs_hooks_in_same_order():
    sh = (WF_DIR.parent.parent / "scripts" / "arm64_test.sh").read_text(encoding="utf-8")
    order = [sh.index(m) for m in ('bash -c "$PRE_BUILD"', "uv venv", "import importlib", "pytest -q", 'bash -c "$SMOKE_COMMAND"', 'bash -c "$POST_INSTALL"')]
    assert order == sorted(order)
    assert "VENV_PY" in sh and "chown -R" in sh


def _run_arm64_script(tmp_path, env):
    """가짜 파이썬·uv 로 arm64_test.sh 를 끝까지 돌린다(컨테이너 없이 훅에 전달되는 환경만 확인)."""
    root = tmp_path / "work"
    bindir = tmp_path / "py" / "bin"
    for d in (root / "wheels", root / "tests", bindir):
        d.mkdir(parents=True)
    (root / "pyproject.toml").write_text("", encoding="utf-8")
    log = tmp_path / "uv.log"
    fake_py = "#!/bin/sh\nexit 0\n"
    fake_uv = (
        "#!/bin/sh\n"
        f'echo "$1 downloads=${{UV_PYTHON_DOWNLOADS:-unset}}" >> "{log}"\n'
        'if [ "$1" = venv ]; then mkdir -p .venv-test/bin; cp "$3" .venv-test/bin/python; fi\n'
    )
    for name, text in (("python", fake_py), ("uv", fake_uv)):
        (bindir / name).write_text(text, encoding="utf-8")
        (bindir / name).chmod(0o755)
    sh = (WF_DIR.parent.parent / "scripts" / "arm64_test.sh").read_text(encoding="utf-8")
    script = tmp_path / "arm64_test.sh"
    script.write_text(sh.replace("dest=/installed-tests", f'dest="{tmp_path}/installed-tests"'), encoding="utf-8")
    full = {
        "PATH": os.environ.get("PATH", ""), "PY_DIR": str(tmp_path / "py"), "UV_VERSION": "0",
        "PACKAGES": "x", "GITHUB_WORKSPACE": str(root), **env,
    }
    r = subprocess.run([BASH, str(script)], env=full, capture_output=True, text=True, encoding="utf-8", check=False)
    return r, log


@pytest.mark.skipif(BASH is None or os.name == "nt", reason="bash·셔뱅 필요")
def test_arm64_hooks_get_same_environment_as_host_test_job(tmp_path):
    hook = 'echo "hook downloads=${UV_PYTHON_DOWNLOADS:-unset}"; test -d "$RUNNER_TEMP" && echo "temp ok"'
    r, log = _run_arm64_script(tmp_path, {"POST_INSTALL": hook, "SMOKE_COMMAND": hook, "PRE_BUILD": hook})
    assert r.returncode == 0, r.stderr
    assert r.stdout.count("hook downloads=unset") == 3  # 훅의 설치 스크립트가 관리형 파이썬을 받을 수 있어야 함
    assert r.stdout.count("temp ok") == 3
    calls = log.read_text(encoding="utf-8").splitlines()
    assert calls and all(c.endswith("downloads=never") for c in calls)  # 설치 단계는 이미지의 파이썬만


@pytest.mark.skipif(BASH is None or os.name == "nt", reason="bash·셔뱅 필요")
@pytest.mark.parametrize(("quick", "hooks"), [("true", ["smoke"]), ("false", ["smoke", "post"])])
def test_arm64_quick_test_skips_pytest_and_post_install(tmp_path, quick, hooks):
    env = {"QUICK_TEST": quick, "VERSION": "1.0.0", "SMOKE_COMMAND": "echo hook smoke", "POST_INSTALL": "echo hook post"}
    r, log = _run_arm64_script(tmp_path, env)
    assert r.returncode == 0, r.stderr
    assert re.findall(r"^hook (\w+)$", r.stdout, flags=re.M) == hooks
    assert (tmp_path / "installed-tests").exists() is (quick == "false")  # pytest 준비 여부
    assert ("export" in log.read_text(encoding="utf-8")) is (quick == "false")  # 개발 의존 설치 여부


def test_readme_documents_new_inputs():
    readme = (WF_DIR.parent.parent / "README.md").read_text(encoding="utf-8")
    for token in ("`stage`", "`linux_arm64`", "wheels-Linux-arm64", "`platforms`", "wheels_artifact_arm64", "TARGETARCH", "GitHub 러너로 대체하지 않"):
        assert token in readme, token


def test_dist_jobs_run_when_build_is_skipped():
    """stage=finish 는 build 를 건너뛴다. 상태 함수가 없는 if 는 조상에 건너뛴 잡이 있으면 함께 건너뛰어 공개 배포가 조용히 빠진다."""
    j = jobs()
    needs = {"dist-publish": ["release"], "dist-smoke": ["dist-publish"], "dist-latest": ["dist-publish", "dist-smoke"]}
    for name, upstream in needs.items():
        cond = re.search(r"^    if: (.*)$", j[name], re.M).group(1)
        assert "!cancelled()" in cond, name
        for up in upstream:
            assert f"needs.{up}.result == 'success'" in cond, (name, up)


def test_prune_image_from_config_is_optional_and_off():
    text = (workflow_graph.WF_DIR / "prune-dev.yml").read_text(encoding="utf-8")
    assert re.search(r"image_from_config:\n        description: .*\n        type: boolean\n        default: false\n", text)
    body = workflow_graph.jobs("prune-dev")["prune"].split("    steps:\n")[1]
    parts = re.split(r"^      - ", body, flags=re.MULTILINE)[1:]
    added = [p for p in parts if "inputs.image_from_config" in p]
    assert len(added) == 3 and all("if: inputs.image_from_config && inputs.image == ''" in p for p in added)
    users = [p for p in parts if '"$IMAGE"' in p or "${IMAGE" in p]
    assert len(users) == 2 and all("IMAGE: ${{ inputs.image || steps.config.outputs.image }}" in p for p in users)
