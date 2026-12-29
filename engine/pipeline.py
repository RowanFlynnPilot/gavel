"""Pipeline orchestrator — config in → data/*.json out.

    python -m engine.pipeline                    # new meetings (cron mode)
    python -m engine.pipeline --source wausau    # one jurisdiction
    python -m engine.pipeline --url URL          # one specific video
    python -m engine.pipeline --backfill         # all historical videos
    python -m engine.pipeline --days N           # last N days only
    python -m engine.pipeline --dry-run          # preview without processing
    python -m engine.pipeline --publish-only     # rebuild data/*.json from
                                                 # existing state, no scraping

Steps: validate instance.json → scrape per jurisdiction → summarize new
meetings → upgrade passes (caption retry, BoardBook recordings, Municode
minutes) → run report → publish data/meetings.json → refresh
data/upcoming.json. The upgrade passes and the run report run on every
non-dry run, including one with no new meetings.
Costs are recorded per Anthropic call in data/costs.json (engine.claude).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import publish as publish_mod
from . import health, portal_votes, summarize, unread, upcoming, watchdog
from .adapters import boardbook as bb_adapter
from .adapters import for_jurisdiction, get_adapter, youtube
from .portal_cache import MINUTES_WINDOW_DAYS as PORTAL_CACHE_MINUTES_WINDOW_DAYS
from .portal_cache import look_back
from .config import (AGENDA_RETRY_DAYS, MINUTES_ADAPTERS, PORTAL_ADAPTERS, PORTAL_PREFIX, RUN_REPORT,
                     UNRECORDED_PREFIX,
                     STALE_VIDEO_HOURS, VOTE_ADAPTERS, InstanceConfig,
                     load_instance, setup_logging)
from .errors import AdapterStructureError, TranscriptAuthError, UpstreamUnavailableError
from .output import save_summary
from .textutil import notice_kind, student_hearing
from .state import (clear_injected, load_state, mark_processed,
                    prune_orphan_summaries, save_state)
from .transcripts import NoCaptionsError, build_whisper_hint, fetch_transcript

logger = logging.getLogger(__name__)


# ── Agenda-text fallback dispatch ─────────────────────────────────────────────

def _fetch_agenda_text(cfg: InstanceConfig, source_key: str,
                       doc_url: str | None, title: str,
                       description: str = "") -> str | None:
    """Agenda text for a video with no transcript, via the jurisdiction's
    agendas adapter. rule_schedule jurisdictions have no agenda source —
    fall back to the video description as context."""
    jur = cfg.jurisdiction(source_key)
    adapter_name = jur.agendas_adapter
    print("  [agenda]  Trying agenda document fallback...")

    if adapter_name in PORTAL_ADAPTERS and doc_url:
        text = for_jurisdiction(jur).fetch_agenda_text(jur.agendas, doc_url)
        if text:
            print(f"       Agenda text from {adapter_name} ({len(text)} chars)")
            return text

    if adapter_name == "agendacenter":
        from .adapters import agendacenter
        text = agendacenter.fetch_agenda_text(jur.agendas, doc_url, title)
        if text:
            print(f"       Agenda text from AgendaCenter ({len(text)} chars)")
            return text

    if adapter_name == "rule_schedule":
        if description and len(description) > 20:
            stub = f"Meeting: {title}\nOrganization: {jur.name}\n\n{description}"
            print(f"       No agenda source - using title + description ({len(stub)} chars)")
            return stub
        print("       No agenda source and no description available")

    return None


# ── Video processing (YouTube-first jurisdictions) ────────────────────────────

def _has_votes(items: list) -> bool:
    """True when the portal (CivicClerk, Legistar) has recorded a vote on any
    agenda item or sub-item. Votes are posted with the minutes, often after a
    meeting is processed; until then the vote prompt can only say, item by
    item, that none was recorded, so the agenda prompt summarizes it instead."""
    return any(i["votes"] or _has_votes(i["children"]) for i in items)


def process_video(cfg: InstanceConfig, video: dict,
                  auth_failures: list) -> str | None:
    vid_id, title, url, source_key = (
        video["id"], video["title"], video["url"], video["source"])
    doc_url = video.get("doc_url")
    description = video.get("description", "")
    upload_date = video.get("upload_date", "")
    jur = cfg.jurisdiction(source_key)

    print(f"\n{'-'*60}")
    print(f"[{jur.name}] {title}")
    print(f"  {url}")
    if doc_url:
        print(f"   {doc_url}")

    summary = None
    try:
        print("  [dl]  Fetching transcript...")
        transcript = fetch_transcript(url, source_key=source_key,
                                      upload_date=upload_date,
                                      whisper_hint=build_whisper_hint(jur.name, jur.officials))
        print(f"  [ok]  {len(transcript):,} characters")
        print("  [claude]  Summarizing from transcript...")
        summary = summarize.summarize_meeting(
            transcript, title, url, org_label=jur.name, region=cfg.region,
            issues=cfg.issues, jurisdiction=source_key, meeting_id=vid_id, officials=jur.officials,
            meeting_date=video.get("meeting_date") or upload_date)
    except TranscriptAuthError as e:
        print(f"  [AUTH]  {e}")
        auth_failures.append(e)
    except NoCaptionsError as e:
        print(f"  [warn]  No transcript: {e}")
    except Exception as e:
        print(f"  [warn]  Transcript error: {e}")

    # Pre-fetch enrichment before agenda fallback.
    if jur.agendas_adapter == "agendacenter" and not doc_url:
        from .adapters import agendacenter
        print("    Looking up agenda document...")
        doc_url = agendacenter.fetch_doc_url(jur.agendas, title)
        if doc_url:
            print(f"    Found: {doc_url}")

    civic_data = None
    if jur.agendas_adapter in VOTE_ADAPTERS and doc_url:
        print(f"    Fetching {jur.agendas_adapter} vote data...")
        civic_data = get_adapter(jur.agendas_adapter).fetch_meeting_data(jur.agendas, doc_url)
        if civic_data:
            print(f"  [ok]  Got {len(civic_data.get('items', []))} agenda items, "
                  f"{'votes recorded' if _has_votes(civic_data.get('items', [])) else 'no votes recorded yet'}")

    if summary is None:
        agenda_text = _fetch_agenda_text(cfg, source_key, doc_url, title, description)
        if agenda_text:
            if civic_data and _has_votes(civic_data.get("items", [])):
                print("  [claude]  Summarizing from agenda + vote data...")
                summary = summarize.summarize_from_agenda_with_votes(
                    agenda_text, title, url, civic_data, org_label=jur.name,
                    region=cfg.region, issues=cfg.issues, jurisdiction=source_key, meeting_id=vid_id)
            else:
                print("  [claude]  Summarizing from agenda document...")
                summary = summarize.summarize_from_agenda(
                    agenda_text, title, url, org_label=jur.name,
                    region=cfg.region, issues=cfg.issues, jurisdiction=source_key, meeting_id=vid_id)
        else:
            print("  [err]  No transcript or agenda available - skipping.")
            watchdog.note_skipped_video(vid_id, title, source_key)
            return None

    path = save_summary(title, url, source_key, jur.name, summary,
                        doc_url=doc_url, civic_data=civic_data, video_id=vid_id)
    print(f"  [save]  Saved  {path}")
    # doc_url may have been discovered above — propagate to the caller's record.
    video["doc_url"] = doc_url
    return path


# ── BoardBook (meeting-creating) processing ───────────────────────────────────

def process_boardbook_meeting(cfg: InstanceConfig, source_key: str,
                              bb_meeting: dict, state: dict) -> bool:
    jur = cfg.jurisdiction(source_key)
    meeting_id = bb_meeting["meeting_id"]
    video_id = f"bb_{meeting_id}"
    if video_id in state.get("processed", {}):
        return False

    title = f"{bb_meeting['name']} - {bb_meeting['date']}"
    print(f"  [agenda]  Scraping BoardBook agenda for: {title}")
    agenda = bb_adapter.fetch_agenda(jur.agendas, meeting_id)

    # Ceremonial quorum notices (graduations etc.) aren't meetings — skip
    # before summarizing; don't mark processed so a retitled/expanded agenda
    # would still get picked up.
    _agenda_blob = " ".join(agenda.get("items", []))[:2000].lower()
    if re.search(r"graduation", f"{bb_meeting['name']} {_agenda_blob}", re.IGNORECASE) \
            and "no board action" in _agenda_blob:
        print(f"  [skip]  Ceremonial event (graduation, no Board action): {title}")
        return False

    print(f"  [claude]  Summarizing {len(agenda['items'])} agenda items...")
    summary = summarize.summarize_from_boardbook(
        agenda, title, district_label=jur.agendas["label"],
        newsroom=cfg.newsroom, issues=cfg.issues, jurisdiction=source_key, meeting_id=video_id)

    doc_url = bb_meeting.get("url", bb_meeting.get("agenda_url", ""))
    path = save_summary(title, doc_url, source_key, jur.name, summary,
                        doc_url=doc_url, video_id=video_id)
    bb_date = (bb_meeting.get("date") or "").replace("-", "") or None
    mark_processed(state, video_id, title, source_key, path,
                   doc_url=doc_url, upload_date=bb_date, meeting_date=bb_date)
    print(f"  [ok]  Saved: {path}")
    return True


def fetch_boardbook_new(cfg: InstanceConfig, source_key: str, state: dict,
                        dry_run: bool = False) -> int:
    jur = cfg.jurisdiction(source_key)
    today = date.today()
    print(f"[fetch]  Checking BoardBook for new {jur.name} meetings...")
    meetings = bb_adapter.list_meetings(jur.agendas)
    count = 0

    cutoff_date = None
    if cfg.date_cutoff:
        try:
            cutoff_date = date(int(cfg.date_cutoff[:4]),
                               int(cfg.date_cutoff[4:6]),
                               int(cfg.date_cutoff[6:8]))
        except ValueError:
            pass

    for m in meetings[:20]:
        try:
            meeting_date = date.fromisoformat(m.get("date", ""))
            if meeting_date > today:
                print(f"  [skip] Future meeting skipped: {m['name']} on {m['date']}")
                continue
            if cutoff_date and meeting_date < cutoff_date:
                continue
        except ValueError:
            pass

        video_id = f"bb_{m['meeting_id']}"
        if video_id in state.get("processed", {}) or video_id in cfg.skip_ids \
                or student_hearing(m["name"]):
            continue
        print(f"  [new]  New meeting: {m['name']} on {m.get('date','')}")
        if not dry_run:
            if process_boardbook_meeting(cfg, source_key, m, state):
                count += 1
    return count


# ── Municode (meeting-creating) processing ────────────────────────────────────

def process_municode_meeting(cfg: InstanceConfig, source_key: str, m: dict,
                             state: dict) -> bool:
    """Minutes if posted (actual outcomes, Sonnet), else ADA agenda text
    (scheduled language, Haiku)."""
    from .adapters import municode
    from .pdftext import fetch_pdf_text

    jur = cfg.jurisdiction(source_key)
    if not m.get("guid"):
        return False
    prefix = jur.agendas["id_prefix"]
    video_id = f"{prefix}_{m['guid']}"
    if video_id in state.get("processed", {}) or video_id in cfg.skip_ids \
                or student_hearing(m["name"]):
        return False

    date_iso = f"{m['date'][:4]}-{m['date'][4:6]}-{m['date'][6:8]}"
    title = f"{m['name']} - {date_iso}"

    summary = None
    if m.get("minutes_pdf"):
        print(f"  [minutes]  Fetching minutes PDF for: {title}")
        minutes_text = fetch_pdf_text(m["minutes_pdf"])
        if minutes_text:
            print(f"  [claude]  Summarizing from minutes ({len(minutes_text):,} chars)...")
            summary = summarize.summarize_from_minutes(
                minutes_text, title, m["detail_url"], org_label=jur.name,
                region=cfg.region, issues=cfg.issues, jurisdiction=source_key, meeting_id=video_id,
                officials=jur.officials, meeting_date=m["date"])
    if summary is None:
        print(f"  [agenda]  Fetching ADA agenda text for: {title}")
        agenda_text = municode.fetch_agenda_text(jur.agendas, m["guid"])
        if not agenda_text:
            print(f"  [warn]  No agenda text available — skipping {title}")
            unread.note(video_id, title, source_key, m["date"], m["detail_url"])
            return False
        print(f"  [claude]  Summarizing from agenda ({len(agenda_text):,} chars)...")
        summary = summarize.summarize_from_agenda(
            agenda_text, title, m["detail_url"], org_label=jur.name,
            region=cfg.region, issues=cfg.issues, jurisdiction=source_key, meeting_id=video_id)

    path = save_summary(title, m["detail_url"], source_key, jur.name, summary,
                        doc_url=m.get("agenda_pdf"), video_id=video_id)
    mark_processed(state, video_id, title, source_key, path,
                   doc_url=m.get("agenda_pdf"),
                   upload_date=m["date"], meeting_date=m["date"],
                   video_url=m["detail_url"])
    print(f"  [ok]  Saved: {path}")
    return True


def fetch_municode_new(cfg: InstanceConfig, source_key: str, state: dict,
                       dry_run: bool = False) -> int:
    from .adapters import municode

    jur = cfg.jurisdiction(source_key)
    today_str = date.today().strftime("%Y%m%d")
    print(f"[fetch]  Checking Municode hub for new {jur.name} meetings...")
    meetings = municode.list_meetings(jur.agendas)
    prefix = jur.agendas["id_prefix"]
    count = 0
    for m in meetings:
        if m["cancelled"] or m["date"] > today_str or not m.get("guid"):
            continue
        if cfg.date_cutoff and m["date"] < cfg.date_cutoff:
            continue
        video_id = f"{prefix}_{m['guid']}"
        if video_id in state.get("processed", {}) or video_id in cfg.skip_ids \
                or student_hearing(m["name"]):
            continue
        print(f"  [new]  New meeting: {m['name']} on {m['date']}")
        if not dry_run:
            if process_municode_meeting(cfg, source_key, m, state):
                count += 1
    return count


# ── Upgrade passes ────────────────────────────────────────────────────────────

# ── Portal-first (meeting-creating) processing ────────────────────────────────
# A CivicClerk, Legistar or PrimeGov jurisdiction with no video channel. Its
# meetings are created from the portal's own listing and summarized from the
# agenda as soon as it's posted; where the portal records votes (CivicClerk,
# Legistar), the meeting is summarized again from the agenda and the votes once
# they're posted. A jurisdiction with a video channel keeps the YouTube-first
# path, where the portal supplies agenda text and votes for each recording.

PORTAL_WINDOW_DAYS = 30  # how far back a run without --days looks, and how long votes are waited for
# How long a portal-first meeting's minutes are waited for (approved at the next meeting or two).
MINUTES_WINDOW_DAYS = PORTAL_CACHE_MINUTES_WINDOW_DAYS


def process_portal_meeting(cfg: InstanceConfig, source_key: str, m: dict,
                           state: dict) -> bool:
    jur = cfg.jurisdiction(source_key)
    adapter = for_jurisdiction(jur)
    meeting_id = f"{PORTAL_PREFIX[jur.agendas_adapter]}_{m['id']}"
    title = f"{m['name']} - {m['date']}"
    d = m["date"].replace("-", "")

    # A meeting first seen after its minutes are posted (a first run, a
    # backfill) is summarized from them directly: outcomes, not the schedule.
    if jur.agendas_adapter in MINUTES_ADAPTERS:
        minutes_text = adapter.fetch_minutes_text(jur.agendas, m["url"])
        if minutes_text:
            print(f"  [claude]  Summarizing from minutes ({len(minutes_text):,} chars): {title}")
            summary = summarize.summarize_from_minutes(
                minutes_text, title, m["url"], org_label=jur.name, region=cfg.region,
                issues=cfg.issues, jurisdiction=source_key, meeting_id=meeting_id, officials=jur.officials,
                meeting_date=d)
            path = save_summary(title, m["url"], source_key, jur.name, summary,
                                doc_url=m["url"], video_id=meeting_id)
            mark_processed(state, meeting_id, title, source_key, path,
                           doc_url=m["url"], upload_date=d, meeting_date=d)
            print(f"  [ok]  Saved: {path}")
            return True

    print(f"  [agenda]  Reading the {jur.agendas_adapter} agenda for: {title}")
    agenda_text = adapter.fetch_agenda_text(jur.agendas, m["url"])
    if not agenda_text:
        # Not marked processed: the agenda may be posted later, and the next run tries again.
        print(f"  [skip]  No agenda text: {title}")
        unread.note(meeting_id, title, source_key, m["date"], m["url"])
        return False
    kind = notice_kind(agenda_text)
    if kind:
        # What the portal lists as a meeting is a notice that one is called off, or
        # that members may be in one place with no business done. No minutes follow.
        print(f"  [skip]  A {kind} notice, not a meeting: {title}")
        return False

    civic_data = None
    if jur.agendas_adapter in VOTE_ADAPTERS:
        civic_data = adapter.fetch_meeting_data(jur.agendas, m["url"])
    if civic_data and _has_votes(civic_data.get("items", [])):
        print("  [claude]  Summarizing from agenda + vote data...")
        summary = summarize.summarize_from_agenda_with_votes(
            agenda_text, title, m["url"], civic_data, org_label=jur.name,
            region=cfg.region, issues=cfg.issues, jurisdiction=source_key, meeting_id=meeting_id)
    else:
        print("  [claude]  Summarizing from agenda document...")
        summary = summarize.summarize_from_agenda(
            agenda_text, title, m["url"], org_label=jur.name,
            region=cfg.region, issues=cfg.issues, jurisdiction=source_key, meeting_id=meeting_id)

    path = save_summary(title, m["url"], source_key, jur.name, summary,
                        doc_url=m["url"], civic_data=civic_data, video_id=meeting_id)
    mark_processed(state, meeting_id, title, source_key, path,
                   doc_url=m["url"], upload_date=d, meeting_date=d)
    print(f"  [ok]  Saved: {path}")
    return True


def fetch_portal_new(cfg: InstanceConfig, source_key: str, state: dict,
                     days: int, dry_run: bool = False) -> int:
    jur = cfg.jurisdiction(source_key)
    # A meeting whose agenda can't be read (a scanned PDF) is created when its
    # minutes appear, usually after `days` have passed; look_back widens the
    # range for boards that post minutes and have a start_date as the floor.
    since = look_back(jur, days, cfg.date_cutoff)
    print(f"[fetch]  Checking {jur.agendas_adapter} for {jur.name} meetings since {since}...")
    count = 0
    for m in for_jurisdiction(jur).list_recent(jur.agendas, since):
        meeting_id = f"{PORTAL_PREFIX[jur.agendas_adapter]}_{m['id']}"
        if meeting_id in state.get("processed", {}) or meeting_id in cfg.skip_ids \
                or student_hearing(m["name"]):
            continue
        print(f"  [new]  New meeting: {m['name']} on {m['date']}")
        if not dry_run and process_portal_meeting(cfg, source_key, m, state):
            count += 1
    return count


def upgrade_portal_from_votes(cfg: InstanceConfig, source_key: str,
                              state: dict) -> list[str]:
    """Re-summarize recent agenda-only portal-first meetings once the portal
    records their votes (CivicClerk and Legistar post them with the minutes,
    days to weeks after the meeting). Returns the upgraded IDs."""
    jur = cfg.jurisdiction(source_key)
    if jur.agendas_adapter not in VOTE_ADAPTERS:
        return []
    adapter = get_adapter(jur.agendas_adapter)
    prefix = PORTAL_PREFIX[jur.agendas_adapter] + "_"
    window = int(jur.agendas.get("votes_upgrade_window_days", PORTAL_WINDOW_DAYS))
    since = (date.today() - timedelta(days=window)).strftime("%Y%m%d")
    candidates = [(vid, info) for vid, info in state["processed"].items()
                  if vid.startswith(prefix) and info.get("source") == source_key
                  and (info.get("meeting_date") or "") >= since
                  and _summary_source(info)[0] == "agenda"]
    if not candidates:
        return []
    print(f"\n[votes]  {len(candidates)} {source_key} agenda-only meeting(s) "
          f"within {window} days; checking the portal for recorded votes...")
    upgraded = []
    for vid, info in candidates:
        civic_data = adapter.fetch_meeting_data(jur.agendas, info["doc_url"])
        if not (civic_data and _has_votes(civic_data.get("items", []))):
            continue
        agenda_text = adapter.fetch_agenda_text(jur.agendas, info["doc_url"])
        if not agenda_text:
            continue
        print(f"  [claude]  Votes recorded; summarizing again: {info['title']}")
        summary = summarize.summarize_from_agenda_with_votes(
            agenda_text, info["title"], info["doc_url"], civic_data, org_label=jur.name,
            region=cfg.region, issues=cfg.issues, jurisdiction=source_key, meeting_id=vid)
        path = save_summary(info["title"], info["doc_url"], source_key, jur.name, summary,
                            doc_url=info["doc_url"], civic_data=civic_data, video_id=vid)
        mark_processed(state, vid, info["title"], source_key, path, doc_url=info["doc_url"])
        save_state(state)
        upgraded.append(vid)
        print(f"  [ok]  Saved: {path}")
    return upgraded


def upgrade_portal_from_minutes(cfg: InstanceConfig, source_key: str,
                                state: dict) -> list[str]:
    """Re-summarize recent agenda-only portal-first meetings once their
    minutes are posted (boards approve them at the next meeting or two).
    Minutes are the record of what happened; they replace the agenda summary
    for good. Returns the upgraded IDs."""
    jur = cfg.jurisdiction(source_key)
    if jur.agendas_adapter not in MINUTES_ADAPTERS:
        return []
    adapter = for_jurisdiction(jur)
    prefix = PORTAL_PREFIX[jur.agendas_adapter] + "_"
    window = int(jur.agendas.get("minutes_upgrade_window_days", MINUTES_WINDOW_DAYS))
    since = (date.today() - timedelta(days=window)).strftime("%Y%m%d")
    recent = [(vid, info) for vid, info in state["processed"].items()
              if vid.startswith(prefix) and info.get("source") == source_key
              and (info.get("meeting_date") or "") >= since]
    # Written from draft minutes out of a packet: redone once from the
    # minutes the board accepted, when those are posted.
    drafts = {vid for vid, info in recent if _from_draft_minutes(info)}
    candidates = [(vid, info) for vid, info in recent
                  if vid in drafts or _summary_source(info)[0] == "agenda"]
    if not candidates:
        return []
    print(f"\n[minutes]  {len(candidates)} {source_key} agenda-only meeting(s) "
          f"within {window} days; checking for posted minutes...")
    upgraded = []
    for vid, info in candidates:
        try:
            minutes_text = adapter.fetch_minutes_text(jur.agendas, info["doc_url"])
        except Exception as e:      # one meeting's page failing must not stop the rest
            logger.warning("minutes: fetch failed for %s: %s", vid, e)
            continue
        draft = getattr(adapter, "draft_minutes", None)
        if not minutes_text and draft and vid not in drafts:
            try:
                minutes_text = draft(jur.agendas, info["doc_url"])
            except Exception as e:
                logger.warning("minutes: packet read failed for %s: %s", vid, e)
                continue
            if minutes_text:
                print(f"  [packet]  Draft minutes found in a later meeting's packet: {info['title']}")
        if not minutes_text:
            continue
        print(f"  [claude]  Minutes posted; summarizing again: {info['title']}")
        try:
            summary = summarize.summarize_from_minutes(
                minutes_text, info["title"], info["doc_url"], org_label=jur.name,
                region=cfg.region, issues=cfg.issues, jurisdiction=source_key, meeting_id=vid,
                officials=jur.officials, meeting_date=info.get("meeting_date"))
        except Exception as e:
            logger.warning("minutes: summarization failed for %s: %s", vid, e)
            continue
        path = save_summary(info["title"], info["doc_url"], source_key, jur.name, summary,
                            doc_url=info["doc_url"], video_id=vid)
        mark_processed(state, vid, info["title"], source_key, path, doc_url=info["doc_url"])
        save_state(state)
        upgraded.append(vid)
        print(f"  [ok]  Saved: {path}")
    return upgraded


# ── Bodies a recorded board never records (agendacenter `unrecorded`) ────────

def _unrecorded(cfg: InstanceConfig, sources: list[str]) -> list[str]:
    """Boards with a channel that name bodies never on it, or that say how
    long to wait for a recording before a meeting is written without one."""
    return [k for k in sources if cfg.by_key[k].video is not None
            and any(cfg.by_key[k].agendas.get(s)
                    for s in ("unrecorded", "unrecorded_after_days", "unrecorded_meetings"))]


def _named(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def fetch_unrecorded_portal_new(cfg: InstanceConfig, source_key: str, state: dict,
                                days: int, dry_run: bool = False) -> int:
    """A civicclerk board with a channel: the bodies named in
    agendas.unrecorded are never on it, so their meetings are made from the
    portal, as a board with no channel has all of its meetings made. Named by
    the portal's own category, never by a meeting's wording."""
    jur = cfg.jurisdiction(source_key)
    adapter = for_jurisdiction(jur)
    want = {_named(n): n for n in jur.agendas.get("unrecorded", [])}
    if not want:
        return 0
    known = {_named(c) for c in adapter.categories(jur.agendas)}
    missing = [n for k, n in want.items() if k not in known]
    if missing:
        raise AdapterStructureError(
            f"{jur.name}: the portal has no category named {', '.join(repr(m) for m in missing)} "
            f"(agendas.unrecorded); a body renamed there would otherwise go quiet")
    since = date.today() - timedelta(days=days)
    print(f"[fetch]  Checking {jur.name}'s unrecorded bodies since {since}...")
    count = 0
    for m in adapter.list_recent(jur.agendas, since):
        if _named(m.get("category", "")) not in want:
            continue
        meeting_id = f"{PORTAL_PREFIX[jur.agendas_adapter]}_{m['id']}"
        if meeting_id in state.get("processed", {}) or meeting_id in cfg.skip_ids \
                or student_hearing(m["name"]):
            continue
        print(f"  [new]  New meeting: {m['name']} on {m['date']}")
        if not dry_run and process_portal_meeting(cfg, source_key, m, state):
            save_state(state)
            count += 1
    return count


def _recordings_on(state: dict, source_key: str, day: date) -> list[dict]:
    """This board's recordings of meetings held that day: {id, title, doc_url}."""
    return [{"id": vid, "title": info.get("title", ""), "doc_url": info.get("doc_url") or ""}
            for vid, info in state.get("processed", {}).items()
            if info.get("source") == source_key and not publish_mod._is_synthetic(vid)
            and portal_votes._day(info) == day]


