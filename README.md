# Deep Discover Benchmark Site

This package serves the frozen storyline-v4.1 benchmark and provides a
default-off, daily-on-demand execution service. It has no runtime dependency
outside Python 3.10+ and does not fetch third-party JavaScript, fonts, or
analytics.

The public repository ships one approved frozen snapshot. It can therefore run
standalone without the private article corpus or raw provider responses.

Public read-only deployment: <https://deep-discover.yongan.site>. Execution is
disabled by default and can be enabled only by the operator.

## Safety contract

- `BENCHMARK_ENABLED=false` is the default.
- When disabled, the server does not create a scheduler thread and rejects a
  trigger before a runner can execute.
- When enabled, successful live or mock runs are separated by at least 24
  hours. Replaying the same idempotency key returns the original run.
- Manual trigger requires `BENCHMARK_ADMIN_TOKEN`.
- A SQLite run ledger, process lock, bounded retries, and `checkpoint.json`
  provide concurrency control and failure recovery.
- Live preflight checks both the daily limit and the Goal-level CNY 5,000 hard
  stop.
- A live runner must return a completely adjudicated, version-frozen snapshot.
  Mock or incomplete snapshots cannot enter the main leaderboard.

## Run locally

From the project root:

```bash
PYTHONPATH=_code/benchmark_site/src \
python3 -m deep_discover_benchmark_site.cli --project-root . seed

BENCHMARK_ENABLED=false \
BENCHMARK_DATA_DIR=/path/to/runtime-data \
PYTHONPATH=_code/benchmark_site/src \
python3 -m deep_discover_benchmark_site.cli --project-root . serve \
  --host 127.0.0.1 --port 8765
```

Open `http://127.0.0.1:8765`. Public read endpoints remain available while
execution is disabled.

## Deliberately enable mock validation

Mock mode exercises scheduling, locking, idempotency, history, and cost
protection with zero model calls. Its snapshot is diagnostic and cannot replace
the approved main snapshot.

```bash
BENCHMARK_ENABLED=true \
BENCHMARK_RUN_MODE=mock \
BENCHMARK_ADMIN_TOKEN='<operator-supplied-at-runtime>' \
PYTHONPATH=_code/benchmark_site/src \
python3 -m deep_discover_benchmark_site.cli --project-root . serve
```

## Live runner receipt

Live operation additionally requires `BENCHMARK_RUN_MODE=live` and
`BENCHMARK_RUN_COMMAND`. The command is executed without a shell and receives:

- `BENCHMARK_RUN_ID`
- `BENCHMARK_IDEMPOTENCY_KEY`
- `BENCHMARK_ATTEMPT`
- `BENCHMARK_CHECKPOINT_PATH`
- `BENCHMARK_OUTPUT_DIR`
- `BENCHMARK_PROJECT_ROOT`

Its last stdout line must be JSON:

```json
{"snapshot_path": "/absolute/path/to/snapshot.json", "actual_cost_cny": 12.34}
```

The snapshot is accepted only when `approved_main=true` and
`status=complete_ai_adjudicated_frozen`. The model/judge workflow itself remains
the separately versioned experiment pipeline; the website does not hide or
weaken that protocol.

## Tests

```bash
PYTHONPATH=_code/benchmark_site/src python3 -m pytest -q _code/benchmark_site/tests
```

The suite covers disabled-mode zero execution, public snapshot isolation,
manual idempotency, the 24-hour gate, scheduler behavior, cost preflight,
retry/checkpoint recovery, and static dependency boundaries.
