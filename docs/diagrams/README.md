# 구조도

## 목적

프로그램 저장소가 함께 쓰는 CI/CD 흐름(PR 검사·자동 병합, 개발판 빌드, 정식판 릴리스)의 구성과 순서를 Mermaid 로 그린 원본과 그림을 모은다.
흐름이 바뀌는 변경은 같은 PR 에서 갱신한다. 입력·설정 항목의 정본은 저장소 [README](../../README.md) 다.

## 구조도

### c4/

- [c4/overview.md](c4/overview.md): 공용 워크플로 구성 (C4)

### sequence/

- [sequence/ci.md](sequence/ci.md): CI - PR 검사와 병합
- [sequence/dev-build.md](sequence/dev-build.md): CD - main 개발판 빌드
- [sequence/release.md](sequence/release.md): CD - 정식판 릴리스
- [sequence/ship-v1.md](sequence/ship-v1.md): 공용 저장소 v1 자동 이동
