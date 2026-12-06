"""The "How this works" page: how summaries are made, what is checked, what
has been corrected, and how complete last month's coverage was.

    python -m engine.about [--out-dir frontend/public]

Readers trust an AI-written summary more when they are told what the software
did, what a person checks, and how an error gets fixed, than when they see a
bare "AI" label. This page says those things in one place, from the
instance's own config and records, and is rewritten with the meeting pages
(`engine.pages` calls `write`) so its numbers stay current:

  - the boards covered (published ones only);
  - how a summary is made and what the software checks, which is the same for
    every instance because it describes this engine;
  - what a person checks: the corrections practice, plus the newsroom's own
    sentence about reading summaries (`instance.review_note`) when it has
    given one. Nothing is claimed about review that the config does not say;
  - the residents' naming rules;
  - the corrections log by date, meeting and kind. The text of a fix is left
    out: a "privacy" entry's text is the very name that was withheld;
  - last calendar month's coverage by board: meetings on the tracker, with a
    summary of what happened, still waiting, overdue.

Gated like the meeting pages by `seo.pages_base_url`. No API calls.
"""

from __future__ import annotations

import argparse
import html
import sys
from datetime import date, timedelta
from pathlib import Path

from . import coverage
from .config import InstanceConfig, load_instance, utf8_console
from .scrub import load_corrections
from .state import load_state

E = html.escape
KINDS = {"correction": "An error fixed", "privacy": "A name or detail withheld"}


def _long(d: date) -> str:
    return f"{d:%B} {d.day}, {d.year}"


def _last_month(today: date) -> tuple[date, date]:
    end = today.replace(day=1) - timedelta(days=1)
    return end.replace(day=1), end


def _corrections_rows(cfg: InstanceConfig, corrections: list[dict], state: dict, base_url: str) -> str:
    hidden = cfg.hidden_keys
    rows = []
    for c in sorted(corrections, key=lambda c: str(c.get("date", "")), reverse=True):
        info = state.get("processed", {}).get(c.get("id"), {})
        if info.get("source") in hidden:
            continue
        title = info.get("title") or "A meeting no longer on file"
        board = cfg.by_key[info["source"]].name if info.get("source") in cfg.by_key else ""
        try:
            when = _long(date.fromisoformat(str(c.get("date", ""))))
        except ValueError:
            when = str(c.get("date", ""))
        link = (f'<a href="{E(base_url)}/meetings/{E(str(c.get("id", "")))}/">{E(title)}</a>'
                if info else E(title))
        rows.append(f"<tr><td>{E(when)}</td><td>{link}{(' · ' + E(board)) if board else ''}</td>"
                    f"<td>{E(KINDS.get(c.get('kind'), 'A fix'))}</td></tr>")
    return "\n".join(rows)


