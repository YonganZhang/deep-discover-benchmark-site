from __future__ import annotations

import argparse
import json
import urllib.request
from pathlib import Path

from .app import create_server
from .config import Settings
from .snapshot import write_snapshot
from .storage import Store


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        description="Deep Discover benchmark website"
    )
    root.add_argument("--project-root", type=Path)
    sub = root.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    sub.add_parser("seed")
    status = sub.add_parser("status")
    status.add_argument("--url", default="http://127.0.0.1:8765")
    return root


def main() -> None:
    args = parser().parse_args()
    if args.command == "status":
        with urllib.request.urlopen(
            f"{args.url.rstrip('/')}/api/status", timeout=10
        ) as response:
            print(response.read().decode())
        return
    settings = Settings.from_env(project_root=args.project_root)
    if args.command == "seed":
        store = Store(settings.data_dir)
        path = write_snapshot(store, settings.project_root)
        print(
            json.dumps(
                {"snapshot": str(path), "history": store.snapshots()},
                ensure_ascii=False,
            )
        )
        return
    server = create_server(settings, host=args.host, port=args.port)
    address = server.server_address
    print(
        json.dumps(
            {
                "status": "serving",
                "url": f"http://{address[0]}:{address[1]}",
                "enabled": settings.enabled,
                "scheduler_active": server.runtime.engine.scheduler_active,
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()

