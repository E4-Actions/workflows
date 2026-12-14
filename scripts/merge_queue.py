#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""병합 큐 판정기. 큐 워크플로(`python-ci.yml`)의 고르기(`pick`)와 마무리(`finish`)에서 돈다(PR 코드는 실행하지 않는다).

사용법:
  python merge_queue.py pick   --repo <소유자/저장소> [--label automerge]
  python merge_queue.py finish --repo <소유자/저장소> --number N --head SHA --base SHA --action check|merge \\
      --ci-result success|failure|cancelled|skipped [--ci-head SHA --ci-base SHA --run-url URL]
  pick·finish 공통: [--attempt N --max-attempts 3]
  finish: [--require-merge-token]
  토큰은 환경 변수 GH_TOKEN. 병합 요청에만 MERGE_GH_TOKEN 을 쓴다(없으면 GH_TOKEN, `--require-merge-token` 이면 병합하지 않고 exit 1).
  GITHUB_TOKEN 으로 병합하면 기본 브랜치 push 가 다른 워크플로를 시작하지 않으므로, 병합 뒤 이어질 워크플로가 있으면 App 토큰을 준다.
  결과는 stdout JSON 과 GITHUB_OUTPUT(pick: number·head_sha·base_sha·action·next·attempt, finish: next·attempt).

규칙
- 같은 저장소 브랜치의 PR 만 본다(포크 제외). 초안·제목 오류·충돌 PR 과 `.github/workflows/` 를 바꾸는 PR 은 거른다.
  워크플로 변경 PR 은 상태 `excluded` 로 이유를 남긴다(GITHUB_TOKEN 이 워크플로 변경을 병합할 수 없고 큐가 main 판 워크플로로 검사하기 때문).
- 결과는 PR 커밋의 상태(context `merge-queue`)로 남긴다. 설명 형식: `<종류> base=<검사한 main SHA 40자> <설명>`.
  종류: running(pending) / passed(success) / failed·cancelled·conflict·merge-failed·excluded(failure).
  conflict 는 automerge 라벨이 있는 PR 이 main 과 충돌할 때(댓글 한 번), merge-failed 는 병합 요청이 변화 없이 거절됐을 때다.
  `pr_check.py watch` 는 이 상태를 읽는다: failure 는 끝난 실패, success 는 통과(병합 전), PR 이 병합되면 merged.
- 순서: automerge 라벨 있는 PR 먼저, 그 안에서는 마지막 커밋이 빠른 순, 같으면 번호순.
- 다시 줄서기: 새 커밋(상태는 커밋별), 또는 라벨 재부착. 실패 상태보다 나중에 생긴 `labeled`(automerge) 이벤트가
  있으면 새 커밋 없이도 실패한 PR 을 다시 뽑는다(PR 이벤트 API 의 created_at 과 상태 created_at 비교).
- 통과한 PR 은 라벨이 있고 검사한 main 이 지금 main 과 같으면 검사 없이 병합 대상(merge), main 이 바뀌었으면 다시 검사(check).
  라벨 없이 통과·실패로 끝난 PR 은 다시 뽑지 않는다. 실패는 댓글을 커밋마다 한 번만(숨은 표지로 확인).
- 병합은 sha 를 지정해 squash 하고, 직전에 head·main·라벨·초안·충돌 여부를 다시 확인한다.
  병합 요청이 오류로 끝나면 PR 을 다시 읽어 병합돼 있으면 성공으로 본다. head·main 이 바뀌었거나 충돌이면 상태를 그대로 두고 다시 줄을 세운다.
  변화 없이 거절됐을 때만 `merge-failed` 로 막는다. 네트워크 오류는 상태를 바꾸지 않고 다음 이벤트·야간 깨우기에 맡긴다.
- mergeable 이 끝내 계산되지 않은 PR 만 남으면(병합 직후 흔함) 합계 약 60초 기다린 뒤 `--attempt` 를 올려 다시 깨운다. 상한(`--max-attempts`) 뒤엔 멈춘다.
  본문에는 PR 커밋들의 꼬리표(`Evolve-*` 등)만 중복 없이 모으고 Co-authored-by 는 넣지 않는다.
