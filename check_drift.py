"""
check_drift.py
--------------
The distribution-drift check (Day 3 / Part 4, the fourth pillar).

Compares the *current* customer_features table against the healthy reference
snapshot saved by `make train`, using Evidently. Unlike the schema / volume /
freshness failures, drift does NOT trip any dbt test — the data is still valid,
it has just moved. This check is the only thing that catches it.

It prints a per-feature drift summary, writes a full Evidently HTML report to
models/drift_report.html, and exits non-zero if any feature drifted — so it
behaves like the other checks (green when healthy, red when broken).

Usage:  python check_drift.py
Or via Make:  make check-drift
"""

import os
import sys

import duckdb
import pandas as pd
from evidently import Report
from evidently.presets import DataDriftPreset

REFERENCE_PATH = os.path.join("models", "reference_data.parquet")
REPORT_PATH = os.path.join("models", "drift_report.html")

# Columns that aren't model inputs: the id and the label. Drift on these isn't
# what we're watching for, so they're left out of the comparison.
NON_FEATURES = ["customer_id", "churned"]


def load_current() -> pd.DataFrame:
    path = os.environ.get("DUCKDB_PATH", "data/churn.duckdb")
    con = duckdb.connect(path, read_only=True)
    df = con.execute("SELECT * FROM customer_features").fetchdf()
    con.close()
    return df


def main() -> None:
    if not os.path.exists(REFERENCE_PATH):
        sys.exit(f"No reference snapshot at {REFERENCE_PATH}. Run `make train` first.")

    reference = pd.read_parquet(REFERENCE_PATH)
    current = load_current()

    features = [c for c in reference.columns if c not in NON_FEATURES]

    # A column that's entirely empty in the current data can't be compared by
    # Evidently — it raises "An empty column was provided for drift calculation".
    # But an all-NULL column is itself a blatant failure (this is exactly what the
    # schema break does). Pull those out and report them as drift, then run the
    # drift report on the rest so one broken column doesn't blind the whole check.
    empty_cols = [c for c in features if current[c].isna().all()]
    compare = [c for c in features if c not in empty_cols]

    drifted = [(c, "column is empty (100% NULL in current data)") for c in empty_cols]
    checked = len(empty_cols)

    if compare:
        # PSI with a 0.25 "high drift" threshold — the standard population-
        # stability index, so scores read as PSI (e.g. tenure_days PSI > 0.25).
        snapshot = Report([DataDriftPreset(
            num_method="psi", num_threshold=0.25,
            cat_method="psi", cat_threshold=0.25,
        )]).run(
            current_data=current[compare], reference_data=reference[compare]
        )
        snapshot.save_html(REPORT_PATH)

        # Pull per-column drift scores out of the result. Each feature gets a
        # ValueDrift metric whose value is the distance and whose config carries
        # the column name + threshold; drifted when distance >= threshold.
        for metric in snapshot.dict()["metrics"]:
            cfg = metric.get("config", {})
            if not cfg.get("type", "").endswith("ValueDrift"):
                continue
            checked += 1
            value = metric["value"]
            threshold = cfg["threshold"]
            if isinstance(value, (int, float)) and value >= threshold:
                drifted.append((cfg["column"], f"score {value:.3f} (threshold {threshold})"))

    print("\nDistribution drift check")
    print("------------------------")
    print(f"  Reference rows : {len(reference):,}")
    print(f"  Current rows   : {len(current):,}")
    print(f"  Features checked: {checked}")
    print(f"  Report         : {REPORT_PATH}")

    if drifted:
        print(f"\n  DRIFT DETECTED in {len(drifted)} feature(s):")
        for col, msg in drifted:
            print(f"    - {col}: {msg}")
        print("\n  Result: FAIL — a feature distribution has moved.")
        sys.exit(1)

    print("\n  No drift detected. Result: PASS.")


if __name__ == "__main__":
    main()
