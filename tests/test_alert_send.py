"""Handing the alert email to Brevo: the marks around each item, the lists it
goes to, the record of sends. No network: every call to Brevo is mocked.

Run: python -m unittest discover tests
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from engine import alert_send as snd
from engine.config import InstanceConfig
from engine.errors import AlertSendError, ConfigError
from helpers import raw_instance

TODAY = date(2027, 3, 23)
ISSUES = [{"key": "roads", "label": "Roads & Transportation"}, {"key": "budget", "label": "Budgets & Spending"}]
ALERTS = {"service": "brevo", "sender_name": "Riverton Ledger", "sender_email": "alerts@ledger.example",
          "postal_address": "1 Main St., Riverton, WI 54000",
          "segments": {"board:county": 3, "board:schools": 4, "issue:roads": 9}}


def cfg(**alerts) -> InstanceConfig:
    raw = raw_instance()
    raw["issues"] = ISSUES
    raw["alerts"] = {**ALERTS, **alerts}
    return InstanceConfig(raw, Path("instance.json"))


def entry(i: str, source: str = "county", issues=("roads",), **kw) -> dict:
    return {"id": i, "kind": "agenda", "source": source, "board": "Riverton County", "meeting": "Roads Committee",
            "date": "2027-03-24", "time": "5:30 PM", "issues": list(issues), "text": "A paving contract.",
            "items": [], "hearings": [], "publicComment": False, "url": "https://county.example/a",
            "first_seen": "2027-03-22T20:00:00+00:00", **kw}


class Answer:
    def __init__(self, status: int, body=None):
        self.status_code = status
        self._body = body
        self.content = b"" if body is None else json.dumps(body).encode()

    def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body


class MarksTest(unittest.TestCase):
    def test_a_name_becomes_the_field_on_the_subscriber_s_record(self):
        self.assertEqual(snd.attribute("board:wausau"), "BOARD_WAUSAU")
        self.assertEqual(snd.attribute("issue:public_safety"), "ISSUE_PUBLIC_SAFETY")

    def test_an_item_is_shown_to_anyone_who_ticked_its_board_or_one_of_its_issues(self):
        out = snd.wrap(entry("a", issues=("roads", "budget")), "<div>x</div>", "html")
        self.assertEqual(out, "{% if contact.BOARD_COUNTY or contact.ISSUE_ROADS or contact.ISSUE_BUDGET %}"
                              "<div>x</div>{% endif %}")


class CampaignTest(unittest.TestCase):
    def test_it_goes_to_the_lists_of_what_its_items_match_each_once(self):
        made = snd.campaign(cfg(), [entry("a"), entry("b", source="schools", issues=("roads",))], TODAY)
        body = made["body"]
        self.assertEqual(body["recipients"], {"segmentIds": [3, 4, 9]})
        self.assertEqual(made["audience"], ["board:county", "board:schools", "issue:roads"])
        self.assertEqual(made["ids"], ["a", "b"])
        self.assertEqual(body["sender"], {"name": "Riverton Ledger", "email": "alerts@ledger.example"})
        self.assertEqual(body["name"], "Meeting alerts 2027-03-23")
        self.assertNotIn("replyTo", body)

    def test_the_message_carries_the_marks_the_footer_links_and_the_postal_address(self):
        html = snd.campaign(cfg(reply_to="editor@ledger.example"), [entry("a")], TODAY)["body"]["htmlContent"]
        self.assertEqual(html.count("{% if contact.BOARD_COUNTY or contact.ISSUE_ROADS %}"), 1)
        self.assertEqual(html.count("{% endif %}"), 1)
        self.assertIn('href="{{ unsubscribe }}"', html)
        self.assertIn('href="{{ update_profile }}"', html)
        self.assertIn("Riverton Ledger, 1 Main St., Riverton, WI 54000", html)

    def test_an_issue_with_no_list_is_not_in_the_audience(self):
        made = snd.campaign(cfg(), [entry("a", issues=("budget",))], TODAY)
        self.assertEqual(made["body"]["recipients"], {"segmentIds": [3]})
        self.assertEqual(made["audience"], ["board:county"])

    def test_a_test_send_goes_to_the_one_list_named(self):
        body = snd.campaign(cfg(), [entry("a")], TODAY, test_list=7)["body"]
        self.assertEqual(body["recipients"], {"listIds": [7]})
        self.assertTrue(body["name"].endswith("(test)"))

    def test_text_brevo_would_read_as_a_mark_stops_the_send(self):
        with self.assertRaises(AlertSendError) as caught:
            snd.campaign(cfg(), [entry("a", text="Resolution {{ 12 }} passed.")], TODAY)
        self.assertIn("a", str(caught.exception))

    def test_an_item_no_list_could_reach_is_left_out(self):
        kept = snd.reachable(cfg(segments={"issue:roads": 9}),
                             [entry("a"), entry("b", issues=("budget",))])
        self.assertEqual([e["id"] for e in kept], ["a"])


class SendTest(unittest.TestCase):
    def test_create_then_send_now_with_the_key_in_the_header_only(self):
        with mock.patch.object(snd.requests, "post", side_effect=[Answer(201, {"id": 41}), Answer(204)]) as post:
            self.assertEqual(snd.send({"name": "x"}, "KEY"), 41)
        first, second = post.call_args_list
        self.assertEqual(first.args[0], "https://api.brevo.com/v3/emailCampaigns")
        self.assertEqual(first.kwargs["json"], {"name": "x"})
        self.assertEqual(second.args[0], "https://api.brevo.com/v3/emailCampaigns/41/sendNow")
        self.assertEqual(first.kwargs["headers"]["api-key"], "KEY")

    def test_a_refusal_says_what_brevo_said_and_never_the_key(self):
        with mock.patch.object(snd.requests, "post", return_value=Answer(401, {"message": "Key not found"})):
            with self.assertRaises(AlertSendError) as caught:
                snd.send({"name": "x"}, "SECRETKEY")
        self.assertIn("Key not found", str(caught.exception))
        self.assertNotIn("SECRETKEY", str(caught.exception))

    def test_a_campaign_made_but_not_sent_is_named_as_a_draft(self):
        with mock.patch.object(snd.requests, "post",
                               side_effect=[Answer(201, {"id": 41}), Answer(402, {"message": "No credits"})]):
            with self.assertRaises(AlertSendError) as caught:
                snd.send({"name": "x"}, "KEY")
        self.assertIn("Campaign 41", str(caught.exception))
        self.assertIn("draft", str(caught.exception))


class RunTest(unittest.TestCase):
    def run_cli(self, *argv, feed=None, record=None, key="KEY", config=None, post=None):
        with tempfile.TemporaryDirectory() as tmp:
            feed_path, record_path = Path(tmp) / "alerts.json", Path(tmp) / "alerts_sent.json"
            feed_path.write_text(json.dumps({"entries": feed or [], "seen": {}}), encoding="utf-8")
            if record is not None:
                record_path.write_text(record if isinstance(record, str) else json.dumps(record), encoding="utf-8")
            out, err = io.StringIO(), io.StringIO()
            env = {"BREVO_API_KEY": key} if key else {}
            with mock.patch.object(snd, "load_instance", return_value=config or cfg()), \
                 mock.patch.object(snd, "utf8_console"), \
                 mock.patch.object(snd.requests, "post", side_effect=post or []) as posted, \
                 mock.patch.dict(os.environ, env, clear=True), \
                 mock.patch.object(sys, "argv", ["alert_send", "--feed", str(feed_path), "--record", str(record_path),
                                                 "--today", "2027-03-23", *argv]), \
                 contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = snd.main()
            try:
                saved = json.loads(record_path.read_text(encoding="utf-8")) if record_path.exists() else None
            except ValueError:
                saved = "unreadable"
        return code, out.getvalue(), err.getvalue(), posted, saved

    def test_a_send_is_recorded_without_any_address(self):
        code, out, _, posted, saved = self.run_cli(
            "--since", "2027-03-22T00:00:00+00:00", feed=[entry("a")],
            post=[Answer(201, {"id": 41}), Answer(204)])
        self.assertEqual(code, 0)
        self.assertEqual(posted.call_count, 2)
        self.assertEqual(saved["sends"][0]["campaign"], 41)
        self.assertEqual(saved["sends"][0]["ids"], ["a"])
        self.assertEqual(saved["sends"][0]["audience"], ["board:county", "issue:roads"])
        self.assertEqual(saved["last_sent"], saved["sends"][0]["at"])
        self.assertNotIn("@", json.dumps(saved))

    def test_the_next_send_starts_at_the_last_and_never_repeats_an_entry(self):
        record = {"last_sent": "2027-03-22T00:00:00+00:00",
                  "sends": [{"at": "2027-03-22T00:00:00+00:00", "campaign": 40, "ids": ["a"], "audience": []}]}
        code, out, _, posted, saved = self.run_cli(
            feed=[entry("a"), entry("b")], record=record, post=[Answer(201, {"id": 41}), Answer(204)])
        self.assertEqual(code, 0)
        self.assertEqual(saved["sends"][-1]["ids"], ["b"])
        self.assertEqual(len(saved["sends"]), 2)

    def test_the_first_send_must_say_where_it_starts(self):
        code, _, err, posted, saved = self.run_cli(feed=[entry("a")])
        self.assertEqual(code, 1)
        self.assertIn("--since is required", err)
        self.assertEqual(posted.call_count, 0)
        self.assertIsNone(saved)

    # ── the workflow's call ──────────────────────────────────────────────
    # America/Chicago is UTC-5 on these dates: 11:00 UTC is 6:00 a.m.
    RECORD = {"last_sent": "2027-03-22T12:00:00+00:00",
              "sends": [{"at": "2027-03-22T12:00:00+00:00", "campaign": 40, "ids": ["a"], "audience": []}]}

    def test_going_live_sets_the_starting_point_and_sends_nothing(self):
        code, out, _, posted, saved = self.run_cli("--scheduled", "--now", "2027-03-23T15:00:00+00:00",
                                                   feed=[entry("a")])
        self.assertEqual(code, 0)
        self.assertEqual(posted.call_count, 0)
        self.assertEqual(saved, {"last_sent": "2027-03-23T15:00:00+00:00", "sends": []})

    def test_a_scheduled_send_waits_for_the_morning_hour(self):
        code, out, _, posted, saved = self.run_cli("--scheduled", "--now", "2027-03-23T10:59:00+00:00",
                                                   feed=[entry("b")], record=self.RECORD)
        self.assertEqual((code, posted.call_count), (0, 0))
        self.assertIn("before 6:00", out)
        self.assertEqual(saved, self.RECORD)

    def test_the_first_run_after_the_hour_sends(self):
        code, out, _, posted, saved = self.run_cli("--scheduled", "--now", "2027-03-23T11:00:00+00:00",
                                                   feed=[entry("b")], record=self.RECORD,
                                                   post=[Answer(201, {"id": 41}), Answer(204)])
        self.assertEqual(code, 0)
        self.assertEqual(saved["sends"][-1]["ids"], ["b"])
        self.assertEqual(saved["last_sent"], "2027-03-23T11:00:00+00:00")

    def test_one_email_a_local_day(self):
        record = {"last_sent": "2027-03-23T11:00:00+00:00",
                  "sends": self.RECORD["sends"] + [{"at": "2027-03-23T11:00:00+00:00", "campaign": 41,
                                                    "ids": ["b"], "audience": []}]}
        late = entry("c", first_seen="2027-03-23T14:00:00+00:00")
        code, out, _, posted, saved = self.run_cli("--scheduled", "--now", "2027-03-23T19:00:00+00:00",
                                                   feed=[late], record=record)
        self.assertEqual((code, posted.call_count), (0, 0))
        self.assertIn("already went out", out)
        # 04:00 UTC on the 24th is still the evening of the 23rd in Chicago
        code, out, _, posted, _ = self.run_cli("--scheduled", "--now", "2027-03-24T04:00:00+00:00",
                                               feed=[late], record=record)
        self.assertEqual(posted.call_count, 0)
        code, out, _, posted, saved = self.run_cli("--scheduled", "--now", "2027-03-24T13:00:00+00:00", "--today",
                                                   "2027-03-24", feed=[late], record=record,
                                                   post=[Answer(201, {"id": 42}), Answer(204)])
        self.assertEqual(saved["sends"][-1]["ids"], ["c"])

    def test_a_morning_with_nothing_new_leaves_the_day_open(self):
        code, out, _, posted, saved = self.run_cli("--scheduled", "--now", "2027-03-23T11:00:00+00:00",
                                                   feed=[], record=self.RECORD)
        self.assertEqual((code, posted.call_count), (0, 0))
        self.assertIn("nothing new", out)
        self.assertEqual(saved, self.RECORD)

    def test_a_scheduled_send_with_no_key_fails_and_sets_nothing(self):
        code, _, err, posted, saved = self.run_cli("--scheduled", feed=[entry("a")], key="")
        self.assertEqual(code, 1)
        self.assertIn("BREVO_API_KEY", err)
        self.assertIsNone(saved)

    def test_the_hour_is_the_instance_s(self):
        code, out, _, posted, _ = self.run_cli("--scheduled", "--now", "2027-03-23T11:00:00+00:00",
                                               feed=[entry("b")], record=self.RECORD, config=cfg(send_hour=7))
        self.assertEqual(posted.call_count, 0)
        self.assertIn("before 7:00", out)

    def test_nothing_new_is_no_email(self):
        code, out, _, posted, saved = self.run_cli("--since", "2027-03-23T00:00:00+00:00", feed=[entry("a")])
        self.assertEqual(code, 0)
        self.assertIn("nothing new", out)
        self.assertEqual(posted.call_count, 0)

    def test_a_dry_run_calls_no_one_and_records_nothing(self):
        code, out, _, posted, saved = self.run_cli("--dry-run", "--since", "2027-03-22T00:00:00+00:00",
                                                   feed=[entry("a")], key="")
        self.assertEqual(code, 0)
        self.assertIn("nothing sent", out)
        self.assertEqual(posted.call_count, 0)
        self.assertIsNone(saved)

    def test_no_key_stops_before_any_call(self):
        code, _, err, posted, saved = self.run_cli("--since", "2027-03-22T00:00:00+00:00", feed=[entry("a")], key="")
        self.assertEqual(code, 1)
        self.assertIn("BREVO_API_KEY", err)
        self.assertEqual(posted.call_count, 0)

    def test_a_test_send_records_nothing(self):
        code, _, _, posted, saved = self.run_cli("--test-list", "7", "--since", "2027-03-22T00:00:00+00:00",
                                                 feed=[entry("a")], post=[Answer(201, {"id": 41}), Answer(204)])
        self.assertEqual(code, 0)
        self.assertEqual(posted.call_args_list[0].kwargs["json"]["recipients"], {"listIds": [7]})
        self.assertIsNone(saved)

    def test_an_unreadable_record_stops_the_send(self):
        code, _, err, posted, _ = self.run_cli(feed=[entry("a")], record="{not json")
        self.assertEqual(code, 1)
        self.assertIn("record of sends", err)
        self.assertEqual(posted.call_count, 0)

    def test_a_failed_send_records_nothing(self):
        code, _, err, _, saved = self.run_cli("--since", "2027-03-22T00:00:00+00:00", feed=[entry("a")],
                                              post=[Answer(201, {"id": 41}), Answer(402, {"message": "No credits"})])
        self.assertEqual(code, 1)
        self.assertIn("No credits", err)
        self.assertIsNone(saved)

    def test_an_instance_with_no_alerts_block_does_nothing(self):
        raw = raw_instance()
        code, out, _, posted, _ = self.run_cli(feed=[entry("a")], config=InstanceConfig(raw, Path("instance.json")))
        self.assertEqual(code, 0)
        self.assertIn("no 'alerts' block", out)
        self.assertEqual(posted.call_count, 0)


class ConfigTest(unittest.TestCase):
    def bad(self, **alerts):
        with self.assertRaises(ConfigError) as caught:
            cfg(**alerts)
        return str(caught.exception)

    def test_only_a_known_board_or_issue_may_have_a_list(self):
        self.assertIn("board:nowhere", self.bad(segments={"board:nowhere": 3}))

    def test_a_list_id_is_a_positive_whole_number(self):
        self.assertIn("segment id", self.bad(segments={"board:county": "3"}))
        self.assertIn("segment id", self.bad(segments={"board:county": 0}))

    def test_the_send_hour_is_a_whole_hour_of_the_day(self):
        for bad in (24, -1, 6.5, "6", True):
            self.bad(send_hour=bad)

    def test_the_sender_and_postal_address_are_required(self):
        self.assertIn("sender_email", self.bad(sender_email="not an address"))
        self.assertIn("postal_address", self.bad(postal_address=" "))
        self.assertIn("service", self.bad(service="mailchimp"))


if __name__ == "__main__":
    unittest.main()
