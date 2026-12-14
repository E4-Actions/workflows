"""merge_queue.py: 가짜 GitHub 로 고르기·마무리·병합 토큰을 확인한다(워크플로 구조는 test_python_ci.py)."""

from __future__ import annotations

import importlib.util
import io
import json
import re
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "merge_queue", ROOT / "scripts" / "merge_queue.py"
)
mq = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mq)

REPO = "o/r"
M0 = "a" * 40


def sha(n: int) -> str:
    return f"{n:040x}"


class FakeGH:
    """필요한 REST 경로만 흉내 낸다. 상태·댓글·병합 기록을 남긴다."""

    def __init__(self):
        self.main = M0
        self.prs: dict[int, dict] = {}
        self.statuses: dict[str, list[dict]] = {}
        self.comments: dict[int, list[str]] = {}
        self.events: dict[int, list[dict]] = {}
        self.files: dict[int, list[str]] = {}
        self.messages: dict[int, list[str]] = {}
        self.dates: dict[str, str] = {}
        self.merges: list[dict] = []
        self.clock = 100
        self.merge_error: int | None = None
        self.merge_applied = (
            False  # 오류를 내기 전에 실제로는 병합한 경우(재시도된 요청)
        )
        self.merge_exc: Exception | None = None
        self.on_merge = None  # 병합 요청 직전에 부를 함수(경합 흉내)
        self.null_mergeable: dict[int, int] = {}  # 번호 → 아직 null 로 돌려줄 횟수
        self.calls: list[tuple] = []

    def now(self) -> str:
        self.clock += 1
        return f"2026-12-14T00:{self.clock // 60:02d}:{self.clock % 60:02d}Z"

    def add_pr(
        self,
        n,
        *,
        label=True,
        title="feat: x",
        draft=False,
        fork=False,
        mergeable=True,
        files=("a.py",),
        date=None,
        msgs=("feat: x",),
    ):
        head = sha(n)
        self.prs[n] = {
            "number": n,
            "title": title,
            "draft": draft,
            "state": "open",
            "mergeable": mergeable,
            "labels": [{"name": "automerge"}] if label else [],
            "head": {"sha": head, "repo": {"full_name": "fork/r" if fork else REPO}},
            "base": {"ref": "main", "repo": {"full_name": REPO}},
        }
        self.files[n] = list(files)
        self.messages[n] = list(msgs)
        self.dates[head] = date or f"2026-12-13T00:00:{n:02d}Z"
        if label:
            self.events[n] = [
                {
                    "event": "labeled",
                    "label": {"name": "automerge"},
                    "created_at": "2026-12-13T00:00:00Z",
                }
            ]

    def get(self, path, **params):
        self.calls.append(("GET", path))
        if path == f"/repos/{REPO}":
            return {"default_branch": "main"}
        if path == f"/repos/{REPO}/branches/main":
            return {"commit": {"sha": self.main}}
        if m := re.fullmatch(rf"/repos/{REPO}/pulls/(\d+)", path):
            n = int(m[1])
            pr = dict(self.prs[n])
            if self.null_mergeable.get(n, 0) > 0:
                self.null_mergeable[n] -= 1
                pr["mergeable"] = None
            return pr
        if m := re.fullmatch(rf"/repos/{REPO}/commits/([0-9a-f]+)", path):
            return {"commit": {"committer": {"date": self.dates[m[1]]}}}
        raise AssertionError(path)

    def paged(self, path, **params):
        self.calls.append(("PAGED", path))
        if path == f"/repos/{REPO}/pulls":
            return [dict(p) for p in self.prs.values() if p["state"] == "open"]
        if m := re.fullmatch(rf"/repos/{REPO}/commits/([0-9a-f]+)/statuses", path):
            return list(reversed(self.statuses.get(m[1], [])))
        if m := re.fullmatch(rf"/repos/{REPO}/issues/(\d+)/events", path):
            return self.events.get(int(m[1]), [])
        if m := re.fullmatch(rf"/repos/{REPO}/issues/(\d+)/comments", path):
            return [{"body": b} for b in self.comments.get(int(m[1]), [])]
        if m := re.fullmatch(rf"/repos/{REPO}/pulls/(\d+)/files", path):
            return [{"filename": f} for f in self.files[int(m[1])]]
        if m := re.fullmatch(rf"/repos/{REPO}/pulls/(\d+)/commits", path):
            return [{"commit": {"message": t}} for t in self.messages[int(m[1])]]
        raise AssertionError(path)

    def post(self, path, body):
        self.calls.append(("POST", path))
        if m := re.fullmatch(rf"/repos/{REPO}/statuses/([0-9a-f]+)", path):
            self.statuses.setdefault(m[1], []).append(
                {**body, "created_at": self.now()}
            )
            return {}
        if m := re.fullmatch(rf"/repos/{REPO}/issues/(\d+)/comments", path):
            self.comments.setdefault(int(m[1]), []).append(body["body"])
            return {}
        raise AssertionError(path)

    def put(self, path, body):
        self.calls.append(("PUT", path))
        m = re.fullmatch(rf"/repos/{REPO}/pulls/(\d+)/merge", path)
        n = int(m[1])
        if self.on_merge:
            self.on_merge(self)
        if (self.merge_error or self.merge_exc) and not self.merge_applied:
            raise self.merge_exc or mq.ApiError(self.merge_error, "nope")
        assert body["sha"] == self.prs[n]["head"]["sha"]
        self.merges.append({"number": n, **body})
        self.prs[n].update(state="closed", merged=True)
        self.main = sha(1000 + len(self.merges))
        if self.merge_error or self.merge_exc:
            raise self.merge_exc or mq.ApiError(self.merge_error, "nope")
        return {}

    def last_status(self, n):
        return self.statuses[sha(n)][-1]


