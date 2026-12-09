"""The alert email: what a send covers, what each item says, and the pieces an
email service's adapter wraps. No network, no subscriber anywhere.

Run: python -m unittest discover tests
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from engine import alert_mail as am
from engine.config import InstanceConfig
from helpers import raw_instance

TODAY = date(2027, 3, 23)
ISSUES = [{"key": "roads", "label": "Roads & Transportation"}, {"key": "budget", "label": "Budgets & Spending"}]


def agenda(**kw) -> dict:
    return {"id": "a_1", "kind": "agenda", "source": "county", "board": "Riverton County",
            "meeting": "Roads Committee", "date": "2027-03-24", "time": "5:30 PM", "issues": ["roads"],
            "text": "The committee will vote on a <paving> contract.",
            "items": [{"item": f"Contract {n}", "action": "vote"} for n in range(1, 8)]
            + [{"item": "Plow report", "action": "report"}],
            "hearings": ["Closing Elm Street"], "publicComment": True,
            "url": "https://county.example/agenda?id=1&x=2", "first_seen": "2027-03-22T20:00:00+00:00", **kw}


def result(**kw) -> dict:
    return {"id": "r_1", "kind": "result", "source": "schools", "board": "Riverton Schools",
            "meeting": "Regular Board Meeting", "date": "2027-03-22", "time": "", "issues": ["budget"],
            "text": "The board adopted the budget.",
            "contested": [{"item": "Budget", "why": "passed 4 to 3"}],
            "url": "https://pages.example/meetings/abc/", "first_seen": "2027-03-23T03:00:00+00:00", **kw}


def cfg():
    raw = raw_instance(corrections_email="editor@ledger.example")
    raw["issues"] = ISSUES
    return InstanceConfig(raw, Path("instance.json"))


class StyleTest(unittest.TestCase):
    def test_days_and_times_in_newsroom_style(self):
        self.assertEqual(am.ap_day(date(2027, 3, 23), TODAY), "Today, Tuesday, March 23")
        self.assertEqual(am.ap_day(date(2027, 3, 24), TODAY), "Tomorrow, Wednesday, March 24")
        self.assertEqual(am.ap_day(date(2027, 9, 7), TODAY), "Tuesday, Sept. 7")
        self.assertEqual([am.ap_time(t) for t in ("5:00 PM", "5:30 PM", "9:05 AM", "12:00 PM", "12:15 AM", "")],
                         ["5 p.m.", "5:30 p.m.", "9:05 a.m.", "noon", "12:15 a.m.", ""])


class DueTest(unittest.TestCase):
    def test_new_since_the_last_send_agendas_first_then_what_happened(self):
        feed = {"entries": [
            result(),
            result(id="r_0", date="2027-03-18", first_seen="2027-03-23T04:00:00+00:00"),
            agenda(),
            agenda(id="a_2", date="2027-03-24", time="9:00 AM", meeting="Finance Committee"),
            agenda(id="a_old", first_seen="2027-03-20T00:00:00+00:00"),
            agenda(id="a_held", date="2027-03-22"),
        ]}
        got = [e["id"] for e in am.due(feed, "2027-03-22T11:00:00+00:00", TODAY)]
        self.assertEqual(got, ["a_2", "a_1", "r_1", "r_0"],
                         "9 a.m. before 5:30 p.m.; the newest meeting's result first; "
                         "nothing sent before, and no agenda for a meeting already held")

    def test_a_subscriber_sees_an_item_once_however_many_ways_it_matches(self):
        entries = [agenda(), result()]
        self.assertEqual(am.follows(agenda()), ["board:county", "issue:roads"])
        self.assertEqual(am.matching(entries, {"board:county", "issue:roads"}), [entries[0]])
        self.assertEqual(am.matching(entries, {"issue:budget"}), [entries[1]])
        self.assertEqual(am.matching(entries, {"board:city"}), [])


class ItemTest(unittest.TestCase):
    def test_an_agenda_item_says_when_what_is_voted_on_and_whether_residents_can_speak(self):
        text = am.item_text(cfg(), agenda(), TODAY)
        self.assertIn("ON THE AGENDA: Riverton County\nRoads Committee\nTomorrow, Wednesday, March 24, 5:30 p.m.", text)
        self.assertIn("Up for a vote:\n- Contract 1\n", text)
        self.assertIn("- Contract 5", text)
        self.assertNotIn("Contract 6", text, "five lines at most")
        self.assertNotIn("Plow report", text, "only what is up for a vote")
        self.assertIn("Public hearing:\n- Closing Elm Street", text)
        self.assertIn("Residents can speak", text)
        self.assertIn("Filed under: Roads & Transportation", text)

    def test_what_happened_names_split_votes_and_links_the_summary(self):
        text = am.item_text(cfg(), result(), TODAY)
        self.assertIn("WHAT HAPPENED: Riverton Schools\nRegular Board Meeting\nHeld Monday, March 22", text)
        self.assertIn("Split or failed votes:\n- Budget: passed 4 to 3", text)
        self.assertIn("Full summary: https://pages.example/meetings/abc/", text)

    def test_html_escapes_what_came_from_a_summary_or_a_portal(self):
        markup = am.item_html(cfg(), agenda(), TODAY)
        self.assertIn("vote on a &lt;paving&gt; contract", markup)
        self.assertIn('href="https://county.example/agenda?id=1&amp;x=2"', markup)
        self.assertNotIn("<paving>", markup)

    def test_an_item_with_nothing_optional_has_no_empty_headings(self):
        bare = agenda(items=[], hearings=[], publicComment=False, issues=[], time="")
        text, markup = am.item_text(cfg(), bare, TODAY), am.item_html(cfg(), bare, TODAY)
        for word in ("Up for a vote", "Public hearing", "Residents can speak", "Filed under"):
            self.assertNotIn(word, text)
            self.assertNotIn(word, markup)
        self.assertIn("Tomorrow, Wednesday, March 24\n", text)


class ComposeTest(unittest.TestCase):
    def test_each_item_is_wrapped_on_its_own_in_both_forms(self):
        calls = []

        def wrap(entry, markup, fmt):
            calls.append((entry["id"], fmt))
            return f"[[{'|'.join(am.follows(entry))}]]{markup}[[end]]"

        msg = am.compose(cfg(), [agenda(), result()], today=TODAY, wrap=wrap,
                         footer_html="<p>UNSUB</p>", footer_text="UNSUB")
        self.assertEqual(calls, [("a_1", "html"), ("r_1", "html"), ("a_1", "text"), ("r_1", "text")])
        for body in (msg["html"], msg["text"]):
            self.assertEqual(body.count("[[board:county|issue:roads]]"), 1)
            self.assertEqual(body.count("[[board:schools|issue:budget]]"), 1)
            self.assertEqual(body.count("[[end]]"), 2)
            self.assertIn("UNSUB", body)
        self.assertEqual(msg["audience"], ["board:county", "board:schools", "issue:budget", "issue:roads"])
        self.assertEqual(msg["ids"], ["a_1", "r_1"])
        self.assertEqual(msg["subject"], "Meeting alerts for Tuesday, March 23")

    def test_nothing_outside_an_item_depends_on_which_items_a_subscriber_sees(self):
        hide = am.compose(cfg(), [agenda(), result()], today=TODAY, wrap=lambda e, m, f: "")
        for body in (hide["html"], hide["text"]):
            for word in ("On the agenda", "ON THE AGENDA", "What happened", "WHAT HAPPENED",
                         "Riverton County", "2 ", "two "):
                self.assertNotIn(word, body)

    def test_the_standing_notices_are_in_every_alert(self):
        msg = am.compose(cfg(), [result()], today=TODAY)
        for body in (msg["html"], msg["text"]):
            self.assertIn("written by software", body)
            self.assertIn("The official record is the board", body)
            self.assertIn("editor@ledger.example", body)


class CliTest(unittest.TestCase):
    def run_cli(self, *args):
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["alert_mail", *args]), \
                mock.patch.object(am, "load_instance", return_value=cfg()), contextlib.redirect_stdout(out):
            code = am.main()
        return code, out.getvalue()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.feed = self.dir / "alerts.json"
        self.feed.write_text(json.dumps({"entries": [agenda(), result()]}), encoding="utf-8")
        self.base = ("--since", "2027-03-22T11:00:00+00:00", "--today", "2027-03-23", "--feed", str(self.feed),
                     "--out-dir", str(self.dir / "out"))

    def test_writes_one_subscribers_copy(self):
        code, said = self.run_cli(*self.base, "--follow", "issue:budget")
        self.assertEqual(code, 0)
        self.assertIn("1 of 2 new item(s)", said)
        text = (self.dir / "out" / "alert.txt").read_text(encoding="utf-8")
        self.assertIn("Regular Board Meeting", text)
        self.assertNotIn("Roads Committee", text)
        self.assertTrue((self.dir / "out" / "alert.html").read_text(encoding="utf-8").startswith("<!DOCTYPE html>"))

    def test_nothing_new_writes_nothing(self):
        code, said = self.run_cli("--since", "2027-03-23T12:00:00+00:00", *self.base[2:])
        self.assertEqual(code, 0)
        self.assertIn("nothing new", said)
        self.assertFalse((self.dir / "out").exists())

    def test_a_choice_that_is_not_a_board_or_an_issue_is_refused(self):
        with self.assertRaises(SystemExit) as ctx:
            self.run_cli(*self.base, "--follow", "issue:parking")
        self.assertIn("issue:parking", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
