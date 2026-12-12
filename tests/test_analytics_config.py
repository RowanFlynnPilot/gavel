"""instance.json `analytics`: where the frontend reports reader events."""
from __future__ import annotations

import unittest
from pathlib import Path

from engine.config import InstanceConfig
from engine.errors import ConfigError
from helpers import raw_instance


def load(block):
    raw = raw_instance()
    raw["analytics"] = block
    return InstanceConfig(raw, Path("instance.json"))


class AnalyticsConfigTest(unittest.TestCase):
    def test_a_host_origin_or_a_plausible_domain_or_both_or_neither(self):
        for block in ({}, {"host_origin": "https://example.com"}, {"plausible_domain": "example.com"},
                      {"host_origin": "https://news.example.com:8443", "plausible_domain": "example.com"}):
            self.assertEqual(load(block).analytics, block)

    def test_a_host_origin_is_an_https_origin_and_nothing_more(self):
        for bad in ("example.com", "http://example.com", "https://example.com/", "https://example.com/tracker/",
                    "*", "", 3):
            with self.assertRaises(ConfigError, msg=repr(bad)):
                load({"host_origin": bad})

    def test_an_unknown_field_is_refused(self):
        with self.assertRaisesRegex(ConfigError, "ga_id"):
            load({"ga_id": "G-0000000000"})

    def test_the_block_is_an_object(self):
        with self.assertRaises(ConfigError):
            load("https://example.com")


if __name__ == "__main__":
    unittest.main()
