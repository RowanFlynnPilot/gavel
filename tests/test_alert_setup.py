"""Setting up the Brevo account: the fields, the list and the segments the
alert email needs. No network: Brevo is a small fake.

Run: python -m unittest discover tests
"""

from __future__ import annotations

import contextlib
import io
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from engine import alert_send as snd, alert_setup as setup
from engine.config import InstanceConfig
from engine.errors import AlertSendError
from helpers import raw_instance

ISSUES = [{"key": "roads", "label": "Roads & Transportation"}, {"key": "budget", "label": "Budgets & Spending"}]


def cfg(hide: str | None = None, issues=ISSUES) -> InstanceConfig:
    raw = raw_instance()
    raw["issues"] = issues
    for j in raw["jurisdictions"]:
        if j["key"] == hide:
            j["hidden"] = True
    return InstanceConfig(raw, Path("instance.json"))


class FakeBrevo:
    """Answers the calls alert_setup makes and keeps what it was asked to make."""

    def __init__(self, attributes=(), folders=(), lists=(), segments=()):
        self.attributes = list(attributes)
        self.folders, self.lists, self.segments = list(folders), list(lists), list(segments)
        self.calls: list[tuple] = []
        self.next_id = 100

    def _id(self) -> int:
        self.next_id += 1
        return self.next_id

    def __call__(self, method, path, key, body=None, params=None):
        self.calls.append((method, path, body))
        if method == "GET":
            if path == "/contacts/attributes":
                return {"attributes": self.attributes}
            field = path.rsplit("/", 1)[1]
            rows = getattr(self, field)
            return {field: rows[params["offset"]:params["offset"] + params["limit"]]}
        if path.startswith("/contacts/attributes/normal/"):
            self.attributes.append({"name": path.rsplit("/", 1)[1], "category": "normal", "type": body["type"]})
            return {}
        new = self._id()
        if path == "/contacts/folders":
            self.folders.append({"id": new, "name": body["name"]})
        elif path == "/contacts/lists":
            self.lists.append({"id": new, **body})
        elif path == "/segments":
            self.segments.append({"id": new, "segmentName": body["name"], "definition": body["definition"]})
        else:
            raise AssertionError(f"unexpected call {method} {path}")
        return {"id": new}


class PlanTest(unittest.TestCase):
    def test_published_boards_then_issues_each_with_a_field_and_a_segment(self):
        c = cfg()
        rows = setup.plan(c)
        boards = [j.key for j in c.jurisdictions]
        self.assertEqual([r["name"] for r in rows], [f"board:{k}" for k in boards] + ["issue:roads", "issue:budget"])
        last = rows[-1]
        self.assertEqual((last["attribute"], last["segment"]), ("ISSUE_BUDGET", "Alerts: Budgets & Spending"))
        self.assertEqual(rows[0]["attribute"], snd.attribute(rows[0]["name"]), "the field the email's marks read")

    def test_a_hidden_board_is_not_offered(self):
        c = cfg()
        hidden = c.jurisdictions[0].key
        self.assertNotIn(f"board:{hidden}", [r["name"] for r in setup.plan(cfg(hide=hidden))])

    def test_a_name_brevo_cannot_hold_stops_before_any_call(self):
        long = [{"key": "x", "label": "An Issue Label That Runs Well Past What A Segment Name May Be"}]
        with self.assertRaises(AlertSendError) as e:
            setup.plan(cfg(issues=long))
        self.assertIn("50 characters", str(e.exception))


