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

    def test_a_cancellation_or_quorum_notice_posted_as_an_agenda_makes_no_card(self):
        for text in ("Village of Elmwood MEETING NOTICE Just a friendly reminder that this meeting has been cancelled. " * 5,
                     "VILLAGE OF ELMWOOD BOARD OF TRUSTEES NOTICE OF QUORUM Notice is hereby given that there may be a quorum " * 5):
            self.agenda = text
            self.assertEqual(self.fetch(), 0)
        self.assertEqual(self.state["processed"], {})
        self.from_agenda.assert_not_called()
        self.unread.assert_not_called()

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


# ── A civicclerk board with a channel ────────────────────────────────────────

def _city(**agendas):
    raw = raw_instance()
    raw["jurisdictions"].append({
        "key": "oakton", "name": "City of Oakton", "short": "CITY", "accent": "#777777",
        "video": {"adapter": "youtube", "channel_url": "https://youtube.example/@oakton"},
        "agendas": {"adapter": "civicclerk", "api_base": "https://oakton.api.example/v1",
                    "portal": "https://oakton.portal.example",
                    "unrecorded": ["Historic Preservation Commission", "Arts Commission"], **agendas}})
    return InstanceConfig(raw, Path("instance.json"))


class FakePortal:
    def __init__(self, events, known=("Historic Preservation Commission", "Arts Commission", "Plan Commission")):
        self.events, self.known = events, set(known)

    def categories(self, cfg):
        return self.known

    def list_recent(self, cfg, since):
        return self.events


class PortalBodiesTest(unittest.TestCase):
    EVENTS = [
        {"id": "11", "name": "Historic Preservation Commission Ad Hoc Meeting", "date": "2026-12-02",
         "url": "https://oakton.portal.example/event/11/files", "category": "Historic Preservation  Commission"},
        {"id": "12", "name": "Plan Commission Meeting", "date": "2026-12-02",
         "url": "https://oakton.portal.example/event/12/files", "category": "Plan Commission"},
        {"id": "13", "name": "Arts Commission Board Meeting", "date": "2026-12-03",
         "url": "https://oakton.portal.example/event/13/files", "category": "General"},
    ]

    def setUp(self):
        self.cfg = _city()
        self.state = {"processed": {}}
        self.made = []
        for p in (mock.patch.object(pipeline, "save_state"),
                  mock.patch.object(pipeline, "process_portal_meeting",
                                    side_effect=lambda cfg, src, m, state: self.made.append(m["id"]) or True)):
            p.start()
            self.addCleanup(p.stop)

    def fetch(self, portal, **kw):
        with mock.patch.object(pipeline, "for_jurisdiction", return_value=portal):
            return pipeline.fetch_unrecorded_portal_new(self.cfg, "oakton", self.state, 14, **kw)

    def test_only_meetings_the_portal_files_under_a_named_body_are_made(self):
        self.assertEqual(self.fetch(FakePortal(self.EVENTS)), 1)
        self.assertEqual(self.made, ["11"], "a recorded body is left to its recording, and a meeting's "
                                            "wording is never what decides")

    def test_one_already_made_or_dismissed_is_left_alone(self):
        self.state["processed"]["cc_11"] = {}
        self.assertEqual(self.fetch(FakePortal(self.EVENTS)), 0)
        self.state["processed"] = {}
        self.cfg.skip_ids = frozenset({"cc_11"})
        self.assertEqual(self.fetch(FakePortal(self.EVENTS)), 0)
        self.assertEqual(self.fetch(FakePortal(self.EVENTS), dry_run=True), 0)
        self.assertEqual(self.made, [])

    def test_a_body_the_portal_no_longer_names_is_drift(self):
        with self.assertRaisesRegex(AdapterStructureError, "Arts Commission"):
            self.fetch(FakePortal(self.EVENTS, known=("Historic Preservation Commission",)))

    def test_it_is_one_of_the_boards_checked(self):
        self.assertEqual(pipeline._unrecorded(self.cfg, [j.key for j in self.cfg.jurisdictions]), ["oakton"])

    def test_its_agenda_summary_is_final_not_overdue(self):
        card = {"id": "cc_11", "source": "oakton", "title": "Historic Preservation Commission",
                "date": "November 2, 2026", "isAgendaOnly": True}
        video = {**card, "id": "kPvpA6dRbYM"}
        got = overdue.find_overdue(self.cfg, [card, video], date(2026, 12, 12))
        self.assertEqual([m["id"] for m in got], ["kPvpA6dRbYM"])
        # a board with no channel keeps its lag: its cc_ meetings are its only record
        self.assertFalse(overdue.agenda_is_final(self.cfg.by_key["city"], "cc_5"))

    def test_the_setting_is_refused_where_it_means_nothing(self):
        raw = raw_instance()
        raw["jurisdictions"][0]["agendas"]["unrecorded"] = ["County Board"]
        with self.assertRaisesRegex(ConfigError, "civicclerk or agendacenter"):
            InstanceConfig(raw, Path("instance.json"))
        with self.assertRaises(ConfigError):
            _city(unrecorded="Arts Commission")


