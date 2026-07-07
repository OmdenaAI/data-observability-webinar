"""
run_checks.py
-------------
Day 4 of the churn-observability demo: the monitor that ties the checks to the
alerts.

It runs all four observability checks, decides pass/fail for each pillar, and
fires a Slack (or console) alert for every failure via alert.py. Think of it as
the scheduled job a real platform would run — except small enough to read on a
slide.

  Pillar        Check                         Severity
  ------------  ----------------------------  --------
  Freshness     dbt source freshness          P1
  Schema        dbt test (not_null / etc.)    P1
  Volume        dbt test (assert_row_count)   P2
  Distribution  check_drift.py (Evidently)    P2

Each check is run as a subprocess; truth comes from dbt's JSON artifacts
(target/sources.json, target/run_results.json, target/manifest.json) and the
drift script's output, not from scraping human-readable logs. A failing pillar
produces one alert, and each alert is *enriched* with the concrete location of
the bad data — which column/source, how many rows, how stale, which way a
feature moved — plus a fix hint, so an on-call can act without going digging.

Usage:  python run_checks.py
Or via Make:  make alert
"""

import json
import os
import shutil
import subprocess
import sys
from datetime import datetime

from alert import Alert, send_alert, slack_configured

HERE = os.path.dirname(os.path.abspath(__file__))
DBT_DIR = os.path.join(HERE, "dbt")
DEFAULT_DB = os.path.join(HERE, "data", "churn.duckdb")
REFERENCE_PATH = os.path.join(HERE, "models", "reference_data.parquet")


def _dbt_exe():
    """Resolve the dbt CLI: the current interpreter's venv first, then PATH.

    When `make` runs this with the venv's python (even without an activated
    shell), sys.prefix points at the venv, so its bin/dbt is the right one.
    """
    cand = os.path.join(sys.prefix, "bin", "dbt")
    if os.path.exists(cand):
        return cand
    return shutil.which("dbt") or "dbt"


DBT = _dbt_exe()

# Make sure dbt and the drift script agree on the database, whether this is run
# via `make alert` (Makefile exports DUCKDB_PATH) or directly with python.
os.environ.setdefault("DUCKDB_PATH", DEFAULT_DB)

# Which test unique_ids belong to the Volume pillar; everything else that dbt
# tests is the Schema / data-quality contract.
VOLUME_TEST_MARKER = "assert_row_count"

# Healthy row band for customer_features (mirrors dbt/tests/assert_row_count.sql).
HEALTHY_MIN, HEALTHY_MAX, BASELINE = 1500, 4000, 2000


# ----------------------------------------------------------------------------
# Small helpers — all defensive: enrichment must never crash the monitor.
# ----------------------------------------------------------------------------
def _run(cmd, cwd=None) -> subprocess.CompletedProcess:
    """Run a command, capturing output. Never raises on non-zero exit."""
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)


def _test_name(unique_id: str) -> str:
    """
    Turn a dbt test unique_id into a readable name.

    Generated tests look like `test.<project>.<name>.<hash>`; singular tests
    like `test.<project>.assert_row_count`. Drop the `test.<project>.` prefix
    and a trailing hex hash if there is one.
    """
    parts = unique_id.split(".")[2:]  # drop "test" and the project name
    if len(parts) > 1 and all(c in "0123456789abcdef" for c in parts[-1]):
        parts = parts[:-1]
    return ".".join(parts) or unique_id


def _ident_ok(name) -> bool:
    """True if a name is a safe SQL identifier (so we can interpolate it)."""
    return bool(name) and all(c.isalnum() or c == "_" for c in str(name))


def _query(sql: str):
    """Run a read-only DuckDB query; return rows, or [] on any failure."""
    try:
        import duckdb

        con = duckdb.connect(os.environ.get("DUCKDB_PATH", DEFAULT_DB), read_only=True)
        try:
            return con.execute(sql).fetchall()
        finally:
            con.close()
    except Exception:  # noqa: BLE001 — enrichment is best-effort
        return []


