"""Revize adapter against saved pages from two villages (tests/fixtures/revize/, trimmed to a few rows each):
Rib Mountain's Village Board and Plan Commission pages (meeting type in the row, files in dated folders) and
Rothschild's Village Board and Water Utility Commission pages (date only, loose file names), as served on
Nov. 20, 2026. The two .txt fixtures are the text of a real agenda and the start of real minutes. No network.

Run: python -m unittest discover tests
"""

from __future__ import annotations

import io
import json
import unittest
import zipfile
from datetime import date
from pathlib import Path
from unittest import mock

import requests

from engine import pdftext, textutil
from engine.adapters import revize
from engine.config import InstanceConfig
from engine.errors import AdapterStructureError, UpstreamUnavailableError
from helpers import raw_instance

ROOT = Path(__file__).parent.parent
FIXTURES = Path(__file__).parent / "fixtures" / "revize"
RIB_PAGES = "https://www.ribmountainwi.gov/government/meetings/"
RIB_FILES = "https://www.ribmountainwi.gov/Document_Center/Agenda%20&%20Minutes/"
ROTH_PAGES = "https://www.rothschildwi.com/government/village_agendas_recordings___minute_meetings/"
RIB = {"adapter": "revize", "portal": RIB_PAGES + "index.php", "pages": [
    {"body": "Village Board", "url": RIB_PAGES + "town_board.php"},
    {"body": "Plan Commission", "url": RIB_PAGES + "plan_commission.php"}]}
ROTH = {"adapter": "revize", "portal": ROTH_PAGES + "index.php", "pages": [
    {"body": "Village Board", "url": ROTH_PAGES + "index.php"},
    {"body": "Water Utility Commission", "url": ROTH_PAGES + "water_utility_commission.php"}]}
PAGES = {
    RIB_PAGES + "town_board.php": "rib_mountain_village_board.html",
    RIB_PAGES + "plan_commission.php": "rib_mountain_plan_commission.html",
    ROTH_PAGES + "index.php": "rothschild_village_board.html",
    ROTH_PAGES + "water_utility_commission.php": "rothschild_water_utility_commission.html",
}
REGULAR_NOV_17 = RIB_FILES + "Town%20Board/2026/Agenda/01%20261117%20VB%20Agenda.pdf#rz967"
RESCHEDULED_NOV_5 = RIB_FILES + "Town%20Board/2026/Agenda/01%20261105%20VB%20Agenda.pdf#rz962"
MINUTES_NOV_5 = RIB_FILES + "Town%20Board/2026/Minutes/261105%20VB%20Minutes.pdf"
SINCE = date(2026, 9, 6)


class _Response:
    def __init__(self, text="", status_code=200, content=b""):
        self.text, self.status_code, self.content = text, status_code, content


def _page(url, **kwargs):
    return _Response(text=(FIXTURES / PAGES[url]).read_text(encoding="utf-8"))


def _on(year, month, day):
    """Patches that make `date.today()` that day for the adapter and the rule projection."""
    class Day(date):
        @classmethod
        def today(cls):
            return cls(year, month, day)
    return mock.patch.multiple("engine.adapters.revize", date=Day), \
        mock.patch("engine.adapters.rule_schedule.date", Day)


class RevizeCase(unittest.TestCase):
    today = (2026, 11, 20)

    def setUp(self):
        revize._pages.clear()
        self.addCleanup(revize._pages.clear)
        for p in _on(*self.today):
            p.start()
            self.addCleanup(p.stop)
        get = mock.patch("engine.net.requests.get", side_effect=_page)
        self.get = get.start()
        self.addCleanup(get.stop)
        pdf = mock.patch("engine.adapters.revize.fetch_pdf_text", return_value=None)
        self.pdf = pdf.start()
        self.addCleanup(pdf.stop)


class ParsePageTest(unittest.TestCase):
    def test_rows_are_meetings_and_year_headings_are_not(self):
        page = (FIXTURES / "rib_mountain_village_board.html").read_text(encoding="utf-8")
        self.assertIn('name="agendas_minutes_rz876"', page, "the 2026 heading has a record number of its own")
        self.assertIn('name="agendas_minutes_rz778"', page, "so does the 2025 heading, which follows a meeting row")
        rows = revize.parse_page(page, RIB_PAGES + "town_board.php", "Village Board")
        self.assertEqual([(r["record"], r["date"]) for r in rows], [
            ("970", "2026-12-01"), ("966", "2026-11-17"), ("967", "2026-11-17"), ("962", "2026-11-05"),
            ("959", "2026-10-20"), ("960", "2026-10-20"), ("886", "2025-12-29")])
        self.assertEqual(rows[3], {
            "record": "962", "date": "2026-11-05", "name": "Village Board Re-scheduled Regular Meeting", "held": True,
            "body": "Village Board", "packet": rows[3]["packet"],
            "agenda": RESCHEDULED_NOV_5.split("#")[0], "minutes": MINUTES_NOV_5, "url": RESCHEDULED_NOV_5})
        self.assertNotEqual(rows[3]["packet"], rows[3]["agenda"], "a packet is never taken for the agenda")
        self.assertEqual(rows[6]["name"], "Special Village Board", "the row already names the body")

    def test_names(self):
        for title, name in (("Regular Meeting", "Plan Commission Regular Meeting"),
                            ("", "Plan Commission"),
                            ("Regular Meeting *Amended Agenda*", "Plan Commission Regular Meeting"),
                            ("Regular Meeting - REVISED", "Plan Commission Regular Meeting"),
                            ("Regular Meeting - Amended Agenda & Packet", "Plan Commission Regular Meeting"),
                            ("Special Joint Town Board & Plan Commission", "Special Joint Town Board & Plan Commission"),
                            ("Special Budget #3 @ Public Works Garage", "Plan Commission Special Budget #3 @ Public Works Garage")):
            self.assertEqual(revize._name("Plan Commission", title), name)


