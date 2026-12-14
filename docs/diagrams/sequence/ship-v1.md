# 공용 저장소 v1 자동 이동

```mermaid
---
title: 공용 저장소 v1 자동 이동
---
sequenceDiagram
  participant S as ship-v1
  participant W as 공용 저장소
  participant T as 시험 프로그램
  S->>W: main 과 v1 비교
  alt 실행 파일 변경 없음
    S->>S: 종료
  else 변경 있음
    S->>S: 공용 CI 검사
    S->>W: next 이동
    S->>T: 시험 커밋 push
    T-->>S: 개발판 결과
    S->>T: 정식판 실행
    T-->>S: 정식판 결과
    alt 모두 통과
      S->>W: 판 태그·v1 이동
    else 실패·호환 깨짐
      S->>S: 이슈 등록
    end
  end
```
