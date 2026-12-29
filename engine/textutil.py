"""Small text helpers shared by adapters and publish."""

from __future__ import annotations

import html
import re

_TAG = re.compile(r"<[^>]+>")


def plain(text) -> str:
    """Text as a reader should see it: markup removed, entities decoded,
    whitespace collapsed. Meeting portals let clerks paste formatted text into
    an agenda item's name, so a name can arrive as
    '<span style="background-color: ...">Resolution ...</span>'."""
    if not isinstance(text, str):
        return ""
    return " ".join(html.unescape(_TAG.sub(" ", text)).split())


_CALLED_OFF = re.compile(r"has\s+been\s+cancel+ed|cancel+ation\s+notice|meeting\s+cancel+ed", re.I)
_QUORUM_ONLY = re.compile(r"notice\s+of\s+(?:a\s+)?(?:possible\s+)?quorum", re.I)
# "five or more board members may be attending ... will not convene nor conduct any board business"
_MAY_ATTEND = re.compile(r"members?\s+may\s+(?:be\s+)?(?:attend(?:ing)?|present)\b.{0,300}?"
                         r"\b(?:will\s+not|not)\s+(?:convene|conduct|take\s+(?:any\s+)?action)", re.I)


PACKET_NOTE = ("[Pages from the meeting's packet follow: staff memos and supporting papers written before the "
               "meeting. Use them to say what an item is about, what staff recommend and what it would cost. "
               "They are not decisions: nothing in them says what the board did.]")

DRAFT_MINUTES_NOTE = "[These are draft minutes"


def draft_minutes_note(packet_of: str) -> str:
    """The line that leads draft minutes taken from a later meeting's packet.
    The summarizing prompt reads it, and `is_draft_minutes` knows it."""
    return (f"{DRAFT_MINUTES_NOTE}, taken from the packet of the board's {packet_of} meeting, where they "
            "were up for approval. The board had not yet accepted them, and it may correct them.]")


def is_draft_minutes(text) -> bool:
    return bool(text) and DRAFT_MINUTES_NOTE in text

_STUDENT_HEARING = re.compile(r"\bexpulsion\b", re.I)


def student_hearing(name) -> bool:
    """A student expulsion hearing, by the meeting's own name. It is a closed
    session about one student: the tracker makes no card for it, lists it
    under no upcoming meetings and writes no preview (Rowan, Dec. 24, 2026).
    A regular meeting whose agenda has an expulsion item is not one."""
    return bool(_STUDENT_HEARING.search(str(name or "")))


def notice_kind(text) -> str | None:
    """What a posted "agenda" is when it is not one: "cancelled" for a notice
    that the meeting is called off, "quorum" for a notice that members may be
    in one place with no business done, None for an agenda. Some boards post
    all three in the same list with nothing in the listing to tell them
    apart, so the document's own heading decides: only its opening is read,
    since a real agenda can list "Cancellation of the Dec. 28 meeting" as an
    item further down or note that a quorum of another body may attend."""
    head = " ".join(text.split())[:500] if isinstance(text, str) else ""
    if _CALLED_OFF.search(head):
        return "cancelled"
    if _QUORUM_ONLY.search(head[:300]) or _MAY_ATTEND.search(head):
        return "quorum"
    return None


def plain_items(items):
    """A portal's agenda items (name, desc, votes' motions, children) with
    every text run through plain(). Returns new objects; safe to run twice."""
    out = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        out.append({
            **it,
            "name": plain(it.get("name")),
            "desc": plain(it.get("desc")),
            "votes": [{**v, "motion": plain(v.get("motion"))} if isinstance(v, dict) else v
                      for v in it.get("votes") or []],
            "children": plain_items(it.get("children")),
        })
    return out
