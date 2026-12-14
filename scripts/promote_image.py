#!/usr/bin/env python3
"""개발판 이미지 위에 한 계층만 더해 판 번호를 정식판으로 바꾼다(다시 빌드하지 않음).

- `build`: 플랫폼마다 digest 로 고정한 개발판 이미지에서 `promote_wheel.py installed` 를 돌린 계층을 더하고
  판 라벨을 바꿔 태그 없이(digest 로만) 올린 뒤, 올라간 것을 다시 받아 확인함.
  확인: 원래 계층이 그대로이고 하나만 늘었는지, 판 라벨 외의 실행 설정이 같은지, root 가 아닌지, `--verify` 훅.
  원본 이미지가 그사이 지워졌으면 실패가 아니라 `gone=true`(전체 빌드로 진행).
- `tag`: 확인한 digest 들을 태그 하나의 매니페스트 목록으로 묶음. Release 까지 끝난 뒤에만 부름.

docker·buildx 와 레지스트리 로그인 필요. 훅 환경 변수: IMAGE_TAG·IMAGE_TAGS·IMAGE_PLATFORM·VERSION(인자 `$IMAGE_TAG` `$VERSION`).
예: python3 promote_image.py build --image ghcr.io/o/app --sources '{"linux/amd64":"sha256:..."}' --dist my_app \\
      --from 0.3.1.dev1 --to 0.3.1 --verify 'bash scripts/ci_verify_image.sh'
    python3 promote_image.py tag --image ghcr.io/o/app --digests '{"linux/amd64":"sha256:..."}' --tag v0.3.1 --tag sha-abc1234
종료 코드: 0 성공, 1 실패, 2 사용법 오류.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

VERSION_LABEL = "org.opencontainers.image.version"
DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}")
PLATFORM_RE = re.compile(r"linux/(amd64|arm64)")
VERSION_RE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(\.dev[0-9]+)?")
USER_RE = re.compile(r"[A-Za-z0-9_.-]*(:[A-Za-z0-9_.-]+)?")
GONE_RE = re.compile(r"manifest unknown|not found|no such manifest", re.IGNORECASE)
# 판 라벨 말고는 그대로여야 하는 실행 설정
RUN_FIELDS = (
    "Cmd", "Entrypoint", "Env", "ExposedPorts", "Healthcheck", "OnBuild", "Shell", "StopSignal", "User", "Volumes", "WorkingDir",
)
SCRIPT = Path(__file__).resolve().parent / "promote_wheel.py"

Runner = Callable[..., str]


class ImageError(Exception):
    """이미지 처리 실패."""


class SourceGone(Exception):
    """개발판 이미지가 지워짐."""


def run_command(args: list[str], *, env: dict[str, str] | None = None) -> str:
    """외부 명령의 stdout. 진행 출력(stderr)은 실패 때만 로그에 남김."""
    try:
        done = subprocess.run(
            args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1200, check=False,
            env=None if env is None else os.environ | env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ImageError(f"{args[0]} 실행 실패: {exc}") from exc
    if done.returncode != 0:
        raise ImageError(f"{' '.join(args[:3])} 실패(종료 코드 {done.returncode}):\n{done.stdout[-4000:]}{done.stderr[-4000:]}")
    return done.stdout


def dockerfile(source: str, dist: str, old: str, new: str, user: str) -> str:
    """한 계층만 더하는 Dockerfile. 스크립트는 묶어 올리기만 해 이미지에 남지 않음."""
    if not USER_RE.fullmatch(user):
        raise ImageError(f"이미지 USER 형식 오류: {user}")
    lines = [
        f"FROM {source}",
        "USER 0:0",
        (
            "RUN --mount=type=bind,source=promote_wheel.py,target=/tmp/promote_wheel.py "
            f"python -B -I /tmp/promote_wheel.py installed --dist {dist} --from {old} --to {new}"
        ),
        f"LABEL {VERSION_LABEL}={new}",
    ]
    return "\n".join([*lines, f"USER {user}"] if user else lines) + "\n"


def image_info(run: Runner, ref: str) -> dict:
    return json.loads(run(["docker", "image", "inspect", ref]))[0]


def check_promoted(base: dict, promoted: dict, new: str) -> None:
    """개발판 이미지와 판 교체 계층·판 라벨만 다른지 대조."""
    before, after = base["RootFS"]["Layers"], promoted["RootFS"]["Layers"]
    if after[:-1] != before:
        raise ImageError(f"계층이 개발판 + 1 이 아님: {len(before)} → {len(after)}")
    old_config, new_config = base["Config"], promoted["Config"]
    changed = [f for f in RUN_FIELDS if (old_config.get(f) or None) != (new_config.get(f) or None)]
    if changed:
        raise ImageError(f"실행 설정이 달라짐: {changed}")
    if new_config.get("Labels") != (old_config.get("Labels") or {}) | {VERSION_LABEL: new}:
        raise ImageError(f"판 외의 라벨이 달라짐: {new_config.get('Labels')}")
    if (base["Os"], base["Architecture"]) != (promoted["Os"], promoted["Architecture"]):
        raise ImageError("플랫폼이 달라짐")


def promote_platform(run: Runner, args: argparse.Namespace, platform: str, source_digest: str) -> str:
    """플랫폼 하나의 판을 바꿔 올리고 확인한 digest 를 돌려줌."""
    source = f"{args.image}@{source_digest}"
    try:
        run(["docker", "pull", "--quiet", "--platform", platform, source])
    except ImageError as exc:
        if GONE_RE.search(str(exc)):
            raise SourceGone(f"{source}({platform})") from exc
        raise
    base = image_info(run, source)
    if f"{base['Os']}/{base['Architecture']}" != platform:
        raise ImageError(f"플랫폼이 다름: {base['Os']}/{base['Architecture']}(기대 {platform})")
    with tempfile.TemporaryDirectory() as tmp:
        context = Path(tmp) / "context"
        context.mkdir()
        shutil.copyfile(SCRIPT, context / SCRIPT.name)
        text = dockerfile(source, args.dist, args.old, args.new, base["Config"].get("User") or "")
        (context / "Dockerfile").write_text(text, encoding="utf-8")
        metadata = Path(tmp) / "metadata.json"
        run([
            "docker", "buildx", "build", "--platform", platform, "--provenance=false", "--sbom=false",
            "--output", f"type=image,name={args.image},push-by-digest=true,name-canonical=true,push=true",
            "--metadata-file", str(metadata), str(context),
        ])
        digest = json.loads(metadata.read_text(encoding="utf-8")).get("containerimage.digest", "")
    if not DIGEST_RE.fullmatch(digest):
        raise ImageError(f"올린 이미지의 digest 를 읽지 못함: {digest}")
    ref = f"{args.image}@{digest}"
    run(["docker", "pull", "--quiet", "--platform", platform, ref])
    check_promoted(base, image_info(run, ref), args.new)
    # 훅은 태그 이름을 받으므로 이 러너에만 있는 태그를 붙임
    local = f"{args.image}:v{args.new}-{platform.rsplit('/', 1)[1]}"
    run(["docker", "tag", ref, local])
    uid = run(["docker", "run", "--rm", "--platform", platform, "--entrypoint", "id", local, "-u"]).strip()
    if uid == "0" or not uid.isdigit():
        raise ImageError(f"실행 UID 가 root 이거나 읽지 못함: {uid}")
    if args.verify:
        env = {"IMAGE_TAG": local, "IMAGE_TAGS": local, "IMAGE_PLATFORM": platform, "VERSION": args.new}
        print(run(["bash", "-c", f'{args.verify} "$IMAGE_TAG" "$VERSION"'], env=env), file=sys.stderr)
    print(f"판 교체 확인: {platform} {source_digest} → {digest}", file=sys.stderr)
    return digest


def tag_image(run: Runner, image: str, digests: dict[str, str], tags: list[str]) -> None:
    """digest 들을 묶어 태그를 달고, 태그가 그 digest 들만 가리키는지 확인."""
    refs = [f"{image}@{d}" for d in digests.values()]
    names = [f"{image}:{t}" for t in tags]
    # 하나뿐이면 목록으로 감싸지 않고 그대로(단일 플랫폼 push 와 같은 모양)
    single = ["--prefer-index=false"] if len(refs) == 1 else []
    run(["docker", "buildx", "imagetools", "create", *single, *(a for n in names for a in ("--tag", n)), *refs])
    for name in names:
        manifest = json.loads(run(["docker", "buildx", "imagetools", "inspect", name, "--format", "{{json .Manifest}}"]))
        got = {m["digest"] for m in manifest.get("manifests") or [manifest]}
        if got != set(digests.values()):
            raise ImageError(f"{name} 의 내용이 다름: {sorted(got)}")


def digest_map(text: str) -> dict[str, str]:
    """`{"linux/amd64": "sha256:..."}` 인자."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise argparse.ArgumentTypeError(f"JSON 이 아님: {exc}") from exc
    if not isinstance(data, dict) or not data:
        raise argparse.ArgumentTypeError("플랫폼 → digest 객체여야 함")
    for platform, digest in data.items():
        if not PLATFORM_RE.fullmatch(platform) or not isinstance(digest, str) or not DIGEST_RE.fullmatch(digest):
            raise argparse.ArgumentTypeError(f"형식 오류: {platform}: {digest}")
    return data


