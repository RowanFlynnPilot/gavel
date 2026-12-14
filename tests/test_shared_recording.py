"""Two meetings in one recording: a board that holds a committee of the whole
and then a special meeting posts one recording, and each meeting gets its own
part of the transcript. Also the abbreviations on a village's audio page.
No network.

Run: python -m unittest discover tests
"""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from engine import fetch_transcripts as ft
from engine.adapters import boardbook
from helpers import make_config

FILLER = "The administrator walked through the slides on enrollment and state aid. " * 8
SITTING = (
    "Welcome everyone. It is Monday, October 26, 2026 and I am calling the committee of the whole meeting "
    "to order. Agenda item two, approving the minutes. " + FILLER +
    "I'm seeking a motion to adjourn. >> Second. >> All in favor? >> Aye. Motion carries. Thank you. "
    "It is 6:05 on Monday, October 26th, and I'm calling the special meeting to order. Agenda item two, "
    "approval of the consent agenda. " + FILLER +
    "We are here to adopt the final budget and set the tax levy. >> So moved. >> Second. Motion carries.")


class PartTest(unittest.TestCase):
    def test_each_meeting_gets_its_own_part(self):
        special = boardbook.part_held_in("Special Meeting - 2026-10-26", SITTING)
        self.assertTrue(special.startswith("It is 6:05 on Monday, October 26th, and I'm calling the special meeting"))
        self.assertTrue(special.endswith("set the tax levy. >> So moved. >> Second. Motion carries."))
        self.assertNotIn("committee of the whole", special)

        whole = boardbook.part_held_in("Committee of the Whole Meeting - 2026-10-26", SITTING)
        self.assertTrue(whole.startswith("It is Monday, October 26, 2026 and I am calling the committee"))
        self.assertTrue(whole.endswith("Motion carries. Thank you."))
        self.assertNotIn("tax levy", whole)

    def test_no_call_to_order_by_that_name_is_no_part(self):
        self.assertIsNone(boardbook.part_held_in("Regular Meeting - 2026-10-26", SITTING))
        self.assertIsNone(boardbook.part_held_in("Special Meeting - 2026-10-26",
                                                 "We will hold a special meeting next month. " + FILLER))

    def test_two_calls_for_the_same_kind_are_not_guessed_between(self):
        twice = SITTING + " " + FILLER + "I am calling the special meeting to order again after the recess. " + FILLER
        self.assertIsNone(boardbook.part_held_in("Special Meeting - 2026-10-26", twice))

    def test_a_closed_meeting_claims_nothing(self):
        text = "I am calling the closed meeting to order. " + FILLER
        self.assertIsNone(boardbook.part_held_in("Closed Meeting - 2026-10-26", text))

    def test_a_few_words_after_the_call_are_not_a_meeting(self):
        self.assertIsNone(boardbook.part_held_in(
            "Special Meeting - 2026-10-26", FILLER + "I'm calling the special meeting to order. Oh, the feed cut."))


class FindTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.cfg = make_config()
        self.board = next(j.key for j in self.cfg.jurisdictions if j.agendas_adapter == "boardbook" and j.video)
        (self.dir / "transcripts").mkdir()
        (self.dir / "transcripts" / "bb_1.txt").write_text(SITTING, encoding="utf-8")
        self.state = {"processed": {
            "bb_1": {"title": "Committee of the Whole Meeting - 2026-10-26", "source": self.board,
                     "meeting_date": "20261026", "video_url": "https://www.youtube.com/watch?v=abc"},
            "bb_2": {"title": "Special Meeting - 2026-10-26", "source": self.board, "meeting_date": "20261026"},
            "bb_3": {"title": "Special Meeting - 2026-11-09", "source": self.board, "meeting_date": "20261109"},
            "bb_4": {"title": "Closed Meeting - 2026-10-26", "source": self.board, "meeting_date": "20261026"}}}
        (self.dir / "state.json").write_text(json.dumps(self.state), encoding="utf-8")
        self.meetings = [
            {"id": "bb_1", "source": self.board, "isAgendaOnly": False, "title": "Committee of the Whole Meeting"},
            {"id": "bb_2", "source": self.board, "isAgendaOnly": True, "title": "Special Meeting"},
            {"id": "bb_3", "source": self.board, "isAgendaOnly": True, "title": "Special Meeting"},
            {"id": "bb_4", "source": self.board, "isAgendaOnly": True, "title": "Closed Meeting"}]

    def find(self):
        with mock.patch.object(ft, "_load_meetings", return_value=self.meetings), \
                mock.patch.object(ft, "STATE_FILE", self.dir / "state.json"), \
                mock.patch.object(ft, "TRANSCRIPTS_DIR", self.dir / "transcripts"):
            return ft.find_meetings_in_shared_recordings(self.cfg)

    def test_the_agenda_only_meeting_of_the_same_day_gets_its_part_and_the_recordings_address(self):
        found = self.find()
        self.assertEqual([f["id"] for f in found], ["bb_2"], "not another day's meeting, not the closed one")
        self.assertTrue(found[0]["text"].startswith("It is 6:05"))
        self.assertEqual(found[0]["from"], "bb_1")
        self.assertEqual(found[0]["meta"], {
            "title": "Special Meeting - 2026-10-26", "source": self.board, "meeting_date": "20261026",
            "video_url": "https://www.youtube.com/watch?v=abc", "part_of": "bb_1"})

    def test_nothing_until_the_other_meetings_transcript_is_here(self):
        (self.dir / "transcripts" / "bb_1.txt").unlink()
        self.assertEqual(self.find(), [])


