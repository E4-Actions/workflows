#!/usr/bin/env bash
# linux/arm64 컨테이너 안에서 설치본 wheel 을 시험한다(python-wheels.yml 의 test-arm64 잡이 docker run 으로 부른다).
# x86_64 러너에서 JS 액션(checkout 등)은 호스트에서 돌고 이 스크립트만 컨테이너 안에서 돈다.
# 호스트의 test 잡과 같은 순서·같은 환경 변수(VENV_PY·VENV_BIN·ALL_WHEELS_DIR·RELEASE_TAG·RUNNER_OS·GITHUB_WORKSPACE)로
# pre_build → 설치 → 확장 모듈 확인 → pytest → smoke → post_install 을 돈다.
# QUICK_TEST=true 면 pytest·post_install 대신 설치본의 판이 VERSION 과 같은지 확인한다(시험한 wheel 의 판 번호만 바꿨을 때).
# 입력(환경 변수): PY_DIR UV_VERSION PACKAGES INSTALL_ARGS MARKERS EXTRA_FILES PRE_BUILD SMOKE_COMMAND POST_INSTALL QUICK_TEST VERSION HOST_UID HOST_GID
set -euo pipefail

: "${PY_DIR:?컨테이너 안 파이썬 폴더(linux_python_dir)}"
: "${UV_VERSION:?}"
cd "${GITHUB_WORKSPACE:-/work}"

# 컨테이너는 root 로 돈다: 끝날 때 작업 폴더 소유를 호스트 사용자로 돌려 러너가 정리할 수 있게 한다
if [ -n "${HOST_UID:-}" ]; then
  trap 'chown -R "$HOST_UID:${HOST_GID:-$HOST_UID}" "$PWD" 2>/dev/null || true' EXIT
fi

export RUNNER_OS=Linux RUNNER_ARCH=ARM64
# 호스트 러너의 RUNNER_TEMP 는 컨테이너에 없는 경로라 안에서 새로 만든다(훅이 호스트 test 잡처럼 쓴다)
RUNNER_TEMP=$(mktemp -d)
export RUNNER_TEMP
"$PY_DIR/bin/python" -m pip install --quiet --root-user-action=ignore "uv==$UV_VERSION"
export PATH="$PY_DIR/bin:$PATH"
uname -m

if [ -n "${PRE_BUILD:-}" ]; then bash -c "$PRE_BUILD"; fi

ls wheels
# 내려받기 금지는 호스트 test 잡처럼 설치 단계에만 건다(훅이 부르는 설치 스크립트는 관리형 파이썬을 직접 받는다)
export UV_PYTHON_DOWNLOADS=never
uv venv --python "$PY_DIR/bin/python" .venv-test
export VENV_BIN=.venv-test/bin VENV_PY=.venv-test/bin/python
# shellcheck disable=SC2086
uv pip install --python "$VENV_PY" ${INSTALL_ARGS:-} wheels/*.whl
if [ "${QUICK_TEST:-false}" != true ]; then
  uv export --frozen --only-dev --no-emit-project --no-hashes -q -o dev-requirements.txt
  uv pip install --python "$VENV_PY" -r dev-requirements.txt
fi
unset UV_PYTHON_DOWNLOADS

if [ "${QUICK_TEST:-false}" = true ]; then
  "$VENV_PY" - <<'PY'
import importlib.metadata as metadata
import os
import pathlib

version = os.environ["VERSION"]
names = [p.name.split("-")[0] for p in pathlib.Path("wheels").glob(f"*-{version}-*.whl")]
got = {name: metadata.version(name) for name in names}
assert got and set(got.values()) == {version}, (version, got)
print("installed", got)
PY
fi

"$VENV_PY" - <<'PY'
import importlib
import importlib.machinery as machinery
import os
import pkgutil

ext = tuple(machinery.EXTENSION_SUFFIXES)
mods = []
for name in os.environ["PACKAGES"].split():
    pkg = importlib.import_module(name)
    mods.append(pkg)
    for info in pkgutil.iter_modules(pkg.__path__):
        mods.append(importlib.import_module(f"{name}.{info.name}"))
bad = [m.__name__ for m in mods if not m.__file__.endswith(ext)]
assert not bad, bad
print("확장 모듈", len(mods))
PY

# 설치본 대상 시험: 소스 폴더(src)가 import 경로에 끼지 않게 tests 만 옮겨 실행
if [ "${QUICK_TEST:-false}" != true ]; then
  dest=/installed-tests
  mkdir -p "$dest"
  cp -r tests pyproject.toml "$dest"/
  for f in ${EXTRA_FILES:-}; do cp --parents "$f" "$dest"/; done
  (
    cd "$dest"
    if [ -n "${MARKERS:-}" ]; then
      "$GITHUB_WORKSPACE/$VENV_PY" -m pytest -q -p no:cacheprovider -m "$MARKERS" tests
    else
      "$GITHUB_WORKSPACE/$VENV_PY" -m pytest -q -p no:cacheprovider tests
    fi
  )
fi

if [ -n "${SMOKE_COMMAND:-}" ]; then bash -c "$SMOKE_COMMAND"; fi
if [ -n "${POST_INSTALL:-}" ] && [ "${QUICK_TEST:-false}" != true ]; then bash -c "$POST_INSTALL"; fi