_PART = re.compile(r"\s*\b(?:pt|part)\.?\s*\d+\s*$", re.I)


def _names_loosely(title: str, event: dict, jur) -> bool:
    """A recording title that says more than the event's name, or runs its
    words together: "Finance Committee Budget Session #4" for the Finance
    Committee, "Waterworks Works Meeting" for the Water Works Commission."""
    words = portal_votes.body_words(event["name"], jur)
    if not words:
        return False
    letters = re.sub(r"[^a-z]", "", title.lower())
    return words <= portal_votes.body_words(title, jur) or all(w in letters for w in words)


def place_recordings(same_day: list[dict], recordings: list[dict], jur) -> tuple[set[str], bool]:
    """Which of a day's portal events have a recording, and whether a
    recording is left that fits none of them.

    A recording is an event's when it links to it, or its title names it
    (portal_votes.match_event; "Pt.2" is the same meeting). One that names no
    event exactly is given to the single event, among those with no recording
    yet, that its title names loosely. Anything else is left over."""
    recorded: set[str] = set()
    loose = []
    for r in recordings:
        linked = [e for e in same_day if f"/event/{e['id']}/" in r["doc_url"]]
        hit = linked[0] if linked else portal_votes.match_event(_PART.sub("", r["title"]), same_day, jur)
        if hit is not None:
            recorded.add(hit["id"])
        elif "/event/" not in r["doc_url"]:
            loose.append(r)
    left_over = False
    for r in loose:
        fits = [e for e in same_day if e["id"] not in recorded and _names_loosely(_PART.sub("", r["title"]), e, jur)]
        if len(fits) == 1:
            recorded.add(fits[0]["id"])
        else:
            left_over = True
    return recorded, left_over