@pytest.fixture
def gh():
    return FakeGH()


def queue(gh):
    return mq.Queue(gh, REPO, sleep=lambda s: None)


def run_check(q, gh, n, result="success", **kw):
    """pick 한 PR 을 마무리까지 돌린다."""
    sel = q.pick()
    assert sel and sel["number"] == n
    return q.finish(
        n,
        sel["head_sha"],
        sel["base_sha"],
        sel["action"],
        result,
        kw.get("ci_head", sel["head_sha"]),
        kw.get("ci_base", sel["base_sha"]),
        "https://run",
    )


# ---- 고르기 ----
def test_order_label_first_then_oldest_push(gh):
    gh.add_pr(1, label=False, date="2026-12-01T00:00:00Z")
    gh.add_pr(2, date="2026-12-10T00:00:00Z")
    gh.add_pr(3, date="2026-12-05T00:00:00Z")
    assert queue(gh).select()["number"] == 3


def test_skips_fork_draft_bad_title_conflict(gh):
    gh.add_pr(1, fork=True)
    gh.add_pr(2, draft=True)
    gh.add_pr(3, title="그냥 제목")
    gh.add_pr(4, mergeable=False)
    assert queue(gh).select() is None


def test_workflow_pr_excluded_with_reason_once(gh):
    gh.add_pr(1, files=(".github/workflows/ci.yml",))
    q = queue(gh)
    assert q.select() is None
    st = gh.last_status(1)
    assert (
        st["state"] == "failure"
        and st["description"].startswith("excluded base=")
        and "워크플로" in st["description"]
    )
    assert q.select() is None
    assert len(gh.statuses[sha(1)]) == 1  # 다시 뽑히지도, 상태가 쌓이지도 않는다


@pytest.mark.parametrize(
    "run_id,want", [("42", f"https://gh.test/{REPO}/actions/runs/42"), ("", None)]
)
def test_status_links_to_the_run(gh, monkeypatch, run_id, want):
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://gh.test")
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setenv("GITHUB_RUN_ID", run_id)
    gh.add_pr(1, files=(".github/workflows/ci.yml",))
    queue(gh).select()
    assert gh.last_status(1).get("target_url") == want


def test_mergeable_null_is_retried(gh):
    gh.add_pr(1)
    gh.null_mergeable[1] = 2
    assert queue(gh).select()["number"] == 1


def test_mergeable_waits_about_60_seconds_total(gh):
    gh.add_pr(1)
    gh.null_mergeable[1] = 99
    waits = []
    q = mq.Queue(gh, REPO, sleep=waits.append)
    assert q.select() is None and q.unknown == 1
    assert 55 <= sum(waits) <= 65


