# CI - PR 검사와 병합

```mermaid
---
title: CI - PR 검사와 병합
---
sequenceDiagram
  participant D as 개발자
  participant C as python-ci
  participant M as main
  D->>C: PR + automerge 라벨
  C->>C: 최신 main 과 합쳐 pytest
  alt 통과
    C->>M: 스쿼시 병합
  else 실패
    C-->>D: 실패 댓글
  end
```