class SittingFetchTest(unittest.TestCase):
    """An evening posted as one recording titled for neither of its meetings:
    one caption fetch, and each meeting saved as its own part."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.cfg = make_config()
        self.board = next(j.key for j in self.cfg.jurisdictions if j.agendas_adapter == "boardbook" and j.video)
        (self.dir / "transcripts").mkdir()
        state = {"processed": {
            "bb_1": {"title": "Committee of the Whole Meeting - 2026-10-26", "source": self.board,
                     "meeting_date": "20261026"},
            "bb_2": {"title": "Special Meeting - 2026-10-26", "source": self.board, "meeting_date": "20261026"}}}
        (self.dir / "state.json").write_text(json.dumps(state), encoding="utf-8")
        self.meetings = [
            {"id": "bb_1", "source": self.board, "isAgendaOnly": True, "title": "Committee of the Whole Meeting"},
            {"id": "bb_2", "source": self.board, "isAgendaOnly": True, "title": "Special Meeting"}]
        self.videos = [{"id": "livelivel1v", "title": "School Board Meeting - 10/26/26 Live Version",
                        "url": "https://www.youtube.com/watch?v=livelivel1v", "live": True}]

    def run_all(self, transcript):
        args = mock.Mock(all=True, push=False, video_ids=[])
        with mock.patch.object(ft, "_load_meetings", return_value=self.meetings), \
                mock.patch.object(ft, "STATE_FILE", self.dir / "state.json"), \
                mock.patch.object(ft, "TRANSCRIPTS_DIR", self.dir / "transcripts"), \
                mock.patch.object(ft, "UNAVAILABLE_FILE", self.dir / "transcripts" / "unavailable.json"), \
                mock.patch.object(ft.youtube, "list_videos", return_value=self.videos), \
                mock.patch.object(ft, "find_agenda_only_meetings", return_value=[]), \
                mock.patch.object(ft, "find_audio_matches", return_value=[]), \
                mock.patch.object(ft, "find_own_channel_matches", return_value=[]), \
                mock.patch.object(ft, "find_unprocessed_channel_videos", return_value=[]), \
                mock.patch.object(ft, "fetch_transcript", return_value=transcript) as fetch, \
                contextlib.redirect_stdout(io.StringIO()):
            ft._run(args, self.cfg, [])
        return fetch

    def saved(self, name):
        path = self.dir / "transcripts" / name
        return path.read_text(encoding="utf-8") if path.exists() else None

    def test_each_meeting_is_saved_as_its_part_with_the_recordings_address(self):
        fetch = self.run_all(SITTING)
        fetch.assert_called_once_with("livelivel1v")
        self.assertTrue(self.saved("bb_2.txt").startswith("It is 6:05"))
        self.assertNotIn("tax levy", self.saved("bb_1.txt"))
        self.assertEqual(json.loads(self.saved("bb_2.meta.json")), {
            "title": "Special Meeting - 2026-10-26", "source": self.board, "meeting_date": "20261026",
            "video_url": "https://www.youtube.com/watch?v=livelivel1v", "part_of": "livelivel1v"})

    def test_a_meeting_never_called_to_order_by_name_stays_agenda_only(self):
        self.run_all(SITTING.replace("calling the special meeting to order", "calling us back to order"))
        self.assertIsNone(self.saved("bb_2.txt"))
        self.assertIsNone(self.saved("bb_2.meta.json"), "no sidecar pointing a card at a recording it has no part of")
        self.assertIsNotNone(self.saved("bb_1.txt"))

    def test_an_edited_upload_that_day_takes_the_live_versions_place(self):
        self.videos.append({"id": "editededit1", "title": "School Board Committee of the Whole Meeting - 10/26/26",
                            "url": "https://www.youtube.com/watch?v=editededit1"})
        fetch = self.run_all(SITTING)
        fetch.assert_called_once_with("editededit1")
        self.assertEqual(self.saved("bb_1.txt"), SITTING)
        self.assertIsNone(self.saved("bb_2.txt"), "its part comes from bb_1's transcript on the next run")


class AudioTitleTest(unittest.TestCase):
    def test_the_abbreviations_a_village_uses_on_its_audio_page(self):
        for title, body in (("2026 11 12 RDA Meetin Recording", "redevelopment"),
                            ("Redevelopment Authority Meeting", "redevelopment"),
                            ("2026 11 16 PC Meeting Recording", "plan"),
                            ("2026 11 23 VB Meeting Recording", "village_board")):
            self.assertEqual(ft._municipal_meeting_type(title)[0], body, title)


if __name__ == "__main__":
    unittest.main()