class ListRecentTest(RevizeCase):
    def test_rib_mountain_lists_past_meetings_with_agendas_newest_first(self):
        rows = revize.list_recent(RIB, SINCE)
        self.assertEqual([(r["date"], r["name"]) for r in rows], [
            ("2026-11-17", "Village Board Regular Meeting"),
            ("2026-11-17", "Village Board Special Budget Hearing"),
            ("2026-11-11", "Plan Commission Regular Meeting"),
            ("2026-11-05", "Village Board Re-scheduled Regular Meeting"),
            ("2026-10-20", "Village Board Regular Meeting"),
            ("2026-10-20", "Village Board Special Budget Workshop #4"),
            ("2026-09-09", "Plan Commission Regular Meeting"),
        ])
        self.assertEqual(rows[0], {"id": "936967", "name": "Village Board Regular Meeting", "date": "2026-11-17",
                                   "url": REGULAR_NOV_17})
        names = [r["name"] for r in rows]
        self.assertFalse(any("CANCEL" in n.upper() for n in names), "Oct. 14 Plan Commission was cancelled")

    def test_a_meeting_with_no_agenda_posted_is_not_listed(self):
        for p in _on(2026, 12, 2):      # the day after the Dec. 1 meeting, whose row has no files yet
            p.start()
            self.addCleanup(p.stop)
        rows = revize.list_recent(RIB, SINCE)
        self.assertNotIn("2026-12-01", [r["date"] for r in rows])
        self.assertEqual(rows[0]["date"], "2026-11-17")

    def test_since_is_the_cutoff(self):
        self.assertEqual({r["date"] for r in revize.list_recent(RIB, date(2026, 11, 6))}, {"2026-11-17", "2026-11-11"})

    def test_rothschild_takes_the_date_from_the_row_not_the_file_name(self):
        for p in _on(2026, 11, 24):
            p.start()
            self.addCleanup(p.stop)
        rows = revize.list_recent(ROTH, SINCE)
        self.assertEqual([(r["date"], r["name"]) for r in rows], [
            ("2026-11-23", "Village Board"),            # joint meeting: on both pages with one agenda file, listed once
            ("2026-11-09", "Village Board"),
            ("2026-10-26", "Village Board"),
            ("2026-10-26", "Water Utility Commission"),
            ("2026-10-12", "Village Board"),
        ])
        self.assertEqual(rows[1]["url"], "https://www.rothschildwi.com/11-09-2026.pdf#rz999")
        self.assertEqual(rows[4]["url"], "https://www.rothschildwi.com/10-12-2026%20vb.pdf#rz991")
        self.assertTrue(rows[0]["url"].endswith("Joint%20Village%20Board%20&%20Water%20Utility%20Agenda.pdf#rz1009"))

    def test_quorum_notice_is_not_a_meeting(self):
        rows = revize.list_recent(ROTH, date(2025, 12, 1))
        self.assertNotIn("2025-12-18", [r["date"] for r in rows], "'Quorum No Action' row")

    def test_bodies_allow_list(self):
        rows = revize.list_recent({**RIB, "bodies": ["Plan Commission"]}, SINCE)
        self.assertEqual({r["name"] for r in rows}, {"Plan Commission Regular Meeting"})
        self.assertEqual(self.get.call_count, 1, "the other body's page isn't fetched")

    def test_one_request_per_page_per_run(self):
        revize.list_recent(RIB, SINCE)
        revize.fetch_upcoming(RIB, "rib_mountain", 45)
        revize.fetch_minutes_text(RIB, RESCHEDULED_NOV_5)
        self.assertEqual(self.get.call_count, 2)
        self.assertEqual(self.get.call_args.kwargs["headers"]["User-Agent"], "Mozilla/5.0")


class MeetingIdTest(RevizeCase):
    def test_ids_are_digits_unique_and_the_same_on_every_run(self):
        first = revize.list_recent(RIB, SINCE)
        revize._pages.clear()
        again = revize.list_recent(RIB, SINCE)
        ids = [r["id"] for r in first]
        self.assertEqual(ids, [r["id"] for r in again])
        self.assertTrue(all(i.isdigit() for i in ids))
        self.assertEqual(len(set(ids)), len(ids), "two Village Board meetings on one day get different ids")

    def test_id_survives_an_edited_date_and_a_replaced_agenda_file(self):
        before = {r["id"] for r in revize.list_recent(RIB, SINCE)}
        page = (FIXTURES / "rib_mountain_village_board.html").read_text(encoding="utf-8")
        edited = page.replace("01 261105 VB Agenda.pdf", "01 261105 VB Agenda Amended.pdf").replace("11/05/26", "11/04/26")
        self.assertNotEqual(page, edited)
        revize._pages.clear()
        self.get.side_effect = lambda url, **kw: _Response(text=edited) if url.endswith("town_board.php") else _page(url)
        after = revize.list_recent(RIB, SINCE)
        self.assertEqual({r["id"] for r in after}, before)
        self.assertIn(("936962", "2026-11-04"), [(r["id"], r["date"]) for r in after])

    def test_two_villages_cannot_share_an_id(self):
        # Record numbers are per site (both villages have a row 967), so the id starts with a number for the site.
        self.assertNotEqual(revize._site_number(RIB), revize._site_number(ROTH))
        rib = {r["id"] for r in revize.list_recent(RIB, date(2025, 1, 1))}
        roth = {r["id"] for r in revize.list_recent(ROTH, date(2025, 1, 1))}
        self.assertFalse(rib & roth)
        self.assertEqual(revize._site_number({"portal": "https://ribmountainwi.gov/x"}), revize._site_number(RIB),
                         "www. or a different page on the site doesn't change it")


