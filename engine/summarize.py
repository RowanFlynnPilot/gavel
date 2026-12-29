"""Claude summarization: transcript, agenda, agenda+votes, BoardBook, minutes.

Prompts are ported verbatim from marathon-meetings, parameterized by the
instance's region and newsroom (instance.json) instead of hardcoded Wausau
strings. All calls flow through engine.claude.call_claude, which records
token usage in the cost ledger.

Model tiering (binding, cost-driven):
  CLAUDE_MODEL         transcript + minutes summaries (real outcomes)
  CLAUDE_MODEL_AGENDA  agenda-only / BoardBook summaries (scheduled language)
"""

from __future__ import annotations

import logging
import re
from datetime import datetime

from . import vote_announcements
from .claude import call_claude, parse_summary_json
from .config import CLAUDE_MODEL, CLAUDE_MODEL_AGENDA, MAX_TRANSCRIPT_CHARS
from .pdftext import was_scanned
from .textutil import PACKET_NOTE, is_draft_minutes
from .transcripts import MARK_EVERY_MIN, mark_seconds

logger = logging.getLogger(__name__)

# Output cap for transcript and minutes summaries. At 4,096 three summaries of
# the reference instance's long meetings were cut off mid-JSON; whole-transcript
# summaries list more votes and run longer still.
RECORD_MAX_TOKENS = 8192


# How summaries treat private residents: officials are named; a resident only
# when the record is clear, never with a home address; students never. Shared
# by the transcript and minutes prompts; engine.scrub is the backstop for the
# address rule and cleans anything published before it.
RESIDENT_PRIVACY_RULES = """Privacy rules for private residents (these override "be specific"):
- Elected officials, government staff, and people appearing in a professional role (consultants, applicants' representatives, presenters) are named normally.
- A resident who speaks at public comment or is mentioned as a private individual is named ONLY when the source states the name clearly. If the name or its spelling is uncertain in any way, write "a resident" (or "a second resident") and never guess, never write [inaudible] next to a name.
- NEVER give a private person's home address, house number, street of residence, or say where they live ("of 123 Elm St", "who lives on Elm Street"). Say "a resident" or "a nearby resident" instead. A property address that is itself the subject of an agenda item (a rezoning, permit, or sale at that address) may be given.
- When a private person's own property is the subject of an item (their appeal, permit, variance or rezoning at that address), give the address and NOT the person's name: write "the property owner" or "the applicant". A name next to that address tells readers where the person lives. A business, a developer or a landlord acting as one is named normally.
- NEVER name a student or any minor; write "a student".
- NEVER connect a named private person to a health or medical condition; describe the point without the name."""


# Plain language. Summaries written before this rule read at a college level
# (a median Flesch-Kincaid grade of 13 to 15 across the reference instance);
# news writing aims near grade 9. In every prompt, and in the agenda preview.
PLAIN_LANGUAGE_RULES = """Write for a neighbor, not an insider. This governs every sentence you write:
- Short sentences: one idea each, 20 words at most. One vote or decision per sentence. No semicolons. A sentence that needs a second comma is two sentences.
- Everyday words: "pay for" not "appropriate funds for"; "approved" not "adopted a resolution authorizing"; "rules" not "ordinance provisions"; "about" not "regarding".
- The first time a government term or acronym comes up (TIF district, CIP, RFP, conditional use permit, consent agenda, closed session, levy), say in a few plain words what it is. Never leave an acronym unexplained.
- Use active sentences that name who acts: "The board voted 5-2 to raise water rates" (or "is scheduled to vote on"), not "A rate increase was approved".
- Say what changes for residents when the source gives it: the cost, the date, the place.
- Plain is not vague. Keep every name, number, date, dollar amount and vote count exactly as the source gives it, and keep the official names of boards, projects and agenda items.
- Before you answer, reread what you wrote and split every sentence longer than 20 words."""


