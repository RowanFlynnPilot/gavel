# CLAUDE.md — Gavel

## Project Overview
Config-driven civic meeting intelligence engine, productized from the WPR
marathon-meetings tracker (see RESHAPE.md for the plan and its July 2026
amendments). One `instance.json` defines an entire newsroom deployment:
jurisdictions, adapters, theme, committee maps. The engine scrapes agendas
and YouTube recordings, summarizes with Claude, and writes `data/*.json`
for a runtime-fetching React frontend. Deployed as one private repo per
customer newsroom, generated from this template repo, operated by Rowan.
WPR is Instance Zero and the permanent reference deployment.

## Tech Stack
- **Engine:** Python 3.12 package in `engine/` (yt-dlp, requests, anthropic,
  pdfplumber; optional faster-whisper locally)
- **Frontend:** React (Vite) in `frontend/` — Phase 2, fetches
  `instance.json` + `data/*.json` at runtime, theme via CSS variables
- **CI/CD:** GitHub Actions (Phase 2 port) — cron every 4 hours + manual
  dispatch, commits `data/` back, deploys to Pages

## Commands
- `python -m engine.pipeline` — incremental run (scrape → summarize →
  publish → upcoming). CI uses `--days 14`.
- `python -m engine.pipeline --source KEY` — one jurisdiction only
- `python -m engine.pipeline --url URL` — one specific YouTube video
- `python -m engine.pipeline --backfill` — all historical videos
- `python -m engine.pipeline --dry-run` — preview without processing
- `python -m engine.pipeline --publish-only` — rebuild `data/*.json` from
  existing state, no scraping/API calls (used for parity testing)
- `python -m engine.ingest_transcript --video-id ID --transcript FILE` —
  manually inject a pasted transcript for an agenda-only meeting
  (`--pending DIR` prints the IDs of the transcripts in DIR that still need
  ingesting and does nothing else; CI loops over that list, not over every
  transcript on file)
- `python -m engine.digest [--days N] [--out PATH] [--date YYYY-MM-DD]` —
  render the weekly newsletter PNG from data/upcoming.json, themed from
  instance.json (fonts via theme.font_files, footer accent via
  theme.digest_accent)
- `python -m engine.fetch_transcripts [IDs] [--all] [--push]` — residential
  transcript fetcher (operator machine only; CI IPs are caption-blocked).
  Saves to transcripts/ for the CI ingest step; --push commits, pushes, and
  triggers the workflow. BoardBook entries match recordings on the district
  channel; a meeting held in the same recording as another that day (a
  special meeting after a committee of the whole) gets its own part of that
  transcript, cut where the chair calls it to order by name
  (`boardbook.part_held_in`; no such call, or two, and it stays agenda-only).
  The same cut is made when the evening was posted as one recording titled
  for neither meeting (`boardbook.sitting_recording`): no meeting gets the
  whole transcript, and the part's sidecar carries the recording's address;
  municode jurisdictions with an `audio_url` (e.g. Kronenwetter's
  SoundCloud) go through audio download + local Whisper (seeded with the
  jurisdiction's `officials` as a vocabulary hint). Audio is looked for
  against every meeting still agenda-only in the last `AUDIO_LOOKBACK_DAYS`
  (240), not only the displayed list: a recording posted after its card
  rotated off still upgrades the summary and its archive page.
  `scripts/refresh-transcripts.ps1` is what the operator machine's scheduled
  task runs (fetch, commit, push). It ends by starting the pipeline workflow
  with the GitHub CLI, whether or not anything new was fetched, because
  GitHub starts only some of the workflow's scheduled runs (two or three of
  six a day in late 2026). It starts nothing while a run is queued or in
  progress: the workflow's concurrency group would cancel that run. The
  workflow is found by what it runs (`python -m engine.pipeline`), so the
  file may be named anything; **keep that command in exactly one workflow**.
- `python -m engine.ics [--out data/meetings.ics] [--days N]` — subscribable
  calendar feed (deterministic; America/Chicago only in v1, other timezones
  raise ConfigError)
- `python -m engine.roundup [--days-back N] [--dry-run]` — weekly newsletter
  draft (one Sonnet call, cost-ledgered purpose=roundup) → data/roundup.txt/.html
- `python -m engine.pages [--out-dir frontend/public]` — static indexable
  meeting pages + sitemap/robots. Gated by seo.pages_base_url; seo.noindex
  emits robots Disallow + per-page noindex (REQUIRED for parity-soak
  deployments). Pages persist after cards rotate off (permanent archive).
  Each footer carries the tracker permalink (`#m/<id>`, the hash the frontend
  reads) and, when `instance.corrections_email` is set, a "Request a
  correction" mailto; `refresh_archive_footers` brings pages already on disk
  up to date in place. A board's accent and the masthead colour are deepened
  to 4.5:1 where they are text or sit under white text (`engine.contrast`,
  the frontend's rule); `refresh_archive_colours` does the same to the
  stylesheet of pages already on disk.
- `python -m engine.about [--out-dir frontend/public]` — the "How this
  works" page at `<pages_base_url>/about/`: the boards covered, how a summary
  is made, what the software checks, what a person checks, the naming rules,
  the corrections log (date, meeting and kind; never a fix's text, which for
  a privacy entry is the name withheld) and last month's coverage by board.
  `engine.pages` writes it on every run and lists it in the sitemap; the
  tracker's coverage note and new archive pages link to it. It claims no
  review before publication unless the newsroom states its practice in
  `instance.review_note`. No API calls.
- `python -m engine.archive [--out data/archive.json] [--pages-dir
  frontend/public/meetings]` — the archive index: one short row per summarized
  meeting, newest first (`{id, source, title, date, committee, agendaOnly,
  overview, topics, issues, text, page}`), built from the sidecars with the
  same record builder as the displayed list. The frontend fetches it only when
  a reader searches or browses older meetings, and a row opens the meeting's
  static page. CI writes it after `engine.pages`, which also writes a page for
  any summarized meeting that has none. The committed file holds every board;
  `engine.visibility` stages the public copy without hidden boards. No API
  calls.
- `python -m engine.scrub [--check] [--pages-dir frontend/public/meetings]` —
  removes residents' home addresses from summaries/, data/meetings.json and
  archive pages, and re-applies every fix logged in corrections.json.
  Idempotent, no API calls. CI runs it after the last summarization and before
  the data file and pages are rebuilt. `--check` reports without writing.
- `python -m engine.overdue [--print-count] [--markdown FILE] [--today
  YYYY-MM-DD] [--source KEY]` — displayed meetings still agenda-only past
  their jurisdiction's `expected_lag_days` (closed sessions and jurisdictions
  with nothing to upgrade from are excluded). CI turns a nonzero count into
  one self-closing "⏰ Meeting summaries overdue" issue — several overdue from
  one jurisdiction usually means a matcher broke upstream.
