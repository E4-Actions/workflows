#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""PR 직접 진입·자동 병합 보조 스크립트(표준 라이브러리, GitHub REST).

하위 명령:
  prepare  PR 제목(Conventional Commits·100자)·포크·대상 브랜치·Draft 여부를 검사하고 base/head SHA 와 auto_merge 를 출력한다
  merge    CI 결과에 따라 merge-queue 상태를 남기거나, 수동 병합 안내·충돌 알림·재검사 dispatch·squash 병합을 수행한다
  guard    기준 브랜치 갱신 후 열린 PR 의 충돌을 멱등 검사해 상태·댓글을 남기고(선택 시) 첫 무충돌 PR 을 연쇄 실행한다

토큰은 환경 변수 GH_TOKEN(필수)으로 받는다. squash 병합 PUT 요청에는 MERGE_GH_TOKEN 이 있으면 그 값을 쓰고,
없으면 GH_TOKEN 을 쓴다(`--require-merge-token` 이면 MERGE_GH_TOKEN 이 비었을 때 실패 상태·댓글을 남기고 exit 1).
PR 제목·브랜치 이름·커밋 메시지는 신뢰하지 않는 값이라 댓글에 넣을 때 neutralize 한다.

exit code: 0 성공, 1 조건 불충족·API 오류·병합 토큰 없음, 2 사용법·환경 오류
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

SHA_RE = re.compile(r"^[0-9a-f]{40}$")
REPO_RE = re.compile(r"^[\w.-]+/[\w.-]+$")
BRANCH_RE = re.compile(r"^[\w./-]+$")
WORKFLOW_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+\.ya?ml$")
CONTEXT = "merge-queue"
WORKFLOW_DIR = ".github/workflows/"
TITLE_MAX_LEN = 100
TITLE_RE = re.compile(
    r"^(feat|fix|docs|style|refactor|perf|test|build|ci|chore|revert)(\([a-z0-9._/-]+\))?!?: .+"
)
TRAILER_RE = re.compile(r"^[A-Za-z][A-Za-z0-9-]*: \S.*$")
NEXT_LINK_RE = re.compile(r'<([^>]+)>;\s*rel="next"')
NETWORK_ERRORS = (urllib.error.URLError, TimeoutError, ConnectionError)


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"HTTP {status}: {message}")
        self.status = status


class Api:
    """GitHub REST 최소 클라이언트. 5xx·429·속도 제한 403·네트워크 오류만 재시도한다."""

    def __init__(
        self, token: str, opener=urllib.request.urlopen, sleep=time.sleep, retries=3
    ):
        self.token, self.opener, self.sleep, self.retries = (
            token,
            opener,
            sleep,
            retries,
        )

    def _send(self, method: str, url: str, body=None, token: str | None = None):
        data = None if body is None else json.dumps(body).encode()
        auth_token = self.token if token is None else token
        for attempt in range(self.retries + 1):
            req = urllib.request.Request(url, data=data, method=method)
            req.add_header("Authorization", f"Bearer {auth_token}")
            req.add_header("Accept", "application/vnd.github+json")
            req.add_header("X-GitHub-Api-Version", "2022-11-28")
            try:
                with self.opener(req, timeout=60) as resp:
                    raw = resp.read()
                    return (json.loads(raw) if raw else None), resp.headers
            except urllib.error.HTTPError as err:
                text = err.read().decode(errors="replace") if err.fp else ""
                limited = err.code == 403 and (
                    "rate limit" in text.lower() or err.headers.get("Retry-After")
                )
                if (
                    err.code in (429, 500, 502, 503, 504) or limited
                ) and attempt < self.retries:
                    wait = 2**attempt
                    retry_after = err.headers.get("Retry-After") if err.headers else None
                    if retry_after and retry_after.isdigit():
                        wait = min(int(retry_after), 60)
                    self.sleep(wait)
                    continue
                raise ApiError(err.code, text[:300]) from None
            except NETWORK_ERRORS:
                if attempt >= self.retries:
                    raise
                self.sleep(2**attempt)
        raise AssertionError("unreachable")

    def call(
        self, method: str, path: str, body=None, token: str | None = None, **params
    ):
        url = path if path.startswith("https://") else "https://api.github.com" + path
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
        return self._send(method, url, body, token=token)[0]

    def paged(self, path: str, **params) -> list:
        params.setdefault("per_page", 100)
        url = path if path.startswith("https://") else "https://api.github.com" + path
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
        items: list = []
        while url:
            data, headers = self._send("GET", url, None)
            items.extend(data or [])
            link = headers.get("Link") or "" if headers else ""
            match = NEXT_LINK_RE.search(link)
            url = match.group(1) if match else ""
        return items


