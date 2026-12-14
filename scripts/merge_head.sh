#!/usr/bin/env bash
# 체크아웃한 기준 커밋에 검사할 커밋을 합친다(작업 폴더에서만, push 하지 않음).
# 사용법: merge_head.sh <저장소 폴더> <검사할 커밋 SHA>
# 출력: GITHUB_OUTPUT 이 있으면 base_sha·head_sha. 종료 코드: 0 성공, 1 커밋 없음·충돌, 2 사용법 오류
set -euo pipefail

if [ "$#" -ne 2 ] || ! printf '%s' "$2" | grep -Eq '^[0-9a-f]{40}$'; then
  echo "사용법: merge_head.sh <저장소 폴더> <40자 커밋 SHA>" >&2
  exit 2
fi
repo="$1"
base_sha=$(git -C "$repo" rev-parse HEAD)
if ! head_sha=$(git -C "$repo" rev-parse --verify --quiet "$2^{commit}"); then
  echo "::error title=merge-head::검사할 커밋을 가져오지 못함: $2 (같은 저장소의 브랜치에 있어야 함)" >&2
  exit 1
fi
if [ "$head_sha" != "$base_sha" ]; then
  if ! git -C "$repo" -c user.name=ci -c user.email=ci@invalid merge --no-edit --no-ff "$head_sha"; then
    echo "::error title=merge-head::기준 $base_sha 와 $head_sha 를 합칠 수 없음(충돌)" >&2
    exit 1
  fi
fi
if [ -n "${GITHUB_OUTPUT:-}" ]; then
  { echo "base_sha=$base_sha"; echo "head_sha=$head_sha"; } >> "$GITHUB_OUTPUT"
fi
