"""Tiny web server so Render sees an open port and cron-job.org has
something to ping. Uses only the standard library."""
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

            # Keep Render and cron-job.org probes deliberately tiny. Some
            # uptime providers reject otherwise healthy endpoints when their
            # response body exceeds a configured response-size limit.
            if path in ("/", "/health"):
                code = 200
                content_type = "text/plain; charset=utf-8"
                body = b"ok"
            else:
                snap = health.snapshot()
                code = 200
                if path == "/status" and snap["telegram"] != "connected":
                    code = 503
                content_type = "application/json; charset=utf-8"
                body = json.dumps(snap, separators=(",", ":")).encode("utf-8")

            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if not head_only:
                self.wfile.write(body)

        def do_GET(self):
            self._respond(False)

        def do_HEAD(self):
            self._respond(True)

        def log_message(self, *args):  # keep the logs clean
            pass

    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, name="health", daemon=True).start()
    return server
