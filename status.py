"""
status.py
---------
A one-glance liveness view: "is the pipeline running, and is it healthy?"

The counterpoint to the failure demos. Where Airflow/Grafana would show a DAG
task tree, this shows the same thing from the data's point of view — when the
pipeline last landed data (the freshness watermark), how much it produced, and
when the monitor last ran. A recent watermark IS the proof the pipeline is alive.

Usage:  python status.py     (or `make status`)
"""

import os
from datetime import datetime, timezone

import duckdb

import metrics

DB = os.environ.get("DUCKDB_PATH", os.path.join("data", "churn.duckdb"))
FRESH_WARN_HOURS = 12   # matches sources.yml warn_after
FRESH_SLA_HOURS = 24    # matches sources.yml error_after
HEALTHY_MIN, HEALTHY_MAX = 1500, 4000


def _age_hours(ts):
    if ts is None:
        return None
    if isinstance(ts, str):
        try:
            ts = datetime.fromisoformat(ts)
        except ValueError:
            return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - ts).total_seconds() / 3600


def main():
    print("\nPipeline status")
    print("---------------")

    if not os.path.exists(DB):
        print("  ✗ No database — the pipeline has never run. Try `make run`.")
        return

    con = duckdb.connect(DB, read_only=True)
    try:
        loaded = con.execute(
            "SELECT max(loaded_at) FROM ("
            "  SELECT max(loaded_at) AS loaded_at FROM raw_events "
            "  UNION ALL SELECT max(loaded_at) FROM raw_customers)"
        ).fetchone()[0]
        rows = con.execute("SELECT count(*) FROM customer_features").fetchone()[0]
    except Exception as exc:  # noqa: BLE001
        print(f"  ✗ Could not read the pipeline tables ({exc}). Try `make run`.")
        con.close()
        return
    finally:
        con.close()

    age = _age_hours(loaded)
    # Three tiers, matching the freshness check: fresh / aging (warn) / stale (breach).
    if age is None or age > FRESH_SLA_HOURS:
        fresh_state, fresh_mark = "stale", "✗"
    elif age > FRESH_WARN_HOURS:
        fresh_state, fresh_mark = "aging", "⚠"
    else:
        fresh_state, fresh_mark = "fresh", "✓"
    vol_ok = HEALTHY_MIN <= rows <= HEALTHY_MAX

    when = loaded.strftime("%Y-%m-%d %H:%M UTC") if loaded else "unknown"
    age_txt = f"{age:.1f}h ago" if age is not None else "unknown"
    print(f"  {fresh_mark} Last data load : {when} ({age_txt}; warn {FRESH_WARN_HOURS}h / SLA {FRESH_SLA_HOURS}h)")

    mark = "✓" if vol_ok else "✗"
    print(f"  {mark} Feature table  : customer_features — {rows:,} rows "
          f"(healthy {HEALTHY_MIN:,}-{HEALTHY_MAX:,})")

    last_run = metrics.last_run_time()
    run_age = _age_hours(last_run)
    if run_age is not None:
        print(f"  • Last monitor   : make alert ran {run_age:.1f}h ago")
    else:
        print("  • Last monitor   : no run recorded yet (run `make alert`)")

    print()
    if fresh_state == "fresh" and vol_ok:
        print("  → Pipeline is running and healthy. ✓")
    elif fresh_state == "stale" or not vol_ok:
        print("  → Pipeline has a problem — run `make alert` to see which check fires.")
    else:  # aging but within SLA
        print("  → Pipeline is running; data is aging — run `make run` to refresh.")


if __name__ == "__main__":
    main()