def test_unknown_only_wakes_again_with_cap(gh):
    gh.add_pr(1)
    gh.null_mergeable[1] = 99
    q = queue(gh)
    q.select()
    assert q.follow_up(None, 0, 3) == (True, 1)
    assert q.follow_up(None, 2, 3) == (True, 3)
    assert q.follow_up(None, 3, 3) == (False, 0)  # 상한 뒤 멈춘다
    assert q.follow_up({"number": 1}, 3, 3) == (
        True,
        0,
    )  # 실제 PR 이 있으면 시도 횟수는 처음으로


def test_nothing_pending_does_not_wake(gh):
    q = queue(gh)
    q.select()
    assert q.follow_up(None, 0, 3) == (False, 0)


def test_conflict_with_label_marks_status_and_comments_once(gh):
    gh.add_pr(1, mergeable=False)
    q = queue(gh)
    assert q.select() is None and q.select() is None
    assert gh.last_status(1)["description"].startswith("conflict base=")
    assert (
        len(gh.comments[1]) == 1 and len(gh.statuses[sha(1)]) == 1
    )  # 다시 뽑지도 쌓지도 않는다
    gh.prs[1]["mergeable"] = (
        True  # 충돌이 풀려도 새 커밋이나 라벨 재부착이 있어야 다시 선다
    )
    assert q.select() is None
    gh.events[1].append(
        {
            "event": "labeled",
            "label": {"name": "automerge"},
            "created_at": "2099-01-01T00:00:00Z",
        }
    )
    assert q.select()["number"] == 1


def test_conflict_without_label_is_silent(gh):
    gh.add_pr(1, label=False, mergeable=False)
    assert queue(gh).select() is None
    assert 1 not in gh.comments and sha(1) not in gh.statuses


@pytest.mark.parametrize(
    "title", ["feat(Scope): x", "feat(a b): x", "feat: ", "Feat: x"]
)
def test_title_rule_matches_shared_workflow(gh, title):
    gh.add_pr(1, title=title)
    assert queue(gh).select() is None


def test_title_accepts_scope_and_breaking(gh):
    gh.add_pr(1, title="fix(skill-x/y.z)!: 고침")
    assert queue(gh).select()["number"] == 1


# ---- 마무리 ----
def test_pass_with_label_merges_squash_with_sha_and_trailers(gh):
    gh.add_pr(
        1,
        msgs=[
            "feat: a\n\n본문\n\nEvolve-Note: n1\nCo-authored-by: X <x@y>",
            "fix: b\n\nEvolve-Note: n1\nEvolve-Skill: s",
        ],
    )
    out = run_check(queue(gh), gh, 1)
    assert out["result"] == "merged" and out["next"] is False
    merge = gh.merges[0]
    assert merge["merge_method"] == "squash" and merge["sha"] == sha(1)
    assert merge["commit_message"].splitlines() == [
        "Evolve-Note: n1",
        "Evolve-Skill: s",
    ]
    assert gh.last_status(1)["description"].startswith("passed base=" + M0)


def test_trailers_ignore_non_trailer_paragraph():
    assert mq.trailers(["feat: x\n\n본문 한 줄: 설명이 아니다\n그냥 문장"]) == []
    assert mq.trailers(["feat: x\n\nEvolve-A: 1\n  이어진 줄\nEvolve-B: 2"]) == [
        "Evolve-A: 1",
        "Evolve-B: 2",
    ]


def test_pass_without_label_not_merged_not_repicked(gh):
    gh.add_pr(1, label=False)
    q = queue(gh)
    out = run_check(q, gh, 1)
    assert out["result"] == "passed" and not gh.merges and out["next"] is False
    assert q.select() is None


def test_label_added_later_merges_without_recheck_when_main_same(gh):
    gh.add_pr(1, label=False)
    q = queue(gh)
    run_check(q, gh, 1)
    gh.prs[1]["labels"] = [{"name": "automerge"}]
    gh.events[1] = [
        {
            "event": "labeled",
            "label": {"name": "automerge"},
            "created_at": "2026-12-14T09:00:00Z",
        }
    ]
    sel = q.pick()
    assert sel["action"] == "merge"
    out = q.finish(1, sel["head_sha"], sel["base_sha"], "merge", "skipped")
    assert out["result"] == "merged"
    assert (
        len([s for s in gh.statuses[sha(1)] if s["state"] == "pending"]) == 1
    )  # 재검사 없음


