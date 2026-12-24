"""agendacenter adapter — CivicPlus AgendaCenter HTML scrape (Weston-style).

Config block: {"adapter": "agendacenter", "base": "https://www.westonwi.gov",
               "days_ahead": N, "fallback_rules": [...], "unrecorded": [...]}

`unrecorded` names the page's bodies that are never on the video channel (a
joint police or fire board the village only posts papers for), by their
heading on the page. Their meetings are made from the posted agenda and
summarized again from the minutes (list_unrecorded, minutes_text), the way a
board with no channel at all is.

HTML-scraped and will drift: fetch_upcoming raises AdapterStructureError if
the page yields zero <h2> committee sections (structure change), while zero
*future* agendas is legitimate (the rules projection fills those months).
"""

from __future__ import annotations

import logging
import re
from datetime import date, timedelta

import requests

from .. import net
from ..errors import AdapterStructureError, UpstreamUnavailableError
from ..pdftext import fetch_pdf_text
from ..textutil import notice_kind

logger = logging.getLogger(__name__)

# Cache the page HTML for multiple lookups in one run, keyed by base URL.
_page_cache: dict[str, str] = {}
_page_errors: dict[str, str] = {}


def _fetch_page(base: str) -> str:
    if base in _page_cache:
        return _page_cache[base]
    try:
        _page_cache[base] = net.get(f"{base}/agendacenter",
                                    headers={"User-Agent": "Mozilla/5.0"}).text
    except UpstreamUnavailableError as e:
        print(f"   [warn]  AgendaCenter fetch failed: {e}")
        _page_cache[base] = ""
        _page_errors[base] = str(e)
    return _page_cache[base]


def page_error(base: str) -> str | None:
    """Why the agenda page gave nothing this run, or None if it answered."""
    return _page_errors.get(base)


def _sections(html: str):
    """Yield (committee_heading, body_html) tuples for each <h2> section."""
    return re.findall(r"<h2[^>]*>([^<]+)</h2>(.*?)(?=<h2|$)", html, re.DOTALL)


def _normalize_committee(s: str) -> str:
    """Lowercased, &↔and unified, type-word stripped — for fuzzy-matching a
    meeting title against the AgendaCenter section headings."""
    s = s.lower()
    s = re.sub(r"\s*-\s*\d.*$", "", s)  # drop date suffix
    s = s.replace(" and ", " & ")
    s = re.sub(r"\b(committee|commission|board)\b", "", s)
    return re.sub(r"\s+", " ", s).strip()


def fetch_doc_url(agendas_cfg: dict, title: str) -> str | None:
    """Given 'Board of Trustees - 3/23/2026', return the agenda PDF URL whose
    section heading matches the committee. No cross-committee fallback —
    multiple meetings can share a date and the wrong PDF would get attached."""
    base = agendas_cfg["base"]
    date_m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", title)
    if not date_m:
        return None
    mo, dy, yr = date_m.group(1).zfill(2), date_m.group(2).zfill(2), date_m.group(3)
    date_token = f"_{mo}{dy}{yr}"

    html = _fetch_page(base)
    if not html:
        return None
    want = _normalize_committee(title)
    if not want:
        return None

    best = None
    for heading, body in _sections(html):
        norm = _normalize_committee(heading)
        if not norm:
            continue
        if want not in norm and norm not in want:
            continue
        ids = re.findall(
            rf"/AgendaCenter/ViewFile/Agenda/({re.escape(date_token)}-(\d+))", body)
        if ids:
            ids.sort(key=lambda t: int(t[1]), reverse=True)
            best = ids[0][0]
            break

    if best:
        return f"{base}/AgendaCenter/ViewFile/Agenda/{best}"
    return None


def fetch_doc_url_by_date(agendas_cfg: dict, date_str_mmddyyyy: str) -> str | None:
    """Best agenda PDF URL for a date (highest ID across committees)."""
    base = agendas_cfg["base"]
    html = _fetch_page(base)
    if not html:
        return None
    matches = re.findall(
        rf'/AgendaCenter/ViewFile/Agenda/(_{re.escape(date_str_mmddyyyy)}-(\d+))',
        html)
    if not matches:
        return None
    unique = list(dict.fromkeys(m[0] for m in matches))
    unique.sort(key=lambda x: int(x.rsplit("-", 1)[1]), reverse=True)
    return f"{base}/AgendaCenter/ViewFile/Agenda/{unique[0]}"


