"""Meetings skipped because their agenda could not be read.

    python -m engine.unread --print-count --markdown unread_body.md

A board that creates its meetings from a portal (no recording) is summarized
from the agenda. When the agenda yields no text the meeting is skipped and
tried again next run, which is right for an agenda that is not posted yet and
wrong when the document is there but the tracker cannot read it: the run
stays green and the meeting never gets a card. In late 2026 Kronenwetter lost
three meetings over three weeks that way (the address its agendas were read
from had started turning programs away) and nothing said so.

The pipeline notes each such skip here the first time (unread_agendas.json at
the repo root, committed by CI):
    {meeting_id: {first_seen, title, source, date, url}}
A meeting leaves the list when it is processed, listed in instance.skip_ids
(the operator's lever for a meeting with nothing to read), or UNREAD_KEEP_DAYS
past its date. One still there UNREAD_HOURS after it was first skipped, and
whose date has come, goes into the self-closing issue. A meeting still ahead
is left out: its agenda is probably not posted yet.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .config import load_instance, utf8_console
from .state import load_state

UNREAD_FILE = Path(os.environ.get("UNREAD_FILE", "./unread_agendas.json"))
UNREAD_HOURS = int(os.environ.get("UNREAD_HOURS", "24"))
UNREAD_KEEP_DAYS = 60


def _load() -> dict:
    if not UNREAD_FILE.exists():
        return {}
    try:
        data = json.loads(UNREAD_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def _save(data: dict) -> None:
    UNREAD_FILE.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def note(meeting_id: str, title: str, source_key: str, day: str, url: str,
         now: datetime | None = None) -> None:
    """Record the first time a meeting was skipped for an unreadable agenda.
    `day` is the meeting's date, YYYY-MM-DD or YYYYMMDD."""
    data = _load()
    if meeting_id in data:
        return
    digits = day.replace("-", "")
    data[meeting_id] = {
        "first_seen": (now or datetime.now(timezone.utc)).isoformat(timespec="seconds"),
        "title": title, "source": source_key,
        "date": f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}", "url": url,
    }
    _save(data)


def waiting(processed: dict, skip_ids, now: datetime | None = None, today: date | None = None) -> list[dict]:
    """Meetings still unread after UNREAD_HOURS whose date has come, oldest
    meeting first, as [{id, title, source, date, url, age_hours}]. Prunes the
    list first."""
    now = now or datetime.now(timezone.utc)
    today = today or now.date()
    data = _load()
    live = {}
    for mid, info in data.items():
        try:
            held = date.fromisoformat(info["date"])
            datetime.fromisoformat(info["first_seen"])
        except (KeyError, ValueError, TypeError):
            continue
        if mid in processed or mid in skip_ids or held < today - timedelta(days=UNREAD_KEEP_DAYS):
            continue
        live[mid] = info
    if live != data:
        _save(live)
    out = []
    for mid, info in live.items():
        age_h = (now - datetime.fromisoformat(info["first_seen"])).total_seconds() / 3600
        if age_h >= UNREAD_HOURS and date.fromisoformat(info["date"]) <= today:
            out.append({"id": mid, **{k: info.get(k, "") for k in ("title", "source", "date", "url")},
                        "age_hours": round(age_h)})
    return sorted(out, key=lambda m: (m["date"], m["source"], m["title"]))


def render_markdown(cfg, stuck: list[dict]) -> str:
    lines = [
        "The tracker found these meetings on a board's site but could not read an agenda for them, "
        f"so they have no card. Each has been tried for at least {UNREAD_HOURS} hours.",
        "",
    ]
    for m in stuck:
        name = cfg.by_key[m["source"]].name if m["source"] in cfg.by_key else m["source"]
        hidden = " (hidden board)" if m["source"] in cfg.hidden_keys else ""
        link = f"[{m['title']}]({m['url']})" if m["url"] else m["title"]
        lines.append(f"- **{name}**{hidden}: {link}, first skipped {m['age_hours']}h ago (`{m['id']}`)")
    lines += [
        "",
        "**What it usually means.** One meeting: the board has not posted an agenda, or posted "
        "one the tracker cannot read (a scan Tesseract could not read, a format it does not open). "
        "Open the link and look. Several from one board: the place its agendas are read from has "
        "changed or is turning programs away, and the adapter needs a look.",
        "",
        "A meeting with nothing to read can be dismissed by adding its id to `instance.skip_ids` "
        f"in instance.json. Entries also leave {UNREAD_KEEP_DAYS} days after the meeting. This "
        "issue closes itself when nothing is waiting.",
    ]
    return "\n".join(lines) + "\n"


def main() -> int:
    utf8_console()
    ap = argparse.ArgumentParser(description="Meetings skipped because their agenda could not be read.")
    ap.add_argument("--markdown", help="write an issue body here when anything is waiting")
    ap.add_argument("--print-count", action="store_true", help="print only the count on stdout")
    args = ap.parse_args()
    cfg = load_instance()
    stuck = waiting(load_state().get("processed", {}), cfg.skip_ids)
    for m in stuck:
        print(f"  unread: {m['age_hours']:4d}h  {m['source']:14s} {m['date']}  {m['title'][:60]}", file=sys.stderr)
    print(f"{len(stuck)} meeting(s) with an agenda the tracker could not read for {UNREAD_HOURS}h+", file=sys.stderr)
    if args.markdown and stuck:
        Path(args.markdown).write_text(render_markdown(cfg, stuck), encoding="utf-8")
    if args.print_count:
        print(len(stuck))
    return 0


if __name__ == "__main__":
    sys.exit(main())
