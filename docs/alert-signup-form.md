# Alert sign-up form: wording and settings

Draft, Dec. 11, 2026; the build section rewritten Dec. 24 after reading Brevo's documentation. Nothing here is live and no account exists yet. It is
written for Brevo, the service recommended in the alerts proposal, and is
ready to build the day there is an account. Items marked **[DECIDE]** are
Shereen's or Rowan's.

## What the reader sees

**Heading:** Get meeting alerts by email

**Text under it:**

> Pick the boards and issues you care about. We'll email you when one of
> them has an agenda coming up or a meeting we've summarized. At most one
> email a day, and none on a day with nothing new for you.

**Email address** (required)

**Boards** (checkboxes; label: "Boards to follow")

- Marathon County
- City of Wausau
- Village of Weston
- Wausau School Board
- Village of Kronenwetter
- DC Everest School Board

Added when each is published: City of Mosinee, Village of Rothschild,
Village of Maine, Village of Rib Mountain, Town of Stettin, City of
Schofield. Mosinee School Board only if it stays.

**Issues** (checkboxes; label: "Issues to follow, on any board")

- Taxes & Fees
- Borrowing & Debt
- Budgets & Spending
- Growth & Development
- Zoning & Land Use
- Roads & Transportation
- Public Safety
- Water & Utilities
- Parks & Recreation
- Environment & Energy
- Health & Human Services
- Schools & Learning
- Public Building Projects
- Government Staffing & Pay
- Elections & Open Government

**Text above the button:**

> Tick at least one box. An issue covers every board on the tracker, so
> "Roads & Transportation" brings you road items from the county, the
> cities and the villages.
>
> We use your address only to send these alerts. We don't sell or share
> it. Every email has a link to change your choices or stop.

**Button:** Sign me up

**After the button:**

> Almost done. We sent you an email. Click the link in it to confirm, and
> your alerts will start with the next new item.

**Confirmation email.** Subject: "Confirm your meeting alerts from Wausau
Pilot & Review". Body:

> You asked for meeting alerts from the Central Wisconsin Meeting Tracker.
> Click below to confirm. If this wasn't you, ignore this email and you
> won't hear from us.
>
> [Yes, send me alerts]

**After confirming:**

> You're signed up. Alerts go out once a day, usually in the morning, on days when
> something is new for you. Change your choices any time from the link at the bottom
> of any alert.

**[DECIDE]** Shereen approves all of the wording above, and the name and
address the alerts come from.

**When it sends.** The tracker sends with its first run at or after 6 a.m.
Central, and its runs come at uneven times, so the wording promises a day,
not an hour. If nothing is new in the morning and something arrives later,
that day's email goes out later.

## Why 21 boxes is all right

Six boards and fifteen issues is a long form. It stays manageable because
the two groups are separate and labeled, nothing is ticked in advance, and a
reader who wants one board ticks one box. If it tests badly, the fallback
is to show boards first and put issues behind a "Follow by issue instead"
link. Do not pre-tick anything: a person should get only what they chose.

## How it is built in Brevo

Each checkbox sets one yes-or-no **field** on the person's record, and
nothing else. For each field Brevo keeps a **segment** of the people whose
field is yes; the day's email goes to the segments of what its items match,
and the marks around each item read the same field. (The first draft of
this page paired every box with a list. Brevo's form has no box that both
sets a field and joins a list, so that plan would have shown every choice
twice.)

`python -m engine.alert_setup` lists what the account needs, from
instance.json: every published board and every issue, its field
(`BOARD_WAUSAU`, `ISSUE_ROADS_TRANSPORTATION`) and its segment ("Alerts: City
of Wausau"). With `--apply` and a setup key it makes the missing fields and
segments, plus one folder and one list named "Meeting alerts", and prints
the `segments` block for instance.json. It is safe to run again, and is run
again when a board is published or the issue list changes. `--form` prints
the boxes in the order below.

Building the form, in Brevo's form builder:

1. Email field (required). No name field.
2. A text block "Boards to follow", then one **Checkbox** block per board,
   each tied to that board's field.
3. A text block "Issues to follow, on any board", then one Checkbox block
   per issue.
4. At the Lists step, the one list "Meeting alerts".
5. At Settings, "Double confirmation email".
6. A **profile update form** with the same checkbox blocks. Its id goes in
   `alerts.update_form`, so "Change what you follow" in each email opens it.

Do not add Brevo's "Multi-list subscription" block: nothing reads lists.

The `alerts` block, once the account exists:

```json
"alerts": {
  "service": "brevo",
  "sender_name": "Wausau Pilot & Review",
  "sender_email": "[DECIDE]",
  "postal_address": "[DECIDE]",
  "signup_url": "https://... the form's address; the tracker links to it",
  "update_form": "24-character id of the profile update form",
  "segments": { "board:wausau": 0, "issue:public_safety": 0 }
}
```

A board is added to the form, and to `segments`, only when it is published.
An item for a board or issue with no segment is left out of the send.

**Two keys, kept apart.** The workflow's `BREVO_API_KEY` secret is a
Restricted key with Email campaigns set to All and Contacts set to None: it
can send and cannot see a subscriber. `BREVO_SETUP_KEY` needs Contacts set
to All to make fields and segments; it is set in the operator's own shell
for the one setup command and is never a repo secret. Brevo switches off a
key that has made no successful call in 90 days.

## Settings that matter

- **Double opt-in: on.** No one is added until they click the link in the
  confirmation email. It keeps typos and other people's addresses off the
  list.
- **No name field.** The alerts don't use one, and the less we hold the
  better.
- **Nothing pre-ticked.**
- **The profile update form** (what "Change what you follow" opens) shows
  the same boxes.
- **Unsubscribe** stops every alert, not one board's.

## What the test account has to answer first

1. Does a campaign made through the API reach a segment made through the
   API (`recipients.segmentIds`)? Brevo documents both, not the two together.
2. Does a person in two segments get one copy of a message sent to both?
   Brevo says so of lists.
3. Do the marks around an item read a field named in capitals
   (`contact.BOARD_WAUSAU`)? Brevo's examples use lower-case names.
4. Do the footer's two links (`{{ unsubscribe }}`, `{{ update_profile }}`)
   work in a message the tracker creates?
5. Does unticking a box on the profile update form clear the field, and so
   take the person out of that segment?
6. Is the free plan's segment and API access enough, or does this need a
   paid plan?

The staff test is: three staff addresses with different choices, one test
send with `python -m engine.alert_send --test-list <id> --since <time>`,
and each person checks they got only their items.

## Where the form goes

On the tracker page, above or beside the coverage note, and linked from
the newsletter. **[DECIDE]** Rowan places it; a pop-up is not recommended.

## Decisions

1. The wording above.
2. The address alerts come from, and the postal address in the footer.
3. Where the form sits on the tracker page.
4. Whether Mosinee School Board gets a box (follows the decision on
   keeping it).
