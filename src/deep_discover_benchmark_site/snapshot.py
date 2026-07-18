from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path
from typing import Any

from .storage import Store


FROZEN_AT = "2026-07-19T03:15:00+08:00"
PREFERRED_BUNDLED_SNAPSHOT = "v4.1-stage6-23dc7f9809b1"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def rows(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8", newline="") as handle:
        raw = list(csv.DictReader(handle))
    return [{key: scalar(value) for key, value in row.items()} for row in raw]


def scalar(value: str) -> Any:
    if value == "":
        return None
    lowered = value.casefold()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    try:
        return int(value)
    except ValueError:
        try:
            return float(value)
        except ValueError:
            return value


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def install_bundled_snapshot(
    store: Store,
    project_root: Path,
) -> Path | None:
    """Register a shipped approved snapshot when analysis inputs are absent."""
    bundled = (
        project_root
        / "_data"
        / "benchmark-v4.1"
        / "website"
        / "snapshots"
    )
    if not bundled.is_dir():
        return None
    candidates = []
    for path in bundled.glob("*.json"):
        try:
            payload = load_json(path)
        except (OSError, json.JSONDecodeError):
            continue
        if (
            payload.get("approved_main") is True
            and payload.get("status") == "complete_ai_adjudicated_frozen"
        ):
            candidates.append((path, payload))
    if not candidates:
        return None
    path, payload = next(
        (
            item
            for item in candidates
            if item[1].get("snapshot_id") == PREFERRED_BUNDLED_SNAPSHOT
        ),
        max(candidates, key=lambda item: str(item[1].get("created_at", ""))),
    )
    target = store.snapshots_dir / f"{payload['snapshot_id']}.json"
    if path.resolve() != target.resolve():
        target.write_bytes(path.read_bytes())
    store.register_snapshot(
        snapshot_id=payload["snapshot_id"],
        path=target,
        created_at=payload["created_at"],
        protocol_version=payload["protocol_version"],
        approved_main=True,
        sha256=sha256(target),
    )
    return target


def build_snapshot(
    project_root: Path,
    created_at: str = FROZEN_AT,
) -> dict[str, Any]:
    base = project_root / "_data" / "benchmark-v4.1"
    model = base / "experiments" / "model-benchmark"
    structure = base / "experiments" / "structure-ablation" / "analysis"
    sensitivity = (
        base / "experiments" / "paper-count-sensitivity" / "analysis"
    )
    analysis = load_json(model / "analysis" / "analysis-report.json")
    cost_path = (
        project_root
        / "_wiki-methodology"
        / "_top"
        / "_goals"
        / "deep-discover-v4.1-execution"
        / "cost-ledger.csv"
    )
    cost_rows = rows(cost_path)
    source_paths = {
        "storyline": (
            project_root
            / "_wiki-methodology"
            / "_wiki"
            / "paper-storyline"
            / "versions"
            / "storyline-v4.1.md"
        ),
        "split": base / "split" / "split-manifest.json",
        "gold": base / "gold" / "gold-manifest.json",
        "wiki_graph": base / "wiki-graph" / "manifest.json",
        "tasks": base / "tasks" / "inference-tasks-100.jsonl",
        "model_registry": model / "model-registry.json",
        "consensus": (
            model / "judging" / "resolution" / "consensus-results.jsonl"
        ),
        "analysis": model / "analysis" / "analysis-report.json",
    }
    source_hashes = {
        name: sha256(path) for name, path in source_paths.items()
    }
    content_id = hashlib.sha256(
        json.dumps(source_hashes, sort_keys=True).encode()
    ).hexdigest()
    snapshot_id = f"v4.1-stage6-{content_id[:12]}"

    structure_rows = [
        row
        for row in rows(structure / "structure-summary.csv")
        if row["group_type"] == "overall"
    ]
    quantity_rows = [
        row
        for row in rows(sensitivity / "paper-count-curve-summary.csv")
        if row["group_type"] == "overall"
    ]
    model_rows = [
        row
        for row in rows(model / "analysis" / "model-condition-summary.csv")
        if row["group_type"] == "model"
    ]
    utilization = rows(
        model / "analysis" / "model-knowledge-utilization.csv"
    )
    full_ranking = rows(model / "analysis" / "full-knowledge-ranking.csv")
    snapshot = {
        "schema_version": "deep-discover-public-benchmark-snapshot/v1",
        "snapshot_id": snapshot_id,
        "snapshot_kind": "main",
        "approved_main": True,
        "status": "complete_ai_adjudicated_frozen",
        "created_at": created_at,
        "protocol_version": "storyline-v4.1",
        "protocol_contract_sha256": source_hashes["storyline"],
        "protocol_comparability": (
            "Only frozen v4.1 rows with complete independent AI "
            "adjudication enter the main leaderboard."
        ),
        "unknown_definition": (
            "The test model receives only the 200-paper project knowledge "
            "base. Conclusions from 100 held-out papers are hidden from the "
            "model and used only for semantic scoring."
        ),
        "headline": {
            "models": analysis["models"],
            "heldout_targets": 100,
            "answers": analysis["answers"],
            "independent_judgments": analysis["independent_judgments"],
            "third_resolutions": analysis["material_disagreements"],
            "overall_zero_match_rate": analysis["overall_match_rates"]["0"],
            "overall_full_match_rate": analysis["overall_match_rates"]["200"],
            "overall_full_vs_zero": analysis["overall_full_vs_zero"],
            "universal_positive_knowledge_gain_supported": analysis[
                "universal_positive_knowledge_gain_supported"
            ],
            "new_api_spend_cny": round(
                sum(float(row["actual_cost_cny"]) for row in cost_rows), 6
            ),
        },
        "models": {
            "registry": load_json(model / "model-registry.json")["models"],
            "conditions": model_rows,
            "utilization": utilization,
            "full_knowledge_ranking": full_ranking,
            "domain_conditions": rows(
                model
                / "analysis"
                / "model-domain-condition-summary.csv"
            ),
        },
        "knowledge_quantity": {
            "curve": quantity_rows,
            "decision": load_json(
                sensitivity / "sweet-spot-decisions.json"
            ),
            "analysis": load_json(sensitivity / "analysis-report.json"),
        },
        "knowledge_structure": {
            "summary": structure_rows,
            "decision": load_json(structure / "structure-decisions.json"),
            "analysis": load_json(structure / "analysis-report.json"),
        },
        "deep_discover_comparison": {
            "rows": rows(base / "c1" / "comparison-summary.csv"),
            "claim_boundary": (
                base / "c1" / "comparison-claim-boundary.md"
            ).read_text(encoding="utf-8"),
        },
        "operations": {
            "reliability": rows(
                model / "analysis" / "operational-reliability.csv"
            ),
            "judge_agreement": rows(
                model / "analysis" / "judge-agreement-by-route.csv"
            ),
            "judge_disagreement": rows(
                model / "analysis" / "judge-disagreement-by-model.csv"
            ),
            "provider_diagnostics": load_json(
                model / "inference" / "provider-exclusion.json"
            ),
        },
        "versions": {
            "split": load_json(base / "split" / "split-manifest.json"),
            "gold": load_json(base / "gold" / "gold-manifest.json"),
            "wiki_graph": load_json(base / "wiki-graph" / "manifest.json"),
            "source_sha256": source_hashes,
        },
        "claim_boundary": analysis["paper_claim_boundary"],
    }
    return snapshot


def write_snapshot(
    store: Store,
    project_root: Path,
    created_at: str = FROZEN_AT,
) -> Path:
    required = (
        project_root
        / "_data"
        / "benchmark-v4.1"
        / "experiments"
        / "model-benchmark"
        / "analysis"
        / "analysis-report.json"
    )
    if not required.is_file():
        bundled = install_bundled_snapshot(store, project_root)
        if bundled is not None:
            return bundled
    snapshot = build_snapshot(project_root, created_at)
    path = store.snapshots_dir / f"{snapshot['snapshot_id']}.json"
    encoded = (
        json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n"
    ).encode("utf-8")
    path.write_bytes(encoded)
    store.register_snapshot(
        snapshot_id=snapshot["snapshot_id"],
        path=path,
        created_at=snapshot["created_at"],
        protocol_version=snapshot["protocol_version"],
        approved_main=snapshot["approved_main"],
        sha256=hashlib.sha256(encoded).hexdigest(),
    )
    return path