def _load_test_meta() -> dict:
    """
    Map each dbt test's unique_id to {type, column, model} from manifest.json,
    so a failed test can say *which column on which model* broke.
    """
    try:
        with open(os.path.join(DBT_DIR, "target", "manifest.json")) as fh:
            nodes = json.load(fh).get("nodes", {})
    except (OSError, json.JSONDecodeError):
        return {}
    meta = {}
    for uid, node in nodes.items():
        if not uid.startswith("test."):
            continue
        tm = node.get("test_metadata") or {}
        model_nodes = (node.get("depends_on") or {}).get("nodes") or []
        model = model_nodes[-1].split(".")[-1] if model_nodes else None
        meta[uid] = {
            "type": tm.get("name"),
            "column": node.get("column_name") or (tm.get("kwargs") or {}).get("column_name"),
            "model": model,
        }
    return meta


def _downstream_of(root_uids):
    """Best-effort blast radius: downstream model/exposure labels of the roots."""
    try:
        import impact

        manifest = impact.load_manifest()
        if manifest is None:
            return []
        return impact.affected_names([u for u in root_uids if u], manifest)
    except Exception:  # noqa: BLE001 — impact is a nice-to-have, never fatal
        return []


def _downstream_of_model(name):
    """Blast radius of a model by its short name (best-effort)."""
    try:
        import impact

        return impact.affected_by_name(name)
    except Exception:  # noqa: BLE001
        return []


def _fmt_ts(iso) -> str:
    try:
        return datetime.fromisoformat(iso).strftime("%Y-%m-%d %H:%M UTC")
    except (TypeError, ValueError):
        return iso or "unknown"


def _hours_between(start_iso, end_iso):
    try:
        delta = datetime.fromisoformat(end_iso) - datetime.fromisoformat(start_iso)
        return delta.total_seconds() / 3600
    except (TypeError, ValueError):
        return None


def _threshold_hours(criteria, key):
    """Hours for a freshness threshold ('warn_after' or 'error_after')."""
    try:
        spec = criteria[key]
        per = {"minute": 1 / 60, "hour": 1, "day": 24}[spec["period"]]
        return spec["count"] * per
    except (TypeError, KeyError):
        return None


def _mean_shifts(cols):
    """For numeric drifted columns, return {col: (reference_mean, current_mean)}."""
    out = {}
    try:
        import duckdb
        import pandas as pd

        ref = pd.read_parquet(REFERENCE_PATH)
        con = duckdb.connect(os.environ.get("DUCKDB_PATH", DEFAULT_DB), read_only=True)
        try:
            cur = con.execute("SELECT * FROM customer_features").fetchdf()
        finally:
            con.close()
    except Exception:  # noqa: BLE001
        return out
    import math

    for col in cols:
        try:
            if col in ref.columns and col in cur.columns:
                rmean, cmean = float(ref[col].mean()), float(cur[col].mean())
                if not (math.isnan(rmean) or math.isnan(cmean)):
                    out[col] = (rmean, cmean)
        except (TypeError, ValueError):
            continue
    return out


# ----------------------------------------------------------------------------
# The four checks.
# ----------------------------------------------------------------------------
def check_freshness():
    """
    dbt source freshness -> Freshness pillar. Returns a list of Alerts:
      - sources past error_after (>24h)  -> P1 (breached the SLA)
      - sources past warn_after  (12-24h) -> P3 (aging, worth a look, not broken)
    """
    proc = _run([DBT, "source", "freshness", "--profiles-dir", "."], cwd=DBT_DIR)
    sources_path = os.path.join(DBT_DIR, "target", "sources.json")
    try:
        with open(sources_path) as fh:
            results = json.load(fh).get("results", [])
    except (OSError, json.JSONDecodeError):
        if proc.returncode != 0:
            return [Alert(
                "Freshness", "P1",
                "Freshness check could not run.",
                ["`dbt source freshness` failed — check the dbt logs."],
            )]
        results = []

    errored = [n for n in results if n.get("status") in ("error", "runtime error")]
    warned = [n for n in results if n.get("status") == "warn"]

    alerts = []
    if errored:
        alerts.append(_freshness_alert(errored, "P1", "error_after"))
    if warned:
        alerts.append(_freshness_alert(warned, "P3", "warn_after"))
    return alerts


