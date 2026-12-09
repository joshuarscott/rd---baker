"""Coordinator workflow, source grounding, and opt-in local model checks."""

from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import main
from llm.missing_details import check_missing_details, is_request, read_assessment


INSULIN = "Need 6 doses of insulin at Pine Mall for people whose medication spoiled in a refrigerator earlier today."


def request(text=INSULIN, **fields):
    return {"id": 11, "route": "incident", "kind": "request", "text": text,
            "area": "Pine Mall", "places": ["Pine Mall"], "needs": [], **fields}


def answer(items=(), deadline=""):
    return json.dumps({"supplies": [{"item": k, "quantity": v} for k, v in items],
                       "needed_by": deadline})


def reply(content):
    return SimpleNamespace(message=SimpleNamespace(content=content))


class MissingDetailsTests(unittest.TestCase):
    def test_only_current_reportable_redacted_requests_are_eligible(self):
        for fields in ({"route": "review"}, {"route": "unusual"}, {"route": "processing_error"},
                       {"kind": "offer"}, {"kind": "report"}, {"privacy_fallback": True},
                       {"text": ""}):
            with self.subTest(fields=fields):
                self.assertFalse(is_request(request(**fields)))

    def test_cli_selects_exact_id_and_never_writes_the_log(self):
        records = [request(id=1, text="We need drinking water at Pine Mall."),
                   request(sender="private-sender", location={"latitude": 48}, time="08:40"),
                   request(id=12, route="review", text="RESTRICTED")]
        commands = ["check details", "check details abc", "check details 101", "check details 12",
                    "check details #11", "quit"]
        with TemporaryDirectory() as directory:
            log = Path(directory) / "posts.json"
            log.write_text(json.dumps(records))
            before = log.read_bytes()
            out = StringIO()
            with (redirect_stdout(out), patch("builtins.input", side_effect=commands),
                  patch("llm.missing_details.ollama.chat",
                        return_value=reply(answer([("insulin", "6 doses")]))) as chat):
                main.run_interactive(Path(directory))
            self.assertEqual(log.read_bytes(), before)
            self.assertEqual(list(Path(directory).iterdir()), [log])
        self.assertEqual(chat.call_count, 1)
        inputs = chat.call_args.kwargs["messages"][1]["content"]
        for private in ("private-sender", "latitude", "08:40", "RESTRICTED", "drinking water"):
            self.assertNotIn(private, inputs)
        self.assertNotIn("RESTRICTED", out.getvalue())
        self.assertIn("No eligible request with ID #101", out.getvalue())
        self.assertIn("Requested quantity (insulin): 6 doses", out.getvalue())

    def test_unknown_area_does_not_fall_back_to_other_place_or_network(self):
        p = request("Please bring water. Harbor Clinic offered to help.", area="",
                    places=["Harbor Clinic"], location={"latitude": 48})
        with patch("llm.missing_details.ollama.chat", return_value=reply(answer([("water", "")]))):
            self.assertIn("Where is the help needed?", check_missing_details(p))

    def test_rejects_headcount_and_quantity_belonging_to_another_supply(self):
        text = "Send water and 6 blankets for 30 people."
        for amount in ("30 people", "6 blankets", "water and 6 blankets"):
            supplies, _ = read_assessment(answer([("water", amount)]), text)
            self.assertEqual(supplies, {"water": ""})

    def test_model_cannot_turn_an_area_or_a_time_into_a_supply(self):
        text = "We need milk at Pine Mall by 10 a.m."
        output = answer([("milk", ""), ("Pine Mall", ""), ("by 10 a.m.", "")], "by 10 a.m.")
        supplies, deadline = read_assessment(output, text, places={"pine mall"})
        self.assertEqual(supplies, {"milk": ""})
        self.assertEqual(deadline, "by 10 a.m.")

    def test_valid_item_survives_an_invented_quantity_or_truncated_historical_time(self):
        text = "We need bandages for 5 people and have been waiting since Tuesday."
        supplies, deadline = read_assessment(answer([("bandages", "5 bandages")], "Tuesday"), text)
        self.assertEqual(supplies, {"bandages": ""})
        self.assertEqual(deadline, "")

    def test_unverified_reply_is_retried_then_reported(self):
        with patch("llm.missing_details.ollama.chat", side_effect=[
            reply("[]"), reply(answer([("masks", "4 masks")]))]) as chat:
            with self.assertRaisesRegex(ValueError, "Could not verify"):
                check_missing_details(request())
            self.assertEqual(chat.call_count, 2)

    def test_empty_log_lists_no_requests(self):
        with TemporaryDirectory() as directory, redirect_stdout(StringIO()) as out:
            main.show_missing_details(Path(directory), "")
        self.assertIn("No eligible requests", out.getvalue())


