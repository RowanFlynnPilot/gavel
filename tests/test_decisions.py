"""Decisions a summary states that its own votes do not hold. No network, no Claude.

Run: python -m unittest discover tests
"""

from __future__ import annotations

import unittest
from datetime import date

from engine import decisions


def record(overview, votes=(), **more):
    return {"id": "m1", "source": "city", "title": "Common Council", "date": "March 9, 2027",
            "isAgendaOnly": False, "overview": overview, "votes": list(votes), **more}


def vote(item, tally=None, motion=""):
    return {"item": item, "motion": motion, "outcome": "Approved", "tally": tally}


def flagged(m):
    return [(c["why"], c["sentence"]) for c in decisions.unsupported(m)]


class AgendaTest(unittest.TestCase):
    def test_a_summary_written_before_the_meeting_cannot_report_an_outcome(self):
        m = record("The council approved funding for the Elm Street bridge. It will also hear a rezoning request.",
                   isAgendaOnly=True)
        self.assertEqual(flagged(m), [("agenda", "The council approved funding for the Elm Street bridge.")])

    def test_what_is_scheduled_or_was_decided_earlier_is_not_an_outcome(self):
        m = record("The council is scheduled to vote on the bridge contract. It will consider a rezoning "
                   "the Plan Commission previously approved. The budget adopted in 2026 funds the work. "
                   "If approved, the fee would rise in July.", isAgendaOnly=True)
        self.assertEqual(flagged(m), [])

    def test_a_sidecars_source_tag_counts_as_agenda_only(self):
        self.assertTrue(decisions.is_agenda_only({"_source": "boardbook_agenda"}))
        self.assertFalse(decisions.is_agenda_only({"_source": "minutes"}))


class RecordedTest(unittest.TestCase):
    def test_a_decision_with_a_listed_vote_about_the_same_thing_is_supported(self):
        m = record("The council approved the Elm Street bridge repair contract on a 5-2 vote.",
                   [vote("Award of Elm Street bridge repair contract", "5-2")])
        self.assertEqual(flagged(m), [])

    def test_a_decision_with_no_vote_about_it_is_flagged(self):
        m = record("The board approved meal price increases for next year. Members also discussed busing.",
                   [vote("Election of Board President"), vote("Bond defeasance resolution")])
        self.assertEqual(flagged(m), [("no_vote", "The board approved meal price increases for next year.")])
        self.assertEqual(flagged(record("The council tabled the concrete project bids.")),
                         [("no_vote", "The council tabled the concrete project bids.")])

    def test_the_same_tally_clears_a_sentence_that_names_the_thing_differently(self):
        m = record("After long debate the commission approved the CUP 7-0 with conditions.",
                   [vote("Conditional Use Permit for a gravel pit", "7-0")])
        self.assertEqual(flagged(m), [])
        m["votes"][0]["tally"] = "5-2"
        self.assertEqual(len(flagged(m)), 1)

    def test_the_portals_vote_records_count(self):
        m = record("The council approved the lead service line replacement program.",
                   civicItems=[{"name": "Lead service line replacement program", "votes": [{"member": "A", "vote": "Yes"}]},
                               {"name": "Street closures for the parade", "votes": []}])
        self.assertEqual(flagged(m), [])
        self.assertEqual(len(flagged(record("The council approved street closures for the parade.",
                                            civicItems=m["civicItems"][1:]))), 1,
                         "an item nobody voted on is not a vote")

    def test_routine_business_bare_counts_and_hedged_wording_are_left_alone(self):
        m = record("The committee approved the minutes and the consent agenda. It approved two items. "
                   "All three resolutions passed. No amendments were adopted. A resident urged the board to "
                   "follow through on previously approved trail work. The levy rises under a voter-approved "
                   "referendum that was not on the agenda.")
        self.assertEqual(flagged(m), [])


class ReportTest(unittest.TestCase):
    def test_report_lists_meetings_with_claims_in_the_window(self):
        bad = record("The council tabled the concrete project bids.")
        old = {**bad, "id": "m0", "date": "January 5, 2027"}
        fine = {**record("The council approved the bridge repair contract.", [vote("Bridge repair contract")]), "id": "m2"}
        rows = decisions.report([bad, old, fine, "junk"], days=7, today=date(2027, 3, 12))
        self.assertEqual([r["id"] for r in rows], ["m1"])
        self.assertEqual(rows[0]["claims"][0]["why"], "no_vote")
        self.assertEqual([r["id"] for r in decisions.report([bad, old, fine])], ["m1", "m0"])


if __name__ == "__main__":
    unittest.main()