# ── A recorded body's meeting that never got a recording ─────────────────────

class MissedRecordingTest(unittest.TestCase):
    TODAY = date(2026, 12, 14)
    EVENTS = [
        {"id": "21", "name": "Police & Fire Commission Meeting", "date": "2026-11-23",
         "url": "https://oakton.portal.example/event/21/files", "category": "Police & Fire Commission"},
        {"id": "22", "name": "Plan Commission Meeting", "date": "2026-11-23",
         "url": "https://oakton.portal.example/event/22/files", "category": "Plan Commission"},
        {"id": "23", "name": "Finance Committee Meeting", "date": "2026-11-24",
         "url": "https://oakton.portal.example/event/23/files", "category": "Finance Committee"},
        {"id": "24", "name": "Police & Fire Commission Meeting", "date": "2026-12-10",
         "url": "https://oakton.portal.example/event/24/files", "category": "Police & Fire Commission"},
        {"id": "25", "name": "Arts Commission Meeting", "date": "2026-11-23",
         "url": "https://oakton.portal.example/event/25/files", "category": "Arts Commission"},
    ]

    def setUp(self):
        self.cfg = _city(unrecorded_after_days=10)
        self.state = {"processed": {
            "vidPlan0001": {"title": "Oakton Plan Commission Meeting", "source": "oakton", "meeting_date": "20261123",
                            "doc_url": None},
            "vidFin00001": {"title": "Oakton Budget Workshop", "source": "oakton", "meeting_date": "20261124",
                            "doc_url": "https://oakton.portal.example/event/23/files"},
        }}
        self.made = []

        def make(cfg, src, m, state):
            self.made.append(m["id"])
            state["processed"][f"cc_{m['id']}"] = {"title": m["name"], "source": src,
                                                   "meeting_date": m["date"].replace("-", ""), "doc_url": m["url"]}
            return True
        for p in (mock.patch.object(pipeline, "save_state"),
                  mock.patch.object(pipeline, "process_portal_meeting", side_effect=make),
                  mock.patch.object(pipeline, "for_jurisdiction", return_value=FakePortal(self.EVENTS))):
            p.start()
            self.addCleanup(p.stop)

    def run_step(self, listed=(), **kw):
        return pipeline.fetch_missed_recordings(self.cfg, "oakton", self.state, 14, list(listed),
                                                today=self.TODAY, **kw)

    def test_a_meeting_with_no_recording_after_the_wait_is_made(self):
        self.assertEqual(self.run_step(), 1)
        self.assertEqual(self.made, ["21"], "recorded by title (22), recorded by link (23), too recent (24), "
                                            "a body never recorded and made elsewhere (25)")
        self.assertEqual(self.run_step(), 0, "once")

    def test_a_day_with_a_recording_that_names_no_meeting_holds_it_back(self):
        self.state["processed"]["vidOdd00001"] = {"title": "Oakton Waterworks Works", "source": "oakton",
                                                  "meeting_date": "20261123", "doc_url": None}
        self.assertEqual(self.run_step(), 0)
        self.assertEqual(self.made, [])

    def test_a_video_not_yet_summarized_for_the_same_body_holds_it_back(self):
        video = {"id": "vidPF000001", "title": "Oakton Police & Fire Commission", "upload_date": "20261125"}
        self.assertEqual(self.run_step(listed=[video]), 0)
        self.assertEqual(self.run_step(listed=[{**video, "upload_date": "20261210"}]), 1, "a later meeting's video")

    def test_the_card_gives_way_when_the_recording_turns_up(self):
        self.run_step()
        self.assertIn("cc_21", self.state["processed"])
        self.state["processed"]["vidPF000001"] = {"title": "Oakton Police & Fire Commission", "source": "oakton",
                                                  "meeting_date": "20261123", "doc_url": None}
        self.assertEqual(self.run_step(), 0)
        self.assertNotIn("cc_21", self.state["processed"])
        self.assertEqual(self.state["retired"], ["cc_21"])
        self.assertEqual(self.run_step(), 0)
        self.assertEqual(self.made, ["21"], "not made again")

    def test_a_dry_run_and_a_dismissed_meeting_change_nothing(self):
        self.assertEqual(self.run_step(dry_run=True), 0)
        self.cfg.skip_ids = frozenset({"cc_21"})
        self.assertEqual(self.run_step(), 0)
        self.assertEqual(self.made, [])

    def test_a_board_without_the_setting_is_left_alone(self):
        self.cfg = _city()
        self.assertEqual(self.run_step(), 0)
        self.assertEqual(pipeline._unrecorded(_city(unrecorded=[], unrecorded_after_days=10), ["oakton"]), ["oakton"])

    def test_the_setting_is_checked(self):
        for bad in (0, "10", True, 2.5):
            with self.assertRaises(ConfigError):
                _city(unrecorded_after_days=bad)
        raw = raw_instance()
        raw["jurisdictions"][0]["agendas"]["unrecorded_after_days"] = 10
        with self.assertRaisesRegex(ConfigError, "video channel"):
            InstanceConfig(raw, Path("instance.json"))


