"""A student expulsion hearing is never on the upcoming list.

Run: python -m unittest discover tests
"""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest import mock

from engine import upcoming
from engine.config import InstanceConfig
from helpers import raw_instance


class UpcomingTest(unittest.TestCase):
    def test_the_hearing_is_left_off_and_the_rest_kept(self):
        raw = raw_instance()
        raw["jurisdictions"].append({
            "key": "district", "name": "Elm School District", "short": "SCHOOL", "accent": "#666666",
            "video": None, "agendas": {"adapter": "diligent", "base": "https://schools.example",
                                       "portal": "https://schools.example/Portal"}})
        cfg = InstanceConfig(raw, Path("instance.json"))
        adapter = mock.Mock()
        adapter.fetch_upcoming.return_value = [
            {"date": "2027-01-05", "time": "5:00 PM", "name": "Student Expulsion Hearing", "url": "", "source": "district"},
            {"date": "2027-01-12", "time": "6:00 PM", "name": "Regular Board Meeting", "url": "", "source": "district"}]
        with mock.patch.object(upcoming, "for_jurisdiction", return_value=adapter):
            rows = upcoming.fetch_for_jurisdiction(cfg, "district")
        self.assertEqual([r["name"] for r in rows], ["Regular Board Meeting"])


if __name__ == "__main__":
    unittest.main()
