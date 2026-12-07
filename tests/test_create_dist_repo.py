"""create_dist_repo.py 테스트: 템플릿 렌더링과 --dry-run(gh 호출 없음)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))
import create_dist_repo


def test_render_full_readme_has_install_commands():
    files = create_dist_repo.render("acme", "app", False, 2026)
    readme = files["README.md"]
    assert "https://github.com/acme/app-dist/releases/latest/download/install.sh | bash" in readme
    assert "-OutFile $env:TEMP\\app-install.ps1 -UseBasicParsing; if ($?) { powershell" in readme
    assert "[Net.ServicePointManager]::SecurityProtocol = 'Tls12';" in readme
    assert "<!--" not in readme and "{name}" not in readme and "{{" not in readme


def test_render_library_readme_has_no_install_section():
    readme = create_dist_repo.render("acme", "lib", True, 2026)["README.md"]
    assert "install.sh" not in readme and "## 설치" not in readme
    assert "SHA256SUMS" in readme and "<!--" not in readme


def test_license_has_both_languages_and_holder():
    text = create_dist_repo.render("acme", "app", False, 2026)["LICENSE"]
    assert "2026 acme" in text and "[한국어]" in text and "[English]" in text


def test_dry_run_prints_plan_and_calls_nothing(monkeypatch, capsys):
    def forbid(*a, **k):
        raise AssertionError("dry-run 에서 외부 명령 호출")

    monkeypatch.setattr(subprocess, "run", forbid)
    code = create_dist_repo.main(["--owner", "acme", "--name", "app", "--dry-run"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and out["repo"] == "acme/app-dist" and out["visibility"] == "public"


def test_existing_repo_is_skipped(monkeypatch, capsys):
    calls = []

    def fake(cmd, **kw):
        calls.append(cmd[:3])
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake)
    assert create_dist_repo.main(["--owner", "acme", "--name", "app"]) == 0
    assert json.loads(capsys.readouterr().out)["action"].startswith("skipped")
    assert calls == [["gh", "repo", "view"]]


def test_bad_name_is_usage_error():
    with pytest.raises(SystemExit) as exc:
        create_dist_repo.main(["--owner", "acme", "--name", "a/b", "--dry-run"])
    assert exc.value.code == 2
