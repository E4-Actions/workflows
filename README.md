# E4-Actions/workflows

판 계산·wheel 빌드·컨테이너 이미지 빌드·개발판 보관 정리를 하는 재사용 워크플로 모음(공개 저장소라 다른 조직에서도 부른다).
호출 쪽은 `@v1`(이동 태그)을 쓴다. 개인 인프라 값(러너 라벨, 레지스트리, 토큰 이름)은 코드에 없고 모두 입력·secret 이다.

## 판·브랜치 규칙

- 브랜치는 main 하나와 짧은 작업 브랜치(squash 병합, PR 제목은 Conventional Commits). 정식판은 main 커밋에 `vX.Y.Z` 주석 태그.
- 기준 태그는 정식 `vX.Y.Z` 만(이동 태그 `v1`·`-rc` 제외). 다음 판은 기준 태그 뒤 커밋으로 계산한다.
  - `!`·`BREAKING CHANGE` → 0.x 는 minor, 1.0 뒤는 major / `feat` → minor / 그 밖(fix·chore·docs·ci 포함) → patch.
  - 태그가 없으면 0.1.0.
- 개발판 표기: git·Release·이미지 태그 `v0.2.0.dev15-ge56f1a2`(dev 번호 = 기준 태그 뒤 커밋 수), `actions/version` 의 `label` 출력 `0.2.0.dev15-ge56f1a2`, 파이썬 판 `0.2.0.dev15`(PEP 440 은 `-g<sha>` 를 거부), 정식 `v0.2.0`.
- 호출 쪽 워크플로 안에서 이 저장소 파일을 `uses: ./` 로 부를 수 없으므로, 보조 스크립트가 필요한 재사용 워크플로
  (`prune-dev`·`cut-release`)는 `workflows_ref` 입력(기본 `v1`)으로 이 저장소를 `.workflows/` 에 받는다. 호출 쪽 `@` 값과 같게 맞춘다.
- 재사용 워크플로의 `GITHUB_TOKEN` 권한은 호출 잡의 `permissions` 가 상한이다(낮출 수만 있음). 호출 쪽이 필요한 권한을 명시한다.
  건너뛰는 잡의 선언까지 시작 전에 검사하므로, `python-wheels` 는 `stage: build` 로만 불러도 `contents: write` 를 준다(작으면 `startup_failure`).

## 구성

구성과 실행 순서 그림은 [docs/diagrams](docs/diagrams/README.md) 에 있다.

| 경로 | 역할 |
|---|---|
| `actions/version/` | composite action + `version.py`(표준 라이브러리만). 커밋 기록으로 다음 판 계산 |
| `actions/pick-runner/` | composite action + `pick_runner.py`(표준 라이브러리만). 러너 상태 주소에 역할 → 러너 라벨을 묻는다. 조회 실패·역할 누락이면 GitHub 러너로 대체하지 않고 실패 |
| `actions/pr-prepare/` | composite action(`scripts/pr_ops.py`). PR 제목(Conventional Commits·100자)·포크·대상 브랜치·Draft 여부를 검사하고 base/head SHA 와 `auto_merge` 를 출력 |
| `actions/pr-merge/` | composite action(`scripts/pr_ops.py`). CI 결과에 따라 `merge-queue` 상태 기록·수동 병합 안내·충돌 알림·재검사 `workflow_dispatch`·squash 병합(선택적 App 토큰)을 수행 |
| `.github/workflows/python-release.yml` | 개발판·정식판 릴리스·wheel/이미지 빌드·검증·배포·정리의 전체 순서(CD). 프로그램 저장소는 짧은 호출 파일과 설정 파일 세 개만 둔다 |
| `.github/workflows/python-ci.yml` | PR 직접 진입 검사와 자동 병합(CI v2: `prepare` → `plan` → `check` → `merge`). `pr_number` 미지정 수동 실행 시 검사만 |
| `.github/workflows/rust-ci.yml` | Rust 앱 PR 검사·자동 병합(`fmt`·`clippy`·`test`·`build --release`, `git_mirror` 비공개 의존 미러링, `automerge` 직렬 병합) |
| `.github/workflows/rust-release.yml` | Rust 앱 개발판·정식판 릴리스(`cargo-zigbuild` Linux x86_64/arm64, Windows MSVC, 심볼·경로 누출 차단 게이트, smoke, 멀티아키텍처 이미지 `bins`, `dist_repo`) |
| `.github/workflows/prune-dev.yml` | 개발판 Release·태그·이미지 판을 최근 `keep` 개만 남기고 정리 |
| `.github/workflows/pr-title.yml` | PR 제목 Conventional Commits 검사(`E4-Unreal/workflows-unreal` 등 별도 호출용) |
| `.github/workflows/ci.yml` | 이 저장소의 자체 CI |
| `scripts/setup-gh.sh` | gh 가 없는 Linux x64·arm64 러너(자체 호스팅 ARC 등)에서 gh 를 쓰는 잡(`prune-dev`·`python-release` 의 plan·promote-check·publish·dist-*) 앞에 공식 릴리스 gh 2.106.1 을 sha256 검증 뒤 `$RUNNER_TEMP/gh/bin` 에 설치. gh 가 있으면(GitHub 호스팅 러너) 생략 |
| `scripts/app_config.py` | 프로그램 저장소의 `.github/config/{build,test,release}.toml` 검사 → 워크플로 입력 JSON |
| `scripts/pr_ops.py` | PR 직접 진입 준비(`prepare`)와 결과 기록·재검사·squash 병합(`merge`) |
| `scripts/merge_head.sh` | 기준 커밋에 검사할 커밋을 합침 |
| `scripts/git_mirror.py` | 비공개 git 의존을 로컬 사본으로 받아 의존성 설치 단계에서 토큰을 없앰 |
| `scripts/release_plan.py` | 시작 조건과 계산된 판으로 개발판·정식판·확인만·할 일 없음 결정 |
| `scripts/workflows_guard.py` | 워크플로 파일이 기본 브랜치와 다른 커밋의 태그·Release 생성 제한(403) 확인과 할 일 안내 |
| `scripts/reuse_check.py` | 같은 커밋의 개발판 Release·이미지 확인 및 wheel 받기(없으면 즉시 실패) |
| `scripts/promote_wheel.py` | wheel·설치된 패키지의 판 번호만 교체하고 나머지가 그대로인지 대조 |
| `scripts/promote_image.py` | 개발판 이미지에 판 교체 계층 하나를 더해 digest 로 올리고 확인, 마지막에 태그 |
| `scripts/create_tag.sh` | Release 직전의 정식 주석 태그 생성(같은 커밋이면 통과, 다른 커밋이면 실패) |
| `scripts/retag_wheels.py` | 교차 컴파일한 aarch64 wheel 에 manylinux 태그를 붙임. x86_64 auditwheel 이 aarch64 대상을 거부해 repair 대신 `readelf` 로 외부 라이브러리가 libc 계열뿐이고 glibc 요구가 태그 이하인지 확인한 뒤 `wheel tags` 로 태그만 바꾼다(`wheel==0.48.0`) |
| `scripts/arm64_test.sh` | `python-release` 의 `test-arm64` 잡이 `docker run --platform linux/arm64` 안에서 도는 설치본 시험(설치·확장 모듈 확인·pytest·smoke·훅) |
| `scripts/prune_plan.py` | 지울 개발판 목록 계산(삭제 가드) |
| `scripts/artifact_check.py` | 컴파일 배포 산출물(설치본 폴더·wheel 폴더) 검사 CLI |
| `scripts/rust_version.py` | `actions/version` 판 표기를 Cargo SemVer(`X.Y.Z-dev.N+g<sha>`·`X.Y.Z`)로 변환하고 `Cargo.toml` 판을 원자적으로 동기화 |
| `scripts/rust_artifact_check.py` | Rust 바이너리(ELF·PE) 보안·역공학 방어 검사(`.symtab`·`.debug_*`·COFF 심볼·CodeView/PDB·로컬 빌드 경로·`--forbid`) |
| `scripts/rust_reuse_check.py` | Rust 정식판 승격 시 동일 커밋 개발판 아카이브 SHA256·이미지 라벨 검증 및 바이너리 추출 |
| `scripts/publish_dist.py` | 정식판 Release 를 공개 배포 저장소로 복사(`publish`, `staging` 브랜치 파일 포함)·latest 표시와 main 승격(`mark-latest`) |
| `scripts/create_dist_repo.py` | 공개 배포 저장소 `<이름>-dist` 생성 |
| `templates/dist/` | 배포 저장소 첫 커밋용 README·LICENSE 템플릿 |
| `tests/` | 위 스크립트·action 도구의 pytest |

## actions/version

`uses: E4-Actions/workflows/actions/version@v1`. 체크아웃은 `fetch-depth: 0` 이어야 한다(얕은 clone 이면 오류로 끝).

| 입력 | 기본 | 뜻 |
|---|---|---|
| `ref` | `HEAD` | 판을 계산할 커밋 |

