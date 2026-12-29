"""Static, indexable HTML pages for every meeting summary + sitemap/robots.

    python -m engine.pages [--out-dir frontend/public]

Port of marathon-meetings generate_pages.py, instance-driven: colors from
theme tokens, newsroom/tracker links from instance.json, jurisdiction
labels/accents from the jurisdictions list.

Feature-gated by seo.pages_base_url — absent means the instance doesn't
want static pages and the module exits cleanly. seo.noindex=true emits
robots.txt Disallow + per-page noindex meta (REQUIRED for parity-soak
deployments so they never compete with the production site for ranking).

Pages are written for currently-displayed meetings and never deleted —
the pages directory becomes the instance's permanent archive; the sitemap
covers everything on disk. Archive pages are never re-rendered, so their
footers and colours are brought up to date in place (refresh_archive_footers,
refresh_archive_colours).

Each footer links back to the meeting in the tracker (#m/<id>, the hash the
frontend reads) and, when instance.corrections_email is set, carries a
"Request a correction" mailto.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import shutil
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from .config import (ARCHIVE_UPDATES_JSON, MEETINGS_JSON, InstanceConfig, load_instance,
                     setup_logging)
from . import about, archive
from .contrast import WHITE, readable, readable_both_ways
from .state import load_state

E = html.escape


def _iso(date_str):
    try:
        return datetime.strptime(date_str, "%B %d, %Y").date().isoformat()
    except (ValueError, TypeError):
        return None


def _footer_links(cfg: InstanceConfig, base_url: str, meeting_id: str, what: str) -> str:
    """The footer's tracker permalink, plus the correction link when the
    instance has a corrections address."""
    links = f'<a href="{base_url}/#m/{meeting_id}">Permalink in the tracker</a>'
    if cfg.corrections_email:
        subject = f"Correction request: {what}"
        body = (f"Page: {base_url}/meetings/{meeting_id}/\n\n"
                "What's wrong, and what the record shows instead:\n\n")
        mailto = f"mailto:{cfg.corrections_email}?subject={quote(subject)}&body={quote(body)}"
        links += f' · <a href="{E(mailto)}">Request a correction</a>'
    return links


# The line under a page's overview. It said "These AI-assisted summaries" until
# Dec. 2026; the "How this works" page is where that is said now.
_NOT_OFFICIAL = "These summaries review the public record"
_NOT_OFFICIAL_WAS = "These AI-assisted summaries review the public record"

_FOOTER_LINKS = re.compile(
    r'<a href="[^"]*/#(?:m/)?[\w-]+">Permalink in the tracker</a></footer>')


def refresh_archive_footers(cfg: InstanceConfig, pages_dir: Path, base_url: str) -> int:
    """Rewrite the footer links of pages already on disk to the current form,
    and the line under the overview to its current wording. Returns the number
    of pages changed. A page already in the current form is left alone."""
    n = 0
    for page in pages_dir.glob("*/index.html"):
        text = page.read_text(encoding="utf-8")
        mid = page.parent.name
        links = _footer_links(cfg, base_url, mid, f"meeting {mid}")
        new = _FOOTER_LINKS.sub(lambda _m: links + "</footer>", text).replace(_NOT_OFFICIAL_WAS, _NOT_OFFICIAL)
        if new != text:
            page.write_text(new, encoding="utf-8")
            n += 1
    return n


# In a page's stylesheet the board's accent is the only six-digit colour on
# these rules (text, borders, the button under a white label), and the
# masthead colour the only one on the header rule.
_STYLE = re.compile(r"<style>.*?</style>", re.S)
_ACCENT_RULE = re.compile(r"\.(?:kicker|tag|cta|cta\.alt) \{[^}]*\}")
_MASTHEAD_RULE = re.compile(r"header\.site \{[^}]*\}")
_HEX6 = re.compile(r"#[0-9a-fA-F]{6}")


def refresh_archive_colours(cfg: InstanceConfig, pages_dir: Path) -> int:
    """Deepen the accent and masthead colours of pages already on disk to the
    contrast render_page now gives them (engine.contrast). Returns the number
    of pages changed; a page whose colours already pass is left alone."""
    background = cfg.theme.get("background", "#ffffff")

    def restyle(style: re.Match) -> str:
        css = _ACCENT_RULE.sub(lambda rule: _HEX6.sub(
            lambda c: readable_both_ways(c.group(0), background), rule.group(0)), style.group(0))
        return _MASTHEAD_RULE.sub(lambda rule: _HEX6.sub(
            lambda c: readable(c.group(0), WHITE), rule.group(0)), css)

    n = 0
    for page in pages_dir.glob("*/index.html"):
        text = page.read_text(encoding="utf-8")
        new = _STYLE.sub(restyle, text, count=1)
        if new != text:
            page.write_text(new, encoding="utf-8")
            n += 1
    return n


def render_page(cfg: InstanceConfig, m: dict, base_url: str, noindex: bool) -> str:
    jur = cfg.by_key.get(m["source"])
    label = jur.name if jur else m["source"]
    background = cfg.theme.get("background", "#ffffff")
    # Brand colours, deepened where needed to 4.5:1: the accent is 11px text
    # on the page and sits under a white button label; the masthead carries
    # white text.
    accent = readable_both_ways(
        jur.accent if jur else cfg.theme.get("primary_dark", "#3e847a"), background)
    primary_dark = readable(cfg.theme.get("primary_dark", "#3e847a"), WHITE)
    ink = cfg.theme.get("ink", "#1a1a1a")
    divider = cfg.theme.get("divider", "#dddddd")
    tracker = cfg.tracker_page_url or cfg.newsroom_url

    title = f"{m['title']} — {label} — {m['date']}"
    desc = (m.get("overview") or "")[:300]
    page_url = f"{base_url}/meetings/{m['id']}/"
    footer_links = _footer_links(cfg, base_url, m["id"], f"{m['title']} ({m['date']})")

    topics = "".join(f'<span class="tag">{E(t)}</span>' for t in (m.get("topics") or []))
    disc = "".join(
        f"<h3>{E(d.get('item', ''))}</h3><p>{E(d.get('body', ''))}</p>"
        for d in (m.get("discussions") or []))

    votes_rows = ""
    for v in (m.get("votes") or []):
        who = " · ".join(x for x in [
            f"Moved by {v['mover']}" if v.get("mover") else "",
            f"Seconded by {v['second']}" if v.get("second") else "",
            # Named only where the record says who (summarize.member_vote_rules).
            f"Voted no: {', '.join(v['no'])}" if isinstance(v.get("no"), list) and v["no"] else "",
            f"Abstained: {', '.join(v['abstain'])}"
            if isinstance(v.get("abstain"), list) and v["abstain"] else ""] if x)
        votes_rows += (
            f"<li><strong>{E(v.get('item', ''))}</strong> — "
            f"{E(v.get('outcome', ''))}{(' ' + E(v['tally'])) if v.get('tally') else ''}"
            f"{('<br><em>' + E(who) + '</em>') if who else ''}</li>")
    votes_html = f"<h2>Votes</h2><ul>{votes_rows}</ul>" if votes_rows else ""

    # The portal's own record of each member's vote, where it has one
    # (engine.portal_votes). It names everyone; the list above may not.
    def portal_rows(items) -> str:
        rows = ""
        for it in items or []:
            for v in it.get("votes") or []:
                yes, no, abstain = (v.get(k) or [] for k in ("yes", "no", "abstain"))
                names = " · ".join(x for x in [
                    f"Yes: {', '.join(yes)}" if yes else "",
                    f"No: {', '.join(no)}" if no else "",
                    f"Abstained: {', '.join(abstain)}" if abstain else ""] if x)
                rows += (
                    f"<li><strong>{E(it.get('name', ''))}</strong> — {E(v.get('motion', ''))}: "
                    f"{'Passed' if v.get('passed') else 'Failed'}"
                    f"{f' {len(yes)}-{len(no)}' if yes or no else ''}"
                    f"{('<br><em>' + E(names) + '</em>') if names else ''}</li>")
            rows += portal_rows(it.get("children"))
        return rows

    member_rows = portal_rows(m.get("civicItems"))
    if member_rows:
        votes_html += f"<h2>Votes by member, from the official record</h2><ul>{member_rows}</ul>"

    actions = "".join(f"<li>{E(a)}</li>" for a in (m.get("actionItems") or []))
    actions_html = f"<h2>Action items</h2><ul>{actions}</ul>" if actions else ""

    provenance = ("Summary based on the published agenda — outcomes were not yet "
                  "available when this was written." if m.get("isAgendaOnly") else
                  "Summary generated from the published agenda and the official vote records."
                  if m.get("civicItems") and not m.get("duration") else
                  "Summary generated from the meeting recording or official minutes.")
    if m.get("draftMinutes"):
        provenance += " The minutes were a draft the board had not yet accepted."
    if m.get("scanned"):
        provenance += (" The document was posted as a scanned image and read by software, so check "
                       "figures and names against the original.")

    ld = json.dumps({
        "@context": "https://schema.org",
        "@type": "Article",
        "headline": title,
        "description": desc,
        "datePublished": _iso(m.get("date")),
        "publisher": {"@type": "Organization", "name": cfg.newsroom,
                      "url": cfg.newsroom_url},
        "mainEntityOfPage": page_url,
    }, ensure_ascii=False)

    robots_meta = '<meta name="robots" content="noindex, nofollow">\n' if noindex else ""

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
{robots_meta}<title>{E(title)}</title>
<meta name="description" content="{E(desc)}">
<link rel="canonical" href="{page_url}">
<meta property="og:type" content="article">
<meta property="og:site_name" content="{E(cfg.newsroom)}">
<meta property="og:title" content="{E(title)}">
<meta property="og:description" content="{E(desc)}">
<meta property="og:url" content="{page_url}">
<script type="application/ld+json">{ld}</script>
<style>
  body {{ margin:0; font-family: Georgia, 'Times New Roman', serif; background:{background}; color:{ink}; line-height:1.6; }}
  .wrap {{ max-width: 720px; margin: 0 auto; padding: 0 18px 48px; }}
  header.site {{ background:{primary_dark}; padding:14px 18px; }}
  header.site a {{ color:#fff; text-decoration:none; font-family: Arial, Helvetica, sans-serif; font-weight:bold; letter-spacing:0.08em; font-size:14px; }}
  .kicker {{ font-family: Arial, Helvetica, sans-serif; font-size:12px; letter-spacing:0.14em; color:{accent}; text-transform:uppercase; margin:26px 0 6px; font-weight:bold; }}
  h1 {{ font-size:28px; line-height:1.2; margin:0 0 4px; }}
  .date {{ color:#6b6156; font-size:14px; margin-bottom:14px; }}
  .tag {{ display:inline-block; border:1px solid {accent}; color:{accent}; border-radius:999px; padding:2px 10px; font-size:11px; font-family: Arial, Helvetica, sans-serif; letter-spacing:0.08em; margin:0 6px 6px 0; text-transform:uppercase; }}
  h2 {{ font-size:18px; border-bottom:1px solid {divider}; padding-bottom:4px; margin-top:28px; }}
  h3 {{ font-size:15px; margin:18px 0 4px; }}
  .prov {{ font-size:12.5px; color:#6b6156; border-left:3px solid {divider}; padding-left:10px; margin:18px 0; }}
  .cta {{ display:inline-block; background:{accent}; color:#fff; text-decoration:none; padding:9px 16px; font-family: Arial, Helvetica, sans-serif; font-size:13px; font-weight:bold; letter-spacing:0.06em; margin:8px 12px 0 0; }}
  .cta.alt {{ background:#fff; color:{accent}; border:1px solid {accent}; }}
  footer {{ margin-top:40px; font-size:12px; color:#6b6156; border-top:1px solid {divider}; padding-top:12px; }}
</style>
</head>
<body>
<header class="site"><a href="{E(tracker)}">{E(cfg.newsroom.upper())} — {E(cfg.name.upper())}</a></header>
<div class="wrap">
  <div class="kicker">{E(label)} · {E(m.get('committee', ''))}</div>
  <h1>{E(m['title'])}</h1>
  <div class="date">{E(m['date'])}{(' · ' + E(m['duration'])) if m.get('duration') else ''}</div>
  <div>{topics}</div>
  <p>{E(m.get('overview', ''))}</p>
  <p>
    <a class="cta" href="{E(tracker)}">Open the interactive tracker</a>
    {f'<a class="cta alt" href="{E(m.get("url", ""))}">{"Watch / source" if m.get("duration") else "Meeting page"}</a>' if m.get('url') else ''}
    {f'<a class="cta alt" href="{E(m.get("docUrl", ""))}">Agenda &amp; documents</a>' if m.get('docUrl') else ''}
  </p>
  <div class="prov">{provenance} {_NOT_OFFICIAL} and are not a substitute for official minutes. <a href="{base_url}/about/">How this works</a>.</div>
  {votes_html}
  <h2>Discussion</h2>
  {disc or '<p><em>No detailed discussion summary available.</em></p>'}
  {actions_html}
  <footer>Published by <a href="{E(cfg.newsroom_url)}">{E(cfg.newsroom)}</a> · {footer_links}</footer>
</div>
</body>
</html>
"""