class PlaceRecordingsTest(unittest.TestCase):
    """Titles from Wausau's channel that fit no portal event word for word."""
    DAY = [
        {"id": "1", "name": "Board of Public Works Meeting", "date": "2026-10-20"},
        {"id": "2", "name": "Plan Commission Meeting", "date": "2026-10-20"},
        {"id": "3", "name": "Finance Committee Meeting", "date": "2026-10-20"},
        {"id": "4", "name": "Water Works Commission Meeting", "date": "2026-10-20"},
        {"id": "5", "name": "Common Council Meeting", "date": "2026-10-20"},
    ]

    def setUp(self):
        self.jur = _city().by_key["oakton"]

    def place(self, *titles, events=None):
        recs = [{"id": f"v{i}", "title": t, "doc_url": ""} for i, t in enumerate(titles)]
        return pipeline.place_recordings(events or self.DAY, recs, self.jur)

    def test_a_title_that_says_more_or_runs_words_together_is_placed(self):
        self.assertEqual(self.place("Oakton Finance Committee Budget Session #4 Meeting", "Oakton Plan Commission Meeting"),
                         ({"2", "3"}, False))
        self.assertEqual(self.place("Oakton Waterworks Works Meeting"), ({"4"}, False))
        self.assertEqual(self.place("Oakton City Council Meeting", "Oakton City Council Meeting Pt.2"), ({"5"}, False))

    def test_a_title_that_fits_none_or_two_is_left_over(self):
        self.assertEqual(self.place("Oakton Mayor's Listening Hour"), (set(), True))
        works = [self.DAY[0], self.DAY[3]]                          # "Works" alone fits both
        self.assertEqual(self.place("Oakton Works Meeting", events=works), (set(), True))

    def test_an_exact_match_is_never_given_away_loosely(self):
        """The council's recording is not the Finance Committee's because its
        title has the word; and Finance's own recording frees nothing else."""
        got = self.place("Oakton City Council Finance Committee Meeting", "Oakton City Council Meeting")
        self.assertEqual(got, ({"3", "5"}, False))

    def test_a_link_decides(self):
        recs = [{"id": "v", "title": "Oakton Something Else", "doc_url": "https://oakton.portal.example/event/2/files"}]
        self.assertEqual(pipeline.place_recordings(self.DAY, recs, self.jur), ({"2"}, False))


# ── Entered by hand; a body with its own channel; names the map files together ──

