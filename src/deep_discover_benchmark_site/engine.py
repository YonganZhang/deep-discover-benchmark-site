from __future__ import annotations

import fcntl
import csv
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .config import Settings
from .storage import Store, utc_now


class TriggerRejected(RuntimeError):
    def __init__(self, message: str, http_status: int, code: str):
        super().__init__(message)
        self.http_status = http_status
        self.code = code


def parse_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


class BenchmarkEngine:
    def __init__(self, settings: Settings, store: Store):
        self.settings = settings
        self.store = store
        self._thread_lock = threading.Lock()
        self._stop = threading.Event()
        self._scheduler: threading.Thread | None = None
        self._workers: set[threading.Thread] = set()

    @property
    def scheduler_active(self) -> bool:
        return bool(self._scheduler and self._scheduler.is_alive())

    def start_scheduler(self) -> bool:
        if not self.settings.enabled:
            return False
        if self.scheduler_active:
            return True
        self._scheduler = threading.Thread(
            target=self._scheduler_loop,
            name="benchmark-24h-scheduler",
            daemon=True,
        )
        self._scheduler.start()
        return True

    def stop(self) -> None:
        self._stop.set()
        if self._scheduler:
            self._scheduler.join(timeout=3)
        for worker in list(self._workers):
            worker.join(timeout=3)

    def due_at(self) -> datetime | None:
        latest = self.store.latest_counted_run()
        if not latest or not latest.get("finished_at"):
            return None
        return parse_time(latest["finished_at"]) + timedelta(
            hours=self.settings.interval_hours
        )

    def status(self) -> dict[str, Any]:
        due = self.due_at()
        return {
            "enabled": self.settings.enabled,
            "run_mode": self.settings.run_mode,
            "scheduler_active": self.scheduler_active,
            "scheduler_policy": "at_most_once_per_24_hours",
            "interval_hours": self.settings.interval_hours,
            "next_eligible_at": due.isoformat() if due else None,
            "active_run": self.store.active_run(),
            "latest_counted_run": self.store.latest_counted_run(),
            "cost_today_cny": round(self.store.cost_today(), 6),
            "daily_cost_limit_cny": self.settings.daily_cost_limit_cny,
            "goal_cost_cny": round(self.goal_cost(), 6),
            "global_cost_hard_stop_cny": (
                self.settings.global_cost_hard_stop_cny
            ),
            "estimated_run_cost_cny": self.settings.estimated_run_cost_cny,
            "api_calls_possible": bool(
                self.settings.enabled
                and self.settings.run_mode == "live"
                and self.settings.run_command
            ),
            "disabled_guarantee": (
                "When enabled=false, no scheduler thread is started and "
                "trigger requests are rejected before any runner executes."
            ),
        }

    def submit(
        self,
        idempotency_key: str,
        trigger_kind: str = "manual",
        requested_mode: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        if not self.settings.enabled:
            raise TriggerRejected(
                "benchmark execution is disabled",
                409,
                "benchmark_disabled",
            )
        if not idempotency_key.strip():
            raise TriggerRejected(
                "idempotency_key is required", 400, "missing_idempotency_key"
            )
        existing = self.store.get_by_idempotency(idempotency_key)
        if existing:
            return existing, False
        mode = requested_mode or self.settings.run_mode
        if mode not in {"dry-run", "mock", "live"}:
            raise TriggerRejected("invalid run mode", 400, "invalid_mode")
        if mode == "live" and self.settings.run_mode != "live":
            raise TriggerRejected(
                "live execution is not configured",
                409,
                "live_mode_not_configured",
            )
        active = self.store.active_run()
        if active:
            raise TriggerRejected(
                f"run {active['run_id']} is already active",
                409,
                "concurrent_run_blocked",
            )
        due = self.due_at()
        if due and datetime.now(timezone.utc) < due:
            raise TriggerRejected(
                f"next run is eligible at {due.isoformat()}",
                429,
                "interval_not_elapsed",
            )
        projected = self.store.cost_today() + (
            self.settings.estimated_run_cost_cny if mode == "live" else 0.0
        )
        if projected > self.settings.daily_cost_limit_cny:
            raise TriggerRejected(
                "projected run cost exceeds the daily limit",
                429,
                "daily_cost_limit",
            )
        if (
            self.goal_cost()
            + (
                self.settings.estimated_run_cost_cny
                if mode == "live"
                else 0.0
            )
            > self.settings.global_cost_hard_stop_cny
        ):
            raise TriggerRejected(
                "projected run cost exceeds the global hard stop",
                429,
                "global_cost_hard_stop",
            )
        if mode == "live" and not self.settings.run_command:
            raise TriggerRejected(
                "BENCHMARK_RUN_COMMAND is required for live mode",
                409,
                "run_command_missing",
            )
        run, created = self.store.create_run(
            idempotency_key=idempotency_key,
            trigger_kind=trigger_kind,
            mode=mode,
            estimated_cost_cny=(
                self.settings.estimated_run_cost_cny
                if mode == "live"
                else 0.0
            ),
        )
        if not created:
            return run, False
        worker = threading.Thread(
            target=self._execute,
            args=(run["run_id"],),
            name=f"benchmark-worker-{run['run_id']}",
            daemon=True,
        )
        with self._thread_lock:
            self._workers.add(worker)
        worker.start()
        return run, True

    def _scheduler_loop(self) -> None:
        while not self._stop.wait(self.settings.scheduler_poll_seconds):
            if self.store.active_run():
                continue
            due = self.due_at()
            if due and datetime.now(timezone.utc) < due:
                continue
            window = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            try:
                self.submit(
                    idempotency_key=f"auto-{window}",
                    trigger_kind="scheduler",
                )
            except TriggerRejected:
                continue

    def _checkpoint(
        self, run: dict[str, Any], attempt: int, state: str, **extra: Any
    ) -> None:
        path = Path(run["checkpoint_path"])
        payload = {
            "schema_version": "benchmark-run-checkpoint/v1",
            "run_id": run["run_id"],
            "idempotency_key": run["idempotency_key"],
            "attempt": attempt,
            "state": state,
            "updated_at": utc_now(),
            **extra,
        }
        temporary = path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        temporary.replace(path)

    def _execute(self, run_id: str) -> None:
        run = self.store.get_run(run_id)
        if not run:
            return
        lock_path = self.store.data_dir / "execution.lock"
        lock_path.touch(exist_ok=True)
        try:
            with lock_path.open("r+") as lock_handle:
                try:
                    fcntl.flock(
                        lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB
                    )
                except BlockingIOError:
                    self.store.update_run(
                        run_id,
                        status="concurrency_blocked",
                        finished_at=utc_now(),
                        error="another process holds execution.lock",
                    )
                    return
                self._run_locked(run)
        finally:
            current = threading.current_thread()
            with self._thread_lock:
                self._workers.discard(current)

    def _run_locked(self, run: dict[str, Any]) -> None:
        run_id = run["run_id"]
        self.store.update_run(
            run_id, status="running", started_at=utc_now(), attempts=1
        )
        mode = run["mode"]
        if mode == "dry-run":
            self._checkpoint(
                run,
                1,
                "dry_run_complete",
                api_calls=0,
                projected_cost_cny=self.settings.estimated_run_cost_cny,
                live_command_configured=bool(self.settings.run_command),
            )
            self.store.update_run(
                run_id,
                status="dry_run_complete",
                finished_at=utc_now(),
                actual_cost_cny=0.0,
            )
            return
        if mode == "mock":
            self._complete_mock(run)
            return

        last_error = ""
        for attempt in range(1, self.settings.max_retries + 2):
            self.store.update_run(
                run_id,
                status="running" if attempt == 1 else "retrying",
                attempts=attempt,
            )
            self._checkpoint(run, attempt, "runner_started")
            try:
                result = self._run_live_command(run, attempt)
                snapshot_id = self._ingest_live_snapshot(result)
                actual = float(result["actual_cost_cny"])
                if (
                    self.store.cost_today() + actual
                    > self.settings.daily_cost_limit_cny
                ):
                    raise RuntimeError(
                        "reported actual cost violates configured protection"
                    )
                if (
                    self.goal_cost() + actual
                    > self.settings.global_cost_hard_stop_cny
                ):
                    raise RuntimeError(
                        "reported actual cost exceeds global hard stop"
                    )
                self._checkpoint(
                    run,
                    attempt,
                    "complete",
                    snapshot_id=snapshot_id,
                    actual_cost_cny=actual,
                )
                self.store.update_run(
                    run_id,
                    status="complete",
                    finished_at=utc_now(),
                    actual_cost_cny=actual,
                    error=None,
                    snapshot_id=snapshot_id,
                )
                return
            except Exception as exc:  # fail is persisted and bounded
                last_error = f"{type(exc).__name__}: {exc}"
                self._checkpoint(
                    run, attempt, "attempt_failed", error=last_error
                )
                if attempt <= self.settings.max_retries:
                    time.sleep(min(2 ** (attempt - 1), 4))
        self.store.update_run(
            run_id,
            status="failed",
            finished_at=utc_now(),
            error=last_error,
        )

    def _complete_mock(self, run: dict[str, Any]) -> None:
        snapshot = self.store.latest_snapshot(approved_only=True)
        source_snapshot_id = snapshot["snapshot_id"]
        now = utc_now()
        snapshot["snapshot_id"] = (
            f"mock-{run['run_id']}-{hashlib.sha256(now.encode()).hexdigest()[:8]}"
        )
        snapshot["snapshot_kind"] = "diagnostic_mock"
        snapshot["approved_main"] = False
        snapshot["status"] = "mock_complete_not_main_leaderboard"
        snapshot["created_at"] = now
        snapshot["mock_source_snapshot_id"] = source_snapshot_id
        path = self.store.snapshots_dir / f"{snapshot['snapshot_id']}.json"
        encoded = (
            json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n"
        ).encode("utf-8")
        path.write_bytes(encoded)
        self.store.register_snapshot(
            snapshot_id=snapshot["snapshot_id"],
            path=path,
            created_at=now,
            protocol_version=snapshot["protocol_version"],
            approved_main=False,
            sha256=hashlib.sha256(encoded).hexdigest(),
        )
        self._checkpoint(
            run,
            1,
            "mock_complete",
            api_calls=0,
            snapshot_id=snapshot["snapshot_id"],
        )
        self.store.update_run(
            run["run_id"],
            status="mock_complete",
            finished_at=now,
            actual_cost_cny=0.0,
            snapshot_id=snapshot["snapshot_id"],
        )

    def _run_live_command(
        self, run: dict[str, Any], attempt: int
    ) -> dict[str, Any]:
        command = shlex.split(self.settings.run_command)
        if not command:
            raise RuntimeError("empty BENCHMARK_RUN_COMMAND")
        output_dir = self.store.runs_dir / run["run_id"] / "output"
        output_dir.mkdir(parents=True, exist_ok=True)
        environment = os.environ.copy()
        environment.update(
            {
                "BENCHMARK_RUN_ID": run["run_id"],
                "BENCHMARK_IDEMPOTENCY_KEY": run["idempotency_key"],
                "BENCHMARK_ATTEMPT": str(attempt),
                "BENCHMARK_CHECKPOINT_PATH": run["checkpoint_path"],
                "BENCHMARK_OUTPUT_DIR": str(output_dir),
                "BENCHMARK_PROJECT_ROOT": str(self.settings.project_root),
            }
        )
        completed = subprocess.run(
            command,
            cwd=self.settings.project_root,
            env=environment,
            text=True,
            capture_output=True,
            timeout=self.settings.command_timeout_seconds,
            check=False,
        )
        (output_dir / f"attempt-{attempt:02d}.stdout.log").write_text(
            completed.stdout, encoding="utf-8"
        )
        (output_dir / f"attempt-{attempt:02d}.stderr.log").write_text(
            completed.stderr, encoding="utf-8"
        )
        if completed.returncode != 0:
            raise RuntimeError(
                f"runner exited {completed.returncode}; see attempt logs"
            )
        lines = [line for line in completed.stdout.splitlines() if line.strip()]
        if not lines:
            raise RuntimeError("runner returned no JSON receipt")
        receipt = json.loads(lines[-1])
        required = {"snapshot_path", "actual_cost_cny"}
        if not required <= receipt.keys():
            raise RuntimeError(
                f"runner receipt lacks {sorted(required - receipt.keys())}"
            )
        return receipt

    def _ingest_live_snapshot(self, receipt: dict[str, Any]) -> str:
        source = Path(receipt["snapshot_path"])
        if not source.is_absolute():
            source = self.settings.project_root / source
        payload = json.loads(source.read_text(encoding="utf-8"))
        required = {
            "snapshot_id",
            "created_at",
            "protocol_version",
            "approved_main",
            "status",
        }
        if not required <= payload.keys():
            raise RuntimeError(
                f"snapshot lacks {sorted(required - payload.keys())}"
            )
        if payload["approved_main"] is not True:
            raise RuntimeError("live snapshot is not approved for main ranking")
        if payload["status"] != "complete_ai_adjudicated_frozen":
            raise RuntimeError("live snapshot has incomplete adjudication state")
        target = self.store.snapshots_dir / f"{payload['snapshot_id']}.json"
        shutil.copyfile(source, target)
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        self.store.register_snapshot(
            snapshot_id=payload["snapshot_id"],
            path=target,
            created_at=payload["created_at"],
            protocol_version=payload["protocol_version"],
            approved_main=True,
            sha256=digest,
        )
        return str(payload["snapshot_id"])

    def goal_cost(self) -> float:
        ledger = (
            self.settings.project_root
            / "_wiki-methodology"
            / "_top"
            / "_goals"
            / "deep-discover-v4.1-execution"
            / "cost-ledger.csv"
        )
        baseline = 0.0
        if ledger.exists():
            with ledger.open(encoding="utf-8", newline="") as handle:
                baseline = sum(
                    float(row["actual_cost_cny"])
                    for row in csv.DictReader(handle)
                )
        return baseline + self.store.total_run_cost()
