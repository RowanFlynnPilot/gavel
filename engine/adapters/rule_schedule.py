"""rule_schedule adapter — nth-weekday recurring meeting projection.

Rules come from instance.json as
    {"name": ..., "weekday": 0-6 (0=Mon), "nth": 1-5, "time": "5:00 PM",
     "url": optional link target}
Used directly for jurisdictions whose agendas adapter is rule_schedule
and as the fallback_rules projection for scrape-based adapters (AgendaCenter,
BoardBook). BoardBook drops a projection that a posted meeting on the same
date already covers (covered_by_posted).

A rule_schedule jurisdiction may also carry `dates`: the board's published
schedule, entered by hand from its own calendar, for a board whose meetings
follow no nth-weekday rule and whose site the tracker cannot read (Marathon
County: its committees meet in the week of the month's first Thursday, which
is sometimes the last days of the month before).
    {"name": ..., "time": "3:00 PM", "days": ["2027-01-05", ...], "url": optional}
"""

from __future__ import annotations

import re
from calendar import monthrange
from datetime import date, datetime, timedelta


def clock(time: str) -> datetime:
    """A meeting time as something that sorts by the clock ("9:00 AM" before
    "3:00 PM", which the strings do not). No time sorts first."""
    return datetime.strptime(time, "%I:%M %p") if time else datetime.min


def nth_weekday(year: int, month: int, weekday: int, n: int) -> date | None:
    """Return the nth occurrence of weekday (0=Mon) in the given month."""
    first = date(year, month, 1)
    first_match = first + timedelta(days=(weekday - first.weekday()) % 7)
    result = first_match + timedelta(weeks=n - 1)
    return result if result.month == month else None


def last_weekday(year: int, month: int, weekday: int) -> date:
    """Return the last occurrence of weekday in the given month."""
    last = date(year, month, monthrange(year, month)[1])
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def months_between(start: date, end: date) -> list[tuple[int, int]]:
    d = start.replace(day=1)
    seen = set()
    while d <= end:
        seen.add((d.year, d.month))
        if d.month == 12:
            d = d.replace(year=d.year + 1, month=1)
        else:
            d = d.replace(month=d.month + 1)
    return sorted(seen)


_NAME_FILLER = {"meeting", "board", "school", "of", "the", "and", "a"}


def name_tokens(name: str) -> set[str]:
    """The words that identify a meeting, without the filler every name shares."""
    return {w for w in re.findall(r"[a-z]+", name.lower()) if w not in _NAME_FILLER}


def covered_by_posted(projected: dict, posted: list[dict]) -> bool:
    """True when a posted meeting on the same date covers a rule projection
    under different wording: the portal's "Regular Meeting" or "Regular School
    Board Meeting Including a Public Hearing" is the rule's "Regular School
    Board Meeting", not a second meeting that day."""
    want = name_tokens(projected["name"])
    return any(p["date"] == projected["date"] and want <= name_tokens(p["name"])
               for p in posted)


def listed_days(dates: list[dict], start: date, end: date) -> list[tuple[date, dict]]:
    """Every (day, entry) of a published schedule that falls in [start, end],
    oldest first. `dates` is the agendas block's list of
    {name, time, days: ["YYYY-MM-DD", ...], url?}."""
    out = []
    for entry in dates:
        for iso in entry["days"]:
            day = date.fromisoformat(iso)
            if start <= day <= end:
                out.append((day, entry))
    return sorted(out, key=lambda x: (x[0], x[1]["name"]))


def listed(dates: list[dict], jurisdiction_key: str, days_ahead: int,
           default_url: str = "") -> list[dict]:
    """The meetings a board's published schedule puts in the window, as
    normalized upcoming records. Unlike a rule these are the board's own
    dates, entered by hand from its calendar: nothing is projected."""
    today = date.today()
    rows = [{"date": day.isoformat(), "time": entry["time"], "name": entry["name"],
             "url": entry.get("url") or default_url, "source": jurisdiction_key}
            for day, entry in listed_days(dates, today, today + timedelta(days=days_ahead))]
    return sorted(rows, key=lambda r: (r["date"], clock(r["time"]), r["name"]))


def project(rules: list[dict], jurisdiction_key: str, days_ahead: int,
            default_url: str = "") -> list[dict]:
    """Project rule-based upcoming meetings over the window. Returns
    normalized upcoming records: {date, time, name, url, source}."""
    today = date.today()
    end_date = today + timedelta(days=days_ahead)
    results = []
    for yr, mo in months_between(today, end_date):
        for rule in rules:
            meeting_date = nth_weekday(yr, mo, rule["weekday"], rule["nth"])
            if meeting_date is None or not (today <= meeting_date <= end_date):
                continue
            results.append({
                "date": meeting_date.isoformat(),
                "time": rule["time"],
                "name": rule["name"],
                "url": rule.get("url") or default_url,
                "source": jurisdiction_key,
            })
    return sorted(results, key=lambda x: (x["date"], x["time"]))
