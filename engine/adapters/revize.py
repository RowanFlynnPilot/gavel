"""revize adapter — municipal websites built on Revize (agenda text, minutes, upcoming).

Config block: {"adapter": "revize", "portal": ..., "pages": [{"body": ..., "url": ...}],
               "bodies": [...], "days_ahead": N, "fallback_rules": [...]}
`portal` is the site's agendas-and-minutes index (the link a card falls back
to). Each `pages` entry is one body's page built with Revize's
"agendas_minutes" module: a row per meeting with the date, an optional meeting
type ("Regular Meeting", "Special Budget Hearing") and links labelled Agenda /
Packet / Minutes, mostly PDFs. `bodies` is an optional allow-list of body
names; without it every page is read.

There is no API. What identifies a meeting is the row's record number, which
Revize prints in the page as <a name="agendas_minutes_rz967"> and keeps for
the life of the row (the date and the file names can be edited; two bodies'
pages can link one agenda file for a joint meeting; one body can meet twice in
a day). So:
  - a meeting's doc_url is its agenda file plus that number as the fragment,
    ".../01 261117 VB Agenda.pdf#rz967": readers open the agenda, and
    fetch_minutes_text finds the row again by the number;
  - its id is three digits for the site (from the portal's host name, so two
    Revize villages in one instance can't collide) followed by the number.

Each page is fetched once per run and shared by list_recent, fetch_upcoming
and fetch_minutes_text. Rows marked cancelled, and "Quorum No Action" notices
(a quorum may be present somewhere, nothing is decided), are not meetings. A
joint meeting listed on two bodies' pages with the same agenda file is listed
once, under the body whose page comes first in `pages`.

The page gives no meeting times: a posted meeting takes the time of the
fallback rule that covers it.

`packet_minutes` (Village of Rothschild: `["Village Board"]`) is for a village that posts
minutes six weeks or more after a meeting but puts the draft, up for
approval, in the packet of the body's next meeting or two. `draft_minutes`
takes a meeting's draft from there, and only when two things agree: the later
meeting's agenda lists minutes of this body for this date (on the body's own
agenda, minutes of this date), and pages of that meeting's packet are headed
as this body's minutes of this date. `true`
looks in the body's own later packets; a list names bodies whose packets
are looked in as well, because they approve other bodies' minutes. The clerk's
page heading has carried the wrong date (the Nov. 23, 2026 minutes were
headed Nov. 9), so when the two disagree nothing is taken and the run says
so. Packets are scans: the first PACKET_MAX_PAGES pages are read by
Tesseract, once per posted file (`data/packets_read.json` keeps what each
held).

`packet_memos: true` adds to a meeting's agenda text the staff memos in its
own packet (`_memo_pages`: not the agenda's pages again, not minutes, not
tables), under `textutil.PACKET_NOTE`, so a summary or preview written
before the meeting can say what an item is about and what staff recommend.
"""

from __future__ import annotations

import html
import io
import json
import re
import zipfile
import zlib
from datetime import date, datetime, timedelta, timezone
from pathlib import PurePosixPath
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit
from xml.etree import ElementTree

import requests

from .. import net
from ..config import DATA_DIR
from ..errors import AdapterStructureError
from ..pdftext import SCAN_NOTE, fetch_pdf_text, pdf_pages
from ..textutil import PACKET_NOTE, draft_minutes_note
from .rule_schedule import name_tokens, project

_HEADERS = {"User-Agent": "Mozilla/5.0"}
_RECORD = re.compile(r'name="agendas_minutes_rz(\d+)"')
_CELL = re.compile(r"(?is)<td\b[^>]*>(.*?)</td>")
_LINK = re.compile(r'(?is)<a\b[^>]*\bhref="([^"]+)"[^>]*>(.*?)</a>')
_BASE = re.compile(r'(?i)<base\b[^>]*\bhref="([^"]+)"')
_DATE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4}|\d{2})\b\s*(.*)$", re.S)
_NOT_HELD = re.compile(r"cancel|no action", re.I)
# "Regular Meeting *Amended Agenda*", "Regular Meeting - REVISED": a note about the file, not part of the name.
_FILE_NOTE = re.compile(r"(?i)[\s\-–]*\b(?:agenda\s+)?(?:amended|revised)\b(?:[\s&]*(?:agenda|packet))*\s*$")
_DOC_REF = re.compile(r"#rz(\d+)$")
_WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