| 출력 | 예 | 뜻 |
|---|---|---|
| `next` | `0.2.0` | 다음 정식판 |
| `label` | `0.2.0.dev15-ge56f1a2` | 공통 표기(정식 태그 자체면 `0.2.0`) |
| `python` | `0.2.0.dev15` | PEP 440 판(정식이면 `0.2.0`) |
| `count` | `15` | 기준 태그 뒤 커밋 수 |
| `sha` | 40자 | `ref` 의 커밋 |
| `is_release` | `false` | `ref` 가 정식 태그 자체(count 0)면 `true` |

## actions/pick-runner

`uses: E4-Actions/workflows/actions/pick-runner@v1`. 워크플로는 러너 라벨 대신 역할(`linux`·`linux-large`·`windows`·`windows-large`)만 쓰고,
실제 라벨은 상태 주소가 답한다. 그래서 러너를 늘리거나 바꿔도 워크플로를 고치지 않는다. **GitHub 호스트 러너로 대체하지 않는다**:
조회가 실패하거나 네 역할 중 하나라도 없으면 `::error::` 로 이유를 밝히고 종료 코드 1 로 실패한다(출력 없음).
오프라인 self-hosted 러너로 보낸 job 은 실패하지 않고 오래 queued 로 남으므로, job 을 보내기 전에 이 action 으로 묻는다.
이 action 을 도는 job 은 bash·curl·`python3`(또는 `python`)가 있는 러너여야 한다.

| 입력 | 기본 | 뜻 |
|---|---|---|
| `status_url` | 빈 값 | 역할 → 라벨 JSON 객체를 주는 주소(http·https). 비면 실패 |
| `timeout` | `5` | 시도당 제한 시간(초, 양의 정수). 재시도 1회(대기 1초)를 합쳐 10초를 넘지 않게 5 이상은 4.5초로 줄인다 |

| 출력 | 예 | 뜻 |
|---|---|---|
| `map` | `{"linux":"my-linux-small","linux-large":"my-linux-large","windows":"my-win","windows-large":"my-win-large"}` | 줄바꿈 없는 한 줄 JSON. 네 역할을 모두 담는다 |
| `source` | `cluster` | 항상 `cluster`(실패하면 action 이 실패해 출력이 없다) |

판정(하나라도 걸리면 실패):

1. curl 이 실패하면(시간 초과·연결 실패·DNS·4xx·5xx, 4096 바이트 초과)·`status_url` 이 비었으면 실패.
2. 응답이 JSON 객체가 아니면 실패.
3. 네 역할마다 응답 값이 라벨 패턴 `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$` 에 맞는 문자열이어야 한다. 없거나 패턴 위반이면 실패(기본값을 섞지 않음).
   응답에만 있는 그 밖의 역할은 버린다. 새 역할은 이 action 의 역할 목록(`ROLES`)에 먼저 더한다.

실패 이유는 `::error title=pick-runner::` 주석과 step summary 에 남는다. 성공하면 summary 에 역할 → 라벨 표가 남는다. 입력은 `env` 로만 셸에 넘기고, 리다이렉트는 http·https 로 2번까지만 따른다.
재시도는 curl `--retry` 가 아니라 셸 반복이다(`--retry` 는 `Retry-After` 헤더만큼 기다려 10초 상한을 넘길 수 있음). 실패하면 종류와 상관없이 1초 뒤 한 번 더 시도한다.

```yaml
jobs:
  runner:
    runs-on: ${{ vars.RUNNER_LIGHT }}   # 고르는 job 도 자체 러너(GitHub 러너 기본값을 두지 않음)
    timeout-minutes: 2
    outputs:
      map: ${{ steps.pick.outputs.map }}
    steps:
      - id: pick
        uses: E4-Actions/workflows/actions/pick-runner@v1
        with:
          status_url: ${{ vars.ARC_STATUS_URL }}

  test:
    needs: runner
    runs-on: ${{ fromJSON(needs.runner.outputs.map).linux }}
    steps:
      - run: echo "러너 $RUNNER_NAME"

  wheels:
    needs: runner
    uses: E4-Actions/workflows/.github/workflows/python-wheels.yml@v1
    with:
      # ... 기존 입력 ...
      runner_linux: ${{ fromJSON(needs.runner.outputs.map).linux }}
      runner_windows: ${{ fromJSON(needs.runner.outputs.map).windows }}
```

남는 위험: 고른 직후 상태 쪽이 죽으면 그 run 은 queued 로 남는다(재실행). 공용 워크플로(`python-wheels`·`docker-image`·`cut-release`·`prune-dev`·`pr-title`·`dist-smoke`)의 러너 입력은 필수라, 빠뜨리면 GitHub 러너로 조용히 넘어가지 않고 호출이 바로 실패한다.

## python-release

릴리스 흐름 전체를 이 저장소에 두고, 프로그램 저장소에는 시작 조건·권한·secret 전달만 적은 호출 파일과 설정 파일만 둔다.
순서를 바꾸거나 단계를 더할 때 프로그램 저장소를 고치지 않는다.

```yaml
name: release
run-name: ${{ github.event_name == 'workflow_dispatch' && inputs.dry_run && 'release (dry run)' || '' }}

on:
  push:
    branches: [main]
    tags: ['v*', '!v*.dev*']
  workflow_dispatch:
    inputs:
      dry_run:
        description: true 면 아무것도 올리지 않고 다음 판만 확인
        type: boolean
        default: true

permissions:
  contents: read

jobs:
  release:
    uses: E4-Actions/workflows/.github/workflows/python-release.yml@v1
    permissions:
      contents: write   # 태그·Release
      packages: write   # 이미지(없는 저장소도 필요: 건너뛰는 job 의 권한까지 시작 전에 검사됨)
      actions: read     # 같은 커밋의 개발판 실행이 끝났는지 조회
    with:
      dry_run: ${{ github.event_name == 'workflow_dispatch' && inputs.dry_run }}
      workflows_ref: v1 # 위 `@` 값과 같게
    secrets:
      dist_app_id: ${{ secrets.DIST_APP_ID }}
      dist_app_private_key: ${{ secrets.DIST_APP_PRIVATE_KEY }}
```

- 호출 파일에 `concurrency` 를 두지 않는다. 동시 실행 묶음은 공용 쪽이 정한다(개발판과 정식판이 다른 묶음).
- 호출 저장소 변수: `RUNNER_LIGHT`(가벼운 job 의 러너 라벨), `ARC_STATUS_URL`(역할 → 러너 라벨 주소). 선택 `QUAY_MIRROR`·`BUILD_CACHE`.
- 정식판은 기본 브랜치나 `release/*` 에서 `dry_run=false` 로 수동 실행한다. 태그는 시험·이미지 검사가 끝난 뒤 Release 직전에 단다.
- 기본 브랜치에서 내는 정식판은 다시 빌드하지 않는다. 개발판 완료 뒤 실행하면 같은 커밋의 개발판(Release·이미지)을 확인해 패키지 정보란의 판 번호만 바꾸고,
  모든 플랫폼에 설치해 판·기동을 확인한 뒤 배포한다(pytest·`install_check` 는 개발판에서 통과했으므로 생략).
  개발판이 없거나 실패했으면 자동으로 전체 빌드로 넘어가지 않고 즉시 실패한다. 개발판 없이 처음부터 빌드하려면 `force_full_build=true` 로 수동 실행하거나 `release/*` · 태그 push 를 쓴다.
- **워크플로 파일이 기본 브랜치와 다른 커밋**에서는 수동 실행으로 정식판을 낼 수 없다(옛 판에서 갈라진 `release/*`, 실행 직전에 main 의 워크플로가 바뀐 경우).
  GitHub 은 대상 커밋의 `.github/workflows/` 가 지금 기본 브랜치와 다르면 기본 토큰(`GITHUB_TOKEN`)으로 새 태그·Release 를 만들지 못하게 막고
  (403 "Resource not accessible by integration"), 이 권한은 워크플로에서 줄 수 없다. 실행은 빌드 전에 멈추고 아래 명령을 판·커밋을 채워 알려 준다
  (`dry_run` 은 요약에만 남김). 사람이 단 태그의 push 가 전체 빌드로 정식판을 낸다.

  ```bash
  git tag -a vX.Y.Z <40자 sha> -m vX.Y.Z
  git push origin vX.Y.Z
  ```

  릴리스·개발판 빌드가 도는 동안에는 그 저장소에 `.github/workflows/` 를 바꾸는 PR 을 병합하지 않는다(다른 변경은 괜찮음).
  빌드 도중에 기본 브랜치의 워크플로가 바뀌면 Release 단계에서 403 으로 실패한다. 정식판은 같은 명령으로 내고, 개발판은 이어지는 main 빌드가 새로 만든다.
- 옛 판 패치(`release/X.Y`)를 낸 뒤에는 프로그램 저장소의 `offline-check.yml` 을 그 태그로 수동 실행한다(있는 저장소만).
  릴리스 뒤의 자동 실행은 가장 높은 판만 확인한다.

  ```bash
  gh workflow run offline-check.yml -f tag=vX.Y.Z -f overlay=false
  ```

- 중간에 실패하면 "실패한 job 만 다시 실행"을 쓴다. 정식 태그까지 달린 뒤의 전체 다시 실행은 이미 정식판인 커밋이라 거부된다.
- 전체 빌드 순서: `verify`(build → test) → 이미지 검사(필요 시) → 태그·Release·공개 배포 → 이미지 올리기 → 개발판 정리(개발판만).

