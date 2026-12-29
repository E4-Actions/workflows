#!/usr/bin/env python3
"""프로그램 저장소의 설정 파일 검사·정리: `.github/config/{build,test,release}.toml` → 워크플로가 쓰는 JSON 한 줄.

- `build.toml` 의 `lang` 은 `"python"`(기본, 기존 동작 100% 유지) 또는 `"rust"`.
- Python: 필수는 `build.toml` 의 `packages` 하나.
- Rust: 필수는 `build.toml` 의 `lang = "rust"` 와 `binary` 하나.
- 모르는 파일·항목, 필수 누락, 형식 오류, 없는 스크립트는 모두 모아 알리고 실패(공용 저장소 쪽 새 항목은 기본값을 가짐).
- 훅(`prepare`·`smoke`·`install_check`·`image_check`·`assets`·`public_check`)은 저장소 안 bash 스크립트 경로만 받음.
  `public_check` 는 호출 저장소를 받지 않는 job 에서 돌므로 경로 대신 스크립트 내용을 냄.
- 파이썬·uv 판·Rust 툴체인 기본값과 개발판 보관 개수는 모든 프로그램이 같아 여기 상수로 둠.

예: python3 app_config.py --repo . --github-output "$GITHUB_OUTPUT"
출력: stdout JSON 한 줄, `--github-output` 이면 `config=<JSON>`.
종료 코드: 0 성공, 1 설정 오류, 2 사용법 오류. Python 3.11 이상(tomllib).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tomllib
from pathlib import Path

PYTHON_VERSION = "3.15"
UV_VERSION = "0.13.13"
RUST_TOOLCHAIN = "stable"
KEEP_DEV = 5

CONFIG_DIR = ".github/config"
LANGS = ("python", "rust")
PLATFORMS = ("windows", "linux-x86_64", "linux-arm64")
# 빌드 부품이 늘 함께 만드는 플랫폼(Python)
REQUIRED_PLATFORMS = ("windows", "linux-x86_64")
# 플랫폼 → (아티팩트 이름, wheel 플랫폼 태그 패턴)
ARTIFACTS = {
    "windows": ("wheels-Windows", "win_amd64"),
    "linux-x86_64": ("wheels-Linux", "manylinux*_x86_64"),
    "linux-arm64": ("wheels-Linux-arm64", "manylinux*_aarch64"),
}
RUST_TARGET_ARCHS = ("x86_64", "aarch64")
RUST_ARCH_TO_PLATFORM = {
    "x86_64": "linux-x86_64",
    "aarch64": "linux-arm64",
}
RUST_LINUX_TARGETS = {
    "x86_64": "x86_64-unknown-linux-gnu.2.28",
    "aarch64": "aarch64-unknown-linux-gnu.2.28",
}
RUST_WINDOWS_TARGET = "x86_64-pc-windows-msvc"
RUST_ARTIFACTS = {
    "linux-x86_64": ("bin-Linux", "linux-x86_64.tar.gz"),
    "linux-arm64": ("bin-Linux-arm64", "linux-arm64.tar.gz"),
    "windows": ("bin-Windows", "windows-x86_64.zip"),
}
WINDOWS_RUNNERS = ("windows", "windows-large", "windows-low", "windows-medium", "windows-xlarge")

# 항목 → (종류, 기본값). 기본값이 REQUIRED 면 필수
REQUIRED = object()
RELEASE_SCHEMA: dict[str, tuple[str, object]] = {
    "assets": ("file", ""),
    "notes": ("line", ""),
    "offline_bundle": ("bool", False),
    "public_repo": ("repo", ""),
    "public_files": ("names", []),
    "public_main_files": ("branch_files", []),
    "public_check": ("file", ""),
}
SCHEMA: dict[str, dict[str, tuple[str, object]]] = {
    "build": {
        "lang": ("lang", "python"),
        "packages": ("modules", REQUIRED),
        "script": ("file", "scripts/build_cython_wheels.py"),
        "platforms": ("platforms", list(PLATFORMS)),
        "windows_runner": ("windows_runner", "windows"),
        "prepare": ("file", ""),
        "image": ("image", ""),
    },
    "test": {
        "skip_markers": ("markers", []),
        "skip_markers_windows": ("markers", []),
        "extra_files": ("paths", []),
        "install_args": ("line", ""),
        "smoke": ("file", ""),
        "install_check": ("file", ""),
        "image_check": ("file", ""),
    },
    "release": RELEASE_SCHEMA,
}
RUST_SCHEMA: dict[str, dict[str, tuple[str, object]]] = {
    "build": {
        "lang": ("lang", "rust"),
        "binary": ("name", REQUIRED),
        "package": ("name", ""),
        "features": ("names", []),
        "target_arch": ("target_arch", []),
        "platforms": ("rust_platforms", []),
        "windows_runner": ("windows_runner", "windows"),
        "prepare": ("file", ""),
        "image": ("image", ""),
    },
    "test": {
        "skip_args": ("args", []),
        "extra_args": ("args", []),
        "features": ("names_opt", None),
        "smoke": ("file", ""),
        "install_check": ("file", ""),
        "image_check": ("file", ""),
    },
    "release": RELEASE_SCHEMA,
}

NAME = r"[A-Za-z0-9][A-Za-z0-9._-]*"
PATH_RE = re.compile(r"[A-Za-z0-9_.][A-Za-z0-9_./-]*")
# 원소 하나의 형식(설명, 패턴)
ITEM_RULES = {
    "modules": ("import 이름", re.compile(r"[A-Za-z_][A-Za-z0-9_]*")),
    "markers": ("pytest 마커 이름", re.compile(r"[A-Za-z_][A-Za-z0-9_]*")),
    "names": ("이름", re.compile(NAME)),
    "branch_files": ("<첨부>[=<저장소 안 경로>]", re.compile(rf"{NAME}(={NAME}(/{NAME})*)?")),
    "args": ("비어 있지 않은 한 줄 인자", re.compile(r"[^\r\n\x00]+")),
}
TEXT_RULES = {
    "image": ("ghcr.io/<소유자>/<이름>(소문자)", re.compile(r"ghcr\.io(/[a-z0-9]+([._-]+[a-z0-9]+)*){2,}")),
    "repo": ("<소유자>/<저장소>", re.compile(rf"{NAME}/{NAME}")),
    "line": ("한 줄 문자열", re.compile(r"[^\r\n]*")),
    "name": ("식별 이름", re.compile(NAME)),
}


class ConfigError(Exception):
    """설정 오류 모음."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("\n".join(problems))
        self.problems = problems