# Page URL -> its rows, for this run (one request per page however many functions ask).
_pages: dict[str, list[dict]] = {}


def _text(fragment: str) -> str:
    fragment = re.sub(r"(?is)<script\b.*?</script>", " ", fragment)
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


def _file_url(base_url: str, href: str) -> str:
    """A linked file's address without Revize's upload stamp (?t=...), spaces encoded."""
    u = urlsplit(urljoin(base_url, html.unescape(href).strip()))
    return urlunsplit((u.scheme, u.netloc, quote(unquote(u.path), safe="/&(),"), "", ""))


def _name(body: str, title: str) -> str:
    title = _FILE_NOTE.sub("", title.replace("*", " ")).strip(" -–")
    title = " ".join(title.split())
    if not title:
        return body
    return title if body.lower() in title.lower() else f"{body} {title}"


def parse_page(page: str, page_url: str, body: str) -> list[dict]:
    """One body's rows: {record, date "YYYY-MM-DD", name, body, held, agenda, packet,
    minutes, url}. `agenda`, `packet` and `minutes` are file addresses or None; `url` is the doc_url (the
    agenda when there is one, else the row's own anchor on the page)."""
    low = page.lower()
    base = _BASE.search(page)
    base_url = base.group(1) if base else page_url
    rows = []
    for anchor in _RECORD.finditer(page):
        start = low.rfind("<table", 0, anchor.start())
        if start < 0 or "</table" in low[start:anchor.start()]:
            continue        # a year heading's own record, not a meeting row
        row = page[start:anchor.start()]
        cells = _CELL.findall(row)
        m = _DATE.match(_text(cells[0])) if cells else None
        if not m:
            continue
        year = int(m.group(3)) + (2000 if len(m.group(3)) == 2 else 0)
        try:
            day = date(year, int(m.group(1)), int(m.group(2)))
        except ValueError:
            continue
        files: dict[str, str] = {}
        for href, label in _LINK.findall(row):
            label = _text(label).lower()
            kind = ("minutes" if "minutes" in label else "packet" if "packet" in label
                    else "agenda" if "agenda" in label else None)
            if kind:
                files.setdefault(kind, _file_url(base_url, href))
        record = anchor.group(1)
        agenda = files.get("agenda")
        rows.append({
            "record": record,
            "date": day.isoformat(),
            "name": _name(body, m.group(4)),
            "body": body,
            "held": not _NOT_HELD.search(m.group(4)),
            "agenda": agenda,
            "packet": files.get("packet"),
            "minutes": files.get("minutes"),
            "url": f"{agenda}#rz{record}" if agenda else f"{page_url}#agendas_minutes_rz{record}",
        })
    return rows


def _rows(agendas_cfg: dict):
    """Every configured body's rows, page by page in `pages` order. Raises
    UpstreamUnavailableError when a page doesn't answer and
    AdapterStructureError when one answers without a single meeting row."""
    wanted = agendas_cfg.get("bodies")
    for page in agendas_cfg["pages"]:
        if wanted and page["body"] not in wanted:
            continue
        url = page["url"]
        if url not in _pages:
            rows = parse_page(net.get(url, headers=_HEADERS).text, url, page["body"])
            if not rows:
                raise AdapterStructureError(
                    f"Revize page {url}: fetched but no meeting rows matched — "
                    f"upstream HTML structure changed")
            _pages[url] = rows
        yield from _pages[url]


def _meetings(agendas_cfg: dict) -> list[dict]:
    """Rows that are meetings, a joint meeting (same date, same agenda file) once."""
    seen, out = set(), []
    for r in _rows(agendas_cfg):
        key = (r["date"], r["agenda"])
        if not r["held"] or (r["agenda"] and key in seen):
            continue
        seen.add(key)
        out.append(r)
    return out


def _site_number(agendas_cfg: dict) -> str:
    host = (urlsplit(agendas_cfg["portal"]).netloc or agendas_cfg["portal"]).lower().removeprefix("www.")
    return f"{zlib.crc32(host.encode()) % 1000:03d}"


