"""The alert email — one message holding everything new, written in pieces.

    python -m engine.alert_mail --since 2027-03-22T11:00:00+00:00 --out-dir alert_preview
    python -m engine.alert_mail --since ... --out-dir ... --follow board:wausau --follow issue:public_safety

One email goes out on a morning when something is new (engine.alerts holds
what is new). The email service, not the tracker, builds each subscriber's
copy: it shows a subscriber only the items that match a board or an issue
they ticked. So the message is written as items that each stand alone, and
`compose` takes a `wrap` function, which an adapter for a service uses to put
that service's show/hide marks around each item. `follows(entry)` names what
an item matches ("board:wausau", "issue:public_safety"); the same names are
the audience of the send.

Because every subscriber sees a different selection, nothing outside an item
may depend on which items are shown: there are no section headings and no
counts, each item says what kind it is, and the subject is the same for all.

This module sends nothing, makes no network call and never sees a
subscriber. `--out-dir` writes alert.html and alert.txt for a person to look
at; with `--follow` it writes the copy a subscriber with those choices would
get. The directory is the caller's to choose: a preview is not part of the
published site.
"""

from __future__ import annotations

import argparse
import html
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable
from urllib.parse import quote
from zoneinfo import ZoneInfo

from . import alerts
from .config import InstanceConfig, load_instance, utf8_console
from .contrast import WHITE, readable, readable_both_ways

E = html.escape
MAX_ITEMS = 5      # agenda lines listed under "Up for a vote"
_AP_MONTHS = ("Jan.", "Feb.", "March", "April", "May", "June", "July", "Aug.", "Sept.", "Oct.", "Nov.", "Dec.")
Wrap = Callable[[dict, str, str], str]      # (entry, the item's markup, "html" | "text") -> markup


def ap_day(d: date, today: date) -> str:
    """ "Thursday, Dec. 10", led by "Today" or "Tomorrow" when it is."""
    label = f"{d.strftime('%A')}, {_AP_MONTHS[d.month - 1]} {d.day}"
    if d == today:
        return f"Today, {label}"
    if d == today + timedelta(days=1):
        return f"Tomorrow, {label}"
    return label


def ap_time(clock: str) -> str:
    """ "5:00 PM" -> "5 p.m.", "5:30 PM" -> "5:30 p.m.", "12:00 PM" -> "noon"; "" stays ""."""
    if not clock:
        return ""
    t = datetime.strptime(clock.strip(), "%I:%M %p")
    if (t.hour, t.minute) == (12, 0):
        return "noon"
    hour = t.hour % 12 or 12
    return f"{hour}{'' if t.minute == 0 else f':{t.minute:02d}'} {'a.m.' if t.hour < 12 else 'p.m.'}"


def follows(entry: dict) -> list[str]:
    """What a subscriber may have ticked that this item matches."""
    return [f"board:{entry['source']}"] + [f"issue:{k}" for k in entry.get("issues") or []]


def due(feed: dict, since: str, today: date) -> list[dict]:
    """What a send covers: entries new since the last send, without agendas of
    meetings already held. Agendas first, soonest meeting first; then what
    happened, newest meeting first."""
    fresh = [e for e in alerts.new_since(feed, since)
             if e["kind"] == "result" or e["date"] >= today.isoformat()]
    agendas = sorted((e for e in fresh if e["kind"] == "agenda"),
                     key=lambda e: (e["date"], datetime.strptime(e["time"], "%I:%M %p") if e["time"]
                                    else datetime.min, e["board"], e["meeting"]))
    results = sorted((e for e in fresh if e["kind"] == "result"),
                     key=lambda e: (e["date"], e["board"], e["meeting"]))
    return agendas + results[::-1]


def matching(entries: list[dict], chosen: set[str]) -> list[dict]:
    """The items a subscriber who ticked `chosen` is shown; each at most once."""
    return [e for e in entries if chosen & set(follows(e))]


def _issue_labels(cfg: InstanceConfig, entry: dict) -> list[str]:
    labels = {i["key"]: i["label"] for i in cfg.issues}
    return [labels[k] for k in entry.get("issues") or [] if k in labels]


def _tracker(cfg: InstanceConfig) -> str:
    return cfg.tracker_page_url or cfg.newsroom_url


def _when(entry: dict, today: date) -> str:
    day = ap_day(date.fromisoformat(entry["date"]), today)
    if entry["kind"] == "result":
        return f"Held {day[0].lower() + day[1:] if day.startswith(('Today', 'Tomorrow')) else day}"
    clock = ap_time(entry.get("time", ""))
    return f"{day}, {clock}" if clock else day


def _votes(entry: dict) -> list[str]:
    return [i["item"] for i in entry.get("items") or [] if i.get("action") == "vote"][:MAX_ITEMS]


