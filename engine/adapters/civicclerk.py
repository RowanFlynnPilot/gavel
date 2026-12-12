"""civicclerk adapter — CivicClerk OData API (agendas, votes, upcoming).

Config block: {"adapter": "civicclerk", "api_base": ..., "portal": ...,
               "days_ahead": N}
Note: CivicClerk stores local times with a Z suffix (not true UTC) — the
Z is stripped, never converted.
"""

from __future__ import annotations

import logging
import re
from datetime import date, timedelta

import requests

from .. import net
from ..textutil import plain

logger = logging.getLogger(__name__)

_HEADERS = {"Accept": "application/json", "User-Agent": "Mozilla/5.0"}
_MAX_PAGES = 20


def _all_events(url: str, fetch) -> list[dict]:
    """Every event an Events query matches. CivicClerk answers 15 at a time
    whatever $top asks for and gives the next page's address in
    @odata.nextLink. Until Nov. 2026 only the first page was read, so a busy
    city's upcoming list stopped after its next 15 events. `fetch` turns a
    URL into the decoded page and raises when the portal doesn't answer."""
    events: list[dict] = []
    for _ in range(_MAX_PAGES):
        page = fetch(url)
        events += page.get("value", [])
        url = page.get("@odata.nextLink")
        if not url:
            break
    return events


def _skipped(name: str) -> bool:
    """Not a meeting to track: called off, or only a quorum notice."""
    return "CANCEL" in name.upper() or "POSSIBLE QUORUM" in name.upper()


def fetch_meeting_data(agendas_cfg: dict, doc_url: str) -> dict | None:
    """Given a portal event URL, extract the event ID, look up its agendaId,
    then fetch agenda items, motions, votes, and attachments.
    Returns {'event_id', 'agenda_id', 'items': [...]}, or None on failure."""
    base = agendas_cfg["api_base"]
    event_id_m = re.search(r"/event/(\d+)", doc_url)
    if not event_id_m:
        return None
    event_id = int(event_id_m.group(1))

    try:
        r = requests.get(f"{base}/Events/{event_id}", headers=_HEADERS, timeout=10)
        if r.status_code != 200:
            return None
        agenda_id = r.json().get("agendaId")
        if not agenda_id:
            return None

        r2 = requests.get(f"{base}/Meetings/{agenda_id}", headers=_HEADERS, timeout=10)
        if r2.status_code != 200:
            return None
        meeting = r2.json()

        def parse_item(item):
            votes = []
            for v in item.get("minutesItemVotes", []):
                votes.append({
                    "motion": plain(v.get("motionName", "")),
                    "passed": v.get("passFail") == 1,
                    "initiator": v.get("initiatedBy", ""),
                    "seconder": v.get("secondedBy", ""),
                    "yes": v.get("yesVotes", []),
                    "no": v.get("noVotes", []),
                    "abstain": v.get("abstainVotes", []),
                })
            docs = [
                {
                    "name": a.get("fileName", ""),
                    "url": f"{base}/Meetings/GetAttachmentFile(fileId={a['id']})"
                           if a.get("id") else None,
                    "type": a.get("contentType", ""),
                    "size": a.get("fileSize", 0),
                }
                for a in item.get("attachmentsList", []) if a.get("fileName")
            ]
            children = [parse_item(c) for c in item.get("childItems", [])]
            return {
                "number": item.get("agendaObjectItemOutlineNumber", ""),
                # Clerks paste formatted text into these; readers get plain text.
                "name": plain(item.get("agendaObjectItemName", "")),
                "desc": plain(item.get("agendaObjectItemDescription", "") or ""),
                "votes": votes,
                "docs": docs,
                "children": children,
            }

        items = [parse_item(i) for i in meeting.get("items", [])]
        return {"event_id": event_id, "agenda_id": agenda_id, "items": items}
    except Exception as e:
        print(f"   [warn]  CivicClerk fetch failed: {e}")
        return None


def fetch_agenda_text(agendas_cfg: dict, doc_url: str) -> str | None:
    """Fetch the agenda's plain text via GetMeetingFileStream — no PDF
    parsing needed. (GetMeetingFile, the blob-URL route, returns 404 as of
    Oct 2026; ported from marathon-meetings dfe04a9.)"""
    base = agendas_cfg["api_base"]
    event_id_m = re.search(r"/event/(\d+)", doc_url)
    if not event_id_m:
        return None
    event_id = int(event_id_m.group(1))
    try:
        r = requests.get(f"{base}/Events/{event_id}", headers=_HEADERS, timeout=10)
        if r.status_code != 200:
            return None
        agenda_id = r.json().get("agendaId")
        if not agenda_id:
            return None
        r2 = requests.get(f"{base}/Meetings/{agenda_id}", headers=_HEADERS, timeout=10)
        if r2.status_code != 200:
            return None
        pub_files = r2.json().get("publishedFiles", [])
        agenda_file = next(
            (f for f in pub_files if f.get("type", "").lower() == "agenda"),
            pub_files[0] if pub_files else None,
        )
        if not agenda_file:
            return None
        file_id = agenda_file.get("fileId")
        if not file_id:
            return None
        r3 = requests.get(
            f"{base}/Meetings/GetMeetingFileStream(fileId={file_id},plainText=true)",
            headers=_HEADERS, timeout=15,
        )
        if r3.status_code == 200 and len(r3.text) > 100:
            return r3.text.strip()
    except Exception as e:
        print(f"       CivicClerk agenda fetch failed: {e}")
    return None