def _docx_text(url: str) -> str | None:
    """A .docx file's paragraphs as lines of text."""
    try:
        r = requests.get(url, headers=_HEADERS, timeout=30)
        if r.status_code != 200:
            return None
        with zipfile.ZipFile(io.BytesIO(r.content)) as z:
            root = ElementTree.fromstring(z.read("word/document.xml"))
        lines = ("".join("\t" if n.tag == _WORD + "tab" else n.text or ""
                         for n in p.iter() if n.tag in (_WORD + "t", _WORD + "tab"))
                 for p in root.iter(_WORD + "p"))
        text = "\n".join(line.strip() for line in lines if line.strip())
        return text if len(text) > 100 else None
    except Exception as e:
        print(f"       Revize .docx text extraction failed: {e}")
        return None


def _document_text(url: str) -> str | None:
    """A posted file's text: a PDF or a .docx. None for a scan with no text
    layer and for a legacy .doc, which can't be read here."""
    kind = PurePosixPath(urlsplit(url).path).suffix.lower()
    text = fetch_pdf_text(url) if kind == ".pdf" else _docx_text(url) if kind == ".docx" else None
    # Bullets set in a symbol font come out as private-use characters.
    return re.sub(r"[-]", "", text).strip() if text else None


def fetch_agenda_text(agendas_cfg: dict, doc_url: str) -> str | None:
    """The agenda's text from the file a doc_url names. None when the URL
    isn't one of this adapter's (a row with no agenda posted links its page)."""
    ref = _DOC_REF.search(doc_url or "")
    if not ref:
        return None
    agenda = _document_text(doc_url.split("#")[0])
    if not agenda or not agendas_cfg.get("packet_memos"):
        return agenda
    row = next((r for r in _rows(agendas_cfg) if r["record"] == ref.group(1)), None)
    if not row or not row["packet"]:
        return agenda
    try:
        pages, scanned = _read_packet(row["packet"])
    except Exception as e:      # the agenda alone is still an agenda
        print(f"       packet not read for {row['name']} on {row['date']}: {e}")
        return agenda
    kept = _memo_pages(pages, agenda)
    memos = "\n".join(pages[n] for n in kept)[:PACKET_MEMO_CHARS]
    if len(memos) < MEMO_MIN_CHARS:
        return agenda
    lead = [SCAN_NOTE] if any(scanned[n] for n in kept) and SCAN_NOTE not in agenda else []
    return "\n".join(lead + [agenda, "", PACKET_NOTE, memos])


PACKET_MEMO_CHARS = 20000   # of memos handed on with an agenda
MEMO_MIN_CHARS = 400        # a page with less is a cover sheet, a chart or a picture
_PLAIN_WORD = re.compile(r"[a-z]{4,}")


def _memo_pages(pages: list[str], agenda: str) -> list[int]:
    """Which of a packet's pages (counted from 0) are neither the agenda again, nor minutes up
    for approval (another meeting's outcomes, which must not be read as
    this one's), nor a table or chart a scan turned into noise."""
    on_agenda = set(_PLAIN_WORD.findall(agenda.lower()))
    out, in_minutes = [], False
    for n, page in enumerate(pages):
        # Minutes headed on their first page only run on to their adjournment.
        in_minutes = bool(minutes_headed(page)) or in_minutes
        if in_minutes:
            in_minutes = not _ENDS.search(page)
            continue
        words = _PLAIN_WORD.findall(page.lower())
        if len(page) < MEMO_MIN_CHARS or len(words) < 60:
            continue
        if sum(w in on_agenda for w in words) / len(words) > 0.85:
            continue                    # the agenda's own pages
        letters = sum(c.isalpha() or c.isspace() for c in page) / len(page)
        leaders = sum(len(w) for w in page.split() if len(w) > 22) / len(page)
        if letters < 0.8 or leaders > 0.25:
            continue                    # figures and rules: a budget table, a price list's dot leaders
        out.append(n)
    return out


def fetch_minutes_text(agendas_cfg: dict, doc_url: str) -> str | None:
    """The posted minutes' text for the meeting a doc_url names: its row is
    found again by record number and the Minutes link read. None until
    minutes are posted. Raises UpstreamUnavailableError when the page
    doesn't answer."""
    ref = _DOC_REF.search(doc_url or "")
    if not ref:
        return None
    row = next((r for r in _rows(agendas_cfg) if r["record"] == ref.group(1)), None)
    return _document_text(row["minutes"]) if row and row["minutes"] else None