### 설정 파일(`.github/config/`)

필수는 `build.toml` 의 `packages` 하나다. 모르는 파일·항목, 없는 스크립트는 시작하자마자 실패한다. 스크립트는 저장소 상대 경로의 bash 파일이다.

| 파일 | 항목 | 기본 | 뜻 |
|---|---|---|---|
| build | `packages` | 필수 | 확장 모듈인지 확인할 import 패키지 목록 |
| build | `script` | `scripts/build_cython_wheels.py` | wheel 빌드 스크립트(파이썬) |
| build | `platforms` | 셋 다 | `windows`·`linux-x86_64`(둘은 필수)·`linux-arm64` |
| build | `windows_runner` | `windows` | Windows 러너 역할: `windows` 또는 `windows-large` |
| build | `prepare` | 없음 | 시험 job 에서 wheel 설치 전에 돌릴 준비(의존 wheel 을 `wheels/` 에 받기 등) |
| build | `image` | 없음 | `ghcr.io/<소유자>/<이름>`. 없으면 이미지 단계 생략 |
| test | `skip_markers`·`skip_markers_windows` | 없음 | 건너뛸 pytest 마커. 뒤의 것은 Windows 에서 더 건너뛸 것 |
| test | `extra_files` | 없음 | 설치본 시험에 tests 와 함께 옮길 파일 |
| test | `install_args` | 없음 | wheel 설치 때 더할 인자 |
| test | `smoke`·`install_check` | 없음 | 설치 직후 기동 확인, 시험 마지막의 설치·갱신·제거 확인 |
| test | `image_check` | 없음 | 이미지 확인. 인자로 이미지 태그와 판을 받음 |
| release | `assets` | 없음 | 첨부 파일을 `$ASSET_DIR` 에 만드는 스크립트. 만든 파일 전부가 첨부 |
| release | `notes` | 없음 | 정식판 Release 본문 끝에 붙일 한 줄 |
| release | `offline_bundle` | `false` | `true` 면 플랫폼별 오프라인 설치 `.zip`(wheel + 의존 wheel + 설치 스크립트 + `SHA256SUMS`)을 Release 에 첨부 |
| release | `public_repo` | 없음 | 공개 배포 저장소 `<소유자>/<저장소>` |
| release | `public_files` | 없음 | 공개 Release 에 있어야 할 파일(wheel 제외, 이름 그대로) |
| release | `public_main_files` | 없음 | 공개 저장소 main 에 둘 파일 `<첨부>[=<경로>]`. `public_check` 필수 |
| release | `public_check` | 없음 | 공개 주소로 설치해 보는 스크립트. 저장소를 받지 않는 job 에서 내용만 돌므로 다른 파일을 부를 수 없음 |

| 스크립트 | 환경 변수 |
|---|---|
| `prepare` | `RELEASE_TAG` `ALL_WHEELS_DIR` |
| `smoke`·`install_check` | `VENV_PY` `VENV_BIN` `RELEASE_TAG` `ALL_WHEELS_DIR` |
| `image_check` | `IMAGE_TAG` `IMAGE_TAGS` `IMAGE_PLATFORM` `VERSION`(인자: `$IMAGE_TAG` `$VERSION`) |
| `assets` | `CHANNEL`(`dev`·`release`) `TAG`·`RELEASE_TAG` `WHEELS_DIR` `ASSET_DIR` `SHA` `GH_TOKEN`(이 저장소 토큰) |
| `public_check` | `DIST_TAG_URL` `DIST_STAGING_URL`(`public_main_files` 가 있을 때) |

## python-ci (자동 병합)

PR 을 최신 기본 브랜치와 합친 상태로 검사하고, 통과한 PR 에 `automerge` 라벨이 있으면 squash 병합한다. CI 는 병합까지만 하고
릴리스(CD)를 부르지 않는다. 병합이 만든 기본 브랜치 push 가 `python-release` 를 시작한다.

| 시작 | 하는 일 |
|---|---|
| 기본 브랜치에서 실행(`ci-wake` 가 띄움) | 병합 큐: PR 하나를 골라 검사 → 라벨이 있으면 병합, 없으면 결과만 남김 → 기다리는 PR 이 있으면 다음 실행을 띄움 |
| 작업 브랜치에서 수동 실행 | 큐 없이 그 브랜치를 최신 기본 브랜치와 합친 검사만 |

검사: `uv sync --frozen` → `ruff check` → `ruff format --check` → `pytest`(`test.toml` 의 `skip_markers` 제외) → `build.toml` 의 `script` 로
러너용 wheel 빌드. 파이썬·uv 판은 릴리스와 같다. `extra_files`·`install_args` 는 설치본 시험 전용이라 형식만 검사한다.

호출 파일은 세 개다(`concurrency` 는 두지 않음).

```yaml
# .github/workflows/ci.yml
name: ci

on:
  workflow_dispatch:
    inputs:
      attempt:
        description: 큐가 스스로 다시 깨울 때 쓰는 시도 횟수(손으로 실행할 때는 그대로 둠)
        type: string
        default: '0'

permissions: {}

jobs:
  ci:
    uses: E4-Actions/workflows/.github/workflows/python-ci.yml@v1
    permissions:
      contents: read
      pull-requests: write # PR 조회, 실패·충돌 댓글
      statuses: write      # 커밋 상태 merge-queue
      actions: write       # 다음 차례 깨우기
    with:
      attempt: ${{ inputs.attempt }}
      workflows_ref: v1 # 위 `@` 값과 같게
    secrets:
      dist_app_id: ${{ secrets.DIST_APP_ID }}
      dist_app_private_key: ${{ secrets.DIST_APP_PRIVATE_KEY }}
      # 비공개 git 의존이 있을 때만. 줄마다 <소유자/저장소>=<토큰>, 이름은 uv.lock 의 주소와 대소문자까지 같게
      git_credentials: |
        my-org/my-dep=${{ secrets.MY_DEP_TOKEN }}
```

```yaml
# .github/workflows/ci-wake.yml
name: ci-wake

on:
  pull_request_target: # PR 코드를 받지 않고 기본 브랜치의 ci.yml 을 띄우기만 함
    types: [opened, reopened, synchronize, edited, labeled, ready_for_review]

permissions: {}

jobs:
  wake:
    uses: E4-Actions/workflows/.github/workflows/ci-wake.yml@v1
    permissions:
      actions: write
```

```yaml
# .github/workflows/pr-title.yml
name: pr-title

on:
  pull_request:
    types: [opened, edited, reopened, synchronize]

permissions: {}

jobs:
  title:
    uses: E4-Actions/workflows/.github/workflows/pr-title.yml@v1
    with:
      runner: ${{ vars.RUNNER_LIGHT }}
```

| 입력 | 기본 | 뜻 |
|---|---|---|
| `attempt` | `0` | 다시 깨운 횟수. 호출 파일의 같은 이름 입력을 넘김 |
| `label` | `automerge` | 자동 병합할 PR 의 라벨. 저장소에 미리 만들어 둔다 |
| `wake_workflow` | `ci.yml` | 다음 차례로 띄울 호출 파일 이름. 바꾸면 `ci-wake` 의 `workflow` 도 같게 |
| `workflows_ref` | `v1` | |

| secret | 뜻 |
|---|---|
| `dist_app_id`·`dist_app_private_key` | 병합에 쓰는 GitHub App(Contents 쓰기, 그 저장소에 설치). 큐로 돌 때 없으면 시작하자마자 실패한다. 기본 토큰으로 병합하면 push 가 릴리스를 시작하지 않기 때문 |
| `git_credentials` | 비공개 git 의존의 읽기 토큰(선택) |

호출 저장소 변수는 `python-release` 와 같다(`RUNNER_LIGHT`·`ARC_STATUS_URL`).

- **결과**: PR 커밋의 상태 `merge-queue` 와 실행 주소로 남는다. 실패는 커밋마다 댓글 한 번. 고쳐서 push 하거나 라벨을 떼었다 붙이면 다시 줄을 선다.
- **순서**: 라벨 있는 PR 먼저, 그 안에서는 마지막 커밋이 빠른 순. 검사한 PR·기본 브랜치 커밋이 병합 직전에도 그대로일 때만 병합하고, 바뀌었으면 다시 검사한다.
- **큐에서 빠지는 PR**: 포크, 초안, 제목이 Conventional Commits 가 아닌 것, 기본 브랜치가 대상이 아닌 것, 충돌(라벨이 있으면 댓글),
  `.github/workflows/` 를 바꾸는 것(상태 `excluded`. 작업 브랜치에서 `ci.yml` 을 수동 실행해 확인한 뒤 손으로 병합). `.github/config/` 변경은 빠지지 않는다.
- **토큰**: PR 코드는 `contents: read` job 하나에서만 돌고 병합용 토큰은 PR 코드를 받지 않는 job 에서만 발급한다. 비공개 의존은 PR 코드보다 먼저
  로컬 사본으로 받아 두고, 의존성 설치부터는 토큰 없이 그 사본을 읽는다. 받은 의존의 소스는 PR 코드가 읽을 수 있다.
