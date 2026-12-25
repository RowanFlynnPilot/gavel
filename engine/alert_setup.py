"""Set up the Brevo account the alert email is sent from. Run once by the
operator, and again whenever a board is published or the issue list changes.

    python -m engine.alert_setup                  what the account needs (no network call)
    python -m engine.alert_setup --form           the boxes for the sign-up form, in order
    python -m engine.alert_setup --apply          make what is missing; print the instance.json block

Everything a subscriber can tick (`alert_send.followable`: each published
board, each issue) needs two things in Brevo:

- a yes-or-no field on a subscriber's record, BOARD_WAUSAU, ISSUE_ROADS.
  The box on the sign-up form sets it, and the marks around each item of the
  email read it;
- a segment, "Alerts: City of Wausau", of the people whose field is yes. The
  day's email goes to the segments of what its items match.

It also makes one folder and one list, "Meeting alerts", which the sign-up
form adds every subscriber to.

`--apply` reads what the account has and makes only what is missing, so it
is safe to run again. It then prints the `segments` block for `alerts` in
instance.json. A segment found under the right name is trusted as it is:
Brevo does not give a segment's rule back.

The key is BREVO_SETUP_KEY, set in the operator's own shell for this one
command: a Brevo key with Contacts set to All. It is a different key from
the workflow's BREVO_API_KEY, which can only send campaigns, and it is never
a repo secret. This module reads and writes fields, lists and segments. It
never reads, lists or changes a subscriber.

Not confirmed against a live account (Dec. 2026): Brevo's answer when asked
to make a field that exists (so existing ones are read first and skipped).
"""

from __future__ import annotations

import argparse
import json
import os
import sys

import requests

from .alert_send import API, followable
from .config import InstanceConfig, load_instance, utf8_console
from .errors import AlertSendError, ConfigError

FOLDER = LIST = "Meeting alerts"
PAGE = 50                   # the most Brevo returns of segments in one call
NAME_MAX = 50               # Brevo's limit on a segment's name


def segment_name(row: dict) -> str:
    return f"Alerts: {row['label']}"


def plan(cfg: InstanceConfig) -> list[dict]:
    """followable(), each row with its segment's name. Raises when Brevo
    could not hold one: two boxes with one field or one segment name, or a
    name past Brevo's limit."""
    rows = [{**r, "segment": segment_name(r)} for r in followable(cfg)]
    for field in ("attribute", "segment"):
        seen: dict[str, str] = {}
        for r in rows:
            if r[field] in seen:
                raise AlertSendError(f"{r['name']} and {seen[r[field]]} would share the {field} {r[field]!r}")
            seen[r[field]] = r["name"]
    for r in rows:
        if len(r["segment"]) > NAME_MAX:
            raise AlertSendError(f"{r['name']}: the segment name {r['segment']!r} is over Brevo's "
                                 f"{NAME_MAX} characters; shorten the label")
    return rows


def definition(attribute: str) -> dict:
    """Brevo's rule for "this yes-or-no field is yes"."""
    return {"matchAny": [{"matchAll": [{"type": "contactAttribute", "attribute": attribute,
                                        "filter": {"type": "boolean", "operator": "equals", "value": True}}]}]}


def _api(method: str, path: str, key: str, body: dict | None = None, params: dict | None = None) -> dict:
    """One call to Brevo. Any failure is an AlertSendError with Brevo's own
    words and never the key."""
    try:
        r = requests.request(method, f"{API}{path}", json=body, params=params, timeout=30,
                             headers={"api-key": key, "accept": "application/json"})
    except requests.RequestException as exc:
        raise AlertSendError(f"Brevo did not answer {method} {path}: {type(exc).__name__}") from None
    if r.status_code not in (200, 201, 204):
        try:
            said = r.json().get("message", "")
        except ValueError:
            said = ""
        raise AlertSendError(f"Brevo refused {method} {path} ({r.status_code}): {said or 'no message'}")
    return r.json() if r.content else {}


def _all(path: str, key: str, field: str) -> list[dict]:
    """Every row of a paged listing."""
    rows: list[dict] = []
    while True:
        page = _api("GET", path, key, params={"limit": PAGE, "offset": len(rows)}).get(field) or []
        rows += page
        if len(page) < PAGE:
            return rows


