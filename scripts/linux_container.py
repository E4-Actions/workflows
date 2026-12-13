#!/usr/bin/env python3
"""Linux 빌드 컨테이너 이미지 이름을 정하는 도구(표준 라이브러리만 사용).

quay.io 이미지를 클러스터 안 캐시 레지스트리(pull-through)로 받게 이름을 바꾼다.
Docker 의 --registry-mirror 는 Docker Hub 에만 적용돼, 다른 레지스트리는 이름을 바꿔야 캐시를 거친다.
아래를 모두 만족할 때만 `<미러>/<quay.io 뒤 경로>` 로 바꾸고, 아니면 원래 이름을 그대로 쓴다.
- 미러 주소가 주어짐(빈 값이면 끔).
- 이미지가 `quay.io/` 로 시작함.
- 이 잡의 러너와 빌드 잡의 러너가 같은 라벨(`--same-runner`): 접속 확인이 빌드 러너 기준이 되게.
- 이 러너에서 `http://<미러>/v2/` 가 제한 시간 안에 답함(GitHub 호스팅 러너로 넘어간 경우 클러스터 주소가 안 보여 원래 이름).

출력: stdout 한 줄 JSON(`image`·`mirrored`·`reason`), `--github-output` 이면 `linux_container=`(`--output-name` 으로 바꿈) 줄,
`--summary` 이면 한 줄 설명.

예: python3 linux_container.py --image quay.io/pypa/manylinux_2_28_x86_64 --mirror cache.local:5000 --same-runner
종료 코드: 0 성공(원래 이름 포함), 2 사용법 오류.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

QUAY_PREFIX = "quay.io/"
# host[:port], 경로·스킴 없음
MIRROR_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?(:[0-9]{1,5})?$")


def probe(mirror: str, timeout: float) -> str:
    """`http://<mirror>/v2/` 접속 확인. 답하면 빈 문자열, 아니면 이유."""
    try:
        with urllib.request.urlopen(f"http://{mirror}/v2/", timeout=timeout) as resp:
            resp.read(256)
        return ""
    except urllib.error.HTTPError as e:
        # 401 등도 레지스트리가 답한 것(인증 요구)으로 본다
        return "" if e.code < 500 else f"미러 응답 {e.code}"
    except (OSError, ValueError) as e:
        return f"미러 접속 실패: {e.__class__.__name__}"


def decide(
    image: str,
    mirror: str,
    same_runner: bool,
    prober: Callable[[str], str],
) -> dict:
    """쓸 이미지 이름과 이유를 정한다."""

    def keep(reason: str) -> dict:
        return {"image": image, "mirrored": False, "reason": reason}

    mirror = mirror.strip()
    if not mirror:
        return keep("미러 주소 없음")
    if not MIRROR_RE.match(mirror):
        return keep(f"미러 주소 형식 오류(host[:port]): {mirror}")
    if not image.startswith(QUAY_PREFIX):
        return keep("quay.io 이미지가 아님")
    if not same_runner:
        return keep("빌드 러너가 이 잡의 러너와 달라 접속 확인을 못 함")
    reason = prober(mirror)
    if reason:
        return keep(reason)
    return {
        "image": f"{mirror}/{image[len(QUAY_PREFIX) :]}",
        "mirrored": True,
        "reason": "클러스터 캐시로 받음",
    }


def append(path: Path, text: str) -> None:
    """GitHub 파일 명령(GITHUB_OUTPUT 등)에 덧붙인다."""
    with path.open("a", encoding="utf-8") as f:
        f.write(text)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Linux 빌드 컨테이너 이미지 이름을 정한다(quay.io → 클러스터 캐시).",
        epilog="종료 코드: 0 성공(원래 이름 포함), 2 사용법 오류",
    )
    parser.add_argument("--image", required=True, help="원래 이미지 이름")
    parser.add_argument(
        "--mirror", default="", help="캐시 레지스트리 host[:port](빈 값이면 끔)"
    )
    parser.add_argument(
        "--same-runner",
        action="store_true",
        help="이 잡과 빌드 잡의 러너 라벨이 같음",
    )
    parser.add_argument(
        "--output-name",
        default="linux_container",
        help="`--github-output` 에 쓸 키 이름(기본 linux_container)",
    )
    parser.add_argument("--timeout", type=float, default=3.0, help="접속 확인 제한(초)")
    parser.add_argument("--github-output", type=Path, help="GITHUB_OUTPUT 파일")
    parser.add_argument("--summary", type=Path, help="GITHUB_STEP_SUMMARY 파일")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.image.strip():
        print("--image 가 비어 있음", file=sys.stderr)
        return 2
    outcome = decide(
        args.image.strip(),
        args.mirror,
        args.same_runner,
        lambda m: probe(m, args.timeout),
    )
    if args.github_output:
        append(args.github_output, f"{args.output_name}={outcome['image']}\n")
    if args.summary:
        append(
            args.summary,
            f"Linux 빌드 컨테이너: `{outcome['image']}` ({outcome['reason']})\n",
        )
    print(json.dumps(outcome, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