def _freshness_alert(nodes, severity, threshold_key):
    """Build a Freshness alert for the error (P1) or warn (P3) tier."""
    label = "error" if threshold_key == "error_after" else "warn"
    details = []
    for node in nodes:
        name = node.get("unique_id", "").split(".")[-1]
        loaded = node.get("max_loaded_at")
        hours = _hours_between(loaded, node.get("snapshotted_at"))
        thr = _threshold_hours(node.get("criteria"), threshold_key)
        when = _fmt_ts(loaded)
        if hours is not None and thr is not None:
            details.append(f"{name}: last loaded {when} (~{hours:.0f}h ago; {label} > {thr:.0f}h)")
        else:
            details.append(f"{name}: last loaded {when} — past its freshness {label} threshold")

    # Impact analysis: name what this source flows into (the blast radius).
    affected = _downstream_of([n.get("unique_id", "") for n in nodes])
    if affected:
        details.append("Downstream affected: " + ", ".join(affected))

    if severity == "P1":
        return Alert(
            "Freshness", "P1",
            "Source data is stale — it hasn't refreshed within its SLA.",
            details,
            fix="re-run / check the upstream job that loads these source tables.",
        )
    return Alert(
        "Freshness", "P3",
        "Source data is aging — past its freshness warning, not yet breached.",
        details,
        fix="keep an eye on it — if the upstream job doesn't run soon this becomes a P1.",
    )


def check_dbt_tests():
    """
    dbt test -> Schema (P1) and Volume (P2) pillars. Returns a list of Alerts
    (zero, one, or both) because a single `dbt test` run covers two pillars.
    """
    _run([DBT, "test", "--profiles-dir", "."], cwd=DBT_DIR)
    results_path = os.path.join(DBT_DIR, "target", "run_results.json")
    try:
        with open(results_path) as fh:
            results = json.load(fh).get("results", [])
    except (OSError, json.JSONDecodeError):
        results = []

    meta = _load_test_meta()
    volume_fails, schema_fails = [], []
    for node in results:
        if node.get("status") not in ("fail", "error"):
            continue
        uid = node.get("unique_id", "")
        if VOLUME_TEST_MARKER in uid:
            volume_fails.append(node)
        else:
            schema_fails.append((node, meta.get(uid, {})))

    alerts = []
    if schema_fails:
        alerts.append(_schema_alert(schema_fails))
    if volume_fails:
        alerts.append(_volume_alert())
    return alerts


def _schema_alert(failed):
    """Build the Schema (P1) alert, naming each broken column + sample rows."""
    details = []
    for node, m in failed:
        ttype = m.get("type") or _test_name(node.get("unique_id", ""))
        col = m.get("column")
        model = m.get("model") or "customer_features"
        n_fail = node.get("failures")
        target = f"{model}.{col}" if col else model

        line = f"{ttype} failed on {target}"
        if n_fail is not None:
            line += f" — {n_fail:,} row(s) violate"

        # For not_null, point straight at offending rows (folded into the same
        # line so it reads as one finding, not a stray bullet).
        if ttype == "not_null" and _ident_ok(col) and _ident_ok(model):
            ids = [str(r[0]) for r in _query(
                f"SELECT customer_id FROM {model} WHERE {col} IS NULL LIMIT 3"
            )]
            if ids:
                more = " …" if (n_fail or 0) > len(ids) else ""
                line += f"; e.g. customer_id {', '.join(ids)}{more}"
        details.append(line)

    affected = _downstream_of_model("customer_features")
    if affected:
        details.append("Downstream affected: " + ", ".join(affected))

    return Alert(
        "Schema", "P1",
        "A data-quality contract failed — a column is empty or invalid.",
        details,
        fix="the column is empty/invalid in customer_features — trace it upstream to its raw source.",
    )


