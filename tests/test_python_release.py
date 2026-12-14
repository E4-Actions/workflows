"""python-release.yml: 시작 조건·결과에 따라 도는 job 과 안쪽 부품에 넘기는 값."""

from __future__ import annotations

import re

import pytest
import workflow_graph as graph

TEXT = (graph.WF_DIR / "python-release.yml").read_text(encoding="utf-8")
JOBS = graph.jobs("python-release")
FULL = {"build", "test", "image-check", "publish", "image"}


def run(mode, *, image="ghcr.io/o/app", fail=()):
    """`plan` 이 고른 mode 로 그래프를 돌려 성공한 job 과 전체 결과를 돌려준다."""
    plan = {"mode": mode, "channel": {"dev": "dev", "release": "release"}.get(mode, ""), "reuse": "false"}
    values = {f"needs.plan.outputs.{k}": v for k, v in plan.items()} | {"needs.plan.outputs.config": {"image": image}}
    result = graph.simulate("python-release", values, fail=fail)
    return {j for j, r in result.items() if r == "success"} - {"plan"}, result


def with_block(job):
    body = JOBS[job].split("    with:\n", 1)[1]
    return dict(re.findall(r"^      (\w+): (.*)$", body, flags=re.MULTILINE))


def test_dev_builds_tests_publishes_and_prunes():
    assert run("dev")[0] == FULL | {"prune"}


def test_release_does_not_prune():
    assert run("release")[0] == FULL


@pytest.mark.parametrize("mode", ["dry", "none"])
def test_nothing_runs_without_channel(mode):
    assert run(mode)[0] == set()


def test_library_without_image():
    assert run("dev", image="")[0] == {"build", "test", "publish", "prune"}


@pytest.mark.parametrize("broken", ["plan", "build", "test", "image-check"])
def test_failure_before_publish_uploads_nothing(broken):
    ran, _ = run("dev", fail=(broken,))
    assert not ran & {"publish", "image", "prune"}


@pytest.mark.parametrize("broken", ["publish", "image"])
def test_failed_upload_stops_prune(broken):
    assert "prune" not in run("dev", fail=(broken,))[0]


def test_nested_workflows_use_same_commit_and_forward_helper_ref():
    for name, body in JOBS.items():
        for target in re.findall(r"^    uses: (.*)$", body, flags=re.MULTILINE):
            assert re.fullmatch(r"\./\.github/workflows/[a-z-]+\.yml", target), name
            head = (graph.WF_DIR / target.rsplit("/", 1)[1]).read_text(encoding="utf-8").split("\njobs:\n")[0]
            if "      workflows_ref:" in head:
                assert with_block(name)["workflows_ref"] == "${{ inputs.workflows_ref }}", name


def test_passed_inputs_exist_in_called_workflow():
    for name, body in JOBS.items():
        target = re.search(r"^    uses: \./\.github/workflows/(.*)$", body, flags=re.MULTILINE)
        if target:
            head = (graph.WF_DIR / target.group(1)).read_text(encoding="utf-8").split("\njobs:\n")[0]
            known = set(re.findall(r"^      (\w+):$", head, flags=re.MULTILINE))
            assert set(with_block(name)) <= known, name


def test_image_push_builds_the_checked_image():
    check, push = with_block("image-check"), with_block("image")
    assert check.pop("push") == "false" and push.pop("push") == "true" and push.pop("skip_checks") == "true"
    assert check == push


def test_tag_is_only_made_by_publish_with_plan_decision():
    asked = {n: with_block(n)["create_tag"] for n in JOBS if "create_tag:" in JOBS[n] and n != "plan"}
    assert asked == {"publish": "${{ needs.plan.outputs.create_tag == 'true' }}"}


def test_app_secrets_stay_away_from_hook_stages():
    with_secret = {n for n, body in JOBS.items() if "secrets.dist_app" in body}
    assert with_secret == {"build", "publish"}
    assert "secrets: inherit" not in graph.code(TEXT)


def test_release_and_dev_use_different_concurrency_groups():
    group = re.search(r"^  group: (.*)$", TEXT, flags=re.MULTILINE).group(1)
    assert "format('cut-{0}', github.ref)" in group and "github.run_id" in group
    assert "cancel-in-progress: false" in TEXT


def test_no_runner_label_or_private_value_in_code():
    labels = set(re.findall(r"runs-on: (.*)", graph.code(TEXT)))
    assert labels == {"${{ vars.RUNNER_LIGHT }}"}


def test_caller_input_never_reaches_shell_text():
    for block in re.findall(r"run: (?:\|\n((?:          .*\n)+)|(.*))", graph.code(TEXT)):
        assert "${{" not in "".join(block)
