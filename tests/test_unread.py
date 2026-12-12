"""The list of meetings skipped because their agenda could not be read.

Run: python -m unittest discover tests
"""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

from engine import unread
from engine.config import InstanceConfig
from helpers import raw_instance

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


class UnreadTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.file = Path(self.tmp.name) / "unread_agendas.json"
        patch = mock.patch.object(unread, "UNREAD_FILE", self.file)
        patch.start()
        self.addCleanup(patch.stop)

    def saved(self) -> dict:
        return json.loads(self.file.read_text(encoding="utf-8"))

    def later(self, hours: int) -> datetime:
        return datetime.fromtimestamp(T0.timestamp() + hours * 3600, tz=timezone.utc)

    def test_the_first_skip_is_noted_once_with_the_date_in_one_form(self):
        unread.note("kw_1", "Village Board - 2026-11-23", "village", "20261123", "https://v.example/1", now=T0)
        unread.note("kw_1", "Village Board - 2026-11-23", "village", "20261123", "https://v.example/1",
                    now=self.later(8))
        unread.note("rv_2", "Plan Commission - 2026-11-30", "village", "2026-11-30", "", now=T0)
        self.assertEqual(self.saved()["kw_1"]["first_seen"], T0.isoformat(timespec="seconds"))
        self.assertEqual(self.saved()["kw_1"]["date"], "2026-11-23")
        self.assertEqual(self.saved()["rv_2"]["date"], "2026-11-30")

    def test_nothing_is_reported_in_the_first_day(self):
        unread.note("kw_1", "Village Board", "village", "2026-11-23", "", now=T0)
        self.assertEqual(unread.waiting({}, set(), now=self.later(23)), [])
        got = unread.waiting({}, set(), now=self.later(25))
        self.assertEqual([(m["id"], m["age_hours"]) for m in got], [("kw_1", 25)])

    def test_a_meeting_still_ahead_is_not_reported_until_its_day(self):
        unread.note("rv_9", "Village Board", "village", "2026-12-14", "", now=T0)
        self.assertEqual(unread.waiting({}, set(), now=self.later(48)), [])
        self.assertEqual(len(unread.waiting({}, set(), now=self.later(24 * 13))), 1)

    def test_a_meeting_leaves_when_processed_dismissed_or_old(self):
        unread.note("kw_1", "A", "village", "2026-11-23", "", now=T0)
        unread.note("kw_2", "B", "village", "2026-11-24", "", now=T0)
        unread.note("kw_3", "C", "village", "2026-09-01", "", now=T0)
        unread.note("kw_4", "D", "village", "2026-11-25", "", now=T0)
        got = unread.waiting({"kw_1": {}}, {"kw_2"}, now=self.later(30))
        self.assertEqual([m["id"] for m in got], ["kw_4"])
        self.assertEqual(list(self.saved()), ["kw_4"])

    def test_an_unreadable_file_is_an_empty_list(self):
        self.file.write_text("{not json", encoding="utf-8")
        self.assertEqual(unread.waiting({}, set(), now=T0), [])

    def test_the_issue_names_the_board_and_says_when_it_is_hidden(self):
        raw = raw_instance()
        raw["jurisdictions"][0]["hidden"] = True
        cfg = InstanceConfig(raw, Path("instance.json"))
        key = cfg.jurisdictions[0].key
        body = unread.render_markdown(cfg, [{"id": "kw_1", "title": "Village Board - 2026-11-23", "source": key,
                                            "date": "2026-11-23", "url": "https://v.example/1", "age_hours": 30}])
        self.assertIn(f"**{cfg.jurisdictions[0].name}** (hidden board): [Village Board - 2026-11-23](https://v.example/1)", body)
        self.assertIn("`kw_1`", body)
        self.assertIn("skip_ids", body)


if __name__ == "__main__":
    unittest.main()