def write_outputs(values: dict[str, str]) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.writelines(f"{k}={v}\n" for k, v in values.items())


def neutralize(text: str, limit: int = 200) -> str:
    """신뢰하지 않는 글을 댓글에 넣을 때 멘션·링크·HTML·코드 표시가 작동하지 않게 한다."""
    text = re.sub(r"\s+", " ", text)[:limit]
    for ch, rep in (
        ("&", "&amp;"),
        ("<", "&lt;"),
        (">", "&gt;"),
        ("`", "'"),
        ("@", "@\u200b"),
        ("[", "\\["),
        ("#", "#\u200b"),
    ):
        text = text.replace(ch, rep)
    return text


def trailers(messages) -> list[str]:
    """커밋 메시지들의 꼬리표를 순서대로, 중복 없이 모은다(Co-authored-by 제외)."""
    seen, out = set(), []
    for msg in messages:
        paras = [p for p in msg.strip().split("\n\n")[1:] if p.strip()]
        if not paras:
            continue
        lines = paras[-1].splitlines()
        if not all(TRAILER_RE.match(ln) or ln.startswith((" ", "\t")) for ln in lines):
            continue
        for ln in lines:
            if (
                ln.startswith((" ", "\t"))
                or ln.lower().startswith("co-authored-by:")
                or ln in seen
            ):
                continue
            seen.add(ln)
            out.append(ln)
    return out


def head_sha(api: Api, repo: str, branch: str) -> str:
    sha = (
        api.call("GET", f"/repos/{repo}/commits/{urllib.parse.quote(branch, safe='')}")
        or {}
    ).get("sha", "")
    if not SHA_RE.match(sha):
        raise RuntimeError(f"HEAD sha 읽기 실패: {sha!r}")
    return sha


def set_status(
    api: Api,
    repo: str,
    sha: str,
    state: str,
    kind: str,
    base: str,
    text: str = "",
    run_url: str = "",
) -> None:
    """PR 커밋에 merge-queue 상태를 남긴다."""
    desc = f"{kind} base={base} {text}".strip()[:140]
    body: dict[str, str] = {"state": state, "context": CONTEXT, "description": desc}
    if run_url:
        body["target_url"] = run_url
    api.call("POST", f"/repos/{repo}/statuses/{sha}", body)


def _safe_set_status(
    api: Api,
    repo: str,
    sha: str,
    state: str,
    kind: str,
    base: str,
    text: str = "",
    run_url: str = "",
) -> None:
    """병합이 끝난 뒤 상태 기록이 실패해도 병합 결과를 뒤집지 않는다."""
    try:
        set_status(api, repo, sha, state, kind, base, text, run_url)
    except (ApiError, *NETWORK_ERRORS) as exc:
        print(f"경고: merge-queue 상태 기록 실패: {exc}", file=sys.stderr)


def comment_once(api: Api, repo: str, number: int, marker: str, body: str) -> bool:
    """표지(marker)가 아직 없을 때만 PR 에 댓글을 한 번 남긴다."""
    for existing in api.paged(f"/repos/{repo}/issues/{number}/comments"):
        if marker in (existing.get("body") or ""):
            return False
    api.call("POST", f"/repos/{repo}/issues/{number}/comments", {"body": body})
    return True


def _pr_detail(api: Api, repo: str, number: int, sleep=time.sleep) -> dict:
    """mergeable 이 계산 전(None)이면 최대 30초 안에서 다시 읽는다."""
    pr: dict = {}
    for wait in (0, 5, 10, 15):
        if wait:
            sleep(wait)
        pr = api.call("GET", f"/repos/{repo}/pulls/{number}") or {}
        if pr.get("mergeable") is not None:
            return pr
    return pr