def recording_of(event: dict, same_day: list[dict], recordings: list[dict], listed: list[dict],
                 jur, wait: int) -> str | None:
    """Whether a portal event has a recording: "yes", "unclear", or None.

    "yes": one of that day's summarized recordings is this event's
    (place_recordings). "unclear": that day has a recording that fits no
    event, or the channel lists a video not yet summarized, named for the
    same body, from the days after. The event may be either, so nothing is
    made and nothing retired: a guess here is two cards for one meeting."""
    recorded, unclear = place_recordings(same_day, recordings, jur)
    if event["id"] in recorded:
        return "yes"
    held = date.fromisoformat(event["date"])
    words = portal_votes.body_words(event["name"], jur)
    for v in listed:
        raw = str(v.get("upload_date") or "")
        if len(raw) != 8 or not raw.isdigit():
            continue
        up = date(int(raw[:4]), int(raw[4:6]), int(raw[6:8]))
        if held <= up <= held + timedelta(days=wait) and portal_votes.body_words(v.get("title", ""), jur) == words:
            unclear = True
    return "unclear" if unclear else None


def fetch_missed_recordings(cfg: InstanceConfig, source_key: str, state: dict, days: int,
                            listed: list[dict], dry_run: bool = False, today: date | None = None) -> int:
    """A civicclerk board with a channel and `agendas.unrecorded_after_days`:
    a meeting held that many days ago with an agenda and no recording is made
    from the portal (`cc_<event id>`), as an unrecorded body's meetings are.
    A card made this way is retired when its recording does turn up: the
    recording's own card replaces it."""
    jur = cfg.jurisdiction(source_key)
    wait = jur.agendas.get("unrecorded_after_days")
    if not wait or jur.agendas_adapter != "civicclerk":
        return 0
    today = today or date.today()
    adapter = for_jurisdiction(jur)
    never = {_named(n) for n in jur.agendas.get("unrecorded", [])}
    since = today - timedelta(days=max(days, wait + 7))
    events = adapter.list_recent(jur.agendas, since)
    unprocessed = [v for v in listed if v["id"] not in state.get("processed", {})]
    count = 0
    for e in events:
        if _named(e.get("category", "")) in never:
            continue
        meeting_id = f"{PORTAL_PREFIX[jur.agendas_adapter]}_{e['id']}"
        held = date.fromisoformat(e["date"])
        same_day = [x for x in events if x["date"] == e["date"]]
        found = recording_of(e, same_day, _recordings_on(state, source_key, held), unprocessed, jur, wait)
        if meeting_id in state.get("processed", {}):
            if found == "yes":
                print(f"  [retire]  A recording of {e['name']} on {e['date']} is on the channel; "
                      f"the card made from its agenda gives way to it")
                if not dry_run:
                    del state["processed"][meeting_id]
                    state.setdefault("retired", []).append(meeting_id)
                    save_state(state)
            continue
        if meeting_id in cfg.skip_ids or student_hearing(e["name"]) or held > today - timedelta(days=wait):
            continue
        if found == "unclear":
            print(f"  [hold]  {e['name']} on {e['date']}: no recording under that name, but one the tracker "
                  f"cannot match to a meeting may be it; not made")
            continue
        if found is None:
            print(f"  [new]  No recording after {wait} days: {e['name']} on {e['date']}")
            if not dry_run and process_portal_meeting(cfg, source_key, e, state):
                save_state(state)
                count += 1
    return count