def test_label_added_later_rechecks_when_main_changed(gh):
    gh.add_pr(1, label=False)
    q = queue(gh)
    run_check(q, gh, 1)
    gh.prs[1]["labels"] = [{"name": "automerge"}]
    gh.main = sha(555)
    assert q.select()["action"] == "check"


def test_failure_comments_once_and_is_not_repicked(gh):
    gh.add_pr(1)
    gh.add_pr(2)
    q = queue(gh)
    out = run_check(q, gh, 1, result="failure")
    assert out["result"] == "failed" and out["next"] is True  # 다음은 PR 2
    assert len(gh.comments[1]) == 1 and "@" not in gh.comments[1][0]
    assert q.select()["number"] == 2
    q.comment_once(1, sha(1), "failed", "x")  # 같은 커밋 두 번째 시도
    assert len(gh.comments[1]) == 1


@pytest.mark.parametrize("result", ["cancelled", "skipped"])
def test_cancelled_or_timeout_still_finishes(gh, result):
    gh.add_pr(1)
    out = run_check(queue(gh), gh, 1, result=result)
    assert out["result"] == "failed" and gh.last_status(1)["description"].startswith(
        "cancelled"
    )
    assert not gh.merges


def test_ci_head_mismatch_is_failure(gh):
    gh.add_pr(1)
    out = run_check(queue(gh), gh, 1, ci_head=sha(99))
    assert out["result"] == "failed" and not gh.merges


def test_label_toggle_requeues_without_new_commit(gh):
    gh.add_pr(1)
    q = queue(gh)
    run_check(q, gh, 1, result="failure")
    assert q.select() is None
    gh.events[1].append(
        {
            "event": "labeled",
            "label": {"name": "automerge"},
            "created_at": "2099-01-01T00:00:00Z",
        }
    )
    assert q.select()["number"] == 1
    gh.events[1].append(
        {
            "event": "labeled",
            "label": {"name": "other"},
            "created_at": "2100-01-01T00:00:00Z",
        }
    )  # 다른 라벨은 무시


def test_new_commit_requeues_at_back(gh):
    gh.add_pr(1, date="2026-12-01T00:00:00Z")
    gh.add_pr(2, date="2026-12-02T00:00:00Z")
    q = queue(gh)
    run_check(q, gh, 1, result="failure")
    gh.prs[1]["head"]["sha"] = sha(11)  # 고쳐서 push
    gh.dates[sha(11)] = "2026-12-14T00:00:00Z"
    assert q.select()["number"] == 2


def test_stale_running_status_is_repicked(gh):
    gh.add_pr(1)
    q = queue(gh)
    q.pick()  # 마무리가 죽어 pending 만 남음
    assert q.select()["number"] == 1


# ---- 병합 직전 재확인 ----
@pytest.mark.parametrize(
    "mutate,reason",
    [
        (lambda gh: gh.prs[1].update(labels=[]), "no-label"),
        (lambda gh: gh.prs[1].update(draft=True), "draft"),
        (lambda gh: gh.prs[1].update(mergeable=False), "not-mergeable"),
        (lambda gh: setattr(gh, "main", sha(777)), "main-changed"),
        (lambda gh: gh.prs[1]["head"].update(sha=sha(42)), "head-changed"),
    ],
)
def test_merge_guards(gh, mutate, reason):
    gh.add_pr(1)
    q = queue(gh)
    ok, why = False, ""
    sel = q.pick()
    mutate(gh)
    ok, why = q.try_merge(1, sel["head_sha"], sel["base_sha"])
    assert (ok, why) == (False, reason) and not gh.merges


def test_main_changed_during_check_requeues_with_progress(gh):
    gh.add_pr(1)
    q = queue(gh)
    sel = q.pick()
    gh.main = sha(777)  # 손으로 병합
    out = q.finish(
        1,
        sel["head_sha"],
        sel["base_sha"],
        "check",
        "success",
        sel["head_sha"],
        sel["base_sha"],
    )
    assert (
        out["result"] == "passed"
        and out["reason"] == "main-changed"
        and out["next"] is True
    )
    out2 = run_check(q, gh, 1)  # 새 main 으로 한 번 더 검사하면 병합
    assert out2["result"] == "merged" and out2["next"] is False


