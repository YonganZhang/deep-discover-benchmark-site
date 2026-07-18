from __future__ import annotations

import hmac
import json
import mimetypes
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .config import Settings
from .engine import BenchmarkEngine, TriggerRejected
from .snapshot import install_bundled_snapshot, write_snapshot
from .storage import Store, utc_now


class Runtime:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.store = Store(settings.data_dir)
        if not self.store.snapshots():
            if install_bundled_snapshot(
                self.store, settings.project_root
            ) is None:
                write_snapshot(
                    self.store,
                    settings.project_root,
                )
        self.engine = BenchmarkEngine(settings, self.store)
        self.log_path = settings.data_dir / "service-audit.jsonl"
        self._log_lock = threading.Lock()

    def log(self, event: dict[str, Any]) -> None:
        payload = {"timestamp": utc_now(), **event}
        with self._log_lock, self.log_path.open(
            "a", encoding="utf-8"
        ) as handle:
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")


class BenchmarkHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], runtime: Runtime):
        self.runtime = runtime
        super().__init__(address, BenchmarkHandler)

    def server_close(self) -> None:
        self.runtime.engine.stop()
        super().server_close()


class BenchmarkHandler(BaseHTTPRequestHandler):
    server: BenchmarkHTTPServer
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        self.server.runtime.log(
            {
                "event": "http_request",
                "client": self.client_address[0],
                "method": self.command,
                "path": urlparse(self.path).path,
                "message": format % args,
            }
        )

    def end_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; connect-src 'self'; base-uri 'none'; "
            "form-action 'self'; frame-ancestors 'none'",
        )
        super().end_headers()

    def json_response(
        self, payload: Any, status: int = HTTPStatus.OK
    ) -> None:
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(encoded)

    def error_response(self, status: int, code: str, message: str) -> None:
        self.json_response(
            {"error": {"code": code, "message": message}}, status
        )

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        try:
            if path == "/healthz":
                self.json_response(
                    {
                        "status": "ok",
                        "enabled": self.server.runtime.settings.enabled,
                    }
                )
            elif path == "/api/status":
                self.json_response(self.server.runtime.engine.status())
            elif path == "/api/snapshot":
                self.json_response(
                    self.server.runtime.store.latest_snapshot(
                        approved_only=True
                    )
                )
            elif path == "/api/history":
                self.json_response(
                    {
                        "snapshots": self.server.runtime.store.snapshots(),
                        "runs": self.server.runtime.store.recent_runs(),
                    }
                )
            elif path == "/api/diagnostics":
                snapshot = self.server.runtime.store.latest_snapshot(
                    approved_only=True
                )
                self.json_response(
                    {
                        "provider_diagnostics": snapshot["operations"][
                            "provider_diagnostics"
                        ],
                        "reliability": snapshot["operations"]["reliability"],
                        "main_leaderboard_separation": (
                            "Provider diagnostics and mock snapshots never "
                            "enter the approved main leaderboard."
                        ),
                    }
                )
            elif path.startswith("/api/runs/"):
                run_id = path.rsplit("/", 1)[-1]
                run = self.server.runtime.store.get_run(run_id)
                if not run:
                    self.error_response(404, "run_not_found", "run not found")
                else:
                    self.json_response(run)
            elif path == "/" or path.startswith("/static/"):
                self.serve_static(path)
            else:
                self.error_response(404, "not_found", "resource not found")
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            self.server.runtime.log(
                {
                    "event": "request_failure",
                    "method": self.command,
                    "path": path,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
            self.error_response(500, "internal_error", "internal server error")

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if path != "/api/trigger":
            self.error_response(404, "not_found", "resource not found")
            return
        runtime = self.server.runtime
        if not runtime.settings.admin_token:
            self.error_response(
                503,
                "admin_token_not_configured",
                "manual trigger is unavailable until an admin token is set",
            )
            return
        authorization = self.headers.get("Authorization", "")
        expected = f"Bearer {runtime.settings.admin_token}"
        if not hmac.compare_digest(authorization, expected):
            self.error_response(401, "unauthorized", "invalid admin token")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length > 16_384:
                self.error_response(413, "payload_too_large", "payload too large")
                return
            body = self.rfile.read(length) if length else b"{}"
            payload = json.loads(body)
            run, created = runtime.engine.submit(
                idempotency_key=str(
                    payload.get("idempotency_key", "")
                ).strip(),
                trigger_kind="manual",
                requested_mode=payload.get("mode"),
            )
            runtime.log(
                {
                    "event": "manual_trigger",
                    "run_id": run["run_id"],
                    "created": created,
                    "mode": run["mode"],
                }
            )
            self.json_response(
                {"run": run, "created": created},
                HTTPStatus.ACCEPTED if created else HTTPStatus.OK,
            )
        except TriggerRejected as exc:
            self.error_response(exc.http_status, exc.code, str(exc))
        except json.JSONDecodeError:
            self.error_response(400, "invalid_json", "request body is not JSON")
        except Exception as exc:
            runtime.log(
                {
                    "event": "trigger_failure",
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
            self.error_response(500, "internal_error", "internal server error")

    def serve_static(self, request_path: str) -> None:
        relative = (
            "index.html"
            if request_path == "/"
            else request_path.removeprefix("/static/")
        )
        static_root = self.server.runtime.settings.static_dir.resolve()
        target = (static_root / relative).resolve()
        if static_root not in target.parents and target != static_root:
            self.error_response(403, "forbidden", "invalid static path")
            return
        if not target.is_file():
            self.error_response(404, "not_found", "static asset not found")
            return
        encoded = target.read_bytes()
        media_type = mimetypes.guess_type(target.name)[0] or (
            "application/octet-stream"
        )
        self.send_response(200)
        self.send_header("Content-Type", f"{media_type}; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header(
            "Cache-Control",
            (
                "public, max-age=0, must-revalidate, no-transform"
                if target.name == "index.html"
                else "public, max-age=3600"
            ),
        )
        self.end_headers()
        self.wfile.write(encoded)


def create_server(
    settings: Settings, host: str = "127.0.0.1", port: int = 8765
) -> BenchmarkHTTPServer:
    runtime = Runtime(settings)
    server = BenchmarkHTTPServer((host, port), runtime)
    runtime.engine.start_scheduler()
    runtime.log(
        {
            "event": "service_start",
            "host": host,
            "port": server.server_address[1],
            "enabled": settings.enabled,
            "scheduler_active": runtime.engine.scheduler_active,
            "run_mode": settings.run_mode,
        }
    )
    return server