def matching(pattern: str) -> Callable[[str], str]:
    def check(text: str) -> str:
        if not re.fullmatch(pattern, text):
            raise argparse.ArgumentTypeError(f"형식 오류: {text}")
        return text

    return check


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--image", type=matching(r"[a-z0-9][a-z0-9._/:-]*"), required=True, help="이미지 이름(태그 없음)")
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("build", parents=[common], help="판 교체 계층을 더해 digest 로 올리고 확인")
    build.add_argument("--sources", type=digest_map, required=True, help="플랫폼 → 개발판 digest(JSON)")
    build.add_argument("--dist", type=matching(r"[A-Za-z0-9][A-Za-z0-9._-]*"), required=True, help="배포 이름")
    build.add_argument("--from", dest="old", type=matching(VERSION_RE.pattern), required=True, help="개발판 판")
    build.add_argument("--to", dest="new", type=matching(VERSION_RE.pattern), required=True, help="정식판 판")
    build.add_argument("--verify", default="", help="이미지 확인 명령(bash)")
    build.add_argument("--github-output", type=Path, help="`digests`·`gone` 을 덧붙일 파일")
    build.add_argument("--summary", type=Path, help="실행 요약을 덧붙일 파일")
    tag = sub.add_parser("tag", parents=[common], help="확인한 digest 에 태그 달기")
    tag.add_argument("--digests", type=digest_map, required=True, help="플랫폼 → 정식판 digest(JSON)")
    tag.add_argument("--tag", action="append", type=matching(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,127}"), required=True, help="태그(반복)")
    return parser


def main(argv: list[str] | None = None, run: Runner = run_command) -> int:
    args = build_parser().parse_args(argv)
    result: dict[str, str] = {}
    try:
        if args.command == "tag":
            tag_image(run, args.image, args.digests, args.tag)
            result = {"tags": " ".join(args.tag)}
        else:
            # 플랫폼끼리 같은 docker 데몬을 쓰고 둘뿐이라 차례로 처리
            done = {p: promote_platform(run, args, p, d) for p, d in args.sources.items()}
            result = {"digests": json.dumps(done), "gone": "false"}
    except SourceGone as exc:
        result = {"digests": "{}", "gone": "true"}
        if args.summary:
            with args.summary.open("a", encoding="utf-8") as out:
                out.write(f"- 전체 빌드로 진행: 개발판 이미지가 그사이 지워짐 {exc}\n")
    except (ImageError, OSError, KeyError, IndexError, json.JSONDecodeError) as exc:
        print(f"::error title=promote-image::이미지 판 교체 실패: {exc}", file=sys.stderr)
        return 1
    if args.command == "build" and args.github_output:
        with args.github_output.open("a", encoding="utf-8") as out:
            out.writelines(f"{key}={value}\n" for key, value in result.items())
    print(json.dumps(result, ensure_ascii=False))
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