class EnteredMeetingsTest(unittest.TestCase):
    def setUp(self):
        self.cfg = _config(unrecorded=[], unrecorded_meetings=[
            {"body": "Metro Police Oversight Board", "date": "2026-11-23", "name": "Joint Budget Workshop"},
            {"body": "Metro Police Oversight Board", "date": "2027-02-11"}]).by_key["elm"].agendas

        def get(url, **kw):
            return Response(YEARS.get(int(url.split("year=")[1].split("&")[0]), ""))
        for p in (mock.patch.object(ac, "_fetch_page", return_value=PAGE),
                  mock.patch.object(ac.net, "get", side_effect=get)):
            p.start()
            self.addCleanup(p.stop)

    def test_a_named_day_is_listed_whatever_the_look_back(self):
        got = ac.list_unrecorded(self.cfg, date(2027, 1, 10), today=TODAY)
        self.assertEqual([(m["id"], m["name"], m["date"]) for m in got],
                         [("2820261123", "Joint Budget Workshop", "2026-11-23")], "the February one is not held yet")
        self.assertTrue(got[0]["url"].endswith("Agenda/_11232026-1990"))

    def test_a_named_day_inside_the_look_back_is_listed_once(self):
        got = ac.list_unrecorded(self.cfg | {"unrecorded": ["Metro Police Oversight Board"]}, date(2026, 11, 1), today=TODAY)
        self.assertEqual([m["id"] for m in got].count("2820261123"), 1)

    def test_a_day_with_no_agenda_under_that_heading_is_an_error(self):
        self.cfg["unrecorded_meetings"] = [{"body": "Metro Police Oversight Board", "date": "2026-11-24"}]
        with self.assertRaisesRegex(AdapterStructureError, "2026-11-24"):
            ac.list_unrecorded(self.cfg, date(2027, 1, 10), today=TODAY)

    def test_the_entries_are_checked(self):
        for bad in ([{"body": "X"}], [{"body": "X", "date": "11/23/2026"}], [{"body": "X", "date": "2026-13-40"}],
                    [{"body": "", "date": "2026-11-23"}], {"body": "X", "date": "2026-11-23"},
                    [{"body": "X", "date": "2026-11-23", "note": "y"}]):
            with self.assertRaises(ConfigError):
                _config(unrecorded_meetings=bad)
        self.assertEqual(pipeline._unrecorded(_config(unrecorded=[], unrecorded_meetings=[
            {"body": "X", "date": "2026-11-23"}]), ["elm"]), ["elm"])


class OwnChannelTest(unittest.TestCase):
    def setUp(self):
        from engine import fetch_transcripts as ft
        self.ft = ft
        self.cfg = _config(own_channels={"Metro Police Oversight Board": "https://youtube.example/@metro"})
        self.cards = [
            {"id": "ac_2820261123", "source": "elm", "isAgendaOnly": True, "date": "November 23, 2026",
             "title": "Metro Police Oversight Board"},
            {"id": "ac_2820261210", "source": "elm", "isAgendaOnly": True, "date": "December 10, 2026",
             "title": "Metro Police Oversight Board"},
            {"id": "ac_2820261005", "source": "elm", "isAgendaOnly": False, "date": "October 5, 2026",
             "title": "Metro Police Oversight Board"},
            {"id": "vidElm00001", "source": "elm", "isAgendaOnly": True, "date": "November 23, 2026",
             "title": "Elmwood Board of Trustees"},
        ]
        self.videos = [
            {"id": "vA", "title": "Oversight Board November 23, 2026", "meeting_date": "20261123",
             "url": "https://www.youtube.com/watch?v=vA", "duration": 2400},
            {"id": "vB1", "title": "Oversight Board December 10, 2026 Part 1", "meeting_date": "20261210",
             "url": "https://www.youtube.com/watch?v=vB1", "duration": 900},
            {"id": "vB2", "title": "Oversight Board December 10, 2026 Part 2", "meeting_date": "20261210",
             "url": "https://www.youtube.com/watch?v=vB2", "duration": 900},
            {"id": "vC", "title": "Oversight Board October 5, 2026", "meeting_date": "20261005",
             "url": "https://www.youtube.com/watch?v=vC", "duration": 900},
        ]

    def test_one_video_of_that_day_is_the_meetings_recording(self):
        with mock.patch.object(self.ft, "_load_meetings", return_value=self.cards[:2]), \
                mock.patch.object(self.ft, "_older_agenda_only", return_value=self.cards), \
                mock.patch.object(self.ft.youtube, "list_videos", return_value=self.videos) as listed, \
                mock.patch("builtins.print"):
            got = self.ft.find_own_channel_matches(self.cfg)
        self.assertEqual([(m["id"], m["fetch_id"]) for m in got], [("ac_2820261123", "vA")],
                         "a day posted in two parts, a card already from minutes and a recording's own card are left")
        self.assertEqual(got[0]["meta"], {"title": "Metro Police Oversight Board - 2026-11-23", "source": "elm",
                                          "meeting_date": "20261123", "duration": 2400,
                                          "video_url": "https://www.youtube.com/watch?v=vA"})
        self.assertEqual(listed.call_args.args[0]["channel_url"], "https://youtube.example/@metro")

    def test_the_setting_is_checked(self):
        for bad in ({"Board": "youtube.example/@x"}, ["https://youtube.example/@x"], {"": "https://y.example"}):
            with self.assertRaises(ConfigError):
                _config(own_channels=bad)


