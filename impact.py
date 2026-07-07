"""
impact.py
---------
Lineage impact analysis, read straight from dbt's manifest.

Answers "if this upstream table changes, which models are affected?" by walking
the dbt DAG (the child_map in target/manifest.json) — no extra lineage tooling.

Two uses:
  - as a module: run_checks.py imports downstream_assets() to enrich a freshness
    alert with the blast radius ("...this affects customer_features, churn_model").
  - as a command: `python impact.py` (or `make impact`) prints, for each raw
    source, everything downstream that it feeds.

Usage:
  python impact.py                 # blast radius of every raw source
  python impact.py raw_customers   # just that table
"""

import json
import os
import sys
from collections import deque

MANIFEST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dbt", "target", "manifest.json")


def load_manifest(path=MANIFEST):
    """Load the dbt manifest, or None if it hasn't been built yet."""
    try:
        with open(path) as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return None


def _asset_label(uid, manifest):
    """(friendly name, kind) for a model or exposure unique_id."""
    if uid.startswith("exposure."):
        node = manifest.get("exposures", {}).get(uid, {})
        return node.get("name", uid), node.get("type", "exposure")
    node = manifest.get("nodes", {}).get(uid, {})
    return node.get("name", uid), node.get("resource_type", "model")


def downstream_assets(roots, manifest):
    """
    Transitive downstream models + exposures of the given root unique_ids,
    in breadth-first (roughly nearest-first) order. Tests are skipped — they're
    the checks, not the affected assets.
    """
    child_map = manifest.get("child_map", {})
    seen, order = set(), []
    queue = deque(roots)
    while queue:
        node = queue.popleft()
        for child in child_map.get(node, []):
            if child in seen:
                continue
            seen.add(child)
            order.append(child)
            queue.append(child)

    assets = []
    for uid in order:
        if uid.startswith("model.") or uid.startswith("exposure."):
            name, kind = _asset_label(uid, manifest)
            assets.append((uid, name, kind))
    return assets


def affected_names(roots, manifest):
    """A compact list of downstream asset labels, e.g. 'churn_model (ml)'."""
    labels = []
    for _uid, name, kind in downstream_assets(roots, manifest):
        labels.append(f"{name} ({kind})" if kind not in ("model", "seed") else name)
    return labels


def affected_by_name(name, manifest=None):
    """Blast-radius labels for a source/model given its short name."""
    manifest = manifest or load_manifest()
    if manifest is None:
        return []
    uid = _resolve(name, manifest)
    if uid is None:
        return []
    return affected_names([uid], manifest)


def _resolve(name, manifest):
    """Find a source or model unique_id by its short name."""
    for uid, node in manifest.get("sources", {}).items():
        if node.get("name") == name:
            return uid
    for uid, node in manifest.get("nodes", {}).items():
        if uid.startswith("model.") and node.get("name") == name:
            return uid
    return None


def main():
    manifest = load_manifest()
    if manifest is None:
        sys.exit("No dbt manifest yet. Run `make build` (or `make docs`) first.")

    print("\nLineage impact analysis")
    print("-----------------------")

    args = sys.argv[1:]
    if args:
        roots = []
        for name in args:
            uid = _resolve(name, manifest)
            if uid is None:
                print(f"  (no source or model named '{name}')")
            else:
                roots.append((name, uid))
    else:
        roots = [(node["name"], uid) for uid, node in manifest.get("sources", {}).items()]

    for name, uid in roots:
        assets = downstream_assets([uid], manifest)
        print(f"\nIf {name} changes, it affects {len(assets)} asset(s):")
        for _u, asset_name, kind in assets:
            print(f"    -> {asset_name} ({kind})")

    print()


if __name__ == "__main__":
    main()
