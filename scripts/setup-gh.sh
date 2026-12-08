#!/usr/bin/env bash
# gh CLI 가 PATH 에 없으면 GitHub 공식 릴리스 tarball 을 받아 $RUNNER_TEMP/gh/bin 에 풀고 $GITHUB_PATH 에 더한다.
# 있으면 아무것도 하지 않는다(GitHub 호스팅 러너). sudo·apt 를 쓰지 않는다. Linux x64·arm64 만 지원한다.
# 판은 고정하고 sha256 을 상수와 대조한다(공급망 보호). 판을 올릴 때는 공식 gh_<판>_checksums.txt 의 값으로 바꾼다.
# 시험용 덮어쓰기: SETUP_GH_VERSION, SETUP_GH_BASE_URL, SETUP_GH_SHA256(대조 해시), SETUP_GH_ARCH(amd64|arm64)
set -eu

if command -v gh >/dev/null 2>&1; then
  echo "gh 있음: $(command -v gh) (설치 생략)"
  exit 0
fi

os=$(uname -s)
if [ "$os" != Linux ]; then
  echo "::error title=setup-gh::gh 가 없고 이 러너($os)에서는 설치를 지원하지 않는다. gh 가 있는 러너를 쓰거나 Linux 러너를 쓴다" >&2
  exit 1
fi

version=${SETUP_GH_VERSION:-2.106.1}
base=${SETUP_GH_BASE_URL:-https://github.com/cli/cli/releases/download/v$version}
arch=${SETUP_GH_ARCH:-}
if [ -z "$arch" ]; then
  case "$(uname -m)" in
    x86_64 | amd64) arch=amd64 ;;
    aarch64 | arm64) arch=arm64 ;;
    *) echo "::error title=setup-gh::지원하지 않는 CPU: $(uname -m) (x86_64·aarch64 만)" >&2; exit 1 ;;
  esac
fi
case "$arch" in
  amd64) want=1bbab1a7006c882dcfb729ea48dd592958b0a681b38da26692018f941955266d ;;
  arm64) want=b661012cb007e5bb27ddc95946c1a4280d266f93af0c99cae7623b7480b72024 ;;
  *) echo "::error title=setup-gh::지원하지 않는 arch: $arch" >&2; exit 1 ;;
esac
want=${SETUP_GH_SHA256:-$want}

name="gh_${version}_linux_${arch}"
root=${RUNNER_TEMP:-${TMPDIR:-/tmp}}
work=$(mktemp -d "$root/setup-gh.XXXXXX")
trap 'rm -rf "$work"' EXIT

ok=
for attempt in 1 2 3; do
  if curl --fail --silent --show-error --location --connect-timeout 10 --max-time 120 --output "$work/$name.tar.gz" "$base/$name.tar.gz"; then
    ok=1
    break
  fi
  echo "gh 내려받기 실패(시도 $attempt/3)" >&2
  sleep "$attempt"
done
[ -n "$ok" ] || { echo "::error title=setup-gh::gh $version 을 받지 못했다: $base/$name.tar.gz" >&2; exit 1; }

got=$(sha256sum "$work/$name.tar.gz" | cut -d' ' -f1)
if [ "$got" != "$want" ]; then
  echo "::error title=setup-gh::sha256 불일치: 기대 $want, 실제 $got" >&2
  exit 1
fi

dest="$root/gh"
mkdir -p "$dest"
tar -xzf "$work/$name.tar.gz" -C "$work"
rm -rf "${dest:?}/bin"
mkdir -p "$dest/bin"
cp "$work/$name/bin/gh" "$dest/bin/gh"
chmod +x "$dest/bin/gh"
if [ -n "${GITHUB_PATH:-}" ]; then
  echo "$dest/bin" >> "$GITHUB_PATH"
fi
echo "gh $version 설치: $dest/bin/gh (sha256 확인)"
