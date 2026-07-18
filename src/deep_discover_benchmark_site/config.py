from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def env_bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    normalized = value.strip().casefold()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be a boolean, got {value!r}")


def discover_project_root(start: Path | None = None) -> Path:
    candidate = (start or Path.cwd()).resolve()
    for path in (candidate, *candidate.parents):
        if (path / "_data" / "benchmark-v4.1").is_dir():
            return path
    raise RuntimeError(
        "project root not found; set BENCHMARK_PROJECT_ROOT to a directory "
        "containing _data/benchmark-v4.1"
    )


@dataclass(frozen=True)
class Settings:
    project_root: Path
    data_dir: Path
    static_dir: Path
    enabled: bool = False
    run_mode: str = "dry-run"
    interval_hours: float = 24.0
    scheduler_poll_seconds: float = 60.0
    daily_cost_limit_cny: float = 100.0
    global_cost_hard_stop_cny: float = 5000.0
    estimated_run_cost_cny: float = 50.0
    max_retries: int = 2
    command_timeout_seconds: int = 21_600
    run_command: str = ""
    admin_token: str = ""

    @classmethod
    def from_env(
        cls,
        project_root: Path | None = None,
        data_dir: Path | None = None,
        static_dir: Path | None = None,
    ) -> "Settings":
        root = discover_project_root(
            project_root
            or (
                Path(os.environ["BENCHMARK_PROJECT_ROOT"])
                if os.environ.get("BENCHMARK_PROJECT_ROOT")
                else None
            )
        )
        package_static = Path(__file__).resolve().parent / "static"
        mode = os.environ.get("BENCHMARK_RUN_MODE", "dry-run").strip()
        if mode not in {"dry-run", "mock", "live"}:
            raise ValueError(
                "BENCHMARK_RUN_MODE must be dry-run, mock, or live"
            )
        interval = float(os.environ.get("BENCHMARK_INTERVAL_HOURS", "24"))
        if interval < 24:
            raise ValueError("BENCHMARK_INTERVAL_HOURS cannot be below 24")
        limit = float(
            os.environ.get("BENCHMARK_DAILY_COST_LIMIT_CNY", "100")
        )
        estimate = float(
            os.environ.get("BENCHMARK_ESTIMATED_RUN_COST_CNY", "50")
        )
        if limit < 0 or estimate < 0:
            raise ValueError("benchmark cost limits cannot be negative")
        return cls(
            project_root=root,
            data_dir=(
                data_dir
                or (
                    Path(os.environ["BENCHMARK_DATA_DIR"])
                    if os.environ.get("BENCHMARK_DATA_DIR")
                    else root / "_data" / "benchmark-v4.1" / "website"
                )
            ).resolve(),
            static_dir=(static_dir or package_static).resolve(),
            enabled=env_bool("BENCHMARK_ENABLED", False),
            run_mode=mode,
            interval_hours=interval,
            scheduler_poll_seconds=max(
                1.0,
                float(
                    os.environ.get(
                        "BENCHMARK_SCHEDULER_POLL_SECONDS", "60"
                    )
                ),
            ),
            daily_cost_limit_cny=limit,
            global_cost_hard_stop_cny=float(
                os.environ.get(
                    "BENCHMARK_GLOBAL_COST_HARD_STOP_CNY", "5000"
                )
            ),
            estimated_run_cost_cny=estimate,
            max_retries=max(
                0, int(os.environ.get("BENCHMARK_MAX_RETRIES", "2"))
            ),
            command_timeout_seconds=max(
                60,
                int(
                    os.environ.get(
                        "BENCHMARK_COMMAND_TIMEOUT_SECONDS", "21600"
                    )
                ),
            ),
            run_command=os.environ.get("BENCHMARK_RUN_COMMAND", "").strip(),
            admin_token=os.environ.get("BENCHMARK_ADMIN_TOKEN", "").strip(),
        )
