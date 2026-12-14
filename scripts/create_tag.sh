#!/usr/bin/env bash
# 정식 태그(주석 태그) 생성: create_tag.sh <태그> <40자 커밋>. 저장소는 GITHUB_REPOSITORY, 인증은 GH_TOKEN.
# Release 를 만들기 직전에 부른다. 같은 커밋의 태그가 이미 있으면 통과(재실행), 다른 커밋이면 실패.
# GH_TOKEN 은 워크플로 기본 토큰이어야 한다: 다른 토큰으로 만든 태그는 push 이벤트로 릴리스를 한 번 더 시작한다.
set -euo pipefail

tag=${1:?태그}
sha=${2:?커밋}
repo=${GITHUB_REPOSITORY:?}
printf '%s' "$tag" | grep -Eq '^v[0-9]+\.[0-9]+\.[0-9]+$' || { echo "태그 형식 오류(vX.Y.Z): $tag" >&2; exit 2; }
printf '%s' "$sha" | grep -Eq '^[0-9a-f]{40}$' || { echo "커밋 형식 오류(40자): $sha" >&2; exit 2; }

# 태그가 가리키는 커밋(없으면 빈 값). 조회 실패는 "없음"으로 보지 않고 그대로 실패
tag_commit() {
  local found
  found=$(gh api "repos/$repo/git/matching-refs/tags/$tag" --jq '.[].ref') || return 1
  if printf '%s\n' "$found" | grep -Fxq "refs/tags/$tag"; then
    gh api "repos/$repo/commits/refs/tags/$tag" --jq .sha
  fi
}

current=$(tag_commit)
if [ -z "$current" ]; then
  object=$(gh api "repos/$repo/git/tags" -f tag="$tag" -f message="$tag" -f object="$sha" -f type=commit --jq .sha)
  gh api "repos/$repo/git/refs" -f ref="refs/tags/$tag" -f sha="$object" --jq .ref
  current=$(tag_commit)
else
  echo "태그 있음: $tag"
fi
[ "$current" = "$sha" ] || { echo "태그 $tag 의 커밋이 다름: ${current:-없음}(기대 $sha)" >&2; exit 1; }
echo "태그 확인: $tag → $sha"
