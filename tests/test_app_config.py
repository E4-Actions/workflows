"""app_config.py: 설정 파일 세 개의 검사·기본값·워크플로 입력 변환."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "app_config.py"
sys.path.insert(0, str(SCRIPT.parent))

import app_config

MINIMAL = {"build": 'packages = ["my_app"]\n'}


@pytest.fixture
def repo(tmp_path):
    """설정 파일만 빠진 프로그램 저장소."""
    for rel in (
        ".github/config/.keep", "scripts/build_cython_wheels.py", "scripts/build_wheel.py", "scripts/ci_hook.sh",
        "deploy/config.example.yaml",
    ):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("echo hi\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "My-App.core"\n', encoding="utf-8")
    return tmp_path


def run(repo, capsys, **files):
    for name, text in files.items():
        (repo / ".github" / "config" / f"{name}.toml").write_text(text, encoding="utf-8")
    rc = app_config.main(["--repo", str(repo)])
    got = capsys.readouterr()
    return rc, (json.loads(got.out) if rc == 0 else None), got.err


def test_only_packages_is_required(repo, capsys):
    rc, config, _ = run(repo, capsys, **MINIMAL)
    assert rc == 0
    assert config == {
        "dist_name": "my_app_core", "python_version": "3.15", "uv_version": "0.13.13", "keep_dev": 5,
        "packages": "my_app", "build_script": "scripts/build_cython_wheels.py", "linux_arm64": True,
        "windows_runner": "windows", "prepare": "", "image": "", "image_platforms": "linux/amd64,linux/arm64",
        "image_wheels_arm64": "wheels-Linux-arm64",
        "wheel_tags": {
            "wheels-Windows": "win_amd64", "wheels-Linux": "manylinux*_x86_64", "wheels-Linux-arm64": "manylinux*_aarch64",
        },
        "markers": "", "markers_windows": "", "extra_files": "", "install_args": "", "smoke": "", "install_check": "",
        "image_check": "", "assets": "",
        "notes_dev": "개발판. Cython 확장 모듈 wheel(Python 3.15, Windows·Linux x86_64·aarch64). 쓰는 쪽은 정식 vX.Y.Z Release 를 쓸 것",
        "notes_release": "Cython 확장 모듈 wheel(Python 3.15, Windows·Linux x86_64·aarch64)",
        "offline_bundle": False,
        "public_repo": "", "public_expect": "", "public_main_files": "", "public_check": "",
    }


def test_full_settings_become_workflow_inputs(repo, capsys):
    rc, config, err = run(
        repo, capsys,
        build='packages = ["my_app", "dep"]\nscript = "scripts/build_wheel.py"\nplatforms = ["linux-x86_64", "windows"]\n'
        'windows_runner = "windows-large"\nprepare = "scripts/ci_hook.sh"\nimage = "ghcr.io/o/my-app"\n',
        test='skip_markers = ["model", "rtsp"]\nskip_markers_windows = ["mqtt"]\nextra_files = ["deploy/config.example.yaml"]\n'
        'install_args = "--torch-backend cpu"\nsmoke = "scripts/ci_hook.sh"\nimage_check = "scripts/ci_hook.sh"\n',
        release='assets = "scripts/ci_hook.sh"\noffline_bundle = true\npublic_repo = "O/my-app-dist"\npublic_files = ["install.sh"]\n'
        'public_main_files = ["install.sh", "dist-README.md=README.md"]\npublic_check = "scripts/ci_hook.sh"\n',
    )
    assert rc == 0, err
    want = {
        "packages": "my_app dep", "build_script": "scripts/build_wheel.py", "linux_arm64": False,
        "windows_runner": "windows-large", "prepare": "bash scripts/ci_hook.sh", "image_platforms": "linux/amd64",
        "image_wheels_arm64": "", "markers": "not model and not rtsp", "markers_windows": "not model and not rtsp and not mqtt",
        "extra_files": "deploy/config.example.yaml", "smoke": "bash scripts/ci_hook.sh",
        "offline_bundle": True,
        "public_expect": "my_app_core-*-win_amd64.whl\nmy_app_core-*-manylinux*_x86_64.whl\ninstall.sh",
        "public_main_files": "install.sh dist-README.md=README.md",
        # 호출 저장소를 받지 않는 job 에서 도므로 경로가 아니라 내용
        "public_check": "echo hi\n",
    }
    assert {k: config[k] for k in want} == want


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ({}, ["build.toml: 파일 없음"]),
        ({"build": "platforms = ['windows', 'linux-x86_64']\n"}, ["`packages`"]),
        ({"build": "packages = []\n"}, ["`packages`"]),
        ({"build": "packages = 'a'\n"}, ["`packages`"]),
        ({"build": "packages = ['a-b']\n"}, ["a-b"]),
        ({"build": "packages = [\n"}, ["TOML"]),
        (MINIMAL | {"tests": "x = 1\n"}, ["tests.toml"]),
        (MINIMAL | {"test": "markers = []\n", "release": "asset = ''\n"}, ["`markers`", "`asset`"]),  # 한 번에 모두
        ({"build": "packages = ['a']\nscript = 'scripts/none.py'\n"}, ["scripts/none.py"]),
        ({"build": "packages = ['a']\nprepare = '../x.sh'\n"}, ["../x.sh"]),
        ({"build": "packages = ['a']\nprepare = 'scripts/ci_hook.sh; id'\n"}, ["`prepare`"]),
        ({"build": "packages = ['a']\nplatforms = ['windows']\n"}, ["linux-x86_64"]),
        ({"build": "packages = ['a']\nplatforms = ['windows', 'linux-x86_64', 'macos']\n"}, ["macos"]),
        ({"build": "packages = ['a']\nwindows_runner = 'my-label'\n"}, ["`windows_runner`"]),
        ({"build": "packages = ['a']\nimage = 'ghcr.io/O/App'\n"}, ["`image`"]),
        ({"build": "packages = ['a']\nimage = ''\n"}, ["`image`"]),
        (MINIMAL | {"test": 'install_args = "a\\nb"\n'}, ["`install_args`"]),
        (MINIMAL | {"test": "skip_markers = ['a or b']\n"}, ["a or b"]),
        (MINIMAL | {"test": "image_check = 'scripts/ci_hook.sh'\n"}, ["`image`"]),
        (MINIMAL | {"release": "public_files = ['a.sh']\n"}, ["`public_repo`", "`assets`"]),
        (MINIMAL | {"release": "assets = 'scripts/ci_hook.sh'\npublic_repo = 'o/d'\npublic_main_files = ['a.sh']\n"}, ["`public_check`"]),
        (MINIMAL | {"release": "assets = 'scripts/ci_hook.sh'\npublic_repo = 'o/d'\npublic_files = ['*']\n"}, ["`public_files`"]),
        (MINIMAL | {"release": "offline_bundle = 'yes'\n"}, ["`offline_bundle`"]),
    ],
)
def test_bad_settings_are_reported(repo, capsys, files, expected):
    rc, _, err = run(repo, capsys, **files)
    assert rc == 1
    for text in expected:
        assert text in err


def test_missing_default_build_script(repo, capsys):
    (repo / "scripts" / "build_cython_wheels.py").unlink()
    rc, _, err = run(repo, capsys, **MINIMAL)
    assert rc == 1 and "`script`" in err


def test_cli_writes_single_line_output(repo, tmp_path):
    (repo / ".github/config/build.toml").write_text(MINIMAL["build"], encoding="utf-8")
    out = tmp_path / "out"
    done = subprocess.run(
        [sys.executable, str(SCRIPT), "--repo", str(repo), "--github-output", str(out)],
        capture_output=True, text=True, encoding="utf-8", timeout=30, check=False,
    )
    assert done.returncode == 0, done.stderr
    lines = out.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1 and lines[0].startswith("config=")
    assert json.loads(lines[0].removeprefix("config=")) == json.loads(done.stdout)


def test_missing_repo_is_usage_error(tmp_path):
    assert app_config.main(["--repo", str(tmp_path / "none")]) == 2
