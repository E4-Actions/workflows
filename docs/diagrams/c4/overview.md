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
    flow["<b>python-release</b><br/>[Container: Workflow]<br/>평탄화 릴리스"]
    prune["<b>prune-dev</b><br/>[Container: Workflow]<br/>수동·주기 정리"]
  end
  subgraph sandbox["시험 저장소 [Software System]"]
    ship["<b>ship-v1</b><br/>[Container: Workflow]<br/>후보 검증·시작"]
    chain["<b>ship-v1-chain</b><br/>[Container: Workflow]<br/>완료 체이닝"]
    trial["<b>시험 프로그램</b><br/>[Container: YAML]<br/>후보 next 호출"]
  end
  store[("<b>Release·GHCR</b><br/>[External System]")]
  dev -->|PR·릴리스| caller
  caller -->|PR| ci
  caller -->|main·릴리스| flow
  caller -->|주기 정리| prune
  flow -->|값 읽기| conf
  ci -->|값 읽기| conf
  flow -->|게시·승격| store
  prune -->|정리| store
  ship -->|시험 push| trial
  trial -->|후보 실행| flow
  trial -->|workflow_run| chain
  chain -->|정식판 호출| trial
  chain -->|v1 이동| shared
```
