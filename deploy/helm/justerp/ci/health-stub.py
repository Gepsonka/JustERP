"""Stub api/auth server: `GET /health` -> 200 `{"status": "ok"}`, else 404.

Listens on `$PORT` (the backend stub's api role) or `$AUTH_PORT` (the auth
stub, configured like the real sidecar), default 8000.
"""

import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer


class Handler(BaseHTTPRequestHandler):
    """Health endpoint of the stub API server."""

    def do_GET(self) -> None:
        """Answer `GET /health` with 200 `{"status": "ok"}`, anything else with 404."""
        if self.path == "/health":
            body = json.dumps({"status": "ok"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, *args: object) -> None:
        """Silence the default per-request access log."""


def _port() -> int:
    try:
        return int(os.environ.get("PORT") or os.environ.get("AUTH_PORT") or "8000")
    except ValueError:
        return 8000


if __name__ == "__main__":
    HTTPServer(("0.0.0.0", _port()), Handler).serve_forever()  # noqa: S104 the container stub must listen on every interface