- 러너에서 PR 코드가 관리자 권한을 얻을 수 있으면 러너 프로세스의 메모리까지 막지는 못한다. 일회용 러너를 쓰고 `git_credentials` 에는 그 저장소 읽기 권한만 있는 토큰을 쓴다.

## python-wheels

`ref`·`version`·`channel`·`release_tag` 로만 판을 정한다(`github.ref` 로 추정하지 않음). build 에 `SETUPTOOLS_SCM_PRETEND_VERSION=<version>` 을 강제한다.
빌드 스크립트 규약: `uv run --script <build_script> --out <폴더>` 가 wheel 을 만든다.

| 입력 | 필수 | 기본 | 뜻 |
|---|---|---|---|
| `ref` | 예 | | 빌드할 커밋 sha(40자) |
| `version` | 예 | | 파이썬 판(dev `X.Y.Z.devN`, release `X.Y.Z`) |
| `channel` | 예 | | `dev`(프리릴리스) 또는 `release` |
| `release_tag` | 예 | | dev `vX.Y.Z.devN-g<sha7>`, release `vX.Y.Z` |
| `python_version`·`uv_version` | 예 | | 빌드·시험 파이썬, 고정 uv |
| `build_script` | 예 | | wheel 빌드 스크립트 |
| `packages` | 예 | | 전부 확장 모듈이어야 하는 import 패키지(공백 구분) |
| `wheels_per_platform` | | 1 | 플랫폼당 wheel 수 |
| `pytest_marker_linux`·`pytest_marker_windows` | | 빈 값 | OS 별 `pytest -m` 식 |
| `pytest_extra_files` | | | 설치본 시험에 tests 와 함께 옮길 파일 |
| `install_args` | | | `uv pip install` 추가 인자(예 `--torch-backend cpu`) |
| `smoke_command` | | | 설치 직후 기동 시험(bash) |
| `pre_build` | | | 시험 잡에서 설치 전 훅(비공개 의존 wheel 을 `wheels/` 에 받기 등) |
| `post_install` | | | 시험 잡 마지막 훅(설치 스크립트 시험 등) |
| `prepare_assets` | | | Release 잡 훅: 첨부 파일을 `$ASSET_DIR` 에 만듦 |
| `attach_files` | | | wheel 외 첨부 파일(줄바꿈 구분) |
| `release_notes` | | 기본 문구 | Release 본문 |
| `runner_linux`·`runner_windows` | 예 | | 러너 라벨(GitHub 러너 기본값 없음) |
| `stage` | | `all` | `all` 전부(지금 동작) · `build` 입력 검사·빌드·아티팩트 업로드만 · `finish` 같은 실행의 아티팩트로 시험·Release·배포 · `test` finish 의 시험만 · `publish` finish 의 Release·배포만(시험 통과 확인은 호출 쪽 몫). 동시 실행 묶음 이름에 포함돼 서로 기다리지 않는다 |
| `create_tag` | | `false` | `true` 면 정식판 Release 를 만들기 직전에 `ref` 커밋에 주석 태그를 단다(`github.token` 사용: 다른 토큰이면 태그 push 로 릴리스가 한 번 더 시작됨) |
| `quick_test` | | `false` | `true` 면 시험 잡이 설치·판 번호·확장 모듈·`smoke_command` 만 확인(pytest·`post_install` 생략) |
| `attach_all_assets` | | `false` | `true` 면 `prepare_assets` 가 `$ASSET_DIR` 바로 아래에 만든 파일을 모두 첨부 |
| `linux_arm64` | | `false` | `true` 면 빌드 스크립트를 `--out dist/plain --arch x86_64 --arch aarch64` 로 한 번 불러 두 CPU wheel 을 만들고(`dist/plain/<arch>/*.whl`, 태그 `linux_<arch>`), `test-arm64` 잡을 더한다. 아티팩트 `wheels-Linux`(x86_64)·`wheels-Linux-arm64`, 개수·태그·심볼 검사도 CPU 별(`readelf`) |
| `linux_arm64_container`·`linux_arm64_platform_tag` | | `quay.io/pypa/manylinux_2_28_aarch64`·`manylinux_2_28_aarch64` | aarch64 시험 컨테이너, aarch64 wheel 의 manylinux 태그 |
| `linux_container`·`linux_python_dir`·`linux_platform_tag` | | manylinux_2_28 | Linux 빌드 컨테이너 |
| `linux_container_mirror` | | 빈 값(호출 저장소 변수 `QUAY_MIRROR`) | quay.io 이미지를 거쳐 받을 pull-through 캐시 `host[:port]`. `check-inputs` 러너에서 `http://<주소>/v2/` 가 3초 안에 답하고 `runner_linux` 가 `runner_dist` 와 같을 때만 `quay.io/<경로>` → `<주소>/<경로>` 로 바꾼다(자체 호스팅 러너용, GitHub 러너로 넘어가면 원래 이름). 판정은 `scripts/linux_container.py` |
| `release_python_version` | | `3.12` | Release 잡 파이썬 |
| `dist_repo` | | 빈 값 | 공개 배포 저장소 `owner/repo`. 있으면 정식판 Release 를 그곳으로 복사(빈 값이면 아래 배포 기능 전부 꺼짐) |
| `dist_expect` | `dist_repo` 가 있으면 | 빈 값 | 배포 첨부 이름 패턴(줄바꿈 구분 fnmatch, `SHA256SUMS` 제외) |
| `dist_smoke` | `dist_branch_files` 가 있으면 | 빈 값 | 복사 뒤 로그인 없이 받아 보는 시험 명령(bash). 환경 변수 `DIST_TAG_URL`·`DIST_STAGING_URL`(staging 을 썼을 때만) |
| `dist_branch_files` | | 빈 값 | 배포 저장소 main 에 둘 소스 Release 첨부(공백·줄바꿈 구분, 각 `<첨부>[=<브랜치 경로>]`). 아래 "main 브랜치 파일" 참고. 빈 값이면 브랜치를 건드리지 않음 |
| `runner_dist` | 예 | | 배포 복사·latest 표시 잡 러너(GitHub 러너 기본값 없음). App 키가 올라가므로 일회용 러너 권장 |
| `workflows_ref` | | `v1` | `publish_dist.py` 를 받을 이 저장소 ref(호출 쪽 `@` 값과 같게) |
| `build_timeout_minutes`·`test_timeout_minutes` | | 30·25 | 잡 제한 시간 |

secret: `private_token`(선택) → 훅의 `GH_TOKEN`. `dist_app_id`·`dist_app_private_key`(`dist_repo` 가 있으면 필수) → 배포 저장소 쓰기용 GitHub App, 아래 "공개 배포" 참고. 훅 환경 변수: `VENV_PY`·`VENV_BIN`·`ALL_WHEELS_DIR`·`RELEASE_TAG`(시험 잡), `RELEASE_TAG`·`WHEELS_DIR`·`ASSET_DIR`(Release 잡).
출력은 없다(산출물은 Release 첨부와 `wheels-<OS>` artifact, `linux_arm64` 면 `wheels-Linux-arm64` 도). Release 잡은 `contents: write` 를 쓰므로 호출 쪽에서 허용해야 한다.

### ARM64 시험과 `stage`

- aarch64 시험(`test-arm64`)은 기존 `test` 와 나란히 돈다. 러너(x86_64)에서 checkout·download-artifact 같은 JS 액션은 호스트에서 돌고, 시험 명령(`scripts/arm64_test.sh`)만
  `docker run --platform linux/arm64`(이미지 `linux_arm64_container`) 안에서 돈다(잡 전체를 arm64 `container:` 로 두면 러너의 x86_64 node 가 안에서 돌지 않는다).
  시작할 때 `uname -m` 으로 binfmt 에뮬레이션이 실제로 되는지 확인하고, 안 되면 이유(호스트에 `qemu-user-static` 이 없거나 `qemu-aarch64` 가 등록되지 않음)를 알리며 실패한다.
  `pre_build`·`smoke_command`·`post_install`·pytest 는 같은 환경 변수(`VENV_PY`·`VENV_BIN`·`ALL_WHEELS_DIR`·`RELEASE_TAG`·`GH_TOKEN`)로 돈다.
- Windows 빌드·시험은 `actions/setup-python` 대신 `uv python install <python_version>`(이미 있으면 받지 않음)과 `uv python find` 로 파이썬을 정한다.
- `stage` 를 나눠 부르면 wheel 이 끝나는 대로 이미지 빌드를 병행할 수 있다. 같은 워크플로 실행 안에서 `build` → (`finish` ∥ `docker-image`) 순으로 `needs` 를 건다:

