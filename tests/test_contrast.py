"""Readable colours on static pages: a brand colour is deepened to WCAG AA
where it is text or sits under a white label, on new pages and on the ones
already published. No network.

Run: python -m unittest discover tests
"""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

from engine import pages
from engine.config import InstanceConfig
from engine.contrast import WHITE, contrast, readable, readable_both_ways
from helpers import raw_instance

BASE = "https://pages.example/tracker"
CREAM = "#F7F3EC"
MEETING = {"id": "abc123", "source": "county", "title": "County Board", "date": "October 20, 2026",
           "committee": "County Board", "overview": "The board met.", "isAgendaOnly": False,
           "topics": ["Budget"]}


def cfg(accent="#4aaba7", primary_dark="#3e847a"):
    raw = raw_instance()
    raw["theme"] = {**raw["theme"], "background": CREAM, "primary_dark": primary_dark}
    raw["jurisdictions"][0]["accent"] = accent
    return InstanceConfig(raw, Path("instance.json"))


def rule(page: str, selector: str) -> str:
    return re.search(rf"^  {re.escape(selector)} \{{.*$", page, re.M).group(0)


class ContrastTest(unittest.TestCase):
    def test_known_ratios(self):
        self.assertAlmostEqual(contrast("#000000", "#ffffff"), 21.0, places=2)
        self.assertAlmostEqual(contrast("#fff", "#FFFFFF"), 1.0, places=2)
        self.assertAlmostEqual(contrast("#3e847a", WHITE), 4.39, places=2)
        self.assertIsNone(contrast("teal", WHITE))

    def test_a_light_colour_is_deepened_until_it_passes_and_keeps_its_hue(self):
        out = readable("#4aaba7", CREAM)
        self.assertEqual(out, "#347a77", "the colour the tracker itself shows for this accent")
        self.assertGreaterEqual(contrast(out, CREAM), 4.5)

    def test_a_colour_that_passes_is_untouched_and_so_is_anything_not_hex(self):
        self.assertEqual(readable("#C0392B", CREAM), "#C0392B")
        self.assertEqual(readable("teal", CREAM), "teal")
        self.assertEqual(readable("#4aaba7", "var(--bg)"), "#4aaba7")

    def test_deepening_again_changes_nothing(self):
        once = readable_both_ways("#4aaba7", CREAM)
        self.assertEqual(readable_both_ways(once, CREAM), once)

    def test_both_ways_covers_a_dark_page_too(self):
        out = readable_both_ways("#9ad0ff", "#101010")
        self.assertGreaterEqual(contrast(out, WHITE), 4.5)


class PageColoursTest(unittest.TestCase):
    def test_a_new_page_uses_the_deepened_accent_and_masthead(self):
        page = pages.render_page(cfg(), MEETING, BASE, noindex=False)
        for selector in (".kicker", ".tag", ".cta", ".cta.alt"):
            self.assertEqual(set(re.findall(r"#[0-9a-fA-F]{6}", rule(page, selector))), {"#347a77"}, selector)
        masthead = re.search(r"#[0-9a-fA-F]{6}", rule(page, "header.site")).group(0)
        self.assertGreaterEqual(contrast(masthead, WHITE), 4.5)
        self.assertNotIn("#4aaba7", page)

    def test_a_passing_accent_is_printed_as_configured(self):
        page = pages.render_page(cfg(accent="#C0392B", primary_dark="#1f5673"), MEETING, BASE, noindex=False)
        self.assertIn("color:#C0392B", rule(page, ".kicker"))
        self.assertIn("background:#1f5673", rule(page, "header.site"))


class RefreshTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def old_page(self, mid: str, accent: str) -> Path:
        """A page as it was written before colours were deepened."""
        now = pages.render_page(cfg(accent=accent), {**MEETING, "id": mid}, BASE, noindex=False)
        deep = readable_both_ways(accent, CREAM)
        old = now.replace(deep, accent).replace(readable("#3e847a", WHITE), "#3e847a")
        (self.dir / mid).mkdir()
        path = self.dir / mid / "index.html"
        path.write_text(old, encoding="utf-8")
        return path

    def test_pages_on_disk_are_brought_to_what_a_new_page_gets(self):
        light = self.old_page("light", "#4aaba7")
        self.assertIn("color:#4aaba7", rule(light.read_text(encoding="utf-8"), ".kicker"))
        self.assertEqual(pages.refresh_archive_colours(cfg(), self.dir), 1)
        self.assertEqual(light.read_text(encoding="utf-8"),
                         pages.render_page(cfg(), {**MEETING, "id": "light"}, BASE, noindex=False))

    def test_only_the_stylesheet_changes_and_a_second_pass_changes_nothing(self):
        page = self.old_page("light", "#4aaba7")
        text = page.read_text(encoding="utf-8").replace(
            "The board met.", "The board chose #4aaba7 for the logo.\n  .kicker { color:#4aaba7; }")
        page.write_text(text, encoding="utf-8")
        self.assertEqual(pages.refresh_archive_colours(cfg(), self.dir), 1)
        body = page.read_text(encoding="utf-8").split("</style>", 1)[1]
        self.assertIn("The board chose #4aaba7 for the logo.\n  .kicker { color:#4aaba7; }", body)
        self.assertEqual(pages.refresh_archive_colours(cfg(), self.dir), 0)

    def test_pages_from_the_older_generator_with_rules_sharing_a_line_are_covered(self):
        page = self.old_page("light", "#4aaba7")
        text = page.read_text(encoding="utf-8").replace("}\n  .", "}.")
        self.assertIn("}.kicker {", text)
        page.write_text(text, encoding="utf-8")
        self.assertEqual(pages.refresh_archive_colours(cfg(), self.dir), 1)
        css = page.read_text(encoding="utf-8").split("</style>", 1)[0]
        self.assertNotIn("#4aaba7", css)
        self.assertNotIn("#3e847a", css)

    def test_a_board_whose_accent_passes_keeps_it_but_gets_the_masthead(self):
        page = self.old_page("red", "#C0392B")
        self.assertEqual(pages.refresh_archive_colours(cfg(), self.dir), 1)
        text = page.read_text(encoding="utf-8")
        self.assertIn("color:#C0392B", rule(text, ".kicker"))
        self.assertNotIn("#3e847a", rule(text, "header.site"))


if __name__ == "__main__":
    unittest.main()
