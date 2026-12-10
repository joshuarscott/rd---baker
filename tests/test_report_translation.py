import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from llm.report_translation import report_language, translate_report
from llm.report_view import render_report_html


DRAFT = (
    "DRAFT situation report\n\nPINE MALL\n"
    "Incident (2 messages: #1, #3)\n"
    "Needs: Pine Mall needs 25 blankets. / Contact [NAME].\n"
)


def reply(*translations):
    return SimpleNamespace(message=SimpleNamespace(
        content=json.dumps({"translations": translations})
    ))


class ReportTranslationTests(unittest.TestCase):
    def test_creole_keeps_references_and_only_sends_evidence_to_chat(self):
        translations = reply("Pine Mall bezwen 25 dra.", "Kontakte [NAME].")
        with patch("llm.report_translation.chat", return_value=translations) as chat:
            report = translate_report(DRAFT, "Haitian Creole")
        user_input = chat.call_args.kwargs["messages"][1]["content"]
        self.assertEqual(json.loads(user_input), ["Pine Mall needs 25 blankets.", "Contact [NAME]."])
        self.assertIn("Ensidan (2 mesaj: #1, #3)", report)
        self.assertIn("PINE MALL\n", report)
        self.assertIn("Bezwen:\n  - Pine Mall bezwen 25 dra.", report)

    def test_invalid_translation_preserves_only_the_failed_quote_in_english(self):
        bad = reply("Se necesitan 24 mantas.", "Contacte a [NAME].")
        with patch("llm.report_translation.chat", side_effect=[
            bad, bad, bad,
            reply("Se necesitan 24 mantas."),
            reply("Se necesitan 24 mantas."),
            reply("Se necesitan 24 mantas."),
            reply("Contacte a [NAME]."),
        ]):
            report = translate_report(DRAFT, "es")
        self.assertIn("revisar el texto en inglés] Pine Mall needs 25 blankets.", report)
        self.assertIn("  - Contacte a [NAME].", report)
        self.assertNotIn("24 mantas", report)

    def test_english_does_not_call_the_model(self):
        with patch("llm.report_translation.chat") as chat:
            self.assertEqual(translate_report(DRAFT, "en"), DRAFT)
        chat.assert_not_called()
        self.assertEqual(report_language("ur"), "urdu")

    def test_spanish_labels_offers_separately(self):
        draft = DRAFT.replace("Needs: Pine Mall needs 25 blankets. / Contact [NAME].",
                              "Offers: Pine Mall can provide 25 blankets.")
        with patch("llm.report_translation.chat", return_value=reply("Pine Mall ofrece 25 mantas.")):
            report = translate_report(draft, "spanish")
        self.assertIn("Ofertas:\n  - Pine Mall ofrece 25 mantas.", report)
        self.assertNotIn("Necesidades:", report)

    def test_urdu_browser_view_preserves_reference_direction_and_escapes_evidence(self):
        report = (
            "مسودہ\nاصل مسودہ: report.txt۔\n\nPINE MALL\n"
            "واقعہ (2 پیغامات: #1, #3)\nضروریات:\n"
            "  - <script>alert(1)</script>\n  - [Review] English source\n"
        )
        html = render_report_html(report, "urdu", "report.urdu.txt", "Review")
        self.assertIn('<html lang="ur" dir="rtl">', html)
        self.assertIn('<p class="refs" dir="ltr">#1, #3</p>', html)
        self.assertIn('href="report.txt"', html)
        self.assertIn('class="fallback"', html)
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn("<script>", html)