# ── Draft minutes from a later meeting's packet (`packet_minutes`) ───────────

PACKET_MAX_PAGES = 30       # minutes up for approval sit right after the agenda
PACKET_LOOK_AHEAD = 3       # how many of the body's later meetings to look in
PACKETS_READ = DATA_DIR / "packets_read.json"
PACKET_RUN_PAGES = 12       # no set of minutes is longer; a longer run has lost its end
_MONTHS = ("January February March April May June July August September October November December").split()
_LONG_DATE = (r"(January|February|March|April|May|June|July|August|September|October|November|December)"
              r"\s+(\d{1,2})(?:st|nd|rd|th)?\s*,?\s*(\d{4})")
_ANY_DATE = r"(?:" + _LONG_DATE + r"|(\d{1,2})/(\d{1,2})/(\d{2}|\d{4})\b)"
# "Village Board Meeting Minutes of November 9, 2026" (Rothschild) and
# "Minutes of the 11/17/26 Safety Committee Meeting" (Rib Mountain).
_LISTED = re.compile(r"(?is)([^:;]{0,160}?)\bminutes\s+of\s+(?:the\s+)?" + _ANY_DATE)
# A page of minutes opens with the body, then "MINUTES" and the date, or the
# date and then "Accepted:", "Meeting Minutes" or "Call to Order". A scan
# leaves a few stray characters between them ("MINUTES iy: November 9, 2026").
_HEADED = re.compile(r"(?is)^(.{0,300}?)(?:\bminutes\b.{0,15}?" + _LONG_DATE + r"|" + _LONG_DATE
                     + r".{0,20}?\b(?:accepted|meeting\s+minutes|call\s+to\s+order)\b)")
_OPENS = re.compile(r"(?i)call(?:ed)?\s+to\s+order")
# The end of a meeting, not "adjourn to closed session" in the middle of one.
_ENDS = re.compile(r"(?i)adjourn(?![^.]{0,60}closed\s+session)")


def _iso(month: str, day: str, year: str) -> str:
    return f"{int(year):04d}-{_MONTHS.index(month.title()) + 1:02d}-{int(day):02d}"


def _day(parts) -> str:
    """The date of an _ANY_DATE match's six groups: long, or month/day/year."""
    if parts[0]:
        return _iso(*parts[:3])
    month, day, year = (int(x) for x in parts[3:])
    return f"{year + 2000 if year < 100 else year:04d}-{month:02d}-{day:02d}"


_KIND = {"committee", "commission"}
_PLACE = re.compile(r"(?i)\b(?:village|city|town)\s+of\s+\w+")


def _identity(body: str, bodies: list[str]) -> set[str]:
    """The words a body is known by. An agenda drops "Committee" and
    "Commission" ("Planning & Zoning Meeting Minutes"), so they are left out
    unless that would make two bodies one (Riverside Fire Board, Riverside
    Fire Commission)."""
    short = name_tokens(body) - _KIND
    alike = [b for b in bodies if b != body and name_tokens(b) - _KIND == short]
    return name_tokens(body) if alike or not short else short


def _said(word: str, words: set[str]) -> bool:
    """A body's word, or a longer or shorter form of it: the Plan Commission's
    minutes are headed "Planning Commission"."""
    return any(w == word or (min(len(w), len(word)) >= 4 and (w.startswith(word) or word.startswith(w)))
               for w in words)


def _belongs(words: set[str], body: str, bodies: list[str]) -> bool:
    """True when `words` (an agenda entry, a page heading) name this body
    and no other; two bodies only when they say "Joint"."""
    named = [b for b in bodies if all(_said(w, words) for w in _identity(b, bodies))]
    return body in named and (len(named) == 1 or "joint" in words)


