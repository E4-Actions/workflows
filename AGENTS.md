# AGENTS.md

공개 재사용 워크플로 저장소. 개인 인프라 값(러너 라벨, 레지스트리 주소, 토큰 이름)은 코드에 넣지 않고 입력·secret 으로 받는다.

## 검사 명령

```bash
uv run --with pytest pytest tests -q
uv run --no-project --with actionlint-py --with shellcheck-py actionlint
```

## 작업·반영

- 파일을 고치는 일은 `.agents/worktrees/<주제>` worktree 의 작업 브랜치에서 한다. 본 폴더 main 에는 직접 커밋하지 않는다.
- 검사 두 개가 통과하면 커밋하고 push 한 뒤 PR 을 열어, 비공개 시험 저장소의 수동 CI(`public-ci`, 커밋 sha 지정) 통과 후 squash 병합한다. 병합 뒤 worktree 를 지운다.
- 커밋·PR 제목은 Conventional Commits, 한국어 명사형. AI 서명(Co-authored-by 등)을 넣지 않는다.
- 호출 쪽이 쓰는 `@v1` 은 이동 태그다. 병합하면 시험 저장소의 `ship-v1` 이 개발판·정식판까지 시험하고, 통과하면 확인 없이 `vX.Y.Z` 주석 태그를 달고 `v1` 을 옮긴다. 손으로 태그를 달거나 옮기지 않는다.
  - 15분마다 확인한다. 바로 시작하려면 병합 직후 시험 저장소에서 `gh workflow run ship-v1.yml` 을 부르고 끝까지 지켜본다.
  - 시험이 실패하거나 주 판이 오르는 변경(`!`·`BREAKING CHANGE`)이면 `v1` 은 그대로 두고 시험 저장소에 이슈가 열린다. 고친 커밋을 새로 병합하면 다시 시험한다.
  - 문서·시험만 바뀐 병합은 판을 올리지 않는다(`.github/workflows/`·`actions/`·`scripts/` 가 바뀔 때만).
  - `next` 는 시험 저장소만 쓰는 후보 태그다. 프로그램 저장소는 쓰지 않는다.
  - 옮긴 뒤 문제가 드러나면 `v1` 을 바로 앞 `vX.Y.Z` 커밋으로 되돌리고 알린다.
- 특정 에이전트 도구 전용 파일·폴더(CLAUDE.md 등)를 만들지 않는다.