def path_problem(repo: Path, value: str, *, file_only: bool) -> str:
    """저장소 상대 경로의 문제(없으면 빈 값)."""
    if not PATH_RE.fullmatch(value) or ".." in value.split("/"):
        return f"저장소 안 상대 경로가 아님: {value}"
    target = repo / value
    if not (target.is_file() if file_only else target.exists()):
        return f"저장소에 없음: {value}"
    return ""


def value_problem(repo: Path, kind: str, value: object) -> str:
    """항목 값의 문제(없으면 빈 값)."""
    if kind == "bool":
        return "" if isinstance(value, bool) else "참/거짓(true/false)이어야 함"
    if kind == "names_opt":
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            return "문자열 목록이어야 함"
        if len(set(value)) != len(value):
            return f"중복된 값: {value}"
        label, pattern = ITEM_RULES["names"]
        bad = [v for v in value if not pattern.fullmatch(v)]
        return f"{label} 형식이 아님: {bad}" if bad else ""
    if kind in ITEM_RULES or kind in ("paths", "platforms", "rust_platforms", "target_arch"):
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            return "문자열 목록이어야 함"
        if len(set(value)) != len(value):
            return f"중복된 값: {value}"
        if kind == "platforms":
            unknown = [v for v in value if v not in PLATFORMS]
            if unknown:
                return f"지원하지 않는 플랫폼 {unknown}(가능: {', '.join(PLATFORMS)})"
            missing = [p for p in REQUIRED_PLATFORMS if p not in value]
            return f"빠질 수 없는 플랫폼: {', '.join(missing)}" if missing else ""
        if kind == "rust_platforms":
            unknown = [v for v in value if v not in PLATFORMS]
            if unknown:
                return f"지원하지 않는 플랫폼 {unknown}(가능: {', '.join(PLATFORMS)})"
            if "linux-x86_64" not in value:
                return "빠질 수 없는 플랫폼: linux-x86_64"
            return ""
        if kind == "target_arch":
            unknown = [v for v in value if v not in RUST_TARGET_ARCHS]
            if unknown:
                return f"지원하지 않는 target_arch {unknown}(가능: {', '.join(RUST_TARGET_ARCHS)})"
            if "x86_64" not in value:
                return "빠질 수 없는 target_arch: x86_64"
            return ""
        if kind == "paths":
            return next((p for p in (path_problem(repo, v, file_only=False) for v in value) if p), "")
        label, pattern = ITEM_RULES[kind]
        bad = [v for v in value if not pattern.fullmatch(v)]
        return f"{label} 형식이 아님: {bad}" if bad else ""
    if not isinstance(value, str):
        return "문자열이어야 함"
    if not value:
        return "빈 값(쓰지 않으면 항목을 지움)"
    if kind == "lang":
        return "" if value in LANGS else f"지원하지 않는 언어(가능: {', '.join(LANGS)})"
    if kind == "file":
        return path_problem(repo, value, file_only=True)
    if kind == "windows_runner":
        return "" if value in WINDOWS_RUNNERS else f"가능한 값: {', '.join(WINDOWS_RUNNERS)}"
    label, pattern = TEXT_RULES[kind]
    return "" if pattern.fullmatch(value) else f"{label} 형식이 아님: {value}"


