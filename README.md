# E4-Actions/workflows

판 계산·wheel 빌드·컨테이너 이미지 빌드·개발판 보관 정리를 하는 재사용 워크플로 모음(공개 저장소라 다른 조직에서도 부른다).
호출 쪽은 `@v1`(이동 태그)을 쓴다. 개인 인프라 값(러너 라벨, 레지스트리, 토큰 이름)은 코드에 없고 모두 입력·secret 이다.

## 판·브랜치 규칙

- 브랜치는 main 하나와 짧은 작업 브랜치(squash 병합, PR 제목은 Conventional Commits). 정식판은 main 커밋에 `vX.Y.Z` 주석 태그.
- 기준 태그는 정식 `vX.Y.Z` 만(이동 태그 `v1`·`-rc` 제외). 다음 판은 기준 태그 뒤 커밋으로 계산한다.
  - `!`·`BREAKING CHANGE` → 0.x 는 minor, 1.0 뒤는 major / `feat` → minor / 그 밖(fix·chore·docs·ci 포함) → patch.
  - 태그가 없으면 0.1.0.
- 개발판 표기: 공통 `0.2.0.dev15-ge56f1a2`(dev 번호 = 기준 태그 뒤 커밋 수), 파이썬 판 `0.2.0.dev15`(PEP 440 은 `-g<sha>` 를 거부), 정식 `0.2.0`.
- 호출 쪽 워크플로 안에서 이 저장소 파일을 `uses: ./` 로 부를 수 없으므로, 보조 스크립트가 필요한 재사용 워크플로
  (`prune-dev`·`cut-release`)는 `workflows_ref` 입력(기본 `v1`)으로 이 저장소를 `.workflows/` 에 받는다. 호출 쪽 `@` 값과 같게 맞춘다.
- 재사용 워크플로의 `GITHUB_TOKEN` 권한은 호출 잡의 `permissions` 가 상한이다(낮출 수만 있음). 호출 쪽이 필요한 권한을 명시한다.

## 구성

| 경로 | 역할 |
|---|---|
| `actions/version/` | composite action + `version.py`(표준 라이브러리만). 커밋 기록으로 다음 판 계산 |
| `.github/workflows/python-wheels.yml` | Cython wheel(Windows·manylinux) 빌드·설치본 시험·Release 첨부 |
| `.github/workflows/docker-image.yml` | 이미지 빌드·검증·push |
| `.github/workflows/prune-dev.yml` | 개발판 Release·태그·이미지 판을 최근 `keep` 개만 남기고 정리 |
| `.github/workflows/cut-release.yml` | 수동 실행 입구: 정식 태그 생성 |
| `.github/workflows/pr-title.yml` | PR 제목 Conventional Commits 검사 |
| `.github/workflows/ci.yml` | 이 저장소의 자체 CI |
| `scripts/prune_plan.py` | 지울 개발판 목록 계산(삭제 가드) |
| `scripts/artifact_check.py` | 컴파일 배포 산출물(설치본 폴더·wheel 폴더) 검사 CLI |
| `tests/` | 위 스크립트의 pytest |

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

## python-wheels

`ref`·`version`·`channel`·`release_tag` 로만 판을 정한다(`github.ref` 로 추정하지 않음). build 에 `SETUPTOOLS_SCM_PRETEND_VERSION=<version>` 을 강제한다.
빌드 스크립트 규약: `uv run --script <build_script> --out <폴더>` 가 wheel 을 만든다.

| 입력 | 필수 | 기본 | 뜻 |
|---|---|---|---|
| `ref` | 예 | | 빌드할 커밋 sha(40자) |
| `version` | 예 | | 파이썬 판(dev `X.Y.Z.devN`, release `X.Y.Z`) |
| `channel` | 예 | | `dev`(프리릴리스) 또는 `release` |
| `release_tag` | 예 | | dev `X.Y.Z.devN-g<sha7>`, release `vX.Y.Z` |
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
| `runner_linux`·`runner_windows` | | `ubuntu-latest`·`windows-latest` | 러너 라벨 |
| `linux_container`·`linux_python_dir`·`linux_platform_tag` | | manylinux_2_28 | Linux 빌드 컨테이너 |
| `release_python_version` | | `3.12` | Release 잡 파이썬 |
| `build_timeout_minutes`·`test_timeout_minutes` | | 30·25 | 잡 제한 시간 |

