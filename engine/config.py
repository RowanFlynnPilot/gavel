"""Instance configuration: load + validate instance.json, plus engine-level
operational settings (models, timeouts, filesystem layout).

instance.json is THE deployment contract — one file defines an entire
customer instance. Validation is strict: missing required fields or an
unknown adapter name aborts the run with a named error before any network
or API call is made.

Engine-level knobs (model IDs, timeouts, cookie file) stay env-overridable
because they are operator concerns, not instance identity.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
from datetime import date, datetime
from pathlib import Path

from .errors import ConfigError, UnknownAdapterError

logger = logging.getLogger(__name__)

# ── Adapter registry names (modules live in engine/adapters/) ─────────────────
VIDEO_ADAPTERS = {"youtube"}
AGENDA_ADAPTERS = {"civicclerk", "legistar", "primegov", "boardbook", "agendacenter", "municode", "rule_schedule",
                   "diligent", "iqm2", "revize", "townweb", "heygov", "intake"}
# Agenda adapters that read a meeting's agenda from its portal page (fetch_agenda_text(agendas_cfg, doc_url)).
PORTAL_ADAPTERS = {"civicclerk", "legistar", "primegov", "diligent", "iqm2", "revize", "townweb", "heygov",
                   "intake"}
# Of those, the ones whose API also gives structured items with recorded votes (fetch_meeting_data).
VOTE_ADAPTERS = {"civicclerk", "legistar"}
# Portal adapters that can also read a meeting's posted minutes
# (fetch_minutes_text(agendas_cfg, doc_url) -> text, or None until they're posted).
# A portal-first meeting here is summarized again from the minutes when they appear.
MINUTES_ADAPTERS = {"diligent", "iqm2", "revize", "townweb", "heygov", "intake"}
# ID prefix of a portal-first meeting: "<prefix>_<digits>". Digits only, so an
# ID can't be mistaken for a YouTube video ID.
PORTAL_PREFIX = {"civicclerk": "cc", "legistar": "lg", "primegov": "pg", "diligent": "dg",
                 "iqm2": "iq", "revize": "rv", "townweb": "tw", "heygov": "hg", "intake": "in"}

# ID prefix of a meeting of an AgendaCenter body with no recordings
# (agendas.unrecorded): "ac_<category number><YYYYMMDD>".
UNRECORDED_PREFIX = "ac"

# ── Anthropic client (two-tier model strategy, env-overridable) ───────────────
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-4-6")
CLAUDE_MODEL_AGENDA = os.environ.get("CLAUDE_MODEL_AGENDA", "claude-haiku-4-5-20251001")
ANTHROPIC_TIMEOUT_SECONDS = int(os.environ.get("ANTHROPIC_TIMEOUT_SECONDS", "180"))
ANTHROPIC_MAX_RETRIES = int(os.environ.get("ANTHROPIC_MAX_RETRIES", "4"))
# Transcript characters sent to Claude in one call. It was 90,000 until
# Oct. 2026, which cut the reference instance's longest meetings (every council
# and county board meeting among them) right where the night's big votes come:
# one summary called an ordinance "Approved" because the chair's "Motion
# failed. 5 to six." at character 95,595 never reached the model. The longest
# transcript there is ~184,000 characters (~46k tokens, ~$0.14 on Sonnet).
MAX_TRANSCRIPT_CHARS = int(os.environ.get("MAX_TRANSCRIPT_CHARS", "300000"))

# ── Filesystem layout ──────────────────────────────────────────────────────────
SUMMARIES_DIR = Path(os.environ.get("SUMMARIES_DIR", "./summaries"))
STATE_FILE = Path(os.environ.get("STATE_FILE", "./processed_meetings.json"))
INJECTED_FILE = Path(os.environ.get("INJECTED_FILE", "./injected_meetings.json"))
DATA_DIR = Path(os.environ.get("DATA_DIR", "./data"))
MEETINGS_JSON = DATA_DIR / "meetings.json"
UPCOMING_JSON = DATA_DIR / "upcoming.json"
# Every summarized meeting in brief, for the search of older meetings (engine.archive).
ARCHIVE_INDEX_JSON = DATA_DIR / "archive.json"
# Meeting records rebuilt this run that are too old for the displayed list;
# publish queues them here and pages rewrites their archive pages, then
# removes the file.
ARCHIVE_UPDATES_JSON = DATA_DIR / "archive_updates.json"
COSTS_JSON = DATA_DIR / "costs.json"
INSTANCE_JSON = Path(os.environ.get("INSTANCE_JSON", "./instance.json"))
# The public log of fixes (engine.scrub re-applies it every run).
CORRECTIONS_FILE = Path(os.environ.get("CORRECTIONS_FILE", "./corrections.json"))
# Written by every pipeline run for the workflow's watchdog steps; not committed.
RUN_REPORT = Path(os.environ.get("RUN_REPORT", "./agenda_only_report.json"))

# ── Stuck-video watchdog (engine.watchdog) ─────────────────────────────────────
# When the pipeline first saw each video it could not process. Committed by CI.
SKIPPED_FILE = Path(os.environ.get("SKIPPED_FILE", "./skipped_videos.json"))
# Written by the residential fetcher when YouTube reports a video private or
# removed; keyed by video ID.
UNAVAILABLE_FILE = Path(os.environ.get("UNAVAILABLE_FILE", "./transcripts/unavailable.json"))
# The residential fetcher normally clears a video within ~12 hours.
STALE_VIDEO_HOURS = int(os.environ.get("STALE_VIDEO_HOURS", "36"))
# How long a meeting carries the NEW badge after the tracker first summarizes it.
NEW_BADGE_HOURS = int(os.environ.get("NEW_BADGE_HOURS", "24"))

# Days a meeting may stay agenda-only before its upgrade counts as late, for a
# jurisdiction that doesn't set expected_lag_days (engine.overdue).
DEFAULT_EXPECTED_LAG_DAYS = 7

# ── YouTube / yt-dlp / Whisper (operator-side transcript acquisition) ──────────
COOKIES_FILE = os.environ.get("YT_COOKIES_FILE", "")
# YouTube blocks caption AND metadata fetches from cloud IPs regardless of
# cookies (verified Aug 30, 2026). CI sets this false so runs skip the futile
# attempts; the residential fetcher is the transcript path.
CAPTION_FETCH = os.environ.get("CAPTION_FETCH", "true").lower() == "true"
USE_WHISPER_FALLBACK = os.environ.get("USE_WHISPER_FALLBACK", "true").lower() == "true"
# "small" over "tiny": audio-only bodies (Kronenwetter) feed Sonnet from this
# text; garbled names/figures degrade summaries. Local CPU is the only cost.
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "small")
WHISPER_SOURCES = [
    s.strip() for s in os.environ.get("WHISPER_SOURCES", "marathon,wausau,weston").split(",")
    if s.strip()
]

# Re-try agenda-only YouTube entries for captions this many days after upload.
AGENDA_RETRY_DAYS = int(os.environ.get("AGENDA_RETRY_DAYS", "14"))


def utf8_console() -> None:
    """Make stdout/stderr UTF-8 (Windows consoles default to a legacy code
    page that can't print every meeting title)."""
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass


def setup_logging(level: int = logging.INFO) -> None:
    """Configure the root logger once with a CI-friendly, UTF-8-safe format."""
    utf8_console()
    root = logging.getLogger()
    if root.handlers:
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)-7s %(name)s | %(message)s",
                          datefmt="%Y-%m-%d %H:%M:%S")
    )
    root.addHandler(handler)
    root.setLevel(level)


