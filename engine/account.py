"""Is the Anthropic account accepting the tracker's calls?

An account that is out of credit, or a key that was revoked, refuses every
call until a person acts. On the reference instance the credit ran out on
Dec. 2, 2026 and nothing new was summarized for about 40 hours; the only
sign was a failed run among the usual ones. `engine.claude` now notes each
refusal here and clears the note on the next call that succeeds, and CI keeps
one self-closing issue from it.

    python -m engine.account --print-status --markdown account_body.md

State is data/claude_account.json, committed with the data:
    {"reason": "credit"|"key", "refused_since", "last_refused", "refusals", "message"}
The file exists only while calls are being refused. A run that makes no call
leaves it as it is: silence is not proof the account works again.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from .config import utf8_console

ACCOUNT_FILE = Path(os.environ.get("CLAUDE_ACCOUNT_FILE", "./data/claude_account.json"))

REASONS = {
    "credit": "The account is out of credit.",
    "key": "The API key was rejected.",
}


def refusal_reason(status: int | None, message: str) -> str | None:
    """Why the API refused a call, when the cause is the account itself and
    not this request: "credit", "key", or None for anything else."""
    if status in (401, 403):
        return "key"
    if status == 400 and "credit balance" in message.lower():
        return "credit"
    return None


def status() -> dict | None:
    """The standing refusal, or None while calls are being accepted."""
    try:
        data = json.loads(ACCOUNT_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) and data.get("reason") in REASONS else None


def note_refused(reason: str, message: str, now: datetime | None = None) -> None:
    stamp = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    entry = status() or {"refused_since": stamp, "refusals": 0}
    entry.update(reason=reason, last_refused=stamp, refusals=entry.get("refusals", 0) + 1,
                 message=str(message)[:300])
    ACCOUNT_FILE.parent.mkdir(parents=True, exist_ok=True)
    ACCOUNT_FILE.write_text(json.dumps(entry, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def note_accepted() -> None:
    if ACCOUNT_FILE.exists():           # the common case touches nothing
        ACCOUNT_FILE.unlink()


def render_markdown(entry: dict) -> str:
    fix = {
        "credit": "Add credit at console.anthropic.com (Plans & Billing), and turn on auto-reload "
                  "there so the balance cannot reach zero again.",
        "key": "Create a new key at console.anthropic.com and save it as the repository secret "
               "`ANTHROPIC_API_KEY` (Settings, Secrets and variables, Actions).",
    }[entry["reason"]]
    return "\n".join([
        f"**{REASONS[entry['reason']]}** Claude has refused the tracker's calls since "
        f"{entry.get('refused_since', 'an unknown time')} ({entry.get('refusals', 0)} calls, the last at "
        f"{entry.get('last_refused', 'an unknown time')}; times are UTC).",
        "",
        "Until this is fixed nothing new is summarized: new meetings stay off the tracker, "
        "agenda-only meetings are not upgraded, and no agenda previews are written. Nothing "
        "already published is lost, and the missed meetings are picked up by the first run "
        "after the fix.",
        "",
        f"**To fix:** {fix}",
        "",
        f"What the API said: `{entry.get('message', '')}`",
        "",
        "This issue closes itself after the next call that Claude accepts.",
    ]) + "\n"


def main() -> int:
    utf8_console()
    ap = argparse.ArgumentParser(description="Report whether Claude is refusing the tracker's calls.")
    ap.add_argument("--print-status", action="store_true", help="print only OK or REFUSED on stdout")
    ap.add_argument("--markdown", help="write an issue body here while calls are refused")
    args = ap.parse_args()
    entry = status()
    if args.markdown and entry:
        Path(args.markdown).write_text(render_markdown(entry), encoding="utf-8")
    if args.print_status:
        print("REFUSED" if entry else "OK")
    elif entry:
        print(f"[account]  Claude is refusing calls ({entry['reason']}) since {entry.get('refused_since')}")
    else:
        print("[account]  Claude is accepting calls, as far as the last call made")
    return 0


if __name__ == "__main__":
    sys.exit(main())