def read_toml(path: Path, shown: str, problems: list[str]) -> dict[str, object]:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        problems.append(f"{shown}: 파일 없음")
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        problems.append(f"{shown}: TOML 읽기 실패: {exc}")
    return {}


def _detect_lang(repo: Path, problems: list[str]) -> tuple[str, dict[str, object], bool]:
    """`build.toml` 먼저 읽어 언어 판별 → (lang, build_data, unreadable)."""
    shown = f"{CONFIG_DIR}/build.toml"
    before = len(problems)
    data = read_toml(repo / CONFIG_DIR / "build.toml", shown, problems)
    unreadable = len(problems) > before
    raw_lang = data.get("lang", "python")
    if not isinstance(raw_lang, str) or raw_lang not in LANGS:
        problems.append(f"{shown}: `lang`: 지원하지 않는 언어 {raw_lang!r}(가능: {', '.join(LANGS)})")
        return "python", data, unreadable
    return raw_lang, data, unreadable


def load_sections(repo: Path) -> tuple[str, dict[str, dict[str, object]]]:
    """세 설정 파일의 값을 섹션별로 로드(기본값 포함). 문제가 있으면 모두 모아 ConfigError."""
    problems: list[str] = []
    folder = repo / CONFIG_DIR
    for extra in sorted(p.name for p in folder.glob("*.toml") if p.stem not in SCHEMA):
        problems.append(f"{CONFIG_DIR}/{extra}: 모르는 설정 파일(가능: {', '.join(f'{n}.toml' for n in SCHEMA)})")

    lang, build_data, build_unreadable = _detect_lang(repo, problems)
    schemas = RUST_SCHEMA if lang == "rust" else SCHEMA
    sections: dict[str, dict[str, object]] = {}
    for name, schema in schemas.items():
        shown = f"{CONFIG_DIR}/{name}.toml"
        path = folder / f"{name}.toml"
        if name == "build":
            data, unreadable = build_data, build_unreadable
        else:
            before = len(problems)
            data = read_toml(path, shown, problems) if path.exists() else {}
            unreadable = len(problems) > before
        sec_values: dict[str, object] = {}
        for key in data:
            if key not in schema:
                problems.append(f"{shown}: 모르는 항목 `{key}`(가능: {', '.join(schema)})")
        for key, (kind, default) in schema.items():
            if key in data:
                problem = value_problem(repo, kind, data[key])
                if problem:
                    problems.append(f"{shown}: `{key}`: {problem}")
                sec_values[key] = data[key]
            elif default is REQUIRED:
                if not unreadable:
                    problems.append(f"{shown}: 필수 항목 `{key}` 없음")
            else:
                sec_values[key] = default
                # 기본 경로도 실제로 있어야 함(빌드 스크립트)
                if kind == "file" and default and not unreadable and not (repo / str(default)).is_file():
                    problems.append(f"{shown}: `{key}` 기본값 {default} 파일이 저장소에 없음")
        sections[name] = sec_values

    if lang == "python":
        flat = sections["build"] | sections["test"] | sections["release"]
        if not flat.get("packages") and "packages" in flat:
            problems.append(f"{CONFIG_DIR}/build.toml: `packages` 가 비어 있음")
        problems += cross_problems(flat)
    else:
        problems += cross_problems_rust(sections)

    if problems:
        raise ConfigError(problems)
    return lang, sections


