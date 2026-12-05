"""An account that refuses calls (out of credit, a rejected key) is named,
noted for the operator, and not asked again. No network.

Run: python -m unittest discover tests
"""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import anthropic
import httpx

from engine import account, claude
from engine.errors import ClaudeAccountError

CREDIT = ("Your credit balance is too low to access the Anthropic API. Please go to Plans & "
          "Billing to upgrade or purchase credits.")


def _status_error(cls, status: int, message: str):
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    return cls(message, response=httpx.Response(status, request=request), body=None)


def _reply(text="{}"):
    return SimpleNamespace(content=[SimpleNamespace(text=text)], stop_reason="end_turn",
                           usage=SimpleNamespace(input_tokens=10, output_tokens=5))


class AccountTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "data" / "claude_account.json"
        for target, value in ((account, {"ACCOUNT_FILE": self.file}), (claude, {"_refused": None})):
            for name, v in value.items():
                p = mock.patch.object(target, name, v)
                p.start()
                self.addCleanup(p.stop)
        p = mock.patch.object(claude.costs, "record")
        p.start()
        self.addCleanup(p.stop)

    def ask(self, *results):
        client = mock.Mock()
        client.messages.create.side_effect = list(results)
        with mock.patch.object(claude, "_get_client", return_value=client), \
                mock.patch.object(claude.time, "sleep"):
            try:
                out = [claude.call_claude(model="claude-haiku-4-5", max_tokens=50, prompt="x", meeting_id="m",
                                          jurisdiction="county", purpose="test")]
            except Exception as e:
                out = [e]
        return out[0], client.messages.create.call_count


class RefusalTest(AccountTestCase):
    def test_reasons(self):
        self.assertEqual(account.refusal_reason(400, CREDIT), "credit")
        self.assertEqual(account.refusal_reason(401, "invalid x-api-key"), "key")
        self.assertEqual(account.refusal_reason(403, "permission"), "key")
        self.assertIsNone(account.refusal_reason(400, "max_tokens: 9999999 > 64000"))
        self.assertIsNone(account.refusal_reason(404, "model not found"))

    def test_out_of_credit_is_named_noted_and_not_asked_again(self):
        got, calls = self.ask(_status_error(anthropic.BadRequestError, 400, CREDIT))
        self.assertIsInstance(got, ClaudeAccountError)
        self.assertEqual((got.reason, calls), ("credit", 1))
        entry = account.status()
        self.assertEqual((entry["reason"], entry["refusals"]), ("credit", 1))
        self.assertIn("credit balance", entry["message"])
        again, calls = self.ask(_reply())
        self.assertIs(again, got, "the same process does not ask a second time")
        self.assertEqual(calls, 0)

    def test_a_rejected_key_is_the_other_reason(self):
        got, _ = self.ask(_status_error(anthropic.AuthenticationError, 401, "invalid x-api-key"))
        self.assertEqual(got.reason, "key")
        self.assertEqual(account.status()["reason"], "key")

    def test_another_bad_request_is_not_an_account_problem(self):
        got, _ = self.ask(_status_error(anthropic.BadRequestError, 400, "prompt is too long"))
        self.assertIsInstance(got, anthropic.BadRequestError)
        self.assertIsNone(account.status())
        text, calls = self.ask(_reply("ok"))
        self.assertEqual((text, calls), ("ok", 1))

    def test_the_next_accepted_call_clears_the_note(self):
        t0 = datetime(2026, 12, 2, 21, 41, tzinfo=timezone.utc)
        account.note_refused("credit", CREDIT, now=t0)
        account.note_refused("credit", CREDIT, now=datetime(2026, 12, 4, 1, 11, tzinfo=timezone.utc))
        entry = account.status()
        self.assertEqual((entry["refused_since"], entry["refusals"]), (t0.isoformat(timespec="seconds"), 2))
        self.assertEqual(entry["last_refused"], "2026-12-04T01:11:00+00:00")
        text, _ = self.ask(_reply("ok"))                 # a later run, the balance restored
        self.assertEqual(text, "ok")
        self.assertIsNone(account.status())
        self.assertFalse(self.file.exists())


class IssueBodyTest(AccountTestCase):
    def test_body_says_what_stopped_and_how_to_fix_it(self):
        account.note_refused("credit", CREDIT, now=datetime(2026, 12, 2, 21, 41, tzinfo=timezone.utc))
        body = account.render_markdown(account.status())
        self.assertIn("out of credit", body)
        self.assertIn("auto-reload", body)
        self.assertIn("2026-12-02T21:41:00+00:00", body)
        self.assertIn("nothing new is summarized", body)
        account.note_refused("key", "invalid x-api-key")
        self.assertIn("ANTHROPIC_API_KEY", account.render_markdown(account.status()))

    def test_an_unreadable_file_reads_as_no_refusal(self):
        self.file.parent.mkdir(parents=True)
        self.file.write_text("{not json", encoding="utf-8")
        self.assertIsNone(account.status())


if __name__ == "__main__":
    unittest.main()
