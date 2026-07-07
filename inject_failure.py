"""
inject_failure.py
-----------------
Day 3 of the churn-observability demo.

Breaks the *raw* data in DuckDB in one specific, silent way so a downstream
check trips. Each failure mirrors one observability pillar:

  schema     a column arrives empty   -> session_minutes goes all-NULL, so
                                          avg_session_minutes becomes NULL and
                                          the dbt `not_null` test fails
  volume     rows drop                -> customers deleted until the feature
                                          table leaves the healthy 1500-4000
                                          band and the row-count test fails
  freshness  data not refreshed       -> raw `loaded_at` backdated 48h so
                                          `dbt source freshness` errors (>24h)
  drift      a feature drifts         -> support sentiment shifts negative.
                                          dbt tests still PASS (values present
                                          and valid) — only the Evidently drift
                                          check catches it. This is the silent
                                          model-degradation case.

None of these raise an error in the pipeline itself: `make run` still succeeds.
That's the whole point — the data is broken but nothing shouts about it until a
check looks.

Usage:  python inject_failure.py <schema|volume|freshness|drift>
Or via Make:  make inject-schema | inject-volume | inject-freshness | inject-drift

After schema / volume / drift the Make target rebuilds the feature table so the
breakage flows through. `make reset` puts everything back to healthy.
"""

import os
import sys

import duckdb

MODES = ("schema", "volume", "freshness", "freshness-warn", "drift", "drift-tenure")


def _connect():
    path = os.environ.get("DUCKDB_PATH", "data/churn.duckdb")
    if not os.path.exists(path):
        sys.exit(f"Database not found at {path}. Run `make run` first.")
    return duckdb.connect(path)


def _rowcount(result) -> int:
    """DuckDB returns the number of changed rows as a single-cell result."""
    row = result.fetchone()
    return int(row[0]) if row else 0


def inject_schema(con) -> None:
    # Simulate a real upstream column RENAME (session_minutes -> sessions_total).
    # In an append-style landing table the old column stays but stops being
    # populated, so the pipeline keeps reading `session_minutes` and silently
    # gets NULLs. We reproduce exactly that: rename the column (data now lives
    # under sessions_total), then re-add an empty session_minutes.
    con.execute("ALTER TABLE raw_events RENAME COLUMN session_minutes TO sessions_total")
    con.execute("ALTER TABLE raw_events ADD COLUMN session_minutes DOUBLE")
    print("SCHEMA failure: renamed session_minutes -> sessions_total upstream.")
    print("  -> the pipeline still reads session_minutes (now empty), so")
    print("     avg_session_minutes becomes NULL and the not_null test should FAIL.")


def inject_volume(con) -> None:
    keep = 1000  # below the 1500 lower band of the row-count test
    nc = _rowcount(con.execute(f"DELETE FROM raw_customers WHERE customer_id > {keep}"))
    ne = _rowcount(con.execute(f"DELETE FROM raw_events WHERE customer_id > {keep}"))
    print(f"VOLUME failure: dropped {nc:,} customers (and {ne:,} of their events).")
    print(f"  -> feature table falls to ~{keep:,} rows; the row-count test should FAIL.")


def inject_freshness(con) -> None:
    # Backdate the load timestamp so the source looks stale (>24h => error).
    nc = _rowcount(
        con.execute("UPDATE raw_customers SET loaded_at = loaded_at - INTERVAL 48 HOUR")
    )
    ne = _rowcount(
        con.execute("UPDATE raw_events SET loaded_at = loaded_at - INTERVAL 48 HOUR")
    )
    print(f"FRESHNESS failure: backdated loaded_at 48h on {nc:,} customers / {ne:,} events.")
    print("  -> `dbt source freshness` should ERROR (data >24h old).")


def inject_freshness_warn(con) -> None:
    # Backdate ~18h: past warn_after (12h) but under error_after (24h), so
    # `dbt source freshness` reports WARN, not error -> a P3 "worth a look" alert.
    nc = _rowcount(
        con.execute("UPDATE raw_customers SET loaded_at = loaded_at - INTERVAL 18 HOUR")
    )
    ne = _rowcount(
        con.execute("UPDATE raw_events SET loaded_at = loaded_at - INTERVAL 18 HOUR")
    )
    print(f"FRESHNESS warning: backdated loaded_at 18h on {nc:,} customers / {ne:,} events.")
    print("  -> `dbt source freshness` should WARN (12-24h old) -> P3 alert, not P1.")


def inject_drift(con) -> None:
    # Shift support-ticket sentiment strongly negative. Values stay in [-1, 1],
    # so every dbt test still passes — only the distribution has moved.
    n = _rowcount(
        con.execute(
            "UPDATE raw_events SET sentiment = GREATEST(sentiment - 0.6, -1) "
            "WHERE event_type = 'support_ticket'"
        )
    )
    print(f"DRIFT failure: shifted sentiment down on {n:,} support tickets.")
    print("  -> dbt tests still PASS; only `make check-drift` (Evidently) catches it.")


def inject_drift_tenure(con) -> None:
    # Scenario 3: a marketing campaign brings in a wave of newer users, so the
    # tenure_days distribution shifts younger. tenure_days is derived from
    # signup_date (date_diff to today), so we move signup dates toward today —
    # cutting everyone's tenure to ~40%. Values stay valid (>0), so dbt tests
    # still PASS; only the Evidently PSI check catches the shift.
    n = _rowcount(
        con.execute(
            "UPDATE raw_customers SET signup_date = "
            "current_date - CAST(date_diff('day', signup_date, current_date) * 0.4 AS INTEGER)"
        )
    )
    print(f"DRIFT (tenure) failure: shifted signup_date younger on {n:,} customers.")
    print("  -> tenure_days distribution moves; dbt tests still PASS,")
    print("     only `make check-drift` (Evidently PSI > 0.25) catches it.")


INJECTORS = {
    "schema": inject_schema,
    "volume": inject_volume,
    "freshness": inject_freshness,
    "freshness-warn": inject_freshness_warn,
    "drift": inject_drift,
    "drift-tenure": inject_drift_tenure,
}


def main() -> None:
    if len(sys.argv) != 2 or sys.argv[1] not in MODES:
        sys.exit(f"Usage: python inject_failure.py <{'|'.join(MODES)}>")

    mode = sys.argv[1]
    con = _connect()
    try:
        INJECTORS[mode](con)
    finally:
        con.close()


if __name__ == "__main__":
    main()