def test_merge_rejected_does_not_loop(gh):
    gh.add_pr(1)
    gh.merge_error = 405
    q = queue(gh)
    out = run_check(q, gh, 1)
    assert out["next"] is False and gh.last_status(1)["description"].startswith(
        "merge-failed"
    )
    assert q.select() is None


def test_put_5xx_but_actually_merged_is_success(gh):
    gh.add_pr(1)
    gh.merge_error, gh.merge_applied = 405, True  # 재시도된 요청이 병합 뒤 405 를 받음
    out = run_check(queue(gh), gh, 1)
    assert out["result"] == "merged" and not gh.comments.get(1)
    assert not any(
        s["description"].startswith("merge-failed") for s in gh.statuses[sha(1)]
    )


def test_merge_rejected_because_main_changed_requeues_not_merge_failed(gh):
    gh.add_pr(1)
    gh.merge_error = 409
    gh.on_merge = lambda g: setattr(g, "main", sha(777))
    out = run_check(queue(gh), gh, 1)
    assert out["reason"] == "raced" and out["next"] is True and not gh.comments.get(1)
    assert gh.last_status(1)["description"].startswith("passed")
    gh.merge_error = None
    gh.on_merge = None
    assert run_check(queue(gh), gh, 1)["result"] == "merged"


def test_network_error_on_merge_does_not_mark_or_loop(gh):
    gh.add_pr(1)
    gh.merge_exc = urllib.error.URLError("reset")
    out = run_check(queue(gh), gh, 1)
    assert (
        out["reason"] == "network" and out["next"] is False and not gh.comments.get(1)
    )
    assert gh.last_status(1)["description"].startswith("passed")


def test_main_returns_1_on_network_error(monkeypatch, capsys):
    def boom(self, *a, **k):
        raise urllib.error.URLError("down")

    monkeypatch.setattr(mq.Api, "get", boom)
    monkeypatch.setenv("GH_TOKEN", "t")
    assert mq.main(["pick", "--repo", REPO]) == 1
    assert "API" in capsys.readouterr().err


def test_queue_drains_and_terminates(gh):
    for n in (1, 2, 3):
        gh.add_pr(n, date=f"2026-12-0{n}T00:00:00Z")
    q = queue(gh)
    results = []
    for _ in range(10):  # 실행 상한을 두고 next 가 거짓이 될 때까지
        sel = q.pick()
        if not sel:
            break
        out = q.finish(
            sel["number"],
            sel["head_sha"],
            sel["base_sha"],
            "check",
            "failure" if sel["number"] == 2 else "success",
            sel["head_sha"],
            sel["base_sha"],
        )
        results.append((sel["number"], out["result"]))
        if not out["next"]:
            break
    assert results == [(1, "merged"), (2, "failed"), (3, "merged")]


def test_neutralize():
    out = mq.neutralize("@user <b>`x`</b> [a](u) #12")
    assert (
        "@\u200buser" in out
        and "<b>" not in out
        and "`" not in out
        and "\\[a]" in out
        and "#\u200b12" in out
    )


# ---- HTTP 계층 ----
class Resp(io.BytesIO):
    def __init__(self, data: bytes, link=""):
        super().__init__(data)
        self.headers = {"Link": link}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def http_error(code, headers=None, body=b""):
    return urllib.error.HTTPError("u", code, "m", headers or {}, io.BytesIO(body))


def test_api_paginates_and_retries():
    seen, sleeps = [], []
    script = [
        http_error(502),
        Resp(b"[1,2]", '<https://api.github.com/p2>; rel="next"'),
        urllib.error.URLError("net"),
        Resp(b"[3]"),
    ]

    def opener(req, timeout):
        seen.append(req.full_url)
        item = script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    api = mq.Api(REPO, "t", opener=opener, sleep=sleeps.append)
    assert api.paged("/x") == [1, 2, 3]
    assert seen[-1] == "https://api.github.com/p2" and len(sleeps) == 2


def test_api_does_not_retry_client_errors_and_gives_up():
    api = mq.Api(
        REPO,
        "t",
        opener=lambda r, timeout: (_ for _ in ()).throw(http_error(404)),
        sleep=lambda s: None,
    )
    with pytest.raises(mq.ApiError) as e:
        api.get("/x")
    assert e.value.status == 404
    n = []
    api2 = mq.Api(
        REPO,
        "t",
        opener=lambda r, timeout: n.append(1) or (_ for _ in ()).throw(http_error(503)),
        sleep=lambda s: None,
        retries=2,
    )
    with pytest.raises(mq.ApiError):
        api2.get("/x")
    assert len(n) == 3