class AgendaTextTest(RevizeCase):
    def test_agenda_text_is_read_from_the_agenda_file(self):
        self.pdf.return_value = (FIXTURES / "rib_mountain_agenda_2026-11-17.txt").read_text(encoding="utf-8")
        text = revize.fetch_agenda_text(RIB, REGULAR_NOV_17)
        self.pdf.assert_called_once_with(REGULAR_NOV_17.split("#")[0])
        self.get.assert_not_called()        # no page fetch: the doc_url names the file
        self.assertIn("NOVEMBER 17, 2026, MEETING AT 6:00 P.M.", text)
        self.assertIn("6. Discussion and Action on Resolution # 26-12 Adoption of the Village Tax Levy", text)

    def test_symbol_font_bullets_are_dropped(self):
        self.pdf.return_value = "Comments From the Public\n A resident spoke about the levy.\n" + "x" * 100
        self.assertNotIn("", revize.fetch_agenda_text(RIB, REGULAR_NOV_17))

    def test_scanned_agenda_has_no_text(self):
        self.pdf.return_value = None        # what engine.pdftext returns for a scan with no text layer
        self.assertIsNone(revize.fetch_agenda_text(RIB, REGULAR_NOV_17))

    def test_a_row_with_no_agenda_links_its_page_and_has_no_text(self):
        upcoming = revize.fetch_upcoming(RIB, "rib_mountain", 45)
        dec_1 = next(u for u in upcoming if u["date"] == "2026-12-01")
        self.assertEqual(dec_1["url"], RIB_PAGES + "town_board.php#agendas_minutes_rz970")
        self.assertIsNone(revize.fetch_agenda_text(RIB, dec_1["url"]))
        self.assertIsNone(revize.fetch_agenda_text(RIB, RIB_PAGES + "town_board.php"))
        self.pdf.assert_not_called()

    def test_docx_is_read_and_legacy_doc_is_not(self):
        body = "".join(f"<w:p><w:r><w:t>{line}</w:t></w:r></w:p>" for line in (
            "VILLAGE BOARD MEETING MINUTES", "Call to Order:",
            "Motioned by Stroik/Luedtke to Approve the Minutes as Presented. Questioned and carried 7:0.",
            "Motioned by Kennedy/Schremp to Adjourn. Questioned and carried 7:0."))
        xml = ('<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
               f"<w:body>{body}</w:body></w:document>")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("word/document.xml", xml)
        with mock.patch("engine.adapters.revize.requests.get", return_value=_Response(content=buf.getvalue())) as get:
            text = revize.fetch_agenda_text(ROTH, "https://www.rothschildwi.com/4-28-2025.docx#rz836")
            self.assertIsNone(revize.fetch_agenda_text(ROTH, "https://www.rothschildwi.com/old%20minutes.doc#rz12"))
        get.assert_called_once()
        self.assertEqual(text.splitlines()[1], "Call to Order:")
        self.assertIn("Motioned by Kennedy/Schremp to Adjourn. Questioned and carried 7:0.", text)


class MinutesTextTest(RevizeCase):
    def test_minutes_are_found_through_the_meetings_row(self):
        self.pdf.return_value = (FIXTURES / "rothschild_minutes_2026-10-26.txt").read_text(encoding="utf-8")
        doc_url = "https://www.rothschildwi.com/10-26-2026%20Village%20Board%20Agenda.pdf#rz995"
        text = revize.fetch_minutes_text(ROTH, doc_url)
        self.pdf.assert_called_once_with("https://www.rothschildwi.com/10-26-2026%20Village%20Board%20Minutes.pdf")
        self.assertIn("Motioned by Stroik/Luedtke to Approve", text)
        self.assertIn("Questioned and carried 7:0.", text)

    def test_same_agenda_file_two_bodies_each_gets_its_own_minutes(self):
        # Oct. 26: the board's row and the utility commission's row are different records with different minutes.
        self.pdf.return_value = "minutes " * 40
        revize.fetch_minutes_text(ROTH, "https://www.rothschildwi.com/10-26-2026%20Water%20Utility%20Agenda.pdf#rz994")
        self.pdf.assert_called_once_with("https://www.rothschildwi.com/10-26-2026%20Water%20Utility%20Minutes.pdf")

    def test_none_until_minutes_are_posted(self):
        self.assertIsNone(revize.fetch_minutes_text(RIB, REGULAR_NOV_17))
        self.pdf.assert_not_called()

    def test_row_is_found_by_record_number_after_the_agenda_file_is_replaced(self):
        self.pdf.return_value = "minutes " * 40
        stored = RIB_FILES + "Town%20Board/2026/Agenda/an%20earlier%20file%20name.pdf#rz962"
        self.assertTrue(revize.fetch_minutes_text(RIB, stored))
        self.pdf.assert_called_once_with(MINUTES_NOV_5)

    def test_scanned_minutes_and_unknown_urls_give_none(self):
        self.assertIsNone(revize.fetch_minutes_text(RIB, RESCHEDULED_NOV_5), "a scan: no text layer")
        self.pdf.assert_called_once_with(MINUTES_NOV_5)
        self.assertIsNone(revize.fetch_minutes_text(RIB, RIB_FILES + "x.pdf#rz99999"), "no such row")
        self.assertIsNone(revize.fetch_minutes_text(RIB, RIB_PAGES + "town_board.php#agendas_minutes_rz970"))
        self.assertIsNone(revize.fetch_minutes_text(RIB, "https://example.com/agenda.pdf"))


