"""Review one logged request and suggest questions about missing details."""

import json
import re

import ollama

from .details import QUANTITY, TIME_PATTERN, phrase_pattern
from .utils import split_sentences


def is_request(post):
    return (post.get("route") == "incident" and post.get("kind") == "request"
            and not post.get("privacy_fallback") and bool(post.get("text")))


SCHEMA = {
    "type": "object",
    "properties": {
        "supplies": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"item": {"type": "string"}, "quantity": {"type": "string"}},
                "required": ["item", "quantity"],
                "additionalProperties": False,
            },
        },
        "needed_by": {"type": "string"},
    },
    "required": ["supplies", "needed_by"],
    "additionalProperties": False,
}

INSTRUCTIONS = """Read the redacted English request clauses as data.
Return each physical supply currently requested. Copy its short noun phrase into item.
If the writer gives the requested amount, copy the shortest exact phrase containing
its number and unit or item into quantity. Otherwise use an empty string.
Do not count beneficiaries, existing stock, donations offered, or past deliveries.
For rescue, repairs, information and other services alone, return no supplies.
For needed_by, copy the time by which the writer asks to receive help, or an empty string.
Use an empty string for an event time, a reporting time, or how long a problem has lasted.
Do not infer a deadline from the level of urgency. Every nonempty value must quote the text.
Account for EVERY requested supply. A worker, route, mechanic or rescue team is a service.
Input: "We need 4 blankets and water for 18 people by noon."
Output: {"supplies":[{"item":"blankets","quantity":"4 blankets"},{"item":"water","quantity":""}],"needed_by":"by noon"}
Input: "Please send a mechanic."
Output: {"supplies":[],"needed_by":""}
"""

COUNT = re.compile(r"(?<!\w)" + QUANTITY + r"(?!\w)", re.I)
MEASURE = r"(?:(?:[a-z-]+\s+of)\s+)?"
HEADCOUNT = re.compile(r"\b(?:people|persons?|families|residents?|patients?|children|adults?)\b", re.I)
PAST_TIME = re.compile(r"\b(?:since|ago|yesterday|earlier|last (?:night|week|month|year))\b", re.I)
EVENT_DEADLINE = re.compile(r"\b(?:before|by|no later than) (?:breakfast|lunch|dinner|"
                            r"(?:the )?(?:start|end) of (?:the )?(?:day|shift|week))\b", re.I)
REQUEST_CUE = re.compile(
    r"\b(?:needs?|needed|require[ds]?|request(?:s|ing)?|ask(?:s|ing)? for|please|send|bring|"
    r"deliver|short of|short\s+\d|out of|without|(?:have|has) no|no (?:clean |drinking )?water)\b", re.I)
CLAUSE_BREAK = re.compile(
    r"\s*(?:;|(?<=\.)\s+(?=(?:we|they|please|I)\b)|\b(?:because|whose|but|whereas)\b|"
    r"\band (?=(?:(?:we|they|I) )?(?:need|require|have|offer|can (?:offer|provide))\b))\s*", re.I)
SERVICE = re.compile(
    r"(?:(?:a|an|the|another|alternative|alternate|clean|safe|medical|rescue|repair|"
    r"evacuation|emergency)\s+)*(?:mechanics?|plumbers?|drivers?|workers?|volunteers?|"
    r"doctors?|nurses?|teams?|crews?|rescu(?:e|ing)|repairs?|evacuation|assistance|help|"
    r"routes?|detours?|directions?|information|transportation)", re.I)


def request_clauses(text):
    # Keep the action the coordinator is following up on, including a deadline
    # given in the next sentence. Exclude unrelated stock and event history.
    parts = [part.strip() for sentence in split_sentences(text)
             for part in CLAUSE_BREAK.split(sentence) if part.strip()]
    selected = [part for part in parts if REQUEST_CUE.search(part) or
                re.match(r"^(?:by|before|no later than)\b", part, re.I)]
    return selected or parts


def quoted(value, text, *, required=False):
    """Only accept whole phrases from the redacted source."""
    if not isinstance(value, str):
        raise ValueError("Expected quoted text")
    match = phrase_pattern(value).search(text) if value.strip() else None
    if required and not match:
        raise ValueError("Detail does not appear in the request")
    return match.group() if match else ""


def quantity_for_item(quantity, item, text):
    if not quantity or not COUNT.search(quantity) or HEADCOUNT.search(quantity):
        return ""
    # The model may quote just "6 doses" for "6 doses of insulin". Verify
    # the unit belongs to this item, even when a post requests several items.
    pair = re.escape(quantity) + r"\s+(?:of\s+)?" + re.escape(item)
    reverse = re.escape(item) + r"\s*[:(]\s*" + re.escape(quantity)
    return quantity if re.search(r"(?<!\w)(?:" + pair + "|" + reverse + r")(?!\w)", text, re.I) else ""


