"""
alert.py
--------
Day 4 of the churn-observability demo: the alerting layer.

A tiny, dependency-light helper that turns a failed check into a notification.
It posts to a Slack incoming webhook when one is configured, and otherwise
prints a clearly-formatted alert to the console — so the demo works on stage
with or without a live Slack workspace.

Configure Slack by exporting a webhook URL (or putting it in a local .env):

    export SLACK_WEBHOOK_URL="https://hooks.slack.com/services/XXX/YYY/ZZZ"

Severity follows the demo's pillar map:
    Freshness, Schema  -> P1   (a contract/SLA breach — page someone)
    Volume, Distribution -> P2 (a quality signal — investigate)

This module is imported by run_checks.py; it has no side effects on import.
"""

import os
import textwrap
from dataclasses import dataclass, field
from datetime import datetime
from typing import List

import requests

# Wrap console detail/fix text so the alert box never gets wider than a
# projector can show, no matter how long a finding is.
CONSOLE_WRAP = 84

WEBHOOK_ENV = "SLACK_WEBHOOK_URL"
ENV_FILE = ".env"

# Severity -> emoji, used in both Slack and console output.
SEVERITY_EMOJI = {"P1": "🔴", "P2": "🟠", "P3": "🟡"}

# Alert routing: who owns each kind of failure, and an optional per-route Slack
# webhook so different alerts can go to different channels. If the route's
# webhook env var isn't set, we fall back to the shared SLACK_WEBHOOK_URL — so
# routing degrades gracefully to one channel, but the owner is always named.
ROUTES = {
    "data": {"label": "on-call data engineer", "env": "SLACK_WEBHOOK_URL_DATA"},
    "ml": {"label": "ML engineer + model owner", "env": "SLACK_WEBHOOK_URL_ML"},
}


@dataclass
class Alert:
    """One thing that's broken, ready to be announced."""

    pillar: str          # "Freshness" | "Schema" | "Volume" | "Distribution"
    severity: str        # "P1" | "P2" | "P3"
    summary: str         # one-line headline of what's wrong
    details: List[str] = field(default_factory=list)  # where the bad data is
    fix: str = ""        # one-line "where to go fix it" hint
    route: str = "data"  # who this pages: a key in ROUTES ("data" | "ml")

    @property
    def emoji(self) -> str:
        return SEVERITY_EMOJI.get(self.severity, "⚠️")

    @property
    def route_label(self) -> str:
        return ROUTES.get(self.route, ROUTES["data"])["label"]

    @property
    def headline(self) -> str:
        if self.severity == "P3":
            return f"{self.severity} · {self.pillar} warning"
        return f"{self.severity} · {self.pillar} check failed"


def _env_or_dotenv(key: str) -> str:
    """Read a key from the environment, or from a gitignored .env file."""
    val = os.environ.get(key)
    if val:
        return val.strip()
    if os.path.exists(ENV_FILE):
        with open(ENV_FILE) as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, value = line.partition("=")
                if k.strip() == key:
                    return value.strip().strip("'\"")
    return ""


def _load_webhook(route: str = "") -> str:
    """
    Webhook URL for a given route: the route-specific one if configured
    (SLACK_WEBHOOK_URL_DATA / _ML), else the shared SLACK_WEBHOOK_URL.
    """
    if route in ROUTES:
        specific = _env_or_dotenv(ROUTES[route]["env"])
        if specific:
            return specific
    return _env_or_dotenv(WEBHOOK_ENV)


def _slack_payload(alert: Alert) -> dict:
    """Build a Slack Block Kit message for one alert."""
    detail_text = "\n".join(f"• {line}" for line in alert.details) or "_no extra detail_"
    section_text = f"*{alert.summary}*\n{detail_text}"
    if alert.fix:
        section_text += f"\n\n*Fix:* {alert.fix}"
    section_text += f"\n*Routed to:* {alert.route_label}"
    fallback = f"{alert.emoji} {alert.headline} — {alert.summary}"
    return {
        "text": fallback,  # notification preview / fallback for old clients
        "blocks": [
            {
                "type": "header",
                "text": {"type": "plain_text", "text": f"{alert.emoji} {alert.headline}"},
            },
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": section_text},
            },
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": (
                            f"churn-canary · data observability demo · "
                            f"{datetime.now():%Y-%m-%d %H:%M:%S}"
                        ),
                    }
                ],
            },
        ],
    }


def _post_to_slack(url: str, payload: dict) -> bool:
    """
    POST the payload to Slack. Returns True on success, False on any failure.

    Uses `requests` (not stdlib urllib) on purpose: requests ships certifi's CA
    bundle, so TLS to hooks.slack.com works out of the box — macOS Python builds
    often can't verify the cert otherwise, which would silently kill live alerts.
    """
    try:
        resp = requests.post(url, json=payload, timeout=10)
        if resp.status_code == 200:
            return True
        print(
            f"  (Slack returned {resp.status_code}: {resp.text[:80]} "
            "— falling back to console)"
        )
        return False
    except requests.RequestException as exc:
        print(f"  (Slack post failed: {exc} — falling back to console)")
        return False


def _print_to_console(alert: Alert) -> None:
    """Render an alert as a boxed console message — visible from the back row."""
    lines = [
        f"{alert.emoji}  ALERT  {alert.headline}",
        f"   {alert.summary}",
    ]
    for detail in alert.details:
        wrapped = textwrap.wrap(detail, width=CONSOLE_WRAP) or [detail]
        for i, seg in enumerate(wrapped):
            lines.append(("     • " if i == 0 else "       ") + seg)
    if alert.fix:
        wrapped = textwrap.wrap(alert.fix, width=CONSOLE_WRAP) or [alert.fix]
        for i, seg in enumerate(wrapped):
            lines.append(("   → Fix: " if i == 0 else "          ") + seg)
    lines.append(f"   ↳ Routed to: {alert.route_label}")
    width = max(len(line) for line in lines) + 2
    bar = "=" * width
    print(bar)
    for line in lines:
        print(line)
    print(bar)


def send_alert(alert: Alert) -> str:
    """
    Announce one alert. Posts to Slack if a webhook is configured and reachable,
    otherwise prints to the console. Returns the channel actually used
    ("slack" or "console") so callers can summarise.
    """
    url = _load_webhook(alert.route)
    if url and _post_to_slack(url, _slack_payload(alert)):
        print(f"  {alert.emoji} Sent to Slack ({alert.route_label}): {alert.headline}")
        return "slack"

    _print_to_console(alert)
    return "console"


def slack_configured() -> bool:
    """True when a webhook URL is available (env var or .env)."""
    return bool(_load_webhook())
