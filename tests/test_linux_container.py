"""linux_container.py 테스트: 미러 판정과 CLI 출력(GITHUB_OUTPUT 계약)을 검증."""

from __future__ import annotations

import http.server
import importlib.util
import json
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "linux_container.py"
spec = importlib.util.spec_from_file_location("linux_container_tool", SCRIPT)
assert spec and spec.loader
lc = importlib.util.module_from_spec(spec)
sys.modules["linux_container_tool"] = lc
spec.loader.exec_module(lc)

QUAY = "quay.io/pypa/manylinux_2_28_x86_64"


def ok_probe(_mirror: str) -> str:
    return ""


@pytest.mark.parametrize(
    ("image", "mirror", "same", "probe_reason", "want", "mirrored"),
    [
        (
            QUAY,
            "cache.local:5000",
            True,
            "",
            "cache.local:5000/pypa/manylinux_2_28_x86_64",
            True,
        ),
        (QUAY, "", True, "", QUAY, False),
        (QUAY, "  ", True, "", QUAY, False),
        (QUAY, "http://cache.local:5000", True, "", QUAY, False),
        ("ghcr.io/x/y:1", "cache.local:5000", True, "", "ghcr.io/x/y:1", False),
        (QUAY, "cache.local:5000", False, "", QUAY, False),
        (QUAY, "cache.local:5000", True, "미러 접속 실패: URLError", QUAY, False),
    ],
)
def test_given_inputs_when_decide_then_image(
    image, mirror, same, probe_reason, want, mirrored
):
    got = lc.decide(image, mirror, same, lambda _m: probe_reason)
    assert (got["image"], got["mirrored"]) == (want, mirrored)
    assert got["reason"]


def test_given_registry_like_server_when_probe_then_ok_and_401_counts_as_up():
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(401 if self.path == "/v2/" else 404)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        assert lc.probe(f"127.0.0.1:{srv.server_port}", 3) == ""
    finally:
        srv.shutdown()


def test_given_closed_port_when_probe_then_reason():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    assert lc.probe(f"127.0.0.1:{port}", 1).startswith("미러 접속 실패")


def test_cli_writes_output_and_summary_and_falls_back(tmp_path):
    out = tmp_path / "out"
    summ = tmp_path / "summary"
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    r = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--image",
            QUAY,
            "--mirror",
            f"127.0.0.1:{port}",
            "--same-runner",
            "--timeout",
            "1",
            "--github-output",
            str(out),
            "--summary",
            str(summ),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=30,
    )
    assert json.loads(r.stdout)["image"] == QUAY
    assert out.read_text(encoding="utf-8") == f"linux_container={QUAY}\n"
    assert QUAY in summ.read_text(encoding="utf-8")


def test_cli_empty_image_is_usage_error():
    r = subprocess.run(
        [sys.executable, str(SCRIPT), "--image", " "],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert r.returncode == 2


def test_output_name_option_changes_github_output_key(tmp_path):
    out = tmp_path / "out"
    code = lc.main(
        ["--image", "quay.io/pypa/x", "--output-name", "linux_arm64_container", "--github-output", str(out)]
    )
    assert code == 0
    assert out.read_text(encoding="utf-8") == "linux_arm64_container=quay.io/pypa/x\n"
