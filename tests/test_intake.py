"""The intake adapter: agendas and minutes a person saves into a folder. No network.

Run: python -m unittest discover tests
"""

from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from engine.adapters import get_adapter, intake
from engine.config import (AGENDA_ADAPTERS, MINUTES_ADAPTERS, PORTAL_ADAPTERS, PORTAL_PREFIX, InstanceConfig)
from engine.errors import AdapterStructureError, ConfigError
from engine.previews import _AGENDA_TEXT
from helpers import raw_instance

PORTAL = "https://www.example.gov/meetings"
AGENDA = "CITY COUNCIL AGENDA\n1. Call to order\n2. Resolution to buy a plow truck for $212,000\n" + "3. Adjourn\n" * 12
MINUTES = "CITY COUNCIL MINUTES\nMotion by Alder Smith to buy the plow truck. Carried 5-1.\n" + "Adjourned.\n" * 12


class _Today(date):
    @classmethod
    def today(cls):
        return cls(2026, 12, 12)


class IntakeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "intake" / "city"
        self.folder.mkdir(parents=True)
        self.cfg = {"adapter": "intake", "folder": str(self.folder), "portal": PORTAL, "fallback_rules": [
            {"name": "City Council", "weekday": 1, "nth": 2, "time": "6:00 PM"}]}
        for p in (mock.patch("engine.adapters.intake.date", _Today),
                  mock.patch("engine.adapters.rule_schedule.date", _Today)):
            p.start()
            self.addCleanup(p.stop)

    def save(self, name, text=AGENDA):
        (self.folder / name).write_text(text, encoding="utf-8")

    def quiet(self, fn, *args):
        with mock.patch("builtins.print"):
            return fn(*args)

    def test_a_held_meeting_is_listed_and_read(self):
        self.save("2026-12-08 City Council agenda.txt")
        self.save("2026-12-08 City Council minutes.txt", MINUTES)
        self.save("2026-12-01 Plan Commission agenda.txt")
        self.save("README.md", "how to")
        rows = intake.list_recent(self.cfg, date(2026, 12, 1))
        self.assertEqual([(r["date"], r["name"]) for r in rows],
                         [("2026-12-08", "City Council"), ("2026-12-01", "Plan Commission")])
        self.assertRegex(rows[0]["id"], r"^20261208\d{6}$")
        self.assertEqual(rows[0]["url"], f"{PORTAL}#in{rows[0]['id']}")
        self.assertIn("plow truck for $212,000", intake.fetch_agenda_text(self.cfg, rows[0]["url"]))
        self.assertIn("Carried 5-1", intake.fetch_minutes_text(self.cfg, rows[0]["url"]))
        self.assertIsNone(intake.fetch_minutes_text(self.cfg, rows[1]["url"]), "no minutes saved yet")
        self.assertIsNone(intake.fetch_agenda_text(self.cfg, PORTAL), "a projected meeting links to the portal")

    def test_the_id_does_not_change_with_spacing_case_or_the_time(self):
        self.save("2026-12-08 City Council agenda.txt")
        first = intake.list_recent(self.cfg, date(2026, 12, 1))[0]["id"]
        (self.folder / "2026-12-08 City Council agenda.txt").rename(self.folder / "2026-12-08 6pm  city council AGENDA.TXT")
        self.assertEqual(intake.list_recent(self.cfg, date(2026, 12, 1))[0]["id"], first)

    def test_meetings_before_the_start_or_after_today_are_not_recent(self):
        self.save("2026-11-10 City Council agenda.txt")
        self.save("2026-12-15 City Council agenda.txt")
        self.assertEqual(intake.list_recent(self.cfg, date(2026, 12, 1)), [])

    def test_upcoming_has_saved_agendas_with_their_time_then_the_rule(self):
        self.save("2026-12-15 5.30pm Plan Commission agenda.txt")
        self.save("2026-12-16 Board of Review minutes.txt", MINUTES)
        up = self.quiet(intake.fetch_upcoming, self.cfg, "city", 45)
        self.assertEqual([(m["date"], m["time"], m["name"]) for m in up],
                         [("2026-12-15", "5:30 PM", "Plan Commission"), ("2027-01-12", "6:00 PM", "City Council")])
        self.assertTrue(up[0]["url"].startswith(f"{PORTAL}#in"))
        self.assertEqual(up[0]["source"], "city")

    def test_a_saved_agenda_covers_the_rule_for_its_day(self):
        self.save("2027-01-12 City Council agenda.txt")
        up = self.quiet(intake.fetch_upcoming, self.cfg, "city", 45)
        self.assertEqual([(m["date"], m["name"]) for m in up], [("2027-01-12", "City Council")])

    def test_a_misnamed_file_stops_the_run_and_is_named(self):
        self.save("City Council agenda Dec 8.txt")
        with self.assertRaises(AdapterStructureError) as e:
            intake.list_recent(self.cfg, date(2026, 12, 1))
        self.assertIn("City Council agenda Dec 8.txt", str(e.exception))
        (self.folder / "City Council agenda Dec 8.txt").unlink()
        self.save("2026-13-40 City Council agenda.txt")
        with self.assertRaises(AdapterStructureError):
            intake.list_recent(self.cfg, date(2026, 12, 1))

    def test_two_files_for_one_document_stop_the_run(self):
        self.save("2026-12-08 City Council agenda.txt")
        self.save("2026-12-08 City Council agenda.pdf")
        with self.assertRaises(AdapterStructureError):
            intake.list_recent(self.cfg, date(2026, 12, 1))

    def test_a_file_with_no_text_reads_as_nothing(self):
        self.save("2026-12-08 City Council agenda.txt", "scan")
        url = intake.list_recent(self.cfg, date(2026, 12, 1))[0]["url"]
        self.assertIsNone(self.quiet(intake.fetch_agenda_text, self.cfg, url))

    def test_no_folder_yet_is_no_meetings(self):
        cfg = dict(self.cfg, folder=str(self.folder / "missing"), fallback_rules=[])
        self.assertEqual(intake.list_recent(cfg, date(2026, 12, 1)), [])
        self.assertEqual(self.quiet(intake.fetch_upcoming, cfg, "city", 45), [])