def _volume_alert():
    """Build the Volume (P2) alert with the actual row count vs the band."""
    rows = _query("SELECT COUNT(*) FROM customer_features")
    cnt = rows[0][0] if rows else None
    if cnt is None:
        detail = f"customer_features row count is outside the band {HEALTHY_MIN:,}-{HEALTHY_MAX:,}."
    elif cnt < HEALTHY_MIN:
        detail = (
            f"customer_features has {cnt:,} rows; expected {HEALTHY_MIN:,}-{HEALTHY_MAX:,} "
            f"(~{BASELINE:,} baseline) — about {BASELINE - cnt:,} short."
        )
    else:
        detail = (
            f"customer_features has {cnt:,} rows; expected {HEALTHY_MIN:,}-{HEALTHY_MAX:,} "
            f"(~{BASELINE:,} baseline) — about {cnt - BASELINE:,} over."
        )
    details = [detail]

    # Statistical anomaly: how far is this row count from the recent-run mean?
    # (Threshold band above is the invariant; this is the time-series signal.)
    anomaly = _rowcount_anomaly(cnt)
    if anomaly:
        details.append(anomaly)

    affected = _downstream_of_model("customer_features")
    if affected:
        details.append("Downstream affected: " + ", ".join(affected))
    return Alert(
        "Volume", "P2",
        f"Row volume left its healthy band ({HEALTHY_MIN:,}-{HEALTHY_MAX:,} customers).",
        details,
        fix="check the raw_customers / raw_events load for dropped or duplicated rows.",
    )


def _rowcount_anomaly(cnt):
    """A line describing how anomalous cnt is vs recent history, or None."""
    if cnt is None:
        return None
    try:
        import metrics

        z = metrics.zscore("row_count", cnt)
    except Exception:  # noqa: BLE001
        return None
    if z is None:
        return None
    if z == float("inf") or z == float("-inf"):
        return "Statistical anomaly: row count is unlike anything in recent history."
    if abs(z) >= metrics.ANOMALY_SIGMA:
        return f"Statistical anomaly: {abs(z):.1f}σ from the recent-run mean row count."
    return None


def check_drift():
    """check_drift.py -> Distribution pillar (P2). Returns an Alert or None."""
    proc = _run([sys.executable, os.path.join(HERE, "check_drift.py")], cwd=HERE)
    if proc.returncode == 0:
        return None

    # Parse the script's per-feature lines ("    - <col>: <detail>").
    drifted = []  # (column, detail_text)
    for line in proc.stdout.splitlines():
        s = line.strip()
        if s.startswith("- ") and ":" in s:
            col, _, rest = s[2:].partition(":")
            drifted.append((col.strip(), rest.strip()))

    details = []
    if drifted:
        shifts = _mean_shifts([c for c, _ in drifted])
        for col, detail_text in drifted:
            shift = shifts.get(col)
            if shift:
                rm, cm = shift
                details.append(f"{col}: mean {rm:.2f} → {cm:.2f} (Δ {cm - rm:+.2f}); {detail_text}")
            else:
                details.append(f"{col}: {detail_text}")
    else:
        details.append("see models/drift_report.html for the full report")

    affected = _downstream_of_model("customer_features")
    if affected:
        details.append("Downstream affected: " + ", ".join(affected))

    return Alert(
        "Distribution", "P2",
        "A feature distribution drifted from the healthy reference.",
        details,
        fix="a feature's values moved vs the healthy reference — investigate what changed in its source.",
        route="ml",
    )


# Pillar -> who owns it (alert routing).
ROUTE_BY_PILLAR = {
    "Freshness": "data", "Schema": "data", "Volume": "data", "Distribution": "ml",
}