def render_archive_updates(cfg: InstanceConfig, pages_dir: Path, base_url: str, noindex: bool,
                           queue: Path, displayed_ids: set) -> int:
    """Rewrite the archive pages of meetings publish rebuilt but could not
    display (re-summarized or backfilled meetings older than the displayed
    list), then clear the queue. Returns the number of pages written."""
    if not queue.exists():
        return 0
    try:
        records = json.loads(queue.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        records = []
    written = 0
    for m in records if isinstance(records, list) else []:
        mid = m.get("id", "") if isinstance(m, dict) else ""
        if not re.fullmatch(r"[A-Za-z0-9_-]+", mid) or mid in displayed_ids \
                or m.get("source") in cfg.hidden_keys:
            continue
        d = pages_dir / mid
        d.mkdir(exist_ok=True)
        (d / "index.html").write_text(render_page(cfg, m, base_url, noindex), encoding="utf-8")
        written += 1
    queue.unlink()
    return written


def main() -> None:
    setup_logging()
    ap = argparse.ArgumentParser(description="Render static meeting pages + sitemap.")
    ap.add_argument("--out-dir", default="frontend/public")
    args = ap.parse_args()

    cfg = load_instance()
    base_url = (cfg.seo or {}).get("pages_base_url", "").rstrip("/")
    if not base_url:
        print("[pages] seo.pages_base_url not configured — static pages disabled.")
        return
    noindex = bool((cfg.seo or {}).get("noindex", False))

    out_root = Path(args.out_dir)
    pages_dir = out_root / "meetings"
    pages_dir.mkdir(parents=True, exist_ok=True)

    # A hidden board has no public pages: none are written, and any written
    # before it was hidden are removed (and so drop out of the sitemap).
    hidden = cfg.hidden_keys
    if hidden:
        for mid, info in load_state().get("processed", {}).items():
            if info.get("source") in hidden and re.fullmatch(r"[A-Za-z0-9_-]+", mid) \
                    and (pages_dir / mid).is_dir():
                shutil.rmtree(pages_dir / mid)

    # A card made for a meeting with no recording is retired when the
    # recording turns up (pipeline.fetch_missed_recordings); so is its page.
    for mid in load_state().get("retired", []):
        if re.fullmatch(r"[A-Za-z0-9_-]+", mid) and (pages_dir / mid).is_dir():
            shutil.rmtree(pages_dir / mid)

    meetings = [m for m in json.loads(Path(MEETINGS_JSON).read_text(encoding="utf-8"))
                if m.get("source") not in hidden]
    written = 0
    for m in meetings:
        mid = m.get("id", "")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", mid):
            continue
        d = pages_dir / mid
        d.mkdir(exist_ok=True)
        (d / "index.html").write_text(render_page(cfg, m, base_url, noindex),
                                      encoding="utf-8")
        written += 1

    rewritten = render_archive_updates(
        cfg, pages_dir, base_url, noindex,
        Path(MEETINGS_JSON).parent / ARCHIVE_UPDATES_JSON.name, {m.get("id") for m in meetings})
    if rewritten:
        print(f"[pages] rewrote {rewritten} archive page(s) for rebuilt meetings")

    # Every summarized meeting has a page, including the ones that left the
    # list before pages were written: the archive search opens them.
    have = {p.parent.name for p in pages_dir.glob("*/index.html")}
    backfilled = 0
    for _, m in archive.records(cfg):
        if m["id"] in have or m.get("source") in hidden:
            continue
        d = pages_dir / m["id"]
        d.mkdir(exist_ok=True)
        (d / "index.html").write_text(render_page(cfg, {**m, "badge": None}, base_url, noindex),
                                      encoding="utf-8")
        backfilled += 1
    if backfilled:
        print(f"[pages] wrote {backfilled} page(s) for older meetings that had none")

    refreshed = refresh_archive_footers(cfg, pages_dir, base_url)
    if refreshed:
        print(f"[pages] updated the footer of {refreshed} archive page(s)")
    recoloured = refresh_archive_colours(cfg, pages_dir)
    if recoloured:
        print(f"[pages] deepened the colours of {recoloured} archive page(s) to readable contrast")

    all_pages = sorted(p.parent.name for p in pages_dir.glob("*/index.html"))
    # How the summaries are made, what is checked and what has been corrected.
    about.write(cfg, out_root, base_url, noindex)
    urls = [f"{base_url}/", f"{base_url}/about/"] + [f"{base_url}/meetings/{pid}/" for pid in all_pages]
    sm = ['<?xml version="1.0" encoding="UTF-8"?>',
          '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for u in urls:
        sm.append(f"  <url><loc>{html.escape(u)}</loc></url>")
    sm.append("</urlset>")
    (out_root / "sitemap.xml").write_text("\n".join(sm) + "\n", encoding="utf-8")

    if noindex:
        robots = "User-agent: *\nDisallow: /\n"
    else:
        robots = f"User-agent: *\nAllow: /\nSitemap: {base_url}/sitemap.xml\n"
    (out_root / "robots.txt").write_text(robots, encoding="utf-8")

    mode = "NOINDEX (parity soak)" if noindex else "indexable"
    print(f"[pages] wrote {written} meeting page(s) ({mode}); sitemap covers "
          f"{len(all_pages)} page(s) total.")


if __name__ == "__main__":
    main()
