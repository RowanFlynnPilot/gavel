"""Pairing a BoardBook meeting with the district's recording of it. No network.

Run: python -m unittest discover tests
"""

from __future__ import annotations

import unittest

from engine.adapters import boardbook


def video(vid, title):
    return {"id": vid, "title": title, "url": f"https://www.youtube.com/watch?v={vid}"}


def meeting(title, day="20261028", source="east_schools"):
    return {"title": f"{title} - {day[:4]}-{day[4:6]}-{day[6:]}", "meeting_date": day, "source": source}


class MatchTest(unittest.TestCase):
    def test_same_day_and_same_kind_of_meeting(self):
        videos = [video("a", "School Board Regular Meeting - 10/12/26"),
                  video("b", "School Board Committee of the Whole Meeting - 10/26/26")]
        self.assertEqual(boardbook.match_recording(meeting("Regular Meeting", "20261012"), videos)["id"], "a")
        self.assertEqual(boardbook.match_recording(meeting("Committee of the Whole Meeting", "20261026"), videos)["id"], "b")
        self.assertIsNone(boardbook.match_recording(meeting("Regular Meeting", "20261026"), videos))
        self.assertIsNone(boardbook.match_recording(meeting("Regular Meeting", "20261109"), videos))

    def test_two_recordings_of_one_kind_match_nothing(self):
        videos = [video("a", "Regular Meeting - 10/12/26"), video("b", "Regular Meeting Part 2 - 10/12/26")]
        self.assertIsNone(boardbook.match_recording(meeting("Regular Meeting", "20261012"), videos))

    def test_a_specially_named_meeting_takes_the_days_one_plain_recording(self):
        # The district's upload: its everyday title on the annual meeting's date.
        videos = [video("v", "D C Everest School Board Meeting October 28, 2026")]
        annual = meeting("Annual Meeting/Budget Hearing")
        self.assertEqual(boardbook.match_recording(annual, videos)["id"], "v")
        self.assertEqual(boardbook.match_recording(annual, videos, [])["id"], "v")
        self.assertEqual(boardbook.match_recording(meeting("Special School Board Meeting"), videos)["id"], "v")

    def test_not_when_the_regular_meeting_that_day_owns_the_recording(self):
        videos = [video("v", "School Board Meeting October 28, 2026")]
        annual = meeting("Annual Meeting/Budget Hearing")
        self.assertIsNone(boardbook.match_recording(annual, videos, ["Regular School Board Meeting - 2026-10-28"]))
        # A closed meeting is never recorded, so it claims nothing.
        self.assertEqual(boardbook.match_recording(annual, videos, ["Closed Meeting - 2026-10-28"])["id"], "v")

    def test_not_a_recording_of_another_kind_and_not_one_of_several(self):
        annual = meeting("Special Meeting", "20261026")
        self.assertIsNone(boardbook.match_recording(
            annual, [video("c", "School Board Committee of the Whole Meeting - 10/26/26")]))
        self.assertIsNone(boardbook.match_recording(
            annual, [video("a", "School Board Meeting - 10/26/26"), video("b", "School Board Meeting Pt. 2 - 10/26/26")]))
        # A committee meeting or a quorum notice never borrows the plain recording.
        plain = [video("a", "School Board Meeting - 10/26/26")]
        self.assertIsNone(boardbook.match_recording(meeting("Committee of the Whole Meeting", "20261026"), plain))
        self.assertIsNone(boardbook.match_recording(meeting("Public Meeting", "20261026"), plain))


class OthersThatDayTest(unittest.TestCase):
    def test_same_board_same_date_other_meetings_only(self):
        processed = {
            "bb_1": meeting("Annual Meeting/Budget Hearing"),
            "bb_2": meeting("Regular School Board Meeting"),
            "bb_3": meeting("Regular School Board Meeting", day="20261118"),
            "bb_4": meeting("Regular Meeting", source="west_schools"),
            "abc123": {"title": "County Board - 10/28/26", "source": "east_schools", "meeting_date": "20261028"},
        }
        self.assertEqual(boardbook.others_that_day(processed, "bb_1", processed["bb_1"]),
                         ["Regular School Board Meeting - 2026-10-28"])
        self.assertEqual(boardbook.others_that_day(processed, "bb_3", processed["bb_3"]), [])
        self.assertEqual(boardbook.others_that_day({}, "bb_1", processed["bb_1"]), [])


if __name__ == "__main__":
    unittest.main()
