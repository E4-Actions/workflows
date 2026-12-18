"""워크플로 YAML 구조 시험: 보안 경계·러너 입력·arm64 시험·prune-dev."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import workflow_graph

WF_DIR = Path(__file__).resolve().parent.parent / ".github" / "workflows"
REL_TEXT = (WF_DIR / "python-release.yml").read_text(encoding="utf-8")
BASH = shutil.which("bash")
SECRET_MARKS = ("dist_app", "DIST_GH_TOKEN", "create-github-app-token", "dist-token", "dist_token")


def code(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def steps(job: str) -> list[str]:
    return re.split(r"^      - ", code(job), flags=re.M)[1:]


def test_hook_jobs_have_no_dist_secrets():
    j = workflow_graph.jobs("python-release")
    for name in ("build-linux", "build-windows", "test-linux", "test-arm64", "test-windows", "publish", "image-push"):
        for mark in SECRET_MARKS + ("secrets.dist",):
            assert mark not in j[name], f"{name} 잡에 {mark}"


def test_dist_publish_has_no_caller_checkout_or_hooks():
    j = workflow_graph.jobs("python-release")
    job = j["dist-publish"]
    assert "ref: ${{ github.sha }}" not in job
    for hook in ("prepare", "assets", "install_check", "smoke"):
        assert f".{hook}" not in job
    assert "publish_dist.py publish" in job


def test_dist_smoke_has_no_token():
    j = workflow_graph.jobs("python-release")
    smoke = code(j["dist-smoke"])
    assert "permissions: {}" in smoke
    for bad in ("secrets.", "GH_TOKEN", "GITHUB_TOKEN", "github.token"):
        assert bad not in smoke
    assert "DIST_TAG_URL" in smoke and "DIST_STAGING_URL" in smoke


def test_dist_token_only_in_publish_steps_env():
    j = workflow_graph.jobs("python-release")
    for name in ("dist-publish", "dist-latest"):
        for step in steps(j[name]):
            if "DIST_GH_TOKEN:" in step:
                assert "publish_dist.py" in step


def test_reusable_workflows_require_runner_inputs_without_github_default():
    for name in ("prune-dev", "pr-title"):
        text = (WF_DIR / f"{name}.yml").read_text(encoding="utf-8").split("\njobs:\n", 1)[0]
        names = [n for n in re.findall(r"^      (runner[a-z_]*):\n", text, flags=re.M)]
        assert names, name
        for n in set(names):
            for block in re.findall(rf"^      {n}:\n((?:        .*\n)+)", text, flags=re.M):
                assert "required: true" in block and "default" not in block, (name, n)
        assert not re.search(r"default: (ubuntu|windows|macos)-", code((WF_DIR / f"{name}.yml").read_text(encoding="utf-8"))), name


def test_no_env_overrides_of_runner_default_variables():
    for path in sorted(WF_DIR.glob("*.yml")):
        bad = re.findall(r"^\s+(?:GITHUB|RUNNER)_[A-Z_]+:.*$", code(path.read_text(encoding="utf-8")), flags=re.M)
        assert [b for b in bad if "GITHUB_TOKEN" not in b] == [], path.name


def test_arm64_test_script_runs_hooks_in_same_order():
    sh = (WF_DIR.parent.parent / "scripts" / "arm64_test.sh").read_text(encoding="utf-8")
    order = [sh.index(m) for m in ('bash -c "$PRE_BUILD"', "uv venv", "import importlib", "pytest -q", 'bash -c "$SMOKE_COMMAND"', 'bash -c "$POST_INSTALL"')]
    assert order == sorted(order)
    assert "VENV_PY" in sh and "chown -R" in sh


def _run_arm64_script(tmp_path, env):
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
    assert r.stdout.count("hook downloads=unset") == 3
    assert r.stdout.count("temp ok") == 3
    calls = log.read_text(encoding="utf-8").splitlines()
    assert calls and all(c.endswith("downloads=never") for c in calls)


@pytest.mark.skipif(BASH is None or os.name == "nt", reason="bash·셔뱅 필요")
@pytest.mark.parametrize(("quick", "hooks"), [("true", ["smoke"]), ("false", ["smoke", "post"])])
def test_arm64_quick_test_skips_pytest_and_post_install(tmp_path, quick, hooks):
    env = {"QUICK_TEST": quick, "VERSION": "1.0.0", "SMOKE_COMMAND": "echo hook smoke", "POST_INSTALL": "echo hook post"}
    r, log = _run_arm64_script(tmp_path, env)
    assert r.returncode == 0, r.stderr
    assert re.findall(r"^hook (\w+)$", r.stdout, flags=re.M) == hooks
    assert (tmp_path / "installed-tests").exists() is (quick == "false")
    assert ("export" in log.read_text(encoding="utf-8")) is (quick == "false")


def test_prune_image_from_config_is_optional_and_off():
    text = (WF_DIR / "prune-dev.yml").read_text(encoding="utf-8")
    assert re.search(r"image_from_config:\n        description: .*\n        type: boolean\n        default: false\n", text)
    body = workflow_graph.jobs("prune-dev")["prune"].split("    steps:\n")[1]
    parts = re.split(r"^      - ", body, flags=re.MULTILINE)[1:]
    added = [p for p in parts if "inputs.image_from_config" in p]
    assert len(added) == 3 and all("if: inputs.image_from_config && inputs.image == ''" in p for p in added)
    users = [p for p in parts if '"$IMAGE"' in p or "${IMAGE" in p]
    assert len(users) == 2 and all("IMAGE: ${{ inputs.image || steps.config.outputs.image }}" in p for p in users)
