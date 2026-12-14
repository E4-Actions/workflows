"""promote_image.py: 이미지 판 교체 절차와 확인. docker 는 이미지 저장소를 흉내 낸 실행기로 바꾼다."""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import promote_image

IMAGE = "ghcr.io/o/app"
SOURCE, PUSHED = "sha256:" + "1" * 64, "sha256:" + "2" * 64
LABEL = promote_image.VERSION_LABEL
BASE = {
    "Os": "linux", "Architecture": "amd64", "RootFS": {"Type": "layers", "Layers": ["sha256:a", "sha256:b"]},
    "Config": {
        "User": "10001:10001", "Env": ["PATH=/opt/venv/bin"], "Entrypoint": ["app"], "Cmd": None, "WorkingDir": "/app",
        "Labels": {LABEL: "0.3.1.dev2", "org.opencontainers.image.revision": "a" * 40},
    },
}


class Docker:
    """`docker` 명령 흉내. `tamper` 는 새 이미지 설정을 바꿈."""

    def __init__(self, tamper=None, uid="10001", pull_error=""):
        self.tamper, self.uid, self.pull_error = tamper, uid, pull_error
        self.calls, self.dockerfile, self.hook_env, self.tags = [], "", None, {}

    def __call__(self, args, *, env=None):
        self.calls.append(args)
        if args[0] == "bash":
            self.hook_env = env
            return "ok"
        command = args[1:3]
        if command[0] == "pull":
            if self.pull_error:
                raise promote_image.ImageError(self.pull_error)
        elif command == ["image", "inspect"]:
            return json.dumps([BASE if args[3].endswith(SOURCE) else self.promoted()])
        elif command == ["buildx", "build"]:
            context = Path(args[-1])
            assert sorted(p.name for p in context.iterdir()) == ["Dockerfile", "promote_wheel.py"]
            self.dockerfile = (context / "Dockerfile").read_text(encoding="utf-8")
            Path(args[args.index("--metadata-file") + 1]).write_text(json.dumps({"containerimage.digest": PUSHED}), encoding="utf-8")
        elif command[0] == "run":
            return f"{self.uid}\n"
        elif args[1:4] == ["buildx", "imagetools", "create"]:
            digests = [{"digest": a.split("@")[1]} for a in args if "@" in a]
            for i, a in enumerate(args):
                if a == "--tag":
                    self.tags[args[i + 1]] = digests
        elif args[1:4] == ["buildx", "imagetools", "inspect"]:
            return json.dumps({"digest": "sha256:" + "9" * 64, "manifests": self.tags[args[4]]})
        return ""

    def promoted(self):
        data = copy.deepcopy(BASE)
        data["RootFS"]["Layers"].append("sha256:c")
        data["Config"]["Labels"][LABEL] = "0.3.1"
        if self.tamper:
            self.tamper(data)
        return data


def build(docker, *extra):
    return promote_image.main([
        "build", "--image", IMAGE, "--sources", json.dumps({"linux/amd64": SOURCE}), "--dist", "my_app",
        "--from", "0.3.1.dev2", "--to", "0.3.1", "--verify", "bash check.sh", *extra,
    ], run=docker)


def test_adds_one_layer_and_pushes_without_tag(tmp_path, capsys):
    docker, out = Docker(), tmp_path / "out"
    assert build(docker, "--github-output", str(out)) == 0, capsys.readouterr().err
    assert out.read_text(encoding="utf-8") == f'digests={{"linux/amd64": "{PUSHED}"}}\ngone=false\n'
    lines = docker.dockerfile.splitlines()
    assert lines[0] == f"FROM {IMAGE}@{SOURCE}" and lines[-1] == "USER 10001:10001"
    assert sum(line.startswith(("RUN", "COPY", "ADD")) for line in lines) == 1
    pushed = next(a for a in next(c for c in docker.calls if c[1:3] == ["buildx", "build"]) if a.startswith("type=image"))
    assert "push-by-digest=true" in pushed and f"name={IMAGE}," in pushed
    assert docker.tags == {}
    assert docker.hook_env["VERSION"] == "0.3.1" and docker.hook_env["IMAGE_PLATFORM"] == "linux/amd64"


@pytest.mark.parametrize(
    "tamper",
    [
        lambda d: d["RootFS"]["Layers"].append("sha256:d"),
        lambda d: d["RootFS"]["Layers"].pop(),
        lambda d: d["RootFS"]["Layers"].__setitem__(0, "sha256:x"),
        lambda d: d["Config"].update(User="0:0"),
        lambda d: d["Config"].update(Entrypoint=["sh"]),
        lambda d: d["Config"].update(Cmd=["x"]),
        lambda d: d["Config"]["Labels"].update({LABEL: "0.3.1.dev2"}),
        lambda d: d["Config"]["Labels"].update(extra="1"),
        lambda d: d.update(Architecture="arm64"),
    ],
)
def test_any_other_difference_fails(tamper):
    assert build(Docker(tamper)) == 1


def test_root_user_fails():
    assert build(Docker(uid="0")) == 1


def test_failed_hook_fails():
    class Failing(Docker):
        def __call__(self, args, *, env=None):
            if args[0] == "bash":
                raise promote_image.ImageError("훅 실패")
            return super().__call__(args, env=env)

    assert build(Failing()) == 1


def test_pruned_source_falls_back_to_full_build(tmp_path):
    out, summary = tmp_path / "out", tmp_path / "summary"
    docker = Docker(pull_error="docker pull 실패: manifest unknown")
    assert build(docker, "--github-output", str(out), "--summary", str(summary)) == 0
    assert out.read_text(encoding="utf-8") == "digests={}\ngone=true\n"
    assert len(summary.read_text(encoding="utf-8").splitlines()) == 1


def test_registry_outage_is_a_failure():
    assert build(Docker(pull_error="docker pull 실패: 503 Service Unavailable")) == 1


def test_tag_groups_platforms_under_release_names():
    docker = Docker()
    digests = {"linux/amd64": SOURCE, "linux/arm64": PUSHED}
    argv = ["tag", "--image", IMAGE, "--digests", json.dumps(digests), "--tag", "v0.3.1", "--tag", "sha-aaaaaaa"]
    assert promote_image.main(argv, run=docker) == 0
    assert docker.tags == {f"{IMAGE}:{t}": [{"digest": SOURCE}, {"digest": PUSHED}] for t in ("v0.3.1", "sha-aaaaaaa")}


@pytest.mark.parametrize("digests", ["{}", "", '{"linux/amd64": "latest"}', json.dumps({"windows/amd64": SOURCE})])
def test_bad_digests_are_usage_errors(digests):
    with pytest.raises(SystemExit) as stop:
        promote_image.main(["tag", "--image", IMAGE, "--digests", digests, "--tag", "v0.3.1"], run=Docker())
    assert stop.value.code == 2