- 무한 반복 금지: finish 의 `next` 는 select 가 다음 PR 을 찾았을 때만 참이다. 방금 끝난 PR 은 통과·실패 상태가 남아 다시 뽑히지 않고,
  병합이 예기치 않게 거절되면 `merge-failed` 로 막아 같은 PR 이 계속 뽑히지 않는다.
  main 이 바뀌어 다시 검사하는 PR 은 그 검사가 끝나면 새 base 로 통과 상태가 남고, main 은 병합이 있을 때만 바뀌므로 진행이 보장된다.
- PR 제목·브랜치 이름·커밋 메시지는 신뢰하지 않는 값이다. 셸에 넣지 않고(이 스크립트가 API 로만 쓴다) 댓글에 넣을 때는 `neutralize` 한다.

exit code: 0 성공, 1 API 오류·잘못된 입력·병합 토큰 없음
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

NETWORK_ERRORS = (urllib.error.URLError, TimeoutError, ConnectionError)
CONTEXT = "merge-queue"
WORKFLOW_DIR = ".github/workflows/"
# 공용 pr-title.yml@v1 과 같은 규칙(scope 는 소문자·숫자·`._/-` 만)
TITLE_RE = re.compile(
    r"^(feat|fix|docs|style|refactor|perf|test|build|ci|chore|revert)(\([a-z0-9._/-]+\))?!?: .+"
)
TRAILER_RE = re.compile(r"^[A-Za-z][A-Za-z0-9-]*: \S.*$")
DESC_RE = re.compile(r"^([a-z][a-z-]*)(?: base=([0-9a-f]{40}))?")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def actions_run_url() -> str:
    """지금 Actions 실행의 주소(러너가 항상 주는 환경 변수). Actions 밖이면 빈 문자열."""
    server, repo, run = (
        os.environ.get(k, "")
        for k in ("GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID")
    )
    return f"{server}/{repo}/actions/runs/{run}" if server and repo and run else ""


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"HTTP {status}: {message}")
        self.status = status


class MergeTokenMissing(Exception):
    """병합 전용 토큰이 필요한데 없음."""


class Api:
    """GitHub REST. 페이지 넘김(Link 헤더)과 일시 오류 재시도(5xx·429·속도 제한 403·네트워크 오류)를 맡는다."""

    def __init__(
        self, repo, token, opener=urllib.request.urlopen, sleep=time.sleep, retries=4
    ):
        self.repo, self.token, self.opener, self.sleep, self.retries = (
            repo,
            token,
            opener,
            sleep,
            retries,
        )

    def _url(self, path, params):
        url = path if path.startswith("https://") else "https://api.github.com" + path
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
        return url

    def _send(self, method, url, body):
        data = None if body is None else json.dumps(body).encode()
        for attempt in range(self.retries + 1):
            req = urllib.request.Request(url, data=data, method=method)
            req.add_header("Authorization", f"Bearer {self.token}")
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
                    wait = (
                        int(err.headers.get("Retry-After") or 0) if err.headers else 0
                    )
                    self.sleep(min(wait or 2**attempt, 60))
                    continue
                raise ApiError(err.code, text[:300]) from None
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                if attempt >= self.retries:
                    raise
                self.sleep(2**attempt)
        raise AssertionError("unreachable")

    def get(self, path, **params):
        return self._send("GET", self._url(path, params), None)[0]

    def paged(self, path, **params):
        params.setdefault("per_page", 100)
        url, items = self._url(path, params), []
        while url:
            data, headers = self._send("GET", url, None)
            items.extend(data or [])
            m = re.search(r'<([^>]+)>;\s*rel="next"', headers.get("Link") or "")
            url = m.group(1) if m else None
        return items

    def post(self, path, body):
        return self._send("POST", self._url(path, None), body)[0]

    def put(self, path, body):
        return self._send("PUT", self._url(path, None), body)[0]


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


def parse_status(st):
    """상태 객체 → (종류, 검사한 main SHA 또는 None)."""
    m = DESC_RE.match((st or {}).get("description") or "")
    return (m.group(1), m.group(2)) if m else ("unknown", None)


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