def load(repo: Path) -> dict[str, object]:
    """세 설정 파일의 값(단일 dict, 기존 Python 호출 호환)."""
    _, sections = load_sections(repo)
    merged: dict[str, object] = {}
    for name in ("build", "test", "release"):
        for key, value in sections[name].items():
            if name == "test" and key == "features":
                merged["test_features"] = value
            else:
                merged[key] = value
    return merged


def cross_problems(values: dict[str, object]) -> list[str]:
    """함께 있어야 하는 항목의 누락(Python)."""
    rules = [
        ("image_check", "image", "test.toml", "build.toml 의 `image`"),
        ("public_files", "public_repo", "release.toml", "`public_repo`"),
        ("public_main_files", "public_repo", "release.toml", "`public_repo`"),
        ("public_check", "public_repo", "release.toml", "`public_repo`"),
        # 공개 배포 첨부는 소스 Release 첨부의 사본이라 만드는 스크립트가 필요
        ("public_files", "assets", "release.toml", "`assets`"),
        ("public_main_files", "assets", "release.toml", "`assets`"),
        # main 승격은 공개 주소 확인이 성공한 뒤에만 함
        ("public_main_files", "public_check", "release.toml", "`public_check`"),
    ]
    return [
        f"{CONFIG_DIR}/{file}: `{key}` 를 쓰려면 {label} 필요"
        for key, need, file, label in rules
        if values.get(key) and not values.get(need)
    ]


def cross_problems_rust(sections: dict[str, dict[str, object]]) -> list[str]:
    """함께 있어야 하는 항목의 누락 및 플랫폼·아키텍처 일관성(Rust)."""
    build, test, release = sections["build"], sections["test"], sections["release"]
    problems: list[str] = []
    if test.get("image_check") and not build.get("image"):
        problems.append(f"{CONFIG_DIR}/test.toml: `image_check` 를 쓰려면 build.toml 의 `image` 필요")
    for key, need, label in (
        ("public_files", "public_repo", "`public_repo`"),
        ("public_main_files", "public_repo", "`public_repo`"),
        ("public_check", "public_repo", "`public_repo`"),
        ("public_files", "assets", "`assets`"),
        ("public_main_files", "assets", "`assets`"),
        ("public_main_files", "public_check", "`public_check`"),
    ):
        if release.get(key) and not release.get(need):
            problems.append(f"{CONFIG_DIR}/release.toml: `{key}` 를 쓰려면 {label} 필요")

    raw_plats = build.get("platforms") or []
    raw_arches = build.get("target_arch") or []
    if (
        raw_plats
        and raw_arches
        and isinstance(raw_plats, list)
        and isinstance(raw_arches, list)
        and all(isinstance(v, str) for v in raw_plats)
        and all(isinstance(v, str) for v in raw_arches)
    ):
        plat_to_arch = {plat: arch for arch, plat in RUST_ARCH_TO_PLATFORM.items()}
        linux_arches_from_plats = [plat_to_arch[p] for p in raw_plats if p in plat_to_arch]
        if sorted(linux_arches_from_plats) != sorted(raw_arches):
            problems.append(
                f"{CONFIG_DIR}/build.toml: `platforms` 의 Linux 항목({linux_arches_from_plats})과 `target_arch`({raw_arches}) 불일치"
            )
    return problems


