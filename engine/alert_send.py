"""Hand the morning's alert email to Brevo, which sends it.

    python -m engine.alert_send --dry-run [--out-dir DIR]
    python -m engine.alert_send [--since ISO-TIME] [--today YYYY-MM-DD]
    python -m engine.alert_send --test-list 7 --since ISO-TIME

`engine.alert_mail.compose` writes one message holding everything new;
this module is the adapter for one email service. It does three things:

- puts Brevo's show/hide marks around each item, so a subscriber sees only
  the items for a board or issue they ticked. The mark tests a yes-or-no
  field on the subscriber's record, named from what the item matches:
  "board:wausau" is BOARD_WAUSAU, "issue:public_safety" is
  ISSUE_PUBLIC_SAFETY (`attribute`);
- names who the message goes to: instance.json `alerts.segments` maps each
  of those names to the id of the Brevo segment of people whose field is
  yes. A box on the sign-up form therefore sets one field and nothing else
  (`engine.alert_setup` makes the fields and the segments);
- creates the campaign and tells Brevo to send it now.

It never reads or writes a subscriber. The key it uses (the BREVO_API_KEY
secret) is to be one limited in Brevo to email campaigns, with no access to
contacts, so the service enforces that too. Nothing here prints the key.

`data/alerts_sent.json` records each send: when, Brevo's campaign id, the
feed entries it carried and the names it went to. No address is in it. The
next send covers what entered the feed after the last one, and an entry
already sent is never sent again. With no record yet, `--since` is required:
the first send must not carry six weeks of entries.

`--test-list ID` sends to that one list only (staff, before launch) and
records nothing. `--dry-run` makes no network call.

Not confirmed against a live account (Dec. 2026): that a person in two of the
segments gets the message once (Brevo says so of lists), that a segment made
through the API can be a campaign's audience, that the marks read an
upper-case field name, and the footer's two link marks. All are for the
staff test.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from . import alert_mail, alerts
from .config import DATA_DIR, InstanceConfig, load_instance, utf8_console
from .errors import AlertSendError, ConfigError

API = "https://api.brevo.com/v3"
SENT_JSON = DATA_DIR / "alerts_sent.json"
KEEP_SENDS = 120
SEND_HOUR = 6           # a scheduled send goes out no earlier than this, local time
E = html.escape


def attribute(name: str) -> str:
    """ "board:wausau" -> "BOARD_WAUSAU": the yes-or-no field on a subscriber's record."""
    return re.sub(r"[^A-Z0-9]+", "_", name.upper()).strip("_")


def followable(cfg: InstanceConfig) -> list[dict]:
    """Everything a subscriber can tick, in the order the form shows it:
    published boards, then the issue list. Each row has the name the alert
    feed uses ("board:wausau"), the label a reader sees, and the yes-or-no
    field. A hidden board is not offered until it is published."""
    rows = [{"name": f"board:{j.key}", "label": j.name, "kind": "board"}
            for j in cfg.jurisdictions if j.key not in cfg.hidden_keys]
    rows += [{"name": f"issue:{i['key']}", "label": i["label"], "kind": "issue"} for i in cfg.issues]
    return [{**r, "attribute": attribute(r["name"])} for r in rows]


def wrap(entry: dict, markup: str, fmt: str) -> str:
    """Brevo's show/hide marks around one item: shown to a subscriber who
    ticked any board or issue the item matches."""
    test = " or ".join(f"contact.{attribute(n)}" for n in alert_mail.follows(entry))
    return f"{{% if {test} %}}{markup}{{% endif %}}"


def footer(cfg: InstanceConfig) -> str:
    """The lines the service must carry: change my choices, unsubscribe, and
    the sender's postal address."""
    return ('<p style="margin:0 0 8px;"><a href="{{ update_profile }}" style="color:#5a5a5a;">Change what you follow</a>'
            ' &middot; <a href="{{ unsubscribe }}" style="color:#5a5a5a;">Unsubscribe</a></p>'
            f'<p style="margin:0;">{E(cfg.newsroom)}, {E(cfg.alerts["postal_address"])}</p>')


def reachable(cfg: InstanceConfig, entries: list[dict]) -> list[dict]:
    """Entries that match at least one name with a segment: the rest could
    reach no one (a board or issue nobody can tick yet)."""
    segments = cfg.alerts["segments"]
    return [e for e in entries if any(n in segments for n in alert_mail.follows(e))]


