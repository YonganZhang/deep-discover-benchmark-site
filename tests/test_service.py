from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from deep_discover_benchmark_site.app import create_server
from deep_discover_benchmark_site.config import Settings
from deep_discover_benchmark_site.engine import BenchmarkEngine, TriggerRejected
from deep_discover_benchmark_site.snapshot import write_snapshot
from deep_discover_benchmark_site.storage import Store


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
ROOT = (
    PACKAGE_ROOT.parents[1]
    if PACKAGE_ROOT.parent.name == "_code"
    else PACKAGE_ROOT
)
STATIC = (
    PACKAGE_ROOT / "src" / "deep_discover_benchmark_site" / "static"
)


def settings(tmp_path: Path, **overrides) -> Settings:
    values = {
        "project_root": ROOT,
        "data_dir": tmp_path / "website",
        "static_dir": STATIC,
        "enabled": False,
        "run_mode": "dry-run",
        "interval_hours": 24.0,
        "scheduler_poll_seconds": 3600.0,
        "daily_cost_limit_cny": 100.0,
        "global_cost_hard_stop_cny": 5000.0,
        "estimated_run_cost_cny": 10.0,
        "max_retries": 1,
        "command_timeout_seconds": 60,
        "run_command": "",
        "admin_token": "test-token",
    }
    values.update(overrides)
    return Settings(**values)


class RunningServer:
    def __init__(self, config: Settings):
        self.server = create_server(config, port=0)
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True
        )
        self.thread.start()
        host, port = self.server.server_address
        self.url = f"http://{host}:{port}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)


def request(
    url: str,
    path: str,
    method: str = "GET",
    body: dict | None = None,
    token: str | None = None,
) -> tuple[int, dict | str, dict]:
    data = json.dumps(body).encode() if body is not None else None
    headers = {}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        f"{url}{path}", data=data, headers=headers, method=method
    )
    try:
        response = urllib.request.urlopen(req, timeout=5)
    except urllib.error.HTTPError as exc:
        response = exc
    content = response.read()
    media_type = response.headers.get("Content-Type", "")
    payload = (
        json.loads(content)
        if "application/json" in media_type
        else content.decode()
    )
    return response.status, payload, dict(response.headers)


def wait_for_terminal(url: str, run_id: str) -> dict:
    for _ in range(100):
        status, payload, _ = request(url, f"/api/runs/{run_id}")
        assert status == 200
        if payload["status"] not in {"queued", "running", "retrying"}:
            return payload
        time.sleep(0.02)
    raise AssertionError("run did not reach terminal status")


def test_disabled_is_the_default_and_starts_no_scheduler_or_runner(
    tmp_path: Path,
) -> None:
    app = RunningServer(settings(tmp_path))
    try:
        status, payload, _ = request(app.url, "/api/status")
        assert status == 200
        assert payload["enabled"] is False
        assert payload["scheduler_active"] is False
        assert payload["api_calls_possible"] is False
        status, payload, _ = request(
            app.url,
            "/api/trigger",
            method="POST",
            body={"idempotency_key": "disabled-attempt"},
            token="test-token",
        )
        assert status == 409
        assert payload["error"]["code"] == "benchmark_disabled"
        assert app.server.runtime.store.recent_runs() == []
    finally:
        app.close()


def test_public_snapshot_and_static_site_expose_only_approved_main(
    tmp_path: Path,
) -> None:
    app = RunningServer(settings(tmp_path))
    try:
        status, snapshot, _ = request(app.url, "/api/snapshot")
        assert status == 200
        assert snapshot["approved_main"] is True
        assert snapshot["status"] == "complete_ai_adjudicated_frozen"
        assert snapshot["headline"]["models"] == 9
        assert snapshot["headline"]["answers"] == 2700
        status, html, headers = request(app.url, "/")
        assert status == 200
        assert "Deep Discover Benchmark" in html
        assert "Content-Security-Policy" in headers
        assert headers["Cache-Control"] == (
            "public, max-age=0, must-revalidate, no-transform"
        )
    finally:
        app.close()


def test_manual_mock_trigger_is_idempotent_cost_free_and_daily_bounded(
    tmp_path: Path,
) -> None:
    app = RunningServer(
        settings(tmp_path, enabled=True, run_mode="mock")
    )
    try:
        status, payload, _ = request(
            app.url,
            "/api/trigger",
            method="POST",
            body={"idempotency_key": "manual-2026-07-19"},
            token="test-token",
        )
        assert status == 202
        run = wait_for_terminal(app.url, payload["run"]["run_id"])
        assert run["status"] == "mock_complete"
        assert run["actual_cost_cny"] == 0

        status, replay, _ = request(
            app.url,
            "/api/trigger",
            method="POST",
            body={"idempotency_key": "manual-2026-07-19"},
            token="test-token",
        )
        assert status == 200
        assert replay["created"] is False
        assert replay["run"]["run_id"] == run["run_id"]

        status, blocked, _ = request(
            app.url,
            "/api/trigger",
            method="POST",
            body={"idempotency_key": "different-key"},
            token="test-token",
        )
        assert status == 429
        assert blocked["error"]["code"] == "interval_not_elapsed"

        _, main, _ = request(app.url, "/api/snapshot")
        assert main["approved_main"] is True
        _, history, _ = request(app.url, "/api/history")
        assert len(history["snapshots"]) == 2
        assert sum(item["approved_main"] for item in history["snapshots"]) == 1
    finally:
        app.close()