def fetch_unrecorded_new(cfg: InstanceConfig, source_key: str, state: dict,
                         days: int, dry_run: bool = False) -> int:
    """Meetings of the bodies named in agendas.unrecorded, made from what the
    village posts: the minutes when they are already up, else the agenda."""
    from .adapters import agendacenter
    from .pdftext import fetch_pdf_text

    jur = cfg.jurisdiction(source_key)
    since = date.today() - timedelta(days=days)
    print(f"[fetch]  Checking {jur.name}'s unrecorded bodies since {since}...")
    count = 0
    for m in agendacenter.list_unrecorded(jur.agendas, since):
        meeting_id = f"{UNRECORDED_PREFIX}_{m['id']}"
        if meeting_id in state.get("processed", {}) or meeting_id in cfg.skip_ids \
                or student_hearing(m["name"]):
            continue
        title = f"{m['name']} - {m['date']}"
        d = m["date"].replace("-", "")
        print(f"  [new]  New meeting: {title}")
        if dry_run:
            continue
        common = dict(org_label=jur.name, region=cfg.region, issues=cfg.issues,
                      jurisdiction=source_key, meeting_id=meeting_id)
        minutes = agendacenter.minutes_text(jur.agendas, m["id"])
        if minutes:
            print(f"  [claude]  Summarizing from minutes ({len(minutes):,} chars)...")
            summary = summarize.summarize_from_minutes(minutes, title, m["url"], officials=jur.officials,
                                                       meeting_date=d, **common)
        else:
            agenda = fetch_pdf_text(m["url"], timeout=30)
            if not agenda:
                print(f"  [skip]  No agenda text: {title}")
                unread.note(meeting_id, title, source_key, m["date"], m["url"])
                continue
            kind = notice_kind(agenda)
            if kind:
                print(f"  [skip]  A {kind} notice, not a meeting: {title}")
                continue
            print(f"  [claude]  Summarizing from agenda ({len(agenda):,} chars)...")
            summary = summarize.summarize_from_agenda(agenda, title, m["url"], **common)
        path = save_summary(title, m["url"], source_key, jur.name, summary, doc_url=m["url"], video_id=meeting_id)
        mark_processed(state, meeting_id, title, source_key, path, doc_url=m["url"],
                       upload_date=d, meeting_date=d)
        save_state(state)
        print(f"  [ok]  Saved: {path}")
        count += 1
    return count


