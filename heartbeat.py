"""
heartbeat.py
------------
The monitor's dead-man's switch (alerting Principle 6: silence is also a failure).

Two layers of "did it run?" protection exist in this project:

  1. The PIPELINE dead-man's switch is the freshness check itself: if the data
     pipeline stops running, the data goes stale and `make alert` raises a
     freshness alert. Not running the pipeline *is* a detectable failure.

  2. The MONITOR dead-man's switch is THIS script: if the monitor (`make alert`)
     itself stops running, nobody's watching — and no alert would ever fire.
     So something external (cron / launchd) runs `make heartbeat` on a schedule;
     it checks when the monitor last ran and alerts if that was too long ago.

Schedule it with cron (every 30 min):
    */30 * * * * cd /path/to/churn-canary && make heartbeat

Usage:  python heartbeat.py [max_age_hours]   (default 6)
Or via Make:  make heartbeat
"""

import sys
from datetime import datetime, timezone

import metrics
from alert import Alert, send_alert

DEFAULT_MAX_AGE_HOURS = 6.0


def hours_since(iso):
    try:
        then = datetime.fromisoformat(iso)
        if then.tzinfo is None:
            then = then.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - then).total_seconds() / 3600
    except (TypeError, ValueError):
        return None


def main():
    max_age = float(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_MAX_AGE_HOURS
    last = metrics.last_run_time()

    if last is None:
        send_alert(Alert(
            "Monitor", "P1",
            "Dead-man's switch: the monitor has never run (no history).",
            ["No `make alert` run has ever been recorded."],
            fix="check the scheduler — the monitor isn't running at all.",
            route="data",
        ))
        sys.exit(1)

    age = hours_since(last)
    if age is not None and age > max_age:
        send_alert(Alert(
            "Monitor", "P1",
            "Dead-man's switch: the monitor hasn't run — silence is a failure.",
            [f"Last run was ~{age:.0f}h ago (expected within {max_age:.0f}h).",
             "No checks have run recently, so no failure would have alerted."],
            fix="check the scheduler / host — the monitor job has stopped.",
            route="data",
        ))
        sys.exit(1)

    shown = f"{age:.1f}h ago" if age is not None else last
    print(f"Heartbeat OK — monitor last ran {shown} (threshold {max_age:.0f}h).")


if __name__ == "__main__":
    main()