def test_scheduler_runs_at_most_once_in_a_24_hour_window(
    tmp_path: Path,
) -> None:
    config = settings(
        tmp_path,
        enabled=True,
        run_mode="mock",
        scheduler_poll_seconds=0.03,
    )
    app = RunningServer(config)
    try:
        time.sleep(0.3)
        runs = app.server.runtime.store.recent_runs()
        assert len(runs) == 1
        assert runs[0]["trigger_kind"] == "scheduler"
        assert runs[0]["status"] == "mock_complete"
        assert app.server.runtime.engine.due_at() is not None
    finally:
        app.close()


def test_daily_cost_preflight_blocks_before_creating_a_run(
    tmp_path: Path,
) -> None:
    store = Store(tmp_path / "website")
    write_snapshot(store, ROOT)
    engine = BenchmarkEngine(
        settings(
            tmp_path,
            enabled=True,
            run_mode="live",
            daily_cost_limit_cny=5,
            estimated_run_cost_cny=6,
            run_command="python3 runner.py",
        ),
        store,
    )
    with pytest.raises(TriggerRejected) as error:
        engine.submit("over-budget")
    assert error.value.code == "daily_cost_limit"
    assert store.recent_runs() == []


def test_active_run_blocks_a_concurrent_trigger(tmp_path: Path) -> None:
    store = Store(tmp_path / "website")
    source = write_snapshot(store, ROOT)
    runner = tmp_path / "slow_runner.py"
    runner.write_text(
        "\n".join(
            [
                "import json, os, pathlib, time",
                "time.sleep(0.25)",
                f"source = pathlib.Path({str(source)!r})",
                "payload = json.loads(source.read_text())",
                "payload['snapshot_id'] = 'concurrency-test-complete'",
                "payload['created_at'] = '2026-07-20T00:00:00+00:00'",
                "target = pathlib.Path(os.environ['BENCHMARK_OUTPUT_DIR']) / 'snapshot.json'",
                "target.write_text(json.dumps(payload))",
                "print(json.dumps({'snapshot_path': str(target), 'actual_cost_cny': 0.0}))",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    engine = BenchmarkEngine(
        settings(
            tmp_path,
            enabled=True,
            run_mode="live",
            run_command=f"python3 {runner}",
        ),
        store,
    )
    first, created = engine.submit("first-key")
    assert created is True
    for _ in range(50):
        if store.active_run() is not None:
            break
        time.sleep(0.01)
    with pytest.raises(TriggerRejected) as error:
        engine.submit("second-key")
    assert error.value.code == "concurrent_run_blocked"
    for _ in range(100):
        current = store.get_run(first["run_id"])
        if current["status"] not in {"queued", "running", "retrying"}:
            break
        time.sleep(0.02)
    assert current["status"] == "complete"
    assert len(store.recent_runs()) == 1
    engine.stop()


def test_live_runner_retries_from_checkpoint_and_requires_complete_snapshot(
    tmp_path: Path,
) -> None:
    store = Store(tmp_path / "website")
    source = write_snapshot(store, ROOT)
    runner = tmp_path / "runner.py"
    runner.write_text(
        "\n".join(
            [
                "import json, os, pathlib, sys",
                "attempt = int(os.environ['BENCHMARK_ATTEMPT'])",
                "checkpoint = pathlib.Path(os.environ['BENCHMARK_CHECKPOINT_PATH'])",
                "assert checkpoint.exists()",
                "if attempt == 1: sys.exit(7)",
                f"source = pathlib.Path({str(source)!r})",
                "payload = json.loads(source.read_text())",
                "payload['snapshot_id'] = 'live-retry-complete'",
                "payload['created_at'] = '2026-07-20T00:00:00+00:00'",
                "target = pathlib.Path(os.environ['BENCHMARK_OUTPUT_DIR']) / 'snapshot.json'",
                "target.write_text(json.dumps(payload))",
                "print(json.dumps({'snapshot_path': str(target), 'actual_cost_cny': 1.25}))",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    engine = BenchmarkEngine(
        settings(
            tmp_path,
            enabled=True,
            run_mode="live",
            run_command=f"python3 {runner}",
        ),
        store,
    )
    run, created = engine.submit("retry-me")
    assert created is True
    for _ in range(100):
        current = store.get_run(run["run_id"])
        if current["status"] not in {"queued", "running", "retrying"}:
            break
        time.sleep(0.03)
    assert current["status"] == "complete"
    assert current["attempts"] == 2
    assert current["actual_cost_cny"] == 1.25
    assert store.latest_snapshot()["snapshot_id"] == "live-retry-complete"
    engine.stop()


def test_static_assets_do_not_use_networkidle_or_external_dependencies() -> None:
    contents = "\n".join(
        path.read_text(encoding="utf-8")
        for path in STATIC.iterdir()
        if path.is_file()
    )
    assert "networkidle" not in contents
    assert "https://" not in contents
    assert "http://" not in contents.replace(
        "http://www.w3.org/2000/svg", ""
    )
