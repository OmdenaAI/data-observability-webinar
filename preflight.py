"""
preflight.py
------------
Day 5 of the churn-observability demo: the on-stage safety net.

A fast readiness check to run a few minutes before the talk. It confirms the
machine is in a state where the demo can't surprise you:

  1. dependencies     — every Python package + the dbt CLI are importable
  2. artifacts        — the DuckDB file, trained model, and drift reference exist
  3. data is healthy  — customer_features is present, full, and not already broken
  4. alerting         — reports whether a Slack webhook is configured (info only)

It does NOT run dbt (that's `make check` / `make alert`); it's a quick sanity
pass that finishes in well under a second. Green here means: run `make alert`
and expect all-green, then you're clear to present.

Usage:  python preflight.py
Or via Make:  make preflight
"""

import importlib
import os
import shutil
import sys

import alert  # local — also proves the alert module imports cleanly

DB_PATH = os.environ.get("DUCKDB_PATH", os.path.join("data", "churn.duckdb"))
MODEL_PATH = os.path.join("models", "churn_model.joblib")
REFERENCE_PATH = os.path.join("models", "reference_data.parquet")

# Import name -> the pip package it comes from (for a helpful failure message).
REQUIRED_IMPORTS = {
    "duckdb": "duckdb",
    "pandas": "pandas",
    "numpy": "numpy",
    "sklearn": "scikit-learn",
    "evidently": "evidently",
    "joblib": "joblib",
    "requests": "requests",
}

HEALTHY_MIN, HEALTHY_MAX = 1500, 4000


class Check:
    """Tracks pass/fail across the preflight steps."""

    def __init__(self):
        self.failures = 0

    def ok(self, label, detail=""):
        tail = f" — {detail}" if detail else ""
        print(f"  ✓ {label}{tail}")

    def fail(self, label, detail=""):
        tail = f" — {detail}" if detail else ""
        print(f"  ✗ {label}{tail}")
        self.failures += 1

    def info(self, label, detail=""):
        tail = f" — {detail}" if detail else ""
        print(f"  • {label}{tail}")


def check_dependencies(c: Check) -> None:
    print("Dependencies")
    for module, package in REQUIRED_IMPORTS.items():
        try:
            importlib.import_module(module)
            c.ok(module)
        except ImportError:
            c.fail(module, f"missing — run `make setup` (pip install {package})")
    # dbt may live in this interpreter's venv even if the shell isn't activated.
    if shutil.which("dbt") or os.path.exists(os.path.join(sys.prefix, "bin", "dbt")):
        c.ok("dbt CLI")
    else:
        c.fail("dbt CLI", "not found — activate the venv / run `make setup`")


def check_artifacts(c: Check) -> None:
    print("\nArtifacts")
    for label, path, hint in (
        ("database", DB_PATH, "run `make run`"),
        ("churn model", MODEL_PATH, "run `make train`"),
        ("drift reference", REFERENCE_PATH, "run `make train`"),
    ):
        if os.path.exists(path):
            c.ok(label, path)
        else:
            c.fail(label, f"missing at {path} — {hint}")


def check_data_health(c: Check) -> None:
    print("\nData health")
    if not os.path.exists(DB_PATH):
        c.fail("feature table", "no database — run `make run`")
        return
    try:
        import duckdb

        con = duckdb.connect(DB_PATH, read_only=True)
        try:
            rows = con.execute("SELECT COUNT(*) FROM customer_features").fetchone()[0]
            null_sessions = con.execute(
                "SELECT COUNT(*) FROM customer_features "
                "WHERE avg_session_minutes IS NULL"
            ).fetchone()[0]
        finally:
            con.close()
    except Exception as exc:  # noqa: BLE001 — surface any DB issue as a clear fail
        c.fail("feature table", f"could not read customer_features ({exc})")
        return

    if HEALTHY_MIN <= rows <= HEALTHY_MAX:
        c.ok("row volume", f"{rows:,} rows (healthy band {HEALTHY_MIN:,}-{HEALTHY_MAX:,})")
    else:
        c.fail(
            "row volume",
            f"{rows:,} rows is outside {HEALTHY_MIN:,}-{HEALTHY_MAX:,} "
            "— looks injected; run `make reset`",
        )

    if null_sessions == 0:
        c.ok("schema canary", "avg_session_minutes fully populated")
    else:
        c.fail(
            "schema canary",
            f"{null_sessions:,} NULL avg_session_minutes — looks injected; run `make reset`",
        )


def report_alerting(c: Check) -> None:
    print("\nAlerting")
    if alert.slack_configured():
        c.info("Slack", "webhook configured — alerts will post to Slack")
    else:
        c.info("Slack", "no webhook — alerts will print to console (set one in .env to go live)")


def main() -> None:
    print("\nDemo preflight check")
    print("====================\n")

    c = Check()
    check_dependencies(c)
    check_artifacts(c)
    check_data_health(c)
    report_alerting(c)

    print("\n" + "-" * 40)
    if c.failures:
        print(f"NOT READY: {c.failures} problem(s) above. Fix them, then re-run.")
        sys.exit(1)
    print("READY. Final step: `make alert` should print all-green. Break a leg.")


if __name__ == "__main__":
    main()