def render(cfg: InstanceConfig, base_url: str, noindex: bool, *, today: date | None = None,
           corrections: list[dict] | None = None, state: dict | None = None,
           coverage_data: dict | None = None) -> str:
    today = today or date.today()
    corrections = load_corrections() if corrections is None else corrections
    state = load_state() if state is None else state
    start, end = _last_month(today)
    cov = coverage_data if coverage_data is not None else coverage.build(cfg, start, end, today=today, state=state)

    theme = {"background": cfg.theme.get("background", "#ffffff"), "ink": cfg.theme.get("ink", "#1a1a1a"),
             "divider": cfg.theme.get("divider", "#dddddd")}
    tracker = cfg.tracker_page_url or cfg.newsroom_url
    page_url = f"{base_url}/about/"
    title = f"How the {cfg.name} works"
    desc = (f"How {cfg.newsroom} makes its AI-assisted summaries of local government meetings, "
            "what is checked, what has been corrected and how to ask for a fix.")
    boards = [j.name for j in cfg.jurisdictions if j.key not in cfg.hidden_keys]
    board_list = "".join(f"<li>{E(b)}</li>" for b in boards)

    fixed = sum(1 for c in corrections if c.get("kind") == "correction")
    withheld = sum(1 for c in corrections if c.get("kind") == "privacy")
    log_rows = _corrections_rows(cfg, corrections, state, base_url)
    log = (f"<table><thead><tr><th>Date</th><th>Meeting</th><th>What it was</th></tr></thead>"
           f"<tbody>\n{log_rows}\n</tbody></table>" if log_rows else "<p>No fixes have been logged yet.</p>")
    ask = (f'To ask for a correction, use the "Request a correction" link on any summary or write to '
           f'<a href="mailto:{E(cfg.corrections_email)}">{E(cfg.corrections_email)}</a>.'
           if cfg.corrections_email else
           f'To ask for a correction, contact <a href="{E(cfg.newsroom_url)}">{E(cfg.newsroom)}</a>.')
    review = f"<p>{E(cfg.review_note)}</p>" if cfg.review_note else ""

    cov_rows = "\n".join(
        f"<tr><td>{E(b['name'])}</td><td>{b['meetings']}</td><td>{b['after'].get('summary', 0)}</td>"
        f"<td>{b['after'].get('waiting', 0)}</td><td>{b['after'].get('overdue', 0)}</td></tr>"
        for b in cov["boards"])
    robots_meta = '<meta name="robots" content="noindex, nofollow">\n' if noindex else ""

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
{robots_meta}<title>{E(title)} | {E(cfg.newsroom)}</title>
<meta name="description" content="{E(desc)}">
<link rel="canonical" href="{E(page_url)}">
<meta property="og:type" content="article">
<meta property="og:site_name" content="{E(cfg.newsroom)}">
<meta property="og:title" content="{E(title)}">
<meta property="og:description" content="{E(desc)}">
<meta property="og:url" content="{E(page_url)}">
<style>
  body {{ margin:0; font-family: Georgia, 'Times New Roman', serif; background:{theme['background']}; color:{theme['ink']}; line-height:1.65; font-size:17px; }}
  .wrap {{ max-width: 720px; margin: 0 auto; padding: 0 18px 56px; }}
  header.site {{ background:{theme['ink']}; padding:14px 18px; }}
  header.site a {{ color:#fff; text-decoration:none; font-family: Arial, Helvetica, sans-serif; font-weight:bold; letter-spacing:0.08em; font-size:14px; }}
  h1 {{ font-size:30px; line-height:1.2; margin:30px 0 10px; }}
  h2 {{ font-size:20px; border-bottom:1px solid {theme['divider']}; padding-bottom:4px; margin-top:34px; }}
  a {{ color:{theme['ink']}; }}
  li {{ margin-bottom:6px; }}
  table {{ border-collapse:collapse; width:100%; font-size:15px; margin-top:8px; }}
  th, td {{ text-align:left; padding:7px 10px 7px 0; border-bottom:1px solid {theme['divider']}; vertical-align:top; }}
  th {{ font-family: Arial, Helvetica, sans-serif; font-size:12px; letter-spacing:0.08em; text-transform:uppercase; }}
  .scroll {{ overflow-x:auto; }}
  .note {{ font-size:14.5px; color:#5a5a5a; }}
  footer {{ margin-top:44px; font-size:13px; color:#5a5a5a; border-top:1px solid {theme['divider']}; padding-top:12px; }}
</style>
</head>
<body>
<header class="site"><a href="{E(tracker)}">{E(cfg.newsroom.upper())} — {E(cfg.name.upper())}</a></header>
<main class="wrap">
  <h1>{E(title)}</h1>
  <p>{E(cfg.newsroom)} built this tracker so residents can see what their local governments are about to decide and what they decided. This page says how the summaries are made, what can go wrong and how to get an error fixed.</p>

  <h2>What it covers</h2>
  <p>The tracker follows the public meetings of:</p>
  <ul>{board_list}</ul>

  <h2>How a summary is made</h2>
  <ol>
    <li><strong>Before a meeting.</strong> Software reads the agenda the government posts and writes a short account of what is scheduled. It is marked "Agenda only" because nothing has been decided yet.</li>
    <li><strong>After a meeting.</strong> The software reads the record of what happened and writes the summary again from that. The record is the government's own recording, its minutes or its official vote record, whichever it publishes.</li>
    <li><strong>Who writes it.</strong> The writing is done by Claude, an artificial intelligence program made by Anthropic, following rules {E(cfg.newsroom)} set: short sentences, everyday words, government terms explained, and every name and number kept exactly as the record has it.</li>
  </ol>
  <p>Each summary says at the top which record it was written from, and links to that record.</p>

  <h2>What the software checks</h2>
  <ul>
    <li><strong>Vote tallies said aloud.</strong> When a chair announces a result, such as "Motion passes 9 to 2," a separate program finds it in the recording and hands it to the AI, so the tally is not left to the AI's reading.</li>
    <li><strong>Each member's vote.</strong> Where a government publishes how each member voted, the tracker shows that official record. A name is listed as a "no" vote only when the record says so.</li>
    <li><strong>Decisions without a vote.</strong> A sentence saying something was approved, with no vote in the summary to show for it, is flagged for a reporter to check against the record.</li>
    <li><strong>Home addresses.</strong> A separate program removes residents' home addresses from every summary.</li>
  </ul>

  <h2>What a person checks</h2>
  {review}
  <p>An editor at {E(cfg.newsroom)} reads every request for a correction, and every fix is logged below. A fix stays in place even if the summary is later written again.</p>

  <h2>What can go wrong</h2>
  <p>AI makes mistakes. It can mishear a name in a recording, miss a vote or state something more firmly than the record does. A summary is a guide to the record, not the record. Before you rely on one, check the recording or the minutes it links to.</p>

  <h2>Who is named</h2>
  <ul>
    <li>Elected officials and government staff are named.</li>
    <li>A resident who speaks at a meeting is named only when the record states the name clearly, and never with a home address.</li>
    <li>Students and other minors are never named.</li>
    <li>No private person is named in connection with a health condition.</li>
  </ul>

  <h2>Corrections</h2>
  <p>{fixed} error{'s' if fixed != 1 else ''} fixed and {withheld} name{'s' if withheld != 1 else ''} or detail{'s' if withheld != 1 else ''} withheld since the log began. {ask}</p>
  <div class="scroll">{log}</div>

  <h2>How complete it is</h2>
  <p>For {E(_long(start))} to {E(_long(end))}, counted from the tracker's own records on {E(_long(today))}.</p>
  <div class="scroll"><table>
    <thead><tr><th>Board</th><th>Meetings on the tracker</th><th>With a summary of what happened</th><th>Still waiting</th><th>Overdue</th></tr></thead>
    <tbody>
{cov_rows}
    </tbody>
  </table></div>
  <p class="note">"Still waiting" means the recording or minutes had not been published when this was counted. "Overdue" means they are later than that board usually takes. A meeting held in closed session has no recording and is not counted as waiting.</p>

  <footer>Published by <a href="{E(cfg.newsroom_url)}">{E(cfg.newsroom)}</a> · <a href="{E(tracker)}">Open the tracker</a></footer>
</main>
</body>
</html>
"""


def write(cfg: InstanceConfig, out_root: Path, base_url: str, noindex: bool, **kw) -> Path:
    """Write <out_root>/about/index.html and return its path."""
    page = out_root / "about" / "index.html"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(render(cfg, base_url, noindex, **kw), encoding="utf-8")
    return page


def main() -> int:
    utf8_console()
    ap = argparse.ArgumentParser(description="Write the 'How this works' page.")
    ap.add_argument("--out-dir", default="frontend/public")
    args = ap.parse_args()
    cfg = load_instance()
    base_url = (cfg.seo or {}).get("pages_base_url", "").rstrip("/")
    if not base_url:
        print("[about]  seo.pages_base_url not configured; no page written.")
        return 0
    page = write(cfg, Path(args.out_dir), base_url, bool((cfg.seo or {}).get("noindex", False)))
    print(f"[about]  wrote {page}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
