"""Bodies a recorded board never records (agendacenter `unrecorded`): their
meetings are made from the posted agenda, then summarized from the minutes."""
from __future__ import annotations

import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from engine import overdue, pipeline, publish
from engine.adapters import agendacenter as ac
from engine.config import InstanceConfig
from engine.errors import AdapterStructureError, ConfigError
from helpers import raw_instance

BASE = "https://village.example"
PAGE = '''
<div id="cat3"><h2 tabindex="0" aria-expanded="false" aria-controls="category-panel-3">Village Board of Trustees</h2></div>
<div id="cat28"><h2 tabindex="0" aria-expanded="false"
  aria-controls="category-panel-28">Metro Police   Oversight Board</h2></div>
'''
TODAY = date(2027, 1, 20)


def year_page(*files: str) -> str:
    return "".join(f'<a href="/AgendaCenter/ViewFile/{f}">x</a><a href="/AgendaCenter/ViewFile/{f}?html=true">y</a>'
                   for f in files)


YEARS = {
    2026: year_page("Agenda/_12102026-1999", "Agenda/_11232026-1990", "Minutes/_11232026-1990"),
    2027: year_page("Agenda/_01142027-2010", "Agenda/_01142027-2012", "Agenda/_02112027-2020"),
}


def _config(**agendas):
    raw = raw_instance()
    raw["jurisdictions"].append({
        "key": "elm", "name": "Village of Elmwood", "short": "VILLAGE", "accent": "#666666",
        "video": {"adapter": "youtube", "channel_url": "https://youtube.example/@elm"},
        "officials": ["Pat Example (President)"], "expected_lag_days": 7,
        "agendas": {"adapter": "agendacenter", "base": BASE, "unrecorded": ["Metro Police Oversight Board"],
                    **agendas}})
    return InstanceConfig(raw, Path("instance.json"))


class Response:
    def __init__(self, text):
        self.text = text


class AdapterTest(unittest.TestCase):
    def setUp(self):
        self.cfg = _config().by_key["elm"].agendas
        self.asked = []

        def get(url, **kw):
            self.asked.append(url)
            year = int(url.split("year=")[1].split("&")[0])
            return Response(YEARS.get(year, ""))
        for p in (mock.patch.object(ac, "_fetch_page", return_value=PAGE),
                  mock.patch.object(ac.net, "get", side_effect=get)):
            p.start()
            self.addCleanup(p.stop)

    def test_held_meetings_with_an_agenda_across_the_turn_of_the_year(self):
        got = ac.list_unrecorded(self.cfg, date(2026, 12, 1), TODAY)
        self.assertEqual([(m["id"], m["date"]) for m in got], [("2820261210", "2026-12-10"), ("2820270114", "2027-01-14")])
        self.assertEqual(got[0]["name"], "Metro Police Oversight Board")
        self.assertTrue(all("catID=28" in u for u in self.asked), "only the named body is read")

    def test_a_revised_agenda_is_the_same_meeting_under_its_newest_file(self):
        got = ac.list_unrecorded(self.cfg, date(2027, 1, 1), TODAY)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["url"], f"{BASE}/AgendaCenter/ViewFile/Agenda/_01142027-2012")

    def test_a_meeting_not_yet_held_is_left_to_the_upcoming_list(self):
        self.assertNotIn("2820270211", [m["id"] for m in ac.list_unrecorded(self.cfg, date(2027, 1, 1), TODAY)])

    def test_minutes_are_read_from_the_meeting_s_own_year_once_posted(self):
        with mock.patch.object(ac, "fetch_pdf_text", return_value="Minutes text") as pdf:
            self.assertEqual(ac.minutes_text(self.cfg, "2820261123"), "Minutes text")
            pdf.assert_called_once_with(f"{BASE}/AgendaCenter/ViewFile/Minutes/_11232026-1990", timeout=30)
            self.assertIsNone(ac.minutes_text(self.cfg, "2820261210"))
        self.assertIn("year=2026", self.asked[-1])

    def test_a_heading_the_page_no_longer_has_is_drift(self):
        cfg = _config(unrecorded=["Fire Board of Directors"]).by_key["elm"].agendas
        with self.assertRaisesRegex(AdapterStructureError, "Fire Board of Directors"):
            ac.list_unrecorded(cfg, date(2027, 1, 1), TODAY)

    def test_an_id_splits_back_into_body_and_day(self):
        self.assertEqual(ac.split_id(ac.unrecorded_id("7", "20261208")), ("7", "20261208"))