class UpcomingTest(RevizeCase):
    RULES = [
        {"name": "Village Board Regular Meeting", "weekday": 1, "nth": 1, "time": "6:00 PM"},
        {"name": "Village Board Regular Meeting", "weekday": 1, "nth": 3, "time": "6:00 PM",
         "url": RIB_PAGES + "town_board.php"},
        {"name": "Plan Commission Regular Meeting", "weekday": 2, "nth": 2, "time": "5:00 PM"},
    ]

    def test_listed_meetings_merge_with_the_rules(self):
        rows = revize.fetch_upcoming({**RIB, "fallback_rules": self.RULES}, "rib_mountain", 45)
        self.assertEqual(rows, [
            # listed with no agenda yet: the row's anchor, and the time of the rule that covers it
            {"date": "2026-12-01", "time": "6:00 PM", "name": "Village Board Regular Meeting",
             "url": RIB_PAGES + "town_board.php#agendas_minutes_rz970", "source": "rib_mountain"},
            {"date": "2026-12-09", "time": "5:00 PM", "name": "Plan Commission Regular Meeting",
             "url": RIB_PAGES + "index.php", "source": "rib_mountain"},
            {"date": "2026-12-15", "time": "6:00 PM", "name": "Village Board Regular Meeting",
             "url": RIB_PAGES + "town_board.php", "source": "rib_mountain"},
        ])

    def test_without_rules_only_listed_meetings(self):
        rows = revize.fetch_upcoming(RIB, "rib_mountain", 45)
        self.assertEqual([(r["date"], r["time"], r["name"]) for r in rows],
                         [("2026-12-01", "", "Village Board Regular Meeting")])
        self.assertEqual(set(rows[0]), {"date", "time", "name", "url", "source"})

    def test_cancelled_meeting_is_neither_listed_nor_projected(self):
        for p in _on(2026, 10, 12):
            p.start()
            self.addCleanup(p.stop)
        rows = revize.fetch_upcoming({**RIB, "fallback_rules": self.RULES}, "rib_mountain", 10)
        self.assertEqual([(r["date"], r["time"], r["name"]) for r in rows], [
            # Oct. 14, the second Wednesday: the Plan Commission row says CANCELLED
            ("2026-10-20", "", "Village Board Special Budget Workshop #4"),
            ("2026-10-20", "6:00 PM", "Village Board Regular Meeting"),
        ])
        self.assertTrue(rows[1]["url"].endswith("01%20261020%20VB%20Agenda.pdf#rz960"), "posted agenda is the link")

    def test_rothschild_joint_meeting_once_with_the_rule_time(self):
        rules = [{"name": "Village Board", "weekday": 0, "nth": n, "time": "6:30 PM"} for n in (2, 4)]
        rows = revize.fetch_upcoming({**ROTH, "fallback_rules": rules}, "rothschild", 30)
        self.assertEqual([(r["date"], r["time"], r["name"]) for r in rows], [
            ("2026-11-23", "6:30 PM", "Village Board"), ("2026-12-14", "6:30 PM", "Village Board")])
        self.assertTrue(rows[0]["url"].endswith("Agenda.pdf#rz1009"))
        self.assertEqual(rows[1]["url"], ROTH_PAGES + "index.php")


class FailureTest(RevizeCase):
    def test_page_without_meeting_rows_is_structure_drift(self):
        drifted = "<html><body><h1>Village Board of Trustees</h1><ul><li>11/17/26 Regular Meeting</li></ul></body></html>"
        self.get.side_effect = lambda url, **kw: _Response(text=drifted)
        with self.assertRaises(AdapterStructureError):
            revize.list_recent(RIB, SINCE)
        with self.assertRaises(AdapterStructureError):
            revize.fetch_upcoming(RIB, "rib_mountain", 45)
        with self.assertRaises(AdapterStructureError):
            revize.fetch_minutes_text(RIB, RESCHEDULED_NOV_5)

    def test_outage_raises_and_is_not_remembered(self):
        self.get.side_effect = requests.ConnectionError("connection refused")
        with mock.patch("engine.net.time.sleep"):
            with self.assertRaises(UpstreamUnavailableError):
                revize.list_recent(RIB, SINCE)
            with self.assertRaises(UpstreamUnavailableError):
                revize.fetch_upcoming(RIB, "rib_mountain", 45)
        self.assertEqual(self.get.call_count, 6, "three attempts each time")
        self.get.side_effect = _page
        self.assertEqual(len(revize.list_recent(RIB, SINCE)), 7, "the next run reads the page again")

    def test_http_error_is_an_outage(self):
        self.get.side_effect = lambda url, **kw: _Response(status_code=503)
        with mock.patch("engine.net.time.sleep"), self.assertRaises(UpstreamUnavailableError):
            revize.list_recent(ROTH, SINCE)


class NewBoardsTest(unittest.TestCase):
    """docs/new-boards/*.json for the two Revize villages load as jurisdictions."""

    def test_jurisdiction_files_are_valid_and_cannot_collide(self):
        boards = [json.loads((ROOT / "docs" / "new-boards" / f"{key}.json").read_text(encoding="utf-8"))
                  for key in ("rib_mountain", "rothschild")]
        raw = raw_instance()
        raw["jurisdictions"] += boards
        cfg = InstanceConfig(raw, Path("instance.json"))
        for board in boards:
            jur = cfg.jurisdiction(board["key"])
            self.assertEqual(jur.agendas_adapter, "revize")
            self.assertIsNone(jur.video)
            bodies = [p["body"] for p in jur.agendas["pages"]]
            self.assertEqual(len(set(bodies)), len(bodies))
            self.assertEqual(bodies[0], "Village Board")
        self.assertEqual(len({revize._site_number(b["agendas"]) for b in boards}), 2)


