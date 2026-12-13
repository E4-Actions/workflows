#!/usr/bin/env python3
"""pick-runner 셸 경로 시험용 가짜 러너 상태 서버(표준 라이브러리만, 127.0.0.1 전용).

경로: `/runners`(정상 JSON 객체), `/retry-after`(503 + `Retry-After: 20`), `/big`(5000 바이트),
`/partial`(역할 일부 누락·값 오류), `/slow`(30초 뒤 응답). 그 밖은 404.

예: python3 status_server.py --port 18765
"""

from __future__ import annotations

import argparse
import http.server
import sys
import time

RUNNERS = (
    b'{"linux":"my-linux-small","linux-large":"my-linux-large","windows":"my-win",'
    b'"windows-large":"my-win-large","gpu":"x"}'
)
PARTIAL = b'{"linux":"my-linux-small","linux-large":"bad label","gpu":"x"}'
SLOW_SEC = 30


class Handler(http.server.BaseHTTPRequestHandler):
    """경로별 고정 응답."""

    def do_GET(self) -> None:
        if self.path == "/runners":
            self._send(200, RUNNERS)
        elif self.path == "/partial":
            self._send(200, PARTIAL)
        elif self.path == "/retry-after":
            self._send(503, b"busy", {"Retry-After": "20"})
        elif self.path == "/big":
            self._send(200, b"x" * 5000)
        elif self.path == "/slow":
            time.sleep(SLOW_SEC)
            self._send(200, RUNNERS)
        else:
            self._send(404, b"not found")

    def _send(
        self, code: int, body: bytes, headers: dict[str, str] | None = None
    ) -> None:
        try:
            self.send_response(code)
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass  # 클라이언트가 시간 초과로 먼저 끊음

    def log_message(self, format: str, *args: object) -> None:
        pass


def serve(port: int) -> http.server.ThreadingHTTPServer:
    """127.0.0.1:<port> 서버(port 0 이면 빈 포트). 호출 쪽이 serve_forever 를 돌린다."""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    return server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="pick-runner 시험용 가짜 상태 서버")
    parser.add_argument("--port", type=int, default=18765)
    args = parser.parse_args(argv)
    serve(args.port).serve_forever()
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    sys.exit(main())
