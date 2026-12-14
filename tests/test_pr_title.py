"""pr-title.yml 의 검사 스크립트 시험: 러너 로캘과 상관없이 제목 길이를 글자 수로 센다."""

from __future__ import annotations

import os
import subprocess
import textwrap
from pathlib import Path

import pytest

WF = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "pr-title.yml"
SCRIPT = textwrap.dedent(WF.read_text(encoding="utf-8").split("        run: |\n", 1)[1])
PREFIX = "fix: "


@pytest.mark.parametrize("locale", ["C", "C.UTF-8"])
@pytest.mark.parametrize(
    ("title", "code"),
    [
        (PREFIX + "가" * (100 - len(PREFIX)), 0),
        (PREFIX + "가" * (101 - len(PREFIX)), 1),
        (PREFIX + "a" * (101 - len(PREFIX)), 1),
        ("제목만 있음", 1),
        ("", 1),
    ],
)
def test_title_length_counts_characters(title: str, code: int, locale: str):
    env = {"PATH": os.environ["PATH"], "LC_ALL": locale, "TITLE": title}
    proc = subprocess.run(["bash", "-c", SCRIPT], env=env, capture_output=True, check=False)
    assert proc.returncode == code, proc.stderr.decode("utf-8", "replace")