# ── Draft minutes from a later meeting's packet ──────────────────────────────

AGENDA_DEC_14 = ("ROTHSCHILD VILLAGE BOARD ... 5. Board, Committees, or Commission Referrals 6. Minutes of Previous "
                 "Meeting(s): Joint Water Utility Commission and Village Board Meeting Minutes of November 23, 2026 "
                 "7. Discussion and Possible Action Regarding the 2027 Fee Schedule")
AGENDA_NOV_23 = ("6. Minutes of Previous Meeting(s): Outdoor Recreation Committee Meeting Minutes of February 4, 2026 "
                 "Aquatic Center Commission Meeting Minutes of May 7, 2026 Planning & Zoning Meeting Minutes of "
                 "October 26, 2026 Village Board Meeting Minutes of November 9, 2026 Administrative Meeting Minutes "
                 "of November 13, 2026 7. Motion to Open the Public Hearing - for the 2027 Budget and Tax Levy")
HEAD = "| v VILLAGE OF ROTHSCHILD A Joint WATER UTILITY COMMISSION and VILLAGE BOARD MEETING MINUTES {} Accepted: "
BODIES = ["Village Board", "Water Utility Commission", "Planning and Zoning Commission", "Administrative Committee",
          "Riverside Fire Board", "Riverside Fire Commission", "Board of Review", "Tourism Commission"]
CFG = {"packet_minutes": True, "pages": [{"body": b, "url": "u"} for b in BODIES]}