def fetch_upcoming(agendas_cfg: dict, jurisdiction_key: str,
                   days_ahead: int) -> list[dict]:
    """Posted future events from the OData Events endpoint. Raises
    UpstreamUnavailableError when CivicClerk doesn't answer."""
    base = agendas_cfg["api_base"]
    portal = agendas_cfg["portal"].rstrip("/")
    today = date.today()
    end = today + timedelta(days=days_ahead)

    url = (
        f"{base}/Events"
        f"?%24filter=eventDate%20ge%20{today}T00%3A00%3A00Z"
        f"%20and%20eventDate%20le%20{end}T23%3A59%3A59Z"
        "%20and%20isDeleted%20eq%20false"
        "&%24orderby=eventDate&%24top=30"
    )
    events = _all_events(url, lambda u: net.get_json(u, headers=_HEADERS))

    results = []
    for e in events:
        name = e.get("eventName", "")
        if _skipped(name):
            continue
        raw = e.get("eventDate", "")
        date_part = raw[:10]
        time_part = ""
        if "T" in raw:
            h, m = int(raw[11:13]), int(raw[14:16])
            ap = "AM" if h < 12 else "PM"
            h12 = h % 12 or 12
            time_part = f"{h12}:{m:02d} {ap}"
        results.append({
            "date": date_part,
            "time": time_part,
            "name": name,
            "url": f"{portal}/event/{e['id']}/overview",
            "source": jurisdiction_key,
        })
    print(f"  [ok]  {jurisdiction_key}: {len(results)} upcoming events from CivicClerk")
    return results


def list_recent(agendas_cfg: dict, since: date) -> list[dict]:
    """Past events with a posted agenda, from `since` through today, newest first:
    {id, name, date, url}. For a portal-first jurisdiction (no video channel),
    whose meetings are created from this list. url is the event's portal page,
    the doc_url fetch_agenda_text and fetch_meeting_data read. Raises on a
    failed request, so the pipeline reports the outage instead of a quiet
    empty run."""
    base = agendas_cfg["api_base"]
    portal = agendas_cfg["portal"].rstrip("/")
    today = date.today()
    url = (
        f"{base}/Events"
        f"?%24filter=eventDate%20ge%20{since}T00%3A00%3A00Z"
        f"%20and%20eventDate%20le%20{today}T23%3A59%3A59Z"
        "%20and%20isDeleted%20eq%20false"
        "&%24orderby=eventDate%20desc&%24top=100"
    )
    def fetch(u: str) -> dict:
        r = requests.get(u, headers=_HEADERS, timeout=15)
        r.raise_for_status()
        return r.json()

    results = []
    for e in _all_events(url, fetch):
        name = e.get("eventName", "")
        if not e.get("hasAgenda") or _skipped(name):
            continue
        results.append({
            "id": str(e["id"]),
            "name": name,
            "date": (e.get("eventDate") or "")[:10],
            "url": f"{portal}/event/{e['id']}/files",
            "category": e.get("eventCategoryName") or "",
        })
    return results


def categories(agendas_cfg: dict) -> set[str]:
    """The names the portal files its events under ("Plan Commission",
    "Historic Preservation Commission"): what `agendas.unrecorded` names a
    body by."""
    r = requests.get(f"{agendas_cfg['api_base']}/EventCategories", headers=_HEADERS, timeout=15)
    r.raise_for_status()
    return {c.get("categoryDesc") or "" for c in r.json().get("value", [])} - {""}


def events_on(agendas_cfg: dict, day: date) -> list[dict]:
    """The portal's events on one day: {id, name, date, url}, cancelled ones
    and quorum notices left out. url is the event's portal page, the doc_url
    fetch_meeting_data reads. Raises UpstreamUnavailableError when CivicClerk
    doesn't answer. Used to find the portal event behind a recorded meeting
    (engine.portal_votes)."""
    base = agendas_cfg["api_base"]
    portal = agendas_cfg["portal"].rstrip("/")
    url = (
        f"{base}/Events"
        f"?%24filter=eventDate%20ge%20{day}T00%3A00%3A00Z"
        f"%20and%20eventDate%20le%20{day}T23%3A59%3A59Z"
        "%20and%20isDeleted%20eq%20false"
        "&%24orderby=eventDate"
    )
    return [{"id": str(e["id"]), "name": e.get("eventName", ""),
             "date": (e.get("eventDate") or "")[:10],
             "url": f"{portal}/event/{e['id']}/files"}
            for e in _all_events(url, lambda u: net.get_json(u, headers=_HEADERS))
            if not _skipped(e.get("eventName", ""))]