secret: `private_token`(선택) → 훅의 `GH_TOKEN`. 훅 환경 변수: `VENV_PY`·`VENV_BIN`·`ALL_WHEELS_DIR`·`RELEASE_TAG`(시험 잡), `RELEASE_TAG`·`WHEELS_DIR`·`ASSET_DIR`(Release 잡).
출력은 없다(산출물은 Release 첨부와 `wheels-<OS>` artifact). Release 잡은 `contents: write` 를 쓰므로 호출 쪽에서 허용해야 한다.

## docker-image

| 입력 | 필수 | 기본 | 뜻 |
|---|---|---|---|
| `ref`·`version`·`label`·`channel` | 예 | | 고정 sha, 파이썬 판(`build-arg VERSION`), 공통 표기, `dev`/`release` |
| `image` | 예 | | 레지스트리 포함 소문자 이미지 이름 |
| `registry` | | `ghcr.io` | 로그인 주소 |
| `context`·`target` | | `.`·`runtime` | 빌드 컨텍스트·올릴 단계 |
| `test_target` | | 빈 값 | push 전 시험 단계 |
| `build_args` | | | 추가 build-arg(줄바꿈 KEY=VALUE) |
| `build_secret_id` | | `gh_token` | BuildKit secret 이름 |
| `verify_command` | | | push 전 검증 훅(`IMAGE_TAG`·`IMAGE_TAGS`) |
| `runner`·`timeout_minutes` | | `ubuntu-latest`·60 | |

secret: `build_secret`(선택, Dockerfile RUN 에만 노출), `registry_token`(기본 `github.token`). 태그: dev 는 `<label>`·`edge`, release 는 `v<version>`·`sha-<7자리>`, `latest` 는 없다.
호출 잡에 `packages: write` 가 있어야 한다. 출력은 없다.

## prune-dev

| 입력 | 기본 | 뜻 |
|---|---|---|
| `keep` | 5 | 종류별 남길 최근 개발판 수 |
| `dry_run` | `true` | 지울 목록만 출력(실제 삭제는 `false` 명시) |
| `image` | 빈 값 | 이미지 판도 정리할 때 `<레지스트리>/<소유자>/<이름>` |
| `owner_type` | `orgs` | 이미지 소유자 종류(`orgs`·`users`) |
| `runner`·`workflows_ref` | `ubuntu-latest`·`v1` | |

secret: `token`(선택, 기본 `github.token`). 호출 잡에 `contents: write`·`packages: write`. 출력은 없다(계획은 step summary).
가드: 개발판 이름만 후보, Release 는 `prerelease` 인 것만, 이미지 판은 태그에 `v*`·`sha-*`·`edge` 가 하나라도 있거나 태그가 없으면 유지.
이미지 판 삭제에는 토큰이 그 패키지의 admin 권한(패키지 설정의 Actions access)을 가져야 한다.

## cut-release

| 입력 | 기본 | 뜻 |
|---|---|---|
| `dry_run` | `true` | 태그 없이 다음 판만 출력 |
| `branch` | `main` | 기준 브랜치 |
| `runner`·`workflows_ref` | `ubuntu-latest`·`v1` | |

| 출력 | 뜻 |
|---|---|
| `tag` | `vX.Y.Z` |
| `version` | `X.Y.Z` |
| `sha` | 태그를 단 고정 커밋 |

HEAD 가 이미 정식 태그면 오류. 호출 쪽은 이 출력을 `python-wheels`·`docker-image` 의 `ref`·`version`·`release_tag`/`label`·`channel: release` 로 넘겨 같은 실행 안에서 빌드를 잇고, `dry_run` 이면 빌드 잡을 `if:` 로 건너뛴다(`GITHUB_TOKEN` 으로 만든 태그는 다른 워크플로를 띄우지 않음).

## pr-title

입력 `title`(기본: 호출 쪽 PR 제목), `runner`. 출력 없음. 제목이 Conventional Commits 가 아니거나 100자를 넘으면 실패한다.

## 개발

```bash
uv run --with pytest pytest tests -q
uv run --no-project --with actionlint-py --with shellcheck-py actionlint
```

판은 `vX.Y.Z` 주석 태그를 달고 이동 태그 `v1` 을 옮긴다.