class PacketMinutesTest(unittest.TestCase):
    def listed(self, agenda, body, day):
        return revize.minutes_listed(agenda, body, day, BODIES)

    def test_an_agenda_lists_a_bodys_minutes_by_name_and_date(self):
        self.assertTrue(self.listed(AGENDA_DEC_14, "Village Board", "2026-11-23"))
        self.assertTrue(self.listed(AGENDA_DEC_14, "Water Utility Commission", "2026-11-23"), "a joint meeting")
        self.assertFalse(self.listed(AGENDA_DEC_14, "Village Board", "2026-11-09"))
        self.assertTrue(self.listed(AGENDA_NOV_23, "Village Board", "2026-11-09"))
        self.assertTrue(self.listed(AGENDA_NOV_23, "Planning and Zoning Commission", "2026-10-26"),
                        "the agenda leaves out Commission")
        self.assertTrue(self.listed(AGENDA_NOV_23, "Administrative Committee", "2026-11-13"))
        self.assertFalse(self.listed(AGENDA_NOV_23, "Village Board", "2026-11-13"),
                         "another body's minutes of that day are not this body's")
        self.assertFalse(self.listed(AGENDA_NOV_23, "Tourism Commission", "2026-11-09"))
        self.assertFalse(self.listed("", "Village Board", "2026-11-09"))
        fire = "Riverside Fire Commission Meeting Minutes of November 18, 2026"
        self.assertFalse(self.listed(fire, "Riverside Fire Board", "2026-11-18"), "two bodies one word apart")

    def test_a_page_headed_as_minutes_gives_its_body_and_date(self):
        words, day = revize.minutes_headed(HEAD.format("November 9, 2026") + "1, Call to Order: ...")
        self.assertEqual(day, "2026-11-09")
        self.assertTrue(revize._belongs(words, "Village Board", BODIES))
        self.assertEqual(revize.minutes_headed("4 VILLAGE OF ROTHSCHILD ( A VILLAGE BOARD MEETING MINUTES iy: November 9, "
                                               "2026 Accepted: 1. Call to Order")[1], "2026-11-09", "stray marks from a scan")
        words, day = revize.minutes_headed("4 VILLAGE OF ROTHSCHILD Planning and Zoning Commission /? October 26, 2026 "
                                           "Accepted: 1. Call to Order")
        self.assertEqual(day, "2026-10-26", "the template without the word Minutes")
        self.assertTrue(revize._belongs(words, "Planning and Zoning Commission", BODIES))
        self.assertFalse(revize._belongs(words, "Village Board", BODIES),
                         "the village's name in every heading does not make a page the Village Board's")
        self.assertIsNone(revize.minutes_headed("Memo to the board. The minutes of the last meeting were long."))
        self.assertIsNone(revize.minutes_headed("ROTHSCHILD VILLAGE BOARD 211 Grand Avenue AGENDA December 14, 2026"))

    def rows(self):
        def row(record, day, minutes=None):
            return {"record": record, "date": day, "name": "Village Board", "body": "Village Board", "held": True,
                    "agenda": f"https://v.example/{day} agenda.pdf", "packet": f"https://v.example/{day} packet.pdf",
                    "minutes": minutes, "url": f"https://v.example/{day} agenda.pdf#rz{record}"}
        return [row("4", "2026-12-14"), row("3", "2026-11-23"), row("2", "2026-11-09"),
                row("1", "2026-10-26", "https://v.example/minutes.pdf")]

    def find(self, record, packets, cfg=None):
        """draft_minutes for one row; `packets` maps a packet's day to its pages."""
        import tempfile
        agendas = {"2026-12-14": AGENDA_DEC_14, "2026-11-23": AGENDA_NOV_23}
        rows = self.rows()
        url = next(r["url"] for r in rows if r["record"] == record)
        self.read = []

        def read_packet(packet_url):
            day = packet_url.rsplit("/", 1)[1][:10]
            self.read.append(day)
            return packets.get(day, []), [True] * len(packets.get(day, []))

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(revize, "PACKETS_READ", Path(tmp) / "packets_read.json"), \
                mock.patch.object(revize, "_rows", lambda cfg: iter(rows)), \
                mock.patch.object(revize, "_document_text", lambda u: agendas.get(u.rsplit("/", 1)[1][:10])), \
                mock.patch.object(revize, "_read_packet", read_packet):
            first = revize.draft_minutes(cfg or CFG, url)
            self.again = revize.draft_minutes(cfg or CFG, url)
        return first

    def test_minutes_are_taken_when_the_agenda_and_the_packets_heading_agree(self):
        pages = ["ROTHSCHILD VILLAGE BOARD agenda page",
                 HEAD.format("November 9, 2026") + "1. Call to Order: called to order at 6:30. Motion carried 7:0.",
                 HEAD.format("November 9, 2026") + "Meeting adjourned at 9:35 p.m.", "Memo: 2027 fee schedule"]
        text = self.find("2", {"2026-11-23": pages})
        self.assertIn("carried 7:0", text)
        self.assertIn("adjourned at 9:35", text)
        self.assertNotIn("fee schedule", text, "only the pages headed as these minutes")
        self.assertTrue(textutil.is_draft_minutes(text))
        self.assertIn("November 23, 2026 meeting", text, "the note names the packet they came from")
        self.assertTrue(pdftext.was_scanned(text))

    def test_a_heading_with_another_date_is_never_taken_and_the_packet_is_read_once(self):
        # The clerk's Dec. 14 packet headed the Nov. 23 minutes "November 9".
        pages = [HEAD.format("November 9, 2026") + "Motion carried 7:0."]
        self.assertIsNone(self.find("3", {"2026-12-14": pages}))
        self.assertIsNone(self.again)
        self.assertEqual(self.read, ["2026-12-14"], "the second run knows what the packet held")

    def test_the_wrongly_headed_packet_is_not_taken_for_the_meeting_its_heading_names(self):
        # Nov. 9's own search: the Dec. 14 agenda lists Nov. 23, so that packet is never opened for it.
        self.assertIsNone(self.find("2", {"2026-12-14": [HEAD.format("November 9, 2026") + "x"]}))
        self.assertEqual(self.read, ["2026-11-23"], "only the packet whose agenda lists Nov. 9")

    def test_a_committees_minutes_are_found_in_the_packet_of_the_board_that_approves_them(self):
        rows = self.rows() + [{"record": "9", "date": "2026-11-13", "name": "Administrative Committee",
                               "body": "Administrative Committee", "held": True, "packet": None, "minutes": None,
                               "agenda": "https://v.example/2026-11-13 ac agenda.pdf",
                               "url": "https://v.example/2026-11-13 ac agenda.pdf#rz9"}]
        page = ("4 VILLAGE OF ROTHSCHILD Administrative Committee Meeting Minutes ies. November 13, 2026 Accepted: "
                "1. Call to Order ... 6. Adjourn")
        import tempfile
        def found(cfg):
            with tempfile.TemporaryDirectory() as tmp, \
                    mock.patch.object(revize, "PACKETS_READ", Path(tmp) / "p.json"), \
                    mock.patch.object(revize, "_rows", lambda c: iter(rows)), \
                    mock.patch.object(revize, "_document_text", lambda u: AGENDA_NOV_23 if "2026-11-23" in u else None), \
                    mock.patch.object(revize, "_read_packet", lambda u: ([page], [True])):
                return revize.draft_minutes(cfg, rows[-1]["url"])
        self.assertIn("Call to Order", found({**CFG, "packet_minutes": ["Village Board"]}))
        self.assertIsNone(found(CFG), "its own packets only, and it posts none")

    def test_another_bodys_minutes_of_the_same_day_are_not_mixed_in(self):
        pz = "4 VILLAGE OF ROTHSCHILD Planning and Zoning Commission /? November 9, 2026 Accepted: 1. Call to Order. Adjourn."
        mine = HEAD.format("November 9, 2026") + "1. Call to Order. Carried 7:0. Adjourned."
        text = self.find("2", {"2026-11-23": [pz, mine]})
        self.assertIn("Carried 7:0", text)
        self.assertNotIn("Planning and Zoning", text)

    def test_a_page_whose_heading_was_not_read_stays_in_its_minutes(self):
        first = HEAD.format("November 9, 2026") + "1. Call to Order. Motion to adjourn to closed session."
        last = HEAD.format("November 9, 2026") + "Meeting adjourned."
        text = self.find("2", {"2026-11-23": [first, "a page whose heading was not read", last, "Memo: fees"]})
        self.assertIn("a page whose heading was not read", text)
        self.assertIn("Meeting adjourned", text)
        self.assertNotIn("Memo: fees", text)

    def test_minutes_missing_a_page_are_not_taken(self):
        pages = [HEAD.format("November 9, 2026") + "8. Motion to Reconvene. Meeting adjourned at 9:35 p.m."]
        self.assertIsNone(self.find("2", {"2026-11-23": pages}), "no call to order: the first page was not read")

    def test_nothing_is_looked_for_without_the_setting(self):
        self.assertIsNone(self.find("2", {"2026-11-23": [HEAD.format("November 9, 2026")]}, cfg={"pages": []}))
        self.assertEqual(self.read, [])