def fetch_agenda_text(agendas_cfg: dict, doc_url: str | None,
                      title: str) -> str | None:
    """Agenda text for a meeting: try the doc_url PDF, then scrape the
    AgendaCenter for a committee+date match."""
    base = agendas_cfg["base"]
    host = base.split("//", 1)[-1].removeprefix("www.")
    if doc_url and host in doc_url:
        text = fetch_pdf_text(doc_url, timeout=15)
        if text:
            return text
    scraped_url = fetch_doc_url(agendas_cfg, title)
    if scraped_url:
        return fetch_pdf_text(scraped_url, timeout=15)
    return None


# ── Bodies with no recordings ────────────────────────────────────────────────

def _squash(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def _categories(agendas_cfg: dict, names: list[str] | None = None) -> dict[str, str]:
    """{category number: heading} for the configured unrecorded bodies (or
    for `names`). A heading the page no longer has is drift, never "no
    meetings"."""
    names = list(agendas_cfg.get("unrecorded") or []) if names is None else names
    if not names:
        return {}
    html = _fetch_page(agendas_cfg["base"])
    if not html:
        raise UpstreamUnavailableError(page_error(agendas_cfg["base"])
                                       or f"AgendaCenter at {agendas_cfg['base']}: the agenda page is empty")
    on_page = {_squash(h): (cat, re.sub(r"\s+", " ", h).strip()) for cat, h in
               re.findall(r'aria-controls="category-panel-(\d+)"[^>]*>([^<]+)</h2>', html)}
    missing = [n for n in names if _squash(n) not in on_page]
    if missing:
        raise AdapterStructureError(
            f"AgendaCenter at {agendas_cfg['base']}: no section headed {', '.join(repr(m) for m in missing)} "
            f"(agendas.unrecorded); the page has: {', '.join(sorted(h for _, h in on_page.values())) or 'none'}")
    return dict(on_page[_squash(n)] for n in names)


def _year_files(base: str, cat: str, year: int, kind: str) -> dict[str, str]:
    """{YYYYMMDD: file address} of one body's agendas or minutes for a year
    (the page's own per-year listing). The highest-numbered file of a day
    wins: a revised agenda is posted as a new file."""
    html = net.get(f"{base}/AgendaCenter/UpdateCategoryList?year={year}&catID={cat}",
                   headers={"User-Agent": "Mozilla/5.0"}).text
    best: dict[str, tuple[int, str]] = {}
    for path, mo, dy, yr, num in re.findall(
            rf'(/AgendaCenter/ViewFile/{kind}/_(\d{{2}})(\d{{2}})(\d{{4}})-(\d+))', html):
        day = f"{yr}{mo}{dy}"
        if day not in best or int(num) > best[day][0]:
            best[day] = (int(num), f"{base}{path}")
    return {day: url for day, (_, url) in best.items()}


def unrecorded_id(cat: str, day: str) -> str:
    """The digits of a meeting's ID: the body's category number, then the
    day. A revised agenda is a new file, so the file number can't be it."""
    return f"{cat}{day}"


def split_id(digits: str) -> tuple[str, str]:
    return digits[:-8], digits[-8:]


def list_unrecorded(agendas_cfg: dict, since: date, today: date | None = None) -> list[dict]:
    """Meetings of the unrecorded bodies held from `since` to today with an
    agenda posted: [{id, name, date "YYYY-MM-DD", url}], oldest first."""
    today = today or date.today()
    out = []
    for cat, heading in _categories(agendas_cfg).items():
        for year in range(since.year, today.year + 1):
            for day, url in _year_files(agendas_cfg["base"], cat, year, "Agenda").items():
                d = date(int(day[:4]), int(day[4:6]), int(day[6:]))
                if since <= d <= today:
                    out.append({"id": unrecorded_id(cat, day), "name": heading, "date": d.isoformat(), "url": url})
    listed = {m["id"] for m in out}
    out += [m for m in _entered(agendas_cfg, today) if m["id"] not in listed]
    return sorted(out, key=lambda m: (m["date"], m["name"]))


def _entered(agendas_cfg: dict, today: date) -> list[dict]:
    """`unrecorded_meetings`: single meetings of a body that is usually
    recorded, held with no recording, entered by hand as {body, date, name?}.
    Listed whatever the look-back, since someone named the day. A day with
    no agenda under that heading is a mistake in the entry, and says so."""
    entries = [e for e in agendas_cfg.get("unrecorded_meetings") or [] if date.fromisoformat(e["date"]) <= today]
    if not entries:
        return []
    by_heading = {_squash(h): cat for cat, h in _categories(agendas_cfg, [e["body"] for e in entries]).items()}
    out = []
    for e in entries:
        cat, day = by_heading[_squash(e["body"])], e["date"].replace("-", "")
        url = _year_files(agendas_cfg["base"], cat, int(day[:4]), "Agenda").get(day)
        if not url:
            raise AdapterStructureError(
                f"AgendaCenter at {agendas_cfg['base']}: no agenda under {e['body']!r} on {e['date']} "
                f"(agendas.unrecorded_meetings)")
        out.append({"id": unrecorded_id(cat, day), "name": e.get("name") or e["body"], "date": e["date"], "url": url})
    return out


def minutes_text(agendas_cfg: dict, digits: str) -> str | None:
    """The posted minutes of the meeting with these ID digits, or None until
    the village posts them."""
    cat, day = split_id(digits)
    url = _year_files(agendas_cfg["base"], cat, int(day[:4]), "Minutes").get(day)
    return fetch_pdf_text(url, timeout=30) if url else None


def _norm_committee_key(name: str) -> str:
    """Canonical key for de-duping a committee across scrape + rules
    ('Community, Life and Public Safety (CLPS) Committee' vs
    'Community Life & Public Safety Committee' are the same body)."""
    s = name.lower()
    s = re.sub(r"\([^)]*\)", " ", s)
    s = s.replace("&", " and ")
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    s = re.sub(r"\b(committee|commission)\b", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def fetch_upcoming(agendas_cfg: dict, jurisdiction_key: str,
                   days_ahead: int) -> list[dict]:
    """Posted future agendas from the AgendaCenter page, enriched/filled by
    the fallback_rules projection."""
    from .rule_schedule import nth_weekday, months_between

    base = agendas_cfg["base"]
    today = date.today()
    end_date = today + timedelta(days=days_ahead)
    results: dict = {}
    called_off: set = set()
    latest: dict = {}

    html = _fetch_page(base)
    if html:
        sections = _sections(html)
        if not sections:
            raise AdapterStructureError(
                f"AgendaCenter at {base}: page fetched but no <h2> sections "
                f"matched — upstream HTML structure changed")
        for committee_raw, body in sections:
            committee = re.sub(r'\s+', ' ', committee_raw).strip()
            if not committee or len(committee) < 3:
                continue
            links = re.findall(
                r'href="(/AgendaCenter/ViewFile/Agenda/(_(\d{2})(\d{2})(\d{4})-(\d+)))"',
                body)
            for full_path, _path_id, mo, dy, yr, num in links:
                try:
                    d = date(int(yr), int(mo), int(dy))
                except ValueError:
                    continue
                if today <= d <= end_date:
                    key = (d.isoformat(), _norm_committee_key(committee))
                    # A later file for the same day (a revised agenda, or a
                    # notice that the meeting is off) replaces the earlier.
                    if key not in latest or int(num) > latest[key][0]:
                        latest[key] = (int(num), committee, d, full_path)
        for key, (_num, committee, d, full_path) in latest.items():
            # The page lists a cancellation and a possible-quorum notice
            # exactly as it lists an agenda; only the file says which.
            kind = notice_kind(fetch_pdf_text(f"{base}{full_path}"))
            if kind:
                print(f"  [skip]  {committee} {d}: a {kind} notice, not an agenda")
                if kind == "cancelled":
                    called_off.add(key)
                continue
            results[key] = {
                "date": d.isoformat(),
                "time": "",
                "name": committee,
                "url": f"{base}{full_path}",
                "source": jurisdiction_key,
            }
        print(f"  [ok]  {jurisdiction_key} AgendaCenter: {len(results)} posted future agendas")
    else:
        logger.warning("%s AgendaCenter scrape failed", jurisdiction_key)

    rules = agendas_cfg.get("fallback_rules") or []
    rule_added = 0
    for yr, mo in months_between(today, end_date):
        for rule in rules:
            meeting_date = nth_weekday(yr, mo, rule["weekday"], rule["nth"])
            if meeting_date is None or not (today <= meeting_date <= end_date):
                continue
            key = (meeting_date.isoformat(), _norm_committee_key(rule["name"]))
            if key in called_off:
                continue
            if key not in results:
                results[key] = {
                    "date": meeting_date.isoformat(),
                    "time": rule["time"],
                    "name": rule["name"],
                    "url": f"{base}/agendacenter",
                    "source": jurisdiction_key,
                }
                rule_added += 1
            else:
                # Same body already posted by the scrape — enrich rather than
                # duplicate: fill the standard time, prefer the clean name.
                ex = results[key]
                if not ex.get("time"):
                    ex["time"] = rule["time"]
                ex["name"] = rule["name"]

    print(f"  [ok]  {jurisdiction_key} rule-based: {rule_added} additional meetings projected")
    return sorted(results.values(), key=lambda x: (x["date"], x["time"]))
