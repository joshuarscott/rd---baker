"""Connect the dashboard to the team's local ReliefDesk modules."""

from datetime import datetime, timezone
from importlib.util import find_spec
from pathlib import Path
import re
import hashlib
import json

ROOT = Path(__file__).resolve().parents[1]
LANGUAGES = {
    "english": "English", "french": "French", "spanish": "Spanish",
    "haitian-creole": "Haitian Creole", "urdu": "Urdu",
}
AUDIT_STATUSES = {
    "completed": "Checks completed", "fallback": "Limited aid request retained",
    "incomplete": "Incomplete checks", "skipped": "Blank messages skipped",
    "untracked": "Older records without audit data",
}
AUDIT_TYPES = {
    "names": "Names", "phones": "Phone numbers", "emails": "Email addresses",
    "sender_contacts": "Sender contacts",
}

DEMO_AUDIT = {
    "messages_redacted": 2, "items_hidden": 3,
    "messages_by_status": {"completed": 5},
    "removed_by_type": {"phones": 1, "names": 1, "sender_contacts": 1},
    "warnings": ["Example counts from the demo messages."],
}
DEMO_SPANISH = """BORRADOR del informe de situación.

RIVERSIDE COMMUNITY CENTER
Incidente (2 mensajes: #1, #2)
Necesidades: Agua potable para 30 personas.

NORTH HILL
Incidente (1 mensaje: #3)
Necesidades: Alojamiento temporal para dos hogares.

CEDAR AVENUE
Incidente (1 mensaje: #4)
Necesidades: Asistencia médica en el centro comunitario.
"""


def local_tools_available():
    return (ROOT / "main.py").is_file() and find_spec("ollama") is not None


def privacy_summary(posts, demo):
    if demo:
        return DEMO_AUDIT
    if not (ROOT / "llm/privacy_audit.py").is_file():
        return None
    from llm.privacy_audit import summarize_privacy_audit
    return summarize_privacy_audit(posts)


def request_lookup(demo, available):
    if demo:
        return lambda post: "request" if post.get("kind") == "request" else None
    if available:
        from llm.missing_details import request_status
        return request_status
    return lambda post: None


def timeline(members, request_status):
    """Group receipt times by existing incident membership, with undated entries last."""
    entries = []
    for post in members:
        raw = post.get("time")
        stamped = None
        if isinstance(raw, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[ T][\d:.]+(?:Z|[+-]\d{2}:?\d{2})?)?", raw):
            try:
                stamped = datetime.fromisoformat(raw)
            except ValueError:
                raw = None
        audit = post.get("privacy_audit")
        audit = audit if isinstance(audit, dict) else {}
        eligible = (
            request_status(post)
            if audit.get("status") == "completed" and not post.get("privacy_fallback")
            else None
        )
        key = stamped.replace(tzinfo=stamped.tzinfo or timezone.utc).astimezone(timezone.utc) if stamped else None
        entries.append((key, {
            "id": post["id"], "received": raw if stamped else None,
            "language": post.get("language") if audit.get("status") == "completed" else None,
            "text": post.get("text") if audit.get("status") == "completed" else None,
            "details_check": eligible,
        }))
    return [entry for _, entry in sorted(
        entries, key=lambda item: (item[0] is None, item[0], item[1]["id"])
    )]


def report_variants(data_dir, report, demo):
    reports = {"english": report}
    if demo:
        reports["spanish"] = DEMO_SPANISH
        return reports
    digest = hashlib.sha256(report.encode("utf-8")).hexdigest()
    if not report:
        return reports
    for language in LANGUAGES.keys() - {"english"}:
        path = data_dir / f"report.{language}.txt"
        try:
            metadata = json.loads(path.with_suffix(".meta.json").read_text(encoding="utf-8"))
            if metadata.get("source_sha256") == digest:
                reports[language] = path.read_text(encoding="utf-8-sig")
        except (OSError, ValueError, AttributeError):
            continue
    return reports
