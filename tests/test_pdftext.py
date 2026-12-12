"""A PDF's own text, and a scanned PDF read by Tesseract and marked as such.

Run: python -m unittest discover tests
"""

from __future__ import annotations

import io
import unittest
from types import SimpleNamespace
from unittest import mock

from engine import pdftext, summarize
from engine.adapters import intake

TYPED = "1. Call to order\n" + "2. Approve the minutes of the last meeting\n" * 4
READ = "NOTICE & AGENDA\n" + "2. Discussion and possible action on the site plan\n" * 3


class FakePage:
    def __init__(self, text: str):
        self._text = text

    def extract_text(self):
        return self._text

    def to_image(self, resolution):
        return SimpleNamespace(original=SimpleNamespace(save=lambda path: None))


class FakePdf:
    def __init__(self, pages):
        self.pages = pages

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def reading(pages, *, program="tesseract", stdout=READ, code=0):
    """pdf_text over a made-up PDF, with Tesseract's answer made up too."""
    run = mock.Mock(return_value=SimpleNamespace(returncode=code, stdout=stdout, stderr="boom"))
    with mock.patch("pdfplumber.open", return_value=FakePdf(pages)), \
         mock.patch.object(pdftext, "tesseract", return_value=program), \
         mock.patch.object(pdftext.subprocess, "run", run), mock.patch("builtins.print"):
        return pdftext.pdf_text(b"%PDF-1.7 ..."), run


class PdfTextTest(unittest.TestCase):
    def test_a_pdf_with_its_own_text_is_read_as_before_and_tesseract_is_not_run(self):
        text, run = reading([FakePage(TYPED)])
        self.assertEqual(text, TYPED.strip())
        self.assertFalse(pdftext.was_scanned(text))
        run.assert_not_called()

    def test_a_scan_is_read_by_tesseract_and_led_by_the_note(self):
        text, run = reading([FakePage(""), FakePage("")])
        self.assertTrue(text.startswith(pdftext.SCAN_NOTE + "\n"))
        self.assertIn("site plan", text)
        self.assertTrue(pdftext.was_scanned(text))
        self.assertEqual(run.call_count, 2)

    def test_only_the_first_pages_of_a_long_scan_are_read(self):
        _, run = reading([FakePage("")] * (pdftext.SCAN_MAX_PAGES + 30))
        self.assertEqual(run.call_count, pdftext.SCAN_MAX_PAGES)

    def test_without_tesseract_a_scan_reads_as_nothing(self):
        text, run = reading([FakePage("")], program=None)
        self.assertIsNone(text)
        run.assert_not_called()

    def test_tesseract_failing_or_reading_nothing_is_nothing(self):
        self.assertIsNone(reading([FakePage("")], code=1)[0])
        self.assertIsNone(reading([FakePage("")], stdout="  \n")[0])

    def test_what_is_not_a_pdf_is_nothing(self):
        self.assertIsNone(pdftext.pdf_text(b"<!DOCTYPE html><title>Just a moment...</title>"))
        self.assertFalse(pdftext.was_scanned(None))


class MarkedSummaryTest(unittest.TestCase):
    def test_a_summary_written_from_a_scan_says_so_and_no_other_does(self):
        self.assertEqual(summarize._scan({"overview": "x"}, pdftext.SCAN_NOTE + "\n" + READ),
                         {"overview": "x", "_scanned": True})
        self.assertEqual(summarize._scan({"overview": "x"}, TYPED), {"overview": "x"})

    def test_the_agenda_summary_carries_the_mark(self):
        with mock.patch.object(summarize, "call_claude", return_value='{"overview": "Based on the published agenda, x."}'):
            got = summarize.summarize_from_agenda(pdftext.SCAN_NOTE + "\n" + READ, "Board", "", org_label="Village",
                                                  region="Riverton", jurisdiction="village", meeting_id="rv_1")
        self.assertIs(got.get("_scanned"), True)


class SavedScanTest(unittest.TestCase):
    def test_a_scan_saved_into_the_intake_folder_is_read(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "2027-01-12 Common Council agenda.pdf"
            path.write_bytes(b"%PDF-1.7 ...")
            with mock.patch("pdfplumber.open", return_value=FakePdf([FakePage("")])), \
                 mock.patch.object(pdftext, "tesseract", return_value="tesseract"), \
                 mock.patch.object(pdftext.subprocess, "run",
                                   return_value=SimpleNamespace(returncode=0, stdout=READ, stderr="")):
                text = intake.file_text(path)
        self.assertTrue(pdftext.was_scanned(text))


if __name__ == "__main__":
    unittest.main()
