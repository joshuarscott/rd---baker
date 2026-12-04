"""Regression tests for Phase 2 privacy, location, and event grouping."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import main
from llm.duplicates import find_duplicate
from llm.privacy import redact


class Phase2PrivacyTests(TestCase):
    def test_short_and_full_phones_are_removed_without_model_detection(self):
        answer = SimpleNamespace(response='{"names":[],"phones":[],"emails":[],"places":[]}')
        with patch("llm.privacy.ollama.generate", return_value=answer):
            result = redact(
                "We need 6 blankets at Oak Station on 2027-02-01. "
                "Call 555-0123, 555.0107, or (206) 555-0198."
            )
        self.assertEqual(
            result,
            {
                "redacted_text": (
                    "We need 6 blankets at Oak Station on 2027-02-01. "
                    "Call [PHONE], [PHONE], or [PHONE]."
                ),
                "items_hidden": 3,
            },
        )

    def test_other_contact_formats_do_not_hide_unrelated_numbers(self):
        answer = SimpleNamespace(response='{"names":[],"phones":[],"emails":[],"places":[]}')
        message = (
            "Request number 555 0172 is open. We need 8 blankets at Oak Station. "
            "Call Pat at 555 0124 or +44 20 7946 0958."
        )
        with patch("llm.privacy.ollama.generate", return_value=answer):
            result = redact(message)
        self.assertIn("8 blankets at Oak Station", result["redacted_text"])
        self.assertIn("Request number 555 0172", result["redacted_text"])
        self.assertNotIn("555 0124", result["redacted_text"])
        self.assertNotIn("+44 20 7946 0958", result["redacted_text"])
        self.assertEqual(result["redacted_text"].count("[PHONE]"), 2)

    def test_invalid_privacy_output_keeps_only_safe_request_and_flags_review(self):
        message = (
            "We need 6 blankets. I do not know our location. "
            "Please call Casey Reed at 555-0117 or casey.reed@example.com."
        )
        record = main.message_record({"message": message, "sender": "555-0105"})
        invalid = SimpleNamespace(response='{"names":"Casey Reed"}')
        with (
            TemporaryDirectory() as directory,
            patch("main.process_post", return_value={"english": message, "language": "English"}),
            patch("llm.privacy.ollama.generate", return_value=invalid),
            patch("main.sort_post", return_value={}),
            patch("main.extract_details", return_value={}),
            patch("main.write_incident", return_value={"needs": ["We need 6 blankets."]}),
        ):
            data_dir = Path(directory)
            post = main.ingest([record], data_dir)[0]
            report = (data_dir / "report.txt").read_text()
            note = (data_dir / "side_note.txt").read_text()

        self.assertEqual(post["text"], "We need 6 blankets.")
        self.assertEqual(post["sender"], "555-0105")
        self.assertIn("PLACE NOT GIVEN\nIncident (1 message: #1)\nNeeds: We need 6 blankets.", report)
        self.assertIn("#1 Privacy check incomplete.", note)
        for contact in ("Casey Reed", "555-0117", "casey.reed@example.com", "555-0105"):
            self.assertNotIn(contact, report + note)

    def test_unverified_free_form_text_never_reaches_either_draft(self):
        message = "Casey Reed needs blankets at Oak Station. Call 555-0117."
        invalid = SimpleNamespace(response="{}")
        with (
            TemporaryDirectory() as directory,
            patch("main.process_post", return_value={"english": message, "language": "English"}),
            patch("llm.privacy.ollama.generate", return_value=invalid),
        ):
            data_dir = Path(directory)
            post = main.ingest([main.message_record(message)], data_dir)[0]
            report = (data_dir / "report.txt").read_text()
            note = (data_dir / "side_note.txt").read_text()

        self.assertEqual(post["route"], "processing_error")
        self.assertEqual(post["text"], "")
        self.assertNotIn("Incident", report)
        self.assertIn("#1 Processing incomplete.", note)
        self.assertNotIn("Casey Reed", report + note)
        self.assertNotIn("555-0117", report + note)

    def test_explicitly_unknown_area_overrides_other_places_in_message(self):
        post = {"id": 1, "route": "incident", "duplicate_of": None,
                "area": "", "places": ["Harbor Clinic"]}
        self.assertEqual(main.group_by_area([post]), {"PLACE NOT GIVEN": [[post]]})

    def test_explicitly_different_event_dates_prevent_same_site_merge(self):
        incident = "12 people are trapped at Willow Arena after the east stairway collapsed"
        date_one = f"{incident} on March 3. We need rescue."
        date_two = f"{incident} on March 10. We need rescue."
        root = {"id": 1, "text": date_one, "need_type": "rescue", "kind": "request",
                "places": ["Willow Arena"], "duplicate_of": None}
        paraphrase = {**root, "id": 2, "text": f"{incident}. We need rescue.", "duplicate_of": 1}

        with patch("llm.duplicates.relationship", return_value="match"):
            distinct = find_duplicate(date_two, "rescue", "request", ["Willow Arena"], [root, paraphrase])
            same = find_duplicate(date_one.replace("March 3", "2027-03-03"), "rescue",
                                  "request", ["Willow Arena"], [root])

        self.assertIsNone(distinct["duplicate_of"])
        self.assertEqual(same["duplicate_of"], 1)