def distribution_name(repo: Path) -> str:
    """`pyproject.toml` 의 `[project].name` 을 wheel 파일 이름 표기로 바꾼 값."""
    problems: list[str] = []
    data = read_toml(repo / "pyproject.toml", "pyproject.toml", problems)
    if problems:
        raise ConfigError(problems)
    project = data.get("project")
    name = project.get("name") if isinstance(project, dict) else None
    if not isinstance(name, str) or not re.fullmatch(NAME, name):
        raise ConfigError(["pyproject.toml: [project].name 이 없거나 형식 오류"])
    return re.sub(r"[-_.]+", "_", name).lower()


def marker_expression(markers: list[str]) -> str:
    return " and ".join(f"not {m}" for m in dict.fromkeys(markers))


def hook(path: object) -> str:
    return f"bash {path}" if path else ""


def _build_rust_config(repo: Path, sections: dict[str, dict[str, object]]) -> dict[str, object]:
    """Rust 워크플로 입력 JSON 생성."""
    build, test, release = sections["build"], sections["test"], sections["release"]
    binary = str(build["binary"])
    raw_plats = list(build["platforms"]) if build["platforms"] else []
    raw_arches = list(build["target_arch"]) if build["target_arch"] else []

    if raw_plats:
        platforms = [p for p in RUST_ARTIFACTS if p in raw_plats]
    elif raw_arches:
        platforms = [RUST_ARCH_TO_PLATFORM[a] for a in RUST_TARGET_ARCHS if a in raw_arches] + ["windows"]
    else:
        platforms = list(RUST_ARTIFACTS)

    arches = [a for a in RUST_TARGET_ARCHS if RUST_ARCH_TO_PLATFORM[a] in platforms]
    arm64 = "linux-arm64" in platforms
    has_windows = "windows" in platforms
    archive_tags = {RUST_ARTIFACTS[p][0]: RUST_ARTIFACTS[p][1] for p in platforms}
    linux_targets = [RUST_LINUX_TARGETS[a] for a in arches]

    build_features = list(build["features"])
    test_features = build_features if test["features"] is None else list(test["features"])

    cpus_parts = []
    if has_windows:
        cpus_parts.append("Windows x86_64")
    cpus_parts.append("Linux x86_64" + ("·aarch64" if arm64 else ""))
    cpus = "·".join(cpus_parts)
    body = f"Rust 릴리스 바이너리({cpus})" + ("과 첨부 파일" if release["assets"] else "")
    release_notes = body
    if release["public_repo"]:
        release_notes += f". 같은 파일이 공개 배포 저장소 {release['public_repo']} 에도 있음"
    if release["notes"]:
        release_notes += f". {release['notes']}"
    check = release["public_check"]
    return {
        "lang": "rust",
        "dist_name": binary,
        "binary": binary,
        "package": str(build["package"]),
        "features": ",".join(build_features),
        "test_features": ",".join(test_features),
        "rust_toolchain": RUST_TOOLCHAIN,
        "target_arch": arches,
        "linux_targets": linux_targets,
        "windows_target": RUST_WINDOWS_TARGET if has_windows else "",
        "has_windows": has_windows,
        "linux_arm64": arm64,
        "windows_runner": str(build["windows_runner"]),
        "prepare": hook(build["prepare"]),
        "image": str(build["image"]),
        "image_platforms": "linux/amd64" + (",linux/arm64" if arm64 else ""),
        "image_wheels_arm64": "",
        "keep_dev": KEEP_DEV,
        "uv_version": UV_VERSION,
        "archive_tags": archive_tags,
        "skip_args": list(test["skip_args"]),
        "extra_args": list(test["extra_args"]),
        "smoke": hook(test["smoke"]),
        "install_check": hook(test["install_check"]),
        "image_check": hook(test["image_check"]),
        "assets": hook(release["assets"]),
        "notes_dev": f"개발판. {body}. 쓰는 쪽은 정식 vX.Y.Z Release 를 쓸 것",
        "notes_release": release_notes,
        "offline_bundle": bool(release["offline_bundle"]),
        "public_repo": str(release["public_repo"]),
        "public_expect": "\n".join(
            [f"{binary}-*-{suffix}" for suffix in archive_tags.values()] + list(release["public_files"])
        )
        if release["public_repo"]
        else "",
        "public_main_files": " ".join(release["public_main_files"]),
        "public_check": (repo / str(check)).read_text(encoding="utf-8") if check else "",
    }