- `python -m engine.costs --summary` — measured Claude spend (24h / 7d / 30d,
  by purpose and model) from data/costs.json. `--check --print-status
  [--markdown FILE]` is the spending alarm: TRIPPED when the last 24h exceed
  `SPEND_ALARM_DAY_USD` (default 2.00) or `SPEND_ALARM_DAY_CALLS` (default
  40). CI keeps one self-closing "💸 Unusual Claude API spend" issue.
- `python -m engine.watchdog --print-count [--markdown FILE]` — reads the run
  report's `stale_unprocessed` (videos the pipeline could not process for
  `STALE_VIDEO_HOURS`, default 36) and writes the body of the self-closing
  "🏠 Residential transcript fetcher may be down" issue.
- `python -m engine.tipsheet [--date YYYY-MM-DD] [--stdout]` — the reporter
  tip sheet → data/tipsheet.md + data/tipsheet.html (committed with the data;
  not copied onto the deployed site). No API calls; sorts data/meetings.json and
  data/upcoming.json into leads: votes and hearings on next week's agendas,
  failed/tabled/split votes with the members who voted no where the record
  names them (the portal's vote records when a meeting has them, else the
  recording or minutes), members with two or more no votes in 30 days,
  summaries that state a decision with no vote listed for it,
  meetings where 3+ residents spoke, next week's and last week's meetings
  under each issue, named topics recurring across meetings, overdue upgrades,
  next week's meetings with no preview. Reports speaker counts only, never
  which residents spoke. CI writes it every run.
- `python -m engine.report [--from YYYY-MM-DD] [--to YYYY-MM-DD] [--out FILE]
  [--json]` — the funder report for a period (default: last 180 days), counted
  from the state file, summary sidecars, corrections.json and the cost ledger:
  meetings by board and by what they were summarized from, residents speaking
  per meeting next to the prior equal-length period, corrections by kind,
  agenda previews written, spend. No API calls. Run on demand; reader numbers
  (the analytics service) and alert subscribers are named in the report as not included.
  Hidden boards are left out of every count except spend unless
  `--include-hidden` is given.
- `python -m engine.baseline --from YYYY-MM-DD --to YYYY-MM-DD [--out-dir
  data/baseline] [--force]` — freezes a closed period as the baseline later
  reports are compared with: `<YYYY-MM of --to>.md` and `.json` holding the
  funder report for the period, the coverage check for its last calendar
  month, and a table of the numbers only the analytics and mailing services
  have, for a person to fill in. Written once: it refuses to overwrite an
  existing baseline, because the records it counts from keep changing. Run by
  hand when a grant period opens; committed with the data. No API calls.