def _dispatch_ci(
    api: Api,
    repo: str,
    workflow: str,
    base_branch: str,
    number: int,
    next_attempt: int,
) -> None:
    api.call(
        "POST",
        f"/repos/{repo}/actions/workflows/{workflow}/dispatches",
        {
            "ref": base_branch,
            "inputs": {"pr": str(number), "attempt": str(next_attempt)},
        },
    )


def pr_prepare(
    api: Api, repo: str, number: int, base_branch: str = "main"
) -> dict[str, str]:
    """PR 메타데이터와 제목 규칙(Conventional Commits·100자 이하)을 검사한다."""
    pr = api.call("GET", f"/repos/{repo}/pulls/{number}") or {}
    title = str(pr.get("title") or "")
    if not TITLE_RE.match(title):
        raise RuntimeError(
            f"PR 제목이 Conventional Commits 규칙과 맞지 않는다: {neutralize(title)}"
        )
    if len(title) > TITLE_MAX_LEN:
        raise RuntimeError(
            f"PR 제목이 {TITLE_MAX_LEN}자를 넘는다({len(title)}자): {neutralize(title)}"
        )
    head_obj = pr.get("head") or {}
    base_obj = pr.get("base") or {}
    head_repo = (head_obj.get("repo") or {}).get("full_name") or ""
    base_repo = (base_obj.get("repo") or {}).get("full_name") or ""
    same_repo = bool(head_repo and base_repo and head_repo == base_repo)
    is_base = base_obj.get("ref") == base_branch
    draft = bool(pr.get("draft"))
    head = str(head_obj.get("sha") or "")
    if not SHA_RE.match(head):
        raise RuntimeError(f"PR head SHA 읽기 실패: {head!r}")
    base = head_sha(api, repo, base_branch)
    run_ci = same_repo and is_base
    auto_merge = run_ci and not draft
    return {
        "pr_number": str(number),
        "base_sha": base,
        "head_sha": head,
        "draft": "true" if draft else "false",
        "auto_merge": "true" if auto_merge else "false",
        "run_ci": "true" if run_ci else "false",
    }


def _handle_non_success(
    api: Api,
    repo: str,
    number: int,
    head: str,
    base: str,
    gate_result: str,
    run_url: str,
    base_branch: str,
) -> tuple[dict, int]:
    pr_now = api.call("GET", f"/repos/{repo}/pulls/{number}") or {}
    if pr_now.get("merged") or pr_now.get("merged_at"):
        return {"number": number, "result": "skipped", "reason": "already-merged"}, 0
    if pr_now.get("state") == "closed":
        return {"number": number, "result": "skipped", "reason": "not-open"}, 0
    current_head = str((pr_now.get("head") or {}).get("sha") or "")
    if head and current_head and current_head != head:
        return {"number": number, "result": "skipped", "reason": "head-changed"}, 0
    target_sha = head or current_head
    target_base = base or head_sha(api, repo, base_branch)
    kind = "cancelled" if gate_result in ("cancelled", "skipped") else "failed"
    text = "검사 실패" if kind == "failed" else "취소·시간 초과"
    if SHA_RE.match(target_sha) and SHA_RE.match(target_base):
        set_status(api, repo, target_sha, "failure", kind, target_base, text, run_url)
    return {"number": number, "result": kind, "reason": gate_result}, 0


def _skip_reason(pr: dict, head: str, base_branch: str) -> str | None:
    if pr.get("merged") or pr.get("merged_at"):
        return "already-merged"
    if pr.get("state") != "open":
        return "not-open"
    head_obj = pr.get("head") or {}
    base_obj = pr.get("base") or {}
    if head_obj.get("sha") != head:
        return "head-changed"
    if pr.get("draft"):
        return "draft"
    if base_obj.get("ref") != base_branch:
        return "not-base"
    head_repo = (head_obj.get("repo") or {}).get("full_name") or ""
    base_repo = (base_obj.get("repo") or {}).get("full_name") or ""
    if not (head_repo and base_repo and head_repo == base_repo):
        return "fork"
    return None