# ── instance.json loading + validation ─────────────────────────────────────────

def _require(obj: dict, key: str, ctx: str):
    if key not in obj:
        raise ConfigError(f"instance.json: missing required field '{key}' in {ctx}")
    return obj[key]


def _validate_rules(rules, ctx: str) -> None:
    """nth-weekday rules: {name, weekday 0-6 (0=Mon), nth 1-5, time, url?}."""
    if not isinstance(rules, list):
        raise ConfigError(f"{ctx}: must be a list of rules")
    for i, rule in enumerate(rules):
        rctx = f"{ctx}[{i}]"
        if not isinstance(rule, dict):
            raise ConfigError(f"{rctx}: must be an object")
        for field in ("name", "time"):
            if not isinstance(_require(rule, field, rctx), str):
                raise ConfigError(f"{rctx}: '{field}' must be a string")
        for field, lo, hi in (("weekday", 0, 6), ("nth", 1, 5)):
            v = _require(rule, field, rctx)
            if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
                raise ConfigError(
                    f"{rctx}: '{field}' must be an integer {lo}-{hi}"
                    f"{' (0=Monday)' if field == 'weekday' else ''}, got {v!r}")


def _validate_dates(dates, ctx: str) -> None:
    """A published schedule: [{name, time, days: ["YYYY-MM-DD", ...], url?}],
    no meeting listed twice."""
    if not isinstance(dates, list):
        raise ConfigError(f"{ctx}: must be a list")
    seen = set()
    for i, entry in enumerate(dates):
        ectx = f"{ctx}[{i}]"
        if not isinstance(entry, dict):
            raise ConfigError(f"{ectx}: must be an object")
        for field in ("name", "time"):
            if not isinstance(_require(entry, field, ectx), str) or not entry[field].strip():
                raise ConfigError(f"{ectx}: '{field}' must be a non-empty string")
        try:
            datetime.strptime(entry["time"], "%I:%M %p")
        except ValueError:
            raise ConfigError(f"{ectx}: 'time' must read like \"3:00 PM\", "
                              f"got {entry['time']!r}") from None
        if "url" in entry and not isinstance(entry["url"], str):
            raise ConfigError(f"{ectx}: 'url' must be a string")
        days = _require(entry, "days", ectx)
        if not isinstance(days, list) or not days:
            raise ConfigError(f"{ectx}: 'days' must be a non-empty list of YYYY-MM-DD dates")
        for day in days:
            try:
                if not isinstance(day, str) or date.fromisoformat(day).isoformat() != day:
                    raise ValueError
            except ValueError:
                raise ConfigError(f"{ectx}: {day!r} is not a YYYY-MM-DD date") from None
            if (entry["name"], day) in seen:
                raise ConfigError(f"{ectx}: {entry['name']} is listed twice on {day}")
            seen.add((entry["name"], day))