def _made(answer: dict, what: str) -> int:
    if isinstance(answer.get("id"), bool) or not isinstance(answer.get("id"), int):
        raise AlertSendError(f"Brevo made {what} but gave no id; check the account before running this again")
    return answer["id"]


def apply(cfg: InstanceConfig, key: str, say=print) -> dict:
    """Make what the account lacks. Returns {"list": id, "segments": {name: id}}."""
    rows = plan(cfg)

    fields = {a["name"]: a for a in _api("GET", "/contacts/attributes", key).get("attributes") or []}
    for r in rows:
        have = fields.get(r["attribute"])
        if have is None:
            _api("POST", f"/contacts/attributes/normal/{r['attribute']}", key, {"type": "boolean"})
            say(f"  [made]  field {r['attribute']}")
        elif have.get("type") != "boolean":
            raise AlertSendError(f"the account has a field {r['attribute']} of type {have.get('type')!r}, not "
                                 "yes-or-no; rename or remove it in Brevo, then run this again")

    folder = next((f["id"] for f in _all("/contacts/folders", key, "folders") if f.get("name") == FOLDER), None)
    if folder is None:
        folder = _made(_api("POST", "/contacts/folders", key, {"name": FOLDER}), f"the folder {FOLDER!r}")
        say(f"  [made]  folder {FOLDER!r}")
    list_id = next((x["id"] for x in _all("/contacts/lists", key, "lists")
                    if x.get("name") == LIST and x.get("folderId") == folder), None)
    if list_id is None:
        list_id = _made(_api("POST", "/contacts/lists", key, {"name": LIST, "folderId": folder}),
                        f"the list {LIST!r}")
        say(f"  [made]  list {LIST!r}")

    segments = {s.get("segmentName"): s.get("id") for s in _all("/contacts/segments", key, "segments")}
    out: dict[str, int] = {}
    for r in rows:
        if segments.get(r["segment"]) is None:
            out[r["name"]] = _made(_api("POST", "/segments", key, {"name": r["segment"],
                                                                 "definition": definition(r["attribute"])}),
                                   f"the segment {r['segment']!r}")
            say(f"  [made]  segment {r['segment']!r}")
        else:
            out[r["name"]] = segments[r["segment"]]
    return {"list": list_id, "segments": out}


def main() -> int:
    utf8_console()
    ap = argparse.ArgumentParser(description="Set up the Brevo account the alert email is sent from.")
    ap.add_argument("--apply", action="store_true",
                    help="make the missing fields, list and segments in Brevo (needs BREVO_SETUP_KEY)")
    ap.add_argument("--form", action="store_true", help="print the sign-up form's boxes, in order")
    args = ap.parse_args()
    try:
        cfg = load_instance()
        rows = plan(cfg)
        if args.form:
            for kind, heading in (("board", "Boards to follow"), ("issue", "Issues to follow, on any board")):
                print(f"{heading}:")
                for r in rows:
                    if r["kind"] == kind:
                        print(f"  [ ] {r['label']:<34} checkbox for the field {r['attribute']}")
            return 0
        if not args.apply:
            print(f"[alert_setup]  the account needs the folder and list {LIST!r}, and for each of "
                  f"{len(rows)} boxes a yes-or-no field and a segment:")
            for r in rows:
                print(f"  {r['name']:<34} {r['attribute']:<30} {r['segment']}")
            print("[alert_setup]  nothing was sent to Brevo; --apply makes what is missing")
            return 0
        key = os.environ.get("BREVO_SETUP_KEY", "")
        if not key:
            raise AlertSendError("BREVO_SETUP_KEY is not set; nothing was changed")
        made = apply(cfg, key)
        print(f"[alert_setup]  the sign-up form adds subscribers to list {made['list']} ({LIST!r})")
        print("[alert_setup]  put this in the alerts block of instance.json:")
        print(json.dumps({"segments": made["segments"]}, indent=2))
        return 0
    except (AlertSendError, ConfigError) as exc:
        print(f"[alert_setup]  STOPPED: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
