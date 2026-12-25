"""Tiny web server for Render liveness and cron-job.org pings."""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Health:
    def __init__(self):
        self._lock = threading.Lock()
        self._telegram = "starting"
        self._detail = ""
        self._started = time.time()

    def set(self, status: str, detail: str = "") -> None:
        with self._lock:
            self._telegram = status
            self._detail = detail

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "service": "groupguard",
                "telegram": self._telegram,
                "detail": self._detail,
                "uptime_seconds": int(time.time() - self._started),
            }


def start_server(health: Health, port: int) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def _respond(self, head_only: bool) -> None:
            path = self.path.split("?", 1)[0].rstrip("/") or "/"

            # Liveness endpoints never return a document, HTML, JSON, or logs.
            # An empty 200 response is the smallest possible successful probe.
            if path in ("/", "/health", "/ping"):
                code = 200
                body = b""
                content_type = None
            elif path == "/status":
                snap = health.snapshot()
                code = 200 if snap["telegram"] == "connected" else 503
                # Diagnostics are deliberately bounded; this endpoint is not
                # the uptime ping and must never stream arbitrary exception text.
                payload = {
                    "service": "groupguard",
                    "telegram": str(snap["telegram"])[:32],
                    "detail": str(snap["detail"])[:64],
                    "uptime_seconds": snap["uptime_seconds"],
                }
                body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
                content_type = "application/json; charset=utf-8"
            else:
                code = 404
                body = b""
                content_type = None

            self.send_response(code)
            if content_type:
                self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if not head_only and body:
                self.wfile.write(body)

        def do_GET(self):
            self._respond(False)

        def do_HEAD(self):
            self._respond(True)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, name="health", daemon=True).start()
    return server