def campaign(cfg: InstanceConfig, entries: list[dict], today: date, test_list: int | None = None) -> dict:
    """The body of Brevo's "create an email campaign" call for these entries."""
    for e in entries:
        if re.search(r"\{[{%]", alert_mail.item_html(cfg, e, today)):
            raise AlertSendError(
                f"entry {e['id']} ({e['board']}: {e['meeting']}) contains '{{{{' or '{{%', which Brevo "
                "would read as a template mark; nothing was sent")
    message = alert_mail.compose(cfg, entries, today=today, wrap=wrap, footer_html=footer(cfg))
    segments = cfg.alerts["segments"]
    body = {
        "name": f"Meeting alerts {today.isoformat()}" + (" (test)" if test_list else ""),
        "subject": message["subject"],
        "sender": {"name": cfg.alerts["sender_name"], "email": cfg.alerts["sender_email"]},
        "htmlContent": message["html"],
        "recipients": {"listIds": [test_list]} if test_list
        else {"segmentIds": sorted({segments[n] for n in message["audience"] if n in segments})},
    }
    if cfg.alerts.get("update_form"):
        body["updateFormId"] = cfg.alerts["update_form"]     # what "Change what you follow" opens
    if cfg.alerts.get("reply_to"):
        body["replyTo"] = cfg.alerts["reply_to"]
    return {"body": body, "ids": message["ids"],
            "audience": [n for n in message["audience"] if n in segments]}


def _call(path: str, key: str, body: dict | None = None) -> dict:
    """One POST to Brevo. Any failure is an AlertSendError with Brevo's own
    words and never the key."""
    try:
        r = requests.post(f"{API}{path}", json=body, timeout=30,
                          headers={"api-key": key, "accept": "application/json"})
    except requests.RequestException as exc:
        raise AlertSendError(f"Brevo did not answer {path}: {type(exc).__name__}") from None
    if r.status_code not in (200, 201, 204):
        try:
            said = r.json().get("message", "")
        except ValueError:
            said = ""
        raise AlertSendError(f"Brevo refused {path} ({r.status_code}): {said or 'no message'}")
    return r.json() if r.content else {}


def send(body: dict, key: str) -> int:
    """Create the campaign and send it now. Returns Brevo's campaign id."""
    made = _call("/emailCampaigns", key, body)
    if not isinstance(made.get("id"), int):
        raise AlertSendError("Brevo created a campaign but gave no id; check the account before sending again")
    try:
        _call(f"/emailCampaigns/{made['id']}/sendNow", key)
    except AlertSendError as exc:
        raise AlertSendError(f"{exc}. Campaign {made['id']} was created and left as a draft in Brevo; "
                             "nothing was sent") from None
    return made["id"]


def load_sent(path: Path) -> dict:
    """The record of sends: {} when there is none yet. A file that is there
    but unreadable stops the send: without it the same entries would go twice."""
    if not path.exists():
        return {}
    try:
        sent = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(sent, dict) or not isinstance(sent.get("sends"), list):
            raise ValueError("not {last_sent, sends: [...]}")
        return sent
    except (OSError, ValueError) as exc:
        raise AlertSendError(f"cannot read the record of sends at {path}: {exc}") from None


def not_yet(cfg: InstanceConfig, sent: dict, now: datetime) -> str | None:
    """Why a scheduled send does not go out now, or None when it may: a
    subscriber gets at most one email a day, and none before the morning
    hour (`alerts.send_hour`, local time). Scheduled runs come at uneven
    times, so the send goes with the first one at or after that hour."""
    local = now.astimezone(ZoneInfo(cfg.timezone))
    hour = cfg.alerts.get("send_hour", SEND_HOUR)
    if local.hour < hour:
        return f"it is before {hour}:00 in {cfg.timezone}"
    for s in sent.get("sends", []):
        if datetime.fromisoformat(s["at"]).astimezone(ZoneInfo(cfg.timezone)).date() == local.date():
            return f"today's email already went out (campaign {s.get('campaign')})"
    return None


def _write(record: Path, last_sent: str, sends: list) -> None:
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({"last_sent": last_sent, "sends": sends[-KEEP_SENDS:]}, indent=2) + "\n",
                      encoding="utf-8")


