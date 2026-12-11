"""Coordinator workflow, source grounding, and opt-in local model checks."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import main
from llm.missing_details import check_missing_details, is_request, read_assessment, request_clauses, request_status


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
                self.assertIsNone(request_status(request(**fields)))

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

    def test_tonight_in_a_request_survives_an_empty_model_deadline(self):
        cases = [
            ("We need 8 blankets at Maple Shelter tonight.", "tonight"),
            ("Tonight, please bring 8 blankets to Maple Shelter.", "Tonight"),
            ("We need 8 blankets by 6 pm tonight.", "by 6 pm tonight"),
            ("We need 8 blankets tonight and water by noon.", "We need 8 blankets tonight and water by noon."),
            ("We need 8 blankets because the heater failed tonight.", ""),
            ("We need 8 blankets after the heater broke tonight.", ""),
            ("We need 8 blankets. The heater broke earlier tonight.", ""),
            ("We need 8 blankets, but not tonight.", ""),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                with patch("llm.missing_details.ollama.chat",
                           return_value=reply(answer([("blankets", "8 blankets")]))):
                    result = check_missing_details(request(text))
                self.assertEqual("When is the help needed?" in result, not expected)
                if expected:
                    self.assertIn(f"Needed by: {expected}\n", result)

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

    def test_quantities_keep_bounds_across_word_order_and_inventory_changes(self):
        amounts = ("2", "1.5", "1/2", "at least 5", "about 20", "2-4", "10–12",
                   "2 to 4", "between 3 and 7")
        for item in ("blankets", "radios", "bottles"):
            for amount in amounts:
                wanted = f"{amount} {item}"
                active = f"please send {wanted}"
                for text in (active, f"We have 30 {item}, {active}.",
                             f"{active}, we already have 30 {item}.",
                             f"I can deliver 30 {item} but {active}."):
                    with self.subTest(text=text):
                        source = "\n".join(request_clauses(text))
                        supplies, _ = read_assessment(answer([(item, "")]), source)
                        self.assertEqual(supplies, {item: wanted})

    def test_counts_for_two_destinations_keep_both_destinations(self):
        text = "We need 5 blankets at West Gate and 8 blankets at East Gate."
        supplies, _ = read_assessment(answer([("blankets", "5 blankets")]), text)
        self.assertIn("5 blankets at West Gate", supplies["blankets"])
        self.assertIn("8 blankets at East Gate", supplies["blankets"])

    def test_elapsed_duration_cannot_be_used_as_a_deadline(self):
        text = "Please send food after the truck broke down two hours ago."
        _, deadline = read_assessment(answer([("food", "")], "two hours"), text)
        self.assertEqual(deadline, "")

    def test_canceled_request_does_not_generate_a_new_follow_up(self):
        with patch("llm.missing_details.ollama.chat") as chat:
            result = check_missing_details(request("We no longer need 40 blankets."))
        chat.assert_not_called()
        self.assertIn("no current request could be verified", result)

    def test_command_spacing_and_model_outage_preserve_log_and_menu(self):
        with TemporaryDirectory() as directory:
            log = Path(directory) / "posts.json"
            log.write_text(json.dumps([request()]))
            original = log.read_bytes()
            with (redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err,
                  patch("builtins.input", side_effect=[" CHECK  DETAILS\t#11 ", "languages", "quit"]),
                  patch("main.handle_post") as ingest,
                  patch("llm.missing_details.ollama.chat", side_effect=ConnectionError("Ollama offline"))):
                main.run_interactive(Path(directory))
            ingest.assert_not_called()
            self.assertIn("Ollama offline", err.getvalue())
            self.assertIn("Report languages", out.getvalue())
            self.assertEqual(log.read_bytes(), original)

    def test_intent_review_uses_only_redacted_text_and_leaves_record_unchanged(self):
        p = request("Please send 5 blankets to Pine Mall.", kind="report", sender="private-sender")
        before = json.dumps(p)
        self.assertEqual(request_status(p), "verify")
        self.assertFalse(is_request(p))
        self.assertTrue(is_request({**p, "kind": "request"}))
        with patch("llm.missing_details.ollama.chat", return_value=reply('{"intent":"closed"}')) as chat:
            self.assertIn("no current request", check_missing_details(p))
            self.assertEqual(chat.call_args.kwargs["messages"][1]["content"], p["text"])
            self.assertEqual(chat.call_count, 1)
        self.assertEqual(json.dumps(p), before)
        for fields in ({"privacy_fallback": True}, {"route": "review"}, {"route": "processing_error"},
                       {"kind": "offer"}):
            self.assertIsNone(request_status({**p, **fields}))


@unittest.skipUnless(os.getenv("RELIEFDESK_LIVE_TEST") == "1", "requires local Ollama llama3.2")
class LiveMissingDetailsTests(unittest.TestCase):
    def test_recheck_current_closed_and_conditional_records(self):
        for text, active in [
            ("We already have 20 blankets, please send 5 blankets to Pine Mall by noon.", True),
            ("Please send 10–12 blankets to Pine Mall by 5 pm tomorrow.", True),
            ("Please send 5 blankets was the old appeal. Everything has arrived. No further help is needed.", False),
            ("Please send 5 blankets if we lose power. This is a drill and we have enough now.", False),
        ]:
            with self.subTest(text=text):
                result = check_missing_details(request(text, kind="report"))
                self.assertEqual("Suggested follow-up:" in result, active)
                self.assertEqual("no current request could be verified" in result, not active)

    def test_fresh_intake_to_coordinator_menu(self):
        messages = [
            "We already have 20 blankets, please send 5 blankets to Pine Mall by noon.",
            "Please send 10–12 blankets to Pine Mall by 5 pm tomorrow.",
            "Pine Mall needs water by noon and blankets by Friday.",
        ]
        with TemporaryDirectory() as directory:
            data = Path(directory)
            main.ingest([main.message_record(text) for text in messages], data)
            log = (data / "posts.json").read_bytes()
            commands = ["check details 1", "CHECK   DETAILS 2", "check details 3", "quit"]
            with redirect_stdout(StringIO()) as out, patch("builtins.input", side_effect=commands):
                main.run_interactive(data)
            self.assertEqual((data / "posts.json").read_bytes(), log)
        sections = out.getvalue().split("Missing Details Check for message #")[1:]
        self.assertEqual(len(sections), 3, out.getvalue())
        for section, facts in zip(sections, [
                ("5 blankets", "by noon"), ("10–12 blankets", "5 pm tomorrow"),
                ("water by noon", "blankets by Friday")]):
            displayed = section.partition("Location: Pine Mall")[2]
            for fact in facts:
                self.assertIn(fact, displayed)
        self.assertNotIn("20 blankets", sections[0].partition("Location: Pine Mall")[2])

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
            (request("We already have 20 blankets, please send 5 blankets to Pine Mall by noon.",
                     needs=["blankets"]), [], ["5 blankets", "noon"]),
            (request("We do not need 40 blankets. Please send 5 blankets to Pine Mall by noon.",
                     needs=["blankets"]), [], ["5 blankets", "noon"]),
            (request("Please send 10–12 blankets to Pine Mall by 5 pm tomorrow.", needs=["blankets"]),
             [], ["10–12 blankets", "5 pm tomorrow"]),
            (request("Please send at least 12 blankets to Pine Mall by 5 pm.", needs=["blankets"]),
             [], ["at least 12 blankets", "5 pm"]),
            (request("We needed blankets by noon yesterday. Please send water to Pine Mall.",
                     needs=["water"]), [water, when], []),
            (request("Please send water to Pine Mall. The deadline is noon tomorrow.", needs=["water"]),
             [water], ["noon tomorrow"]),
            (request("Pine Mall needs water by noon and blankets by Friday.", needs=["water", "blankets"]),
             [water, "What quantity of blankets is needed?"], ["water by noon", "blankets by Friday"]),
            (request("Please send these items to Pine Mall by noon: blankets (6), flashlights (2).",
                     needs=["blankets", "flashlights"]), [], ["blankets (6)", "flashlights (2)", "noon"]),
            (request("We can deliver 20 blankets and need 5 blankets at Pine Mall by noon.",
                     needs=["blankets"]), [], ["5 blankets", "noon"]),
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
