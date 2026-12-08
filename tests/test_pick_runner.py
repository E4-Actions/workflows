"""pick_runner.py 테스트: 응답 본문 → map·source 판정과 GitHub 파일 명령 출력(CLI 계약)을 검증."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT = (
    Path(__file__).resolve().parent.parent
    / "actions"
    / "pick-runner"
    / "pick_runner.py"
)
spec = importlib.util.spec_from_file_location("pick_runner_tool", SCRIPT)
assert spec and spec.loader
pick_runner = importlib.util.module_from_spec(spec)
sys.modules["pick_runner_tool"] = pick_runner
spec.loader.exec_module(pick_runner)

DEFAULT = {
    "linux": "ubuntu-latest",
    "linux-large": "ubuntu-latest",
    "windows": "windows-latest",
}
CLUSTER = {
    "linux": "my-linux-small",
    "linux-large": "my-linux-large",
    "windows": "windows-latest",
}


def run_cli(tmp_path: Path, capsys, body: bytes | None, curl_exit: str, url_set: bool):
    """CLI 를 실행해 (GITHUB_OUTPUT 키값, 요약 내용, stdout 줄들) 을 돌려준다."""
    args = ["--curl-exit", curl_exit, "--url-set" if url_set else "--no-url"]
    if body is not None:
        body_file = tmp_path / "body"
        body_file.write_bytes(body)
        args += ["--body", str(body_file)]
    else:
        args += ["--body", str(tmp_path / "missing")]
    out_file = tmp_path / "out"
    summary_file = tmp_path / "summary"
    args += ["--github-output", str(out_file), "--summary", str(summary_file)]
    assert pick_runner.main(args) == 0
    outputs = dict(
        line.split("=", 1) for line in out_file.read_text("utf-8").splitlines()
    )
    return (
        outputs,
        summary_file.read_text("utf-8"),
        capsys.readouterr().out.splitlines(),
    )


@pytest.mark.parametrize(
    ("body", "expected_map", "source"),
    [
        (json.dumps(CLUSTER).encode(), CLUSTER, "cluster"),
        # 모르는 역할(응답에 없음)은 기본값, 응답에만 있는 역할은 버린다
        (
            b'{"linux":"my-linux-small","gpu":"my-gpu"}',
            {**DEFAULT, "linux": "my-linux-small"},
            "cluster",
        ),
        # 패턴에 어긋난 값(공백·식 주입·너무 긺·숫자)은 기본값
        (
            json.dumps(
                {"linux": "arc linux", "linux-large": "${{ x }}", "windows": "a" * 65}
            ).encode(),
            DEFAULT,
            "fallback",
        ),
        (b'{"linux": 3, "windows": "-bad"}', DEFAULT, "fallback"),
        (
            b'{"linux":"a' + b"b" * 63 + b'"}',
            {**DEFAULT, "linux": "a" + "b" * 63},
            "cluster",
        ),
        (b"[]", DEFAULT, "fallback"),
        (b"not json", DEFAULT, "fallback"),
        (b"\xff\xfe", DEFAULT, "fallback"),
        (b"{}", DEFAULT, "fallback"),
        (
            b'{"linux":"my-linux-small","pad":"' + b"x" * 4096 + b'"}',
            DEFAULT,
            "fallback",
        ),
    ],
)
def test_resolve(body, expected_map, source):
    outcome = pick_runner.resolve(body)
    assert outcome["map"] == expected_map
    assert outcome["source"] == source


def test_body_at_limit_is_accepted():
    body = b'{"linux":"my-linux-small"}'
    body += b" " * (4096 - len(body))
    assert pick_runner.resolve(body)["source"] == "cluster"


def test_cli_cluster_writes_one_line_map_and_table(tmp_path, capsys):
    outputs, summary, stdout = run_cli(
        tmp_path, capsys, json.dumps(CLUSTER).encode(), "0", True
    )
    assert outputs["source"] == "cluster"
    assert json.loads(outputs["map"]) == CLUSTER
    assert "\n" not in outputs["map"]
    assert "| linux | `my-linux-small` |" in summary
    assert not any(line.startswith("::warning") for line in stdout)


def test_cli_curl_failure_warns_and_falls_back(tmp_path, capsys):
    # curl 이 실패하면(28 = 시간 초과) 파일에 남은 조각이 있어도 읽지 않는다
    outputs, _, stdout = run_cli(
        tmp_path, capsys, json.dumps(CLUSTER).encode(), "28", True
    )
    assert outputs["source"] == "fallback"
    assert json.loads(outputs["map"]) == DEFAULT
    assert any(line.startswith("::warning") for line in stdout)


def test_cli_without_url_falls_back_silently(tmp_path, capsys):
    outputs, _, stdout = run_cli(tmp_path, capsys, None, "skip", False)
    assert outputs["source"] == "fallback"
    assert json.loads(outputs["map"]) == DEFAULT
    assert not any(line.startswith("::warning") for line in stdout)


def test_cli_invalid_body_with_url_warns(tmp_path, capsys):
    outputs, _, stdout = run_cli(tmp_path, capsys, b"<html>", "0", True)
    assert outputs["source"] == "fallback"
    assert any(line.startswith("::warning") for line in stdout)
