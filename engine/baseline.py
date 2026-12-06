"""Freeze a period's numbers as the baseline later reports are measured against.

    python -m engine.baseline --from 2026-06-01 --to 2026-11-30
    python -m engine.baseline --from 2026-06-01 --to 2026-11-30 --out-dir data/baseline --force

A funder's final report compares the end of a grant with where things stood
before it. `engine.report` and `engine.coverage` count from the tracker's
records as they are on the day they run, and those records keep changing:
agenda-only summaries are upgraded, corrections are logged, old meetings are
re-summarized. So the numbers for "the six months before the grant" have to
be written down once, when the period closes, and left alone.

This writes two files, `<out-dir>/<YYYY-MM of --to>.md` and `.json`: the
funder report for the period, the coverage check for the period's last
calendar month, and a short table of the numbers the tracker cannot count
(readers, subscribers) for a person to fill in from the analytics and mailing
services. It refuses to overwrite a baseline that exists; `--force` is for a
baseline written by mistake. No API calls.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

from . import coverage, report
from .config import DATA_DIR, InstanceConfig, load_instance, utf8_console

BASELINE_DIR = DATA_DIR / "baseline"

# What the tracker cannot count. (number, where a person finds it)
BY_HAND = [
    ("Visits to the tracker page", "analytics: page views of the tracker's page, for the period"),
    ("Agenda previews opened before a meeting", "analytics: the goal \"Agenda Preview\" (carries the board and days before)"),
    ("\"Your chance to speak\" clicks", "analytics: the goal \"Chance To Speak\""),
    ("Correction-link clicks", "analytics: the goal \"Correction Link\""),
    ("Voter guide readers", "analytics: page views of the voter guide, for its last election"),
    ("Alert subscribers", "the mailing service; zero before alerts launch"),
]


def _demote(markdown: str) -> str:
    """A document's headings one level down, so it can sit under another's title."""
    return "\n".join("#" + line if line.startswith("#") else line for line in markdown.splitlines())


def _last_month(end: date) -> tuple[date, date]:
    return end.replace(day=1), end


def build(cfg: InstanceConfig, start: date, end: date, *, today: date | None = None, **records) -> dict:
    """{frozen, start, end, report, coverage}. `records` passes state, ledger,
    corrections, displayed and seen through to the two builders (tests)."""
    today = today or date.today()
    rep = report.build(cfg, start, end, today=today,
                       **{k: v for k, v in records.items() if k in ("state", "ledger", "corrections", "displayed")})
    c_start, c_end = _last_month(end)
    cov = coverage.build(cfg, c_start, c_end, today=today,
                         **{k: v for k, v in records.items() if k in ("state", "seen")})
    return {"instance": cfg.name, "frozen": today.isoformat(), "start": start.isoformat(),
            "end": end.isoformat(), "report": rep, "coverage": cov}


def render_markdown(d: dict) -> str:
    long = lambda iso: f"{date.fromisoformat(iso):%B} {date.fromisoformat(iso).day}, {date.fromisoformat(iso).year}"
    out = [
        f"# {d['instance']}: baseline, {long(d['start'])} to {long(d['end'])}",
        "",
        f"Frozen on {long(d['frozen'])}. This file is the starting point later reports are compared "
        "with. It is not regenerated: the tracker's records keep changing, and a baseline that moved "
        "would be no baseline. The numbers behind it are in the `.json` file beside it.",
        "",
        "## Numbers to add by hand",
        "",
        "The tracker cannot count readers or subscribers. Fill these in from the services that can, "
        "for the same period, and commit the file.",
        "",
        "| Number | Value | Where to find it |",
        "|---|---|---|",
    ]
    out += [f"| {name} |  | {where} |" for name, where in BY_HAND]
    out += ["", _demote(report.render_markdown(d["report"])).rstrip(), "",
            _demote(coverage.render_markdown(d["coverage"])).rstrip(), ""]
    return "\n".join(out)


def write(cfg: InstanceConfig, start: date, end: date, out_dir: Path, *, force: bool = False,
          today: date | None = None, **records) -> list[Path]:
    """Write the baseline's two files. Raises FileExistsError when one exists and `force` is not set."""
    stem = out_dir / f"{end:%Y-%m}"
    files = [stem.with_suffix(".md"), stem.with_suffix(".json")]
    existing = [f for f in files if f.exists()]
    if existing and not force:
        raise FileExistsError(f"{existing[0]} exists; a baseline is written once (--force replaces it)")
    data = build(cfg, start, end, today=today, **records)
    out_dir.mkdir(parents=True, exist_ok=True)
    files[0].write_text(render_markdown(data), encoding="utf-8")
    files[1].write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return files


def main() -> int:
    utf8_console()
    ap = argparse.ArgumentParser(description="Freeze a period's numbers as a baseline.")
    ap.add_argument("--from", dest="start", required=True, help="first day, YYYY-MM-DD")
    ap.add_argument("--to", dest="end", required=True, help="last day, YYYY-MM-DD; must be in the past")
    ap.add_argument("--out-dir", default=str(BASELINE_DIR))
    ap.add_argument("--force", action="store_true", help="replace a baseline that exists")
    args = ap.parse_args()
    start, end = date.fromisoformat(args.start), date.fromisoformat(args.end)
    if start > end:
        print("[err]  --from is after --to")
        return 1
    if end >= date.today():
        print("[err]  the period has not closed: --to must be before today")
        return 1
    try:
        files = write(load_instance(), start, end, Path(args.out_dir), force=args.force)
    except FileExistsError as e:
        print(f"[err]  {e}")
        return 1
    for f in files:
        print(f"[baseline]  wrote {f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
