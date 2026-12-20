"""prune_plan.py 테스트: stdin JSON 입력 → stdout JSON 계획(삭제 가드 중심)."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))
import prune_plan


def run(capsys, data, keep=2):
    code = prune_plan.main(["--keep", str(keep)], stdin=io.StringIO(json.dumps(data)))
    return code, json.loads(capsys.readouterr().out)


def dev(n: int, sha: str = "abc1234") -> str:
    return f"v0.2.0.dev{n}-g{sha}"


def old_dev(n: int, sha: str = "abc1234") -> str:
    return f"0.2.0.dev{n}-g{sha}"


def test_keeps_newest_by_number_not_by_text(capsys):
    # dev9 와 dev10 은 문자열 순서와 숫자 순서가 다르다
    tags = [dev(9), dev(10), dev(2), dev(11)]
    code, out = run(capsys, {"tags": tags, "releases": [], "versions": []})
    assert code == 0
    assert out["delete_tags"] == [dev(2), dev(9)]


def test_release_tags_and_moving_tags_never_deleted(capsys):
    tags = ["v1.0.0", "v1", "v0.9.0", "1.0.0", old_dev(0), dev(1), dev(2), dev(3)]
    _, out = run(capsys, {"tags": tags, "releases": [], "versions": []})
    assert out["delete_tags"] == [old_dev(0), dev(1)]


def test_only_prerelease_releases_are_candidates(capsys):
    releases = [
        {"tag_name": dev(1), "prerelease": False},  # 정식으로 승격된 개발판
        {"tag_name": dev(2), "prerelease": True},
        {"tag_name": dev(3), "prerelease": True},
        {"tag_name": dev(4), "prerelease": True},
        {"tag_name": "v0.2.0", "prerelease": True},  # dev 패턴 아님
    ]
    tags = [r["tag_name"] for r in releases]
    _, out = run(capsys, {"tags": tags, "releases": releases, "versions": []})
    assert out["delete_releases"] == [dev(2)]
    assert dev(1) not in out["delete_tags"]
    assert "v0.2.0" not in out["delete_tags"]


def test_image_version_with_protected_tag_is_kept(capsys):
    versions = [
        {"id": 1, "tags": [dev(1)]},
        {"id": 2, "tags": [dev(2), "sha-1234567"]},
        {"id": 3, "tags": [dev(3), "v0.2.0"]},
        {"id": 4, "tags": [dev(4)]},
        {"id": 5, "tags": [dev(5), "edge"]},
        {"id": 6, "tags": [dev(6)]},
        {"id": 7, "tags": []},
    ]
    _, out = run(capsys, {"tags": [], "releases": [], "versions": versions})
    assert [v["id"] for v in out["delete_versions"]] == [1, 4]


def test_untagged_versions_are_never_deleted(capsys):
    versions = [{"id": i, "tags": []} for i in range(10)]
    _, out = run(capsys, {"tags": [], "releases": [], "versions": versions})
    assert out["delete_versions"] == []


def test_fewer_than_keep_deletes_nothing(capsys):
    data = {
        "tags": [dev(1)],
        "releases": [{"tag_name": dev(1), "prerelease": True}],
        "versions": [{"id": 1, "tags": [dev(1)]}],
    }
    _, out = run(capsys, data, keep=5)
    assert out == {"delete_releases": [], "delete_tags": [], "delete_versions": []}


def test_invalid_input_exits_2(capsys):
    assert prune_plan.main(["--keep", "2"], stdin=io.StringIO("not json")) == 2
    assert "입력 읽기 실패" in capsys.readouterr().err


def test_keep_below_one_exits_2(capsys):
    assert prune_plan.main(["--keep", "0"], stdin=io.StringIO("{}")) == 2


@pytest.mark.parametrize(
    "name", ["0.2.0.dev1", "0.2.0-g1234567", "vv0.2.0.dev1-gabc", "0.2.0.dev1-gXYZ", "v0.2.0"]
)
def test_non_dev_names_have_no_key(name):
    assert prune_plan.dev_key(name) is None


def test_mixed_old_and_v_prefixed_dev_images_pruned_while_release_kept(capsys):
    versions = [
        {"id": 1, "tags": [old_dev(1)]},
        {"id": 2, "tags": [dev(2)]},
        {"id": 3, "tags": [dev(3), "v0.2.0"]},
        {"id": 4, "tags": [dev(4)]},
        {"id": 5, "tags": [dev(5)]},
    ]
    _, out = run(capsys, {"tags": [], "releases": [], "versions": versions})
    assert [v["id"] for v in out["delete_versions"]] == [1, 2]
