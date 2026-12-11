"""pick_runner.py 테스트: 응답 본문 → map·source 판정과 GitHub 파일 명령 출력(CLI 계약)을 검증."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import threading
import time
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
    "windows-large": "windows-latest",
}
CLUSTER = {
    "linux": "my-linux-small",
    "linux-large": "my-linux-large",
    "windows": "windows-latest",
    "windows-large": "my-win-large",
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


# --- 셸 경로(action.yml 의 run 스크립트를 GitHub 의 bash 호출 방식 그대로 실행) ---

ACTION_DIR = SCRIPT.parent
SERVER_SPEC = importlib.util.spec_from_file_location(
    "pick_runner_status_server",
    Path(__file__).resolve().parent / "data" / "status_server.py",
)
assert SERVER_SPEC and SERVER_SPEC.loader
status_server = importlib.util.module_from_spec(SERVER_SPEC)
SERVER_SPEC.loader.exec_module(status_server)


def action_script() -> str:
    """action.yml 의 첫 run 블록(8칸 들여쓰기)을 꺼낸다."""
    lines = (ACTION_DIR / "action.yml").read_text(encoding="utf-8").splitlines()
    start = lines.index("      run: |") + 1
    body = []
    for line in lines[start:]:
        if line and not line.startswith("        "):
            break
        body.append(line[8:])
    return "\n".join(body) + "\n"


@pytest.fixture(scope="module")
def server():
    srv = status_server.serve(0)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def run_action(tmp_path: Path, url: str, timeout: str = "5"):
    """(GITHUB_OUTPUT 키값, stdout, 걸린 초)."""
    out = tmp_path / "out"
    out.write_text("", encoding="utf-8")
    env = {
        **os.environ,
        "STATUS_URL": url,
        "TIMEOUT": timeout,
        "GITHUB_ACTION_PATH": str(ACTION_DIR),
        "GITHUB_OUTPUT": str(out),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        "RUNNER_TEMP": str(tmp_path),
    }
    start = time.monotonic()
    proc = subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", action_script()],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    elapsed = time.monotonic() - start
    assert proc.returncode == 0, proc.stderr
    assert not list(tmp_path.glob("pick-runner-*")), "응답 임시 파일이 남음"
    outputs = dict(line.split("=", 1) for line in out.read_text("utf-8").splitlines())
    return outputs, proc.stdout, elapsed


needs_shell = pytest.mark.skipif(
    not (shutil.which("bash") and shutil.which("curl")), reason="bash·curl 필요"
)
PARTIAL = {**DEFAULT, "linux": "my-linux-small"}


@needs_shell
def test_shell_cluster(tmp_path, server):
    outputs, stdout, _ = run_action(tmp_path, f"{server}/runners")
    assert (json.loads(outputs["map"]), outputs["source"]) == (PARTIAL, "cluster")
    assert "::warning" not in stdout


@needs_shell
@pytest.mark.parametrize(
    ("path", "max_sec"),
    [
        (
            "/retry-after",
            3,
        ),  # 503 + Retry-After: 20 이어도 기다리지 않음(시도 2회 + 1초)
        ("/big", 3),  # 4KB 초과(curl 63)
        ("/missing", 3),  # 404
    ],
)
def test_shell_failures_fall_back_fast_with_warning(tmp_path, server, path, max_sec):
    outputs, stdout, elapsed = run_action(tmp_path, f"{server}{path}")
    assert (json.loads(outputs["map"]), outputs["source"]) == (DEFAULT, "fallback")
    assert "::warning title=pick-runner::" in stdout
    assert elapsed < max_sec


@needs_shell
@pytest.mark.parametrize(
    ("timeout", "low", "high"),
    [
        ("1", 2.5, 4.5),  # 1 + 1 + 1
        ("7", 9.5, 11.5),  # 4.5 로 줄임: 4.5 + 1 + 4.5
    ],
)
def test_shell_timeout_bounds_total_time(tmp_path, server, timeout, low, high):
    outputs, stdout, elapsed = run_action(tmp_path, f"{server}/slow", timeout)
    assert outputs["source"] == "fallback"
    assert low < elapsed < high
    assert "timeout 은" not in stdout


@needs_shell
@pytest.mark.parametrize("timeout", ["1.5", "0", ""])
def test_shell_invalid_timeout_warns(tmp_path, server, timeout):
    # 곧바로 실패하는 주소로 돌려 경고만 본다(시간 상한은 위 시험이 본다)
    outputs, stdout, _ = run_action(tmp_path, f"{server}/missing", timeout)
    assert outputs["source"] == "fallback"
    assert "::warning title=pick-runner::timeout 은" in stdout


@needs_shell
def test_shell_empty_url_is_silent(tmp_path):
    outputs, stdout, elapsed = run_action(tmp_path, "")
    assert (json.loads(outputs["map"]), outputs["source"]) == (DEFAULT, "fallback")
    assert "::warning" not in stdout
    assert elapsed < 2