def build_config(repo: Path) -> dict[str, object]:
    """워크플로 입력에 그대로 넣을 값."""
    problems: list[str] = []
    lang = "python"
    sections: dict[str, dict[str, object]] = {}
    try:
        lang, sections = load_sections(repo)
    except ConfigError as exc:
        problems += exc.problems

    if lang == "rust":
        if problems:
            raise ConfigError(problems)
        return _build_rust_config(repo, sections)

    dist = ""
    try:
        dist = distribution_name(repo)
    except ConfigError as exc:
        problems += exc.problems
    if problems:
        raise ConfigError(problems)

    values = sections["build"] | sections["test"] | sections["release"]
    platforms = [p for p in PLATFORMS if p in values["platforms"]]
    arm64 = "linux-arm64" in platforms
    tags = {ARTIFACTS[p][0]: ARTIFACTS[p][1] for p in platforms}
    cpus = "Windows·Linux x86_64" + ("·aarch64" if arm64 else "")
    body = f"Cython 확장 모듈 wheel(Python {PYTHON_VERSION}, {cpus})" + ("과 첨부 파일" if values["assets"] else "")
    release_notes = body
    if values["public_repo"]:
        release_notes += f". 같은 파일이 공개 배포 저장소 {values['public_repo']} 에도 있음"
    if values["notes"]:
        release_notes += f". {values['notes']}"
    skip = list(values["skip_markers"])
    check = values["public_check"]
    return {
        "dist_name": dist,
        "python_version": PYTHON_VERSION,
        "uv_version": UV_VERSION,
        "keep_dev": KEEP_DEV,
        "packages": " ".join(values["packages"]),
        "build_script": values["script"],
        "linux_arm64": arm64,
        "windows_runner": values["windows_runner"],
        "prepare": hook(values["prepare"]),
        "image": values["image"],
        "image_platforms": "linux/amd64" + (",linux/arm64" if arm64 else ""),
        "image_wheels_arm64": ARTIFACTS["linux-arm64"][0] if arm64 else "",
        "wheel_tags": tags,
        "markers": marker_expression(skip),
        "markers_windows": marker_expression(skip + list(values["skip_markers_windows"])),
        "extra_files": " ".join(values["extra_files"]),
        "install_args": values["install_args"],
        "smoke": hook(values["smoke"]),
        "install_check": hook(values["install_check"]),
        "image_check": hook(values["image_check"]),
        "assets": hook(values["assets"]),
        "notes_dev": f"개발판. {body}. 쓰는 쪽은 정식 vX.Y.Z Release 를 쓸 것",
        "notes_release": release_notes,
        "offline_bundle": bool(values["offline_bundle"]),
        "public_repo": values["public_repo"],
        "public_expect": "\n".join([f"{dist}-*-{tag}.whl" for tag in tags.values()] + list(values["public_files"]))
        if values["public_repo"]
        else "",
        "public_main_files": " ".join(values["public_main_files"]),
        "public_check": (repo / str(check)).read_text(encoding="utf-8") if check else "",
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", type=Path, default=Path("."), help="프로그램 저장소 폴더(기본 현재 폴더)")
    parser.add_argument("--github-output", type=Path, help="`config=<JSON>` 을 덧붙일 파일")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.repo.is_dir():
        print(f"저장소 폴더 없음: {args.repo}", file=sys.stderr)
        return 2
    try:
        config = build_config(args.repo)
    except ConfigError as exc:
        for problem in exc.problems:
            print(f"::error title=app-config::{problem}", file=sys.stderr)
        return 1
    line = json.dumps(config, ensure_ascii=False)
    if args.github_output:
        with args.github_output.open("a", encoding="utf-8") as out:
            out.write(f"config={line}\n")
    print(line)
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