def item_text(cfg: InstanceConfig, e: dict, today: date) -> str:
    kind = "ON THE AGENDA" if e["kind"] == "agenda" else "WHAT HAPPENED"
    lines = [f"{kind}: {e['board']}", e["meeting"], _when(e, today), "", e["text"]]
    if e["kind"] == "agenda":
        if _votes(e):
            lines += ["", "Up for a vote:"] + [f"- {v}" for v in _votes(e)]
        if e.get("hearings"):
            lines += ["", "Public hearing:"] + [f"- {h}" for h in e["hearings"]]
        if e.get("publicComment"):
            lines += ["", "Residents can speak: the agenda has a public comment period."]
        lines += ["", f"Agenda: {e['url']}", f"Tracker: {_tracker(cfg)}"]
    else:
        if e.get("contested"):
            lines += ["", "Split or failed votes:"] + [f"- {c['item']}: {c['why']}" for c in e["contested"]]
        lines += ["", f"Full summary: {e['url']}"]
    if _issue_labels(cfg, e):
        lines += [f"Filed under: {', '.join(_issue_labels(cfg, e))}"]
    return "\n".join(lines)


def item_html(cfg: InstanceConfig, e: dict, today: date) -> str:
    background = cfg.theme.get("background", WHITE)
    jur = cfg.by_key.get(e["source"])
    accent = readable_both_ways(jur.accent if jur else cfg.theme.get("primary_dark", "#3e847a"), background)
    sans = "font-family:Arial,Helvetica,sans-serif;"
    label = "On the agenda" if e["kind"] == "agenda" else "What happened"

    def listing(title: str, rows: list[str]) -> str:
        if not rows:
            return ""
        items = "".join(f'<li style="margin:0 0 4px;">{E(r)}</li>' for r in rows)
        return (f'<p style="margin:12px 0 4px;{sans}font-size:13px;font-weight:bold;">{title}</p>'
                f'<ul style="margin:0;padding-left:20px;">{items}</ul>')

    def button(text: str, url: str, filled: bool) -> str:
        style = (f"background:{accent};color:#ffffff;" if filled
                 else f"background:#ffffff;color:{accent};")
        return (f'<a href="{E(url, quote=True)}" style="display:inline-block;{style}border:1px solid {accent};'
                f'text-decoration:none;padding:8px 14px;margin:12px 10px 0 0;{sans}font-size:13px;'
                f'font-weight:bold;">{text}</a>')

    parts = [
        f'<div style="border-top:3px solid {accent};padding:16px 0 22px;">',
        f'<p style="margin:0 0 4px;{sans}font-size:12px;font-weight:bold;letter-spacing:0.1em;'
        f'text-transform:uppercase;color:{accent};">{label} &middot; {E(e["board"])}</p>',
        f'<h2 style="margin:0 0 2px;font-size:20px;line-height:1.25;">{E(e["meeting"])}</h2>',
        f'<p style="margin:0 0 10px;font-size:14px;color:#5a5a5a;">{E(_when(e, today))}</p>',
        f'<p style="margin:0;">{E(e["text"])}</p>',
    ]
    if e["kind"] == "agenda":
        parts += [listing("Up for a vote", _votes(e)), listing("Public hearing", e.get("hearings") or [])]
        if e.get("publicComment"):
            parts.append('<p style="margin:12px 0 0;"><strong>Residents can speak:</strong> '
                         'the agenda has a public comment period.</p>')
        parts += [button("Read the agenda", e["url"], True), button("Open the tracker", _tracker(cfg), False)]
    else:
        parts.append(listing("Split or failed votes",
                             [f"{c['item']}: {c['why']}" for c in e.get("contested") or []]))
        parts.append(button("Read the full summary", e["url"], True))
    if _issue_labels(cfg, e):
        parts.append(f'<p style="margin:12px 0 0;font-size:13px;color:#5a5a5a;">Filed under: '
                     f'{E(", ".join(_issue_labels(cfg, e)))}</p>')
    parts.append("</div>")
    return "".join(p for p in parts if p)


def _notices(cfg: InstanceConfig) -> tuple[str, str]:
    """The tracker's standing notices, as (html, text)."""
    line = ("These summaries are written by software from each board's agenda, recording or minutes. "
            "The official record is the board's own.")
    base = (cfg.seo.get("pages_base_url") or "").rstrip("/")
    links_html, links_text = [], []
    if base:
        links_html.append(f'<a href="{E(base, quote=True)}/about/" style="color:#5a5a5a;">How this works</a>')
        links_text.append(f"How this works: {base}/about/")
    if cfg.corrections_email:
        subject = quote(f"Correction request: {cfg.name} alert")
        links_html.append(f'<a href="mailto:{E(cfg.corrections_email, quote=True)}?subject={subject}" '
                          f'style="color:#5a5a5a;">Request a correction</a>')
        links_text.append(f"Request a correction: {cfg.corrections_email}")
    return (f"<p style=\"margin:0 0 8px;\">{E(line)}</p>"
            + (f"<p style=\"margin:0 0 8px;\">{' &middot; '.join(links_html)}</p>" if links_html else ""),
            "\n".join([line] + links_text))


