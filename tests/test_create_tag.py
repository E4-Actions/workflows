"""create_tag.sh: 주석 태그 생성·재실행·충돌. gh 는 태그 저장소를 흉내 내는 가짜로 바꾼다."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "create_tag.sh"
BASH = shutil.which("bash")
SHA, OTHER, OBJECT = "a" * 40, "c" * 40, "d" * 40
pytestmark = pytest.mark.skipif(BASH is None or os.name == "nt", reason="bash·셔뱅 필요")

# 실제 API 와 같은 주소만 받는다. state: {"refs": {태그: 커밋}, "down": bool}
FAKE_GH = """import json, os, re, sys
path = os.environ["STATE"]
state = json.load(open(path, encoding="utf-8"))
url, rest = sys.argv[2], sys.argv[3:]
fields = dict(rest[i + 1].split("=", 1) for i, a in enumerate(rest) if a == "-f")
state["calls"].append([url, fields, os.environ.get("GH_TOKEN", "")])
code = 0
if state["down"]:
    print("HTTP 502", file=sys.stderr)
    code = 1
elif url.startswith("repos/o/app/git/matching-refs/tags/"):
    prefix = url.rsplit("/", 1)[1]
    print("\\n".join(f"refs/tags/{t}" for t in state["refs"] if t.startswith(prefix)))
elif url.startswith("repos/o/app/commits/refs/tags/"):
    print(state["refs"][url.rsplit("/", 1)[1]])
elif url == "repos/o/app/git/tags":
    state["object"] = fields["object"]
    print("d" * 40)
elif url == "repos/o/app/git/refs":
    assert fields["sha"] == "d" * 40
    state["refs"][fields["ref"].removeprefix("refs/tags/")] = state["object"]
    print(fields["ref"])
else:
    code = 1
json.dump(state, open(path, "w", encoding="utf-8"))
sys.exit(code)
"""


def run(tmp_path, refs, tag="v1.0.0", down=False):
    gh = tmp_path / "gh"
    gh.write_text(f"#!{sys.executable}\n{FAKE_GH}", encoding="utf-8")
    gh.chmod(0o755)
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"refs": refs, "down": down, "calls": []}), encoding="utf-8")
    env = {
        "PATH": f"{tmp_path}{os.pathsep}{os.environ.get('PATH', '')}", "STATE": str(state),
        "GITHUB_REPOSITORY": "o/app", "GH_TOKEN": "default-token",
    }
    done = subprocess.run(
        [BASH, str(SCRIPT), tag, SHA], env=env, capture_output=True, text=True, encoding="utf-8", timeout=30, check=False
    )
    return done, json.loads(state.read_text(encoding="utf-8"))


def posts(state):
    return [c for c in state["calls"] if c[1]]


def test_creates_annotated_tag_with_default_token(tmp_path):
    done, state = run(tmp_path, {"v1.0.0-old": OTHER})  # 앞부분만 같은 태그는 다른 태그
    assert done.returncode == 0, done.stderr
    assert state["refs"]["v1.0.0"] == SHA
    assert [c[0].rsplit("/", 1)[1] for c in posts(state)] == ["tags", "refs"]
    assert posts(state)[0][1]["type"] == "commit"
    assert {c[2] for c in state["calls"]} == {"default-token"}


def test_same_commit_is_accepted_without_writing(tmp_path):
    done, state = run(tmp_path, {"v1.0.0": SHA})
    assert done.returncode == 0, done.stderr
    assert posts(state) == []


def test_other_commit_fails_without_writing(tmp_path):
    done, state = run(tmp_path, {"v1.0.0": OTHER})
    assert done.returncode == 1 and OTHER in done.stderr
    assert posts(state) == [] and state["refs"]["v1.0.0"] == OTHER


def test_lookup_failure_is_not_treated_as_missing(tmp_path):
    done, state = run(tmp_path, {}, down=True)
    assert done.returncode != 0
    assert posts(state) == []


@pytest.mark.parametrize("tag", ["1.0.0", "v1.0", "v1.0.0-rc1", "v1.0.0 x"])
def test_bad_tag_name_is_usage_error(tmp_path, tag):
    done, state = run(tmp_path, {}, tag=tag)
    assert done.returncode == 2 and state["calls"] == []
