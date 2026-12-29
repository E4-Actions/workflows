"""rust_version.py 단위 테스트: SemVer 변환 및 Cargo.toml 절별 판 동기화."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "rust_version.py"
sys.path.insert(0, str(SCRIPT.parent))

import rust_version


@pytest.mark.parametrize(
    ("channel", "version", "label", "expected"),
    [
        ("release", "0.2.0", "v0.2.0", "0.2.0"),
        ("release", "", "v1.4.2", "1.4.2"),
        ("dev", "", "v0.2.0.dev15-ge56f1a2", "0.2.0-dev.15+ge56f1a2"),
        ("dev", "", "0.1.0.dev0-gabcdef1", "0.1.0-dev.0+gabcdef1"),
    ],
)
def test_to_cargo_semver(channel, version, label, expected):
    assert rust_version.to_cargo_semver(channel=channel, version=version, label=label) == expected


@pytest.mark.parametrize(
    ("channel", "version", "label"),
    [
        ("release", "0.2.0-rc1", ""),
        ("dev", "", "0.2.0"),
        ("nightly", "0.2.0", ""),
    ],
)
def test_to_cargo_semver_errors(channel, version, label):
    with pytest.raises(rust_version.VersionError):
        rust_version.to_cargo_semver(channel=channel, version=version, label=label)


def test_replace_workspace_package_version_preserves_deps():
    src = (
        "[workspace]\n"
        'members = ["crates/a"]\n'
        "\n"
        "[workspace.package]\n"
        'version = "0.1.0"\n'
        'edition = "2024"\n'
        "\n"
        "[workspace.dependencies]\n"
        'serde = { version = "1.0", features = ["derive"] }\n'
    )
    updated, section = rust_version.replace_manifest_version(src, "0.2.0-dev.3+g1234567")
    assert section == "workspace.package"
    assert 'version = "0.2.0-dev.3+g1234567"' in updated
    assert 'serde = { version = "1.0", features = ["derive"] }' in updated


def test_replace_single_package_version_preserves_crlf():
    src = '[package]\r\nname = "app"\r\nversion = "0.1.0"\r\n'
    updated, section = rust_version.replace_manifest_version(src, "1.2.3")
    assert section == "package"
    assert updated == '[package]\r\nname = "app"\r\nversion = "1.2.3"\r\n'


def test_replace_fails_when_only_workspace_inherited():
    src = '[package]\nname = "app"\nversion.workspace = true\n'
    with pytest.raises(rust_version.VersionError):
        rust_version.replace_manifest_version(src, "0.2.0")


def test_cli_semver_and_sync(tmp_path, capsys):
    out_file = tmp_path / "github_output"
    rc = rust_version.main(
        ["semver", "--channel", "dev", "--label", "v0.3.0.dev2-gabc1234", "--github-output", str(out_file)]
    )
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["cargo_version"] == "0.3.0-dev.2+gabc1234"
    assert out_file.read_text(encoding="utf-8") == "cargo_version=0.3.0-dev.2+gabc1234\n"

    manifest = tmp_path / "Cargo.toml"
    manifest.write_text('[package]\nname = "x"\nversion = "0.1.0"\n', encoding="utf-8")
    rc = rust_version.main(["sync", "--manifest", str(manifest), "--version", "0.3.0", "--dry-run"])
    assert rc == 0
    assert 'version = "0.1.0"' in manifest.read_text(encoding="utf-8")
    capsys.readouterr()

    rc = rust_version.main(["sync", "--manifest", str(manifest), "--version", "0.3.0"])
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["changed"] is True
    assert 'version = "0.3.0"' in manifest.read_text(encoding="utf-8")