- `python -m engine.coverage [--month YYYY-MM | --from D --to D] [--out FILE]
  [--json] [--include-hidden]` — the monthly coverage check (default: last
  calendar month). Per board and per meeting: was it on the tracker (and, for a
  board with `rules` / `fallback_rules` / `dates`, was each regular meeting), was its
  agenda read before it was held, and is there a summary of what happened or
  is it waiting / overdue against `expected_lag_days`. "Agenda before" comes
  from `data/agendas_seen.json` (written by `engine.previews` the first time it
  reads a meeting's posted agenda; never pruned, committed with the data) or
  from a card made from the agenda on or before the day. A regular meeting is
  matched to a card only when the card's title has every word of the rule's
  name, the two name the same body, or the board's `committee_map` files
  both under one committee; anything else is listed under "Needs a look",
  never guessed. No API
  calls. `--write-dir data/coverage [--months 3]` writes one file per month
  (`<YYYY-MM>.md`), this month so far and the ones before it; CI runs that
  every run and commits the files with the data (not copied onto the deployed
  site).

- `python -m engine.alerts [--since ISO-TIME] [--out data/alerts.json]` — the alert
  feed that email alerts will be sent from: one entry the first time the
  tracker has an agenda preview for an upcoming meeting (`kind: agenda`) or a
  summary from a recording, minutes or vote records (`kind: result`), with the
  board, issues, a short text and links. `{entries: [...], seen: {id:
  first_seen}}`; `seen` keeps an entry from being made twice, entries leave
  after 45 days, hidden boards are left out. `--since` lists what entered
  after a time (`alerts.new_since`, what a send covers). It never reads or
  writes a subscriber's address: the repo and its logs are public, and who
  receives what is the email service's business. CI updates it every run. No
  API calls.
- `python -m engine.alert_mail --since ISO-TIME --out-dir DIR [--follow board:KEY|issue:KEY ...]
  [--today YYYY-MM-DD]` — the alert email for what entered the feed since a
  time, written to `alert.html` / `alert.txt` for a person to look at; with
  `--follow`, the copy a subscriber with those choices would get. It sends
  nothing. `compose()` is what a sender for an email service will call: the
  message is items that each stand alone (no section headings, no counts,
  one subject for everyone), and `wrap(entry, markup, fmt)` is where that
  service's show/hide marks go around each item, keyed by `follows(entry)`
  ("board:wausau", "issue:public_safety"), which is also the send's
  audience. Agendas of meetings already held are left out. No API calls.
- `python -m engine.alert_send [--dry-run [--out-dir DIR]] [--since ISO-TIME]
  [--test-list ID]` — hands the alert email to Brevo, which sends it. Only an
  instance with an `alerts` block in instance.json (`{service: "brevo",
  sender_name, sender_email, reply_to?, postal_address, send_hour?, signup_url?,
  update_form?, segments: {"board:KEY" | "issue:KEY": Brevo segment id}}`,
  validated at load) does anything. Each item
  is wrapped in `{% if contact.BOARD_WAUSAU or contact.ISSUE_ROADS %}`: the
  yes-or-no fields on a subscriber's record (`alert_send.attribute`), so a
  person sees only what they ticked; the message goes to the segments of what
  its items match (a segment is the people whose field is yes, so a box on
  the sign-up form sets one field and nothing else). `signup_url` is the
  service's sign-up form: the frontend links to it under the list ("Get
  meeting alerts by email", analytics event `Alert Signup`). `update_form`
  is the form "Change what you follow" opens. The key is the `BREVO_API_KEY`
  secret, to be limited in Brevo to email campaigns with no access to
  contacts. `data/alerts_sent.json` records each send (time, campaign id,
  entry ids, names; no address): the next send starts at the last, an entry
  is never sent twice, and the first send needs `--since`. `--test-list`
  sends to one list and records nothing.
  Any failure is an AlertSendError and exit 1. The workflow calls it with
  `--scheduled` after each deploy: at most one email a local day, with the
  first run at or after `alerts.send_hour` (default 6); with no send on
  record it writes the starting point and sends nothing, so going live never
  mails out the weeks of entries already in the feed. The step commits and
  pushes `data/alerts_sent.json` at once. **WPR has no `alerts` block yet, so
  the step does nothing there.**
- `python -m engine.alert_setup [--form] [--apply]` — what the Brevo account
  needs for alerts, from instance.json: for every published board and every
  issue (`alert_send.followable`) a yes-or-no field and a segment "Alerts:
  <label>" of the people whose field is yes, plus one folder and list
  "Meeting alerts" that the sign-up form adds everyone to. With no flag it
  prints that and calls nothing; `--form` prints the form's boxes in order.
  `--apply` makes what is missing (safe to run again; run it when a board is
  published or the issue list changes) and prints the `segments` block for
  instance.json. Its key is `BREVO_SETUP_KEY`, set in the operator's shell for
  that command only, never a repo secret: it needs Contacts access, which the
  workflow's sending key must not have. It never reads or changes a
  subscriber. See docs/alert-signup-form.md.
- `python -m engine.audit_votes [--json] [--root DIR]` — check every transcript
  summary's `votes` against the results the chair announced with a tally
  (`engine.vote_announcements`, found by code): lists announced results a
  summary is missing or contradicts and transcripts that were cut before
  reaching the model, then prints the IDs to redo. Redo them by running the
  workflow with `resummarize` set to those IDs (one Sonnet call each, ~$0.15
  for a long meeting; `RESUMMARIZE_IDS` forces them in `ingest_transcript`).
  Changes nothing itself.
- `python -m engine.decisions [--days N] [--json]` — sentences of a summary's
  overview that state a decision (approved, adopted, denied, tabled...) the
  summary has no vote for: any such sentence in a summary written from an
  agenda, before the meeting; in one written from a recording or minutes, a
  sentence no listed vote (`votes`, or a portal item with votes) shares two
  content words or a tally with. Earlier, future, conditional and negated
  wording, routine business and bare counts ("approved two items") are left
  out. No API calls and nothing is changed: the tip sheet lists the past
  week's under "Check before quoting" for a person to check against the
  record. Lenient by design, so an unflagged summary is not thereby verified.
- `python -m engine.rosters [--out assets/rosters.json]` — exports the
  officials from instance.json for tools that read name spellings without the
  whole config. CI writes and commits it every run; edit instance.json, never
  the export.
- `python -m engine.reels --snapshot FILE | --since FILE | --repo` — optional
  hand-off to a companion repo that drafts video reels (instance.json `reels`
  {repo, bodies}). CI snapshots the transcript-built meetings before the run
  and, after the commit reaches main, sends one `transcript-ingested`
  dispatch (video ID + commit) per newly transcript-built full meeting of the
  named bodies. Needs the `REELS_DISPATCH_TOKEN` secret; skips quietly
  without it. Committees, educational sessions and split meetings are left
  to a person.
- `python -m engine.fetch_portals [--source KEY] [--dry-run]` — residential
  fetcher for boards whose sites refuse cloud servers (`agendas.fetch_from:
  "residential"`). Runs the real adapter from the operator's machine and writes
  `portal_cache/<key>.json` (listings plus the agenda/minutes text of meetings
  still pending); `scripts/refresh-transcripts.ps1` runs it and commits the
  result. In CI `adapters.for_jurisdiction` hands the pipeline a `CachedPortal`
  that answers from that file with no network. A cache older than 72 hours
  reads as "no answer". See `engine/portal_cache.py`.
- `python -m engine.visibility --out frontend/public --preview-dir
  frontend/public/preview` — stages the frontend's runtime files. A
  jurisdiction with `"hidden": true` is scraped and summarized as usual but
  left out of everything readers get: the site's instance.json and data, the
  calendar feed, the newsletter image, the roundup draft, static pages and the
  sitemap. While anything is hidden, the full data is also written under
  `preview/`, and `<site>/preview/` serves the same app over it (banner,
  noindex, no analytics) for an editor to review. New boards are added
  hidden and published by removing the flag. The preview address is unlisted,
  not secret.
- `python -m engine.health [--print-count] [--markdown FILE] [--hours N]` —
  boards whose sites have not answered for `UNREACHABLE_HOURS` (12), from
  `source_health.json` (per board and job: "meetings", "upcoming"; an entry
  exists only while failing). CI keeps one self-closing "📡 A board's site is
  not answering the tracker" issue.
- `python -m engine.unread [--print-count] [--markdown FILE]` — meetings
  skipped because their agenda yielded no text, from `unread_agendas.json`
  (repo root, committed by CI; the pipeline notes each skip the first time). A
  meeting whose date has come and that is still unread after `UNREAD_HOURS`
  (24) is listed; it leaves when processed, added to `instance.skip_ids`, or
  60 days past its date. CI keeps one self-closing "📄 Meetings skipped: an
  agenda the tracker could not read" issue. Several from one board usually
  means the place its agendas are read from changed.
- `python -m engine.account [--print-status] [--markdown FILE]` — whether the
  Anthropic account is refusing calls. `engine.claude` raises
  ClaudeAccountError when the API says the credit is gone (400, "credit
  balance") or the key is rejected (401/403), writes
  `data/claude_account.json`, and stops asking for the rest of that process;
  the next accepted call removes the file. CI keeps one self-closing "🔑
  Claude is refusing the tracker's calls" issue. A run that makes no call
  leaves the note standing.
- Tests: `python -m unittest discover tests`, or `python -m pytest tests` to
  include the pytest-style `tests/test_vote_announcements.py`.

## Transcript summaries and announced votes

Transcript summaries see the whole transcript (`MAX_TRANSCRIPT_CHARS`,
300,000). Each records `_transcript_chars`, what the model saw. The transcript
prompt also lists the results the chair announced with a tally ("Motion passes
9 to2", "motion failed. 5 to six"), found by code over the whole transcript
(`vote_announcements.prompt_block`), and tells the model each belongs in
`votes` with that outcome and tally. A tally followed by a unit ("the past 3
to 5 years") or by where an earlier vote happened ("That passed five to zero
at finance") isn't a result; a self-correction takes the second tally; a pass
with yes ≤ no is left out as unclear. Bodies that don't say tallies aloud
still get their votes from the model alone.

## Scanned agendas and minutes

Some boards post an agenda as a scan, a picture of the page with no text in
it (Village of Rothschild, some months). `engine.pdftext.pdf_text`, which
every PDF-reading adapter comes through, reads such a PDF's first 12 pages
with Tesseract and returns the text led by `SCAN_NOTE`. Tesseract misreads
some characters (an item's "3." as "2."), so the text is never passed off as
the document's own: the note is the first line the summarizing prompt sees,
and `was_scanned` marks what is written from it: `_scanned` in a summary's
sidecar, `scanned` on the published record and on an agenda preview. The
frontend and the archive page then tell the reader the document was a
scanned image and to check figures and names against the original. A
summary rewritten later from typed minutes loses the mark. CI installs
Tesseract with apt (a failed install does not fail the run); the operator's
machine needs it for boards fetched residentially and for `intake/`. Without
Tesseract a scan reads as nothing and the meeting is skipped, as before.

## Draft minutes from packets

A village that posts minutes six weeks or more after a meeting usually puts
the draft, up for approval, in the packet of the next meeting or two.
`agendas.packet_minutes` (revize only; Village of Rothschild:
`["Village Board"]`, Village of Rib Mountain: `true`) lets `upgrade_portal_from_minutes` take a meeting's
draft from there when no minutes are posted: `true` looks in the body's own
later packets (`PACKET_LOOK_AHEAD`, 3), a list also in the packets of the
bodies named, which approve other bodies' minutes. `revize.draft_minutes`
takes pages only when two things agree: the later meeting's agenda lists
this body's minutes of this date (on the body's own agenda the date is
enough: "Minutes of the 12/15/2026 Regular Meeting"), and pages of its
packet are headed as this body's minutes of this date and run from the call
to order to adjournment (`_minutes_run`). Rothschild heads every page of its
minutes; Rib Mountain heads the first, and the pages after it belong to the
run until the one the meeting adjourns on ("adjourn to closed session" is
not an end). A heading names a body when it has the body's words or a
longer form of them ("Planning Commission" for the Plan Commission) and
names no other.
Anything else is a `[hold]` line and no change: Rothschild's clerk headed
the Nov. 23, 2026 minutes "November 9". The first `PACKET_MAX_PAGES` (30)
are read, by Tesseract where a page is a scan (`pdftext.pdf_pages`), once
per posted file: `data/packets_read.json` keeps what each held. The text is
led by `textutil.draft_minutes_note`, and by `SCAN_NOTE` only when the pages
taken were themselves scans; the summary's sidecar gets `_draft`,
the record `draftMinutes`, and readers are told the minutes were a draft
the board had not yet accepted. When the accepted minutes are posted the
summary is written once more from those, and the mark goes.

`agendas.packet_memos: true` (revize; Rothschild) is the other half: a
meeting's agenda text is followed by the staff memos from its own packet
(`revize._memo_pages` leaves out the agenda's pages, minutes up for approval
and tables; at most `PACKET_MEMO_CHARS`, 20,000), under
`textutil.PACKET_NOTE`, which tells the model they are background and not
decisions. The agenda summary reads up to `AGENDA_WITH_PACKET_CHARS` (26,000)
of such a text, where a bare agenda gets 12,000. The summary and preview
carry the scanned mark only when the memo pages used were scans. A packet that can't be
read leaves the agenda alone.

## Agenda times

A transcript carries a time mark about every five minutes (`[5:00]`,
`[1:10:00]`): `transcripts.parse_vtt` writes them from captions fetched with
yt-dlp, `transcripts._with_marks` from youtube-transcript-api's snippets.
`summarize.hold_times` keeps an agenda item's `time` only when it is a clock
time between the first and last mark (give or take one gap); anything else,
and every time from a transcript with no marks, is "N/A". The frontend links
a time to that second of the recording, so a time is never estimated.
Whisper transcripts have no marks. A part cut from a shared recording keeps
the recording's own times.

## Agenda previews

The normal pipeline run attaches a `preview` to upcoming meetings in the next
`PREVIEW_DAYS` (8) whose agenda is posted: `{overview, items: [{item, why,
action: vote|hearing|discussion|report}], hearings: [str], issues?, publicComment,
closedSession, generated}`, one Haiku call each (`purpose=agenda_preview`), through
`engine.previews.attach` inside `update_upcoming(previews="generate")`.
`--publish-only` attaches cached previews and never calls Claude.

- `data/previews.json` is the cache: one entry per meeting (key =
  sha1 of source|date|name) holding the agenda text's hash. An unchanged
  agenda never costs a second call; an agenda is re-read at most every
  `PREVIEW_RECHECK_HOURS` (12); a meeting is previewed at most 3 times however
  often its agenda is revised; at most `PREVIEW_MAX_PER_RUN` (10) calls per run,
  the rest deferred to the next run.
- A Claude failure stops preview generation for that run and charges no
  attempt; an agenda that isn't posted yet is looked for again every run. A
  preview failure never holds up the upcoming list.
- Agenda text per platform is in `previews._AGENDA_TEXT`. `rule_schedule`
  jurisdictions have no posted agenda and get no previews; a new agendas
  adapter needs an entry there to get them.
- `hearings` lists every public hearing on the agenda by subject (not capped
  by the six `items`). The Upcoming panel opens with "Your chance to speak":
  meetings in the next 8 days with a hearing, and the ones with only a public
  comment period behind one line; the Recent panel points to it. A click fires
  the analytics event `Chance To Speak` with `{source, kind: hearing|comment|
  pointer, days_before}` (see docs/host-analytics.md).
- The frontend's Upcoming panel expands a preview and fires the analytics
  event `Agenda Preview` with `{source, days_before}` — the "agenda views
  before the meeting" number in funder reports.

## Plain language, issues, votes by member

Every summarizing prompt and the agenda preview carry
`summarize.PLAIN_LANGUAGE_RULES`: short sentences, everyday words, government
terms explained on first use, every name and number kept exact. Summaries
written before it read at about a college level.

`instance.json` `issues` (optional) is the newsroom's fixed list:
`[{key, label, about?}]`, validated at load. With it, every summary and
preview is filed under up to three keys (`issues`); keys not on the list are
dropped in code. This is what alerts "by issue" will subscribe to. `topics`
stays free-form and is not a substitute: its tags almost never repeat.
Changing a key orphans the summaries filed under it, so add or relabel rather
than rename.

`python -m engine.backfill_issues [--include-hidden] [--all] [--limit N]
[--dry-run]` files summaries written before the list existed: one Haiku call
each from the summary's own text (`purpose=issues_backfill`, about a sixth of
a cent), written into the sidecar and onto the record in data/meetings.json in
place, with nothing re-published. Default scope is the displayed list of
published boards; a summary with an `issues` key, even an empty one, is
skipped. In CI: run the workflow with `backfill_issues` set to `true`. More
than 40 calls in a day trips the spending alarm's call count, by design.

When the newsroom splits, merges or redefines an issue, the old filing no
longer means what the list says: run it with `--all --include-hidden --refile`
(in CI: `backfill_issues` set to `refile`), which asks again for every
summary. Until then a key the list no longer has is left off published
records, cached previews and the alert feed (`summarize.clean_issues`). The
prompt tells the model that routine business (minutes, the bills list, a
consent agenda, a monthly report with no debate) files a meeting under
nothing; an issue's `about` can narrow it further ("only when the board votes
on or debates them").

The transcript and minutes prompts also ask who voted no or abstained on each
vote and who was present, by name, and only when the record says so.

A body that votes on an electronic board never says who voted how (the chair
reads "Motion failed. 5 to six."), so a recording can't supply names. For a
jurisdiction with a video channel whose agendas adapter keeps vote records and
has `events_on` (civicclerk), `engine.portal_votes.attach` finds each recent
recording's portal event — its `doc_url` when that is a portal link, else the
one event held that day whose body words equal the recording title's
("Wausau City Council Meeting" and "Common Council Meeting" are both
{council}; no fuzzy fallback) — and, once the portal has recorded votes,
saves them as the summary's `_votes.json`. publish puts them on the record as
`civicItems`; the Votes tab shows them in place of the transcript's votes, and
archive pages list them under "Votes by member". No Claude call. Each
recording is looked up at most once a day (`portal_votes_checked` in the state
file) for `votes_upgrade_window_days` (30).

## Speaker counts

The transcript and minutes prompts return `publicCommentSpeakers` (residents
who spoke; null when it can't be counted). `engine.speakers.speaker_count`
uses that field, and for summaries written before it existed reads the count
out of the `publicComment` prose where one is stated. Unknown stays unknown:
reports leave those meetings out of the average rather than counting zero.
`publish` carries the field onto the meeting record when present.

## Architecture

```
engine/
├── config.py            instance.json loader/validator + env-level knobs
├── errors.py            named errors (ConfigError, AdapterStructureError,
│                        UpstreamUnavailableError, CorrectionsFileError,
│                        TranscriptAuthError, UnknownModelPricingError)
├── net.py               shared HTTP GET for adapters: 3 attempts, then
│                        UpstreamUnavailableError ("no answer")
├── state.py             processed_meetings.json / injected_meetings.json
├── costs.py             pricing constants + data/costs.json ledger +
│                        spending alarm CLI
├── claude.py            Anthropic retry wrapper — ALL calls flow through
│                        call_claude(), which records costs
├── summarize.py         the 5 prompts: transcript / agenda / agenda+votes /
│                        boardbook / minutes (region + newsroom from config)
├── transcripts.py       caption fetch chain (yt-transcript-api → yt-dlp →
│                        Whisper), parse_vtt
├── output.py            summary .md + _summary.json/_votes.json sidecars
├── publish.py           state + sidecars → data/meetings.json
├── upcoming.py          adapters → data/upcoming.json (last-known-good
│                        per jurisdiction when an upstream doesn't answer)
├── previews.py          agenda previews on upcoming meetings (Haiku, cached
│                        in data/previews.json by agenda hash)
├── speakers.py          public-comment speaker counts (field, else prose)
├── report.py            funder report for a period (no API calls)
├── archive.py           data/archive.json: every summarized meeting in brief
├── about.py             the "How this works" page, from config and records
├── contrast.py          WCAG contrast; a brand colour deepened until it reads
├── coverage.py          monthly coverage check: agenda before, summary after
├── baseline.py          a closed period's report and coverage, frozen once
├── alerts.py            data/alerts.json: what is new enough to tell a subscriber
├── alert_mail.py        the alert email in pieces, for an email service to send
├── alert_send.py        the alert email handed to Brevo; data/alerts_sent.json
├── alert_setup.py       the fields, list and segments the Brevo account needs
├── portal_votes.py      each member's vote from the portal, for recorded meetings
├── tipsheet.py          weekly reporter tip sheet (no API calls)
├── decisions.py         decisions a summary states with no vote listed for them
├── watchdog.py          skipped_videos.json first-seen tracking → stale list
├── health.py            source_health.json: which boards' sites stopped answering
├── unread.py            unread_agendas.json: meetings skipped for an unreadable agenda
├── account.py           data/claude_account.json: is Claude refusing calls (credit, key)
├── portal_cache.py      CachedPortal + look_back for boards fetched residentially
├── fetch_portals.py     residential fetcher that fills portal_cache/
├── overdue.py           agenda-only meetings past expected_lag_days
├── scrub.py             residents' address scrub + corrections.json applier
├── pipeline.py          orchestrator + CLI (python -m engine.pipeline)
├── ingest_transcript.py manual transcript injection tool
├── pdftext.py           PDF text; a scanned PDF read by Tesseract and marked
├── textutil.py          plain(): markup out of text pasted into portal item names
└── adapters/
    ├── __init__.py      registry — get_adapter(name), fail loud on unknown
    ├── youtube.py       channel listing (flat-playlist), title-date parsing,
    │                    LISTED_IDS / LISTED_DURATIONS per run, ytdlp_base()
    ├── civicclerk.py    OData API: votes, agenda text, upcoming, one day's
    │                    events (every query reads all pages: 15 events each)
    ├── legistar.py      Legistar Web API: items + roll calls, agenda item list, upcoming
    ├── primegov.py      PrimeGov public portal: HTML agenda text, upcoming (no votes)
    ├── boardbook.py     org-page scrape, agenda scrape, recording matcher
    ├── agendacenter.py  CivicPlus AgendaCenter scrape (Weston-style)
    ├── municode.py      Municode Meetings hub (Kronenwetter-style)
    ├── intake.py        agendas and minutes a person saves into a repo folder
    └── rule_schedule.py nth-weekday recurring meeting projection;
                         covered_by_posted (rule/posted dedupe); a board's
                         published schedule (`dates`)
```

## Contracts

### instance.json (THE deployment contract)
Validated at pipeline start by `engine/config.py` — missing required
fields or unknown adapter names abort with a named ConfigError before any
network call. No defaults for required fields, no partial runs. See the
WPR `instance.json` in this repo for the reference schema; notable blocks
per jurisdiction:
- `video` (nullable): `{adapter: "youtube", channel_url, doc_pattern?,
  upgrade_window_days?, scan_descriptions_for_upcoming?}`
  `live_url` (BoardBook jurisdictions only, validated at load) is the
  streams tab of a channel that posts each meeting live and again, later, as
  an edited upload (Wausau School District). Its finished streams are listed
  with the uploads, marked `live`; `boardbook.match_recording` counts a live
  version only while the day has no edited upload, so a meeting is never
  matched to two copies and one whose edited upload never comes still gets
  its recording.
- `agendas`: `{adapter: civicclerk|legistar|primegov|boardbook|agendacenter|municode|
  rule_schedule|intake, ...adapter-specific fields, days_ahead?, fallback_rules?}`.
  `rules` / `fallback_rules` entries are `{name, weekday 0-6 (0=Monday), nth
  1-5, time, url?}`, validated at load. A BoardBook fallback projection is
  dropped when a posted meeting on the same date covers it under different
  wording (the rule's name words, minus filler like "school board meeting",
  all appear in the posted name).
  A `rule_schedule` board may also carry `dates`, its published schedule:
  `[{name, time, days: ["YYYY-MM-DD", ...], url?}]`, entered by hand from the
  board's own calendar and validated at load. It is for a board whose
  meetings fit no nth-weekday rule and whose site the tracker cannot read.
  Marathon County is one: its committees meet in the week of the month's
  first Thursday, which can start in the month before, and its site refuses
  every automated request (so `rules` is `[]` there). Listed days become the
  upcoming list with the board's own times, and the regular meetings the
  coverage check looks for. Nothing is projected past the last day listed:
  the coverage report says so 60 days before a hand-entered schedule runs
  out. **Re-enter it from the board's calendar each year, and when the board
  moves a meeting.**
  A civicclerk, legistar or primegov jurisdiction with `video: null` is
  **portal-first**: its meetings are created from the portal's own listing
  (`list_recent`, ids `cc_`/`lg_`/`pg_<portal id>`), summarized from the agenda
  as soon as it's posted (last 30 days on a first run, or `--days`), and
  summarized again from the agenda and the votes once CivicClerk or Legistar
  records them (`votes_upgrade_window_days`, default 30; PrimeGov posts none).
  With a video channel, the same adapters supply agenda text and votes for
  each recording instead.
  civicclerk, legistar and primegov (`client`: the city's Legistar or PrimeGov
  name, e.g. `sanjose`, `cityofoviedo`) read a meeting's agenda from its portal
  page, its doc_url (`PORTAL_ADAPTERS`); civicclerk and legistar also give
  structured items with recorded votes (`VOTE_ADAPTERS`).
  `intake` (`folder`, `portal`) is for a board whose site stops automated
  readers with a bot challenge, which the tracker does not work around (City
  of Schofield). A person saves each agenda and each set of minutes into
  `folder` (`intake/<key>/`, in the instance's repo), named `YYYY-MM-DD
  [6pm|6.30pm] Meeting Name agenda.pdf` or `... minutes.pdf` (.pdf, .docx or
  .txt). It is a portal-first board like the others: an agenda saved ahead
  shows under Upcoming with a preview, the meeting is summarized from the
  agenda, and again from the minutes once saved under the same date and
  name. A file whose name doesn't fit raises AdapterStructureError naming
  it; a scan is read by Tesseract and the summary says so (see "Scanned
agendas and minutes"; without Tesseract, save a .txt). Readers' links go
  to `portal`, the board's own page. `scripts/refresh-transcripts.ps1`
  commits whatever is in `intake/`. Instructions for the person are in the
  folder's README.md.
  An agendacenter board with a video channel may name, in `unrecorded`, the
  bodies on its agenda page that are never on that channel, by their heading
  there (Weston's joint police oversight board and fire district board). Each
  of their meetings held with an agenda posted becomes a card
  (`ac_<category number><YYYYMMDD>`), summarized from the agenda and again
  from the minutes once the village posts them (`minutes_upgrade_window_days`,
  default 75, which is also how long one may stay agenda-only before it
  counts as overdue). A heading the page no longer has is an
  AdapterStructureError. Before naming a body, check the channel: a body
  that is sometimes recorded would get two cards for one meeting.
  `unrecorded_meetings` (`[{body, date, name?}]`) is for one meeting of a
  body that is usually recorded and was held with no recording (Weston's
  Nov. 9, 2026 Plan Commission): entered by hand after checking the channel,
  made the same way whatever the look-back. A day with no agenda under that
  heading is an AdapterStructureError. The village lists a cancellation
  notice and a "notice of possible quorum" exactly as it lists an agenda;
  `textutil.notice_kind` reads the opening of the file, and neither becomes
  an upcoming meeting, a preview or an unrecorded body's card (a cancelled
  regular meeting is not projected from `fallback_rules` either).
  Every portal-first board gets the same reading: `pipeline.process_portal_meeting`
  makes no card from a notice, and `previews.attach` takes one off the
  upcoming list once its document is read, which is within `PREVIEW_DAYS`
  of its date (`notice` in `data/previews.json`). A notice that "members may
  be attending" something and "will not convene" counts as a quorum notice.
  `own_channels` (`{heading: channel}`)
  is for an unrecorded body that records itself (the fire district):
  `fetch_transcripts.find_own_channel_matches` gives an agenda-only card the
  one video on that channel titled with the meeting's date, and the summary
  is redone from it. A day posted in parts is left to the minutes.
  A civicclerk board with a channel takes `unrecorded` too, naming bodies by
  the portal's own event category (Wausau's advisory boards and
  commissions). Their meetings are made as a portal-first board's are
  (`cc_<event id>`), from the agenda and again when the portal records
  votes. The portal records votes for few such bodies, so their agenda
  summaries count as final, not overdue. A meeting the portal files under
  another category ("General") is not picked up: the category decides,
  never a meeting's wording.
  `unrecorded_after_days` (civicclerk with a channel; Wausau: 10) covers a
  body that is usually recorded: a meeting held that long ago with an agenda
  and no recording is made from the portal the same way
  (`pipeline.fetch_missed_recordings`). A recording is the summarized video
  of that day that links to the event or whose title names it; one that
  names no event exactly goes to the single event without a recording that
  its title names loosely ("Finance Committee Budget Session #4",
  "Waterworks Works": `pipeline.place_recordings`). When that
  day has a video that fits no event, or the channel lists an
  unsummarized video for the same body, the meeting is held back with a
  `[hold]` line, never guessed. If the recording turns up later, the card
  made from the agenda is retired (`retired` in the state file) and
  `engine.pages` removes its page; the recording's card replaces it.
- `committee_map`: substring (lowercased, "and"→"&" normalized) → display
  name for badges
- `title_strip_patterns`: regexes removed from display titles (the source
  badge already identifies the jurisdiction)
- `officials` (optional): "Name (Role)" strings — authoritative name
  spellings injected into transcript/minutes prompts and used as Whisper
  vocabulary hints. **Update after each spring election.**
- `calendar_url` (optional): the jurisdiction's official calendar page
  (frontend FULL CALENDARS link)
- `group` (optional): the kind of body ("Cities", "Schools"), for the board
  filter. On a wider screen an instance with nine or more boards shows one
  chip per kind and the chosen kind's boards in a second row (a kind with one
  board shows that board); phones keep one scrolling row and smaller
  instances keep a chip per board. Without `group` the frontend reads the
  kind from the name: "... County", "City of ...", "Village of ...", "Town of
  ...", anything with "School", else "Other".
- `expected_lag_days` (optional, positive integer, default 7): how long a
  meeting here normally stays agenda-only before its recording, audio,
  minutes or votes arrive. `engine.overdue` flags anything later.
- `lag_days_by_body` (optional): `{words in a meeting's name: days}` for a
  body that keeps a different pace from the rest of its board
  (Kronenwetter's Police and Fire Commission: no audio, minutes weeks
  later). The overdue and coverage checks use the longest wait whose words
  the meeting's name has (`Jurisdiction.lag_for`).

Top-level optional blocks: `instance.tracker_page_url` (reader-facing embed
page; ics/roundup/pages link there), `seo` {pages_base_url, noindex,
description, og_image, favicon, touch_icon — the last four are written into
index.html's head at build time by the `gavel-instance-head` plugin in
`frontend/vite.config.js`, for link previews and crawlers that don't run JS},
`analytics` {host_origin and/or plausible_domain: with `host_origin` the
frontend hands reader events to the newsroom page the tracker is framed in,
whose own analytics records them through the script in docs/host-analytics.md;
WPR uses this with Google Analytics}, `sponsor` {prompt, button, email, subject}.

Colours are a starting point, not the last word: the frontend deepens
`theme.primary`, each jurisdiction's `accent` and a committee bar's `bg` in
small steps until they have 4.5:1 contrast (WCAG AA) as text on
`theme.background` or under white labels (`_readable` in App.jsx; static
pages use the same arithmetic from `engine.contrast`); a colour
that already passes is untouched. No text is set under 11px, the page has
real headings (h1 the tracker's name, h2 the panel and the open meeting, h3
its sections), and every summary opens with a line saying what record it was
written from and that it is not the official record. That line does not say
"AI-assisted" (Rowan, Dec. 12, 2026: the publisher reviews each summary),
and neither does the coverage note under the list nor an archive page; the
"How this works" page is the one place that says it
(`refresh_archive_footers` rewords pages already on disk).

Other optional fields, all validated at load:
- `instance.ics_uid_domain` (default `"gavel"`; letters, digits, dots,
  hyphens): suffix of every calendar-feed UID (`<hash>@<domain>`).
  Subscribers' calendars key events on the UID — **never change it on a live
  feed**; an instance taking over an existing feed sets it to that feed's
  suffix (WPR: `marathon-meetings`).
- `instance.corrections_email` (an email address): where readers send
  correction requests. Without it, static pages and the frontend show no
  "Request a correction" link.
- `instance.review_note` (a sentence): what a person at the newsroom reads,
  and when, in its own words. Shown under "What a person checks" on the "How
  this works" page; without it the page describes only the corrections
  practice.
- `instance.credit_line` (`{text, url?}`): a funder's or sponsor's credit, shown
  under the tracker's coverage note, linked when `url` is given. Without it
  nothing is shown. The wording is the funder's to approve, so there is no
  default.
- `place_names` (top level, list of non-empty strings): municipality and state
  names that may trail a street address (", Wausau, WI"). `engine.scrub`
  removes up to two along with a resident's address; with none listed only
  the address itself is removed.

### Normalized PAST-MEETING record (element of data/meetings.json)
```
{id, source, title, date "March 12, 2026", shortDate "MAR 12", committee,
 duration "1h 20m"|null, url, docUrl, isAgendaOnly, badge "new"|null,
 overview, agenda: [{time, item}], discussions: [{item, body}],
 publicComment, actionItems: [str],
 topics: [str],                       # 3-5 Title Case tags from all prompts
 issues?: [key],                      # up to 3 keys from instance.json `issues`
 votes: [{item, motion, mover, second, outcome, tally,
          no: [name], abstain: [name]}],                  # transcript/minutes
 attendance?: {present: [name], absent: [name]},          # transcript/minutes
 civicItems?: [...]}
```
`no` / `abstain` name a member only when the record says how that member
voted (`summarize.member_vote_rules`); names that disagree with a numeric
tally are dropped in code (`summarize._finish`). Summaries written before
Nov. 2026 have neither those lists, `attendance` nor `issues`.
`badge` is "new" for `NEW_BADGE_HOURS` (24) after the meeting's `processed_at`
in the state file, the first time the tracker summarized it; a later upgrade
or re-publication does not make it new again. The frontend leaves out any
record whose `source` is not a jurisdiction in instance.json (one such record
used to blank the page) and shows a reload screen if drawing fails.
Newest-first, pruned to `instance.max_meetings`. `id` is the YouTube video
ID, `bb_<meeting_id>` (BoardBook), or `<id_prefix>_<guid>` (Municode).

### Normalized UPCOMING record (data/upcoming.json, keyed by jurisdiction)
```
{date "2026-07-08", time "5:00 PM"|"", name, url, source}
```
Adapters' `fetch_upcoming` raises UpstreamUnavailableError when the portal
doesn't answer (after `engine.net`'s 3 attempts); `engine.upcoming` then keeps
that jurisdiction's previously published meetings dated today or later
instead of writing an empty list. An empty list means the upstream answered
with no meetings. AgendaCenter is the exception: a failed page fetch falls
through to its `fallback_rules` projection.

### Cost ledger entry (data/costs.json)
```
{ts, meeting_id, jurisdiction, purpose, model, input_tokens, output_tokens, usd}
```
Priced per call from `PRICING_PER_MTOK` in `engine/costs.py` (the pipeline
is two-tier: Sonnet for transcript/minutes, Haiku for agenda-only). An
unknown model raises UnknownModelPricingError — never silently unpriced.

### Residents' privacy (binding)
Officials are named; a private resident only when the record states the name
clearly, never with a home address; students and minors never; no named
private person is tied to a health condition. The transcript and minutes
prompts carry the rules (`summarize.RESIDENT_PRIVACY_RULES`); `engine.scrub`
is the backstop for the address rule. It leaves an address that is the
subject of business ("Rezoning of 123 Elm Street") and the government's own
wording (`item`, `title`, `motion` keys).

A meeting named as a student expulsion hearing (`textutil.student_hearing`:
"expulsion" in the meeting's own name) is a closed session about one
student. It never becomes a card, an upcoming entry or a preview, on any
board (Rowan, Dec. 24, 2026). A regular meeting with an expulsion item on
its agenda is not affected.

### corrections.json (repo root, committed)
```
[{id, find, replace, date "2026-11-17", kind "correction"|"privacy", note}]
```
The public log of fixes. `id` is the meeting ID; `find` → `replace` is an
exact string replacement re-applied to that meeting's summary, mirror, data
record and static page on every run, so a re-summarization can't undo it.
`correction` = an error fixed; `privacy` = a name or detail withheld under the
residents rule. A malformed log raises CorrectionsFileError.

### Run report (agenda_only_report.json, written every non-dry run, not committed)
```
{agenda_only: [...], transcript_based: [...], total_processed,
 stale_unprocessed: [{id, title, source, age_hours}]}
```
`stale_unprocessed` comes from `skipped_videos.json`: the pipeline records
when it first saw each YouTube video it had neither a transcript nor an
agenda for. A video leaves the watch list when it is processed, listed in
`instance.skip_ids`, recorded in `transcripts/unavailable.json` (the
residential fetcher saw YouTube report it private or removed), or absent from
its channel's listing this run.

### Summary sidecar `_source` tag (drives upgrade passes)
`transcript` | `minutes` (outcome-based, final) vs `agenda` |
`agenda_with_votes` | `boardbook_agenda` (upgradeable). Upgrade passes:
caption retry (14 days), BoardBook recording match
(`video.upgrade_window_days`), Municode minutes
(`agendas.minutes_upgrade_window_days`).

## State files (idempotency — semantics unchanged from marathon-meetings)
- `processed_meetings.json` — what's been summarized (ID → metadata +
  summary path). Committed back by CI.
- `injected_meetings.json` — which IDs are already in data/meetings.json.
  Upgrade passes clear their IDs to force re-publication.
- `summaries/` — `.md` + `_summary.json` / `_votes.json` sidecars.
- `skipped_videos.json` — `{video_id: {first_seen, title, source}}`, the
  stuck-video watch list. Committed back by CI.
- `corrections.json` — the corrections log (hand-edited; CI commits it back
  unchanged so it travels with the data).

## Failure semantics (binding)
- Unknown adapter / invalid config → ConfigError at startup, exit non-zero.
- Account out of credit or key rejected → ClaudeAccountError from
  `call_claude`, recorded in `data/claude_account.json`; no further calls
  in that process. Callers that survive a failed call (a meeting's summary,
  previews, the issue backfill) go on without Claude, as with any outage.
- Claude stopped at max_tokens → TruncatedResponseError from `call_claude`
  (after the cost is ledgered). A cut-off JSON answer is never parsed or
  published. Transcript and minutes summaries get `RECORD_MAX_TOKENS` (8192).
- A meeting rebuilt this run that is too old for the displayed list (a
  `resummarize` or a backfill) is queued in `data/archive_updates.json` by
  publish; `engine.pages` rewrites its archive page and removes the queue.
- Scrape page fetched OK but zero rows matched → AdapterStructureError
  (HTML drift must never read as "no new meetings"). Other jurisdictions
  still complete; pipeline exits 1 AFTER writing outputs.
- Upstream didn't answer an upcoming fetch → UpstreamUnavailableError, caught
  once in `engine.upcoming`: that jurisdiction keeps its last-known-good
  future meetings and the run continues (an outage is not drift, exit 0).
  Structure drift also keeps last-known-good, then still exits 1.
- A site answers with a browser check (Anubis, Cloudflare: "Just a
  moment…") → UpstreamUnavailableError from `engine.net.get`, asked for
  once. It is the site declining automated readers, never a changed layout,
  and the tracker does not solve or work around it. Weston's AgendaCenter
  began doing this about Dec. 20, 2026: its upcoming list comes from
  `fallback_rules` alone, its unrecorded bodies and agenda previews wait,
  and `engine.health` counts the site as not answering.
- YouTube bot-block/cookie expiry → TranscriptAuthError naming the
  jurisdiction; reported in a loud block at the end; exit 1. Distinct from
  NoCaptionsError (→ agenda fallback, normal).

## Adding a new adapter type
1. Create `engine/adapters/<name>.py` implementing the relevant duck-typed
   functions (`list_meetings` / `fetch_agenda_text` / `fetch_upcoming`).
2. Register it in `engine/adapters/__init__._ADAPTER_MODULES` and in
   `VIDEO_ADAPTERS`/`AGENDA_ADAPTERS` in `engine/config.py` (with required-
   field validation).
3. If it's meeting-creating (synthesizes IDs), add its dispatch in
   `engine/pipeline.py` (`meeting_creating` group) and, if upgradeable,
   an upgrade pass.

## Engineering Rules (binding)
- Windows, PowerShell 5.1: `;` chaining, never `&&`. `python -m pip`,
  never bare `pip`.
- One correct path, no fallbacks-of-fallbacks, no backups. Fail fast and
  loud with named errors.
- Surgical, single-responsibility changes. No overengineering. Root causes,
  not symptoms.
- Secrets in GitHub repo secrets only (`ANTHROPIC_API_KEY`), never in
  config files or code.
- All Anthropic calls go through `engine.claude.call_claude` — a direct
  `anthropic.Anthropic()` call anywhere else is a cost-ledger leak and a
  review-blocking defect.

## Known deltas from marathon-meetings (intentional)
- `WHISPER_DAYS` cutoff env knob dropped (default-off, unused).
- Bare-incremental mode no longer special-cases Marathon County (the
  take-until-first-processed loop already prevents historical reprocessing;
  CI uses `--days 14` anyway).
- `--url` mode fails loud when the video isn't found in any configured
  channel (was: silently assume marathon).
- Transcript auth failures and scrape structure drift now exit 1 with named
  errors (was: indistinguishable from quiet runs).
- Overdue lags, the corrections address, the scrub's place names and the ICS
  UID suffix are instance.json values (were: constants in check_overdue.py,
  generate_pages.py, scrub_summaries.py, generate_ics.py).
- The overdue check skips jurisdictions with nothing to upgrade from (no
  video channel, vote records or minutes) — every production source has one.
- Cost ledger entries carry `purpose` + `meeting_id` instead of `script`; the
  spending-alarm issue breaks spend down by purpose and lists meetings
  summarized more than once in the window. The ledger is not pruned (was: 120
  days) and unknown models raise instead of being priced at the top rate.
- No caption-health counters in the run report and no cookie-expiry issue: CI
  runs with CAPTION_FETCH=false, and a bot-block is a TranscriptAuthError.
- BoardBook and Municode listings raise on an HTTP error instead of parsing
  the error page (was: silently zero meetings).

## Phase status
- Phase 1 (engine extraction): COMPLETE July 2026. Acceptance passed:
  byte-exact meetings.json parity (49/49 incl. order) and upcoming.json
  parity (6/6 sources) vs the marathon-meetings reference on identical
  state; digest renders pixel-identical to production. Includes
  engine/digest.py and engine/fetch_transcripts.py per the amended scope.
- Phase 2: `frontend/` port (runtime fetch + CSS variables from theme
  tokens) + Actions workflow (pipeline.yml) + side-by-side parity week on a
  separate Pages URL. Smoke checks stay WPR-only.
- Phase 3: template repo + ONBOARDING.md (incl. residential transcript-fetch
  infrastructure — CI IPs are caption-blocked regardless of cookies).
