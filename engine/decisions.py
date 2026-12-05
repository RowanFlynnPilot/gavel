"""Decisions a summary states that its own record of votes does not hold.

    python -m engine.decisions              # the displayed list
    python -m engine.decisions --days 7     # meetings held in the last week
    python -m engine.decisions --json

The costliest error a meeting summary can make is the confident one: "the
council approved funding" where the council only discussed it. An AI
newsletter in Concord, N.H. did exactly that in 2024. A program cannot know
what a board decided, but it can hold a summary to its own evidence:

  - a summary written from an agenda, before the meeting, has no outcomes, so
    a sentence in it saying something was approved, denied or tabled is wrong
    on its face;
  - a summary written from a recording or minutes lists the votes it found
    (`votes`, and the portal's `civicItems` where there are any). A sentence
    of its overview saying something was approved, with no listed vote about
    the same thing, is a claim with nothing under it. Either the vote list is
    short or the sentence says more than happened.

Both go to a person: the reporter tip sheet lists them under "Check before
quoting". Nothing is changed or re-summarized here, and no call is made. The
match is by shared words and is deliberately lenient (a listed vote sharing
two content words, or the same tally, clears a sentence), so what is flagged
is worth a look and what is not flagged is not thereby verified.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, datetime, timedelta

from .config import MEETINGS_JSON, load_instance, utf8_console

# Past-tense verbs that report an outcome.
DECIDED = re.compile(r"\b(approved|adopted|passed|denied|rejected|awarded|tabled|voted)\b", re.I)
# Wording that makes such a verb something other than a report of this
# meeting's outcome: an earlier decision, a future one, a condition, a negation.
NOT_THIS_MEETING = re.compile(
    r"\b(previously|already|earlier|formerly|last (?:month|week|year|spring|summer|fall|winter)|in (?:19|20)\d\d"
    r"|will|would|could|may|might|must|should|to be|whether|if|once|until|before it|asked to|urg\w+"
    r"|no \w+(?: \w+)? (?:was|were)|not|never|without)\b", re.I)
# Routine business is voted on in a block and is not worth a line in `votes`.
ROUTINE = re.compile(r"\b(minutes|consent agenda|routine|bills|vouchers|claims|agenda as presented|adjourn\w*)\b", re.I)
# "approved two items", "passed all three resolutions": a count, with nothing named to check.
COUNT_ONLY = re.compile(r"\b(?:approved|adopted|passed|denied|rejected|tabled)\s+(?:all\s+)?(?:of\s+)?(?:the\s+)?"
                        r"(?:\w+\s+){0,2}(?:items?|measures?|resolutions?|motions?|actions?)\b", re.I)

_STOP = set("""the a an of to and for in on at by with from its their this that these those was were be been
being as is are it they them which who whom whose also after before during over under into than then
vote voted votes voting approved approval approve adopted adoption adopt passed pass denied rejected awarded
award tabled motion motions board council committee commission meeting members member unanimously unanimous
several various number item items staff proposed proposal request requests resolution ordinance two three
four five six seven eight nine""".split())


def _words(text: str) -> set[str]:
    out = set()
    for w in re.findall(r"[a-z0-9][a-z0-9'-]{2,}", (text or "").lower()):
        w = w.strip("'-")
        if w.endswith("ies") and len(w) > 5:
            w = w[:-3] + "y"
        elif w.endswith("s") and not w.endswith("ss") and len(w) > 4:
            w = w[:-1]
        if len(w) >= 4 and w not in _STOP or w.isdigit() and len(w) >= 3:
            out.add(w)
    return out


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", text or "") if s.strip()]


_TALLY = re.compile(r"\b(\d{1,2})\s*(?:-|\u2013|to)\s*(\d{1,2})\b")


def _tallies(text: str) -> set[tuple[str, str]]:
    return set(_TALLY.findall(text or ""))


def _vote_texts(m: dict) -> list[str]:
    texts = [f"{v.get('item') or ''} {v.get('motion') or ''}"
             for v in m.get("votes") or [] if isinstance(v, dict)]
    for item in m.get("civicItems") or []:
        if isinstance(item, dict) and item.get("votes"):
            texts.append(f"{item.get('name') or ''} {item.get('description') or ''}")
    return texts


def is_agenda_only(m: dict) -> bool:
    """A published record's flag, or a sidecar's `_source`."""
    if "isAgendaOnly" in m:
        return bool(m["isAgendaOnly"])
    return m.get("_source") in ("agenda", "boardbook_agenda")


def unsupported(m: dict) -> list[dict]:
    """[{sentence, why}] for a meeting record or a summary sidecar: sentences of
    the overview that report a decision the summary has no vote for.
    `why` is "agenda" (written before the meeting) or "no_vote"."""
    out = []
    agenda = is_agenda_only(m)
    votes = [] if agenda else [_words(t) for t in _vote_texts(m)]
    counted = set() if agenda else {t for v in m.get("votes") or [] if isinstance(v, dict)
                                    for t in _tallies(str(v.get("tally") or ""))}
    for s in _sentences(m.get("overview") or ""):
        if not DECIDED.search(s) or NOT_THIS_MEETING.search(s):
            continue
        if agenda:
            out.append({"sentence": s, "why": "agenda"})
            continue
        if ROUTINE.search(s) or COUNT_ONLY.search(s):
            continue
        said = _words(s)
        if len(said) < 2:
            continue                    # "approved two items": nothing to hold it to
        if _tallies(s) & counted:
            continue                    # "the budget passed 5-0", and a 5-0 vote is listed
        need = 1 if len(said) <= 3 else 2
        if not any(len(said & v) >= min(need, len(v)) for v in votes if v):
            out.append({"sentence": s, "why": "no_vote"})
    return out


def _held(m: dict) -> date | None:
    try:
        return datetime.strptime(m.get("date", ""), "%B %d, %Y").date()
    except ValueError:
        return None


def report(meetings: list[dict], *, days: int | None = None, today: date | None = None) -> list[dict]:
    """[{id, source, title, date, claims}] for meetings with any, newest first."""
    today = today or date.today()
    out = []
    for m in meetings:
        if not isinstance(m, dict):
            continue
        if days is not None:
            held = _held(m)
            if held is None or not (today - timedelta(days=days) <= held <= today):
                continue
        claims = unsupported(m)
        if claims:
            out.append({"id": m.get("id", ""), "source": m.get("source", ""), "title": m.get("title", ""),
                        "date": m.get("date", ""), "claims": claims})
    return out


def main() -> int:
    utf8_console()
    ap = argparse.ArgumentParser(description="List decisions a summary states without a vote to show for them.")
    ap.add_argument("--days", type=int, help="only meetings held in the last N days")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    cfg = load_instance()
    meetings = json.loads(MEETINGS_JSON.read_text(encoding="utf-8")) if MEETINGS_JSON.exists() else []
    hidden = set(cfg.hidden_keys)
    rows = report([m for m in meetings if isinstance(m, dict) and m.get("source") not in hidden], days=args.days)
    if args.json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
        return 0
    for r in rows:
        print(f"\n{r['date']}  [{r['source']}] {r['title']}  ({r['id']})")
        for c in r["claims"]:
            why = "written from the agenda, before the meeting" if c["why"] == "agenda" else "no listed vote matches"
            print(f"   - {c['sentence']}\n     ({why})")
    print(f"\n[decisions]  {sum(len(r['claims']) for r in rows)} sentence(s) in {len(rows)} meeting(s) "
          f"state a decision the summary has no vote for")
    return 0


if __name__ == "__main__":
    sys.exit(main())
