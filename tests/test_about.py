"""The "How this works" page. No network.

Run: python -m unittest discover tests
"""

from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path

from engine import about
from engine.config import InstanceConfig
from engine.errors import ConfigError
from helpers import make_config, raw_instance

BASE = "https://pages.example/tracker"
TODAY = date(2026, 12, 6)
STATE = {"processed": {
    "m1": {"title": "Common Council - 2026-11-10", "source": "city", "meeting_date": "20261110"},
    "t1": {"title": "Town Board - 2026-11-12", "source": "town", "meeting_date": "20261112"},
}}
LOG = [
    {"id": "m1", "find": "Jane Roe of 12 Elm St.", "replace": "a resident", "date": "2026-11-17", "kind": "privacy", "note": "n"},
    {"id": "m1", "find": "4-3", "replace": "5-2", "date": "2026-11-20", "kind": "correction", "note": "n"},
    {"id": "t1", "find": "x", "replace": "y", "date": "2026-11-21", "kind": "correction", "note": "n"},
    {"id": "gone", "find": "x", "replace": "y", "date": "2026-10-02", "kind": "correction", "note": "n"},
]


def cfg(**instance):
    raw = raw_instance(**instance)
    raw["jurisdictions"][4]["hidden"] = True                        # "town" is under review
    raw["seo"] = {"pages_base_url": BASE}
    return InstanceConfig(raw, Path("instance.json"))


def page(c=None, **kw):
    return about.render(c or cfg(corrections_email="editor@ledger.example"), BASE, False, today=TODAY,
                        corrections=LOG, state=STATE, **kw)


class AboutTest(unittest.TestCase):
    def test_names_the_public_boards_and_never_a_hidden_one(self):
        text = page()
        c = cfg()
        for j in c.jurisdictions:
            (self.assertNotIn if j.key == "town" else self.assertIn)(f"<li>{j.name}</li>", text)

    def test_the_log_lists_date_meeting_and_kind_but_never_the_text_of_a_fix(self):
        text = page()
        self.assertIn("November 20, 2026", text)
        self.assertIn(f'<a href="{BASE}/meetings/m1/">Common Council - 2026-11-10</a>', text)
        self.assertIn("A name or detail withheld", text)
        self.assertNotIn("Jane Roe", text)
        self.assertNotIn("12 Elm", text)
        self.assertNotIn("Town Board", text, "a hidden board's fixes are not listed")
        self.assertIn("A meeting no longer on file", text)
        self.assertIn("3 errors fixed and 1 name or detail withheld", text)
        self.assertIn("mailto:editor@ledger.example", text)

    def test_review_is_claimed_only_in_the_newsrooms_own_words(self):
        self.assertNotIn("before it is published", page())
        note = "The publisher reads every summary within a day of its posting."
        self.assertIn(f"<p>{note}</p>", page(cfg(review_note=note)))
        for bad in ("", "   ", 5):
            with self.assertRaises(ConfigError):
                make_config(review_note=bad)

    def test_coverage_is_last_calendar_month(self):
        text = page()
        self.assertIn("For November 1, 2026 to November 30, 2026, counted from the tracker's own records on December 6, 2026.", text)
        self.assertIn("<th>With a summary of what happened</th>", text)

    def test_write_puts_the_page_under_about_and_noindex_is_honoured(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = about.write(cfg(), Path(tmp), BASE, True, today=TODAY, corrections=[], state={"processed": {}})
            self.assertEqual(out, Path(tmp) / "about" / "index.html")
            text = out.read_text(encoding="utf-8")
        self.assertIn('<meta name="robots" content="noindex, nofollow">', text)
        self.assertIn("No fixes have been logged yet.", text)
        self.assertIn(f'<link rel="canonical" href="{BASE}/about/">', text)


if __name__ == "__main__":
    unittest.main()