def _has_active_run(api: Api, repo: str, workflow: str, head: str) -> bool:
    """같은 PR head SHA 에 실행 중·대기 중인 워크플로가 있는지 확인한다."""
    data = (
        api.call(
            "GET",
            f"/repos/{repo}/actions/workflows/{workflow}/runs",
            head_sha=head,
            per_page=10,
        )
        or {}
    )
    runs = data.get("workflow_runs") or []
    return any(r.get("status") in ("queued", "in_progress", "waiting") for r in runs)


def _has_conflict_status(api: Api, repo: str, head: str, base: str) -> bool:
    """동일 (head_sha, base_sha) 에 이미 conflict 실패 상태가 기록되었는지 확인한다."""
    statuses = api.call("GET", f"/repos/{repo}/commits/{head}/statuses") or []
    for st in statuses:
        if st.get("context") != CONTEXT or st.get("state") != "failure":
            continue
        desc = str(st.get("description") or "")
        if "conflict" in desc and f"base={base}" in desc:
            return True
    return False


def _eligible_open_prs(
    api: Api, repo: str, base_branch: str, exclude_number: int | None = None
) -> list[dict]:
    """연쇄 실행·충돌 가드 대상 열린 PR 목록을 FIFO(created_at, PR 번호) 순으로 돌려준다."""
    prs = api.paged(f"/repos/{repo}/pulls", state="open", base=base_branch)
    eligible: list[dict] = []
    for pr in prs:
        num = pr.get("number")
        if exclude_number is not None and num == exclude_number:
            continue
        if pr.get("draft") or pr.get("merged") or pr.get("merged_at"):
            continue
        head_obj = pr.get("head") or {}
        base_obj = pr.get("base") or {}
        if base_obj.get("ref") != base_branch:
            continue
        head_repo = (head_obj.get("repo") or {}).get("full_name") or ""
        base_repo = (base_obj.get("repo") or {}).get("full_name") or ""
        if not (head_repo and base_repo and head_repo == base_repo):
            continue
        eligible.append(pr)
    eligible.sort(
        key=lambda p: (str(p.get("created_at") or ""), int(p.get("number") or 0))
    )
    return eligible


def _mark_conflict_idempotent(
    api: Api,
    repo: str,
    number: int,
    head: str,
    base: str,
    title: str,
    base_branch: str,
    run_url: str = "",
) -> bool:
    """동일 (head_sha, base_sha) 에 충돌 상태·댓글이 없을 때만 기록한다."""
    if _has_conflict_status(api, repo, head, base):
        return False
    marker = f"<!-- ci-auto-merge:conflict:{head}:{base[:10]} -->"
    safe_title = neutralize(title)
    _safe_set_status(
        api, repo, head, "failure", "conflict", base, f"{base_branch} 과 충돌", run_url
    )
    body = (
        f"{marker}\nCI 자동 병합 중단: 커밋 `{head[:10]}` 이(가) `{base_branch}`"
        f"(`{base[:10]}`) 과 충돌. PR `{safe_title}`\n"
        f"결과 보기: {run_url or '(실행 주소 없음)'}"
    )
    comment_once(api, repo, number, marker, body)
    return True


def _cascade_next_prs(
    api: Api,
    repo: str,
    base_branch: str,
    dispatch_workflow: str,
    exclude_number: int | None = None,
    run_url: str = "",
    dispatch: bool = True,
    sleep=time.sleep,
) -> dict:
    """후속 열린 PR 의 충돌을 즉시 기록하고, 무충돌 첫 PR 1개를 FIFO 로 연쇄 실행한다."""
    summary: dict = {"conflicts": [], "dispatched": None, "skipped": []}
    try:
        current_base = head_sha(api, repo, base_branch)
        candidates = _eligible_open_prs(
            api, repo, base_branch, exclude_number=exclude_number
        )
    except (ApiError, RuntimeError, *NETWORK_ERRORS) as exc:
        print(f"경고: 후속 PR 조회 실패: {exc}", file=sys.stderr)
        summary["error"] = str(exc)
        return summary

    has_active = False
    for pr in candidates:
        num = pr.get("number")
        head = str((pr.get("head") or {}).get("sha") or "")
        if not isinstance(num, int) or not SHA_RE.match(head):
            continue
        try:
            detail = _pr_detail(api, repo, num, sleep=sleep)
            reason = _skip_reason(detail, head, base_branch)
            if reason is not None:
                summary["skipped"].append({"number": num, "reason": reason})
                continue
            mergeable = detail.get("mergeable")
            if mergeable is False:
                marked = _mark_conflict_idempotent(
                    api,
                    repo,
                    num,
                    head,
                    current_base,
                    str(detail.get("title") or pr.get("title") or ""),
                    base_branch,
                    run_url=run_url,
                )
                summary["conflicts"].append({"number": num, "marked": marked})
                continue
            if mergeable is None:
                summary["skipped"].append({"number": num, "reason": "mergeable-unknown"})
                continue
            if dispatch and summary["dispatched"] is None and not has_active:
                if _has_active_run(api, repo, dispatch_workflow, head):
                    has_active = True
                    summary["skipped"].append({"number": num, "reason": "already-running"})
                    continue
                _dispatch_ci(api, repo, dispatch_workflow, base_branch, num, 0)
                summary["dispatched"] = num
        except (ApiError, RuntimeError, *NETWORK_ERRORS) as exc:
            print(f"경고: 후속 PR #{num} 처리 실패: {exc}", file=sys.stderr)
            summary["skipped"].append({"number": num, "reason": f"error:{exc}"})
    return summary