def main() -> int:
    utf8_console()
    ap = argparse.ArgumentParser(description="Send the alert email for what is new, through Brevo.")
    ap.add_argument("--since", help="ISO time; default: the last send in the record")
    ap.add_argument("--today", help="YYYY-MM-DD the email goes out (default: today in the instance's timezone)")
    ap.add_argument("--dry-run", action="store_true", help="make no network call; say what would be sent")
    ap.add_argument("--out-dir", help="with --dry-run: write the message Brevo would get to DIR/campaign.html")
    ap.add_argument("--scheduled", action="store_true",
                    help="the workflow's call: at most one send a local day, none before alerts.send_hour; "
                         "with no send on record it sets the starting point and sends nothing")
    ap.add_argument("--now", help="ISO time to treat as now (default: the clock)")
    ap.add_argument("--test-list", type=int, metavar="ID",
                    help="send to this one Brevo list only and record nothing (staff test)")
    ap.add_argument("--feed", default=str(alerts.ALERTS_JSON))
    ap.add_argument("--record", default=str(SENT_JSON))
    args = ap.parse_args()

    cfg = load_instance()
    if not cfg.alerts:
        print("[alert_send]  instance.json has no 'alerts' block; nothing to do")
        return 0
    try:
        record = Path(args.record)
        sent = load_sent(record)
        now = datetime.fromisoformat(args.now) if args.now else datetime.now(timezone.utc)
        stamp = now.astimezone(timezone.utc).isoformat(timespec="seconds")
        if args.scheduled and not args.dry_run:
            if not os.environ.get("BREVO_API_KEY", ""):
                raise AlertSendError("BREVO_API_KEY is not set; nothing was sent")
            if not sent.get("last_sent"):
                # Going live: alerts cover what is new from here on, never
                # the weeks of entries already in the feed.
                _write(record, stamp, [])
                print(f"[alert_send]  no send on record: alerts start with what is new after {stamp}; no email")
                return 0
            wait = not_yet(cfg, sent, now)
            if wait:
                print(f"[alert_send]  not sending: {wait}")
                return 0
        since = args.since or sent.get("last_sent")
        if not since:
            raise AlertSendError("no send is on record yet, so --since is required: the first send must say "
                                 "where it starts")
        today = date.fromisoformat(args.today) if args.today else now.astimezone(ZoneInfo(cfg.timezone)).date()
        try:
            feed = json.loads(Path(args.feed).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise AlertSendError(f"cannot read the alert feed at {args.feed}: {exc}") from None

        already = set() if args.test_list else {i for s in sent.get("sends", []) for i in s.get("ids", [])}
        due = [e for e in alert_mail.due(feed, since, today) if e["id"] not in already]
        entries = reachable(cfg, due)
        if len(entries) < len(due):
            print(f"[alert_send]  {len(due) - len(entries)} new item(s) match no segment in alerts.segments; left out")
        if not entries:
            print("[alert_send]  nothing new to send; no email")
            return 0
        made = campaign(cfg, entries, today, args.test_list)
        body = made["body"]
        to = body["recipients"]
        print(f"[alert_send]  \"{body['subject']}\": {len(entries)} item(s) to "
              + (f"test list {to['listIds']}" if "listIds" in to
                 else f"segment(s) {to['segmentIds']} ({', '.join(made['audience'])})"))
        if args.dry_run:
            if args.out_dir:
                out = Path(args.out_dir)
                out.mkdir(parents=True, exist_ok=True)
                (out / "campaign.html").write_text(body["htmlContent"], encoding="utf-8")
                print(f"[alert_send]  dry run: wrote {out / 'campaign.html'}; nothing sent")
            else:
                print("[alert_send]  dry run: nothing sent")
            return 0
        key = os.environ.get("BREVO_API_KEY", "")
        if not key:
            raise AlertSendError("BREVO_API_KEY is not set; nothing was sent")
        campaign_id = send(body, key)
        print(f"[alert_send]  Brevo campaign {campaign_id} is sending")
        if args.test_list:
            return 0
        _write(record, stamp, sent.get("sends", []) + [{"at": stamp, "campaign": campaign_id, "ids": made["ids"],
                                                        "audience": made["audience"]}])
        return 0
    except (AlertSendError, ConfigError) as exc:
        print(f"[alert_send]  STOPPED: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
