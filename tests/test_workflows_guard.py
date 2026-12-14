"""workflows_guard.py run: 명령의 결과는 그대로 두고, 워크플로가 달라 막힌 403 에만 할 일을 덧붙임."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
SHA = "a" * 40
# 실제 실행에서 나온 두 문구(gh release create, gh api)
DENIED_RELEASE = "HTTP 403: Resource not accessible by integration (https://api.github.com/repos/o/app/releases)"
DENIED_API = "gh: Resource not accessible by integration (HTTP 403)"
pytestmark = pytest.mark.skipif(os.name == "nt", reason="셔뱅 실행 파일 필요")

# contents 조회만 답함. TREE_HEAD·TREE_MAIN 이 "down" 이면 조회 실패
FAKE_GH = """import os, sys
url = sys.argv[2]
assert url.startswith("repos/o/app/contents/.github"), url
tree = os.environ["TREE_HEAD" if url.endswith("?ref=" + "a" * 40) else "TREE_MAIN"]
if tree == "down":
    sys.exit("HTTP 502")
print(tree)
"""


@pytest.fixture
def guard(tmp_path):
    gh = tmp_path / "gh"
    gh.write_text(f"#!{sys.executable}\n{FAKE_GH}", encoding="utf-8")
    gh.chmod(0o755)

    def call(error, *, code=1, channel="release", tag="v1.2.3", head="t1", main="t2"):
        child = f"import sys; print('out'); print({error!r}, file=sys.stderr); sys.exit({code})"
        env = os.environ | {
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "GITHUB_REPOSITORY": "o/app", "TREE_HEAD": head,
            "TREE_MAIN": main, "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        }
        done = subprocess.run(
            [sys.executable, str(SCRIPTS / "workflows_guard.py"), "run", "--channel", channel, "--tag", tag, "--sha", SHA,
             "--", sys.executable, "-c", child],
            env=env, capture_output=True, text=True, encoding="utf-8", timeout=30, check=False,
        )
        assert done.returncode == code and done.stdout == "out\n"
        assert done.stderr.startswith(error)  # 원래 오류가 먼저, 그대로
        summary = tmp_path / "summary"
        return done.stderr.removeprefix(error).strip(), summary.read_text(encoding="utf-8") if summary.exists() else ""

    return call


@pytest.mark.parametrize("error", [DENIED_RELEASE, DENIED_API])
@pytest.mark.parametrize("main", ["t2", ""])  # 수정, 폴더 삭제
def test_release_denied_shows_tag_commands(guard, error, main):
    added, summary = guard(error, main=main)
    assert added.startswith("::error ") and len(added.splitlines()) == 1
    for text in (added.replace("%0A", "\n"), summary):
        assert f"    git tag -a v1.2.3 {SHA} -m v1.2.3\n    git push origin v1.2.3" in text


def test_dev_denied_points_to_next_main_build(guard):
    added, summary = guard(DENIED_RELEASE, channel="dev", tag="1.2.3.dev4-gaaaaaaa")
    for text in (added, summary):
        assert "이어지는 main 빌드" in text and "git tag" not in text


@pytest.mark.parametrize(
    ("error", "kwargs"),
    [
        (DENIED_API, {"main": "t1"}),  # 워크플로가 같음: 다른 이유의 403
        ("HTTP 403: API rate limit exceeded", {}),
        ("HTTP 422: Validation Failed", {}),
        ("태그 v1.2.3 의 커밋이 다름", {}),
        (DENIED_API, {"code": 0}),
    ],
)
def test_other_results_are_left_alone(guard, error, kwargs):
    assert guard(error, **kwargs) == ("", "")


def test_failed_comparison_does_not_claim_a_reason(guard):
    added, summary = guard(DENIED_API, main="down")
    assert "::error" not in added and summary == ""
