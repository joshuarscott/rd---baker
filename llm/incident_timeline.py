import json
import re

if __package__:
    from . import model as ollama
else:
    import model as ollama

if __package__:
    from .utils import load_data, read_json
else:
    from utils import load_data, read_json


instruction = """You are part of a disaster relief team. You are given a list of cases,
each marked with #id and a date of posting. Group cases by their event and sort them
chronologically by event first and then by report date. For each event, return its date
and list of reports with their dates."""

context = """Cases are grouped by the event name in their source field and ordered by case date/time."""

examples = """cases:
[
  {"id": 1, "source": "Event A", "date": "2023-01-01T16:35:00Z", "report": "Report 1"},
  {"id": 2, "source": "Event A", "date": "2023-01-02T10:00:00Z", "report": "Report 2"}
]
output:
{"events": [{"event": "Event A", "date": "2023-01-01", "reports": [
  {"id": 1, "date": "2023-01-01T16:35:00Z", "report": "Report 1"},
  {"id": 2, "date": "2023-01-02T10:00:00Z", "report": "Report 2"}
]}]}"""

output_format = """Answer with JSON only, exactly one key:
{"events": [{"event": "event name", "date": "YYYY-MM-DD", "reports": [{"id": 1, "date": "original ISO 8601 timestamp", "report": "report text"}]}]}"""

event_identifier_pattern = re.compile(r"\bevent\s+([a-z0-9_-]+)\b", re.IGNORECASE)
timeline_schema = {
    "type": "object",
    "properties": {
        "events": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "event": {"type": "string"},
                    "date": {"type": "string"},
                    "reports": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "integer"},
                                "date": {"type": "string"},
                                "report": {"type": "string"},
                            },
                            "required": ["id", "date", "report"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["event", "date", "reports"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["events"],
    "additionalProperties": False,
}


def count_event_identifiers(cases):
    identifiers = set()
    for case in cases:
        match = event_identifier_pattern.search(case["source"])
        if match is None:
            raise ValueError(f"No event identifier found in source: {case['source']!r}")
        identifiers.add(match.group(1).lower())
    return len(identifiers)


def build_prompt(cases):
    event_count = count_event_identifiers(cases)
    return f"""<instruction>{instruction}</instruction>
<context>{context}</context>
<examples>{examples}</examples>
<output_format>{output_format}</output_format>
<event_count>{event_count}</event_count>
<query>{json.dumps(cases, ensure_ascii=False)}</query>"""


def format_data(cases):
    return [
        {
            "id": case["id"],
            "source": case["source"],
            "date": case["date"],
            "report": case["english"],
        }
        for case in cases
    ]


def create_timeline(prompt, event_count):
    # Event identifiers and source timestamps already provide authoritative
    # membership and ordering. Never ask a model to reproduce source records.
    from datetime import datetime, timezone
    match = re.search(r"<query>(.*)</query>", prompt, re.S)
    if not match:
        raise ValueError("Timeline input must contain source cases")
    cases = json.loads(match[1])
    groups = {}
    seen = set()
    def stamp(value):
        date = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return date.replace(tzinfo=date.tzinfo or timezone.utc).astimezone(timezone.utc)
    for case in cases:
        identifier = event_identifier_pattern.search(case["source"])
        if identifier is None or case["id"] in seen:
            raise ValueError("Invalid or duplicate archived source record")
        seen.add(case["id"])
        event = identifier[1].casefold()
        groups.setdefault(event, []).append({key: case[key] for key in ("id", "date", "report")})
    if len(groups) != event_count:
        raise ValueError("Archived event count does not match source")
    events = []
    for event, reports in groups.items():
        reports.sort(key=lambda record: (stamp(record["date"]), record["id"]))
        events.append({"event": event, "date": reports[0]["date"][:10], "reports": reports})
    return sorted(events, key=lambda event: stamp(event["reports"][0]["date"]))


if __name__ == "__main__":
    cases = load_data("my_cases/cases.json")["cases"]
    sorted_cases = sorted(cases, key=lambda case: case["date"])
    formatted_cases = format_data(sorted_cases)
    prompt = build_prompt(formatted_cases)
    event_count = count_event_identifiers(formatted_cases)
    timeline = create_timeline(prompt, event_count)
    print(json.dumps(timeline, indent=4, ensure_ascii=False))