class Queue:
    def __init__(
        self,
        gh,
        repo,
        label="automerge",
        sleep=time.sleep,
        merge_gh=None,
        require_merge_token=False,
    ):
        self.gh, self.repo, self.label, self.sleep = gh, repo, label, sleep
        # 병합 요청에만 쓴다. 전용 토큰을 요구하면 기본 토큰으로 대신하지 않는다
        self.merge_gh = merge_gh or (None if require_merge_token else gh)
        self.base_path = f"/repos/{repo}"
        self.unknown = 0

    # -- 조회 --
    def main_sha(self) -> str:
        info = self.gh.get(self.base_path)
        return self.gh.get(f"{self.base_path}/branches/{info['default_branch']}")[
            "commit"
        ]["sha"]

    def default_branch(self) -> str:
        return self.gh.get(self.base_path)["default_branch"]

    def latest_status(self, sha):
        for st in self.gh.paged(f"{self.base_path}/commits/{sha}/statuses"):
            if st.get("context") == CONTEXT:
                return st
        return None

    def label_time(self, number):
        times = [
            e["created_at"]
            for e in self.gh.paged(f"{self.base_path}/issues/{number}/events")
            if e.get("event") == "labeled"
            and (e.get("label") or {}).get("name") == self.label
        ]
        return max(times) if times else ""

    def detail(self, number):
        """mergeable 이 아직 계산 전(null)이면 합계 60초 안에서 다시 읽는다. 끝내 null 이면 그대로 돌려준다."""
        for wait in (0, 5, 10, 15, 30):
            self.sleep(wait)
            pr = self.gh.get(f"{self.base_path}/pulls/{number}")
            if pr.get("mergeable") is not None:
                return pr
        return pr

    def set_status(self, sha, state, kind, base, text=""):
        desc = f"{kind} base={base} {text}".strip()[:140]
        body = {"state": state, "context": CONTEXT, "description": desc}
        if url := actions_run_url():
            body["target_url"] = url  # 감시하는 세션이 실패 로그를 바로 찾는다
        self.gh.post(f"{self.base_path}/statuses/{sha}", body)

    # -- 고르기 --
    def decide(self, pr, main):
        """커밋·상태·라벨로 'check'(검사)·'merge'(검사 없이 병합)·None(건너뜀)을 정한다."""
        has_label = any(lb["name"] == self.label for lb in pr["labels"])
        st = self.latest_status(pr["head"]["sha"])
        kind, st_base = parse_status(st)
        if st is None or kind == "running":
            return "check", has_label
        if kind == "passed":
            if not has_label:
                return None, has_label
            return ("merge" if st_base == main else "check"), has_label
        if has_label and self.label_time(pr["number"]) > st["created_at"]:
            return "check", has_label  # 실패 뒤에 라벨을 떼었다 붙였다
        return None, has_label

    def select(self, mark_excluded=True):
        main_branch, main = self.default_branch(), self.main_sha()
        self.unknown = 0
        cands = []
        for pr in self.gh.paged(f"{self.base_path}/pulls", state="open"):
            head_repo = (pr["head"].get("repo") or {}).get("full_name")
            if (
                pr.get("draft")
                or head_repo != pr["base"]["repo"]["full_name"]
                or pr["base"]["ref"] != main_branch
            ):
                continue
            if not TITLE_RE.match(pr["title"]):
                continue
            action, has_label = self.decide(pr, main)
            if action:
                commit = self.gh.get(f"{self.base_path}/commits/{pr['head']['sha']}")
                date = commit["commit"]["committer"]["date"]
                cands.append(
                    ((0 if has_label else 1, date, pr["number"]), pr, action, has_label)
                )
        for _, pr, action, has_label in sorted(cands, key=lambda c: c[0]):
            number, head = pr["number"], pr["head"]["sha"]
            detail = self.detail(number)
            if (
                detail.get("mergeable") is None
            ):  # 끝내 계산되지 않음: 건너뛰되 다시 깨울 수 있게 센다
                self.unknown += 1
                continue
            if detail["mergeable"] is False:
                if (
                    has_label and mark_excluded
                ):  # 라벨 있는 PR 의 충돌은 상태와 댓글 한 번으로 알린다
                    self.set_status(head, "failure", "conflict", main, "main 과 충돌")
                    self.comment_once(number, head, "conflict", "")
                continue
            if action == "check":
                files = self.gh.paged(f"{self.base_path}/pulls/{number}/files")
                if any(
                    f["filename"].startswith(WORKFLOW_DIR)
                    or (f.get("previous_filename") or "").startswith(WORKFLOW_DIR)
                    for f in files
                ):
                    if mark_excluded:
                        self.set_status(
                            head,
                            "failure",
                            "excluded",
                            main,
                            "워크플로 변경 PR 은 큐 제외. ci.yml 수동 실행 뒤 손으로 병합",
                        )
                    continue
            return {
                "number": number,
                "head_sha": head,
                "base_sha": main,
                "action": action,
            }
        return None

    def pick(self):
        sel = self.select()
        if sel and sel["action"] == "check":
            self.set_status(
                sel["head_sha"], "pending", "running", sel["base_sha"], "검사 중"
            )
        return sel

    def follow_up(self, sel, attempt=0, max_attempts=3):
        """다음 실행을 띄울지와 그 실행의 attempt. 뽑을 PR 이 있으면 (참, 0), mergeable 미정 PR 만 남았으면 상한까지 (참, attempt+1)."""
        if sel:
            return True, 0
        if self.unknown and attempt < max_attempts:
            return True, attempt + 1
        return False, 0

    # -- 마무리 --
    def comment_once(self, number, sha, kind, run_url):
        marker = f"<!-- merge-queue:{kind}:{sha} -->"
        for c in self.gh.paged(f"{self.base_path}/issues/{number}/comments"):
            if marker in (c.get("body") or ""):
                return False
        pr = self.gh.get(f"{self.base_path}/pulls/{number}")
        body = (
            f"{marker}\n병합 큐: 커밋 `{sha[:10]}` 이(가) `{kind}` 로 끝났다. PR `{neutralize(pr['title'])}`\n"
            f"결과 보기: {run_url or '(실행 주소 없음)'}\n"
            f"고쳐서 push 하면 다시 줄을 서고, 코드 탓이 아닌 실패(러너 장애 등)는 `{self.label}` 라벨을 떼었다 붙이면 다시 검사한다."
        )
        self.gh.post(f"{self.base_path}/issues/{number}/comments", {"body": body})
        return True

    def try_merge(self, number, head, base):
        """병합 직전 head·main·라벨·초안·충돌을 다시 확인하고 sha 를 지정해 squash 한다. (병합했는지, 사유)"""
        pr = self.detail(number)
        if pr["state"] != "open" or pr["head"]["sha"] != head:
            return False, "head-changed"
        if pr.get("draft"):
            return False, "draft"
        if not any(lb["name"] == self.label for lb in pr["labels"]):
            return False, "no-label"
        if pr.get("mergeable") is not True:
            return False, "not-mergeable"
        if self.main_sha() != base:
            return False, "main-changed"
        commits = self.gh.paged(f"{self.base_path}/pulls/{number}/commits")
        if self.merge_gh is None:
            raise MergeTokenMissing
        msg = "\n".join(trailers([c["commit"]["message"] for c in commits]))
        try:
            self.merge_gh.put(
                f"{self.base_path}/pulls/{number}/merge",
                {
                    "merge_method": "squash",
                    "sha": head,
                    "commit_title": f"{pr['title']} (#{number})",
                    "commit_message": msg,
                },
            )
        except NETWORK_ERRORS + (ApiError,) as err:
            return self.after_merge_error(number, head, base, err)
        return True, "merged"

    def after_merge_error(self, number, head, base, err):
        """병합 요청이 오류로 끝났을 때 PR 을 다시 읽어 실제 결과를 가른다(재시도된 요청은 병합된 뒤 405 를 받을 수 있다)."""
        try:
            pr = self.gh.get(f"{self.base_path}/pulls/{number}")
            main_now = self.main_sha()
        except NETWORK_ERRORS + (ApiError,):
            return False, "network"
        if pr.get("merged") or pr.get("merged_at"):
            return True, "merged"
        if not isinstance(err, ApiError):
            return False, "network"
        if (
            pr["state"] != "open"
            or pr["head"]["sha"] != head
            or main_now != base
            or pr.get("mergeable") is False
        ):
            return False, "raced"  # 상태는 그대로 두고 다시 줄을 세운다
        raise err

    def finish(
        self,
        number,
        head,
        base,
        action,
        ci_result,
        ci_head="",
        ci_base="",
        run_url="",
        attempt=0,
        max_attempts=3,
    ):
        merged, reason = False, ""
        passed = action == "merge"
        if action == "check":
            passed = ci_result == "success" and ci_head == head and ci_base == base
            if passed:
                self.set_status(head, "success", "passed", base, "검사 통과")
            else:
                kind = (
                    "cancelled" if ci_result in ("cancelled", "skipped") else "failed"
                )
                self.set_status(
                    head,
                    "failure",
                    kind,
                    base,
                    "검사 실패" if kind == "failed" else "취소·시간 초과",
                )
                self.comment_once(number, head, kind, run_url)
        if passed:
            try:
                merged, reason = self.try_merge(number, head, base)
            except ApiError as err:
                reason = f"merge-error-{err.status}"
                self.set_status(head, "failure", "merge-failed", base, "병합 거절")
                self.comment_once(number, head, "merge-failed", run_url)
            except MergeTokenMissing:
                reason = "merge-token-missing"
                self.set_status(
                    head, "failure", "merge-failed", base, "병합용 App 토큰 없음"
                )
                self.comment_once(number, head, "merge-failed", run_url)
        # 네트워크 오류로 끝났으면 바로 다시 띄우지 않는다(다음 이벤트·야간 깨우기에 맡김).
        # 병합 토큰이 없으면 다음 PR 도 병합할 수 없으므로 멈춘다
        nxt, next_attempt = (
            (False, 0)
            if reason in ("network", "merge-token-missing")
            else self.follow_up(self.select(), attempt, max_attempts)
        )
        return {
            "number": number,
            "result": "merged" if merged else ("passed" if passed else "failed"),
            "reason": reason,
            "next": nxt,
            "attempt": next_attempt,
        }


