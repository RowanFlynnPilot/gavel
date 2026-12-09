"""A board's published schedule (`agendas.dates` on a rule_schedule board):
the upcoming list, the config check and the coverage check. No network.

Run: python -m unittest discover tests
"""

from __future__ import annotations

import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from engine import coverage, upcoming
from engine.adapters import rule_schedule
from engine.config import InstanceConfig, load_instance
from engine.errors import ConfigError
from helpers import raw_instance

TODAY = date.today()


def _day(offset: int) -> str:
    return (TODAY + timedelta(days=offset)).isoformat()


def cfg(dates, rules=(), scan=False):
    raw = raw_instance()
    county = raw["jurisdictions"][0]
    county["agendas"] = {"adapter": "rule_schedule", "rules": list(rules), "dates": dates}
    if scan:
        county["video"]["scan_descriptions_for_upcoming"] = True
    return InstanceConfig(raw, Path("instance.json"))


class ListedTest(unittest.TestCase):
    DATES = [{"name": "Roads Committee", "time": "9:00 AM", "days": [_day(-3), _day(4), _day(40), _day(90)]},
             {"name": "County Board", "time": "6:00 PM", "days": [_day(4)],
              "url": "https://county.example/board"}]

    def test_only_the_days_in_the_window_oldest_first_with_the_boards_own_time(self):
        rows = rule_schedule.listed(self.DATES, "county", 60, default_url="https://county.example/cal")
        self.assertEqual([(r["date"], r["time"], r["name"]) for r in rows],
                         [(_day(4), "9:00 AM", "Roads Committee"), (_day(4), "6:00 PM", "County Board"),
                          (_day(40), "9:00 AM", "Roads Committee")])
        self.assertEqual(rows[1]["url"], "https://county.example/board")
        self.assertEqual(rows[0]["url"], "https://county.example/cal")
        self.assertEqual({r["source"] for r in rows}, {"county"})

    def test_today_counts_and_nothing_is_projected_past_the_list(self):
        rows = rule_schedule.listed([{"name": "Roads Committee", "time": "9:00 AM", "days": [_day(0)]}], "county", 60)
        self.assertEqual([r["date"] for r in rows], [_day(0)])


class UpcomingTest(unittest.TestCase):
    def test_published_dates_are_the_upcoming_list_in_clock_order_linked_to_the_calendar(self):
        raw = raw_instance()
        raw["jurisdictions"][0]["calendar_url"] = "https://county.example/calendar"
        raw["jurisdictions"][0]["agendas"] = {"adapter": "rule_schedule", "rules": [], "dates": [
            {"name": "Education Committee", "time": "3:00 PM", "days": [_day(2)]},
            {"name": "Roads Committee", "time": "9:00 AM", "days": [_day(2), _day(30)]}]}
        rows = upcoming.fetch_for_jurisdiction(InstanceConfig(raw, Path("instance.json")), "county")
        self.assertEqual([(r["date"], r["time"]) for r in rows],
                         [(_day(2), "9:00 AM"), (_day(2), "3:00 PM"), (_day(30), "9:00 AM")])
        self.assertEqual({r["url"] for r in rows}, {"https://county.example/calendar"})

    def test_a_recording_that_names_the_same_meeting_gives_way_to_the_published_one(self):
        c = cfg([{"name": "Roads Committee", "time": "9:00 AM", "days": [_day(2)]}], scan=True)
        scanned = [
            {"date": _day(2), "time": "", "name": "Riverton County Roads Committee Meeting",
             "url": "https://youtube.example/a", "source": "county"},
            {"date": _day(2), "time": "", "name": "Riverton County Parks Commission",
             "url": "https://youtube.example/b", "source": "county"},
            {"date": _day(9), "time": "", "name": "Riverton County Roads Committee Special Meeting",
             "url": "https://youtube.example/c", "source": "county"},
        ]
        with mock.patch("engine.adapters.youtube.scan_descriptions_for_upcoming", return_value=scanned):
            rows = upcoming.fetch_for_jurisdiction(c, "county")
        self.assertEqual([(r["date"], r["name"], r["time"]) for r in rows], [
            (_day(2), "Riverton County Parks Commission", ""),
            (_day(2), "Roads Committee", "9:00 AM"),
            (_day(9), "Riverton County Roads Committee Special Meeting", ""),
        ])

    def test_rules_still_project_beside_published_dates(self):
        rule = {"name": "Finance Committee", "weekday": TODAY.weekday(), "nth": (TODAY.day - 1) // 7 + 1,
                "time": "5:00 PM"}
        c = cfg([{"name": "Roads Committee", "time": "9:00 AM", "days": [_day(1)]}], rules=[rule])
        names = {r["name"] for r in upcoming.fetch_for_jurisdiction(c, "county")}
        self.assertEqual(names, {"Roads Committee", "Finance Committee"})


