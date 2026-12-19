"""scripts/pr_ops.py 단위 테스트(GitHub API 는 가짜 Api 로 대체)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "pr_ops.py"


def _load():
    spec = importlib.util.spec_from_file_location("pr_ops", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["pr_ops"] = mod
    spec.loader.exec_module(mod)
    return mod


ops = _load()
HEAD = "a" * 40
BASE = "b" * 40
NEW_BASE = "c" * 40


class FakeApi:
    def __init__(self, routes=None):
        self.routes = routes or {}
        self.calls: list[tuple[str, str, dict | None, str | None]] = []

    def call(self, method, path, body=None, token=None, **params):
        self.calls.append((method, path, body, token))
        handler = self.routes.get((method, path))
        if callable(handler):
            return handler(body, token, params)
        if isinstance(handler, Exception):
            raise handler
        return handler

    def paged(self, path, **params):
        return self.call("GET", path, **params) or []


def _pr(
    *,
    title="feat(ci): 자동 병합 테스트",
    draft=False,
    state="open",
    merged=False,
    head=HEAD,
    base_ref="main",
    head_repo="o/r",
    base_repo="o/r",
    mergeable=True,
):
    return {
        "title": title,
        "draft": draft,
        "state": state,
        "merged": merged,
        "mergeable": mergeable,
        "head": {"sha": head, "repo": {"full_name": head_repo}},
        "base": {"ref": base_ref, "repo": {"full_name": base_repo}},
    }


def _base_routes(pr_obj, *, main_sha=BASE, files=None, comments=None, commits=None):
    return {
        ("GET", "/repos/o/r/pulls/12"): pr_obj,
        ("GET", "/repos/o/r/commits/main"): {"sha": main_sha},
        ("GET", "/repos/o/r/pulls/12/files"): files or [{"filename": "src/a.py"}],
        ("GET", "/repos/o/r/issues/12/comments"): comments or [],
        ("GET", "/repos/o/r/pulls/12/commits"): commits
        or [
            {
                "commit": {
                    "message": "feat: a\n\nCo-authored-by: Bot <b@x>\nFixes: #1\n"
                }
            }
        ],
    }


def test_prepare_valid_and_draft_and_fork():
    api = FakeApi(_base_routes(_pr()))
    out = ops.pr_prepare(api, "o/r", 12)
    assert out == {
        "pr_number": "12",
        "base_sha": BASE,
        "head_sha": HEAD,
        "draft": "false",
        "auto_merge": "true",
        "run_ci": "true",
    }

    draft_api = FakeApi(_base_routes(_pr(draft=True)))
    out_draft = ops.pr_prepare(draft_api, "o/r", 12)
    assert out_draft["run_ci"] == "true"
    assert out_draft["auto_merge"] == "false"

    fork_api = FakeApi(_base_routes(_pr(head_repo="other/r")))
    out_fork = ops.pr_prepare(fork_api, "o/r", 12)
    assert out_fork["run_ci"] == "false"
    assert out_fork["auto_merge"] == "false"


@pytest.mark.parametrize("bad_title", ["invalid title", "feat: " + "가" * 100])
def test_prepare_rejects_bad_title(bad_title):
    api = FakeApi(_base_routes(_pr(title=bad_title)))
    with pytest.raises(RuntimeError):
        ops.pr_prepare(api, "o/r", 12)


def test_merge_non_success_sets_failure_status():
    api = FakeApi(_base_routes(_pr()))
    data, code = ops.pr_merge(api, "o/r", 12, HEAD, BASE, "failure", run_url="https://x")
    assert code == 0
    assert data["result"] == "failed"
    status = next(c for c in api.calls if c[1] == f"/repos/o/r/statuses/{HEAD}")
    assert status[2]["state"] == "failure"


def test_merge_workflow_change_sets_success_manual_status_and_comments():
    api = FakeApi(
        _base_routes(_pr(), files=[{"filename": ".github/workflows/ci.yml"}])
    )
    data, code = ops.pr_merge(api, "o/r", 12, HEAD, BASE, "success", run_url="https://x")
    assert code == 0
    assert data == {"number": 12, "result": "manual", "reason": "workflow-change"}
    status = next(c for c in api.calls if c[1] == f"/repos/o/r/statuses/{HEAD}")
    assert status[2]["state"] == "success"
    assert status[2]["description"].startswith("manual base=")
    assert any(c[1] == "/repos/o/r/issues/12/comments" and c[0] == "POST" for c in api.calls)


def test_merge_conflict_and_requeue_on_base_change():
    conflict_api = FakeApi(_base_routes(_pr(mergeable=False)))
    data, code = ops.pr_merge(conflict_api, "o/r", 12, HEAD, BASE, "success")
    assert code == 1 and data["result"] == "conflict"

    moved_api = FakeApi(_base_routes(_pr(mergeable=True), main_sha=NEW_BASE))
    data, code = ops.pr_merge(
        moved_api,
        "o/r",
        12,
        HEAD,
        BASE,
        "success",
        attempt=0,
        dispatch_workflow="ci.yml",
    )
    assert code == 0 and data["result"] == "requeued" and data["attempt"] == 1
    dispatch = next(
        c for c in moved_api.calls if c[1].endswith("/workflows/ci.yml/dispatches")
    )
    assert dispatch[2] == {"ref": "main", "inputs": {"pr": "12", "attempt": "1"}}


def test_merge_unknown_mergeable_requeues_and_stops_at_limit():
    api = FakeApi(_base_routes(_pr(mergeable=None)))
    data, code = ops.pr_merge(
        api, "o/r", 12, HEAD, BASE, "success", attempt=0, max_attempts=2, sleep=lambda _: None
    )
    assert code == 0 and data["result"] == "requeued"

    api_max = FakeApi(_base_routes(_pr(mergeable=None)))
    data, code = ops.pr_merge(
        api_max, "o/r", 12, HEAD, BASE, "success", attempt=2, max_attempts=2, sleep=lambda _: None
    )
    assert code == 1 and data["result"] == "failed" and data["reason"] == "mergeable-unknown"


def test_merge_requires_merge_token_when_enabled():
    api = FakeApi(_base_routes(_pr()))
    data, code = ops.pr_merge(
        api, "o/r", 12, HEAD, BASE, "success", merge_token="", require_merge_token=True
    )
    assert code == 1 and data["reason"] == "merge-token-missing"
    assert not any(c[0] == "PUT" for c in api.calls)


def test_merge_success_uses_merge_token_and_sets_success_status():
    api = FakeApi(_base_routes(_pr()))
    data, code = ops.pr_merge(
        api,
        "o/r",
        12,
        HEAD,
        BASE,
        "success",
        merge_token="app-tok",
        require_merge_token=True,
        run_url="https://x",
    )
    assert code == 0 and data["result"] == "merged"
    put = next(c for c in api.calls if c[0] == "PUT")
    assert put[3] == "app-tok"
    assert put[2]["commit_message"] == "Fixes: #1"
    status = next(c for c in api.calls if c[1] == f"/repos/o/r/statuses/{HEAD}")
    assert status[2]["state"] == "success"
    assert status[2]["description"].startswith("merged base=")


def test_merge_status_failure_does_not_fail_merged_pr():
    routes = _base_routes(_pr())
    routes[("POST", f"/repos/o/r/statuses/{HEAD}")] = ops.ApiError(500, "boom")
    api = FakeApi(routes)
    data, code = ops.pr_merge(api, "o/r", 12, HEAD, BASE, "success")
    assert code == 0 and data["result"] == "merged"