def write_outputs(values: dict) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.writelines(
                f"{k}={str(v).lower() if isinstance(v, bool) else v}\n"
                for k, v in values.items()
            )


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("pick", "finish"):
        p = sub.add_parser(name)
        p.add_argument("--repo", required=True)
        p.add_argument("--label", default="automerge")
        p.add_argument("--attempt", type=int, default=0)
        p.add_argument("--max-attempts", type=int, default=3)
    f = sub.choices["finish"]
    f.add_argument("--number", type=int, required=True)
    f.add_argument("--head", required=True)
    f.add_argument("--base", required=True)
    f.add_argument("--action", choices=["check", "merge"], required=True)
    f.add_argument("--ci-result", default="skipped")
    f.add_argument("--ci-head", default="")
    f.add_argument("--ci-base", default="")
    f.add_argument("--run-url", default="")
    f.add_argument(
        "--require-merge-token",
        action="store_true",
        help="MERGE_GH_TOKEN 이 없으면 GH_TOKEN 으로 병합하지 않고 실패",
    )
    a = ap.parse_args(argv)
    if a.cmd == "finish" and not (SHA_RE.match(a.head) and SHA_RE.match(a.base)):
        print("head·base 는 40자 SHA 여야 한다", file=sys.stderr)
        return 1
    merge_token = os.environ.get("MERGE_GH_TOKEN", "")
    q = Queue(
        Api(a.repo, os.environ.get("GH_TOKEN", "")),
        a.repo,
        a.label,
        merge_gh=Api(a.repo, merge_token) if merge_token else None,
        require_merge_token=getattr(a, "require_merge_token", False),
    )
    try:
        if a.cmd == "pick":
            sel = q.pick()
            out = dict(
                sel or {"number": "", "head_sha": "", "base_sha": "", "action": "none"}
            )
            out["next"], out["attempt"] = (
                (False, 0) if sel else q.follow_up(None, a.attempt, a.max_attempts)
            )
            write_outputs(out)
        else:
            out = q.finish(
                a.number,
                a.head,
                a.base,
                a.action,
                a.ci_result,
                a.ci_head,
                a.ci_base,
                a.run_url,
                a.attempt,
                a.max_attempts,
            )
            write_outputs({"next": out["next"], "attempt": out["attempt"]})
    except NETWORK_ERRORS + (ApiError,) as err:
        print(f"GitHub API 오류: {err}", file=sys.stderr)
        return 1
    print(json.dumps(out, ensure_ascii=False))
    if out.get("reason") == "merge-token-missing":
        print(
            "::error title=merge-queue::검사는 통과했지만 병합용 App 토큰(MERGE_GH_TOKEN)이 없어 병합하지 않음",
            file=sys.stderr,
        )
        return 1
    return 0


def _utf8_streams() -> None:
    """stdin·stdout·stderr UTF-8 고정, 자식 파이썬 출력도 UTF-8. 한글 Windows(cp949)의 인코딩 오류·글자 깨짐 방지."""
    os.environ["PYTHONIOENCODING"] = "utf-8"
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


if __name__ == "__main__":
    _utf8_streams()
    sys.exit(main())
