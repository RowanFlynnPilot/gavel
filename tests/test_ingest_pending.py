"""Which transcripts on file need ingesting (engine.ingest_transcript.pending)."""
from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from engine import ingest_transcript as ing


class PendingTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.tdir = self.root / "transcripts"
        self.sdir = self.root / "summaries"
        self.tdir.mkdir()
        self.sdir.mkdir()
        self.state = self.root / "processed_meetings.json"
        self.processed = {}
        for p in (mock.patch.object(ing, "STATE_FILE", self.state),
                  mock.patch.object(ing, "SUMMARIES_DIR", self.sdir)):
            p.start()
            self.addCleanup(p.stop)

    def transcript(self, vid: str, text: str = "the meeting was called to order") -> str:
        f = self.tdir / f"{vid}.txt"
        f.write_text(text, encoding="utf-8")
        return hashlib.sha256(f.read_bytes()).hexdigest()[:16]

    def summary(self, vid: str, **sidecar) -> None:
        md = self.sdir / f"board-{vid.lower()}.md"
        Path(str(md).replace(".md", "_summary.json")).write_text(json.dumps(sidecar), encoding="utf-8")
        self.processed[vid] = {"summary_file": str(md)}
        self.state.write_text(json.dumps({"processed": self.processed}), encoding="utf-8")

    def pending(self, forced=()) -> list[str]:
        return ing.pending(self.tdir, set(forced))

    def test_a_summary_from_this_transcript_is_left_alone(self):
        h = self.transcript("aaa")
        self.summary("aaa", _source="transcript", _transcript_hash=h)
        self.assertEqual(self.pending(), [])

    def test_no_summary_an_agenda_summary_or_a_changed_transcript_is_pending(self):
        self.transcript("new")
        self.transcript("agenda")
        self.summary("agenda", _source="agenda")
        self.transcript("changed", "a longer transcript than before")
        self.summary("changed", _source="transcript", _transcript_hash="0" * 16)
        self.assertEqual(self.pending(), ["agenda", "changed", "new"])

    def test_an_old_transcript_summary_with_no_hash_is_left_alone(self):
        self.transcript("old")
        self.summary("old", _source="transcript")
        self.assertEqual(self.pending(), [])

    def test_a_boardbook_meeting_is_pending_until_it_is_from_a_transcript(self):
        h = self.transcript("bb_1")
        self.summary("bb_1")                      # untagged BoardBook summary: from the agenda
        self.assertEqual(self.pending(), ["bb_1"])
        self.summary("bb_1", _source="transcript", _transcript_hash=h)
        self.assertEqual(self.pending(), [])

    def test_a_meeting_named_to_redo_is_pending_whatever_its_summary(self):
        h = self.transcript("-dash")
        self.summary("-dash", _source="transcript", _transcript_hash=h)
        self.assertEqual(self.pending(forced={"-dash"}), ["-dash"])

    def test_sidecars_beside_the_transcripts_are_not_transcripts(self):
        (self.tdir / "aaa.meta.json").write_text("{}", encoding="utf-8")
        (self.tdir / "unavailable.json").write_text("{}", encoding="utf-8")
        self.assertEqual(self.pending(), [])


if __name__ == "__main__":
    unittest.main()


class MainNamesTest(unittest.TestCase):
    def test_main_does_not_shadow_the_helpers_it_calls(self):
        """A local named like a module function makes the name local for the
        whole of main(), so the earlier call fails before it is assigned
        (every new transcript failed to ingest for two days in Dec. 2026)."""
        from engine import ingest_transcript as it
        clash = [n for n in it.main.__code__.co_varnames if callable(getattr(it, n, None))]
        self.assertEqual(clash, [])


class UndefinedNamesTest(unittest.TestCase):
    def test_no_module_uses_a_name_it_never_defines(self):
        """A refactor left main() reading a variable that had moved into a
        helper; it only failed in CI, after the summary had been paid for."""
        try:
            from pyflakes import api, reporter
        except ImportError:
            self.skipTest("pyflakes is not installed")
        import io
        out = io.StringIO()
        api.checkRecursive([str(Path(__file__).resolve().parent.parent / "engine")], reporter.Reporter(out, out))
        bad = [line for line in out.getvalue().splitlines() if "undefined name" in line]
        self.assertEqual(bad, [])
