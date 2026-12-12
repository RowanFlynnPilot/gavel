"""intake adapter — agendas and minutes a person saves into a folder of the repo.

For a board whose site the tracker cannot read (a bot challenge on every
page) and should not work around. A person downloads each agenda and each set
of minutes from the board's site, or gets them from the clerk, and saves the
file into the board's folder. The next run reads it like any portal's.

Config block: {"adapter": "intake", "folder": "intake/schofield",
               "portal": "https://www.schofieldwi.gov/...",
               "days_ahead": N, "fallback_rules": [...] (optional)}
`folder` is relative to the repo root. `portal` is the board's own agendas
page: the link readers get, since the file itself is only in the repo.

A file is named for its meeting:

    2026-12-15 City Council agenda.pdf
    2026-12-15 City Council minutes.pdf
    2026-12-15 6pm City Council agenda.pdf        (a start time, optional)

date, an optional time ("6pm", "6.30pm" or "630pm": a file name cannot hold
a colon), the meeting's name as the board
gives it, then "agenda" or "minutes"; .pdf, .docx or .txt. The agenda and the
minutes of one meeting carry the same date and name. A scanned PDF has no
text and cannot be summarized: save the text instead, as a .txt.

A file whose name doesn't fit raises AdapterStructureError naming it. A typo
must not make a meeting quietly disappear. README.md and dotfiles are
ignored.

A meeting's id is its date's digits and six more from its name, so the same
meeting keeps its id however often the folder is read. Its doc_url is the
portal page with that id as the fragment.
"""

from __future__ import annotations

import hashlib
import io
import re
from datetime import date, datetime, timedelta
from pathlib import Path

from ..errors import AdapterStructureError
from .townweb import _squash, docx_text, merge_rules

_NAME = re.compile(
    r"^(?P<date>\d{4}-\d{2}-\d{2})\s+"
    r"(?:(?P<time>\d{1,2}(?:\.?\d{2})?\s?[ap]m)\s+)?"
    r"(?P<name>.+?)\s+(?P<kind>agenda|minutes)\.(?P<ext>pdf|docx|txt)$", re.I)
_IGNORED = {"readme.md"}
_FRAGMENT = re.compile(r"#in(\d+)$")
MIN_TEXT_CHARS = 100
PATTERN = '"YYYY-MM-DD [time] Meeting Name agenda.pdf" (or minutes; .pdf, .docx or .txt)'


def _clock(raw: str) -> str:
    """ "6pm" / "6.30pm" / "630pm" -> "6:00 PM" / "6:30 PM", the upcoming list's form."""
    m = re.match(r"(\d{1,2}?)\.?(\d{2})?\s?([ap])m$", raw.lower())
    return f"{int(m.group(1))}:{m.group(2) or '00'} {m.group(3).upper()}M"


def meeting_id(day: str, name: str) -> str:
    digits = int(hashlib.sha1(_squash(name).encode("utf-8")).hexdigest(), 16) % 1_000_000
    return f"{day.replace('-', '')}{digits:06d}"


def _meetings(agendas_cfg: dict) -> dict:
    """Every meeting the folder holds, by id: {id, date, name, time, agenda,
    minutes}, the last two being the files' paths (or None). A missing folder
    is an empty one. Raises AdapterStructureError for a file whose name
    doesn't fit, or two files for the same document."""
    folder = Path(agendas_cfg["folder"])
    meetings: dict = {}
    if not folder.is_dir():
        return meetings
    bad = []
    for path in sorted(folder.iterdir()):
        if not path.is_file() or path.name.startswith(".") or path.name.lower() in _IGNORED:
            continue
        m = _NAME.match(path.name)
        try:
            day = datetime.strptime(m.group("date"), "%Y-%m-%d").strftime("%Y-%m-%d") if m else None
        except ValueError:
            day = None
        if not day:
            bad.append(path.name)
            continue
        name = " ".join(m.group("name").split())
        mid = meeting_id(day, name)
        entry = meetings.setdefault(mid, {"id": mid, "date": day, "name": name, "time": "",
                                          "agenda": None, "minutes": None})
        kind = m.group("kind").lower()
        if entry[kind]:
            raise AdapterStructureError(
                f"{folder}: two {kind} files for {name} on {day}: {entry[kind].name} and {path.name}")
        entry[kind] = path
        if m.group("time"):
            entry["time"] = _clock(m.group("time"))
    if bad:
        raise AdapterStructureError(
            f"{folder}: {len(bad)} file(s) not named like {PATTERN}: " + "; ".join(bad[:5]))
    return meetings


def _url(agendas_cfg: dict, mid: str) -> str:
    return f"{agendas_cfg['portal']}#in{mid}"


def file_text(path: Path) -> str | None:
    """The text of a saved file, or None when it has under 100 characters (a
    scanned PDF has none)."""
    data = path.read_bytes()
    ext = path.suffix.lower()
    if ext == ".txt":
        text = data.decode("utf-8", errors="replace").strip()
    elif ext == ".docx":
        return docx_text(data)
    else:
        try:
            import pdfplumber
            with pdfplumber.open(io.BytesIO(data)) as pdf:
                text = "\n".join(page.extract_text() or "" for page in pdf.pages).strip()
        except Exception as e:
            print(f"       PDF text extraction failed for {path.name}: {e}")
            return None
    if len(text) <= MIN_TEXT_CHARS:
        print(f"       No text in {path.name} (a scan?). Save the text as a .txt file instead.")
        return None
    return text


def _document(agendas_cfg: dict, doc_url: str, kind: str) -> str | None:
    found = _FRAGMENT.search(doc_url or "")
    meeting = _meetings(agendas_cfg).get(found.group(1)) if found else None
    return file_text(meeting[kind]) if meeting and meeting[kind] else None


def fetch_agenda_text(agendas_cfg: dict, doc_url: str) -> str | None:
    """The text of the meeting's saved agenda, or None if there is none."""
    return _document(agendas_cfg, doc_url, "agenda")


def fetch_minutes_text(agendas_cfg: dict, doc_url: str) -> str | None:
    """The text of the meeting's saved minutes, or None until they are saved."""
    return _document(agendas_cfg, doc_url, "minutes")


def list_recent(agendas_cfg: dict, since: date) -> list[dict]:
    """Past meetings with a saved agenda or minutes, from `since` through
    today, newest first: {id, name, date, url}."""
    lo, hi = since.isoformat(), date.today().isoformat()
    held = [m for m in _meetings(agendas_cfg).values() if lo <= m["date"] <= hi]
    return [{"id": m["id"], "name": m["name"], "date": m["date"], "url": _url(agendas_cfg, m["id"])}
            for m in sorted(held, key=lambda m: (m["date"], m["id"]), reverse=True)]


def fetch_upcoming(agendas_cfg: dict, jurisdiction_key: str, days_ahead: int) -> list[dict]:
    """Future meetings whose agenda is saved, plus the fallback_rules
    projection for dates with none yet."""
    today = date.today()
    lo, hi = today.isoformat(), (today + timedelta(days=days_ahead)).isoformat()
    posted = [{"date": m["date"], "time": m["time"], "name": m["name"],
               "url": _url(agendas_cfg, m["id"]), "source": jurisdiction_key}
              for m in _meetings(agendas_cfg).values() if m["agenda"] and lo <= m["date"] <= hi]
    print(f"  [ok]  {jurisdiction_key}: {len(posted)} future meetings with a saved agenda")
    return merge_rules(posted, [], agendas_cfg, jurisdiction_key, days_ahead)