def compose(cfg: InstanceConfig, entries: list[dict], *, today: date, wrap: Wrap | None = None,
            footer_html: str = "", footer_text: str = "") -> dict:
    """The message for one send: {subject, html, text, audience, ids}.

    `wrap` puts a service's show/hide marks around each item (default: none,
    so every item shows). `footer_html` / `footer_text` are the service's own
    lines: the unsubscribe and change-my-choices links and the mailing
    address the law requires. `audience` is every name an item matches:
    the send goes to subscribers who ticked any of them."""
    wrap = wrap or (lambda entry, markup, fmt: markup)
    background = cfg.theme.get("background", WHITE)
    ink = cfg.theme.get("ink", "#1a1a1a")
    masthead = readable(cfg.theme.get("primary_dark", "#3e847a"), WHITE)
    notice_html, notice_text = _notices(cfg)
    day = ap_day(today, today).removeprefix("Today, ")
    subject = f"Meeting alerts for {day}"
    intro = "New on the boards and issues you follow."

    items_html = "".join(wrap(e, item_html(cfg, e, today), "html") for e in entries)
    page = (
        f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width, initial-scale=1"><title>{E(subject)}</title></head>'
        f'<body style="margin:0;background:{background};color:{ink};font-family:Georgia,\'Times New Roman\',serif;'
        f'font-size:16px;line-height:1.55;">'
        f'<div style="background:{masthead};padding:14px 18px;"><a href="{E(_tracker(cfg), quote=True)}" '
        f'style="color:#ffffff;text-decoration:none;font-family:Arial,Helvetica,sans-serif;font-weight:bold;'
        f'letter-spacing:0.08em;font-size:14px;">{E(cfg.newsroom.upper())} &mdash; {E(cfg.name.upper())}</a></div>'
        f'<div style="max-width:600px;margin:0 auto;padding:18px 18px 32px;">'
        f'<p style="margin:0 0 18px;">{E(intro)}</p>'
        f'{items_html}'
        f'<div style="border-top:1px solid {cfg.theme.get("divider", "#dddddd")};padding-top:12px;'
        f'font-size:13px;color:#5a5a5a;">{notice_html}{footer_html}</div>'
        f'</div></body></html>')

    rule = "\n\n" + "-" * 40 + "\n\n"
    text = (f"{cfg.newsroom} - {cfg.name}\n{intro}" + rule
            + "".join(wrap(e, item_text(cfg, e, today) + rule, "text") for e in entries)
            + notice_text + (f"\n\n{footer_text}" if footer_text else "") + "\n")
    audience = sorted({name for e in entries for name in follows(e)})
    return {"subject": subject, "html": page, "text": text, "audience": audience,
            "ids": [e["id"] for e in entries]}


def main() -> int:
    utf8_console()
    ap = argparse.ArgumentParser(description="Write the alert email for what is new since a time, to look at.")
    ap.add_argument("--since", required=True, help="ISO time of the last send")
    ap.add_argument("--out-dir", required=True, help="where alert.html and alert.txt go (not the published site)")
    ap.add_argument("--follow", action="append", default=[], metavar="board:KEY|issue:KEY",
                    help="write the copy of a subscriber who ticked these (repeatable); default: every item")
    ap.add_argument("--feed", default=str(alerts.ALERTS_JSON))
    ap.add_argument("--today", help="YYYY-MM-DD the email goes out (default: today in the instance's timezone)")
    args = ap.parse_args()

    cfg = load_instance()
    today = date.fromisoformat(args.today) if args.today else datetime.now(ZoneInfo(cfg.timezone)).date()
    known = {f"board:{j.key}" for j in cfg.jurisdictions if j.key not in cfg.hidden_keys} \
        | {f"issue:{i['key']}" for i in cfg.issues}
    unknown = sorted(set(args.follow) - known)
    if unknown:
        sys.exit(f"--follow: not a published board or an issue on the list: {', '.join(unknown)}")
    try:
        feed = json.loads(Path(args.feed).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        sys.exit(f"cannot read the alert feed at {args.feed}: {exc}")

    entries = due(feed, args.since, today)
    shown = matching(entries, set(args.follow)) if args.follow else entries
    if not shown:
        print(f"[alert_mail]  nothing to send: {len(entries)} new item(s), none for these choices"
              if entries else "[alert_mail]  nothing new since then; no email")
        return 0
    message = compose(cfg, shown, today=today,
                      footer_text="[The email service adds: change my choices, unsubscribe, mailing address]",
                      footer_html="<p style=\"margin:0;\">[The email service adds: change my choices, "
                                  "unsubscribe, mailing address]</p>")
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "alert.html").write_text(message["html"], encoding="utf-8")
    (out / "alert.txt").write_text(message["text"], encoding="utf-8")
    print(f"[alert_mail]  \"{message['subject']}\": {len(shown)} of {len(entries)} new item(s) -> {out}")
    print(f"[alert_mail]  the send would go to subscribers who follow any of: {', '.join(message['audience'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
