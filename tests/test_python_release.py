"""python-release.yml: 평탄화된 job 그래프·병렬 검증·권한 상한·보안 경계."""

from __future__ import annotations

import re

import pytest
import workflow_graph as graph

TEXT = (graph.WF_DIR / "python-release.yml").read_text(encoding="utf-8")
JOBS = graph.jobs("python-release")


def run(
    mode: str,
    *,
    image: str = "ghcr.io/o/app",
    arm64: bool = True,
    public_repo: str = "",
    public_check: str = "",
    fail: tuple[str, ...] = (),
    reused: bool = False,
):
    """`plan` 이 고른 mode 로 그래프를 돌려 성공한 job 집합과 전체 결과를 돌려준다."""
    plan = {
        "mode": mode,
        "channel": {"dev": "dev", "release": "release"}.get(mode, ""),
        "reuse": "true" if reused else "false",
    }
    config = {
        "image": image,
        "linux_arm64": arm64,
        "public_repo": public_repo,
        "public_check": public_check,
    }
    values = {f"needs.plan.outputs.{k}": v for k, v in plan.items()} | {
        "needs.plan.outputs.config": config,
    }
    result = graph.simulate("python-release", values, fail=fail)
    return {j for j, r in result.items() if r == "success"} - {"plan"}, result


def test_dev_builds_tests_checks_image_and_pushes():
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


def test_dev_without_image_skips_image_jobs():
    ran, _ = run("dev", image="")
    assert ran == {
        "build-linux",
        "build-windows",
        "test-linux",
        "test-arm64",
        "test-windows",
        "publish",
    }


def test_dev_without_arm64_skips_test_arm64():
    ran, _ = run("dev", arm64=False)
    assert "test-arm64" not in ran
    assert "publish" in ran and "image-push" in ran


@pytest.mark.parametrize("mode", ["dry", "none"])
def test_nothing_runs_without_channel(mode):
    assert run(mode)[0] == set()


def test_image_check_starts_in_parallel_with_tests_after_build_linux():
    assert graph.needs(JOBS["image-check"]) == ["plan", "build-linux"]
    assert graph.needs(JOBS["test-linux"]) == ["plan", "build-linux", "promote-check"]
    assert graph.needs(JOBS["test-windows"]) == ["plan", "build-windows", "promote-check"]


@pytest.mark.parametrize("broken", ["plan", "build-linux", "build-windows", "test-linux", "test-arm64", "test-windows", "image-check"])
def test_any_failure_before_publish_blocks_publish_and_image_push(broken):
    ran, _ = run("dev", fail=(broken,))
    assert not ran & {"publish", "image-push", "dist-publish"}


def test_reused_dev_build_skips_compile_and_runs_promote():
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


def test_reused_without_image_skips_promote_image_and_image_push():
    ran, _ = run("release", reused=True, image="")
    assert ran == {"promote-check", "test-linux", "test-arm64", "test-windows", "publish"}


@pytest.mark.parametrize("broken", ["plan", "promote-check", "promote-image", "test-linux", "test-windows"])
def test_failed_promote_stops_without_publish(broken):
    ran, _ = run("release", reused=True, fail=(broken,))
    assert not ran & {"publish", "image-push", "dist-publish"}


def test_release_with_public_repo_runs_dist_chain():
    ran, _ = run("release", reused=True, public_repo="o/app-dist", public_check="curl x")
    assert {"dist-publish", "dist-smoke", "dist-latest"} <= ran


def test_dist_smoke_failure_blocks_dist_latest():
    ran, _ = run("release", reused=True, public_repo="o/app-dist", public_check="curl x", fail=("dist-smoke",))
    assert "dist-publish" in ran
    assert "dist-latest" not in ran


def test_called_permissions_fit_documented_caller():
    """안쪽 job 이 선언한 권한이 부르는 job 의 권한을 넘으면 시작 전에 startup_failure."""
    assert graph.permission_excess("python-release", {"contents": "write", "packages": "write", "actions": "read"}) == []


def test_no_nested_reusable_workflow_calls():
    for name, body in JOBS.items():
        assert not re.search(r"^    uses:\s+\./\.github/workflows/", body, flags=re.M), name


def test_image_check_builds_per_platform_and_image_push_pushes():
    chk = graph.code(JOBS["image-check"])
    push = graph.code(JOBS["image-push"])
    assert "matrix:" in chk and "load: true" in chk and "push: false" in chk
    assert "비 root 실행 확인" in chk and "image_check" in chk
    assert "load: false" in push and "push: true" in push


def test_app_secrets_stay_away_from_hook_jobs():
    with_secret = {n for n, body in JOBS.items() if "secrets.dist_app" in body}
    assert with_secret == {"plan", "dist-publish", "dist-latest"}
    assert "secrets: inherit" not in graph.code(TEXT)


def test_release_and_dev_use_different_concurrency_groups():
    group = re.search(r"^  group: (.*)$", TEXT, flags=re.MULTILINE).group(1)
    assert "format('cut-{0}', github.ref)" in group and "github.run_id" in group
    assert "cancel-in-progress: false" in TEXT


def test_no_runner_label_or_private_value_in_code():
    labels = set(re.findall(r"runs-on: (.*)", graph.code(TEXT)))
    assert labels <= {
        "${{ vars.RUNNER_LIGHT }}",
        "${{ needs.plan.outputs.runner_linux }}",
        "${{ needs.plan.outputs.runner_windows }}",
        "${{ matrix.runner }}",
    }