class PacketMemosTest(unittest.TestCase):
    AGENDA = ("ROTHSCHILD VILLAGE BOARD AGENDA December 14, 2026. " + " ".join(
        f"{n}. Discussion and Possible Action Regarding {what}" for n, what in enumerate(
            ["the 2027 Fee Schedule", "Salary Resolution 2026-10", "Cedar Creek Recreation Area Newsletter Draft",
             "Intergovernmental Agreement with Kronenwetter", "Public Fire Protection Rate Charge"], 7)) + " ") * 2
    MEMO = ("To: Village Board. From: Administrator. Staff recommend raising the building permit fee because the "
            "inspection contract costs more next year. The finance committee looked at three neighboring villages "
            "before settling on the proposed amounts, which would bring in about nine thousand dollars. ") * 3
    MINUTES = (HEAD.format("November 23, 2026") + "1. Call to Order. Motion carried seven to zero on everything. " * 12
               + "Meeting adjourned at 9:35 p.m.")
    PRICES = "Lighting Testing Fee " + "Photocopies ........ssccssssssssesnssrseesnssensesseessessneeseesnen 25 cents " * 20
    TABLE = "TAX LEVY 2026 2027 CHANGE " + "$4,000,000 | 3.5% | 1,234,567 | 89.0 | 12/31 | " * 30

    def text(self, pages, cfg=None, scanned=None):
        rows = [{"record": "4", "date": "2026-12-14", "name": "Village Board", "body": "Village Board", "held": True,
                 "agenda": "https://v.example/a.pdf", "packet": "https://v.example/p.pdf", "minutes": None,
                 "url": "https://v.example/a.pdf#rz4"}]
        with mock.patch.object(revize, "_rows", lambda c: iter(rows)), \
                mock.patch.object(revize, "_document_text", lambda u: self.AGENDA), \
                mock.patch.object(revize, "_read_packet", lambda u: (pages, scanned or [True] * len(pages))) as self.read:
            return revize.fetch_agenda_text(cfg if cfg is not None else {"packet_memos": True}, rows[0]["url"])

    def test_memos_follow_the_agenda_and_minutes_tables_and_the_agenda_again_do_not(self):
        text = self.text([self.AGENDA, self.MINUTES, self.MEMO, self.TABLE, self.PRICES, "cover"])
        self.assertTrue(text.startswith(pdftext.SCAN_NOTE), "read from a scan: the summary says so")
        self.assertIn(textutil.PACKET_NOTE, text)
        self.assertLess(text.index("ROTHSCHILD VILLAGE BOARD AGENDA"), text.index(textutil.PACKET_NOTE))
        after = text.split(textutil.PACKET_NOTE)[1]
        self.assertIn("Staff recommend raising", after)
        self.assertNotIn("carried seven to zero", after, "another meeting's outcomes are never handed on")
        self.assertNotIn("TAX LEVY", after)
        self.assertNotIn("Photocopies", after)
        self.assertNotIn("AGENDA", after)

    def test_the_agenda_alone_without_the_setting_a_readable_packet_or_any_memo(self):
        self.assertEqual(self.text([self.MEMO], cfg={}), self.AGENDA)
        self.assertEqual(self.text([self.AGENDA, self.MINUTES]), self.AGENDA)
        with mock.patch.object(revize, "_rows", lambda c: iter([])):
            pass
        rows_fail = mock.Mock(side_effect=requests.ConnectionError("no answer"))
        rows = [{"record": "4", "packet": "p", "name": "Village Board", "date": "2026-12-14"}]
        with mock.patch.object(revize, "_rows", lambda c: iter(rows)), \
                mock.patch.object(revize, "_document_text", lambda u: self.AGENDA), \
                mock.patch.object(revize, "_read_packet", rows_fail):
            self.assertEqual(revize.fetch_agenda_text({"packet_memos": True}, "https://v.example/a.pdf#rz4"), self.AGENDA)

    def test_minutes_headed_on_their_first_page_only_are_left_out_to_their_adjournment(self):
        first = HEAD.format("November 23, 2026") + "1. Call to Order. The board took up the levy. " * 12
        second = "The trustees voted seven to zero to buy the plow truck from the county. " * 10 + "Meeting adjourned."
        after = self.text([first, second, self.MEMO]).split(textutil.PACKET_NOTE)[1]
        self.assertNotIn("plow truck", after)
        self.assertIn("Staff recommend raising", after)

    def test_the_scan_note_goes_only_with_memos_that_were_scans(self):
        pages = [self.AGENDA, self.MEMO, self.TABLE]
        self.assertFalse(pdftext.was_scanned(self.text(pages, scanned=[False, False, True])), "only a left-out page was a scan")
        self.assertTrue(pdftext.was_scanned(self.text(pages, scanned=[False, True, False])))

    def test_memos_are_capped(self):
        text = self.text([self.MEMO] * 60)
        self.assertLessEqual(len(text.split(textutil.PACKET_NOTE)[1]), revize.PACKET_MEMO_CHARS + 2)


