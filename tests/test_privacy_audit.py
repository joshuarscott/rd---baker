import json
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import main
from llm.privacy import redact
from llm.privacy_audit import summarize_privacy_audit


class PrivacyAuditTests(TestCase):
    def test_counts_only_actual_replacements(self):
        answer = SimpleNamespace(response=json.dumps({
            "names": ["Casey", "Casey Reed", "Casey Reed", "Oak Station", "Missing Person"],
            "phones": ["555-0117"], "emails": [], "places": ["Oak Station"],
        }))
        message = ("Casey Reed needs water at Oak Station. Call Casey at 555-0117. "
                   "Email casey@example.com or forward to casey@example.com. Prior label: [NAME].")
        with patch("llm.privacy.ollama.generate", return_value=answer) as generate:
            result = redact(message, include_counts=True)

        generate.assert_called_once()
        self.assertEqual(result["removed_by_type"], {"names": 2, "phones": 1, "emails": 2})
        self.assertEqual(result["items_hidden"], 5)
        self.assertIn("Oak Station", result["redacted_text"])
        self.assertEqual(result["redacted_text"].count("[NAME]"), 3)

    def test_saved_audit_and_terminal_displays_exclude_message_content(self):
        sender = "sender@example.com"
        message = f"Contact {sender} or SENDER@example.com. Other contact: 555-0117."
        answer = SimpleNamespace(response='{"names":[],"phones":[],"emails":[],"places":[]}')
        with TemporaryDirectory() as directory:
            data_dir = Path(directory)
            data_dir.joinpath("posts.json").write_text(
                json.dumps([{"id": 1, "route": "unusual", "text": "Old [NAME] label"}]),
                encoding="utf-8",
            )
            with (
                patch("main.process_post", return_value={"english": message, "language": "English"}),
                patch("llm.privacy.ollama.generate", return_value=answer) as generate,
                patch("main.triage_post", return_value={"route": "unusual"}) as triage,
            ):
                main.ingest([main.message_record({"message": message, "sender": sender}),
                             main.message_record("  ")], data_dir)
            generate.assert_called_once()
            triage.assert_called_once_with("Contact [CONTACT] or [CONTACT]. Other contact: [PHONE].")
            posts = main.read_posts(data_dir)
            summary = summarize_privacy_audit(posts)
            self.assertEqual(posts[1]["sender"], sender)
            self.assertEqual(summary["removed_by_type"], {"phones": 1, "sender_contacts": 2})
            self.assertEqual(summary["items_hidden"], 3)
            self.assertEqual(summary["messages_redacted"], 1)
            self.assertEqual(summary["messages_by_status"], {
                "completed": 1, "fallback": 0, "incomplete": 0, "skipped": 1, "untracked": 1,
            })

            saved_files = {path.name: path.read_bytes() for path in data_dir.iterdir()}
            output = StringIO()
            with (
                redirect_stdout(output),
                patch("llm.privacy.ollama.generate", side_effect=AssertionError("audit called Ollama")),
            ):
                self.assertEqual(main.main(["--privacy-audit", "--data-dir", directory]), 0)
                batch_output = output.getvalue()
                output.seek(0)
                output.truncate()
                with patch("builtins.input", side_effect=["privacy audit", "quit"]):
                    main.run_interactive(data_dir)
            self.assertIn(batch_output, output.getvalue())
            self.assertEqual({path.name: path.read_bytes() for path in data_dir.iterdir()}, saved_files)

        self.assertIn("Personal information replacements: 3", batch_output)
        self.assertIn("Sender contact details: 2", batch_output)
        self.assertIn("Warning: Older records", batch_output)
        self.assertIn("Keep it private.", batch_output)
        for private_value in (sender, "555-0117", "Old [NAME] label"):
            self.assertNotIn(private_value, batch_output + json.dumps(summary))

    def test_failed_and_fallback_checks_do_not_claim_replacements(self):
        messages = ["We need water. Contact Casey.", "Contact Casey.", "We need food."]
        with (
            patch("main.process_post", side_effect=[
                {"english": message, "language": "English"} for message in messages[:2]
            ] + [ConnectionError("Ollama unavailable")]),
            patch("llm.privacy.ollama.generate", return_value=SimpleNamespace(response="{}")),
            patch("main.sort_post", return_value={}),
            patch("main.extract_details", return_value={}),
        ):
            posts = []
            for message in messages:
                posts.append(main.log_post(main.message_record(message), posts))

        self.assertEqual([post["text"] for post in posts], ["We need water.", "", ""])
        summary = summarize_privacy_audit(posts)
        self.assertEqual(summary["messages_by_status"]["fallback"], 1)
        self.assertEqual(summary["messages_by_status"]["incomplete"], 2)
        self.assertEqual(summary["removed_by_type"], {})
        self.assertEqual(summary["items_hidden"], 0)
        self.assertTrue(any("could not be completed" in warning for warning in summary["warnings"]))