def member_vote_rules(source: str) -> str:
    """Rules for the votes[].no / votes[].abstain and attendance fields.
    `source` is "transcript" or "minutes". A wrong name on a no vote is the
    worst error these summaries can make about an official, so a name is
    recorded only when the record itself says how that member voted."""
    says = "the transcript says" if source == "transcript" else "the minutes record"
    return (
        f"- votes[].no and votes[].abstain: name a member ONLY when {says} how that member "
        f"voted: a roll call by name, the chair or clerk naming who was opposed, or the member "
        f"saying so. Never work out who voted no from the tally, from who argued against the "
        f"item, or from how a member usually votes. A 5-2 vote whose two are not named gets "
        f"\"no\": []. A member who recuses counts under abstain.\n"
        f"- attendance: members of this body only, from the roll call or a statement of who is "
        f"present, absent or excused - not from who happened to speak. Empty lists when "
        f"{'no roll call is heard' if source == 'transcript' else 'the minutes list no attendance'}.\n"
        f"- In no, abstain and attendance, give each name as the KNOWN OFFICIALS list spells it, "
        f"without the title.")


def issues_field(issues: list[dict] | None) -> str:
    """The "issues" line of a prompt's JSON template, or nothing when the
    instance has no issue list."""
    if not issues:
        return ""
    return '"issues": ["one to three keys from the ISSUES list below; [] if none fits"],\n  '


def issues_block(issues: list[dict] | None) -> str:
    """The instance's fixed issue list, for the prompt."""
    if not issues:
        return ""
    lines = "\n".join(f"- {i['key']}: {i['label']}" + (f" ({i['about']})" if i.get("about") else "")
                      for i in issues)
    return ("\n\nISSUES (for the \"issues\" field; use the keys exactly as written):\n" + lines
            + "\nPick the one to three issues this meeting spends real time on or acts on. A "
              "passing mention does not count. Neither does routine business: approving "
              "minutes, the bills list or a consent agenda, or hearing a monthly report "
              "with no debate. Use [] when none fits; never invent a key.")


def clean_issues(got, issues: list[dict] | None) -> list[str]:
    """The model's issue keys, kept only where they are on the instance's list."""
    valid = {i["key"] for i in issues or []}
    if not isinstance(got, list):
        return []
    out = []
    for k in got:
        if isinstance(k, str) and k in valid and k not in out:
            out.append(k)
    return out[:3]


_NUMERIC_TALLY = re.compile(r"^\s*(\d+)\s*(?:-|–|to)\s*(\d+)(?:\s*(?:-|–|,)\s*(\d+)\b.*)?\s*$", re.I)