class ApplyTest(unittest.TestCase):
    def run_apply(self, brevo, c=None):
        with mock.patch.object(setup, "_api", side_effect=brevo):
            return setup.apply(c or cfg(), "k", say=lambda *_: None)

    def test_an_empty_account_gets_everything_and_the_block_names_each_segment(self):
        brevo = FakeBrevo()
        made = self.run_apply(brevo)
        rows = setup.plan(cfg())
        self.assertEqual({a["name"] for a in brevo.attributes}, {r["attribute"] for r in rows})
        self.assertTrue(all(a["type"] == "boolean" for a in brevo.attributes))
        self.assertEqual([f["name"] for f in brevo.folders], ["Meeting alerts"])
        self.assertEqual(brevo.lists, [{"id": made["list"], "name": "Meeting alerts", "folderId": brevo.folders[0]["id"]}])
        self.assertEqual(set(made["segments"]), {r["name"] for r in rows})
        roads = next(s for s in brevo.segments if s["segmentName"] == "Alerts: Roads & Transportation")
        self.assertEqual(made["segments"]["issue:roads"], roads["id"])
        self.assertEqual(roads["definition"], {"matchAny": [{"matchAll": [{
            "type": "contactAttribute", "attribute": "ISSUE_ROADS",
            "filter": {"type": "boolean", "operator": "equals", "value": True}}]}]})
        # The block it prints is one the config accepts.
        raw = raw_instance()
        raw["issues"] = ISSUES
        raw["alerts"] = {"service": "brevo", "sender_name": "L", "sender_email": "a@l.example",
                         "postal_address": "1 Main St.", "segments": made["segments"]}
        InstanceConfig(raw, Path("instance.json"))

    def test_a_second_run_makes_nothing_and_gives_the_same_ids(self):
        brevo = FakeBrevo()
        first = self.run_apply(brevo)
        before = len(brevo.calls)
        second = self.run_apply(brevo)
        self.assertEqual(second, first)
        self.assertEqual([c for c in brevo.calls[before:] if c[0] != "GET"], [])

    def test_a_newly_published_board_adds_only_its_own_field_and_segment(self):
        c = cfg()
        late = c.jurisdictions[-1].key
        brevo = FakeBrevo()
        self.run_apply(brevo, cfg(hide=late))
        before = len(brevo.calls)
        made = self.run_apply(brevo, c)
        posts = [(m, p) for m, p, _ in brevo.calls[before:] if m != "GET"]
        self.assertEqual(posts, [("POST", f"/contacts/attributes/normal/BOARD_{late.upper()}"), ("POST", "/segments")])
        self.assertIn(f"board:{late}", made["segments"])

    def test_listings_longer_than_a_page_are_read_whole(self):
        filler = [{"id": i, "segmentName": f"Other {i}"} for i in range(1, 121)]
        mine = {"id": 999, "segmentName": "Alerts: Roads & Transportation"}
        brevo = FakeBrevo(segments=filler + [mine])
        made = self.run_apply(brevo)
        self.assertEqual(made["segments"]["issue:roads"], 999, "found on the third page, not made again")

    def test_a_field_of_the_wrong_kind_stops_it(self):
        brevo = FakeBrevo(attributes=[{"name": "ISSUE_ROADS", "category": "normal", "type": "text"}])
        with self.assertRaises(AlertSendError) as e:
            self.run_apply(brevo)
        self.assertIn("ISSUE_ROADS", str(e.exception))
        self.assertEqual(brevo.segments, [])

    def test_it_never_asks_for_a_subscriber(self):
        brevo = FakeBrevo()
        self.run_apply(brevo)
        for _, path, _ in brevo.calls:
            self.assertRegex(path, r"^/(contacts/(attributes|folders|lists|segments)\b|segments$)", path)
            self.assertNotRegex(path, r"^/contacts(/\d|/import|/export|$)|@")


class CommandTest(unittest.TestCase):
    def run_main(self, *argv, env=None):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(setup, "load_instance", return_value=cfg()), \
             mock.patch.object(sys, "argv", ["alert_setup", *argv]), \
             mock.patch.dict(os.environ, env or {}, clear=False), \
             mock.patch.object(setup.requests, "request", side_effect=AssertionError("network")) as net, \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            os.environ.pop("BREVO_SETUP_KEY", None) if env is None else None
            code = setup.main()
        return code, out.getvalue(), err.getvalue(), net

    def test_without_apply_it_only_prints_the_plan(self):
        code, out, _, net = self.run_main()
        self.assertEqual(code, 0)
        self.assertIn("ISSUE_ROADS", out)
        self.assertIn("nothing was sent to Brevo", out)
        net.assert_not_called()

    def test_apply_without_the_setup_key_changes_nothing(self):
        code, _, err, net = self.run_main("--apply")
        self.assertEqual(code, 1)
        self.assertIn("BREVO_SETUP_KEY is not set", err)
        net.assert_not_called()

    def test_the_form_listing_gives_boards_then_issues(self):
        code, out, _, _ = self.run_main("--form")
        self.assertEqual(code, 0)
        self.assertLess(out.index("Boards to follow"), out.index("Issues to follow"))
        self.assertIn("checkbox for the field ISSUE_BUDGET", out)

    def test_a_refusal_carries_brevos_words_and_never_the_key(self):
        class R:
            status_code, content = 401, b"{}"
            def json(self): return {"message": "Key not found"}
        with mock.patch.object(setup.requests, "request", return_value=R()):
            with self.assertRaises(AlertSendError) as e:
                setup._api("GET", "/contacts/attributes", "sekret-key-value")
        self.assertIn("Key not found", str(e.exception))
        self.assertNotIn("sekret", str(e.exception))


if __name__ == "__main__":
    unittest.main()