def pr_guard(
    api: Api,
    repo: str,
    base_branch: str = "main",
    dispatch_workflow: str = "pr.yml",
    run_url: str = "",
    dispatch: bool = False,
    sleep=time.sleep,
) -> tuple[dict, int]:
    """기준 브랜치 갱신 뒤 열린 PR 들의 충돌을 멱등 검사한다."""
    data = _cascade_next_prs(
        api,
        repo,
        base_branch,
        dispatch_workflow,
        exclude_number=None,
        run_url=run_url,
        dispatch=dispatch,
        sleep=sleep,
    )
    return data, (1 if data.get("error") else 0)


def pr_merge(
    api: Api,
    repo: str,
    number: int,
    head: str,
    base: str,
    gate_result: str,
    run_url: str = "",
    attempt: int = 0,
    max_attempts: int = 5,
    dispatch_workflow: str = "pr.yml",
    base_branch: str = "main",
    merge_token: str = "",
    require_merge_token: bool = False,
    sleep=time.sleep,
) -> tuple[dict, int]:
    """CI 결과에 따라 상태 기록·수동 병합 안내·충돌 알림·재검사 호출·squash 병합을 수행한다."""
    if gate_result != "success":
        return _handle_non_success(
            api, repo, number, head, base, gate_result, run_url, base_branch
        )

    pr = _pr_detail(api, repo, number, sleep=sleep)
    reason = _skip_reason(pr, head, base_branch)
    if reason is not None:
        return {"number": number, "result": "skipped", "reason": reason}, 0

    files = api.paged(f"/repos/{repo}/pulls/{number}/files")
    if any(
        (f.get("filename") or "").startswith(WORKFLOW_DIR)
        or (f.get("previous_filename") or "").startswith(WORKFLOW_DIR)
        for f in files
    ):
        marker = f"<!-- ci-auto-merge:workflow:{head} -->"
        title = neutralize(str(pr.get("title") or ""))
        _safe_set_status(
            api, repo, head, "success", "manual", base, "CI 통과(수동 병합)", run_url
        )
        body = (
            f"{marker}\nCI 통과 (`{head[:10]}`). "
            f"PR `{title}` 은 `.github/workflows/` 변경 PR 이라 수동 병합 필요.\n"
            f"결과 보기: {run_url or '(실행 주소 없음)'}"
        )
        comment_once(api, repo, number, marker, body)
        return {"number": number, "result": "manual", "reason": "workflow-change"}, 0

    if pr.get("mergeable") is None:
        if attempt < max_attempts:
            _dispatch_ci(api, repo, dispatch_workflow, base_branch, number, attempt + 1)
            return {
                "number": number,
                "result": "requeued",
                "reason": "mergeable-unknown",
                "attempt": attempt + 1,
            }, 0
        marker = f"<!-- ci-auto-merge:mergeable-unknown:{head} -->"
        set_status(
            api, repo, head, "failure", "failed", base, "mergeable 미정", run_url
        )
        body = (
            f"{marker}\nCI 자동 병합 중단: 커밋 `{head[:10]}` 의 mergeable 상태가 "
            f"재시도({max_attempts}) 후에도 확정되지 않음.\n"
            f"결과 보기: {run_url or '(실행 주소 없음)'}"
        )
        comment_once(api, repo, number, marker, body)
        return {
            "number": number,
            "result": "failed",
            "reason": "mergeable-unknown",
            "attempt": attempt,
        }, 1

    if pr.get("mergeable") is False:
        marker = f"<!-- ci-auto-merge:conflict:{head} -->"
        title = neutralize(str(pr.get("title") or ""))
        set_status(
            api, repo, head, "failure", "conflict", base, f"{base_branch} 과 충돌", run_url
        )
        body = (
            f"{marker}\nCI 자동 병합 중단: 커밋 `{head[:10]}` 이(가) `{base_branch}` 과 충돌. "
            f"PR `{title}`\n결과 보기: {run_url or '(실행 주소 없음)'}"
        )
        comment_once(api, repo, number, marker, body)
        return {"number": number, "result": "conflict", "reason": "conflict"}, 1

    now_base = head_sha(api, repo, base_branch)
    if now_base != base:
        if attempt < max_attempts:
            _dispatch_ci(api, repo, dispatch_workflow, base_branch, number, attempt + 1)
            return {
                "number": number,
                "result": "requeued",
                "reason": "base-changed",
                "attempt": attempt + 1,
            }, 0
        marker = f"<!-- ci-auto-merge:max-attempts:{head} -->"
        set_status(
            api, repo, head, "failure", "failed", base, "재검사 횟수 초과", run_url
        )
        body = (
            f"{marker}\nCI 자동 병합 중단: 커밋 `{head[:10]}` 재검사 횟수({max_attempts}) 초과.\n"
            f"결과 보기: {run_url or '(실행 주소 없음)'}"
        )
        comment_once(api, repo, number, marker, body)
        return {
            "number": number,
            "result": "failed",
            "reason": "max-attempts",
            "attempt": attempt,
        }, 1

    if require_merge_token and not merge_token:
        marker = f"<!-- ci-auto-merge:merge-token-missing:{head} -->"
        set_status(
            api, repo, head, "failure", "merge-failed", base, "병합 토큰 없음", run_url
        )
        body = (
            f"{marker}\nCI 자동 병합 중단: 커밋 `{head[:10]}` 병합용 토큰이 비어 있음.\n"
            f"결과 보기: {run_url or '(실행 주소 없음)'}"
        )
        comment_once(api, repo, number, marker, body)
        return {
            "number": number,
            "result": "merge-failed",
            "reason": "merge-token-missing",
        }, 1

    commits = api.paged(f"/repos/{repo}/pulls/{number}/commits")
    msg = "\n".join(trailers([c["commit"]["message"] for c in commits]))
    try:
        api.call(
            "PUT",
            f"/repos/{repo}/pulls/{number}/merge",
            {
                "merge_method": "squash",
                "sha": head,
                "commit_title": f"{pr.get('title') or ''} (#{number})",
                "commit_message": msg,
            },
            token=merge_token or None,
        )
    except ApiError as err:
        after = api.call("GET", f"/repos/{repo}/pulls/{number}") or {}
        if after.get("merged") or after.get("merged_at"):
            _safe_set_status(
                api, repo, head, "success", "merged", base, "병합 완료", run_url
            )
            cascade = _cascade_next_prs(
                api,
                repo,
                base_branch,
                dispatch_workflow,
                exclude_number=number,
                run_url=run_url,
                dispatch=True,
                sleep=sleep,
            )
            return {
                "number": number,
                "result": "merged",
                "reason": "merged",
                "cascade": cascade,
            }, 0
        after_base = head_sha(api, repo, base_branch)
        if after_base != base and attempt < max_attempts:
            _dispatch_ci(api, repo, dispatch_workflow, base_branch, number, attempt + 1)
            return {
                "number": number,
                "result": "requeued",
                "reason": "base-changed",
                "attempt": attempt + 1,
            }, 0
        marker = f"<!-- ci-auto-merge:merge-failed:{head} -->"
        set_status(
            api, repo, head, "failure", "merge-failed", base, "병합 거절", run_url
        )
        body = (
            f"{marker}\nCI 자동 병합 거절: 커밋 `{head[:10]}` ({neutralize(str(err))}).\n"
            f"결과 보기: {run_url or '(실행 주소 없음)'}"
        )
        comment_once(api, repo, number, marker, body)
        return {
            "number": number,
            "result": "merge-failed",
            "reason": f"merge-error-{err.status}",
        }, 1

    _safe_set_status(api, repo, head, "success", "merged", base, "병합 완료", run_url)
    cascade = _cascade_next_prs(
        api,
        repo,
        base_branch,
        dispatch_workflow,
        exclude_number=number,
        run_url=run_url,
        dispatch=True,
        sleep=sleep,
    )
    return {
        "number": number,
        "result": "merged",
        "reason": "merged",
        "cascade": cascade,
    }, 0


