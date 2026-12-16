#!/usr/bin/env python3
"""러너 상태 응답을 검사해 역할 → 러너 라벨 map 을 정하는 도구(표준 라이브러리만 사용).

GitHub 러너 기본 map 으로 대체하지 않는다. 아래면 이유를 `::error::` 로 알리고 종료 코드 1 로 실패한다.
- 본문이 없거나(받기 실패·주소 없음) 4096 바이트를 넘거나 JSON 객체가 아님
- 네 역할(linux·linux-large·windows·windows-large) 중 하나라도 없거나 라벨 패턴에 안 맞음
응답에만 있는 그 밖의 역할은 버린다.

출력: stdout 한 줄 JSON(`ok`·`map`·`reason`), 성공이면 `--github-output` 에 `map=`·`source=cluster` 줄,
`--summary` 에 역할 → 라벨 표(실패면 이유).

예: python3 pick_runner.py --body body.json --curl-exit 0
종료 코드: 0 성공, 1 상태를 쓸 수 없음, 2 사용법 오류.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROLES: tuple[str, ...] = ("linux", "linux-large", "windows", "windows-large")
OPTIONAL_ROLES: tuple[str, ...] = (
    "linux-low",
    "linux-medium",
    "linux-xlarge",
    "windows-low",
    "windows-medium",
    "windows-xlarge",
)
LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
MAX_BODY_BYTES = 4096


def resolve(body: bytes | None) -> dict:
    """응답 본문 → `{"ok", "map", "reason"}`. 기본값으로 채우지 않는다.

    `ok` 는 네 역할이 모두 라벨 패턴에 맞는 문자열일 때만 참이다. 아니면 `map` 은 비고 `reason` 에 이유가 담긴다.
    """

    def fail(reason: str) -> dict:
        return {"ok": False, "map": {}, "reason": reason}

    if body is None:
        return fail("응답 없음")
    if len(body) > MAX_BODY_BYTES:
        return fail(f"응답이 {MAX_BODY_BYTES} 바이트 초과")
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return fail("JSON 이 아님")
    if not isinstance(data, dict):
        return fail("JSON 객체가 아님")

    result: dict[str, str] = {}
    bad: list[str] = []
    for role in ROLES:
        value = data.get(role)
        if isinstance(value, str) and LABEL_RE.fullmatch(value):
            result[role] = value
        else:
            bad.append(role)
    for role in OPTIONAL_ROLES:
        if role not in data:
            continue
        value = data[role]
        if isinstance(value, str) and LABEL_RE.fullmatch(value):
            result[role] = value
        else:
            bad.append(role)
    if bad:
        return fail("역할 누락 또는 값 오류: " + ", ".join(bad))
    return {"ok": True, "map": result, "reason": ""}


def read_body(path: Path | None, curl_exit: str) -> bytes | None:
    """curl 이 성공(종료 코드 0)했을 때만 본문을 상한 + 1 바이트까지 읽는다."""
    if path is None or curl_exit != "0":
        return None
    try:
        with path.open("rb") as handle:
            return handle.read(MAX_BODY_BYTES + 1)
    except OSError:
        return None


def summary_markdown(outcome: dict) -> str:
    """역할 → 라벨 표(라벨은 패턴 검사를 거친 값이라 표에 그대로 넣는다). 실패면 이유만."""
    lines = ["### pick-runner", ""]
    if not outcome["ok"]:
        return "\n".join(lines + [f"실패: {outcome['reason']}"]) + "\n\n"
    lines += ["| 역할 | 라벨 |", "|---|---|"]
    for role, label in outcome["map"].items():
        lines.append(f"| {role} | `{label}` |")
    return "\n".join(lines) + "\n\n"


def append(path: Path, text: str) -> None:
    """GitHub 파일 명령(출력·요약)에 UTF-8·LF 로 덧붙인다."""
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="러너 상태 응답을 검사해 역할 → 러너 라벨 map 을 정한다.",
        epilog="종료 코드: 0 성공(대체 경로 포함), 2 사용법 오류",
    )
    parser.add_argument("--body", type=Path, help="curl 이 받은 응답 본문 파일")
    parser.add_argument(
        "--curl-exit",
        default="skip",
        help="curl 종료 코드(0 일 때만 본문을 읽음, 주소가 없으면 skip)",
    )
    parser.add_argument("--github-output", type=Path, help="GITHUB_OUTPUT 파일")
    parser.add_argument("--summary", type=Path, help="GITHUB_STEP_SUMMARY 파일")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    outcome = resolve(read_body(args.body, args.curl_exit))
    if args.curl_exit == "skip":
        outcome = {"ok": False, "map": {}, "reason": "status_url 없음"}
    elif args.curl_exit != "0":
        outcome = {"ok": False, "map": {}, "reason": f"curl 종료 코드 {args.curl_exit}"}

    if args.summary:
        append(args.summary, summary_markdown(outcome))
    if not outcome["ok"]:
        print(f"::error title=pick-runner::러너 상태를 쓸 수 없어 실패한다(GitHub 러너로 대체하지 않음): {outcome['reason']}")
        print(json.dumps(outcome, ensure_ascii=False))
        return 1
    map_json = json.dumps(outcome["map"], separators=(",", ":"))
    if args.github_output:
        append(args.github_output, f"map={map_json}\nsource=cluster\n")
    print(json.dumps(outcome, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    # Windows 러너의 기본 stdout 인코딩(cp1252 등)으로는 한국어 경고가 깨지거나 실패한다.
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
