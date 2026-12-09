"""boardbook adapter — BoardBook Premier org pages (multi-org).

Config block: {"adapter": "boardbook", "base": ..., "org_id": N,
               "label": "...", "days_ahead": N, "fallback_rules": [...]}

Meetings are created agenda-only with synthetic bb_<meeting_id> IDs
(BoardBook meeting IDs are globally unique across orgs; the stored `source`
disambiguates districts). The video-upgrade pass in the pipeline later
matches recordings from the district's YouTube channel.
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta

import requests

from .. import net
from ..errors import AdapterStructureError
from .rule_schedule import covered_by_posted
from .youtube import parse_date_from_title

logger = logging.getLogger(__name__)

_HEADERS = {"User-Agent": "Mozilla/5.0"}


def list_meetings(agendas_cfg: dict) -> list[dict]:
    """Scrape the organization page for all meetings (newest first).
    Returns [{meeting_id, date (ISO), time, name, url, packet_url}].
    Raises AdapterStructureError if the page parses to zero agenda rows —
    that's HTML drift, not an empty schedule — and UpstreamUnavailableError
    if BoardBook doesn't answer."""
    base = agendas_cfg["base"]
    org = agendas_cfg["org_id"]
    r = net.get(f"{base}/Public/Organization/{org}", headers=_HEADERS)
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", r.text, re.DOTALL)
    agenda_rows = [row for row in rows
                   if re.search(r"/Public/Agenda/\d+\?meeting=(\d+)", row)]
    if not agenda_rows:
        raise AdapterStructureError(
            f"BoardBook org {org}: page fetched but no agenda rows matched — "
            f"upstream HTML structure changed")

    meetings = []
    for row in agenda_rows:
        id_m = re.search(r"/Public/Agenda/\d+\?meeting=(\d+)", row)
        text = re.sub(r"&nbsp;", " ", row)
        text = re.sub(r"&[a-z]+;", " ", text)
        text = re.sub(r"<[^>]+>", " ", text)
        text = re.sub(r"\s+", " ", text).strip()
        dm = re.search(
            r"(\w+ \d+, \d{4}) at (\d+:\d+ [AP]M) - (.+?)(?:Meeting Type|$)", text)
        if not dm:
            continue
        date_str, time_str, name = dm.groups()
        name = re.sub(r"\s+Meeting Type.*$", "", name).strip().rstrip(" -")
        try:
            dt = datetime.strptime(date_str, "%B %d, %Y").date()
        except ValueError:
            continue
        mid = id_m.group(1)
        meetings.append({
            "meeting_id": mid,
            "date": dt.isoformat(),
            "time": time_str,
            "name": name.strip(),
            "url": f"{base}/Public/Agenda/{org}?meeting={mid}",
            "packet_url": f"{base}/Public/DownloadAgenda/{org}?meeting={mid}",
        })
    return sorted(meetings, key=lambda x: x["date"], reverse=True)


def fetch_agenda(agendas_cfg: dict, meeting_id: str) -> dict:
    """Scrape agenda items, descriptions, presenter info, and attachment
    names from a meeting page for richer agenda-only summaries.
    Returns {page_title, items, meeting_id, packet_url, agenda_url}."""
    base = agendas_cfg["base"]
    org = agendas_cfg["org_id"]
    r = requests.get(f"{base}/Public/Agenda/{org}?meeting={meeting_id}",
                     headers=_HEADERS, timeout=15)

    title_m = re.search(r"<title>([^<]+)</title>", r.text)
    page_title = (title_m.group(1) if title_m else "").replace(
        " - BoardBook Premier", "").strip()

    html = r.text
    html = html.replace("&nbsp;", " ").replace("&amp;", "&").replace("&eacute;", "e")
    html = re.sub(r"&[a-z]+;", " ", html)

    items = []
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.DOTALL)
    for row in rows:
        cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.DOTALL)
        row_text_parts = []
        for cell in cells:
            attachments = re.findall(r'title="([^"]+)"', cell)
            clean = re.sub(r"<[^>]+>", " ", cell)
            clean = re.sub(r"\s+", " ", clean).strip()
            if clean and len(clean) > 3:
                row_text_parts.append(clean)
            for att in attachments:
                if len(att) > 5 and att not in row_text_parts:
                    row_text_parts.append(f"[Attachment: {att}]")
        row_text = " | ".join(row_text_parts)
        if len(row_text) > 5 and row_text.lower() != "agenda":
            items.append(row_text)

    desc_blocks = re.findall(
        r'class="[^"]*(?:description|detail|presenter|estimate)[^"]*"[^>]*>(.*?)</(?:div|span|p)>',
        r.text, re.DOTALL | re.IGNORECASE,
    )
    for desc in desc_blocks:
        clean = re.sub(r"<[^>]+>", " ", desc)
        clean = re.sub(r"\s+", " ", clean).strip()
        if len(clean) > 10:
            items.append(f"[Detail: {clean}]")

    return {
        "page_title": page_title,
        "items": items,
        "meeting_id": meeting_id,
        "packet_url": f"{base}/Public/DownloadAgenda/{org}?meeting={meeting_id}",
        "agenda_url": f"{base}/Public/Agenda/{org}?meeting={meeting_id}",
    }


