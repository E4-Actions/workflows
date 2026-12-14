# 공용 워크플로 구성 (C4)

```mermaid
---
title: 공용 워크플로 구성 (C4)
---
flowchart TB
  dev["<b>개발자</b><br/>[Person]"]
  subgraph app["프로그램 저장소 [Software System]"]
    caller["<b>호출 파일</b><br/>[Container: YAML]<br/>시작 조건만"]
    conf["<b>설정 파일 3개</b><br/>[Container: TOML]<br/>build·test·release"]
  end
  subgraph shared["공용 저장소 v1 [Software System]"]
    ci["<b>python-ci</b><br/>[Container: Workflow]<br/>검사·자동 병합"]
    flow["<b>python-release</b><br/>[Container: Workflow]<br/>개발판·정식판 순서"]
    promote["<b>promote</b><br/>[Container: Workflow]<br/>판 번호 교체"]
    parts["<b>기존 부품</b><br/>[Container: Workflow]<br/>wheel·이미지"]
  end
  subgraph sandbox["시험 저장소 [Software System]"]
    ship["<b>ship-v1</b><br/>[Container: Workflow]<br/>시험 뒤 v1 이동"]
    trial["<b>시험 프로그램</b><br/>[Container: YAML]<br/>후보 next 호출"]
  end
  store[("<b>Release·GHCR</b><br/>[External System]")]
  dev -->|PR·릴리스| caller
  caller -->|PR| ci
  caller -->|main push·릴리스| flow
  flow -->|값 읽기| conf
  ci -->|값 읽기| conf
  flow -->|main 빌드| parts
  flow -->|정식판| promote
  parts -->|올리기| store
  promote -->|개발판 받기| store
  ship -->|시험 시작| trial
  trial -->|후보 실행| flow
  ship -->|v1 이동| shared
```
