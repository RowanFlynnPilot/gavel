# Alert sign-up form: wording and settings

Draft, Dec. 11, 2026. Nothing here is live and no account exists yet. It is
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

Each checkbox has to do two things: put the person on that board's or
issue's **list** (who the message goes to), and set a yes-or-no **field** on
their record (which items they see inside it). The tracker's sender expects
these exact field names.

| Checkbox | List name | Field (yes/no) | Name in `alerts.lists` |
|---|---|---|---|
| Marathon County | Alerts: Marathon County | `BOARD_MARATHON` | `board:marathon` |
| City of Wausau | Alerts: City of Wausau | `BOARD_WAUSAU` | `board:wausau` |
| Village of Weston | Alerts: Village of Weston | `BOARD_WESTON` | `board:weston` |
| Wausau School Board | Alerts: Wausau School Board | `BOARD_SCHOOL_BOARD` | `board:school_board` |
| Village of Kronenwetter | Alerts: Village of Kronenwetter | `BOARD_KRONENWETTER` | `board:kronenwetter` |
| DC Everest School Board | Alerts: DC Everest School Board | `BOARD_DC_EVEREST` | `board:dc_everest` |
| City of Mosinee | Alerts: City of Mosinee | `BOARD_MOSINEE` | `board:mosinee` |
| Village of Rothschild | Alerts: Village of Rothschild | `BOARD_ROTHSCHILD` | `board:rothschild` |
| Village of Maine | Alerts: Village of Maine | `BOARD_MAINE` | `board:maine` |
| Village of Rib Mountain | Alerts: Village of Rib Mountain | `BOARD_RIB_MOUNTAIN` | `board:rib_mountain` |
| Town of Stettin | Alerts: Town of Stettin | `BOARD_STETTIN` | `board:stettin` |
| City of Schofield | Alerts: City of Schofield | `BOARD_SCHOFIELD` | `board:schofield` |
| Taxes & Fees | Alerts: Taxes & Fees | `ISSUE_TAXES_FEES` | `issue:taxes_fees` |
| Borrowing & Debt | Alerts: Borrowing & Debt | `ISSUE_BORROWING_DEBT` | `issue:borrowing_debt` |
| Budgets & Spending | Alerts: Budgets & Spending | `ISSUE_BUDGETS_SPENDING` | `issue:budgets_spending` |
| Growth & Development | Alerts: Growth & Development | `ISSUE_GROWTH_DEVELOPMENT` | `issue:growth_development` |
| Zoning & Land Use | Alerts: Zoning & Land Use | `ISSUE_ZONING_LAND_USE` | `issue:zoning_land_use` |
| Roads & Transportation | Alerts: Roads & Transportation | `ISSUE_ROADS_TRANSPORTATION` | `issue:roads_transportation` |
| Public Safety | Alerts: Public Safety | `ISSUE_PUBLIC_SAFETY` | `issue:public_safety` |
| Water & Utilities | Alerts: Water & Utilities | `ISSUE_WATER_UTILITIES` | `issue:water_utilities` |
| Parks & Recreation | Alerts: Parks & Recreation | `ISSUE_PARKS_RECREATION` | `issue:parks_recreation` |
| Environment & Energy | Alerts: Environment & Energy | `ISSUE_ENVIRONMENT_ENERGY` | `issue:environment_energy` |
| Health & Human Services | Alerts: Health & Human Services | `ISSUE_HEALTH_HUMAN_SERVICES` | `issue:health_human_services` |
| Schools & Learning | Alerts: Schools & Learning | `ISSUE_SCHOOLS_LEARNING` | `issue:schools_learning` |
| Public Building Projects | Alerts: Public Building Projects | `ISSUE_BUILDINGS_FACILITIES` | `issue:buildings_facilities` |
| Government Staffing & Pay | Alerts: Government Staffing & Pay | `ISSUE_STAFFING_PAY` | `issue:staffing_pay` |
| Elections & Open Government | Alerts: Elections & Open Government | `ISSUE_GOVERNMENT_ELECTIONS` | `issue:government_elections` |

The field names come from `engine.alert_send.attribute`. If a board or
issue key ever changes, its field name changes with it.

Once the lists exist, Brevo gives each a number. Those numbers go into
`instance.json` as the `alerts` block:

```json
"alerts": {
  "service": "brevo",
  "sender_name": "Wausau Pilot & Review",
  "sender_email": "[DECIDE]",
  "postal_address": "[DECIDE]",
  "lists": { "board:wausau": 0, "issue:public_safety": 0 }
}
```

A board is added to the form, and to `lists`, only when it is published. An
item for a board or issue with no list is left out of the send.

## Settings that matter

- **Double opt-in: on.** No one is added until they click the link in the
  confirmation email. It keeps typos and other people's addresses off the
  list.
- **No name field.** The alerts don't use one, and the less we hold the
  better.
- **Nothing pre-ticked.**
- **The update-profile form** (what "Change what you follow" opens) shows
  the same 21 boxes, with the same list-and-field pairing.
- **Unsubscribe** removes the person from every list, not one.

## What the test account has to answer first

1. Can one checkbox both add a person to a list and set the yes-or-no
   field? If it cannot, is there a rule inside Brevo that copies one to the
   other? The whole design rests on this.
2. Does a person on two lists get one copy of a message sent to both?
3. Do the footer's two links (`{{ unsubscribe }}`, `{{ update_profile }}`)
   work in a message the tracker creates?
4. Does unticking a box on the update-profile form take the person off
   that list and clear the field?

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