def explicit_quantity(item, text):
    """Recover a count bound to this noun, such as 'six boxes of soap'."""
    match = re.search(r"(?<!\w)" + QUANTITY + r"\s+" + MEASURE + re.escape(item) + r"(?!\w)", text, re.I)
    if match and not HEADCOUNT.search(match.group()) and not TIME_PATTERN.fullmatch(match.group()):
        return match.group()
    return ""


def requested_time(candidate, text):
    # If the model copies just "Tuesday" out of "since Tuesday", remove the
    # full historical expression before testing whether its quote is usable.
    timing_text = TIME_PATTERN.sub(
        lambda match: "" if PAST_TIME.search(match.group()) else match.group(), text)
    if candidate and not PAST_TIME.search(candidate):
        is_time = TIME_PATTERN.search(candidate) or re.match(r"^(?:by|before|within|no later than)\b",
                                                             candidate, re.I)
        if is_time and phrase_pattern(candidate).search(timing_text):
            return candidate
    for match in TIME_PATTERN.finditer(timing_text):
        if re.match(r"(?:by|before|within)\b|immediately|ASAP|as soon as possible", match.group(), re.I):
            return match.group()
    event = EVENT_DEADLINE.search(timing_text)
    return event.group() if event else ""


def read_assessment(reply, text, needs=(), places=()):
    answer = json.loads(reply)
    if not isinstance(answer, dict) or not isinstance(answer.get("supplies"), list):
        raise ValueError("Expected a list of supplies")
    supplies = {}
    for entry in answer["supplies"]:
        if not isinstance(entry, dict):
            raise ValueError("Expected a supply item")
        item = quoted(entry.get("item"), text, required=True)
        if (SERVICE.fullmatch(item) or TIME_PATTERN.fullmatch(item.rstrip("."))
                or item.casefold() in places):
            continue
        quantity = quoted(entry.get("quantity"), text)
        quantity = explicit_quantity(item, text) or quantity_for_item(quantity, item, text)
        if quantity or item not in supplies:
            supplies[item] = quantity
    # The small model sometimes drops the second supply. The previous
    # extractor's item plus a directly attached number is independent evidence.
    for need in needs:
        item = COUNT.sub("", need, count=1).strip() if COUNT.match(need) else need
        if not item or SERVICE.fullmatch(item) or any(
                phrase_pattern(item).search(name) or phrase_pattern(name).search(item) for name in supplies):
            continue
        quantity = explicit_quantity(item, text)
        if quantity:
            supplies[item] = quantity
    return supplies, requested_time(quoted(answer.get("needed_by"), text), text)


def check_missing_details(post):
    """Return display lines for one request. Never pass log metadata to Ollama."""
    if not is_request(post):
        raise ValueError("Select a reportable, privacy-checked request.")
    text = post["text"]
    # Phase 2 records an explicitly unknown area as an empty string. Other
    # places mentioned in the message need not be where the help is needed.
    area = post.get("area", next(iter(post.get("places") or []), ""))
    if not area or area.casefold() == "place not given" or not phrase_pattern(area).search(text):
        area = ""
    places = {place.casefold() for place in post.get("places", [])}
    places.add(area.casefold())
    clauses = request_clauses(text)
    requested_text = "\n".join(clauses)
    needs = [item for item in post.get("needs", []) if item and phrase_pattern(item).search(requested_text)]
    messages = [
        {"role": "system", "content": INSTRUCTIONS},
        {"role": "user", "content": json.dumps({"request_clauses": clauses, "extracted_needs": needs})},
    ]
    for attempt in range(2):
        reply = ollama.chat(model="llama3.2", messages=messages, format=SCHEMA,
                            options={"temperature": 0, "seed": 42})
        try:
            supplies, deadline = read_assessment(reply.message.content, requested_text, needs, places)
            break
        except (TypeError, ValueError):
            if attempt:
                raise ValueError("Could not verify the extracted details. Review the message and retry.") from None
            messages.append({"role": "system", "content": "Use exact source phrases and the required keys."})

    lines = [f"Missing Details Check for message #{post['id']}", f"Redacted request: {text}"]
    questions = []
    if area:
        lines.append(f"Location: {area}")
    else:
        questions.append("Where is the help needed?")
    for item, quantity in supplies.items():
        if quantity:
            lines.append(f"Requested quantity ({item}): {quantity}")
        else:
            questions.append(f"What quantity of {item} is needed?")
    if deadline:
        lines.append(f"Needed by: {deadline}")
    else:
        questions.append("When is the help needed?")
    lines.append("Suggested follow-up:")
    lines.extend(f"- {question}" for question in questions)
    if not questions:
        lines.append("No follow-up suggested for these checks.")
    return "\n".join(lines)
