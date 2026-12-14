"""reuse_check.py: 개발판 실행 대기와 재사용 판정. gh·docker 는 응답을 흉내 낸 실행기로 바꾼다."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import reuse_check

SHA, OTHER = "a" * 40, "b" * 40
DEV, LABEL = "0.3.1.dev2", "0.3.1.dev2-gaaaaaaa"
IMAGE = "ghcr.io/o/app"
CONFIG = {
    "dist_name": "my_app", "image": IMAGE, "image_platforms": "linux/amd64,linux/arm64",
    "wheel_tags": {
        "wheels-Windows": "win_amd64", "wheels-Linux": "manylinux*_x86_64", "wheels-Linux-arm64": "manylinux*_aarch64",
    },
}
WHEELS = {
    f"my_app-{DEV}-cp315-cp315-{tag}.whl": tag.encode()
    for tag in ("win_amd64", "manylinux_2_28_x86_64", "manylinux_2_28_aarch64")
}


def platform_image(arch, digest, revision=SHA, version=DEV, wrap=False):
    data = {
        "architecture": arch, "os": "linux",
        "config": {"User": "1", "Labels": {reuse_check.REVISION: revision, reuse_check.VERSION: version}},
    }
    return {f"{IMAGE}@sha256:{digest * 64}": {f"linux/{arch}": data} if wrap else data}


class Remote:
    """정상 상태의 원격. 시험마다 한 군데만 바꿈."""

    def __init__(self):
        self.release = {"draft": False, "prerelease": True, "assets": [
            {"name": n, "state": "uploaded", "digest": f"sha256:{hashlib.sha256(d).hexdigest()}"} for n, d in WHEELS.items()
        ]}
        self.commit = SHA
        self.content = dict(WHEELS)
        self.images = platform_image("amd64", "1") | platform_image("arm64", "2")
        self.manifest = {"digest": "sha256:" + "9" * 64, "manifests": [{"digest": "sha256:" + d * 64} for d in "12"]}
        self.docker_calls = 0

    def __call__(self, args):
        if args[:2] == ["gh", "api"]:
            if args[2] == f"repos/o/app/releases/tags/{LABEL}" and self.release:
                return json.dumps(self.release)
            if args[2] == f"repos/o/app/commits/refs/tags/{LABEL}":
                return json.dumps({"sha": self.commit})
        elif args[:3] == ["gh", "release", "download"]:
            name, folder = args[args.index("--pattern") + 1], Path(args[args.index("--dir") + 1])
            if name in self.content:
                (folder / name).write_bytes(self.content[name])
                return ""
        elif args[:4] == ["docker", "buildx", "imagetools", "inspect"]:
            self.docker_calls += 1
            if args[4] == f"{IMAGE}:{LABEL}" and self.manifest:
                return json.dumps(self.manifest)
            if args[4] in self.images:
                return json.dumps(self.images[args[4]])
        raise reuse_check.NotReusable(f"{args[0]} 실패: not found")


@pytest.fixture
def check(tmp_path, monkeypatch, capsys):
    def call(remote, **config):
        monkeypatch.setenv("GITHUB_REPOSITORY", "o/app")
        monkeypatch.setenv("CONFIG", json.dumps(CONFIG | config))
        out, summary = tmp_path / "out", tmp_path / "summary"
        rc = reuse_check.main([
            "check", "--sha", SHA, "--label", LABEL, "--version", DEV, "--out", str(tmp_path / "wheels"),
            "--github-output", str(out), "--summary", str(summary),
        ], run=remote)
        assert rc == 0
        result = json.loads(capsys.readouterr().out)
        assert dict(line.split("=", 1) for line in out.read_text(encoding="utf-8").splitlines()) == result
        assert len(summary.read_text(encoding="utf-8").splitlines()) == 1
        return result

    return call


@pytest.mark.parametrize("wrap", [False, True])
def test_matching_dev_build_is_reused(check, tmp_path, wrap):
    remote = Remote()
    remote.images = platform_image("amd64", "1", wrap=wrap) | platform_image("arm64", "2", wrap=wrap)
    result = check(remote)
    assert result["reuse"] == "true"
    assert json.loads(result["image_sources"]) == {"linux/amd64": "sha256:" + "1" * 64, "linux/arm64": "sha256:" + "2" * 64}
    got = {str(p.relative_to(tmp_path / "wheels")): p.read_bytes() for p in (tmp_path / "wheels").rglob("*.whl")}
    assert got == {
        f"wheels-Windows/my_app-{DEV}-cp315-cp315-win_amd64.whl": b"win_amd64",
        f"wheels-Linux/my_app-{DEV}-cp315-cp315-manylinux_2_28_x86_64.whl": b"manylinux_2_28_x86_64",
        f"wheels-Linux-arm64/my_app-{DEV}-cp315-cp315-manylinux_2_28_aarch64.whl": b"manylinux_2_28_aarch64",
    }


def test_library_without_image_never_calls_docker(check):
    remote = Remote()
    result = check(remote, image="")
    assert result["reuse"] == "true" and result["image_sources"] == "{}" and remote.docker_calls == 0


def test_single_platform_image(check):
    remote = Remote()
    remote.manifest = {"digest": "sha256:" + "1" * 64}
    result = check(remote, image_platforms="linux/amd64")
    assert json.loads(result["image_sources"]) == {"linux/amd64": "sha256:" + "1" * 64}


def _missing_wheel(r):
    r.release["assets"].pop()


def _unfinished_wheel(r):
    r.release["assets"][0]["state"] = "starter"


def _damaged_wheel(r):
    r.content[next(iter(r.content))] = b"other"


def _pruned_wheel(r):
    r.content.clear()


@pytest.mark.parametrize(
    "change",
    [
        lambda r: setattr(r, "release", None),
        lambda r: r.release.update(prerelease=False),
        lambda r: r.release.update(draft=True),
        lambda r: setattr(r, "commit", OTHER),
        # 앞 7자만 같은 커밋
        lambda r: setattr(r, "commit", "a" * 7 + "b" * 33),
        _missing_wheel,
        _unfinished_wheel,
        _damaged_wheel,
        _pruned_wheel,
        lambda r: setattr(r, "manifest", None),
        lambda r: r.images.update(platform_image("arm64", "2", revision=OTHER)),
        lambda r: r.images.update(platform_image("arm64", "2", version="0.3.1.dev1")),
        lambda r: r.manifest["manifests"].pop(),
        lambda r: r.images.clear(),
    ],
)
def test_any_mismatch_means_full_build(check, change):
    remote = Remote()
    change(remote)
    result = check(remote)
    assert result["reuse"] == "false" and result["reason"]
    assert result["image_sources"] == "{}"


# --- wait ---


class Runs:
    """조회할 때마다 다음 상태를 주는 실행 목록. None 은 조회 실패."""

    def __init__(self, *states):
        self.states, self.urls = list(states), []

    def __call__(self, args):
        if args[2] == "repos/o/app/actions/runs/7":
            return json.dumps({"workflow_id": 42})
        self.urls.append(args[2])
        state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        if state is None:
            raise reuse_check.NotReusable("HTTP 502")
        return json.dumps({"workflow_runs": [{"id": 1, "status": s, "conclusion": "success"} for s in state]})


@pytest.fixture
def wait(monkeypatch, capsys):
    def call(runs, minutes="2"):
        now = [0.0]
        monkeypatch.setenv("GITHUB_REPOSITORY", "o/app")
        monkeypatch.setattr(reuse_check, "clock", lambda: now[0])
        monkeypatch.setattr(reuse_check, "sleep", lambda s: now.__setitem__(0, now[0] + s))
        argv = ["wait", "--run-id", "7", "--sha", SHA, "--branch", "main", "--limit-minutes", minutes]
        assert reuse_check.main(argv, run=runs) == 0
        return json.loads(capsys.readouterr().out)["reuse"], now[0]

    return call


@pytest.mark.parametrize(
    ("states", "reuse", "seconds"),
    [
        ([[]], "true", 0),
        ([["completed"]], "true", 0),
        ([["queued"], ["in_progress"], ["completed"]], "true", 60),
        ([["completed", "in_progress"], ["completed", "completed"]], "true", 30),
        ([["in_progress"], None, ["completed"]], "true", 60),
        ([None], "false", 60),
        ([["in_progress"]], "false", 120),
    ],
)
def test_wait(wait, states, reuse, seconds):
    runs = Runs(*states)
    assert wait(runs) == (reuse, seconds)
    assert all("/workflows/42/runs?" in u and f"head_sha={SHA}" in u and "event=push" in u for u in runs.urls)


@pytest.mark.parametrize(("sha", "minutes"), [("a" * 7, "1"), (SHA, "111")])
def test_bad_arguments(monkeypatch, sha, minutes):
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/app")
    argv = ["wait", "--run-id", "7", "--sha", sha, "--branch", "main", "--limit-minutes", minutes]
    try:
        assert reuse_check.main(argv, run=Runs([])) == 2
    except SystemExit as stop:
        assert stop.code == 2