@unittest.skipUnless(os.getenv("RELIEFDESK_LIVE_TEST") == "1", "requires local Ollama llama3.2")
class LiveMissingDetailsTests(unittest.TestCase):
    def test_follow_up_questions_and_known_quantities(self):
        # Each case states all expected follow-up questions and selected known facts.
        when = "When is the help needed?"
        where = "Where is the help needed?"
        water = "What quantity of water is needed?"
        cases = [
            (request(needs=["6 doses of insulin"]), [when], ["6 doses"]),
            (request(INSULIN + " We need it by 6 p.m.", needs=["6 doses of insulin"]), [], ["6 doses", "6 p.m."]),
            (request("40 people are trapped inside Pine Mall and need rescue and drinking water.",
                     needs=["rescue", "drinking water"]),
             ["What quantity of drinking water is needed?", when], []),
            (request("Please send water and 5 blankets to Pine Mall by noon.", needs=["water", "blankets"]),
             [water], ["5 blankets", "noon"]),
            (request("We need a mechanic at Pine Mall. The ambulance broke down at 2 p.m.",
                     needs=["a mechanic"]), [when], []),
            (request("We need a detour at Pine Mall.", needs=["detour"]), [when], []),
            (request("Please send 8 tents by noon.", area="", places=[], needs=["tents"]), [where], ["8 tents", "noon"]),
            (request("We need 25 blankets at Pine Mall.", needs=["blankets"]), [when], ["25 blankets"]),
            (request("At Pine Mall we have 8 blankets and need water for 40 people. Please bring 12 lanterns by tomorrow morning.",
                     needs=["water", "lanterns"]), [water], ["12 lanterns", "tomorrow"]),
            (request("Please send water for 40 people.", area="", places=[], needs=["water"]), [where, water, when], []),
            (request("We can offer blankets but need soap at Pine Mall by noon.", needs=["blankets", "soap"]),
             ["What quantity of soap is needed?"], ["noon"]),
            (request("Please send two boats to Pine Mall before sunset.", needs=["boats"]), [], ["two boats", "sunset"]),
            (request("We need water at Pine Mall. We have been waiting since Monday.", needs=["water"]),
             [water, when], []),
            (request("We've needed water since Tuesday at Pine Mall.", needs=["water"]), [water, when], []),
            (request("Please bring three boxes of soap to Pine Mall within two hours.", needs=["soap"]),
             [], ["three boxes", "two hours"]),
            (request("Pine Mall needs bandages for 5 injured people.", needs=["bandages"]),
             ["What quantity of bandages is needed?", when], []),
            (request("Please repair the generator at Pine Mall by noon.", needs=["repair the generator"]),
             [], ["noon"]),
            (request("At Pine Mall we need water. A truck delivered 10 bottles yesterday.", needs=["water"]),
             [water, when], []),
            (request("We need milk at Pine Mall by 10 a.m. We can offer six towels.", needs=["milk", "six towels"]),
             ["What quantity of milk is needed?"], ["10 a.m."]),
            (request("Please deliver 4 blankets and 2 flashlights to Pine Mall by 8 pm.",
                     needs=["blankets", "flashlights"]), [], ["4 blankets", "2 flashlights", "8 pm"]),
            (request("We need 8 blankets in Maple Shelter before lunch.", area="Maple Shelter",
                     places=["Maple Shelter"], needs=["blankets"]), [], ["8 blankets", "before lunch"]),
        ]
        for post, questions, facts in cases:
            with self.subTest(source=post["text"]):
                result = check_missing_details(post)
                known, follow_up = result.split("Suggested follow-up:\n")
                actual = [line[2:] for line in follow_up.splitlines() if line.startswith("- ")]
                self.assertCountEqual(actual, questions)
                fields = "\n".join(line for line in known.splitlines() if not line.startswith("Redacted request:"))
                for fact in facts:
                    self.assertIn(fact, fields)