def derive_monogram(label: str) -> str:
    """Initials for a jurisdiction with no avatar image: "Village of Rib
    Mountain" -> "RM", "Mosinee" -> "M". The frontend derives the same."""
    words = re.sub(r"^(?:City|Village|Town|County) of\s+", "", label.strip(), flags=re.I).split()
    return "".join(w[0] for w in words[:2]).upper() or "?"


class Jurisdiction:
    """One jurisdiction block from instance.json, validated."""

    def __init__(self, raw: dict):
        ctx = f"jurisdiction '{raw.get('key', '?')}'"
        self.key: str = _require(raw, "key", "jurisdictions[]")
        self.name: str = _require(raw, "name", ctx)
        self.short: str = _require(raw, "short", ctx)
        self.accent: str = _require(raw, "accent", ctx)
        self.doc_host: str = raw.get("doc_host", "")
        self.avatar: str = raw.get("avatar", "")
        # The board's own calendar page: the frontend's FULL CALENDARS link, and
        # where an upcoming meeting from a published schedule points.
        self.calendar_url: str = raw.get("calendar_url", "")
        # true = tracked but kept off the public site (engine.visibility):
        # how a new board is reviewed before it is published.
        self.hidden = raw.get("hidden", False)
        if not isinstance(self.hidden, bool):
            raise ConfigError(f"{ctx}: 'hidden' must be true or false, got {self.hidden!r}")
        # Optional: the kind of body, for grouping the filter chips when an
        # instance has many boards ("Cities", "Schools"). Without it the
        # frontend reads the kind from the name ("City of ...", "... County").
        self.group: str = raw.get("group", "")
        if not isinstance(self.group, str) or ("group" in raw and not self.group.strip()):
            raise ConfigError(f"{ctx}: 'group' must be a non-empty string, got {raw.get('group')!r}")
        # Optional "YYYY-MM-DD": the first meeting date this jurisdiction is
        # tracked from. A portal-first board never creates a meeting held
        # before it, which is what lets the pipeline keep looking back as far
        # as minutes take to arrive without backfilling the board's history.
        self.start_date: date | None = None
        if raw.get("start_date"):
            try:
                self.start_date = date.fromisoformat(raw["start_date"])
            except (TypeError, ValueError):
                raise ConfigError(
                    f"{ctx}: 'start_date' must be YYYY-MM-DD, got {raw['start_date']!r}") from None
        # Shown in place of an avatar image when there is none: 1-3 characters
        # on the accent colour. Optional; derived from the name when absent.
        self.monogram: str = raw.get("monogram", "") or derive_monogram(
            raw.get("filter_label") or raw.get("name", ""))
        if not isinstance(self.monogram, str) or not 1 <= len(self.monogram) <= 3:
            raise ConfigError(f"{ctx}: 'monogram' must be 1-3 characters, got {self.monogram!r}")
        self.audio_url: str = raw.get("audio_url", "")
        self.title_strip_patterns: list[str] = raw.get("title_strip_patterns", [])
        self.committee_map: dict[str, str] = raw.get("committee_map", {})
        # Optional officials roster ("Name (Role)" strings) — authoritative
        # name spellings for summarization prompts and Whisper vocabulary
        # hints. Update after each spring election.
        self.officials: list[str] = raw.get("officials", [])
        if not isinstance(self.officials, list) or \
                not all(isinstance(o, str) for o in self.officials):
            raise ConfigError(f"{ctx}: 'officials' must be a list of strings")

        self.video: dict | None = raw.get("video")
        if self.video is not None:
            adapter = _require(self.video, "adapter", f"{ctx}.video")
            if adapter not in VIDEO_ADAPTERS:
                raise UnknownAdapterError(
                    f"{ctx}: unknown video adapter '{adapter}' "
                    f"(known: {sorted(VIDEO_ADAPTERS)})")
            _require(self.video, "channel_url", f"{ctx}.video")
            live_url = self.video.get("live_url")
            if live_url is not None and not (isinstance(live_url, str) and live_url.startswith("https://")):
                raise ConfigError(f"{ctx}.video: 'live_url' must be an https URL, got {live_url!r}")

        self.agendas: dict = _require(raw, "agendas", ctx)
        adapter = _require(self.agendas, "adapter", f"{ctx}.agendas")
        # Only the BoardBook matcher chooses between a meeting's live version
        # and its edited upload; anywhere else each would become a meeting.
        if self.video and self.video.get("live_url") and adapter != "boardbook":
            raise ConfigError(f"{ctx}.video: 'live_url' is only for a jurisdiction whose agendas "
                              f"adapter is 'boardbook', not '{adapter}'")
        if adapter not in AGENDA_ADAPTERS:
            raise UnknownAdapterError(
                f"{ctx}: unknown agendas adapter '{adapter}' "
                f"(known: {sorted(AGENDA_ADAPTERS)})")
        # Per-adapter required fields — fail at load, not mid-scrape.
        if adapter in ("civicclerk", "agendacenter"):
            unrecorded = self.agendas.get("unrecorded", [])
            if not isinstance(unrecorded, list) or not all(isinstance(n, str) and n.strip() for n in unrecorded):
                raise ConfigError(f"{ctx}.agendas.unrecorded must be a list of the names the board's own site "
                                  "files those bodies under")
        elif "unrecorded" in self.agendas:
            raise ConfigError(f"{ctx}.agendas.unrecorded is for a civicclerk or agendacenter board")
        if "unrecorded_meetings" in self.agendas:
            entered = self.agendas["unrecorded_meetings"]
            ok = adapter == "agendacenter" and isinstance(entered, list) and all(
                isinstance(e, dict) and set(e) <= {"body", "date", "name"}
                and isinstance(e.get("body"), str) and e["body"].strip()
                and isinstance(e.get("date"), str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", e["date"])
                and isinstance(e.get("name", "x"), str) and e.get("name", "x").strip()
                for e in entered)
            if ok:
                try:
                    for e in entered:
                        date.fromisoformat(e["date"])
                except ValueError:
                    ok = False
            if not ok:
                raise ConfigError(f"{ctx}.agendas.unrecorded_meetings (agendacenter only) must be a list of "
                                  "{body: the page's heading, date: YYYY-MM-DD, name?: what to call it}")
        own = self.agendas.get("own_channels", {})
        if own and (adapter != "agendacenter" or not isinstance(own, dict) or not all(
                isinstance(k, str) and k.strip() and isinstance(v, str) and v.startswith("https://")
                for k, v in own.items())):
            raise ConfigError(f"{ctx}.agendas.own_channels (agendacenter only) must map a body's heading to "
                              "the https address of its own video channel")
        if "unrecorded_after_days" in self.agendas:
            wait = self.agendas["unrecorded_after_days"]
            if adapter != "civicclerk" or self.video is None:
                raise ConfigError(f"{ctx}.agendas.unrecorded_after_days is for a civicclerk board with a video channel")
            if isinstance(wait, bool) or not isinstance(wait, int) or wait < 1:
                raise ConfigError(f"{ctx}.agendas.unrecorded_after_days must be a positive whole number of days")
        if adapter == "civicclerk":
            _require(self.agendas, "api_base", f"{ctx}.agendas")
            _require(self.agendas, "portal", f"{ctx}.agendas")
        elif adapter in ("legistar", "primegov"):
            _require(self.agendas, "client", f"{ctx}.agendas")
        elif adapter in ("diligent", "iqm2", "townweb"):
            _require(self.agendas, "base", f"{ctx}.agendas")
            _require(self.agendas, "portal", f"{ctx}.agendas")
        elif adapter == "intake":
            _require(self.agendas, "portal", f"{ctx}.agendas")
            folder = _require(self.agendas, "folder", f"{ctx}.agendas")
            parts = str(folder).replace("\\", "/").split("/")
            if not isinstance(folder, str) or folder.startswith("/") or ":" in folder or ".." in parts:
                raise ConfigError(f"{ctx}.agendas.folder must be a folder inside the repo, like "
                                  f"\"intake/{self.key}\"; got {folder!r}")
            if self.agendas.get("fetch_from"):
                raise ConfigError(f"{ctx}.agendas: an intake folder is read from the repo; it takes no fetch_from")
        elif adapter == "heygov":
            _require(self.agendas, "site", f"{ctx}.agendas")
            _require(self.agendas, "portal", f"{ctx}.agendas")
        elif adapter == "revize":
            _require(self.agendas, "portal", f"{ctx}.agendas")
            pages = _require(self.agendas, "pages", f"{ctx}.agendas")
            if not isinstance(pages, list) or not pages or not all(
                    isinstance(p, dict) and p.get("body") and p.get("url") for p in pages):
                raise ConfigError(
                    f"{ctx}.agendas.pages must be a non-empty list of {{body, url}} entries")
            if not isinstance(self.agendas.get("packet_memos", False), bool):
                raise ConfigError(f"{ctx}.agendas.packet_memos must be true or false")
            pm = self.agendas.get("packet_minutes", False)
            bodies = {p["body"] for p in pages}
            if not (isinstance(pm, bool) or (isinstance(pm, list) and pm and all(b in bodies for b in pm))):
                raise ConfigError(f"{ctx}.agendas.packet_minutes must be true, false, or a list of bodies "
                                  f"named in pages")
        elif adapter == "boardbook":
            _require(self.agendas, "base", f"{ctx}.agendas")
            _require(self.agendas, "org_id", f"{ctx}.agendas")
            _require(self.agendas, "label", f"{ctx}.agendas")
        elif adapter == "agendacenter":
            _require(self.agendas, "base", f"{ctx}.agendas")
        elif adapter == "municode":
            _require(self.agendas, "base", f"{ctx}.agendas")
            _require(self.agendas, "blob_base", f"{ctx}.agendas")
            _require(self.agendas, "id_prefix", f"{ctx}.agendas")
        elif adapter == "rule_schedule":
            _validate_rules(_require(self.agendas, "rules", f"{ctx}.agendas"),
                            f"{ctx}.agendas.rules")
        # The board's published schedule, entered by hand from its calendar.
        if "dates" in self.agendas:
            if adapter != "rule_schedule":
                raise ConfigError(f"{ctx}.agendas.dates is only read on a rule_schedule "
                                  f"board, not '{adapter}'")
            _validate_dates(self.agendas["dates"], f"{ctx}.agendas.dates")
        # "residential": the site refuses cloud servers, so the operator's
        # machine fetches its documents (engine.fetch_portals) and CI reads
        # them from portal_cache/. Only for portal-first boards without a
        # vote API, which is every board that has needed it.
        fetch_from = self.agendas.get("fetch_from")
        if fetch_from is not None and (
                fetch_from != "residential" or adapter not in PORTAL_ADAPTERS - VOTE_ADAPTERS
                or self.video is not None):
            raise ConfigError(
                f"{ctx}.agendas.fetch_from must be \"residential\", on a portal adapter "
                f"without vote records and with video: null; got {fetch_from!r} on '{adapter}'")
        if "fallback_rules" in self.agendas:
            _validate_rules(self.agendas["fallback_rules"], f"{ctx}.agendas.fallback_rules")

        # Days a meeting here normally stays agenda-only before its recording,
        # audio, minutes or votes arrive; engine.overdue flags anything later.
        lag = raw.get("expected_lag_days", DEFAULT_EXPECTED_LAG_DAYS)
        if isinstance(lag, bool) or not isinstance(lag, int) or lag < 1:
            raise ConfigError(
                f"{ctx}: 'expected_lag_days' must be a positive integer, got {lag!r}")
        self.expected_lag_days: int = lag
        # A body here that keeps a different pace (one whose summaries come
        # from minutes posted weeks later, on a board that otherwise posts
        # audio in days): {words in the meeting's name: days}.
        by_body = raw.get("lag_days_by_body", {})
        if not isinstance(by_body, dict) or not all(
                isinstance(k, str) and k.strip() and isinstance(v, int) and not isinstance(v, bool) and v >= 1
                for k, v in by_body.items()):
            raise ConfigError(f"{ctx}: 'lag_days_by_body' must map words in a meeting's name to a "
                              f"positive whole number of days, got {by_body!r}")
        self.lag_days_by_body: dict[str, int] = {k.strip().casefold(): v for k, v in by_body.items()}

    def lag_for(self, title: str) -> int:
        """Days a meeting of this name normally stays agenda-only: the
        longest `lag_days_by_body` wait whose words its name has, else
        `expected_lag_days`."""
        name = (title or "").casefold()
        waits = [days for words, days in self.lag_days_by_body.items() if words in name]
        return max(waits) if waits else self.expected_lag_days

    @property
    def video_adapter(self) -> str | None:
        return self.video["adapter"] if self.video else None

    @property
    def agendas_adapter(self) -> str:
        return self.agendas["adapter"]



def _validate_analytics(block) -> None:
    """analytics: {host_origin?, plausible_domain?}. host_origin is the
    newsroom page's origin and nothing more ("https://example.com"): the
    frontend hands reader events to a page at exactly that origin."""
    if not isinstance(block, dict):
        raise ConfigError("analytics must be an object")
    unknown = set(block) - {"host_origin", "plausible_domain"}
    if unknown:
        raise ConfigError(f"analytics has unknown field(s): {', '.join(sorted(unknown))}")
    origin = block.get("host_origin")
    if origin is not None and not (isinstance(origin, str)
                                   and re.fullmatch(r"https://[a-z0-9.-]+(:\d+)?", origin)):
        raise ConfigError("analytics.host_origin must be an origin like "
                          f"\"https://example.com\" (https, no path or trailing slash), got {origin!r}")
    domain = block.get("plausible_domain")
    if domain is not None and not (isinstance(domain, str) and domain.strip()):
        raise ConfigError("analytics.plausible_domain must be a non-empty string")

class InstanceConfig:
    """Validated instance.json."""

    def __init__(self, raw: dict, path: Path):
        self.path = path
        inst = _require(raw, "instance", "top level")
        self.name: str = _require(inst, "name", "instance")
        self.newsroom: str = _require(inst, "newsroom", "instance")
        self.newsroom_url: str = _require(inst, "newsroom_url", "instance")
        self.region: str = _require(inst, "region", "instance")
        self.timezone: str = _require(inst, "timezone", "instance")
        self.max_meetings: int = int(_require(inst, "max_meetings", "instance"))
        self.date_cutoff: str = inst.get("date_cutoff", "")
        self.skip_ids: frozenset[str] = frozenset(inst.get("skip_ids", []))
        # Where the tracker is embedded/published for readers (links in the
        # ics feed, roundup, and static pages point here). Optional; modules
        # fall back to newsroom_url.
        self.tracker_page_url: str = inst.get("tracker_page_url", "")
        # Suffix of every calendar-feed UID ("<hash>@<domain>"). Subscribers'
        # calendars key events on the UID, so changing this on a live feed
        # duplicates every event they hold.
        self.ics_uid_domain: str = inst.get("ics_uid_domain", "gavel")
        if not isinstance(self.ics_uid_domain, str) or \
                not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", self.ics_uid_domain):
            raise ConfigError(
                "instance.ics_uid_domain must be letters, digits, dots and hyphens "
                f"(e.g. 'gavel'), got {self.ics_uid_domain!r}")
        # The calendar feed's display name and description, as subscribers'
        # calendar apps show them. Optional; default to the instance name and
        # a description built from the jurisdictions.
        self.calendar_name: str = inst.get("calendar_name", "")
        self.calendar_description: str = inst.get("calendar_description", "")
        for field in ("calendar_name", "calendar_description"):
            if not isinstance(getattr(self, field), str):
                raise ConfigError(f"instance.{field} must be a string")
        # Where readers send correction requests. Optional: with none, static
        # pages and the frontend show no "Request a correction" link.
        self.corrections_email: str = inst.get("corrections_email", "")
        if not isinstance(self.corrections_email, str) or (
                self.corrections_email
                and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", self.corrections_email)):
            raise ConfigError(
                "instance.corrections_email must be an email address, "
                f"got {self.corrections_email!r}")
        # A funder's or sponsor's credit, shown under the tracker's coverage
        # note: {"text": "...", "url"?: "https://..."}. Optional; with none,
        # nothing is shown. The wording is the funder's to approve, so it is
        # config and never a default.
        self.credit_line: dict = inst.get("credit_line", {})
        if not isinstance(self.credit_line, dict):
            raise ConfigError("instance.credit_line must be an object with 'text' and optional 'url'")
        if self.credit_line:
            text, url = self.credit_line.get("text"), self.credit_line.get("url", "")
            if not isinstance(text, str) or not text.strip():
                raise ConfigError("instance.credit_line.text must be a non-empty string")
            if not isinstance(url, str) or (url and not re.fullmatch(r"https?://\S+", url)):
                raise ConfigError(f"instance.credit_line.url must be an http(s) address, got {url!r}")

        # What a person at the newsroom reads, and when, in the newsroom's own
        # words ("The publisher reads every summary within a day of its
        # posting."). Shown on the "How this works" page. Optional: only the
        # newsroom knows its practice, so the page says nothing about review
        # before publication unless this is set.
        self.review_note: str = inst.get("review_note", "")
        if "review_note" in inst and (not isinstance(self.review_note, str) or not self.review_note.strip()):
            raise ConfigError("instance.review_note must be a non-empty string when given")

        self.theme: dict = _require(raw, "theme", "top level")
        self.committee_styles: dict = raw.get("committee_styles", {})
        # Optional feature blocks. seo.pages_base_url enables static meeting
        # pages; seo.noindex=true adds robots/meta noindex (parity-soak
        # deployments must not compete with production for search ranking).
        self.seo: dict = raw.get("seo", {})
        self.analytics: dict = raw.get("analytics", {})
        _validate_analytics(self.analytics)
        # Optional hand-off to a companion repo that drafts video reels from
        # newly transcribed meetings (engine.reels): {repo: "owner/name",
        # bodies: regex a meeting's title must match}. Absent = no hand-off.
        self.reels: dict = raw.get("reels", {})
        if not isinstance(self.reels, dict):
            raise ConfigError("instance.json: 'reels' must be an object")
        if self.reels:
            repo = self.reels.get("repo", "")
            if not isinstance(repo, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
                raise ConfigError(f"instance.json: reels.repo must be 'owner/name', got {repo!r}")
            try:
                re.compile(self.reels.get("bodies", ""))
            except (re.error, TypeError) as e:
                raise ConfigError(f"instance.json: reels.bodies is not a valid pattern: {e}") from e
        # Optional: municipality and state names that may trail a street
        # address (", Springfield, IL"). engine.scrub removes one along with a
        # resident's address; with none listed, only the address itself goes.
        self.place_names: list[str] = raw.get("place_names", [])
        if not isinstance(self.place_names, list) or \
                not all(isinstance(p, str) and p.strip() for p in self.place_names):
            raise ConfigError("instance.json: 'place_names' must be a list of non-empty strings")
        # Optional: the newsroom's fixed list of issues. Every summary and
        # agenda preview is filed under up to three of them (`issues` on the
        # record), which is what alerts "by issue" subscribe to. The free-form
        # `topics` tags are not it: they almost never repeat. Absent = no
        # issues asked for.
        self.issues: list[dict] = raw.get("issues", [])
        if not isinstance(self.issues, list):
            raise ConfigError("instance.json: 'issues' must be a list")
        for i, issue in enumerate(self.issues):
            ictx = f"instance.json: issues[{i}]"
            if not isinstance(issue, dict):
                raise ConfigError(f"{ictx} must be an object")
            key = _require(issue, "key", ictx)
            if not isinstance(key, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", key):
                raise ConfigError(f"{ictx}: 'key' must be lowercase letters, digits and "
                                  f"underscores, got {key!r}")
            for field in ("label", "about"):
                value = _require(issue, field, ictx) if field == "label" else issue.get(field, "")
                if not isinstance(value, str) or (field == "label" and not value.strip()):
                    raise ConfigError(f"{ictx}: '{field}' must be "
                                      f"{'a non-empty string' if field == 'label' else 'a string'}")
        issue_keys = [i["key"] for i in self.issues]
        if len(issue_keys) != len(set(issue_keys)):
            raise ConfigError(f"instance.json: duplicate issue keys in {issue_keys}")

        jur_raw = _require(raw, "jurisdictions", "top level")
        if not isinstance(jur_raw, list) or not jur_raw:
            raise ConfigError("instance.json: 'jurisdictions' must be a non-empty list")
        self.jurisdictions: list[Jurisdiction] = [Jurisdiction(j) for j in jur_raw]
        keys = [j.key for j in self.jurisdictions]
        if len(keys) != len(set(keys)):
            raise ConfigError(f"instance.json: duplicate jurisdiction keys in {keys}")
        self.by_key: dict[str, Jurisdiction] = {j.key: j for j in self.jurisdictions}

        # Optional: the email service the alert email is handed to
        # (engine.alert_send). `lists` maps what a subscriber can tick
        # ("board:<key>", "issue:<key>") to the id of that service's segment of
        # the people who ticked it. No key or address of a subscriber belongs
        # here: the service's key is a repo secret.
        self.alerts: dict = raw.get("alerts", {})
        if not isinstance(self.alerts, dict):
            raise ConfigError("instance.json: 'alerts' must be an object")
        if self.alerts:
            if self.alerts.get("service") != "brevo":
                raise ConfigError(f"instance.json: alerts.service must be 'brevo', got {self.alerts.get('service')!r}")
            for field in ("sender_name", "postal_address"):
                if not isinstance(self.alerts.get(field), str) or not self.alerts[field].strip():
                    raise ConfigError(f"instance.json: alerts.{field} must be a non-empty string")
            for field in ("sender_email", "reply_to"):
                value = self.alerts.get(field, "" if field == "sender_email" else None)
                if value is not None and not (isinstance(value, str)
                                              and re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value)):
                    raise ConfigError(f"instance.json: alerts.{field} must be an email address, got {value!r}")
            hour = self.alerts.get("send_hour", 6)
            if isinstance(hour, bool) or not isinstance(hour, int) or not 0 <= hour <= 23:
                raise ConfigError(f"instance.json: alerts.send_hour must be a whole hour from 0 to 23, got {hour!r}")
            segments = self.alerts.get("segments")
            if not isinstance(segments, dict) or not segments:
                raise ConfigError("instance.json: alerts.segments must map 'board:<key>' / 'issue:<key>' to "
                                  "segment ids (python -m engine.alert_setup prints the block)")
            known = {f"board:{k}" for k in keys} | {f"issue:{k}" for k in issue_keys}
            for name, segment_id in segments.items():
                if name not in known:
                    raise ConfigError(f"instance.json: alerts.segments has {name!r}, which is not a board or an "
                                      "issue in this file")
                if isinstance(segment_id, bool) or not isinstance(segment_id, int) or segment_id < 1:
                    raise ConfigError(f"instance.json: alerts.segments[{name!r}] must be a segment id (a positive "
                                      f"whole number), got {segment_id!r}")
            form = self.alerts.get("update_form")
            if form is not None and not (isinstance(form, str) and re.fullmatch(r"[0-9a-f]{24}", form)):
                raise ConfigError("instance.json: alerts.update_form must be the 24-character id of the Brevo "
                                  f"form a subscriber changes their choices on, got {form!r}")
            signup = self.alerts.get("signup_url")
            if signup is not None and not (isinstance(signup, str) and re.fullmatch(r"https://\S+", signup)):
                raise ConfigError(f"instance.json: alerts.signup_url must be an https address, got {signup!r}")

    @property
    def hidden_keys(self) -> frozenset[str]:
        """Jurisdictions tracked but not published to readers."""
        return frozenset(j.key for j in self.jurisdictions if j.hidden)

    def jurisdiction(self, key: str) -> Jurisdiction:
        if key not in self.by_key:
            raise ConfigError(
                f"unknown jurisdiction '{key}' (known: {sorted(self.by_key)})")
        return self.by_key[key]


def load_instance(path: Path | None = None) -> InstanceConfig:
    """Load and validate instance.json. Any problem is a named ConfigError."""
    path = path or INSTANCE_JSON
    if not path.exists():
        raise ConfigError(f"instance.json not found at {path.resolve()}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ConfigError(f"instance.json is not valid JSON: {e}") from e
    cfg = InstanceConfig(raw, path)
    logger.info("Loaded instance '%s' (%d jurisdictions) from %s",
                cfg.name, len(cfg.jurisdictions), path)
    return cfg
