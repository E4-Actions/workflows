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
  D->>R: 릴리스 실행
  R->>S: 이 커밋의 개발판 조회
  alt 개발판 있음
    R->>P: 개발판 전달
    P->>P: 판 번호 교체·확인
    P->>S: 정식판 올리기
  else 없음·릴리스 브랜치
    R->>R: 빌드·전체 시험
    R->>S: 정식판 올리기
  end
```
