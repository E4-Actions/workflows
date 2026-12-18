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
  R->>R: plan (판·설정·미러·러너)
  par 플랫폼 빌드
    R->>R: build-linux
  and
    R->>R: build-windows
  end
  par 산출물 단위 병렬 검증
    R->>R: test-linux · test-arm64
  and
    R->>R: image-check (amd64·arm64)
  and
    R->>R: test-windows
  end
  alt 검증 전체 통과
    R->>S: publish (dev Release)
    R->>S: image-push + dev 정리
  else 검증 실패
    R-->>M: 즉시 중단 (게시 생략)
  end
```