class ConfigTest(unittest.TestCase):
    GOOD = {"name": "Roads Committee", "time": "9:00 AM", "days": ["2027-01-07", "2027-02-04"]}

    def test_a_well_formed_schedule_loads(self):
        cfg([self.GOOD, {**self.GOOD, "name": "County Board", "url": "https://county.example"}])

    def test_malformed_entries_are_refused_at_load(self):
        for change, word in (
            ({"days": []}, "non-empty list"),
            ({"days": "2027-01-07"}, "non-empty list"),
            ({"days": ["2027-1-7"]}, "YYYY-MM-DD"),
            ({"days": ["2027-02-30"]}, "YYYY-MM-DD"),
            ({"days": ["2027-01-07", "2027-01-07"]}, "listed twice"),
            ({"time": ""}, "'time'"),
            ({"time": "3 PM"}, "must read like"),
            ({"name": 5}, "'name'"),
            ({"url": 5}, "'url'"),
        ):
            with self.assertRaises(ConfigError, msg=str(change)) as ctx:
                cfg([{**self.GOOD, **change}])
            self.assertIn(word, str(ctx.exception))
        with self.assertRaises(ConfigError):
            cfg("monthly")

    def test_only_a_rule_schedule_board_may_carry_dates(self):
        raw = raw_instance()
        raw["jurisdictions"][1]["agendas"]["dates"] = [self.GOOD]
        with self.assertRaises(ConfigError) as ctx:
            InstanceConfig(raw, Path("instance.json"))
        self.assertIn("only read on a rule_schedule board", str(ctx.exception))

    def test_the_reference_instance_lists_real_weekdays(self):
        county = load_instance().jurisdiction("marathon")
        days = [d for e in county.agendas["dates"] for d in e["days"]]
        self.assertGreater(len(days), 100)
        self.assertEqual(county.agendas["rules"], [])
        self.assertTrue(all(date.fromisoformat(d).weekday() < 5 for d in days))


class CoverageTest(unittest.TestCase):
    START, END = date(2027, 3, 1), date(2027, 3, 31)

    def build(self, c, today):
        return coverage.build(c, self.START, self.END, today=today, state=self.state, seen={})

    def setUp(self):
        self.state = {"processed": {"v1": {
            "title": "Riverton County Roads Committee Meeting", "source": "county",
            "meeting_date": "20270304", "processed_at": "2027-03-05T12:00:00+00:00",
            "summary_file": "nowhere/v1.md"}}}
        self.cfg = cfg([{"name": "Roads Committee", "time": "9:00 AM", "days": ["2027-03-04", "2027-04-01"]},
                        {"name": "County Board", "time": "6:00 PM", "days": ["2027-03-25"]}])

    def test_published_days_are_the_regular_meetings_of_the_month(self):
        board = self.build(self.cfg, date(2027, 4, 20))["boards"][0]
        self.assertTrue(board["has_schedule"])
        self.assertEqual(board["regular"]["scheduled"], 2)
        self.assertEqual(board["regular"]["on_tracker"], 1)
        self.assertEqual([(x["date"], x["name"]) for x in board["look"] if x["why"].startswith("regular meeting")],
                         [("2027-03-25", "County Board")])

    def test_the_notes_say_when_a_hand_entered_schedule_is_about_to_run_out(self):
        self.assertEqual(coverage.schedule_ends(self.cfg.jurisdiction("county")), date(2027, 4, 1))
        soon = coverage.render_markdown(self.build(self.cfg, date(2027, 3, 31)))
        self.assertIn("**The schedule on file for Riverton County ends on April 1, 2027.**", soon)
        early = coverage.build(self.cfg, date(2027, 1, 1), date(2027, 1, 31), today=date(2027, 1, 15),
                               state=self.state, seen={})
        self.assertNotIn("ends on", coverage.render_markdown(early))

    def test_a_board_with_rules_has_no_end_date(self):
        rule = {"name": "County Board", "weekday": 1, "nth": 4, "time": "7:00 PM"}
        c = cfg([{"name": "Roads Committee", "time": "9:00 AM", "days": ["2027-03-04"]}], rules=[rule])
        self.assertIsNone(coverage.schedule_ends(c.jurisdiction("county")))


if __name__ == "__main__":
    unittest.main()
