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


# ---- Rust 설정 ----


@pytest.fixture
def rust_repo(tmp_path):
    """Rust 프로그램 저장소(pyproject.toml 없음)."""
    for rel in (".github/config/.keep", "scripts/hook.sh"):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("echo ok\n", encoding="utf-8")
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "my-bin"\nversion = "0.1.0"\n', encoding="utf-8")
    return tmp_path


def test_rust_minimal_config(rust_repo, capsys):
    rc, config, err = run(rust_repo, capsys, build='lang = "rust"\nbinary = "my-bin"\n')
    assert rc == 0, err
    assert config["lang"] == "rust"
    assert config["dist_name"] == "my-bin"
    assert config["binary"] == "my-bin"
    assert config["package"] == ""
    assert config["features"] == ""
    assert config["test_features"] == ""
    assert config["target_arch"] == ["x86_64", "aarch64"]
    assert config["linux_targets"] == ["x86_64-unknown-linux-gnu.2.28", "aarch64-unknown-linux-gnu.2.28"]
    assert config["windows_target"] == "x86_64-pc-windows-msvc"
    assert config["has_windows"] is True
    assert config["linux_arm64"] is True
    assert config["archive_tags"] == {
        "bin-Linux": "linux-x86_64.tar.gz",
        "bin-Linux-arm64": "linux-arm64.tar.gz",
        "bin-Windows": "windows-x86_64.zip",
    }
    assert config["skip_args"] == []
    assert config["extra_args"] == []


def test_rust_full_config_and_feature_override(rust_repo, capsys):
    rc, config, err = run(
        rust_repo,
        capsys,
        build=(
            'lang = "rust"\n'
            'binary = "rtsp-recorder"\n'
            'package = "rtsp-recorder-cli"\n'
            'features = ["tls", "metrics"]\n'
            'target_arch = ["x86_64"]\n'
            'windows_runner = "windows-medium"\n'
            'prepare = "scripts/hook.sh"\n'
            'image = "ghcr.io/o/rtsp-recorder"\n'
        ),
        test=(
            'skip_args = ["--skip", "live_cam"]\n'
            'extra_args = ["--test-threads=1"]\n'
            'features = ["tls"]\n'
            'smoke = "scripts/hook.sh"\n'
            'install_check = "scripts/hook.sh"\n'
            'image_check = "scripts/hook.sh"\n'
        ),
        release=(
            'assets = "scripts/hook.sh"\n'
            'notes = "추가 안내"\n'
            'public_repo = "o/rtsp-recorder-dist"\n'
            'public_files = ["install.sh", "config.example.yaml"]\n'
            'public_main_files = ["install.sh"]\n'
            'public_check = "scripts/hook.sh"\n'
        ),
    )
    assert rc == 0, err
    assert config["package"] == "rtsp-recorder-cli"
    assert config["features"] == "tls,metrics"
    assert config["test_features"] == "tls"
    assert config["linux_arm64"] is False
    assert config["has_windows"] is True
    assert config["target_arch"] == ["x86_64"]
    assert config["image_platforms"] == "linux/amd64"
    assert config["windows_runner"] == "windows-medium"
    assert config["skip_args"] == ["--skip", "live_cam"]
    assert config["extra_args"] == ["--test-threads=1"]
    assert config["public_expect"] == (
        "rtsp-recorder-*-linux-x86_64.tar.gz\n"
        "rtsp-recorder-*-windows-x86_64.zip\n"
        "install.sh\n"
        "config.example.yaml"
    )
    assert config["public_check"] == "echo ok\n"


def test_rust_empty_test_features_overrides_build_features(rust_repo, capsys):
    rc, config, err = run(
        rust_repo,
        capsys,
        build='lang = "rust"\nbinary = "app"\nfeatures = ["gpu"]\n',
        test="features = []\n",
    )
    assert rc == 0, err
    assert config["features"] == "gpu"
    assert config["test_features"] == ""


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ({"build": 'lang = "rust"\n'}, ["`binary`"]),
        ({"build": 'lang = "rust"\nbinary = "bad/name"\n'}, ["`binary`"]),
        ({"build": 'lang = "rust"\nbinary = "app"\npackages = ["py"]\n'}, ["`packages`"]),
        ({"build": 'lang = "rust"\nbinary = "app"\ntarget_arch = ["aarch64"]\n'}, ["x86_64"]),
        ({"build": 'lang = "rust"\nbinary = "app"\ntarget_arch = ["riscv64"]\n'}, ["riscv64"]),
        (
            {"build": 'lang = "rust"\nbinary = "app"\nplatforms = ["linux-x86_64"]\ntarget_arch = ["x86_64", "aarch64"]\n'},
            ["불일치"],
        ),
        ({"build": 'lang = "rust"\nbinary = "app"\nplatforms = ["windows"]\n'}, ["linux-x86_64"]),
        ({"build": 'lang = "java"\nbinary = "app"\n'}, ["`lang`"]),
        ({"build": 'lang = "rust"\nbinary = "app"\n', "test": 'skip_args = [""]\n'}, ["`skip_args`"]),
        ({"build": 'lang = "rust"\nbinary = "app"\n', "test": 'image_check = "scripts/hook.sh"\n'}, ["`image`"]),
        ({"build": 'packages = ["a"]\nbinary = "app"\n'}, ["`binary`"]),
    ],
)
def test_rust_bad_settings_reported(rust_repo, capsys, files, expected):
    rc, _, err = run(rust_repo, capsys, **files)
    assert rc == 1
    for text in expected:
        assert text in err


def test_rust_linux_only_platforms(rust_repo, capsys):
    rc, config, err = run(
        rust_repo,
        capsys,
        build='lang = "rust"\nbinary = "svc"\nplatforms = ["linux-x86_64", "linux-arm64"]\n',
    )
    assert rc == 0, err
    assert config["has_windows"] is False
    assert config["linux_arm64"] is True
    assert config["windows_target"] == ""
    assert config["archive_tags"] == {
        "bin-Linux": "linux-x86_64.tar.gz",
        "bin-Linux-arm64": "linux-arm64.tar.gz",
    }
