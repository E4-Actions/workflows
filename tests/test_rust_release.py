"""rust-release.yml 구조·보안 경계·job 그래프 시험."""

from __future__ import annotations

import re
import subprocess
import sys
import textwrap

import pytest
import workflow_graph as graph

TEXT = (graph.WF_DIR / "rust-release.yml").read_text(encoding="utf-8")
JOBS = graph.jobs("rust-release")


def run(
    mode: str,
    *,
    image: str = "ghcr.io/o/app",
    arm64: bool = True,
    windows: bool = True,
    public_repo: str = "",
    public_check: str = "",
    fail: tuple[str, ...] = (),
    reused: bool = False,
):
    plan = {
        "mode": mode,
        "channel": {"dev": "dev", "release": "release"}.get(mode, ""),
        "reuse": "true" if reused else "false",
    }
    config = {
        "image": image,
        "linux_arm64": arm64,
        "has_windows": windows,
        "public_repo": public_repo,
        "public_check": public_check,
    }
    values = {f"needs.plan.outputs.{k}": v for k, v in plan.items()} | {
        "needs.plan.outputs.config": config,
    }
    result = graph.simulate("rust-release", values, fail=fail)
    return {j for j, r in result.items() if r == "success"} - {"plan"}, result


def test_dev_runs_full_pipeline():
    ran, _ = run("dev")
    assert ran == {
        "build-linux",
        "build-windows",
        "test-linux",
        "test-arm64",
        "test-windows",
        "image-check",
        "publish",
        "image-push",
    }


def test_dev_without_image_or_arm64_or_windows():
    ran, _ = run("dev", image="", arm64=False, windows=False)
    assert ran == {"build-linux", "test-linux", "publish"}


@pytest.mark.parametrize("mode", ["dry", "none"])
def test_nothing_runs_without_channel(mode):
    assert run(mode)[0] == set()


def test_reused_dev_build_skips_compile_and_promotes():
    ran, res = run("release", reused=True)
    assert ran == {
        "promote-check",
        "test-linux",
        "test-arm64",
        "test-windows",
        "promote-image",
        "publish",
        "image-push",
    }
    assert res["build-linux"] == "skipped"
    assert res["build-windows"] == "skipped"
    assert res["image-check"] == "skipped"


def test_release_with_public_repo_runs_dist_chain():
    ran, _ = run("release", reused=True, public_repo="o/app-dist", public_check="curl x")
    assert {"dist-publish", "dist-smoke", "dist-latest"} <= ran


def test_dist_smoke_failure_blocks_dist_latest():
    ran, _ = run("release", reused=True, public_repo="o/app-dist", public_check="curl x", fail=("dist-smoke",))
    assert "dist-publish" in ran
    assert "dist-latest" not in ran


def test_permissions_fit_documented_caller():
    assert graph.permission_excess("rust-release", {"contents": "write", "packages": "write", "actions": "read"}) == []


def test_dist_isolation_and_no_secrets_in_smoke():
    smoke = graph.code(JOBS["dist-smoke"])
    assert "permissions: {}" in smoke
    for bad in ("secrets.", "GH_TOKEN", "GITHUB_TOKEN", "github.token"):
        assert bad not in smoke
    assert "ref: ${{ github.sha }}" not in JOBS["dist-publish"]


def test_security_and_hardening_settings_present():
    code = graph.code(TEXT)
    assert "cargo zigbuild" in code
    assert "x86_64-unknown-linux-gnu.2.28" in code
    assert "aarch64-unknown-linux-gnu.2.28" in code
    assert "x86_64-pc-windows-msvc" in code
    assert "CARGO_PROFILE_RELEASE_STRIP: symbols" in code
    assert "CARGO_PROFILE_RELEASE_LTO: thin" in code
    assert "CARGO_PROFILE_RELEASE_CODEGEN_UNITS: '1'" in code
    assert "CARGO_PROFILE_RELEASE_PANIC: abort" in code
    assert "--remap-path-prefix=" in code
    assert "rust_artifact_check.py" in code
    assert "build-contexts: bins=" in code
    assert 'if [ "$uid" != "10001" ]' in code
    assert "default: v2" in code
    assert "arc-linux" not in code
    assert "vm-windows" not in code
    assert "192.168." not in code


def test_release_and_dev_use_different_concurrency_groups():
    group = re.search(r"^  group: (.*)$", TEXT, flags=re.MULTILINE).group(1)
    assert "format('cut-{0}', github.ref)" in group and "github.run_id" in group
    assert "cancel-in-progress: false" in TEXT


def test_cargo_lock_fetched_before_version_sync_and_updated_offline():
    for job_name in ("build-linux", "build-windows"):
        job = graph.code(JOBS[job_name])
        fetch_pos = job.index("cargo fetch --locked")
        sync_pos = job.index("rust_version.py sync")
        update_pos = job.index("cargo update --workspace --offline")
        assert fetch_pos < sync_pos < update_pos, job_name
        assert "--locked --offline" in job, job_name


def test_remap_path_prefix_prefers_workspace_over_home():
    linux_job = graph.code(JOBS["build-linux"])
    assert linux_job.index("${HOME}=/h") < linux_job.index("${GITHUB_WORKSPACE}=/src")
    win_job = graph.code(JOBS["build-windows"])
    assert win_job.index('"USERPROFILE"') < win_job.index('"GITHUB_WORKSPACE"')


def test_build_windows_encoded_rustflags_disables_msvc_debug_directory():
    win_job = graph.code(JOBS["build-windows"])
    match = re.search(r"python3 -I - <<'PY'\n(.*?)\n[ \t]*PY", win_job, flags=re.DOTALL)
    assert match is not None
    script = textwrap.dedent(match.group(1))
    env = {
        "USERPROFILE": r"C:\Users\runner",
        "CARGO_HOME": r"C:\Users\runner\.cargo",
        "RUSTUP_HOME": r"C:\Users\runner\.rustup",
        "RUNNER_TEMP": r"D:\a\_temp",
        "GITHUB_WORKSPACE": r"D:\a\repo\repo",
    }
    proc = subprocess.run([sys.executable, "-I", "-c", script], env=env, capture_output=True, text=True, check=True)
    tokens = proc.stdout.split("\x1f")
    assert any(t.startswith("--remap-path-prefix=") for t in tokens)
    idx = tokens.index("-C")
    assert tokens[idx + 1] == "link-arg=/DEBUG:NONE"


def test_dist_smoke_respects_has_windows():
    plan_job = graph.code(JOBS["plan"])
    smoke_job = graph.code(JOBS["dist-smoke"])
    assert "dist_smoke_os_json" in plan_job
    assert 'dist_smoke_os_json=["linux"]' in plan_job
    assert "matrix:\n        os: ${{ fromJSON(needs.plan.outputs.dist_smoke_os_json) }}" in smoke_job