class PipelineTest(unittest.TestCase):
    DAY = (date.today() - timedelta(days=5))
    M = {"id": "28" + DAY.strftime("%Y%m%d"), "name": "Metro Police Oversight Board", "date": DAY.isoformat(),
         "url": f"{BASE}/AgendaCenter/ViewFile/Agenda/_x-1"}
    VID = "ac_" + M["id"]

    def setUp(self):
        self.cfg = _config()
        self.state = {"processed": {}}
        self.saved = []
        self.minutes = None
        self.agenda = "Agenda text " * 30
        patches = [
            mock.patch.object(pipeline, "save_summary", side_effect=self._save),
            mock.patch.object(pipeline, "save_state"),
            mock.patch.object(pipeline.summarize, "summarize_from_minutes",
                              return_value={"overview": "m", "_source": "minutes"}),
            mock.patch.object(pipeline.summarize, "summarize_from_agenda",
                              return_value={"overview": "a", "_source": "agenda"}),
            mock.patch.object(pipeline.unread, "note"),
            mock.patch.object(ac, "list_unrecorded", side_effect=lambda cfg, since: [self.M]),
            mock.patch.object(ac, "minutes_text", side_effect=lambda cfg, digits: self.minutes),
            mock.patch("engine.pdftext.fetch_pdf_text", side_effect=lambda url, timeout=0: self.agenda),
        ]
        started = [p.start() for p in patches]
        self.from_minutes, self.from_agenda, self.unread = started[2], started[3], started[4]
        for p in patches:
            self.addCleanup(p.stop)

    def _save(self, title, url, source_key, org_label, summary, **kw):
        self.saved.append((kw.get("video_id"), summary["_source"]))
        return f"summaries/{kw.get('video_id')}.md"

    def fetch(self, **kw):
        return pipeline.fetch_unrecorded_new(self.cfg, "elm", self.state, 14, **kw)

    def test_made_from_the_agenda_until_minutes_are_posted(self):
        self.assertEqual(self.fetch(), 1)
        self.assertEqual(self.saved, [(self.VID, "agenda")])
        info = self.state["processed"][self.VID]
        self.assertEqual((info["source"], info["meeting_date"], info["doc_url"], info["title"]),
                         ("elm", self.DAY.strftime("%Y%m%d"), self.M["url"],
                          f"Metro Police Oversight Board - {self.DAY.isoformat()}"))
        self.assertEqual(self.fetch(), 0, "a meeting already made is not made again")

    def test_minutes_already_posted_are_summarized_directly(self):
        self.minutes = "Motion carried 5-0. " * 30
        self.assertEqual(self.fetch(), 1)
        self.from_agenda.assert_not_called()
        self.assertEqual(self.from_minutes.call_args.kwargs["officials"], ["Pat Example (President)"])

    def test_an_unreadable_agenda_is_noted_and_tried_again(self):
        self.agenda = None
        self.assertEqual(self.fetch(), 0)
        self.assertEqual(self.state["processed"], {})
        self.unread.assert_called_once()

    def test_a_dry_run_and_a_dismissed_meeting_make_nothing(self):
        self.assertEqual(self.fetch(dry_run=True), 0)
        self.cfg.skip_ids = frozenset({self.VID})
        self.assertEqual(self.fetch(), 0)
        self.assertEqual(self.saved, [])

    def test_summarized_again_when_the_minutes_appear(self):
        self.fetch()
        tag = {"v": "agenda"}
        with mock.patch.object(pipeline, "_summary_source", side_effect=lambda info: (tag["v"], None)):
            self.assertEqual(pipeline.upgrade_unrecorded_from_minutes(self.cfg, "elm", self.state), [])
            self.minutes = "Motion carried 5-0. " * 30
            self.assertEqual(pipeline.upgrade_unrecorded_from_minutes(self.cfg, "elm", self.state), [self.VID])
            tag["v"] = "minutes"
            self.assertEqual(pipeline.upgrade_unrecorded_from_minutes(self.cfg, "elm", self.state), [])
        self.assertEqual(self.saved, [(self.VID, "agenda"), (self.VID, "minutes")])

    def test_only_a_board_that_names_such_bodies_is_checked(self):
        self.assertEqual(pipeline._unrecorded(self.cfg, [j.key for j in self.cfg.jurisdictions]), ["elm"])
        self.assertEqual(pipeline._unrecorded(_config(unrecorded=[]), ["elm"]), [])


class AroundTest(unittest.TestCase):
    def test_the_id_is_not_a_video_s(self):
        self.assertTrue(publish._is_synthetic("ac_2820261210"))

    def test_it_waits_for_minutes_not_for_a_recording(self):
        cfg = _config()
        held = date(2026, 12, 10)
        card = {"id": "ac_2820261210", "source": "elm", "title": "Metro Police Oversight Board",
                "date": "December 10, 2026", "isAgendaOnly": True}
        video = {**card, "id": "kPvpA6dRbYM"}
        soon, late = held + timedelta(days=30), held + timedelta(days=80)
        self.assertEqual([m["id"] for m in overdue.find_overdue(cfg, [card, video], soon)], ["kPvpA6dRbYM"])
        got = overdue.find_overdue(cfg, [card], late)
        self.assertEqual((got[0]["_lag"], "minutes" in got[0]["_where"]), (75, True))

    def test_the_setting_is_a_list_of_headings(self):
        for bad in ("Police Board", [""], [3]):
            with self.assertRaises(ConfigError):
                _config(unrecorded=bad)


if __name__ == "__main__":
    unittest.main()
