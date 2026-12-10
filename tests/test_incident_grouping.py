import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from llm.duplicates import find_duplicate
from main import build_report


def saved_post(text, places, *, kind="request"):
    return {"id": 1, "text": text, "places": places, "need_type": "rescue",
            "kind": kind, "route": "incident", "duplicate_of": None}


class IncidentGroupingTests(unittest.TestCase):
    def test_broader_location_with_shared_event_can_be_matched(self):
        post = saved_post("A gas explosion collapsed the east wing of Quarry School.",
                          ["Quarry School"])
        text = "At Flint and Ash the east wing of the school collapsed in a gas explosion."
        for places in (["Flint and Ash"], []):
            with patch("llm.duplicates.relationship", return_value="match") as compare:
                self.assertEqual(find_duplicate(text, "rescue", "report", places, [post]),
                                 {"duplicate_of": 1})
            compare.assert_called_once()

    def test_generic_storm_does_not_create_cross_location_match(self):
        post = saved_post("After the storm 5 people need rescuing in Willow Arena.",
                          ["Willow Arena"])
        with patch("llm.duplicates.relationship") as compare:
            result = find_duplicate("After the storm 5 people need a shelter at Ash School.",
                                    "shelter", "request", ["Ash School"], [post])
        self.assertEqual(result, {"duplicate_of": None})
        compare.assert_not_called()

    def test_distinct_named_facilities_stay_separate_without_asking_the_model(self):
        post = saved_post("A gas explosion destroyed the east wing of Lake School.",
                          ["Lake School"])
        with patch("llm.duplicates.relationship", return_value="distinct") as compare:
            result = find_duplicate("A gas explosion destroyed the east wing of Hill School.",
                                    "rescue", "report", ["Hill School"], [post])
        self.assertEqual(result, {"duplicate_of": None})
        compare.assert_not_called()

    def test_offer_stays_separate_and_keeps_its_amount(self):
        request = saved_post("We need 25 blankets.", ["Pine Mall"])
        offer = saved_post("We can provide 25 blankets.", ["Pine Mall"], kind="offer")
        self.assertEqual(find_duplicate(offer["text"], "shelter", "offer", offer["places"],
                                        [request]), {"duplicate_of": None})
        # An older log may already have combined offer and request records.
        offer.update(id=2, duplicate_of=1)
        with TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "posts.json").write_text(json.dumps([request, offer]))
            with patch("main.write_incident", return_value={"needs": [request["text"]]}):
                result = build_report(path)
        self.assertIn("Incident (1 message: #1)\nNeeds: We need 25 blankets.", result)
        self.assertIn("Incident (1 message: #2)\nOffers: We can provide 25 blankets.", result)
