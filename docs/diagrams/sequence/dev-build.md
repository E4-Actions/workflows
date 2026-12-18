# CD - main 개발판 빌드

```mermaid
---
title: CD - main 개발판 빌드
---
sequenceDiagram
  participant M as main
  participant R as python-release
  participant W as python-wheels
  participant I as docker-image
  participant S as Release·GHCR
  M->>R: push 이벤트
  R->>W: verify (build → test)
  alt verify 통과
    R->>I: image-check (push=false)
    R->>W: publish (dev Release)
    R->>I: image (push=true)
    R->>S: 개발판 올리기·정리
  else verify 실패
    R-->>M: 즉시 중단 (이미지 생략)
  end
```
