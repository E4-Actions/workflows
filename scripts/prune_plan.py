#!/usr/bin/env python3
"""개발판 보관 정리 계획: 지울 Release·git 태그·이미지 판 목록을 계산한다(삭제는 하지 않음).

입력(stdin JSON): `{"tags": [git 태그 이름], "releases": [{"tag_name", "prerelease"}],
"versions": [{"id", "tags": [이미지 태그]}]}`. 출력(stdout JSON): `delete_releases`·`delete_tags`·`delete_versions`.
가드(어기면 계획에 넣지 않음):
- 개발판 이름(`vX.Y.Z.devN-g<sha>`, 구 `X.Y.Z.devN-g<sha>` 포함)만 후보. `vX.Y.Z` 정식 태그는 절대 후보가 아님.
- Release 는 `prerelease == true` 인 것만. 정식으로 승격된 개발판은 Release·태그 모두 유지.
- 이미지는 판(manifest digest) 단위로 지워지므로 태그 중 하나라도 `vX.Y.Z`·`sha-*`·`edge` 면 유지. 태그 없는 판도 유지.
- 종류별로 판 번호(X.Y.Z.devN) 상위 `keep` 개를 유지.

예: echo '{"tags":[],"releases":[],"versions":[]}' | python3 prune_plan.py --keep 5
종료 코드: 0 성공, 2 입력 오류.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from typing import TextIO

DEV_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)\.dev(\d+)-g[0-9a-f]+$")
PROTECTED_IMAGE_TAG_RE = re.compile(r"^(v\d+\.\d+\.\d+|sha-.*|edge)$")


def dev_key(name: str) -> tuple[int, int, int, int] | None:
    """개발판 이름의 정렬 키(X, Y, Z, N). 개발판이 아니면 None."""
    match = DEV_RE.match(name)
    if not match:
        return None
    return tuple(int(part) for part in match.groups())  # type: ignore[return-value]


def stale(names: list[str], keep: int) -> set[str]:
    """개발판 이름 중 번호 상위 keep 개를 뺀 나머지."""
    ordered = sorted({n for n in names if dev_key(n)}, key=dev_key, reverse=True)
    return set(ordered[keep:])


def plan(data: dict[str, object], keep: int) -> dict[str, list]:
    releases = data.get("releases", [])
    promoted = {r["tag_name"] for r in releases if not r.get("prerelease")}
    pre_tags = [r["tag_name"] for r in releases if r.get("prerelease")]
    delete_releases = sorted(stale(pre_tags, keep))

    delete_tags = sorted(stale(list(data.get("tags", [])), keep) - promoted)

    versions = data.get("versions", [])
    label_of: dict[int, str] = {}
    for index, version in enumerate(versions):
        labels = [t for t in version.get("tags", []) if dev_key(t)]
        if labels:
            label_of[index] = max(labels, key=lambda t: dev_key(t))
    old_labels = stale(list(label_of.values()), keep)
    delete_versions = []
    for index, label in label_of.items():
        tags = versions[index].get("tags", [])
        if label in old_labels and not any(
            PROTECTED_IMAGE_TAG_RE.match(t) for t in tags
        ):
            delete_versions.append({"id": versions[index]["id"], "tags": sorted(tags)})
    delete_versions.sort(key=lambda v: str(v["id"]))
    return {
        "delete_releases": delete_releases,
        "delete_tags": delete_tags,
        "delete_versions": delete_versions,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--keep", type=int, default=5, help="종류별로 남길 최근 개발판 수(기본 5)"
    )
    return parser


def main(argv: list[str] | None = None, stdin: TextIO | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.keep < 1:
        print("--keep 은 1 이상이어야 함", file=sys.stderr)
        return 2
    try:
        data = json.load(stdin or sys.stdin)
        result = plan(data, args.keep)
    except (json.JSONDecodeError, KeyError, TypeError, AttributeError) as exc:
        print(f"입력 읽기 실패: {exc!r}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False))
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