def minutes_listed(agenda_text: str, body: str, day: str, bodies: list[str], own: bool = False) -> bool:
    """True when an agenda lists this body's minutes of `day` for approval.
    On another body's agenda the words before "Minutes of" must name the
    body ("... Village Board Meeting Minutes of November 9, 2026 ..."); on
    the body's own (`own`) the date is enough ("Minutes of the 12/15/2026
    Regular Meeting"), and the packet's heading settles whose they are."""
    for m in _LISTED.finditer(agenda_text or ""):
        if _day(m.groups()[1:]) != day:
            continue
        # One entry of a list: what follows the year of the entry before it.
        named = re.split(r"\b\d{4}\b", m.group(1))[-1]
        if own or _belongs(name_tokens(named), body, bodies):
            return True
    return False


def minutes_headed(page_text: str) -> tuple[set[str], str] | None:
    """(the words of the heading, the date) of a page headed as minutes:
    "VILLAGE OF ROTHSCHILD Joint WATER UTILITY COMMISSION and VILLAGE BOARD
    MEETING MINUTES November 9, 2026", "Rib Mountain Park Commission
    November 9, 2026 Meeting Minutes". The municipality's own name is not
    part of the body's. None for any other page, an agenda included."""
    m = _HEADED.search((page_text or "").replace(SCAN_NOTE, "")[:600])
    if not m or re.search(r"(?i)\bagenda\b", m.group(1)):
        return None
    when = m.group(2, 3, 4) if m.group(2) else m.group(5, 6, 7)
    return name_tokens(_PLACE.sub(" ", m.group(1))), _iso(*when)


def _minutes_run(pages: list[str], body: str, day: str, bodies: list[str]) -> list[int] | None:
    """The pages (counted from 0) of one set of minutes: from the first page headed as this
    body's minutes of `day`, through the pages headed the same (Rothschild
    heads every page) or not headed at all (Rib Mountain heads the first),
    to the page the meeting adjourns on. [] when no page is headed so; None
    when the run has no call to order, no adjournment, or runs too long."""
    heads = [minutes_headed(p) for p in pages]
    mine = [bool(h) and h[1] == day and _belongs(h[0], body, bodies) for h in heads]
    if not any(mine):
        return []
    run, ended = [], False
    for n in range(mine.index(True), len(pages)):
        if not (mine[n] or (heads[n] is None and not ended)):
            break
        run.append(n)
        ended = ended or bool(_ENDS.search(pages[n]))
    text = "\n".join(pages[n] for n in run)
    whole = _OPENS.search(text) and _ENDS.search(text) and len(run) <= PACKET_RUN_PAGES
    return run if whole else None


_packets: dict[str, tuple[list[str], list[bool]]] = {}      # one packet holds several bodies' minutes


def _read_packet(url: str) -> tuple[list[str], list[bool]]:
    """A packet's first pages and, for each, whether it was read off a scan."""
    if url not in _packets:
        r = requests.get(url, headers=_HEADERS, timeout=120)
        r.raise_for_status()
        _packets[url] = pdf_pages(r.content, PACKET_MAX_PAGES)
    return _packets[url]