```yaml
jobs:
  wheels-build:
    uses: E4-Actions/workflows/.github/workflows/python-wheels.yml@v1
    with:           # build·finish 두 호출의 입력은 같아야 한다(ref·version·channel·release_tag 포함)
      stage: build
      linux_arm64: true
      # ... ref·version·channel·release_tag·python_version·uv_version·build_script·packages·runner_* ...
  wheels-finish:
    needs: wheels-build
    uses: E4-Actions/workflows/.github/workflows/python-wheels.yml@v1
    with:
      stage: finish
      linux_arm64: true
      # ... build 호출과 같은 입력 ...
  image:
    needs: wheels-build            # wheel 이 있으면 시험·Release 와 병행
    uses: E4-Actions/workflows/.github/workflows/docker-image.yml@v1
    with:
      platforms: linux/amd64,linux/arm64
      wheels_artifact_amd64: wheels-Linux
      wheels_artifact_arm64: wheels-Linux-arm64
      push: false                  # 검증만
      # ... image·ref·version·label·channel·runner ...
  image-push:
    needs: [wheels-finish, image]  # 둘 다 통과한 뒤에만 태그를 올린다
    uses: E4-Actions/workflows/.github/workflows/docker-image.yml@v1
    with:
      platforms: linux/amd64,linux/arm64
      wheels_artifact_amd64: wheels-Linux
      wheels_artifact_arm64: wheels-Linux-arm64
      push: true
      skip_checks: true
```

## 공개 배포(`dist_repo`)

규칙: 프로그램 `X` 의 공개 배포는 `X-dist` 저장소다. 소스 저장소는 비공개이고, 설치하는 사람은 로그인 없이
`https://github.com/<owner>/X-dist/releases/...` 에서 받는다. 개발판은 복사하지 않고 정식판(`vX.Y.Z`)만 복사한다.

쓰는 법: 호출 쪽 `python-wheels` 에 `dist_repo`(예 `owner/X-dist`)·`dist_expect`·secret `dist_app_id`·`dist_app_private_key`(호출 쪽 secret 이름은 `DIST_APP_ID`·`DIST_APP_PRIVATE_KEY`)를 준다.
배포 저장소 쓰기는 GitHub App 설치 토큰으로 한다(만료되는 개인 토큰을 쓰지 않음). 필요한 잡마다 `actions/create-github-app-token` 으로
그 `*-dist` 저장소 하나·`contents: write` 로 한정한 토큰을 단계에서 발급한다.

GitHub App 만들기(한 번, 모든 `*-dist` 와 자동 병합을 쓰는 프로그램 저장소가 공유):

1. 조직 설정 → Developer settings → GitHub Apps → New GitHub App(조직 소유로).
2. Webhook 은 끈다(Active 해제). Repository permissions 에서 Contents: Read and write 만 주고 나머지는 모두 No access.
3. 만든 뒤 Install App 으로 조직에 설치하고 Only select repositories 에서 `*-dist` 저장소와 `python-ci` 로
   자동 병합하는 프로그램 저장소를 고른다(새 저장소를 만들면 여기에 추가). 프로그램 저장소가 빠지면 큐의 병합용 토큰 발급이 실패한다.
4. Generate a private key 로 개인 키(`.pem`)를 만든다. App ID(또는 Client ID)와 키 전문을 호출 쪽 저장소(또는 조직) secret
   `DIST_APP_ID`·`DIST_APP_PRIVATE_KEY` 로 넣는다.

키 교체: 같은 App 설정에서 새 개인 키를 만들고 → secret `DIST_APP_PRIVATE_KEY` 를 새 키로 바꾸고 → 정식판 복사(또는 `check-inputs`)가 성공하는 것을 확인한 뒤 → 옛 키를 삭제한다.

```yaml
  wheels:
    uses: E4-Actions/workflows/.github/workflows/python-wheels.yml@v1
    with:
      # ... 기존 입력 ...
      dist_repo: owner/X-dist
      dist_expect: |
        X-*-manylinux*.whl
        X-*-win_amd64.whl
        install.sh
        install.ps1
      dist_smoke: |
        curl -fsSL "$DIST_TAG_URL/install.sh" -o install.sh
        bash install.sh
    secrets:
      dist_app_id: ${{ secrets.DIST_APP_ID }}
      dist_app_private_key: ${{ secrets.DIST_APP_PRIVATE_KEY }}
```

동작(정식판이고 `dist_repo` 가 있을 때만):

1. `check-inputs`: 두 secret 이나 `dist_expect` 가 비거나, `dist_branch_files` 가 있는데 `dist_smoke` 가 비면 빌드 전에 실패. 이어서 설치 토큰을 발급해 본다(저장소 하나·`contents: write`).
   App 이 그 저장소에 설치되지 않았거나 Contents 쓰기 권한이 없거나 키가 폐기됐으면 발급이 실패한다. 발급된 토큰으로 `gh api repos/<dist_repo>` 가 되는지도 본다.
2. `dist-publish` 잡(`release` 뒤, `runner_dist`): 소스 Release 첨부를 받아 `SHA256SUMS` 를 만들고 배포 저장소에 같은 태그 Release 로 올린다(`publish_dist.py publish`).
   호출 쪽 저장소를 checkout 하지 않고 호출 쪽 훅(`pre_build`·`prepare_assets`·`post_install`·`smoke_command`)이 하나도 돌지 않는 별도 잡이다.
   그래서 훅이 도는 `test`·`release` 잡에는 App 키·토큰이 없고, 훅이 `PATH`·`GITHUB_ENV`·남은 프로세스로 키를 건드릴 수 없다.
   설치 토큰은 이 잡의 복사 단계 env 에만 있다. 소스 Release 읽기는 `github.token`(`contents: read`)이다.
   App 키가 올라가는 잡(`check-inputs`·`dist-publish`·`dist-latest`)은 모두 `runner_dist` 에서 돈다. 같은 러너를 다른 작업과 재사용하지 않도록
   일회용 러너(GitHub 호스트 러너 또는 ephemeral self-hosted)를 권장한다.
3. `dist_smoke` 가 있으면 `dist-smoke` 잡(`dist-publish` 뒤, python-wheels 안에 인라인)이 Linux·Windows 러너에서 토큰 없이 명령을 실행하고
   (`DIST_TAG_URL=https://github.com/<dist_repo>/releases/download/<tag>`), 성공하면 `dist-latest` 잡이 latest 로 표시한다.
   `dist_smoke` 가 없으면 복사 단계가 바로 latest 를 정한다(`auto`).
   `dist_branch_files` 가 있으면 `dist-publish` 가 staging 커밋 sha(잡 출력 `staging_sha`)를 내고, smoke 는 `DIST_STAGING_URL` 로 그 커밋의 파일을,
   `dist-latest` 는 latest 표시 뒤 main 을 그 커밋으로 fast-forward 한다(아래 "main 브랜치 파일").
4. latest 는 그 태그가 배포 저장소 정식판 중 가장 높을 때만 붙는다. 지난 판을 다시 복사해도 최신 표시가 되돌아가지 않는다.

`dist_smoke` 요건: 첨부된 설치 스크립트는 배포 저장소 주소(`$DIST_TAG_URL/...`)에서 받아야 한다. 비공개 소스 저장소 이름이나 `gh`·토큰을 쓰면
로그인 없는 사용자 환경과 달라 시험의 의미가 없다. 예(`install.sh` 를 받아 실제 설치까지 실행):

```yaml
      dist_smoke: |
        curl -fsSL "$DIST_TAG_URL/install.sh" -o install.sh
        bash install.sh
```

### 의존 라이브러리 wheel 목록

프로그램이 비공개 라이브러리(예: `L`)에 기대면, 그 라이브러리도 `L-dist` 공개 배포를 두고 프로그램 쪽은 **의존 dist wheel 목록**
(wheel 이름·`<저장소>-dist`·태그)을 한 곳에서 만들어 반복한다. 목록은 pyproject `[tool.uv.sources]` 의 git+tag 항목에서 뽑는다.

- 개발 빌드(`uv sync`)만 비공개 git 의존을 쓰고, 그 저장소를 읽는 토큰은 CI 단계의 `GIT_CONFIG_*` 주소 치환으로만 넘긴다.
- 설치 스크립트, 설치 시험 훅(`pre_build`·`post_install`), 이미지 빌드는 토큰 없이 `L-dist` Release 의 wheel 을 받아 `SHA256SUMS` 로 대조하고 `--with` 로 함께 설치한다.
  그래서 `private_token`·이미지 `build_secret` 이 필요 없다.
- 설치 스크립트의 태그 자리표시는 의존마다 하나씩 두고 Release 때 채운다. 오프라인 폴더 설치는 목록의 wheel 이 모두 있어야 한다.
- 이름으로 설치하지 않고 로컬 wheel 경로로 설치하므로 패키지 색인의 같은 이름 패키지를 받지 않는다. 배포 이름은 흔하지 않게 짓는다.

### main 브랜치 파일(`dist_branch_files`)

설치 스크립트처럼 늘 최신이어야 하는 파일을 배포 저장소 main 에 두어 `https://github.com/<owner>/X-dist/raw/main/<파일>` 로 받게 한다.
raw 응답은 `text/plain; charset=utf-8` 이라 Windows PowerShell 5.1 도 `irm … | iex` 로 한글이 깨지지 않는다(Release 첨부는 `application/octet-stream`).
main 은 smoke 를 통과한 커밋으로만 옮긴다.

```yaml
      dist_branch_files: install.sh install.ps1 config.example.yaml dist-README.md=README.md
      dist_smoke: |
        if [ -n "${DIST_STAGING_URL:-}" ]; then curl -fsSL "$DIST_STAGING_URL/install.sh" | bash; fi
```

