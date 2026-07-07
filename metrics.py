"""
metrics.py
----------
A tiny local metrics + outcome history — the substrate for the alerting
principles that need *time*, not just a single snapshot:

  - SLO / error-budget burn (alert only when a pillar fails too often lately)
  - statistical anomaly detection (is today's row count an outlier vs history?)
  - the monitor's dead-man's switch (when did the monitor last run?)

History is a JSONL file under models/ (gitignored, survives `make reset`). Each
`make alert` run appends one line. At scale you'd swap this for a real metrics
store (Prometheus, a warehouse table) — the interface is deliberately small.
"""

import json
import os
import statistics
from datetime import datetime, timezone

HISTORY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models", "metrics_history.jsonl")

# SLO: the fraction of runs each pillar is expected to pass. The error budget is
# what's left (1 - target). We judge the burn over a rolling window of runs and
# only alert when recent failures have eaten past the budget — i.e. a *sustained*
# problem, not a single blip.
SLO_TARGET = 0.95
SLO_WINDOW = 20
SLO_MIN_SAMPLES = 5          # don't judge burn until we've seen this many runs
SLO_MIN_FAILS = 3            # and at least this many failures (ignore one-offs)

ANOMALY_SIGMA = 3.0          # |z| beyond this is a statistical outlier
ANOMALY_MIN_SAMPLES = 5


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def record(run):
    """Append one run's outcome. run = {ts, pillars: {name: status}, metrics: {}}."""
    try:
        os.makedirs(os.path.dirname(HISTORY), exist_ok=True)
        with open(HISTORY, "a") as fh:
            fh.write(json.dumps(run) + "\n")
    except OSError:
        pass  # history is best-effort; never break the monitor over it


def read_history(limit=None):
    if not os.path.exists(HISTORY):
        return []
    try:
        with open(HISTORY) as fh:
            rows = [json.loads(line) for line in fh if line.strip()]
    except (OSError, json.JSONDecodeError):
        return []
    return rows[-limit:] if limit else rows


def last_run_time():
    """ISO timestamp of the most recent recorded run, or None."""
    rows = read_history()
    return rows[-1].get("ts") if rows else None


def slo_burn(window=SLO_WINDOW, target=SLO_TARGET):
    """
    Per pillar over the last `window` runs: failure rate vs the error budget.
    Returns {pillar: {fail_rate, budget, fails, n, burning}}. `burning` is True
    only when there are enough samples AND enough failures AND the failure rate
    has exceeded the budget — so a single red run doesn't page anyone.
    """
    rows = read_history(window)
    budget = round(1 - target, 4)
    pillars = {}
    for row in rows:
        for pillar, status in row.get("pillars", {}).items():
            pillars.setdefault(pillar, []).append(status)

    out = {}
    for pillar, statuses in pillars.items():
        n = len(statuses)
        fails = sum(1 for s in statuses if s == "FAIL")
        fail_rate = round(fails / n, 4) if n else 0.0
        burning = (
            n >= SLO_MIN_SAMPLES
            and fails >= SLO_MIN_FAILS
            and fail_rate > budget
        )
        out[pillar] = {
            "fail_rate": fail_rate, "budget": budget,
            "fails": fails, "n": n, "burning": burning,
        }
    return out


def zscore(metric, value, window=SLO_WINDOW):
    """
    How anomalous `value` is vs recent history of `metric`, in standard
    deviations. None if there isn't enough history. If history is perfectly
    flat (sd == 0), any different value is treated as a hard anomaly (inf).
    """
    vals = [
        r.get("metrics", {}).get(metric)
        for r in read_history(window)
        if isinstance(r.get("metrics", {}).get(metric), (int, float))
    ]
    if len(vals) < ANOMALY_MIN_SAMPLES:
        return None
    mu = statistics.mean(vals)
    sd = statistics.pstdev(vals)
    if sd == 0:
        return 0.0 if value == mu else float("inf")
    return (value - mu) / sd


def _print_dashboard():
    """`make slo` — the error-budget view across recorded runs."""
    hist = read_history()
    burn = slo_burn()
    print("\nSLO / error-budget status")
    print("-------------------------")
    print(f"  Runs recorded : {len(hist)}")
    print(f"  Target        : {SLO_TARGET:.0%} pass per pillar  (budget {1 - SLO_TARGET:.0%})")
    print(f"  Window        : last {SLO_WINDOW} runs\n")
    if not burn:
        print("  No history yet — run `make alert` a few times.")
        return
    for pillar, b in sorted(burn.items()):
        flag = "🔥 BURNING" if b["burning"] else "ok"
        print(
            f"  {pillar:<13} pass {1 - b['fail_rate']:.0%}  "
            f"({b['fails']}/{b['n']} failed)  {flag}"
        )
    print()


if __name__ == "__main__":
    _print_dashboard()