def _names(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [n.strip() for n in value if isinstance(n, str) and n.strip()]


def _finish(result: dict, issues: list[dict] | None, member_votes: bool = False) -> dict:
    """Hold a parsed summary to what its prompt allowed: issue keys from the
    list only, and member names on a vote only where they agree with the
    tally. A "5-2" with three names under "no" is a mistake somewhere, and
    no name is published from it."""
    if issues:
        result["issues"] = clean_issues(result.get("issues"), issues)
    else:
        result.pop("issues", None)
    if not member_votes:
        return result
    votes = result.get("votes")
    for v in votes if isinstance(votes, list) else []:
        if not isinstance(v, dict):
            continue
        v["no"], v["abstain"] = _names(v.get("no")), _names(v.get("abstain"))
        tally = str(v.get("tally") or "")
        m = _NUMERIC_TALLY.match(tally)
        if v["no"] and ((m and int(m.group(2)) != len(v["no"])) or re.search(r"unanim", tally, re.I)):
            logger.warning("vote %r: names under 'no' (%d) disagree with the tally %r; names dropped",
                           v.get("item"), len(v["no"]), tally)
            v["no"] = []
    att = result.get("attendance")
    if isinstance(att, dict):
        result["attendance"] = {"present": _names(att.get("present")),
                                "absent": _names(att.get("absent"))}
    else:
        result.pop("attendance", None)
    return result


AGENDA_WITH_PACKET_CHARS = 26000    # an agenda followed by its packet's memos (revize.packet_memos)
_CLOCK = re.compile(r"(\d{1,2}):(\d{2})(?::(\d{2}))?")


def _scan(result: dict, text: str) -> dict:
    """Mark a summary written from a scanned document (pdftext.SCAN_NOTE leads
    its text): `_scanned`, which publish carries to the reader as a line
    saying figures and names should be checked against the original."""
    if was_scanned(text):
        result["_scanned"] = True
    # Draft minutes out of a later meeting's packet (revize.draft_minutes):
    # the reader is told, and the summary is redone from the accepted minutes.
    if is_draft_minutes(text):
        result["_draft"] = True
    return result


def hold_times(result: dict, transcript: str) -> dict:
    """Keep an agenda time only where the transcript's time marks support it:
    a clock time between the first and last mark, give or take the gap between
    marks. Anything else becomes "N/A". A transcript with no marks gives the
    model nothing to read a time from, and it used to supply times anyway:
    most recordings ended before their last "agenda time". The frontend links
    each time to that second of the recording."""
    marks = mark_seconds(transcript)
    slack = (MARK_EVERY_MIN + 1) * 60  # a mark waits for the first caption of its minute
    agenda = result.get("agenda")
    for entry in agenda if isinstance(agenda, list) else []:
        if not isinstance(entry, dict):
            continue
        m = _CLOCK.fullmatch(str(entry.get("time") or "").strip())
        if m and marks:
            a, b, c = m.groups()
            at = int(a) * 3600 + int(b) * 60 + int(c) if c else int(a) * 60 + int(b)
            if marks[0] - slack <= at <= marks[-1] + slack:
                continue
        entry["time"] = "N/A"
    return result


def _date_line(meeting_date: str | None) -> str:
    """Prompt line stating when the meeting was held (from YYYYMMDD). A
    recording almost never says the year aloud, and with no date in the prompt
    the model supplies one: six reference-instance summaries opened "met on
    November 19, 2024" and the like for 2026 meetings."""
    try:
        d = datetime.strptime(meeting_date or "", "%Y%m%d")
    except ValueError:
        return ""
    return (f"Meeting date: {d.strftime('%A, %B')} {d.day}, {d.year} (the day this meeting was "
            f"held; if you state the meeting's date, use exactly this one)\n")


def _roster_block(officials: list[str] | None) -> str:
    """Prompt fragment giving Claude authoritative name spellings. Auto
    transcripts and audio garble names; the jurisdiction's `officials` list
    in instance.json is the spelling reference."""
    if not officials:
        return ""
    return (
        "\n\nKNOWN OFFICIALS (authoritative spellings — transcripts often garble "
        "names; when a name in the source closely matches one of these, use "
        "EXACTLY this spelling):\n"
        + "\n".join(f"- {o}" for o in officials))


def summarize_meeting(transcript: str, title: str, url: str, *,
                      org_label: str, region: str, jurisdiction: str,
                      meeting_id: str, officials: list[str] | None = None,
                      meeting_date: str | None = None,
                      issues: list[dict] | None = None) -> dict:
    """Full-transcript summary — the flagship product. meeting_date is
    YYYYMMDD when known."""
    if len(transcript) > MAX_TRANSCRIPT_CHARS:
        logger.warning("Transcript for %s is %d chars; only the first %d reach the model",
                       title, len(transcript), MAX_TRANSCRIPT_CHARS)
    # Found by code over the WHOLE transcript, so a result is listed even past a cut.
    announced = vote_announcements.prompt_block(transcript)
    prompt = f"""You are a local government reporter covering {region}.

Meeting title: {title}
{_date_line(meeting_date)}Organization: {org_label}
YouTube link:  {url}
{_roster_block(officials)}{issues_block(issues)}
Below is the auto-generated transcript of the ACTUAL meeting recording. Your job is to report what ACTUALLY HAPPENED - votes taken, decisions made, who said what, outcomes, not just what was planned.

Produce a JSON object with this exact structure and nothing else - no markdown, no preamble, just valid JSON:

{{
  "overview": "3-5 short sentences on what actually happened at this meeting and why it matters to residents - the key decisions and votes, one per sentence",
  "committee": "exact committee or board name",
  "presiding": "name and title of person who chaired the meeting if mentioned",
  "agenda": [
    {{"time": "0:00", "item": "agenda item description"}}
  ],
  "discussions": [
    {{
      "item": "agenda item title",
      "body": "3-6 short sentences describing what ACTUALLY occurred: who spoke, what positions they took, how votes went, what was approved or rejected, any notable debate or public input. Be specific - name the officials involved, cite vote counts, quote key statements if clear in the transcript."
    }}
  ],
  "publicComment": "Describe actual public comment offered - how many speakers and what each said, following the privacy rules below. Or 'No public comment was offered.'",
  "publicCommentSpeakers": "a whole number: how many members of the public spoke or had a written comment read during public comment and public hearings (officials, staff and presenters do not count). 0 if none. null only if the transcript does not let you count them.",
  "actionItems": ["specific decisions made or next steps directed by the committee"],
  {issues_field(issues)}"topics": ["3-5 short Title Case topic tags: recurring civic themes (Budget, Roads, Public Safety, Zoning, Staffing, Parks, Utilities, Development) plus specific named projects or places discussed (e.g. Highway J Extension, Riverlife District)"],
  "attendance": {{"present": ["members of this body present"], "absent": ["members absent or excused"]}},
  "votes": [
    {{"item": "what was voted on, concisely", "motion": "the motion as made, if stated", "mover": "who moved it, or null", "second": "who seconded, or null", "outcome": "Approved | Failed | Tabled", "tally": "e.g. 6-0, 5-2, Unanimous, or null if not stated", "no": ["members who voted no"], "abstain": ["members who abstained"]}}
  ]
}}

{PLAIN_LANGUAGE_RULES}

Rules:
- This is a transcript of a REAL meeting. Report outcomes, not plans.
- agenda: include 5-10 items. The transcript may carry time marks in square brackets, like [5:00] or [1:10:00], about every five minutes. Give each item the time it began, worked out from the marks around it (format "M:SS" or "H:MM:SS"). If the transcript has no such marks, use "N/A" for every time. Never estimate a time without them.
- discussions: focus on WHAT WAS DECIDED or DEBATED, not just what the topic was.
- Include vote results where mentioned (e.g. "Approved 5-2", "Passed unanimously").
- votes: ONLY votes actually taken — empty array if none. Never invent movers, seconders, or tallies; use null for anything not stated in the transcript.
{member_vote_rules("transcript")}
- Name officials who spoke or voted when identifiable from transcript.
- Note unclear audio as [inaudible] rather than guessing at what was said.
- Never supply a date or year the transcript and the lines above don't give. Speakers say "this year" and "next month" without the year; don't turn those into a year of your own.
- {RESIDENT_PRIVACY_RULES}
- Return ONLY the JSON object.
{announced}
--- TRANSCRIPT ---
{transcript[:MAX_TRANSCRIPT_CHARS]}
--- END ---"""

    raw = call_claude(model=CLAUDE_MODEL, max_tokens=RECORD_MAX_TOKENS, prompt=prompt,
                      meeting_id=meeting_id, jurisdiction=jurisdiction,
                      purpose="transcript_summary")
    result = _finish(parse_summary_json(raw, "transcript"), issues, member_votes=True)
    hold_times(result, transcript[:MAX_TRANSCRIPT_CHARS])
    # How much of the transcript the model saw (engine.audit_votes reports a cut).
    result["_transcript_chars"] = min(len(transcript), MAX_TRANSCRIPT_CHARS)
    return result


# A one-line special meeting notice ("Board will meet to work on 2027 budget")
# used to come back padded with why it matters and what residents would see.
THIN_AGENDA_RULE = ("A short notice gets a short summary. When the document says only a line or two about the "
                    "meeting's business, say that in one sentence and stop: do not add why it matters, what "
                    "residents can see, learn or do there, or anything else the document does not say")


def summarize_from_agenda(agenda_text: str, title: str, url: str, *,
                          org_label: str, region: str, jurisdiction: str,
                          meeting_id: str, issues: list[dict] | None = None) -> dict:
    """Agenda-only summary (no recording) — tentative language, Haiku tier."""
    prompt = f"""You are a local government reporter covering {region}.

Meeting title: {title}
Organization: {org_label}
Source: Agenda document only (no video recording or transcript available)
YouTube: {url}{issues_block(issues)}

Below is the text of the official meeting agenda. Produce a JSON object with this exact structure - no markdown, no preamble, just valid JSON:

{{
  "overview": "1-4 short sentences, factual, starting with 'Based on the published agenda,' describing what this meeting was scheduled to address.",
  "committee": "exact committee or board name",
  "presiding": "",
  "agenda": [
    {{"time": "N/A", "item": "agenda item description"}}
  ],
  "discussions": [
    {{"item": "agenda item title", "body": "2-4 short sentences on what this item involves. Use tentative language: 'was scheduled to discuss', 'was expected to consider', 'was set to review' - NOT past tense like 'discussed' or 'approved'."}}
  ],
  "publicComment": "Note whether public comment was on the agenda, or 'Not indicated on agenda.'",
  "actionItems": ["expected action items based on agenda - use 'scheduled to vote on', 'expected to consider', etc."],
  {issues_field(issues)}"topics": ["3-5 short Title Case topic tags: recurring civic themes (Budget, Roads, Public Safety, Zoning, Staffing, Parks, Utilities, Development) plus specific named projects or places on the agenda"]
}}

{PLAIN_LANGUAGE_RULES}

{RESIDENT_PRIVACY_RULES}

Rules:
- CRITICAL: This is an AGENDA, not a transcript. You do NOT know what actually happened. Use tentative/scheduled language throughout.
- Do NOT say items were "approved", "discussed", or "decided" - say they were "scheduled for action", "set for discussion", etc.
- Base your response ONLY on what the agenda says - do not invent outcomes or votes
- {THIN_AGENDA_RULE}
- Include all substantive agenda items in both agenda[] and discussions[]
- Skip purely procedural items (call to order, roll call, adjournment)
- NEVER use placeholder text like [AGENDA_ITEM_NAME], [TBD], [INSERT], etc.
- Return ONLY the JSON object

--- AGENDA ---
{agenda_text[:AGENDA_WITH_PACKET_CHARS if PACKET_NOTE in agenda_text else 12000]}
--- END ---"""

    raw = call_claude(model=CLAUDE_MODEL_AGENDA, max_tokens=4096, prompt=prompt,
                      meeting_id=meeting_id, jurisdiction=jurisdiction,
                      purpose="agenda_summary")
    return _scan(_finish(parse_summary_json(raw, "agenda"), issues), agenda_text)


def _format_civic_votes_for_prompt(civic_data: dict) -> str:
    """Format portal vote data (CivicClerk, Legistar) into text for inclusion in a prompt."""
    lines = []
    for item in civic_data.get("items", []):
        name = item.get("name", "").strip()
        if not name:
            continue
        number = item.get("number", "")
        prefix = f"{number}. " if number else ""
        lines.append(f"\n{prefix}{name}")
        for v in item.get("votes", []):
            motion = v.get("motion", "Unknown motion")
            passed = "PASSED" if v.get("passed") else "FAILED"
            yes = v.get("yes", [])
            no = v.get("no", [])
            abstain = v.get("abstain", [])
            initiator = v.get("initiator", "")
            seconder = v.get("seconder", "")
            vote_line = f"  Vote: {motion} — {passed}"
            if yes or no:
                vote_line += f" ({len(yes)}-{len(no)})"
            if initiator:
                vote_line += f" | Moved by {initiator}"
            if seconder:
                vote_line += f", seconded by {seconder}"
            lines.append(vote_line)
            if yes:
                lines.append(f"    Yes: {', '.join(yes)}")
            if no:
                lines.append(f"    No: {', '.join(no)}")
            if abstain:
                lines.append(f"    Abstain: {', '.join(abstain)}")
        for child in item.get("children", []):
            cname = child.get("name", "").strip()
            if cname:
                lines.append(f"  - {cname}")
                for cv in child.get("votes", []):
                    cpassed = "PASSED" if cv.get("passed") else "FAILED"
                    lines.append(f"    Vote: {cv.get('motion','')} — {cpassed}")
    return "\n".join(lines)


def summarize_from_agenda_with_votes(agenda_text: str, title: str, url: str,
                                     civic_data: dict, *, org_label: str,
                                     region: str, jurisdiction: str,
                                     meeting_id: str, issues: list[dict] | None = None) -> dict:
    """Agenda + official vote records (CivicClerk, Legistar) — actual outcomes known."""
    vote_text = _format_civic_votes_for_prompt(civic_data)

    prompt = f"""You are a local government reporter covering {region}.

Meeting title: {title}
Organization: {org_label}
Source: Agenda document + official vote records
YouTube: {url}{issues_block(issues)}

Below is the meeting agenda AND the official vote/action records. The vote records show what ACTUALLY HAPPENED — motions made, who voted yes/no, and whether items passed or failed. Use this to report actual outcomes.

Produce a JSON object with this exact structure - no markdown, no preamble, just valid JSON:

{{
  "overview": "3-5 short sentences, factual, on actual outcomes. Report what was decided: items approved/denied, vote counts, key decisions. Start with the most significant action taken.",
  "committee": "exact committee or board name",
  "presiding": "",
  "agenda": [
    {{"time": "N/A", "item": "agenda item description"}}
  ],
  "discussions": [
    {{"item": "agenda item title", "body": "2-4 short sentences reporting the ACTUAL OUTCOME: was it approved or denied? What was the vote count? Who moved/seconded? Include specific names and numbers from the vote records."}}
  ],
  "publicComment": "Note whether public comment was on the agenda, or 'Not indicated on agenda.'",
  "actionItems": ["specific decisions made and next steps based on actual vote outcomes"],
  {issues_field(issues)}"topics": ["3-5 short Title Case topic tags: recurring civic themes (Budget, Roads, Public Safety, Zoning, Staffing, Parks, Utilities, Development) plus specific named projects or places acted on"]
}}

{PLAIN_LANGUAGE_RULES}

{RESIDENT_PRIVACY_RULES}

Rules:
- Use the VOTE RECORDS to report actual outcomes — this is real data, not speculation
- Include vote counts (e.g. "Approved 7-0", "Failed 4-3") and names of movers/seconders
- For items with no vote record, note they were on the agenda but outcome is not recorded
- Include all substantive agenda items in both agenda[] and discussions[]
- Skip purely procedural items (call to order, roll call, adjournment)
- NEVER use placeholder text like [AGENDA_ITEM_NAME], [TBD], [INSERT], etc.
- Return ONLY the JSON object

--- AGENDA ---
{agenda_text[:10000]}
--- END AGENDA ---

--- VOTE RECORDS ---
{vote_text[:5000]}
--- END VOTE RECORDS ---"""

    raw = call_claude(model=CLAUDE_MODEL_AGENDA, max_tokens=4096, prompt=prompt,
                      meeting_id=meeting_id, jurisdiction=jurisdiction,
                      purpose="agenda_with_votes_summary")
    return _scan(_finish(parse_summary_json(raw, "agenda_with_votes"), issues), agenda_text)


def summarize_from_boardbook(agenda: dict, title: str, *, district_label: str,
                             newsroom: str, jurisdiction: str,
                             meeting_id: str, issues: list[dict] | None = None) -> dict:
    """BoardBook agenda summary (agenda-only, Haiku tier)."""
    items_text = "\n".join(f"  {item}" for item in agenda["items"])

    prompt = f"""You are a local government reporter for the {newsroom} covering the {district_label}.

Meeting: {title}
BoardBook agenda page: {agenda['agenda_url']}
Full packet download: {agenda['packet_url']}

Below is the complete agenda scraped from BoardBook. Items include descriptions, presenter information, time estimates, and attachment names where available. Lines with [Attachment: ...] indicate supporting documents. Lines with [Detail: ...] contain additional context.

--- AGENDA ---
{items_text}
--- END ---

IMPORTANT: This is an AGENDA only — no recording exists. Use tentative language ("was scheduled to discuss", "was expected to consider"). Do NOT say items were "approved" or "discussed" since you don't know the outcomes.

Produce a JSON object with this exact structure and nothing else:

{{
  "overview": "1-4 short sentences starting with 'Based on the published agenda,' describing what this meeting was scheduled to address. Mention key action items and any notable topics.",
  "committee": "the meeting type (e.g. Regular Meeting, Committee of the Whole, Special Meeting)",
  "agenda": [
    {{"time": "N/A", "item": "agenda item description"}}
  ],
  "discussions": [
    {{"item": "agenda item title", "body": "2-4 short sentences incorporating any presenter names, time estimates, and detail text from the agenda. Use tentative language: 'was scheduled to present', 'was expected to request approval for'."}}
  ],
  "publicComment": "description of public comment if the agenda includes one, or 'No public comment period was included on this agenda.'",
  "actionItems": ["expected action items using tentative language — 'Board was expected to vote on...', 'Action was requested for...'"],
  {issues_field(issues)}"topics": ["3-5 short Title Case topic tags: recurring school-district themes (Budget, Curriculum, Facilities, Staffing, Policy, Athletics) plus specific named schools, programs, or projects on the agenda"]
}}
{issues_block(issues)}

{PLAIN_LANGUAGE_RULES}

{RESIDENT_PRIVACY_RULES}

Rules:
- agenda: include ALL top-level items. Use "N/A" for time since there's no recording.
- discussions: include items with substantive descriptions. Incorporate presenter names and context from [Detail:] lines. Skip procedural items like Call to Order, Roll Call.
- actionItems: items marked "(Action Requested)" plus any motions implied.
- NEVER invent outcomes or votes — this is agenda-only.
- Return ONLY the JSON. No markdown, no explanation.
"""

    raw = call_claude(model=CLAUDE_MODEL_AGENDA, max_tokens=4096, prompt=prompt,
                      meeting_id=meeting_id, jurisdiction=jurisdiction,
                      purpose="boardbook_agenda_summary")
    return _finish(parse_summary_json(raw, "boardbook_agenda"), issues)


def summarize_from_minutes(minutes_text: str, title: str, url: str, *,
                           org_label: str, region: str, jurisdiction: str,
                           meeting_id: str, officials: list[str] | None = None,
                           meeting_date: str | None = None,
                           issues: list[dict] | None = None) -> dict:
    """Official-minutes summary — authoritative outcomes, Sonnet tier."""
    prompt = f"""You are a local government reporter covering {region}.

Meeting title: {title}
{_date_line(meeting_date)}Organization: {org_label}
Source: Official meeting minutes
Meeting page: {url}
{_roster_block(officials)}{issues_block(issues)}
Below are the official minutes of this meeting. Minutes are the authoritative record of what ACTUALLY HAPPENED — motions made, votes taken, who moved and seconded, what passed or failed. Report actual outcomes.

Produce a JSON object with this exact structure - no markdown, no preamble, just valid JSON:

{{
  "overview": "3-5 short sentences on the meeting's actual outcomes and why they matter to residents. Lead with the most consequential action taken. Include vote results.",
  "committee": "exact committee or board name",
  "presiding": "name and title of who chaired, if recorded",
  "agenda": [
    {{"time": "N/A", "item": "agenda item description"}}
  ],
  "discussions": [
    {{"item": "agenda item title", "body": "3-6 short sentences reporting the ACTUAL OUTCOME: motion text, who moved/seconded, the vote result (e.g. 'carried 6-0', 'failed 3-4'), and any recorded discussion or public input. Name the officials involved."}}
  ],
  "publicComment": "Describe public comment as recorded in the minutes — how many spoke and on what, following the privacy rules below. Or 'No public comment was recorded.'",
  "publicCommentSpeakers": "a whole number: how many members of the public the minutes record as speaking or submitting a comment during public comment and public hearings (officials, staff and presenters do not count). 0 if none. null only if the minutes do not let you count them.",
  "actionItems": ["specific decisions made and directed next steps from the minutes"],
  {issues_field(issues)}"topics": ["3-5 short Title Case topic tags: recurring civic themes (Budget, Roads, Public Safety, Zoning, Staffing, Parks, Utilities, Development) plus specific named projects or places acted on"],
  "attendance": {{"present": ["members of this body present"], "absent": ["members absent or excused"]}},
  "votes": [
    {{"item": "what was voted on, concisely", "motion": "the motion as recorded", "mover": "who moved it, or null", "second": "who seconded, or null", "outcome": "Approved | Failed | Tabled", "tally": "e.g. 6-0, 5-2, Unanimous, or null if not recorded", "no": ["members who voted no"], "abstain": ["members who abstained"]}}
  ]
}}

{PLAIN_LANGUAGE_RULES}

Rules:
- Minutes record REAL outcomes — report them as fact, in past tense.
- Include vote counts and mover/seconder names wherever the minutes record them.
- votes: ONLY votes actually recorded — empty array if none. Use null for movers/seconders/tallies the minutes don't state.
{member_vote_rules("minutes")}
- Skip purely procedural items (call to order, roll call, adjournment) in discussions.
- NEVER use placeholder text like [AGENDA_ITEM_NAME], [TBD], [INSERT], etc.
- {RESIDENT_PRIVACY_RULES}
- Return ONLY the JSON object.

--- MINUTES ---
{minutes_text[:40000]}
--- END ---"""

    raw = call_claude(model=CLAUDE_MODEL, max_tokens=RECORD_MAX_TOKENS, prompt=prompt,
                      meeting_id=meeting_id, jurisdiction=jurisdiction,
                      purpose="minutes_summary")
    return _scan(_finish(parse_summary_json(raw, "minutes"), issues, member_votes=True), minutes_text)