1. 항목은 `<소스 Release 첨부 이름>[=<브랜치 경로>]` 이다(경로를 빼면 같은 이름). 경로가 절대 경로이거나 `..`·빈 구간이 있거나 `.github/` 아래면
   `publish_dist.py` 가 사용법 오류(종료 코드 2)로 멈춘다. 같은 경로가 둘이어도 오류다.
2. `dist_expect` 에 맞는 첨부는 Release 에도 올라가고 브랜치에도 쓰인다. `dist_expect` 에 안 맞는 첨부(예 `dist-README.md`)는 브랜치 전용이라
   배포 Release 업로드·`SHA256SUMS`·첨부 검사에서 빠진다. 소스 Release 에 없는 항목이 있으면 올리기 전에 실패한다.
3. `dist-publish` 는 첨부를 git data API 로 `staging` 브랜치에 한 커밋(부모 = 그때의 main)으로 쓴다. blob 은 base64 로 올려 BOM·줄바꿈 바이트를 그대로 둔다.
   `staging` 은 실행마다 다시 만든다(`force`). main 과 tree 가 같으면 커밋을 만들지 않고 main sha 를 쓴다. 공개(draft 해제) 전에 쓰므로 실패하면 Release 는 draft 로 남는다.
4. 그 태그가 배포 저장소 정식판 중 가장 높지 않으면(옛 판 재복사) staging 을 건드리지 않고 `staging_sha` 는 빈 값이다. 이때 smoke 에는
   `DIST_STAGING_URL` 이 비어 있고 main 도 옮기지 않는다. smoke 명령은 `DIST_STAGING_URL` 이 빈 경우를 처리해야 한다.
5. smoke 의 `DIST_STAGING_URL=https://github.com/<dist_repo>/raw/<staging_sha>` 는 사용자 주소(`raw/main`)와 같은 경로를 커밋 sha 로 고정한 것이다
   (`raw/<브랜치>` 는 5분 캐시라 직전 바이트를 줄 수 있음).
6. `dist-latest` 는 latest 표시 뒤 `PATCH refs/heads/main`(`force=false`)로 main 을 `staging_sha` 로 fast-forward 한다. 그사이 main 이 다른 커밋으로
   옮겨졌으면 GitHub 이 거부해 잡이 실패한다. 더 높은 판이 이미 있으면(latest 표시를 건너뛰면) main 도 옮기지 않는다.
   fast-forward 거부로 실패하면 `dist-latest` 재실행으로는 풀리지 않는다. `dist-publish` 부터 다시 돌려 staging 을 새 main 기준으로 다시 만든다.
7. App 은 Contents 쓰기만 있으면 된다(`.github/` 아래는 쓰지 않으므로 Workflows 권한 불필요). main·staging 을 막는 룰셋이 있으면 App 을 우회 대상에 넣는다.

`dist-smoke.yml` 은 같은 단계를 단독 `workflow_dispatch`(입력 `dist_repo`·`tag`·`command`, 선택 `staging_sha`)로 돌려, 공개된 배포 Release 로 시험 배선을 미리 확인하는 용도다.
입력 `runner_linux`·`runner_windows` 는 필수다(GitHub 러너 기본값 없음). python-wheels 의 `dist-smoke` 잡과 단계를 같게 유지한다(중첩 호출은 `@v1` 고정이라 판이 어긋나서 python-wheels 는 인라인으로 둔다).

### 배포 순서