def _mtype(t: str) -> str:
    t = t.lower()
    if "special" in t:
        return "special"
    if "workshop" in t:
        return "workshop"
    if "annual" in t or "budget hearing" in t:
        return "annual"
    # BoardBook says "Committee of the Whole"; the channel titles it
    # "Ed/Op Committee Meeting" — both are the committee meeting.
    if "committee" in t or "ed/op" in t:
        return "committee"
    # "Public Meeting" entries are hearings/quorum notices — without this
    # they'd classify as "regular" and steal the Regular Meeting's
    # recording on shared dates.
    if "public meeting" in t:
        return "public"
    return "regular"


# Meetings a district names specially on its agenda and often uploads under
# its everyday title ("D C Everest School Board Meeting October 28, 2026" was
# the Annual Meeting/Budget Hearing).
_OFTEN_UPLOADED_PLAIN = {"annual", "special", "workshop"}


def others_that_day(processed: dict, meeting_id: str, info: dict) -> list[str]:
    """Titles of the same board's other BoardBook meetings on this meeting's
    date, from the state file's `processed` map. For match_recording."""
    mdate = info.get("meeting_date") or parse_date_from_title(info.get("title", ""))
    out = []
    for mid, other in (processed or {}).items():
        if mid == meeting_id or not str(mid).startswith("bb_") or not isinstance(other, dict) \
                or other.get("source") != info.get("source"):
            continue
        if (other.get("meeting_date") or parse_date_from_title(other.get("title", ""))) == mdate:
            out.append(other.get("title", ""))
    return out


def _open(title: str) -> bool:
    """A meeting that could be in a recording: not closed, not a quorum notice."""
    return "closed" not in title.lower() and _mtype(title) != "public"


def _that_day(info: dict, videos: list[dict]) -> list[dict]:
    """The recordings of this meeting's date. Where a channel posts a live
    version and then an edited upload (`live` on the listing's records, see
    youtube.list_videos), the edited uploads alone once the day has any: a
    live version counts only while no edited upload of that day exists."""
    mdate = info.get("meeting_date") or parse_date_from_title(info.get("title", ""))
    if not mdate:
        return []
    same_day = [v for v in videos
                if (v.get("meeting_date") or parse_date_from_title(v.get("title", ""))) == mdate]
    return [v for v in same_day if not v.get("live")] or same_day


def _plain_recording(same_day: list[dict], others: list[str] | None) -> tuple[dict | None, list[str]]:
    """The day's one plainly titled recording, and the board's other meetings
    that day it could equally be: the regular meeting, or an open meeting of a
    kind no recording that day is titled for."""
    plain = [v for v in same_day if _mtype(v.get("title", "")) == "regular"]
    kinds = {_mtype(v.get("title", "")) for v in same_day}
    rivals = [t for t in others or [] if _open(t) and (_mtype(t) == "regular" or _mtype(t) not in kinds)]
    return (plain[0] if len(plain) == 1 else None), rivals


def match_recording(info: dict, videos: list[dict], others: list[str] | None = None) -> dict | None:
    """Match a BoardBook meeting record to a district YouTube video by
    meeting date + meeting type. Returns None unless exactly one video
    matches — better to stay agenda-only than attach the wrong recording.

    A specially named meeting (annual, special, workshop) with no recording
    under that name takes the day's one plainly titled recording, unless one
    of `others`, the board's other meetings that day, could equally be what
    that recording holds: the regular meeting, or another open meeting with no
    recording titled for it (see sitting_recording). A closed meeting is never
    recorded and claims nothing."""
    same_day = _that_day(info, videos)
    if not same_day:
        return None

    want = _mtype(info.get("title", ""))
    matches = [v for v in same_day if _mtype(v.get("title", "")) == want]
    if matches:
        return matches[0] if len(matches) == 1 else None
    if want in _OFTEN_UPLOADED_PLAIN:
        plain, rivals = _plain_recording(same_day, others)
        if plain and not rivals:
            return plain
    return None