def upgrade_unrecorded_from_minutes(cfg: InstanceConfig, source_key: str, state: dict) -> list[str]:
    """Summarize an unrecorded body's agenda-only meetings again once their
    minutes are posted (the board accepts them a meeting or two later)."""
    from .adapters import agendacenter

    jur = cfg.jurisdiction(source_key)
    window = int(jur.agendas.get("minutes_upgrade_window_days", MINUTES_WINDOW_DAYS))
    since = (date.today() - timedelta(days=window)).strftime("%Y%m%d")
    candidates = [(vid, info) for vid, info in state["processed"].items()
                  if vid.startswith(f"{UNRECORDED_PREFIX}_") and info.get("source") == source_key
                  and (info.get("meeting_date") or "") >= since
                  and _summary_source(info)[0] == "agenda"]
    if not candidates:
        return []
    print(f"\n[minutes]  {len(candidates)} {source_key} agenda-only meeting(s) of unrecorded bodies "
          f"within {window} days; checking for posted minutes...")
    upgraded = []
    for vid, info in candidates:
        try:
            minutes = agendacenter.minutes_text(jur.agendas, vid.split("_", 1)[1])
            if not minutes:
                continue
            print(f"  [claude]  Minutes posted; summarizing again: {info['title']}")
            summary = summarize.summarize_from_minutes(
                minutes, info["title"], info["doc_url"], org_label=jur.name, region=cfg.region,
                issues=cfg.issues, jurisdiction=source_key, meeting_id=vid, officials=jur.officials,
                meeting_date=info.get("meeting_date"))
        except Exception as e:      # one meeting failing must not stop the rest
            logger.warning("minutes: %s not upgraded: %s", vid, e)
            continue
        path = save_summary(info["title"], info["doc_url"], source_key, jur.name, summary,
                            doc_url=info["doc_url"], video_id=vid)
        mark_processed(state, vid, info["title"], source_key, path, doc_url=info["doc_url"])
        save_state(state)
        upgraded.append(vid)
        print(f"  [ok]  Saved: {path}")
    return upgraded


def _from_draft_minutes(info: dict) -> bool:
    """True for a summary written from draft minutes (sidecar `_draft`)."""
    tag, sjson = _summary_source(info)
    if tag != "minutes" or not sjson:
        return False
    return bool(json.loads(sjson.read_text(encoding="utf-8")).get("_draft"))


