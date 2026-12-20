#!/usr/bin/env python3
"""이번 실행이 할 일 결정: 개발판·정식판·판 확인(dry run)·아무것도 안 함.

판·커밋은 실행을 시작할 때 한 번만 정하고 태그는 달지 않는다(태그는 확인이 끝난 뒤 Release 직전에 닮).

| 시작 조건 | 할 일(mode) |
|---|---|
| 기본 브랜치 push | dev |
| `vX.Y.Z` 태그 push | release(태그가 이미 있음, 전체 빌드) |
| 수동 실행, dry_run=true | dry |
| 수동 실행, dry_run=false, 기본 브랜치 | release(main 빌드 재사용 시도) |
| 수동 실행, dry_run=false, `release/*` 브랜치 | release(전체 빌드) |

수동 실행은 대상 커밋의 워크플로 파일이 기본 브랜치와 다르면 태그를 달 수 없으므로(workflows_guard.py 참고) 빌드 전에
손 태그 명령을 안내하고 실패. dry run 은 같은 안내를 요약에만 남김. 태그 push 는 태그가 이미 있어 비교하지 않음.

입력(환경 변수): EVENT REF DEFAULT_BRANCH DRY_RUN SHA NEXT PYTHON LABEL IS_RELEASE. 태그 목록은 `--repo` 의 git 에서 읽음.
예: EVENT=push REF=refs/heads/main ... python3 release_plan.py --repo . --github-output "$GITHUB_OUTPUT"
종료 코드: 0 성공, 1 진행할 수 없는 상태, 2 사용법·입력 오류.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

import workflows_guard

RELEASE_RE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
LABEL_RE = re.compile(r"([0-9]+\.[0-9]+\.[0-9]+\.dev[0-9]+)-g[0-9a-f]+")
ENV_KEYS = ("EVENT", "REF", "DEFAULT_BRANCH", "DRY_RUN", "SHA", "NEXT", "PYTHON", "LABEL", "IS_RELEASE")


class PlanError(Exception):
    """진행할 수 없는 상태."""


class NeedsHandTag(PlanError):
    """워크플로 파일이 기본 브랜치와 달라 이 실행이 태그를 달 수 없음. 메시지는 할 일 안내."""


def result(mode: str, why: str, **values: str) -> dict[str, str]:
    base = {
        "mode": mode, "channel": "", "version": "", "tag": "", "dev_label": "", "dev_version": "",
        "reuse": "false", "create_tag": "false", "why": why,
    }
    return base | values


def release_branch(env: Mapping[str, str]) -> str:
    """정식판을 낼 수 있는 브랜치 이름. 아니면 빈 값."""
    branch = env["REF"].removeprefix("refs/heads/")
    allowed = branch != env["REF"] and (branch == env["DEFAULT_BRANCH"] or branch.startswith("release/"))
    return branch if allowed else ""


def decide(env: Mapping[str, str], tags: set[str], workflows_differ: bool = False) -> dict[str, str]:
    """시작 조건과 계산된 판으로 할 일 결정(부작용 없음)."""
    ref, default = env["REF"], env["DEFAULT_BRANCH"]
    tagged = env["IS_RELEASE"] == "true"
    dev = LABEL_RE.fullmatch(env["LABEL"])
    if env["EVENT"] == "push":
        if ref.startswith("refs/tags/"):
            name = ref.removeprefix("refs/tags/")
            if not tagged or name != f"v{env['PYTHON']}":
                return result("none", f"정식 태그(vX.Y.Z)가 아님: {name}")
            return result("release", "손으로 단 태그라 전체 빌드", channel="release", version=env["PYTHON"], tag=name)
        if ref != f"refs/heads/{default}":
            return result("none", f"기본 브랜치({default})가 아님: {ref}")
        if tagged:
            return result("none", "이미 정식 태그가 있는 커밋이라 개발판 없음")
        if not dev:
            raise PlanError(f"개발판 표기 형식 오류: {env['LABEL']}")
        return result("dev", "기본 브랜치 push", channel="dev", version=env["PYTHON"], tag=f"v{env['LABEL']}")
    if env["EVENT"] != "workflow_dispatch":
        return result("none", f"지원하지 않는 시작 조건: {env['EVENT']}")

    tag = f"v{env['NEXT']}"
    if env["DRY_RUN"] == "true":
        why = "이미 정식 태그가 있는 커밋" if tagged else "판만 확인(dry run)"
        return result("dry", why, version=env["NEXT"], tag=tag)
    branch = release_branch(env)
    if not branch:
        raise PlanError(f"정식판은 {default} 또는 release/* 브랜치에서만 냄: {ref}")
    if tagged:
        raise PlanError(f"이미 정식판이 있는 커밋({env['LABEL']}). 실패한 실행을 잇는 것이면 그 실행에서 실패한 job 만 다시 실행")
    if not RELEASE_RE.fullmatch(env["NEXT"]):
        raise PlanError(f"다음 판 형식 오류: {env['NEXT']}")
    if tag in tags:
        raise PlanError(f"태그 {tag} 가 다른 커밋에 이미 있음. 판을 확인할 것")
    if workflows_differ:
        raise NeedsHandTag(workflows_guard.guide("release", tag, env["SHA"]))
    release = {"channel": "release", "version": env["NEXT"], "tag": tag, "create_tag": "true"}
    if branch != default:
        return result("release", f"{branch} 브랜치라 전체 빌드", **release)
    if env.get("FORCE_FULL_BUILD") == "true":
        return result("release", "수동 전체 빌드 요청(force_full_build)", **release)
    if not dev:
        return result("release", f"개발판 표기가 없어 전체 빌드: {env['LABEL']}", **release)
    return result(
        "release", "main 개발판 승격(미존재 시 중단)", reuse="true", dev_label=f"v{env['LABEL']}", dev_version=dev.group(1), **release
    )


def summary(plan: Mapping[str, str], env: Mapping[str, str], workflows_differ: bool = False) -> str:
    names = {"dev": "개발판", "release": "정식판", "dry": "다음 판 확인(아무것도 올리지 않음)", "none": "할 일 없음"}
    lines = [f"## {names[plan['mode']]}", "", f"- 커밋: `{env['SHA']}`"]
    if plan["tag"]:
        lines.append(f"- 판: `{plan['tag']}`")
    lines.append(f"- 방식: {plan['why']}")
    if plan["mode"] == "dry" and workflows_differ and env["IS_RELEASE"] != "true":
        lines += ["", "이 커밋에서는 수동 실행으로 정식판을 낼 수 없음", ""]
        # 정식판을 내지 않는 브랜치의 커밋에는 태그 명령을 권하지 않음
        lines.append(workflows_guard.guide("release", plan["tag"], env["SHA"]) if release_branch(env) else workflows_guard.REASON)
    return "\n".join(lines) + "\n"


def git_tags(repo: Path) -> set[str]:
    done = subprocess.run(
        ["git", "-C", str(repo), "tag", "--list"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=True,
    )
    return set(done.stdout.split())


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", type=Path, default=Path("."), help="태그까지 받은 프로그램 저장소(기본 현재 폴더)")
    parser.add_argument("--github-output", type=Path, help="`<이름>=<값>` 을 덧붙일 파일")
    parser.add_argument("--summary", type=Path, help="실행 요약을 덧붙일 파일")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    missing = [k for k in ENV_KEYS if k not in os.environ]
    if missing:
        print(f"환경 변수 없음: {', '.join(missing)}", file=sys.stderr)
        return 2
    env = {k: os.environ[k] for k in ENV_KEYS} | {"FORCE_FULL_BUILD": os.environ.get("FORCE_FULL_BUILD", "false")}
    if not re.fullmatch(r"[0-9a-f]{40}", env["SHA"]):
        print(f"SHA 는 40자 커밋 sha: {env['SHA']}", file=sys.stderr)
        return 2
    try:
        differ = env["EVENT"] == "workflow_dispatch" and workflows_guard.differs_in_git(
            args.repo, env["SHA"], env["DEFAULT_BRANCH"]
        )
        plan = decide(env, git_tags(args.repo), differ)
    except NeedsHandTag as exc:
        print(workflows_guard.annotation("release-plan", str(exc)), file=sys.stderr)
        if args.summary:
            with args.summary.open("a", encoding="utf-8") as out:
                out.write(f"## 정식판을 낼 수 없음\n\n{exc}")
        return 1
    except (PlanError, subprocess.SubprocessError, OSError) as exc:
        print(f"::error title=release-plan::{exc}", file=sys.stderr)
        return 1
    if args.github_output:
        with args.github_output.open("a", encoding="utf-8") as out:
            out.writelines(f"{key}={value}\n" for key, value in plan.items())
    if args.summary:
        with args.summary.open("a", encoding="utf-8") as out:
            out.write(summary(plan, env, differ))
    print(json.dumps(plan, ensure_ascii=False))
    return 0


def _utf8_streams() -> None:
    """표준 스트림 UTF-8 고정(한글 Windows cp949 의 글자 깨짐 방지)."""
    os.environ["PYTHONIOENCODING"] = "utf-8"
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


if __name__ == "__main__":
    _utf8_streams()
    sys.exit(main())