def pattern(regex: re.Pattern, label: str):
    def check(value: str) -> str:
        if not regex.match(value):
            raise argparse.ArgumentTypeError(f"{label} 형식이 틀리다")
        return value

    return check


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    repo = pattern(REPO_RE, "repo")
    branch = pattern(BRANCH_RE, "branch")
    wf_name = pattern(WORKFLOW_NAME_RE, "dispatch-workflow")

    prep = sub.add_parser("prepare")
    prep.add_argument("--repo", required=True, type=repo)
    prep.add_argument("--number", required=True, type=int)
    prep.add_argument("--base-branch", default="main", type=branch)

    pm = sub.add_parser("merge")
    pm.add_argument("--repo", required=True, type=repo)
    pm.add_argument("--number", required=True, type=int)
    pm.add_argument("--head", default="")
    pm.add_argument("--base", default="")
    pm.add_argument(
        "--gate-result",
        required=True,
        choices=["success", "failure", "cancelled", "skipped"],
    )
    pm.add_argument("--run-url", default="")
    pm.add_argument("--attempt", type=int, default=0)
    pm.add_argument("--max-attempts", type=int, default=5)
    pm.add_argument("--dispatch-workflow", default="pr.yml", type=wf_name)
    pm.add_argument("--base-branch", default="main", type=branch)
    pm.add_argument("--require-merge-token", action="store_true")

    gd = sub.add_parser("guard")
    gd.add_argument("--repo", required=True, type=repo)
    gd.add_argument("--base-branch", default="main", type=branch)
    gd.add_argument("--dispatch-workflow", default="pr.yml", type=wf_name)
    gd.add_argument("--run-url", default="")
    gd.add_argument("--dispatch", action="store_true")
    return ap


