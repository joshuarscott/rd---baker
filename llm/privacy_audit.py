"""Summarize recorded redactions for the terminal and coordinator dashboard."""

TYPE_LABELS = {
    "names": "Personal names",
    "phones": "Phone numbers",
    "emails": "Email addresses",
    "sender_contacts": "Sender contact details",
}
STATUS_LABELS = {
    "completed": "Privacy checks completed",
    "fallback": "Limited aid requests kept",
    "incomplete": "Privacy checks incomplete with message text withheld",
    "skipped": "Blank messages skipped",
    "untracked": "Records without audit data",
}


def summarize_privacy_audit(posts):
    """Return counts and warnings without copying message content or metadata."""
    statuses = dict.fromkeys(STATUS_LABELS, 0)
    removed_by_type = {}
    messages_redacted = 0
    for post in posts:
        audit = post.get("privacy_audit", {})
        status = audit.get("status")
        if status not in statuses:
            status = "untracked"
        statuses[status] += 1
        if status == "completed":
            counts = audit["removed_by_type"]
            if counts:
                messages_redacted += 1
            for kind in TYPE_LABELS:
                if kind in counts:
                    removed_by_type[kind] = removed_by_type.get(kind, 0) + counts[kind]

    warnings = []
    if statuses["fallback"] or statuses["incomplete"]:
        warnings.append("Some privacy checks could not be completed. Review the local side note.")
    if statuses["untracked"]:
        warnings.append("Older records have no audit data and are excluded from redaction counts.")
    if statuses["completed"]:
        warnings.append("Automatic redaction can miss personal information. Review drafts before sharing.")
    if sum(statuses.values()):
        warnings.append("The local message log can retain sender, time, and location metadata. Keep it private.")

    return {
        "messages_logged": sum(statuses.values()),
        "messages_by_status": statuses,
        "messages_redacted": messages_redacted,
        "items_hidden": sum(removed_by_type.values()),
        "removed_by_type": removed_by_type,
        "warnings": warnings,
    }


def format_privacy_audit(summary):
    """Format the structured audit for the coordinator's terminal."""
    lines = ["Privacy audit", f"Messages logged: {summary['messages_logged']}"]
    for status, label in STATUS_LABELS.items():
        lines.append(f"{label}: {summary['messages_by_status'][status]}")
    lines.append(f"Messages with recorded redactions: {summary['messages_redacted']}")
    lines.append(f"Personal information replacements: {summary['items_hidden']}")
    for kind, label in TYPE_LABELS.items():
        if kind in summary["removed_by_type"]:
            lines.append(f"  {label}: {summary['removed_by_type'][kind]}")
    for warning in summary["warnings"]:
        lines.append(f"Warning: {warning}")
    return "\n".join(lines)
