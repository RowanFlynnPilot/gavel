"""Kronenwetter-style agendas are read from the PDF the hub links to."""

import unittest
from unittest import mock

from engine.adapters import municode

CFG = {"adapter": "municode", "base": "https://example.municodemeetings.com",
       "blob_base": "https://files.example/pubu", "id_prefix": "kw"}


class AgendaTextTest(unittest.TestCase):
    def test_the_agenda_is_the_pdf_on_the_file_store(self):
        with mock.patch.object(municode, "fetch_pdf_text", return_value="1. CALL TO ORDER") as pdf:
            text = municode.fetch_agenda_text(CFG, "abc123")
        self.assertEqual(text, "1. CALL TO ORDER")
        pdf.assert_called_once_with("https://files.example/pubu/MEET-Agenda-abc123.pdf")

    def test_a_scan_with_no_text_is_nothing_to_read(self):
        with mock.patch.object(municode, "fetch_pdf_text", return_value=None):
            self.assertIsNone(municode.fetch_agenda_text(CFG, "abc123"))


if __name__ == "__main__":
    unittest.main()
