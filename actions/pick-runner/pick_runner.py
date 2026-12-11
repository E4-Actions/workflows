#!/usr/bin/env python3
"""러너 상태 응답을 검사해 역할 → 러너 라벨 map 을 정하는 도구(표준 라이브러리만 사용).

응답 본문(curl 이 받은 파일)을 내장 기본 map 과 합친다.
- 본문이 없거나(받기 실패·주소 없음) 4096 바이트를 넘거나 JSON 객체가 아니면 기본 map, `source=fallback`.
- 기본 map 에 있는 역할만 쓴다. 값이 라벨 패턴에 맞는 문자열이면 그 값, 아니면 기본값.
  응답에만 있는 역할은 버린다(대체 경로에서 없는 역할이 되지 않게, 새 역할은 기본 map 에 먼저 더한다).
- 응답 값을 하나라도 쓰면 `source=cluster`, 하나도 못 쓰면 `fallback`.

출력: stdout 한 줄 JSON(`map`·`source`·`reason`·`roles`), `--github-output` 이면 `map=`·`source=` 줄,
`--summary` 이면 역할 → 라벨 표. 주소가 있었는데(`--url-set`) fallback 이면 stdout 에 `::warning::` 줄.

예: python3 pick_runner.py --body body.json --curl-exit 0 --url-set
종료 코드: 0 성공(대체 경로 포함), 2 사용법 오류.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

DEFAULT_MAP: dict[str, str] = {
    "linux": "ubuntu-latest",
    "linux-large": "ubuntu-latest",
    "windows": "windows-latest",
    "windows-large": "windows-latest",
}
LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
MAX_BODY_BYTES = 4096


def resolve(body: bytes | None) -> dict:
    """응답 본문 → `{"map", "source", "reason", "roles"}`. `roles` 는 역할마다 `cluster`|`default`."""
    result = dict(DEFAULT_MAP)
    roles = dict.fromkeys(DEFAULT_MAP, "default")

    def fallback(reason: str) -> dict:
        return {"map": result, "source": "fallback", "reason": reason, "roles": roles}

    if body is None:
        return fallback("응답 없음")
    if len(body) > MAX_BODY_BYTES:
        return fallback(f"응답이 {MAX_BODY_BYTES} 바이트 초과")
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return fallback("JSON 이 아님")
    if not isinstance(data, dict):
        return fallback("JSON 객체가 아님")

    for role in DEFAULT_MAP:
        value = data.get(role)
        if isinstance(value, str) and LABEL_RE.fullmatch(value):
            result[role] = value
            roles[role] = "cluster"
    used = sum(1 for origin in roles.values() if origin == "cluster")
    if used == 0:
        return fallback("쓸 수 있는 역할 값 없음")
    reason = "" if used == len(DEFAULT_MAP) else "일부 역할은 기본값"
    return {"map": result, "source": "cluster", "reason": reason, "roles": roles}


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
    """역할 → 라벨 표(라벨은 패턴 검사를 거친 값이라 표에 그대로 넣는다)."""
    origin_text = {"cluster": "클러스터", "default": "기본값"}
    lines = ["### pick-runner", ""]
    head = f"source: `{outcome['source']}`"
    if outcome["reason"]:
        head += f" ({outcome['reason']})"
    lines += [head, "", "| 역할 | 라벨 | 출처 |", "|---|---|---|"]
    for role, label in outcome["map"].items():
        lines.append(f"| {role} | `{label}` | {origin_text[outcome['roles'][role]]} |")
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
    parser.add_argument(
        "--url-set",
        dest="url_set",
        action="store_true",
        help="상태 주소가 주어졌음(이때 fallback 이면 경고)",
    )
    parser.add_argument(
        "--no-url",
        dest="url_set",
        action="store_false",
        help="상태 주소 없음(기본)",
    )
    parser.add_argument("--github-output", type=Path, help="GITHUB_OUTPUT 파일")
    parser.add_argument("--summary", type=Path, help="GITHUB_STEP_SUMMARY 파일")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    outcome = resolve(read_body(args.body, args.curl_exit))
    if args.curl_exit == "skip":
        outcome["reason"] = "status_url 없음"
    elif args.curl_exit != "0":
        outcome["reason"] = f"curl 종료 코드 {args.curl_exit}"
    map_json = json.dumps(outcome["map"], separators=(",", ":"))

    if args.github_output:
        append(args.github_output, f"map={map_json}\nsource={outcome['source']}\n")
    if args.summary:
        append(args.summary, summary_markdown(outcome))
    if args.url_set and outcome["source"] == "fallback":
        print(
            f"::warning title=pick-runner::러너 상태를 못 받아 GitHub 러너로 대체한다: {outcome['reason']}"
        )
    print(json.dumps(outcome, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    # Windows 러너의 기본 stdout 인코딩(cp1252 등)으로는 한국어 경고가 깨지거나 실패한다.
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