def main(argv=None, api: Api | None = None) -> int:
    a = build_parser().parse_args(argv)
    token = os.environ.get("GH_TOKEN", "")
    if api is None:
        if not token:
            print("GH_TOKEN 이 필요하다", file=sys.stderr)
            return 2
        api = Api(token)
    try:
        if a.cmd == "prepare":
            data = pr_prepare(api, a.repo, a.number, base_branch=a.base_branch)
            write_outputs(data)
            print(json.dumps(data, ensure_ascii=False))
            return 0
        if a.cmd == "guard":
            data, code = pr_guard(
                api,
                a.repo,
                base_branch=a.base_branch,
                dispatch_workflow=a.dispatch_workflow,
                run_url=a.run_url,
                dispatch=a.dispatch,
            )
            print(json.dumps(data, ensure_ascii=False))
            return code
        merge_token = os.environ.get("MERGE_GH_TOKEN", "")
        data, code = pr_merge(
            api,
            a.repo,
            a.number,
            a.head,
            a.base,
            a.gate_result,
            run_url=a.run_url,
            attempt=a.attempt,
            max_attempts=a.max_attempts,
            dispatch_workflow=a.dispatch_workflow,
            base_branch=a.base_branch,
            merge_token=merge_token,
            require_merge_token=a.require_merge_token,
        )
        print(json.dumps(data, ensure_ascii=False))
        return code
    except (RuntimeError, ApiError) as exc:
        print(f"중단: {exc}", file=sys.stderr)
        return 1


def _utf8_streams() -> None:
    """stdin·stdout·stderr UTF-8 고정."""
    os.environ["PYTHONIOENCODING"] = "utf-8"
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


if __name__ == "__main__":
    _utf8_streams()
    sys.exit(main())
