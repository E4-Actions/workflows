#!/usr/bin/env python3
"""비공개 git 의존을 토큰으로 미리 받아 로컬 사본(bare)으로 만들고, 그 사본을 쓰게 하는 git 설정 파일을 낸다.

의존성 설치는 sdist·git 의존의 빌드 코드를 실행하므로 토큰이 보이면 안 된다. 토큰은 이 스크립트가 띄운 `git clone` 의
환경 변수에만 있고, 설치 단계는 `GIT_CONFIG_GLOBAL=<dest>/gitconfig` 만 받아 토큰 없이 같은 주소를 로컬 사본에서 읽는다.

- 입력: 환경 변수 GIT_CREDENTIALS. 줄마다 `<소유자/저장소>=<토큰>`(빈 줄 무시). 비어 있으면 빈 설정 파일만 만든다.
- 저장소 이름은 `pyproject.toml`·`uv.lock` 에 적힌 주소와 대소문자까지 같아야 한다.
- 토큰은 받은 즉시 `::add-mask::` 로 가리고, 오류 문구에는 저장소 이름만 쓴다.

예: GIT_CREDENTIALS='o/dep=<토큰>' python3 git_mirror.py --dest "$RUNNER_TEMP/git-mirrors"
종료 코드: 0 성공, 1 형식 오류·받기 실패. 표준 라이브러리만 쓴다.
"""

from __future__ import annotations

import argparse
import base64
import os
import re
import subprocess
import sys
from pathlib import Path

NAME = r"[A-Za-z0-9][A-Za-z0-9._-]*"
REPO_RE = re.compile(rf"{NAME}/{NAME}")
CLONE_TIMEOUT = 300


class MirrorError(Exception):
    """사용자가 고칠 수 있는 오류(토큰 값을 담지 않음)."""


def parse_credentials(text: str) -> dict[str, str]:
    """`<소유자/저장소>=<토큰>` 줄 → {저장소: 토큰}."""
    found: dict[str, str] = {}
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        repo, sep, token = (part.strip() for part in line.partition("="))
        if not sep or not REPO_RE.fullmatch(repo):
            raise MirrorError(f"git_credentials {number}번째 줄이 `<소유자/저장소>=<토큰>` 형식이 아님")
        if not token or re.search(r"\s", token):
            raise MirrorError(f"git_credentials 의 {repo} 토큰이 비었거나 공백이 있음(호출 저장소의 secret 확인)")
        if repo in found:
            raise MirrorError(f"git_credentials 에 {repo} 가 두 번 있음")
        found[repo] = token
    return found


def basic(token: str) -> str:
    return base64.b64encode(f"x-access-token:{token}".encode()).decode()


def clone(repo: str, token: str, target: Path, server: str) -> None:
    """토큰을 이 git 프로세스의 환경 변수로만 넘겨 bare 로 받는다."""
    env = os.environ | {
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": f"http.{server}/.extraheader",
        "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic(token)}",
    }
    env.pop("GIT_CREDENTIALS", None)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        done = subprocess.run(
            ["git", "clone", "--quiet", "--bare", f"{server}/{repo}", str(target)],
            env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=CLONE_TIMEOUT, check=False,
        )
    except subprocess.TimeoutExpired:
        raise MirrorError(f"{repo} 받기 실패: {CLONE_TIMEOUT}초 초과") from None
    if done.returncode != 0:
        detail = done.stderr.replace(token, "***").replace(basic(token), "***").strip()[-300:]
        raise MirrorError(f"{repo} 받기 실패(토큰의 저장소·Contents 읽기 권한 확인): {detail}")
    # uv 는 잠금 파일의 커밋을 바로 요청한다. GitHub 처럼 브랜치 끝이 아닌 커밋도 내준다
    subprocess.run(["git", "-C", str(target), "config", "uploadpack.allowAnySHA1InWant", "true"], check=True, timeout=30)


def mirror(credentials: dict[str, str], dest: Path, server: str) -> Path:
    """사본을 모두 만들고 설정 파일 경로를 돌려준다."""
    dest.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    # 저장소가 한두 개라 차례로 받는다
    for repo, token in credentials.items():
        target = dest.resolve() / f"{repo}.git"
        clone(repo, token, target, server)
        # 긴 쪽이 먼저 맞으므로 `.git` 이 붙은 주소도 같은 사본을 가리킨다
        lines += [f'[url "{target.as_uri()}"]', f"\tinsteadOf = {server}/{repo}", f"\tinsteadOf = {server}/{repo}.git"]
        print(f"받음: {repo}", file=sys.stderr)
    config = dest / "gitconfig"
    config.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    return config


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dest", type=Path, required=True, help="사본과 gitconfig 를 둘 폴더")
    parser.add_argument("--server", default="https://github.com", help="git 서버 주소(기본 https://github.com)")
    args = parser.parse_args(argv)
    try:
        credentials = parse_credentials(os.environ.get("GIT_CREDENTIALS", ""))
        for token in credentials.values():
            print(f"::add-mask::{token}")
            print(f"::add-mask::{basic(token)}", flush=True)
        mirror(credentials, args.dest, args.server.rstrip("/"))
    except MirrorError as exc:
        print(f"::error title=git-credentials::{exc}", file=sys.stderr)
        return 1
    return 0


def _utf8_streams() -> None:
    """표준 스트림 UTF-8 고정(한글 Windows cp949 의 글자 깨짐 방지)."""
    os.environ["PYTHONIOENCODING"] = "utf-8"
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


if __name__ == "__main__":
    _utf8_streams()
    sys.exit(main())
