# CD - 정식판 릴리스

```mermaid
---
title: CD - 정식판 릴리스
---
sequenceDiagram
  participant D as 개발자
  participant R as python-release
  participant S as Release·GHCR
  participant P as promote
  D->>R: 정식판 실행 (개발판 완료 후)
  alt main 기본 (승격 전용)
    R->>P: promote (wait 없음)
    P->>S: 같은 커밋 개발판 조회
    alt 개발판 있음
      P->>P: 판 교체·스모크 확인
      R->>S: 정식판 Release·이미지 태그
    else 개발판 없음·실패
      P-->>D: 즉시 실패 (폴백 없음)
    end
  else force_full_build · release/* · 태그 push
    R->>R: verify → image-check → publish
    R->>S: 정식판 올리기
  end
```
