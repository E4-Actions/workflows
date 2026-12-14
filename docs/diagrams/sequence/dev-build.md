# CD - main 개발판 빌드

```mermaid
---
title: CD - main 개발판 빌드
---
sequenceDiagram
  participant M as main
  participant R as python-release
  participant S as Release·GHCR
  M->>R: push 이벤트
  R->>R: 빌드·전체 시험
  R->>S: 개발판 올리기
```