# ---- 병합 토큰 ----
class FakeHttp:
    """`main` 이 부르는 urlopen 자리. 요청을 FakeGH 로 넘기고 (메서드, 경로, 토큰)을 기록한다."""

    def __init__(self, gh):
        self.gh, self.seen = gh, []

    def __call__(self, req, timeout):
        path = req.full_url.removeprefix("https://api.github.com").split("?")[0]
        self.seen.append((req.method, path, req.headers["Authorization"]))
        if req.method == "GET":
            try:
                data = self.gh.get(path)
            except AssertionError:
                data = self.gh.paged(path)
        else:
            call = self.gh.post if req.method == "POST" else self.gh.put
            data = call(path, json.loads(req.data))
        return Resp(json.dumps(data).encode())


def finish_main(gh, monkeypatch, tmp_path, *extra, merge_token=None):
    """PR 1 의 검사 통과 뒤 마무리를 명령줄로 돌린다. (종료 코드, 요청 기록, GITHUB_OUTPUT)"""
    http = FakeHttp(gh)
    monkeypatch.setattr(mq.Api.__init__, "__defaults__", (http, lambda s: None, 0))
    monkeypatch.setattr(mq.Queue.__init__, "__defaults__", ("automerge", lambda s: None, None, False))
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setenv("GH_TOKEN", "base")
    monkeypatch.delenv("MERGE_GH_TOKEN", raising=False)
    if merge_token is not None:
        monkeypatch.setenv("MERGE_GH_TOKEN", merge_token)
    rc = mq.main(
        ["finish", "--repo", REPO, "--number", "1", "--head", sha(1), "--base", M0, "--action", "check",
         "--ci-result", "success", "--ci-head", sha(1), "--ci-base", M0, *extra]
    )
    return rc, http.seen, out.read_text(encoding="utf-8")


def test_merge_token_is_used_only_for_the_merge_request(gh, monkeypatch, tmp_path):
    gh.add_pr(1)
    rc, seen, _ = finish_main(gh, monkeypatch, tmp_path, "--require-merge-token", merge_token="app")
    assert rc == 0 and len(gh.merges) == 1
    assert {(m, t) for m, _, t in seen if t == "Bearer app"} == {("PUT", "Bearer app")}
    assert {t for m, _, t in seen if m != "PUT"} == {"Bearer base"}


def test_merge_uses_default_token_when_not_given(gh, monkeypatch, tmp_path):
    gh.add_pr(1)
    rc, seen, _ = finish_main(gh, monkeypatch, tmp_path)
    assert rc == 0 and len(gh.merges) == 1
    assert {t for _, _, t in seen} == {"Bearer base"}


def test_required_merge_token_missing_stops_without_merging(gh, monkeypatch, tmp_path, capsys):
    gh.add_pr(1)
    gh.add_pr(2)
    rc, seen, out = finish_main(gh, monkeypatch, tmp_path, "--require-merge-token", merge_token="")
    assert rc == 1 and not gh.merges and not [m for m, _, _ in seen if m == "PUT"]
    assert "next=false" in out  # 다음 PR 도 병합할 수 없다
    assert gh.last_status(1)["state"] == "failure" and len(gh.comments[1]) == 1
    assert "MERGE_GH_TOKEN" in capsys.readouterr().err


def test_required_merge_token_does_not_matter_without_label(gh, monkeypatch, tmp_path):
    gh.add_pr(1, label=False)
    rc, _, _ = finish_main(gh, monkeypatch, tmp_path, "--require-merge-token", merge_token="")
    assert rc == 0 and gh.last_status(1)["description"].startswith("passed")


def test_config_folder_change_is_not_excluded(gh):
    gh.add_pr(1, files=(".github/config/test.toml",))
    assert queue(gh).select()["number"] == 1


def test_renaming_a_workflow_away_is_excluded(gh, monkeypatch):
    gh.add_pr(1)
    real = gh.paged
    monkeypatch.setattr(
        gh, "paged",
        lambda path, **kw: [{"filename": "old.yml", "previous_filename": ".github/workflows/ci.yml"}]
        if path.endswith("/files") else real(path, **kw),
    )
    assert queue(gh).select() is None
