# CD - 정식판 릴리스

```mermaid
---
title: CD - 정식판 릴리스
---
sequenceDiagram
  participant D as 개발자
  participant R as python-release
  participant S as Release·GHCR
  D->>R: 정식판 실행 (개발판 완료 후)
  alt main 기본 (승격 전용)
    R->>S: promote-check (개발판 조회)
    alt 개발판 있음
      par 병렬 스모크 확인
        R->>R: test (quick) · promote-image
      end
      R->>S: publish (태그·Release·공개배포)
      R->>S: image-push (매니페스트 태그)
    else 개발판 없음·실패
      R-->>D: 즉시 실패 (폴백 없음)
    end
  else force_full_build · release/* · 태그 push
    R->>R: build → 병렬 test·image-check
    R->>S: publish · image-push
  end
```
