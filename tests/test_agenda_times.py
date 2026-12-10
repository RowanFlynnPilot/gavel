"""Agenda times come from a transcript's time marks and from nowhere else."""
import unittest

from engine import transcripts
from engine.summarize import hold_times


def _agenda(*times):
    return {"agenda": [{"time": t, "item": "x"} for t in times]}


class MarksTest(unittest.TestCase):
    def test_caption_snippets_get_a_mark_about_every_five_minutes(self):
        text = transcripts._with_marks(
            [(0.0, "call to order"), (120.5, "minutes"), (301.2, "bills"), (3725.0, "adjourn")])
        self.assertEqual(text, "[0:00] call to order minutes [5:01] bills [1:02:05] adjourn")
        self.assertEqual(transcripts.mark_seconds(text), [0, 301, 3725])

    def test_snippets_without_a_start_get_no_marks(self):
        self.assertEqual(transcripts._with_marks([(None, "a"), (None, "b")]), "a b")

    def test_vtt_marks_are_the_same_marks(self):
        vtt = "WEBVTT\n\n00:00:01.000 --> 00:00:03.000\nhello\n\n01:06:40.000 --> 01:06:42.000\nbye"
        self.assertEqual(transcripts.parse_vtt(vtt), "[0:01] hello [1:06:40] bye")


class HoldTimesTest(unittest.TestCase):
    def test_no_marks_means_no_times(self):
        out = hold_times(_agenda("0:00", "14:20", "1:30:00"), "And I'm calling the meeting to order.")
        self.assertEqual([a["time"] for a in out["agenda"]], ["N/A", "N/A", "N/A"])

    def test_times_inside_the_marks_are_kept(self):
        out = hold_times(_agenda("0:00", "7:30", "14:00"), "[0:00] a [5:00] b [10:02] c")
        self.assertEqual([a["time"] for a in out["agenda"]], ["0:00", "7:30", "14:00"])

    def test_a_time_past_the_last_mark_is_dropped(self):
        out = hold_times(_agenda("9:00", "45:00", "1:30:00"), "[0:00] a [5:00] b [10:02] c")
        self.assertEqual([a["time"] for a in out["agenda"]], ["9:00", "N/A", "N/A"])

    def test_a_part_cut_from_later_in_a_recording_keeps_the_recordings_times(self):
        out = hold_times(_agenda("0:00", "1:11:00", "1:16:00"), "special meeting to order [1:15:00] roll call")
        self.assertEqual([a["time"] for a in out["agenda"]], ["N/A", "1:11:00", "1:16:00"])

    def test_the_opening_item_survives_a_part_that_starts_just_before_a_mark(self):
        out = hold_times(_agenda("0:00"), "calling the meeting to order [5:01] bills [10:00] end")
        self.assertEqual(out["agenda"][0]["time"], "0:00")

    def test_anything_that_is_not_a_clock_time_is_dropped(self):
        out = hold_times(_agenda("about 5 min", None, "3:00"), "[0:00] a [5:00] b")
        self.assertEqual([a["time"] for a in out["agenda"]], ["N/A", "N/A", "3:00"])


if __name__ == "__main__":
    unittest.main()