class FiledTogetherTest(unittest.TestCase):
    def test_two_names_the_committee_map_files_under_one_committee(self):
        from engine import coverage
        raw = raw_instance()
        raw["jurisdictions"][0]["committee_map"] = {"finance & human resources": "Finance & HR",
                                                    "finance and hr": "Finance & HR", "parks": "Parks"}
        jur = InstanceConfig(raw, Path("instance.json")).jurisdictions[0]
        self.assertTrue(coverage._covers("Finance & Human Resources Committee", "Finance and HR Committee", jur))
        self.assertTrue(coverage._covers("Parks & Recreation Committee", "Parks Committee", jur))
        self.assertFalse(coverage._covers("Finance & Human Resources Committee", "Parks Committee", jur))
        self.assertFalse(coverage._covers("Zoning Board", "Tourism Commission", jur), "neither is on the map")

    def test_the_second_part_of_a_recording_is_the_same_body(self):
        from engine import coverage
        jur = InstanceConfig(raw_instance(), Path("instance.json")).jurisdictions[0]
        self.assertTrue(coverage._covers("City Council Meeting", "City Council Meeting Pt.2", jur))
        self.assertTrue(coverage._covers("City Council", "City Council Meeting Part 2", jur))
        self.assertFalse(coverage._covers("Finance Committee Meeting", "City Council Meeting Pt.2", jur))