def _packets_read() -> dict:
    try:
        return json.loads(PACKETS_READ.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def draft_minutes(agendas_cfg: dict, doc_url: str) -> str | None:
    """A meeting's draft minutes from the packet of one of its body's next
    meetings, led by the note that says so (and SCAN_NOTE when the packet is
    a scan). None when `packet_minutes` is off, no later agenda lists them,
    or the packet's own headings do not agree with the agenda."""
    ref = _DOC_REF.search(doc_url or "")
    if not ref or not agendas_cfg.get("packet_minutes"):
        return None
    rows = list(_rows(agendas_cfg))
    row = next((r for r in rows if r["record"] == ref.group(1)), None)
    if not row:
        return None
    bodies = [p["body"] for p in agendas_cfg["pages"]]
    # Its own later meetings, and those of the bodies that approve other
    # bodies' minutes (a village board takes up its committees').
    setting = agendas_cfg["packet_minutes"]
    where = {row["body"], *(setting if isinstance(setting, list) else [])}
    later = sorted((r for r in rows if r["body"] in where and r["date"] > row["date"]
                    and r["held"] and r["agenda"] and r["packet"]), key=lambda r: r["date"])
    for nxt in later[:PACKET_LOOK_AHEAD]:
        if not minutes_listed(_document_text(nxt["agenda"]) or "", row["body"], row["date"], bodies,
                              own=nxt["body"] == row["body"]):
            continue
        read = _packets_read()
        known = read.get(nxt["packet"])
        if known is not None and not any(_belongs(set(h), row["body"], bodies) and d == row["date"]
                                         for h, d in known["minutes"]):
            print(f"  [hold]  {row['name']} on {row['date']}: the {nxt['date']} agenda lists its minutes, but "
                  f"no page of that packet is headed as them (headed: "
                  f"{sorted({d for _, d in known['minutes']}) or 'none'}); a person should look")
            continue
        pages, scanned = _read_packet(nxt["packet"])
        headed = [(minutes_headed(p), p) for p in pages]
        read[nxt["packet"]] = {"read": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                               "pages": len(pages),
                               "minutes": sorted({(" ".join(sorted(h[0])), h[1]) for h, _ in headed if h})}
        read[nxt["packet"]]["minutes"] = [[h.split(), d] for h, d in read[nxt["packet"]]["minutes"]]
        PACKETS_READ.parent.mkdir(parents=True, exist_ok=True)
        PACKETS_READ.write_text(json.dumps(read, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        mine = _minutes_run(pages, row["body"], row["date"], bodies)
        if mine == []:
            print(f"  [hold]  {row['name']} on {row['date']}: the {nxt['date']} agenda lists its minutes, but "
                  f"no page of that packet is headed as them; a person should look")
            continue
        if mine is None:
            # Part of a meeting is not its record.
            print(f"  [hold]  {row['name']} on {row['date']}: the {nxt['date']} packet has its minutes, but the "
                  f"pages read are not one run from the call to order to adjournment; a person should look")
            continue
        when = date.fromisoformat(nxt["date"])
        note = draft_minutes_note(f"{_MONTHS[when.month - 1]} {when.day}, {when.year}")
        return "\n".join(([SCAN_NOTE] if any(scanned[n] for n in mine) else []) + [note] + [pages[n] for n in mine])
    return None


def fetch_upcoming(agendas_cfg: dict, jurisdiction_key: str,
                   days_ahead: int) -> list[dict]:
    """Listed future meetings, plus the fallback_rules projection for dates the
    site hasn't listed yet. A projection is dropped when a row on that date
    covers it (a cancelled row included, so a cancelled meeting isn't projected
    back in), and a listed meeting it covers takes its time. Raises
    UpstreamUnavailableError when the site doesn't answer."""
    today = date.today().isoformat()
    end = (date.today() + timedelta(days=days_ahead)).isoformat()
    listed = [r for r in _rows(agendas_cfg) if today <= r["date"] <= end]
    posted = {r["record"]: {"date": r["date"], "time": "", "name": r["name"], "url": r["url"],
                            "source": jurisdiction_key}
              for r in _meetings(agendas_cfg) if today <= r["date"] <= end}
    print(f"  [ok]  {jurisdiction_key} Revize: {len(posted)} listed future meetings")

    rules = agendas_cfg.get("fallback_rules") or []
    projected = []
    for entry in project(rules, jurisdiction_key, days_ahead, default_url=agendas_cfg["portal"]):
        want = name_tokens(entry["name"])
        covering = [r for r in listed if r["date"] == entry["date"] and want <= name_tokens(r["name"])]
        if not covering:
            projected.append(entry)
        for r in covering:
            if r["record"] in posted and not posted[r["record"]]["time"]:
                posted[r["record"]]["time"] = entry["time"]
    if rules:
        print(f"  [ok]  {jurisdiction_key} rule-based: {len(projected)} additional meetings projected")
    return sorted([*posted.values(), *projected], key=lambda x: (x["date"], x["time"]))


def list_recent(agendas_cfg: dict, since: date) -> list[dict]:
    """Past meetings with a posted agenda, from `since` through today, newest
    first: {id, name, date, url}. Raises UpstreamUnavailableError when a page
    doesn't answer and AdapterStructureError when one has no meeting rows."""
    today, site = date.today().isoformat(), _site_number(agendas_cfg)
    rows = [r for r in _meetings(agendas_cfg) if since.isoformat() <= r["date"] <= today and r["agenda"]]
    rows.sort(key=lambda r: (r["date"], int(r["record"])), reverse=True)
    return [{"id": site + r["record"], "name": r["name"], "date": r["date"], "url": r["url"]} for r in rows]