def _record_run(pillar_status):
    """Append this run's per-pillar outcome + key metrics to the history."""
    try:
        import metrics

        rows = _query("SELECT COUNT(*) FROM customer_features")
        row_count = rows[0][0] if rows else None
        metrics.record({
            "ts": metrics.now_iso(),
            "pillars": dict(pillar_status),
            "metrics": {"row_count": row_count},
        })
    except Exception:  # noqa: BLE001 — history is best-effort
        pass


def _slo_burn_alerts():
    """One P2 alert per pillar whose error budget is burning too fast."""
    try:
        import metrics

        burn = metrics.slo_burn()
    except Exception:  # noqa: BLE001
        return []
    out = []
    for pillar, b in burn.items():
        if not b.get("burning"):
            continue
        out.append(Alert(
            pillar, "P2",
            f"SLO error budget burning — {pillar} is failing too often lately.",
            [f"{b['fails']}/{b['n']} recent runs failed "
             f"({b['fail_rate']:.0%}, over the {b['budget']:.0%} budget)."],
            fix="a sustained problem, not a blip — find the root cause / open a ticket.",
            route=ROUTE_BY_PILLAR.get(pillar, "data"),
        ))
    return out


def main() -> None:
    print("\nRunning data observability checks")
    print("================================")
    channel = "Slack" if slack_configured() else "console (no webhook set)"
    print(f"Alerts -> {channel}\n")

    # Run every check first so the summary reflects the full picture, then alert.
    pillar_status = {
        "Freshness": "PASS",
        "Schema": "PASS",
        "Volume": "PASS",
        "Distribution": "PASS",
    }
    alerts = []

    # A P3 is a warning (worth a look), not a failure — it shouldn't turn the
    # pillar red or fail the run. Rank so the worst signal per pillar wins.
    rank = {"PASS": 0, "WARN": 1, "FAIL": 2}

    def status_word(check_alerts):
        if not check_alerts:
            return "pass"
        return "warn" if all(a.severity == "P3" for a in check_alerts) else "FAIL"

    print("• Freshness  ... ", end="", flush=True)
    fresh_alerts = check_freshness()
    print(status_word(fresh_alerts))
    alerts.extend(fresh_alerts)

    print("• Schema/Vol ... ", end="", flush=True)
    test_alerts = check_dbt_tests()
    print(status_word(test_alerts))
    alerts.extend(test_alerts)

    print("• Drift      ... ", end="", flush=True)
    drift = check_drift()
    print(status_word([drift] if drift else []))
    if drift:
        alerts.append(drift)

    for a in alerts:
        new = "WARN" if a.severity == "P3" else "FAIL"
        if rank[new] > rank[pillar_status[a.pillar]]:
            pillar_status[a.pillar] = new

    # Record this run, then check the SLO error budget: if a pillar has been
    # failing too often lately (not just now), raise a separate burn alert.
    _record_run(pillar_status)
    alerts.extend(_slo_burn_alerts())

    if alerts:
        print(f"\n{len(alerts)} alert(s) firing:\n")
        for a in alerts:
            send_alert(a)

    # Summary table — green / yellow / red at a glance.
    marks = {"PASS": "✓", "WARN": "⚠", "FAIL": "✗"}
    print("\nSummary")
    print("-------")
    for pillar, status in pillar_status.items():
        print(f"  {marks[status]} {pillar:<13} {status}")

    failures = [a for a in alerts if a.severity != "P3"]
    warnings = [a for a in alerts if a.severity == "P3"]
    if failures:
        extra = f" (+{len(warnings)} warning)" if warnings else ""
        print(f"\nResult: {len(failures)} check(s) FAILED{extra} — alerts sent.")
        sys.exit(1)
    if warnings:
        print(f"\nResult: {len(warnings)} warning(s) — worth a look, nothing failed.")
        return
    print("\nResult: all checks PASS — nothing to alert on.")


if __name__ == "__main__":
    main()