class RegistrationTest(unittest.TestCase):
    def test_it_is_a_portal_adapter_that_reads_minutes_and_gets_previews(self):
        self.assertIs(get_adapter("intake"), intake)
        for group in (AGENDA_ADAPTERS, PORTAL_ADAPTERS, MINUTES_ADAPTERS, PORTAL_PREFIX, _AGENDA_TEXT):
            self.assertIn("intake", group)
        self.assertEqual(PORTAL_PREFIX["intake"], "in")

    def _config(self, **agendas):
        raw = raw_instance()
        j = raw["jurisdictions"][0]
        j["video"] = None
        j["agendas"] = {"adapter": "intake", "portal": PORTAL, "folder": "intake/city", **agendas}
        return InstanceConfig(raw, Path("instance.json"))

    def test_the_folder_must_be_inside_the_repo(self):
        self._config()
        for folder in ("../elsewhere", "/etc", "C:/Users", "intake/../.."):
            with self.assertRaises(ConfigError, msg=folder):
                self._config(folder=folder)
        with self.assertRaises(ConfigError):
            self._config(fetch_from="residential")


class SharedNamingTest(unittest.TestCase):
    """townweb.meeting_name and merge_rules, which heygov and intake also use."""

    def test_a_title_that_names_the_body_in_other_words_is_not_doubled(self):
        from engine.adapters.townweb import meeting_name
        self.assertEqual(meeting_name("Planning Commission", "Plan Commission"), "Planning Commission")
        self.assertEqual(meeting_name("Public Hearing", "Plan Commission"), "Plan Commission: Public Hearing")
        self.assertEqual(meeting_name("Special Town Meeting", "Town Board"), "Town Board: Special Town Meeting")

    def test_a_posted_meeting_with_no_time_takes_its_own_rules_time_and_no_other(self):
        from engine.adapters.townweb import merge_rules
        cfg = {"portal": PORTAL, "fallback_rules": [{"name": "Town Board Meeting", "weekday": 0, "nth": 2, "time": "7:00 PM"}]}
        posted = [{"date": "2026-12-14", "time": "", "name": "Town Board Meeting", "url": "u", "source": "t"},
                  {"date": "2026-12-14", "time": "", "name": "Budget Hearing and Town Board Meeting", "url": "u", "source": "t"}]
        with mock.patch("engine.adapters.rule_schedule.date", _Today), mock.patch("builtins.print"):
            out = merge_rules(posted, [], cfg, "t", 10)
        self.assertEqual([(m["name"], m["time"]) for m in out],
                         [("Budget Hearing and Town Board Meeting", ""), ("Town Board Meeting", "7:00 PM")])


if __name__ == "__main__":
    unittest.main()