def sitting_recording(info: dict, videos: list[dict], others: list[str] | None) -> dict | None:
    """The recording of a sitting this meeting was one part of, or None.

    A board that holds a committee of the whole and then a special meeting may
    post the evening as one recording titled for neither ("School Board
    Meeting - 11/23/26"). match_recording gives it to no one. It is the day's
    one plainly titled recording, the board held no regular meeting that day,
    and this meeting and at least one other open meeting have no recording
    titled for them. The whole transcript is no single meeting's: each gets
    only its own part of it (part_held_in)."""
    title = info.get("title", "")
    same_day = _that_day(info, videos)
    kinds = {_mtype(v.get("title", "")) for v in same_day}
    if not _open(title) or _mtype(title) in kinds:
        return None
    plain, rivals = _plain_recording(same_day, others)
    if plain and rivals and not any(_mtype(t) == "regular" for t in rivals):
        return plain
    return None


_DATE_SUFFIX = re.compile(r"\s*-\s*\d{4}-\d{2}-\d{2}$")
_TO_ORDER = re.compile(r"\bto order\b", re.I)
MIN_PART_CHARS = 300


def part_held_in(title: str, transcript: str) -> str | None:
    """The part of another meeting's transcript that is this meeting, or None.

    A board that holds two meetings in one sitting (a committee of the whole,
    then a special meeting to adopt the budget) posts one recording, which
    match_recording gives to one of them. The other is in it too when the
    chair calls it to order by name ("It is 6:05 ... and I'm calling the
    special meeting to order"): its part runs from that sentence to the next
    call to order, or to the end.

    None unless the transcript has exactly one such call for this kind of
    meeting, and never for a closed meeting: better to stay agenda-only than
    to file one meeting's business under another."""
    kind = re.sub(r"\s+meeting$", "", _DATE_SUFFIX.sub("", title).strip(), flags=re.I).strip()
    if not kind or "closed" in kind.lower():
        return None
    calls = list(re.finditer(
        rf"\b{re.escape(kind)}\b(?:\s+meeting)?[^.?!]{{0,60}}?\bto order\b", transcript, re.I))
    if len(calls) != 1:
        return None
    call = calls[0]

    def sentence_start(pos: int) -> int:
        ends = [m.end() for m in re.finditer(r"[.?!]\s", transcript[max(0, pos - 300):pos])]
        return max(0, pos - 300) + ends[-1] if ends else pos

    later = _TO_ORDER.search(transcript, call.end())
    part = transcript[sentence_start(call.start()):sentence_start(later.start()) if later else len(transcript)]
    return part.strip() if len(part.strip()) >= MIN_PART_CHARS else None


def fetch_upcoming(agendas_cfg: dict, jurisdiction_key: str,
                   days_ahead: int) -> list[dict]:
    """Posted future meetings, plus the fallback_rules projection for months
    the org hasn't posted yet. A BoardBook outage propagates as
    UpstreamUnavailableError rather than falling back to rules alone: the
    last published list (posted meetings with their real times) beats a
    rules-only projection."""
    from .rule_schedule import project

    base = agendas_cfg["base"]
    org = agendas_cfg["org_id"]
    today = date.today()
    end_date = today + timedelta(days=days_ahead)
    results = {}

    for m in list_meetings(agendas_cfg):
        dt = date.fromisoformat(m["date"])
        if today <= dt <= end_date:
            key = (m["date"], m["name"][:30])
            results[key] = {
                "date": m["date"],
                "time": m["time"],
                "name": m["name"],
                "url": m["url"],
                "source": jurisdiction_key,
            }
    print(f"  [ok]  {jurisdiction_key} BoardBook: {len(results)} posted future meetings")

    posted = list(results.values())
    rules = agendas_cfg.get("fallback_rules") or []
    rule_added = 0
    for entry in project(rules, jurisdiction_key, days_ahead,
                         default_url=f"{base}/Public/Organization/{org}"):
        key = (entry["date"], entry["name"][:30])
        if key not in results and not covered_by_posted(entry, posted):
            results[key] = entry
            rule_added += 1
    if rules:
        print(f"  [ok]  {jurisdiction_key} rule-based: {rule_added} additional meetings projected")
    return sorted(results.values(), key=lambda x: (x["date"], x["time"]))