이 기능을 호출 쪽이 쓰려면 이 저장소에서 병합한 뒤 `v1` 이 옮겨지기를 기다려([판 올리기](#판-올리기)), 호출 쪽이 `@v1` 로 `dist_repo` 등을 준다.

### 복구

복사나 smoke 가 실패하면 재사용 워크플로 호출 전체가 실패해, 호출 쪽의 이미지 잡(`needs` 에 이 호출이 있는 것)은 건너뛴다.

1. 원인을 고친다(토큰 만료, 첨부 패턴 불일치 등).
2. 실패한 잡을 재실행한다(`release` 의 복사 단계는 `--clobber` 라 다시 돌려도 안전하다). 또는 로컬에서 같은 명령을 직접 실행한다.
   ```bash
   DIST_GH_TOKEN=<배포 저장소 쓰기 토큰> uv run --script scripts/publish_dist.py publish --source owner/X --dist owner/X-dist --tag vX.Y.Z --expect expect.txt
   ```
3. `dist_smoke` 를 쓰는 경우 로컬로 복사했다면 `publish_dist.py mark-latest --dist owner/X-dist --tag vX.Y.Z` 로 latest 를 올린다.
   `dist_branch_files` 를 쓰면 복사에 같은 `--branch-files` 를 주고, 나온 `staging_sha` 로 시험한 뒤 `mark-latest … --promote <staging_sha>` 로 main 을 옮긴다.
   `dist-latest` 잡이 일시적 오류(네트워크·토큰 발급)로 실패했으면 그 잡만 재실행해도 된다(latest 표시는 멱등이고 `staging_sha` 는 `dist-publish` 잡 출력으로 남아 있음).
   fast-forward 거부(그사이 main 이동)로 실패했으면 `dist-publish` 부터 재실행한다(staging 을 새 main 기준으로 다시 만듦).
4. 호출 워크플로의 이미지 잡을 재실행한다.

### scripts/publish_dist.py

표준 라이브러리 + `gh` CLI. 소스 쪽 호출은 `GH_TOKEN`(또는 `gh` 로그인), 배포 저장소 쪽은 `DIST_GH_TOKEN`(없으면 `GH_TOKEN`)을 쓴다.
결과는 stdout 한 줄 JSON, 종료 코드 0 성공·1 실패·2 사용법 오류.

```bash
# 복사(지난 판 backfill 도 같은 명령). --expect 는 패턴 파일 또는 패턴, 여러 번 가능
uv run --script scripts/publish_dist.py publish --source owner/X --dist owner/X-dist --tag v1.2.3 \
  --expect expect.txt [--latest auto|false] [--work <폴더>] [--branch-files <첨부>[=<브랜치 경로>]]...
# 가장 높은 정식판일 때만 latest 로 표시(아니면 아무것도 안 하고 성공). --promote 는 표시 뒤 main fast-forward(빈 값이면 생략)
uv run --script scripts/publish_dist.py mark-latest --dist owner/X-dist --tag v1.2.3 [--promote <staging_sha>]
```

- 정식판 태그(`vX.Y.Z`)만 받는다. 새 Release 는 draft 로 만들고 첨부를 모두 올린 뒤 공개한다. 이미 있으면 `--clobber` 로 덮어쓴다. `SHA256SUMS` 는 항상 마지막에 올린다.
- `SHA256SUMS` 는 `sha256sum` 출력과 같은 형식(`<해시64>  <파일명>`)이다. 읽을 때는 파일명 앞 `*` 도 허용한다(예시: `tests/data/SHA256SUMS.example`).
- Release 제목·노트는 고정 문구뿐이다(소스 노트·`--generate-notes` 는 비공개 커밋 제목이 샐 수 있어 쓰지 않음). 태그는 배포 저장소 기본 브랜치 기준이다.
- 첨부를 올린 뒤 공개(·latest 변경) 전에 검사한다. 첨부 이름이 expect 패턴(패턴마다 정확히 하나, 안 맞는 첨부 없음)과 `SHA256SUMS` 에 정확히 맞고, 줄 수가 첨부 수 − 1 이며, 첨부 크기가 로컬과 같은지 본다. 다르면 종료 코드 1 이고 draft 는 draft 로, 공개본은 latest 를 건드리지 않고 남는다.
- `--latest auto`(기본)는 가장 높은 정식판일 때만 latest, `false` 는 항상 latest 아님.
- `--branch-files` 는 `staging` 브랜치에 한 커밋으로 쓴다(위 "main 브랜치 파일"). 출력 JSON 의 `staging_sha` 는 쓴 커밋(main 과 같으면 main sha), 브랜치 첨부가 없거나 옛 판이면 빈 값.
- `mark-latest` 출력의 `promoted` 는 옮긴 main sha(안 옮겼으면 빈 값). fast-forward 가 아니면 종료 코드 1.

### scripts/create_dist_repo.py

```bash
uv run --script scripts/create_dist_repo.py --owner <owner> --name X [--visibility public|private] [--library] [--dry-run]
```

`<owner>/X-dist` 를 만들고(이미 있으면 건너뜀) `templates/dist/` 의 README·LICENSE(MIT)로 첫 커밋을 올리며 Issues·Wiki·Projects 를 끈다.
`--library` 는 설치 스크립트가 없는 라이브러리용(README 에 설치 절 대신 wheel·`SHA256SUMS` 받기 안내). `--dry-run` 은 `gh` 를 부르지 않고 계획만 출력한다.

## docker-image

| 입력 | 필수 | 기본 | 뜻 |
|---|---|---|---|
| `ref`·`version`·`label`·`channel` | 예 | | 고정 sha, 파이썬 판(`build-arg VERSION`), 공통 표기, `dev`/`release` |
| `image` | 예 | | 레지스트리 포함 소문자 이미지 이름 |
| `registry` | | `ghcr.io` | 로그인 주소 |
| `context`·`target` | | `.`·`runtime` | 빌드 컨텍스트·올릴 단계 |
| `test_target` | | 빈 값 | push 전 시험 단계(플랫폼마다) |
| `platforms` | | `linux/amd64` | `linux/amd64` · `linux/arm64` · 둘(쉼표 구분). 플랫폼마다 따로 load·비 root 확인·`verify_command`·`test_target` 을 돌고, 둘이면 push 는 `build-push-action` 한 번으로 매니페스트 목록을 만든다(같은 캐시·같은 wheel). arm64 는 러너 호스트에 binfmt(`qemu-user-static`)가 있어야 하며 시작할 때 buildx 플랫폼 목록으로 확인하고 없으면 이유와 함께 실패. 단일 플랫폼은 지금처럼 load 한 이미지를 `docker push` |
| `wheels_artifact_amd64`·`wheels_artifact_arm64` | | 빈 값 | 같은 워크플로 실행의 wheel 아티팩트 이름. 받아서 BuildKit named context `wheels` 로 넘긴다(아래 Dockerfile 계약) |
| `build_args` | | | 추가 build-arg(줄바꿈 KEY=VALUE) |
| `build_secret_id` | | `gh_token` | BuildKit secret 이름 |
| `verify_command` | | | push 전 검증 훅(`IMAGE_TAG`·`IMAGE_TAGS`·`IMAGE_PLATFORM`). 플랫폼마다 한 번씩 돌고, 플랫폼이 둘이면 태그에 `-amd64`·`-arm64` 접미사가 붙은 로컬 태그다 |
| `cache_registry` | | 빈 값(호출 저장소 변수 `BUILD_CACHE`) | buildx 캐시용 레지스트리 `host[:port]`(HTTP, 인증 없음). 빌드 잡 러너에서 `http://<주소>/v2/` 가 5초 안에 답하면 `type=registry,ref=<주소>/<저장소>:cache-<channel>,registry.insecure=true` 를 캐시로 쓰고, 아니면 `type=gha`. ref 는 소문자 |
| `push` | | `true` | `false` 면 빌드·검증만 하고 올리지 않음(로그인 생략). 동시성 그룹이 `push`/`check` 로 갈려 두 호출이 서로 기다리지 않음 |
| `skip_checks` | | `false` | `true` 면 `verify_command`·`test_target` 생략. 캐시 레지스트리를 실제로 쓸 때만 적용하고 gha 로 대체되면 검증을 그대로 돎. 플랫폼이 둘이면 적용될 때 load 빌드·비 root 확인도 건너뛰고 바로 push(단일 플랫폼은 load 한 이미지를 push 하므로 load 빌드는 항상 함) |
| `runner` | 예 | | 러너 라벨(GitHub 러너 기본값 없음) |
| `timeout_minutes` | | 60 | |

빠르게 내기: wheel 사슬과 병렬로 `push: false` 호출(`*-image-check`)이 빌드·검증하며 캐시를 채우고, wheel·check 성공 뒤 `push: true`·`skip_checks: true` 호출(`*-image`)이 같은 캐시로 다시 빌드해 올린다. 일회용 러너라 잡 사이에 빌드 결과를 못 넘겨 캐시 레지스트리가 필요하다.
캐시는 플랫폼마다 따로 쓴다(amd64 는 기존 ref `…:cache-<channel>`, arm64 는 `…:cache-<channel>-arm64`, gha 는 arm64 만 `scope=arm64`). 뒤 플랫폼 빌드가 앞 캐시를 덮지 않으므로, `skip_checks` push 가 두 캐시에서 읽어 검증한 결과 그대로 올린다.
**`skip_checks: true` push 호출은 앞 검사 호출과 빌드를 결정하는 입력이 모두 같아야 한다**: `ref`·`version`·`label`·`channel`·`image`·`context`·`target`·`build_args`·`platforms`·`wheels_artifact_*`(같은 실행의 같은 wheel). 하나라도 다르면 해당 층이 캐시에서 빠져 다시 빌드되고, 그 결과는 검증을 거치지 않은 이미지가 된다(예: push 호출만 다른 `build_args`·`label`). 캐시 ref 는 저장소·이미지·채널 단위라, 같은 채널에서 다른 판의 검사가 사이에 끼면 캐시가 그 판으로 덮일 수 있으므로 `needs` 로 검사→push 를 잇는다. `build_secret` 값은 캐시 키에 들어가지 않는다.
보안: 캐시 레지스트리는 인증이 없어 클러스터 안 누구나 캐시를 덮어쓸 수 있다. 호출 `release.yml` 은 push·dispatch 전용이라 포크 PR 경로가 없어야 한다(포크 PR 에서 이 워크플로를 부르지 말 것). `vars.BUILD_CACHE` 는 재사용 워크플로 안에서도 호출 저장소의 변수다.

secret: `build_secret`(선택, Dockerfile RUN 에만 노출), `registry_token`(기본 `github.token`). 태그: dev 는 `<label>`·`edge`, release 는 `v<version>`·`sha-<7자리>`, `latest` 는 없다.
호출 잡에 `packages: write` 가 있어야 한다. 출력은 없다.

**Dockerfile 의 wheel 계약**: `wheels_artifact_*` 를 주면 BuildKit named context `wheels` 가 `<임시 폴더>/docker-wheels` 를 가리키고, 그 안은
`amd64/*.whl`·`arm64/*.whl`(빌드하는 플랫폼만, 각 아티팩트의 wheel 파일이 그 폴더에 바로 놓임)이다. Dockerfile 은 `TARGETARCH` 로 자기 CPU 폴더만 고른다:

```dockerfile
FROM python:3.15-slim AS runtime
ARG TARGETARCH
RUN --mount=from=wheels,target=/wheels pip install /wheels/${TARGETARCH}/*.whl
```

`COPY --from=wheels ${TARGETARCH}/ /wheels/` 도 같다. `context`(소스 폴더)와 별개라 wheel 이 빌드 컨텍스트나 `.dockerignore` 에 영향을 주지 않는다.

## prune-dev

| 입력 | 기본 | 뜻 |
|---|---|---|
| `keep` | 5 | 종류별 남길 최근 개발판 수 |
| `dry_run` | `true` | 지울 목록만 출력(실제 삭제는 `false` 명시) |
| `image` | 빈 값 | 이미지 판도 정리할 때 `<레지스트리>/<소유자>/<이름>` |
| `image_from_config` | `false` | `true` 이고 `image` 가 빈 값이면 호출 저장소의 `.github/config/build.toml` 에서 읽음(거기에도 없으면 Release·태그만) |
| `owner_type` | `orgs` | 이미지 소유자 종류(`orgs`·`users`) |
| `runner` | 필수 | 러너 라벨(GitHub 러너 기본값 없음) |
| `workflows_ref` | `v1` | |

secret: `token`(선택, 기본 `github.token`). 호출 잡에 `contents: write`·`packages: write`. 출력은 없다(계획은 step summary).
가드: 개발판 이름(`vX.Y.Z.devN-g<sha>`, 구 `X.Y.Z.devN-g<sha>` 포함)만 후보, Release 는 `prerelease` 인 것만, 이미지 판은 태그에 정식 `vX.Y.Z`·`sha-*`·`edge` 가 하나라도 있거나 태그가 없으면 유지.
이미지 판 삭제에는 토큰이 그 패키지의 admin 권한(패키지 설정의 Actions access)을 가져야 한다.

## cut-release

| 입력 | 기본 | 뜻 |
|---|---|---|
| `dry_run` | `true` | 태그 없이 다음 판만 출력 |
| `branch` | `main` | 기준 브랜치 |
| `runner` | 필수 | 러너 라벨(GitHub 러너 기본값 없음) |
| `workflows_ref` | `v1` | |

| 출력 | 뜻 |
|---|---|
| `tag` | `vX.Y.Z` |
| `version` | `X.Y.Z` |
| `sha` | 태그를 단 고정 커밋 |

HEAD 가 이미 정식 태그면 오류. 호출 쪽은 이 출력을 `python-wheels`·`docker-image` 의 `ref`·`version`·`release_tag`/`label`·`channel: release` 로 넘겨 같은 실행 안에서 빌드를 잇고, `dry_run` 이면 빌드 잡을 `if:` 로 건너뛴다(`GITHUB_TOKEN` 으로 만든 태그는 다른 워크플로를 띄우지 않음).

## pr-title

입력 `title`(기본: 호출 쪽 PR 제목), `runner`(필수, GitHub 러너 기본값 없음). 출력 없음. 제목이 Conventional Commits 가 아니거나 100자를 넘으면 실패한다.

## rust-ci

Rust 저장소의 PR 검사와 자동 병합(`prepare` → `plan` → `check` → `merge`). `pr_number` 를 비워 수동 실행하면 검사만(`plan` → `check`) 돈다.
`python-ci` 와 같은 보안 경계로, PR 코드는 `contents: read` 권한의 `check` 잡에서만 돌고 병합용 App 토큰은 `merge` 잡에서만 발급한다.

검사: `cargo fetch --locked` → `cargo fmt --all -- --check` → `cargo clippy --all-targets -- -D warnings` → `cargo test`(`test.toml` 의 `skip_args`·`extra_args`·`features` 적용) → `cargo build --release`.

| 입력 | 기본 | 뜻 |
|---|---|---|
| `pr_number` | `''` | 검사·자동 병합할 PR 번호(빈 값이면 작업 브랜치 검사만 실행) |
| `attempt` | `'0'` | 재검사 시도 횟수 |
| `dispatch_workflow` | `pr.yml` | 재검사 시 `workflow_dispatch` 로 부를 호출 저장소 워크플로 파일 이름 |
| `private_git_deps` | `''` | 같은 조직의 비공개 git 의존 저장소 이름(쉼표 구분, 예 `e4-common`). `dist_app` 시크릿으로 읽기 전용 단기 토큰을 발급해 `git_mirror.py` 로 미러링 |
| `cargo_build_jobs` | `''` | 동시 컴파일 작업 수(`CARGO_BUILD_JOBS`, 빈 값이면 Cargo 기본값) |
| `workflows_ref` | `v2` | 보조 스크립트·액션을 받을 ref(호출 쪽 `@` 값과 같게) |

| secret | 뜻 |
|---|---|
| `dist_app_id`·`dist_app_private_key` | 병합용(및 `private_git_deps` 읽기용) GitHub App. PR 자동 병합에 필수 |
| `git_credentials` | 비공개 git 의존 읽기 토큰(선택, `<소유자/저장소>=<토큰>` 줄 목록) |

호출 잡 권한: `contents: read`, `pull-requests: write`, `issues: write`, `statuses: write`, `actions: write`.

## rust-release

Rust 앱의 개발판·정식판 릴리스(CD). 호출 저장소에는 짧은 호출 파일과 `.github/config/{build,test,release}.toml`(`lang = "rust"`)만 둔다.

- 기본 브랜치 push: 개발판 Release(`vX.Y.Z.devN-g<sha7>`)·이미지(`<label>`, `edge`)·개발판 정리.
- 수동 실행(`dry_run=false`, 기본 브랜치): 동일 커밋의 개발판 아카이브·이미지를 확인해 재빌드 없이 승격(`rust_reuse_check.py`). 개발판이 없으면 즉시 실패(`force_full_build=true` 또는 태그 push 로 전체 빌드).
- Cargo 판 주입: `rust_version.py` 가 dev(`X.Y.Z.devN-g<sha7>`) → `X.Y.Z-dev.N+g<sha7>`, release(`vX.Y.Z`) → `X.Y.Z` 로 바꿔 `Cargo.toml` 의 `[workspace.package]` 또는 `[package]` 절 `version` 을 빌드 전에 동기화한다. 승격 시에는 검증된 개발판 바이너리·이미지 digest 를 그대로 재사용해 재빌드하지 않는다(정확한 `X.Y.Z` 바이너리 문자열이 필요하면 `force_full_build=true` 또는 태그 push 사용).
- Linux 빌드: `cargo-zigbuild` 로 `x86_64-unknown-linux-gnu.2.28`·`aarch64-unknown-linux-gnu.2.28` 빌드.
- Windows 빌드: `windows_runner` 러너에서 `x86_64-pc-windows-msvc` 빌드.
- 보안·역공학 방어 게이트: `CARGO_PROFILE_RELEASE_STRIP=symbols`·`LTO=thin`·`CODEGEN_UNITS=1`·`PANIC=abort`·`DEBUG=0`·`--remap-path-prefix` 강제 뒤 `scripts/rust_artifact_check.py` 로 디버그 섹션(`.debug_*`·`.zdebug_*`·CodeView/PDB)·정적 심볼(`.symtab`·COFF 심볼)·로컬 빌드 경로(`/home/`·`C:\Users\`·`_work`) 잔존을 검사한다.
- 아카이브·첨부: `<binary>-<tag>-linux-x86_64.tar.gz`, `<binary>-<tag>-linux-arm64.tar.gz`, `<binary>-<tag>-windows-x86_64.zip` + `assets` 훅 출력 파일 + `SHA256SUMS`.
- 멀티아키텍처 이미지(`build.toml` 에 `image` 있을 때): 미리 빌드한 `amd64`·`arm64` 바이너리를 BuildKit named context `bins`(`amd64/<binary>`, `arm64/<binary>`)로 넘기고 비 root(`UID 10001`) 및 `image_check` 검증 뒤 `ghcr.io` 로 푸시한다.
- 공개 배포(`release.toml` 에 `public_repo` 있을 때): `python-release` 와 같은 격리 구조(`dist-publish` → `dist-smoke` → `dist-latest`)로 복사한다.

| 입력 | 기본 | 뜻 |
|---|---|---|
| `dry_run` | `true` | 수동 실행에서 `true` 면 판·설정만 확인하고 올리지 않음 |
| `force_full_build` | `false` | `true` 면 `main` 수동 실행에서도 승격 대신 전체 빌드 |
| `private_git_deps` | `''` | 같은 조직의 비공개 git 의존 저장소 이름(쉼표 구분) |
| `cargo_build_jobs` | `''` | 동시 컴파일 작업 수(`CARGO_BUILD_JOBS`) |
| `workflows_ref` | `v2` | 보조 스크립트를 받을 ref(호출 쪽 `@` 값과 같게) |

| secret | 뜻 |
|---|---|
| `dist_app_id`·`dist_app_private_key` | 공개 배포 저장소 쓰기(`public_repo`) 및 `private_git_deps` 읽기용 GitHub App |
| `git_credentials` | 비공개 git 의존 읽기 토큰(선택) |

호출 잡 권한: `contents: write`, `packages: write`, `actions: read`.

### Rust 설정 파일(`.github/config/`, `lang = "rust"`)

| 파일 | 항목 | 기본 | 뜻 |
|---|---|---|---|
| build | `lang` | `"python"` | Rust 는 `"rust"` 지정 필수(생략 시 기존 Python 동작 100% 유지) |
| build | `binary` | 필수 | 빌드·아카이브에 쓸 실행 바이너리 이름(`Cargo.toml` `--bin`) |
| build | `package` | 없음 | 워크스페이스 내 대상 패키지 이름(`-p <package>`) |
| build | `features` | `[]` | 기본 빌드 Cargo features 목록 |
| build | `target_arch` | `["x86_64", "aarch64"]` | Linux 타깃 CPU 목록(`x86_64` 필수, `aarch64` 선택). `platforms` 와 함께 적으면 일치해야 함 |
| build | `platforms` | 셋 다 | `windows`·`linux-x86_64`(필수)·`linux-arm64` |
| build | `windows_runner` | `windows` | Windows 러너 역할(`windows`·`windows-low`·`windows-medium`·`windows-large`·`windows-xlarge`) |
| build | `prepare` | 없음 | `test-linux` 에서 `smoke` 전 실행할 bash 스크립트 |
| build | `image` | 없음 | `ghcr.io/<소유자>/<이름>` |
| test | `skip_args` | `[]` | `cargo test ... -- <skip_args>` 뒤에 붙일 인자 목록(예 `["--skip", "live_cam"]`) |
| test | `extra_args` | `[]` | `cargo test <extra_args>` 앞에 붙일 추가 인자 목록(예 `["--test-threads=1"]`) |
| test | `features` | `build.features` 상속 | `cargo test` 전용 features(빈 배열 `[]` 로 비활성화 가능) |
| test | `smoke`·`install_check`·`image_check` | 없음 | bash 검증 훅(`BIN_PATH`·`BIN_DIR`·`ALL_BINS_DIR`·`RELEASE_TAG`) |
| release | `assets`·`notes`·`offline_bundle`·`public_repo`·`public_files`·`public_main_files`·`public_check` | Python 과 동일 | 첨부 훅(`BINS_DIR`·`ASSET_DIR`·`RELEASE_TAG`·`TAG`·`CHANNEL`·`SHA`·`GH_TOKEN`) 및 공개 배포 설정 |

**Dockerfile 의 `bins` 계약**: `build-contexts: bins=...` 는 `amd64/<binary>`·`arm64/<binary>` 구조를 가진다:

```dockerfile
FROM debian:bookworm-slim AS runtime
ARG TARGETARCH
ARG BINARY=my-app
COPY --from=bins --chmod=0755 ${TARGETARCH}/${BINARY} /usr/local/bin/${BINARY}
USER 10001:10001
```

## 개발

```bash
uv run --with pytest pytest tests -q
uv run --no-project --with actionlint-py --with shellcheck-py actionlint
```

### 판 올리기

main 에 병합하면 비공개 시험 저장소의 `ship-v1` 이 후보 커밋으로 개발판·정식판을 실제로 내 보고, 통과하면 `vX.Y.Z` 주석 태그를 달고
이동 태그 `v1` 을 옮긴다. 실패하거나 주 판이 오르는 변경이면 `v1` 은 그대로다. 후보 태그 `next` 는 시험용이라 호출 쪽에서 쓰지 않는다.
순서 그림은 [docs/diagrams/sequence/ship-v1.md](docs/diagrams/sequence/ship-v1.md) 에 있다.