class NoticeTest(unittest.TestCase):
    """The village lists a cancellation and a possible-quorum notice exactly
    as it lists an agenda."""

    def test_a_student_expulsion_hearing_is_known_by_its_name(self):
        from engine.textutil import student_hearing
        for name in ("Student Expulsion Hearing", "Expulsion Hearing - Closed Session", "STUDENT EXPULSION HEARINGS"):
            self.assertTrue(student_hearing(name), name)
        for name in ("Regular Board Meeting", "Closed Meeting", "Policy Committee", "", None):
            self.assertFalse(student_hearing(name), name)

    def test_the_documents_own_heading_says_what_it_is(self):
        from engine.textutil import notice_kind
        for text, kind in (
                ("Village of Weston, Wisconsin MEETING CANCELLATION NOTICE Please be advised that the following", "cancelled"),
                ("MEETING NOTICE *Due to limited agenda items, this meeting has been cancelled* The next regular", "cancelled"),
                ("MEETING NOTICE THIS MEETING HAS BEEN\nCANCELLED DUE TO LACK OF AGENDA ITEMS.", "cancelled"),
                ("BOARD OF TRUSTEES NOTICE OF QUORUM Notice is hereby given that there may be a quorum", "quorum"),
                ("BOARD OF TRUSTEES AND OTHER COMMITTEE MEMBERS NOTICE OF POSSIBLE QUORUM Wednesday", "quorum"),
                ("Regular meeting Agenda Monday, December 7, 2026 at 8:00am District Office 1. Pursuant to Wis. Statute "
                 "19.84, notice is hereby given that five or more school board members may be attending the Agenda "
                 "Planning Meeting. The board members attending will not convene nor conduct any board business.", "quorum"),
                ("AGENDA Call to order. Board members may attend by telephone. Approval of minutes.", None),
                ("OFFICIAL MEETING AGENDA OF THE FINANCE COMMITTEE Monday, March 16, 2026. A quorum of members from "
                 "other Village governmental bodies may attend the above meeting.", None),
                ("OFFICIAL MEETING AGENDA " + "Call to order. Roll call. " * 30 + "Cancellation notice for the Dec. 28 meeting.", None),
                (None, None), ("", None)):
            self.assertEqual(notice_kind(text), kind, text)

    def test_the_upcoming_list_leaves_both_out_and_projects_nothing_onto_a_cancelled_day(self):
        today = date.today()
        days = [today + timedelta(days=n) for n in (2, 3, 4)]
        link = lambda d, n: f'<a href="/AgendaCenter/ViewFile/Agenda/_{d.strftime("%m%d%Y")}-{n}">x</a>'
        sections = [("Plan Commission", link(days[0], 10) + link(days[0], 11)),      # agenda, then called off
                    ("Village Board of Trustees", link(days[1], 12)),               # a quorum notice
                    ("Public Works Committee", link(days[2], 13))]                   # a meeting
        texts = {"-10": "OFFICIAL MEETING AGENDA " * 20, "-11": "THIS MEETING HAS BEEN CANCELLED. " * 9,
                 "-12": "NOTICE OF QUORUM No Village business will be conducted. " * 5, "-13": "OFFICIAL MEETING AGENDA " * 20}
        rule = {"name": "Plan Commission", "weekday": days[0].weekday(), "nth": (days[0].day - 1) // 7 + 1, "time": "6:00 PM"}
        with mock.patch.object(ac, "_fetch_page", return_value="<html>"), \
                mock.patch.object(ac, "_sections", return_value=sections), \
                mock.patch.object(ac, "fetch_pdf_text", side_effect=lambda url, **kw: texts[url[-3:]]), \
                mock.patch("builtins.print"):
            got = ac.fetch_upcoming({"base": BASE, "fallback_rules": [rule]}, "elm", 20)
        self.assertEqual([(m["date"], m["name"]) for m in got if m["date"] <= days[2].isoformat()],
                         [(days[2].isoformat(), "Public Works Committee")])


class BotChallengeTest(unittest.TestCase):
    """A site that starts checking for a browser has stopped answering the
    tracker. It is not a changed layout, and it must not stop the run."""

    PAGE = ('<!DOCTYPE html><html><head><title>Just a moment&hellip;</title>'
            '<script id="anubis_challenge" type="application/json">{}</script></head>'
            '<body><p>Checking your browser. This usually takes a few seconds.</p></body></html>')

    def setUp(self):
        from engine import net
        self.net = net
        ac._page_cache.clear()
        ac._page_errors.clear()
        self.addCleanup(ac._page_cache.clear)
        self.addCleanup(ac._page_errors.clear)
        resp = mock.Mock(status_code=200, text=self.PAGE, headers={"Content-Type": "text/html; charset=utf-8"})
        p = mock.patch.object(net.requests, "get", return_value=resp)
        self.got = p.start()
        self.addCleanup(p.stop)

    def test_the_page_is_no_answer_and_is_asked_for_once(self):
        from engine.errors import UpstreamUnavailableError
        with self.assertRaisesRegex(UpstreamUnavailableError, "browser check"):
            self.net.get("https://elmwood.example/agendacenter")
        self.assertEqual(self.got.call_count, 1, "asking again does not get past a challenge")
        self.assertFalse(self.net.is_challenge("<html><title>Agenda Center</title><h2>Plan Commission</h2></html>"))

    def test_the_upcoming_list_comes_from_the_regular_schedule_and_says_why(self):
        today = date.today()
        rule = {"name": "Plan Commission", "weekday": today.weekday(), "nth": (today.day - 1) // 7 + 1, "time": "6:00 PM"}
        with mock.patch("builtins.print"):
            got = ac.fetch_upcoming({"base": BASE, "fallback_rules": [rule]}, "elm", 20)
        self.assertIn((today.isoformat(), "Plan Commission"), [(m["date"], m["name"]) for m in got])
        self.assertIn("browser check", ac.page_error(BASE))

    def test_the_unrecorded_bodies_wait_instead_of_reading_as_a_changed_page(self):
        from engine.errors import UpstreamUnavailableError
        cfg = _config().by_key["elm"].agendas
        with mock.patch("builtins.print"), self.assertRaisesRegex(UpstreamUnavailableError, "browser check"):
            ac.list_unrecorded(cfg, date.today() - timedelta(days=14))