class OwnPacketMinutesTest(unittest.TestCase):
    """Rib Mountain: each body's own next packet, the first page headed, the rest not."""
    BODIES = ["Village Board", "Plan Commission", "Park Commission", "Finance & Economic Committee",
              "Public Safety Committee", "Pedestrian & Bicycle Safety Subcommittee", "Tourism Commission"]
    CFG = {"packet_minutes": True, "pages": [{"body": b, "url": "u"} for b in BODIES]}

    def test_listings_by_date_in_words_or_figures(self):
        for agenda, day in (("3. Discussion and Action on Minutes of the 12/15/2026 Regular Meeting 4.", "2026-12-15"),
                            ("4) Discussion and Action on the Minutes of the 11/17/26 Safety Committee Meeting", "2026-11-17"),
                            ("3) Discussion and Action on the Minutes of the November 11, 2026, Regular Meeting", "2026-11-11"),
                            ("4) Discussion and Action on Minutes of August 20, 2026 5) Reports", "2026-08-20")):
            self.assertTrue(revize.minutes_listed(agenda, "Village Board", day, self.BODIES, own=True), agenda)
            self.assertFalse(revize.minutes_listed(agenda, "Village Board", "2026-10-01", self.BODIES, own=True))
        self.assertFalse(revize.minutes_listed("Minutes of the 12/15/2026 Regular Meeting", "Park Commission",
                                               "2026-12-15", self.BODIES), "on another body's agenda the body must be named")

    def test_headings(self):
        for head, body, day in (
                ("Village Board of Trustees Meeting Minutes December 15, 2026 Call to Order", "Village Board", "2026-12-15"),
                ("VILLAGE OF RIB MOUNTAIN PLANNING COMMISSION MEETING MINUTES November 11th, 2026 Call to Order", "Plan Commission", "2026-11-11"),
                ("Rib Mountain Park Commission November 9, 2026 Meeting Minutes Call to Order", "Park Commission", "2026-11-09"),
                ("Finance & Economic Committee Meeting Minutes September 29, 2026 Call to Order", "Finance & Economic Committee", "2026-09-29"),
                ("VILLAGE OF RIB MOUNTAIN Public Safety Committee Meeting November 17, 2026 Call to Order -Roll Call", "Public Safety Committee", "2026-11-17"),
                ("VILLAGE OF RIB MOUNTAIN Tourism Commission - Meeting Minutes June 2, 2026 Call to Order", "Tourism Commission", "2026-06-02")):
            words, found = revize.minutes_headed(head)
            self.assertEqual(found, day, head)
            self.assertTrue(revize._belongs(words, body, self.BODIES), head)
            self.assertEqual([b for b in self.BODIES if revize._belongs(words, b, self.BODIES)], [body], head)
        self.assertIsNone(revize.minutes_headed(
            "P S C UBLIC AFETY OMMITTEE OFFICIAL NOTICE & AGENDA THIS AGENDA SHALL SERVE AS NOTICE FOR THE REGULAR MEETING "
            "January 5, 2027 1) Call to Order"), "an agenda is not minutes")
        self.assertIsNone(revize.minutes_headed("ITEM: Stop Sign. At the November 11th Public Safety meeting, the committee"))

    FIRST = ("VILLAGE OF RIB MOUNTAIN Public Safety Committee Meeting November 17, 2026 Call to Order -Roll Call "
             "The Regular Meeting was called to order. Motion to adjourn to closed session carried.")
    MIDDLE = "Discussion and Recommendation on Tunnel Cameras. Motion carried 5-0."
    LAST = "Future agenda items. Motion by A/B to adjourn at 6:40 p.m. Carried."
    MEMO = "ITEM: Ordinance Prohibiting Pedestrian Activities ISSUES: many complaints"

    def run_of(self, pages):
        return revize._minutes_run(pages, "Public Safety Committee", "2026-11-17", self.BODIES)

    def test_the_run_goes_from_the_headed_page_to_adjournment_and_no_further(self):
        self.assertEqual(self.run_of(["agenda ... adjourn", self.FIRST, self.MIDDLE, self.LAST, self.MEMO]), [1, 2, 3])

    def test_a_run_with_no_end_or_no_such_heading_is_not_taken(self):
        self.assertIsNone(self.run_of([self.FIRST, self.MIDDLE]), "the adjournment is past what was read")
        self.assertIsNone(self.run_of([self.FIRST] + [self.MIDDLE] * 12 + [self.LAST]), "too long to be one meeting")
        self.assertEqual(self.run_of([self.MIDDLE, self.LAST, self.MEMO]), [])
        other = self.FIRST.replace("November 17", "September 1")
        self.assertEqual(self.run_of([other, self.LAST]), [], "another meeting's minutes")

    def test_draft_minutes_from_the_bodys_own_next_packet(self):
        def row(record, day):
            return {"record": record, "date": day, "name": "Public Safety Committee Regular Meeting",
                    "body": "Public Safety Committee", "held": True, "agenda": f"https://v.example/{day} a.pdf",
                    "packet": f"https://v.example/{day} p.pdf", "minutes": None, "url": f"https://v.example/{day} a.pdf#rz{record}"}
        rows = [row("2", "2027-01-05"), row("1", "2026-11-17")]
        agenda = "4) Discussion and Action on the Minutes of the 11/17/26 Safety Committee Meeting 5) Ordinance"
        import tempfile
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(revize, "PACKETS_READ", Path(tmp) / "p.json"), \
                mock.patch.object(revize, "_rows", lambda c: iter(rows)), \
                mock.patch.object(revize, "_document_text", lambda u: agenda), \
                mock.patch.object(revize, "_read_packet", lambda u: (["agenda", self.FIRST, self.MIDDLE, self.LAST, self.MEMO], [False, False, False, False, True])):
            text = revize.draft_minutes(self.CFG, rows[1]["url"])
        self.assertTrue(textutil.is_draft_minutes(text))
        self.assertFalse(pdftext.was_scanned(text), "typed minutes carry no scan note, whatever else in the packet is a scan")
        self.assertIn("January 5, 2027 meeting", text)
        self.assertIn("Tunnel Cameras", text)
        self.assertNotIn("ISSUES", text)


if __name__ == "__main__":
    unittest.main()