def _summary_source(info: dict) -> tuple[str | None, Path | None]:
    """Return (existing summary's _source tag, sidecar path) or (None, None)."""
    sf = info.get("summary_file", "")
    sjson = Path(sf.replace(".md", "_summary.json")) if sf else None
    if not sjson or not sjson.exists():
        return None, None
    try:
        existing = json.loads(sjson.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None, None
    return existing.get("_source"), sjson


def retry_agenda_only_captions(cfg: InstanceConfig, state: dict,
                               sources: list[str], auth_failures: list) -> list[str]:
    """Re-try transcript fetch for recently-uploaded agenda-only YouTube
    entries — auto-captions can take hours/days to appear."""
    synthetic_prefixes = tuple(
        {"bb_", f"{UNRECORDED_PREFIX}_"} | {f"{p}_" for p in PORTAL_PREFIX.values()}
        | {f"{j.agendas['id_prefix']}_" for j in cfg.jurisdictions
           if j.agendas_adapter == "municode"})
    candidates = []
    for vid_id, info in list(state.get("processed", {}).items()):
        if vid_id.startswith(synthetic_prefixes):
            continue  # synthetic IDs — no YouTube video to retry
        if info.get("source") not in sources:
            continue
        upload = info.get("upload_date") or ""
        if not upload or len(upload) != 8 or not upload.isdigit():
            continue
        try:
            upload_dt = datetime.strptime(upload, "%Y%m%d")
        except ValueError:
            continue
        age_days = (datetime.now() - upload_dt).days
        if age_days < 0 or age_days > AGENDA_RETRY_DAYS:
            continue
        src_tag, _ = _summary_source(info)
        if src_tag not in ("agenda", "agenda_with_votes"):
            continue
        candidates.append({
            "id": vid_id,
            "title": info["title"],
            "url": f"https://www.youtube.com/watch?v={vid_id}",
            "source": info["source"],
            "doc_url": info.get("doc_url"),
            "upload_date": upload,
            "meeting_date": info.get("meeting_date"),
            "duration": info.get("duration"),
        })

    if candidates:
        print(f"\n[retry]  {len(candidates)} agenda-only entry/entries within "
              f"last {AGENDA_RETRY_DAYS} days — re-trying transcript fetch:")
        for v in candidates:
            print(f"   {v['source']}: {v['title']}")

    upgraded = []
    for v in candidates:
        jur = cfg.jurisdiction(v["source"])
        try:
            transcript = fetch_transcript(v["url"], source_key=v["source"],
                                          upload_date=v.get("upload_date", ""),
                                          whisper_hint=build_whisper_hint(jur.name, jur.officials))
        except TranscriptAuthError as e:
            auth_failures.append(e)
            continue
        except NoCaptionsError:
            continue
        except Exception as e:
            logger.warning("retry: transcript fetch crashed for %s: %s", v["id"], e)
            continue
        if not transcript or len(transcript) < 200:
            continue
        print(f"   [retry-ok] transcript found for {v['id']} "
              f"({len(transcript):,} chars) — re-summarizing")
        try:
            summary = summarize.summarize_meeting(
                transcript, v["title"], v["url"], org_label=jur.name,
                region=cfg.region, issues=cfg.issues, jurisdiction=v["source"], meeting_id=v["id"],
                officials=jur.officials,
                meeting_date=v.get("meeting_date") or v.get("upload_date"))
        except Exception as e:
            logger.warning("retry: summarization crashed for %s: %s", v["id"], e)
            continue
        new_path = save_summary(v["title"], v["url"], v["source"], jur.name,
                                summary, doc_url=v.get("doc_url"), video_id=v["id"])
        mark_processed(state, v["id"], v["title"], v["source"], new_path,
                       doc_url=v.get("doc_url"), upload_date=v.get("upload_date"),
                       meeting_date=v.get("meeting_date"), duration=v.get("duration"))
        save_state(state)
        upgraded.append(v["id"])

    if candidates:
        print(f"[retry]  Upgraded {len(upgraded)}/{len(candidates)} "
              f"entry/entries to transcript-based summaries.")
    return upgraded


def upgrade_boardbook_from_recordings(cfg: InstanceConfig, source_key: str,
                                      state: dict, auth_failures: list) -> list[str]:
    """Match recent agenda-only BoardBook entries to recordings on the
    district's YouTube channel and re-summarize from the transcript."""
    jur = cfg.jurisdiction(source_key)
    if not jur.video:
        return []
    window = jur.video.get("upgrade_window_days", 45)

    candidates = []
    for vid_id, info in list(state.get("processed", {}).items()):
        if not vid_id.startswith("bb_") or info.get("source") != source_key:
            continue
        mdate = info.get("meeting_date") or youtube.parse_date_from_title(info.get("title", ""))
        if not (len(mdate) == 8 and mdate.isdigit()):
            continue
        try:
            age_days = (datetime.now() - datetime.strptime(mdate, "%Y%m%d")).days
        except ValueError:
            continue
        if age_days < 0 or age_days > window:
            continue
        src_tag, sjson = _summary_source(info)
        if sjson is None or src_tag == "transcript":
            continue
        candidates.append((vid_id, info))

    if not candidates:
        return []
    print(f"\n[bb-video]  {len(candidates)} {source_key} agenda-only "
          f"entry/entries within {window} days — checking YouTube for recordings...")
    try:
        district_videos = youtube.list_videos(jur.video, source_key, jur.name)
    except Exception as e:
        logger.warning("%s channel fetch failed: %s", source_key, e)
        district_videos = []

    upgraded = []
    for vid_id, info in candidates:
        video = bb_adapter.match_recording(
            info, district_videos, bb_adapter.others_that_day(state.get("processed", {}), vid_id, info))
        if not video:
            continue
        print(f"   [match] {info['title']} -> {video['id']} ({video['title'][:60]})")
        try:
            transcript = fetch_transcript(video["url"], source_key=source_key,
                                          upload_date=video.get("upload_date", ""),
                                          whisper_hint=build_whisper_hint(jur.name, jur.officials))
        except TranscriptAuthError as e:
            auth_failures.append(e)
            continue
        except Exception as e:
            print(f"   [warn]  transcript fetch failed: {str(e)[:120]}")
            continue
        if not transcript or len(transcript) < 200:
            continue
        try:
            summary = summarize.summarize_meeting(
                transcript, info["title"], video["url"], org_label=jur.name,
                region=cfg.region, issues=cfg.issues, jurisdiction=source_key, meeting_id=vid_id,
                officials=jur.officials, meeting_date=info.get("meeting_date"))
        except Exception as e:
            logger.warning("bb-video: summarization failed for %s: %s", vid_id, e)
            continue
        new_path = save_summary(info["title"], video["url"], source_key,
                                jur.name, summary, doc_url=info.get("doc_url"),
                                video_id=vid_id)
        mark_processed(state, vid_id, info["title"], source_key, new_path,
                       doc_url=info.get("doc_url"),
                       upload_date=info.get("upload_date"),
                       meeting_date=info.get("meeting_date"),
                       duration=video.get("duration"), video_url=video["url"])
        save_state(state)
        upgraded.append(vid_id)
        print(f"   [ok]  upgraded {vid_id} from recording ({len(transcript):,} chars)")
    return upgraded


def upgrade_municode_from_minutes(cfg: InstanceConfig, source_key: str,
                                  state: dict) -> list[str]:
    """Re-summarize recent agenda-only Municode entries once official
    minutes post — they record actual motions and votes."""
    from .adapters import municode
    from .pdftext import fetch_pdf_text

    jur = cfg.jurisdiction(source_key)
    window = jur.agendas.get("minutes_upgrade_window_days", 45)
    prefix = jur.agendas["id_prefix"]

    candidates = []
    for vid_id, info in list(state.get("processed", {}).items()):
        if not vid_id.startswith(f"{prefix}_") or info.get("source") != source_key:
            continue
        mdate = info.get("meeting_date") or ""
        if not (len(mdate) == 8 and mdate.isdigit()):
            continue
        try:
            age_days = (datetime.now() - datetime.strptime(mdate, "%Y%m%d")).days
        except ValueError:
            continue
        if age_days < 0 or age_days > window:
            continue
        src_tag, sjson = _summary_source(info)
        if sjson is None or src_tag in ("minutes", "transcript"):
            continue
        candidates.append((vid_id, info))

    if not candidates:
        return []
    print(f"\n[minutes]  {len(candidates)} {source_key} agenda-only "
          f"entry/entries within {window} days — checking for posted minutes...")
    try:
        hub = {f"{prefix}_{m['guid']}": m
               for m in municode.list_meetings(jur.agendas) if m.get("guid")}
    except Exception as e:
        logger.warning("%s hub fetch failed: %s", source_key, e)
        hub = {}

    upgraded = []
    for vid_id, info in candidates:
        m = hub.get(vid_id)
        if not m or not m.get("minutes_pdf"):
            continue
        print(f"   [minutes] posted for: {info['title']}")
        minutes_text = fetch_pdf_text(m["minutes_pdf"])
        if not minutes_text:
            continue
        try:
            summary = summarize.summarize_from_minutes(
                minutes_text, info["title"], m["detail_url"], org_label=jur.name,
                region=cfg.region, issues=cfg.issues, jurisdiction=source_key, meeting_id=vid_id,
                officials=jur.officials,
                meeting_date=info.get("meeting_date") or m.get("date"))
        except Exception as e:
            logger.warning("minutes: summarization failed for %s: %s", vid_id, e)
            continue
        new_path = save_summary(info["title"], m["detail_url"], source_key,
                                jur.name, summary, doc_url=info.get("doc_url"),
                                video_id=vid_id)
        mark_processed(state, vid_id, info["title"], source_key, new_path,
                       doc_url=info.get("doc_url"),
                       upload_date=info.get("upload_date"),
                       meeting_date=info.get("meeting_date"),
                       video_url=m["detail_url"])
        save_state(state)
        upgraded.append(vid_id)
        print(f"   [ok]  upgraded {vid_id} from minutes ({len(minutes_text):,} chars)")
    return upgraded


# ── Running-time backfill ─────────────────────────────────────────────────────

def fill_missing_durations(state: dict, listed_durations: dict[str, int]) -> int:
    """Give processed meetings that lack a running time the one their channel
    listing reported (seconds). Meetings ingested from residential transcripts
    often have none recorded; publish re-reads durations from state for
    carried-over cards, so this alone restores the "1h 20m" line. Returns the
    number filled."""
    filled = [vid for vid, info in state["processed"].items()
              if not info.get("duration") and listed_durations.get(vid)]
    for vid in filled:
        state["processed"][vid]["duration"] = listed_durations[vid]
    return len(filled)


# ── Run report (the workflow's watchdog steps read this) ──────────────────────

def write_run_report(cfg: InstanceConfig, state: dict, ok: int) -> None:
    """Written on every run, also with nothing agenda-only: `stale_unprocessed`
    drives the residential-fetcher issue, which must be able to close."""
    agenda_only, transcript_based = [], []
    for vid, info in state.get("processed", {}).items():
        src_tag, sjson = _summary_source(info)
        if sjson is None:
            continue
        entry = {"id": vid, "title": info["title"], "source": info["source"],
                 "url": info.get("doc_url") or f"https://www.youtube.com/watch?v={vid}",
                 "_source": src_tag or "transcript"}
        if src_tag in ("agenda", "agenda_with_votes"):
            agenda_only.append(entry)
        else:
            transcript_based.append(entry)

    if not agenda_only:
        print(f"\n[ok]  All {ok} meetings have transcripts — no agenda-only fallbacks.")
    else:
        print(f"\n{'='*60}")
        print(f"[warn]  AGENDA-ONLY MEETINGS ({len(agenda_only)}):")
        print("   These meetings lack transcripts — summaries are based on")
        print("   agenda documents only. Paste a transcript to improve them.")
        for m in agenda_only:
            label = cfg.by_key.get(m["source"])
            label = label.name if label else m["source"]
            vote_note = " (has vote data)" if m["_source"] == "agenda_with_votes" else ""
            print(f"   [{label}] {m['title']}{vote_note}")
            print(f"            {m['url']}")

    stale = watchdog.stale_skipped_videos(state.get("processed", {}), cfg.skip_ids,
                                          youtube.LISTED_IDS)
    if stale:
        print(f"\n[warn]  {len(stale)} video(s) unprocessed for {STALE_VIDEO_HOURS}h+ — "
              f"is the residential fetcher running?")
        for s in stale:
            print(f"   [{s['source']}] {s['title']} ({s['age_hours']}h)")

    report = {
        "agenda_only": agenda_only,
        "transcript_based": [{"id": m["id"], "title": m["title"], "source": m["source"]}
                             for m in transcript_based],
        "total_processed": ok,
        "stale_unprocessed": stale,
    }
    RUN_REPORT.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\n   Report saved: {RUN_REPORT.resolve()}")


# ── Main ──────────────────────────────────────────────────────────────────────

def main() -> None:
    setup_logging()
    parser = argparse.ArgumentParser(
        description="Gavel pipeline — civic meeting scrape + summarize + publish")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--url", metavar="URL", help="Process a single video URL")
    group.add_argument("--backfill", action="store_true",
                       help="Process all historical videos")
    group.add_argument("--days", type=int, metavar="N",
                       help="Process videos from the last N days only")
    group.add_argument("--publish-only", action="store_true",
                       help="Rebuild data/*.json from existing state; no scraping")
    parser.add_argument("--source", default="all",
                        help="Jurisdiction key to process (default: all)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Preview without processing")
    parser.add_argument("--skip-upcoming", action="store_true",
                        help="Skip the data/upcoming.json refresh")
    args = parser.parse_args()

    cfg = load_instance()

    if args.source != "all" and args.source not in cfg.by_key:
        print(f"[err]  Unknown jurisdiction '{args.source}' "
              f"(known: {', '.join(sorted(cfg.by_key))})")
        sys.exit(1)
    sources = [j.key for j in cfg.jurisdictions] if args.source == "all" else [args.source]

    if args.publish_only:
        publish_mod.publish(cfg)
        if not args.skip_upcoming:
            upcoming.update_upcoming(cfg, sources=sources)
        return

    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("[err]  ANTHROPIC_API_KEY not set.")
        sys.exit(1)

    state = load_state()
    save_state(state)  # ensure the file exists even if nothing is processed

    auth_failures: list[TranscriptAuthError] = []
    structure_failures: list[Exception] = []

    # Which jurisdictions are YouTube-first vs meeting-creating?
    youtube_first = [k for k in sources
                     if cfg.by_key[k].video is not None
                     and cfg.by_key[k].agendas_adapter not in ("boardbook", "municode")]
    meeting_creating = [k for k in sources
                        if cfg.by_key[k].agendas_adapter in ("boardbook", "municode")]
    portal_first = [k for k in sources
                    if cfg.by_key[k].video is None
                    and cfg.by_key[k].agendas_adapter in PORTAL_ADAPTERS]

    # ── Single URL mode ────────────────────────────────────────────────────
    if args.url:
        m = re.search(r"(?:v=|youtu\.be/)([A-Za-z0-9_-]{11})", args.url)
        if not m:
            print(f"[err]  Could not parse video ID from: {args.url}")
            sys.exit(1)
        vid_id = m.group(1)
        if vid_id in state["processed"] and not args.dry_run:
            info = state["processed"][vid_id]
            print(f"  Already processed: {info['title']}\n   {info['summary_file']}")
            return
        # Find the video in a jurisdiction's channel listing.
        video = None
        for key in youtube_first:
            jur = cfg.by_key[key]
            videos = youtube.list_videos(jur.video, key, jur.name)
            video = next((v for v in videos if v["id"] == vid_id), None)
            if video:
                break
        if video is None:
            if args.source == "all":
                print("[err]  Video not found in any configured channel — "
                      "pass --source KEY to force a jurisdiction.")
                sys.exit(1)
            video = {"id": vid_id, "title": f"Meeting {vid_id}", "url": args.url,
                     "source": args.source, "doc_url": None}
        if args.dry_run:
            print(f"[DRY RUN] Would process: {video['title']}")
            return
        path = process_video(cfg, video, auth_failures)
        if path:
            mark_processed(state, vid_id, video["title"], video["source"], path,
                           video.get("doc_url"),
                           upload_date=video.get("upload_date"),
                           meeting_date=video.get("meeting_date"),
                           duration=video.get("duration"))
            save_state(state)
        return

    # ── Channel mode ───────────────────────────────────────────────────────
    from datetime import timedelta
    cutoff_date = None
    if args.days:
        cutoff_date = (datetime.now(timezone.utc) - timedelta(days=args.days)).strftime("%Y%m%d")
        print(f"[date]  Limiting to videos uploaded on or after {cutoff_date} "
              f"(last {args.days} days)")

    all_pending = []
    listed_videos: dict[str, list[dict]] = {}
    for src in youtube_first:
        jur = cfg.by_key[src]
        videos = youtube.list_videos(jur.video, src, jur.name,
                                     dateafter=cutoff_date or "")
        listed_videos[src] = videos
        if args.backfill:
            pending = [v for v in videos if v["id"] not in state["processed"]]
        elif cutoff_date:
            pending = [
                v for v in videos
                if v["id"] not in state["processed"]
                and v["id"] not in cfg.skip_ids
                and v.get("upload_date", "99999999") >= cfg.date_cutoff
            ]
            print(f"   {src}: {len(videos)} in window, {len(pending)} on or after {cfg.date_cutoff}")
        else:
            # Incremental: newest-first until the first already-processed ID.
            pending = []
            for v in videos:
                if v["id"] in state["processed"]:
                    break
                pending.append(v)
        all_pending.extend(pending)

    # Meeting-creating scrapers. Isolate failures so one upstream outage
    # doesn't abort other sources.
    for src in meeting_creating + portal_first:
        adapter_name = cfg.by_key[src].agendas_adapter
        try:
            if adapter_name == "boardbook":
                n = fetch_boardbook_new(cfg, src, state, dry_run=args.dry_run)
            elif adapter_name == "municode":
                n = fetch_municode_new(cfg, src, state, dry_run=args.dry_run)
            else:
                n = fetch_portal_new(cfg, src, state, args.days or PORTAL_WINDOW_DAYS,
                                     dry_run=args.dry_run)
            print(f"   {src}: {n} new meeting(s) processed")
            if not args.dry_run:
                health.note(src, "meetings", None)
        except AdapterStructureError as e:
            logger.error("%s structure drift: %s", src, e)
            structure_failures.append(e)
            if not args.dry_run:
                health.note(src, "meetings", str(e))
        except Exception as e:
            logger.error("%s processing failed: %s", src, e)
            if not args.dry_run:
                health.note(src, "meetings", str(e))
        finally:
            save_state(state)

    for src in _unrecorded(cfg, sources):
        try:
            fetch = (fetch_unrecorded_new if cfg.by_key[src].agendas_adapter == "agendacenter"
                     else fetch_unrecorded_portal_new)
            n = fetch(cfg, src, state, args.days or PORTAL_WINDOW_DAYS, dry_run=args.dry_run)
            print(f"   {src}: {n} new meeting(s) of unrecorded bodies processed")
            n = fetch_missed_recordings(cfg, src, state, args.days or PORTAL_WINDOW_DAYS,
                                        listed_videos.get(src, []), dry_run=args.dry_run)
            if n:
                print(f"   {src}: {n} meeting(s) with no recording made from the portal")
        except AdapterStructureError as e:
            logger.error("%s structure drift: %s", src, e)
            structure_failures.append(e)
        except UpstreamUnavailableError as e:
            print(f"   [warn]  {src}: the agenda page did not answer ({e}); its unrecorded bodies wait for the next run")
        except Exception as e:      # a failed summary must not stop the other boards
            logger.error("%s unrecorded bodies: processing failed: %s", src, e)
        finally:
            save_state(state)

    if not args.dry_run:
        filled = fill_missing_durations(state, youtube.LISTED_DURATIONS)
        if filled:
            save_state(state)
            print(f"[duration]  Filled running time for {filled} meeting(s) "
                  f"from channel listings")

    ok = 0
    failed = 0
    if all_pending:
        print(f"\n[agenda]  {len(all_pending)} meeting(s) to process:")
        for v in all_pending:
            print(f"   [{cfg.by_key[v['source']].name}] {v['title']}")
        if args.dry_run:
            print("\n[DRY RUN] No files written.")
            return
        for v in all_pending:
            # Isolate per-video failures — one bad video or a mid-run API
            # outage shouldn't abort the rest of the run.
            try:
                path = process_video(cfg, v, auth_failures)
            except Exception as e:
                logger.error("process_video failed for %s (%s): %s",
                             v["id"], v.get("title", "")[:60], e)
                failed += 1
                continue
            if path:
                mark_processed(state, v["id"], v["title"], v["source"], path,
                               v.get("doc_url"),
                               upload_date=v.get("upload_date"),
                               meeting_date=v.get("meeting_date"),
                               duration=v.get("duration"))
                save_state(state)
                ok += 1
        if failed:
            print(f"[warn]  {failed} video(s) failed — they remain unprocessed "
                  f"and will be retried next run.")
    else:
        print("[ok]  No new YouTube meetings to process.")

    if args.dry_run:
        print("\n[DRY RUN] Skipping upgrade passes, publish, and upcoming — "
              "no files written.")
        return

    # ── Upgrade passes ─────────────────────────────────────────────────────
    upgraded_ids: list[str] = []
    upgraded_ids += retry_agenda_only_captions(cfg, state, youtube_first,
                                               auth_failures)
    for src in meeting_creating:
        jur = cfg.by_key[src]
        if jur.agendas_adapter == "boardbook":
            upgraded_ids += upgrade_boardbook_from_recordings(
                cfg, src, state, auth_failures)
        else:
            upgraded_ids += upgrade_municode_from_minutes(cfg, src, state)
    for src in _unrecorded(cfg, sources):
        if cfg.by_key[src].agendas_adapter == "agendacenter":
            upgraded_ids += upgrade_unrecorded_from_minutes(cfg, src, state)
        else:
            upgraded_ids += upgrade_portal_from_votes(cfg, src, state)
    for src in portal_first:
        upgraded_ids += upgrade_portal_from_votes(cfg, src, state)
        upgraded_ids += upgrade_portal_from_minutes(cfg, src, state)
    # Recorded meetings of a body whose portal keeps each member's vote: the
    # recording can't say who voted how, the portal can (engine.portal_votes).
    for src in youtube_first:
        upgraded_ids += portal_votes.attach(cfg, src, state)

    if upgraded_ids:
        clear_injected(upgraded_ids)
        print(f"[retry]  Cleared {len(upgraded_ids)} ID(s) from the injected "
              f"tracker for re-publication.")

    print(f"\n{'='*60}")
    print(f"[ok]  Done. {ok}/{len(all_pending)} processed.")

    write_run_report(cfg, state, ok)
    prune_orphan_summaries(state)

    # ── Publish + upcoming ─────────────────────────────────────────────────
    publish_mod.publish(cfg)
    if not args.skip_upcoming:
        try:
            upcoming.update_upcoming(cfg, sources=sources, previews="generate")
        except AdapterStructureError as e:
            structure_failures.append(e)

    # ── Fail loud at the end (after outputs are written) ───────────────────
    if auth_failures:
        print(f"\n{'!'*60}")
        print(f"[AUTH FAILURE]  {len(auth_failures)} transcript fetch(es) hit "
              f"YouTube bot-blocking — cookie refresh needed for:")
        for e in auth_failures:
            print(f"   - {cfg.name} / {e.jurisdiction}: {e.detail[:160]}")
    if structure_failures:
        print(f"\n{'!'*60}")
        print(f"[STRUCTURE DRIFT]  {len(structure_failures)} adapter(s) hit "
              f"unrecognized upstream HTML:")
        for e in structure_failures:
            print(f"   - {e}")
    if auth_failures or structure_failures:
        sys.exit(1)


if __name__ == "__main__":
    main()
