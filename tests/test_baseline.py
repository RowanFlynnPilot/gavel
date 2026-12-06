"""The frozen baseline: written once, from the report and the coverage check. No network.

Run: python -m unittest discover tests
"""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from engine import baseline
from helpers import make_config

START, END, TODAY = date(2026, 6, 1), date(2026, 11, 30), date(2026, 12, 6)
EMPTY = {"state": {"processed": {}}, "ledger": [], "corrections": [], "displayed": [], "seen": {}}


class BaselineTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / "baseline"
        self.cfg = make_config()

    def test_writes_the_report_the_last_months_coverage_and_the_by_hand_table(self):
        md, js = baseline.write(self.cfg, START, END, self.dir, today=TODAY, **EMPTY)
        self.assertEqual((md.name, js.name), ("2026-11.md", "2026-11.json"))
        text = md.read_text(encoding="utf-8")
        self.assertTrue(text.startswith(f"# {self.cfg.name}: baseline, June 1, 2026 to November 30, 2026"))
        self.assertIn("Frozen on December 6, 2026", text)
        self.assertIn("| Agenda previews opened before a meeting |  |", text)
        self.assertIn("report for June 1, 2026 to November 30, 2026", text)
        self.assertIn("coverage check, November 1, 2026 to November 30, 2026", text)
        self.assertEqual([line for line in text.splitlines() if line.startswith("# ")], [text.splitlines()[0]],
                         "the report and the coverage check sit under the baseline's one title")
        data = json.loads(js.read_text(encoding="utf-8"))
        self.assertEqual((data["frozen"], data["start"], data["end"]), ("2026-12-06", "2026-06-01", "2026-11-30"))
        self.assertEqual((data["coverage"]["start"], data["coverage"]["end"]), ("2026-11-01", "2026-11-30"))
        self.assertIn("report", data)

    def test_a_baseline_is_written_once(self):
        md, _ = baseline.write(self.cfg, START, END, self.dir, today=TODAY, **EMPTY)
        md.write_text(md.read_text(encoding="utf-8").replace("| Alert subscribers |  |", "| Alert subscribers | 0 |"),
                      encoding="utf-8")
        with self.assertRaises(FileExistsError):
            baseline.write(self.cfg, START, END, self.dir, today=date(2027, 1, 4), **EMPTY)
        self.assertIn("| Alert subscribers | 0 |", md.read_text(encoding="utf-8"), "what a person filled in is kept")
        baseline.write(self.cfg, START, END, self.dir, today=date(2027, 1, 4), force=True, **EMPTY)
        self.assertIn("Frozen on January 4, 2027", md.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
