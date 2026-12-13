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
- 호출 쪽이 쓰는 `@v1` 은 이동 태그다. 판을 낼 때 `vX.Y.Z` 주석 태그를 달고 `v1` 을 옮긴다.
- 특정 에이전트 도구 전용 파일·폴더(CLAUDE.md 등)를 만들지 않는다.
