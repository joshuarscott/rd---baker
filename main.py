"""Log messages and write local draft reports for ReliefDesk."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile

from ollama import ResponseError
from httpx import RequestError

from llm.details import extract_details
from llm.duplicates import find_duplicate
from llm.language import process_post
from llm.missing_details import check_missing_details, request_status
from llm.privacy import PrivacyExtractionError, recover_safe_requests, redact
from llm.privacy_audit import format_privacy_audit, summarize_privacy_audit
from llm.report_translation import (
    CONTENT_LABELS, LANGUAGES, LANGUAGE_NAMES, REVIEW_LABELS, report_language, translate_report,
)
from llm.report_view import render_report_html
from llm.report_writer import FIELDS, fallback_incident, write_incident
from llm.sorter import sort_post
from llm.triage import triage_post
from llm.utils import DATA_FOLDER, load_data
from llm.storage import RUNTIME_FOLDER, read_posts, writer_lock
from llm.model import action_deadline

UNKNOWN_AREA = "PLACE NOT GIVEN"
REPORT_HEADER = "DRAFT situation report, for coordinator review. Not sent to anyone."
REVIEW_HEADER = "DRAFT side note for authorities, for coordinator review. Not sent to anyone."
MODEL_ERRORS = (ValueError, ConnectionError, RequestError, ResponseError)

def write_file(path, text):
    """Replace a generated file only after its new contents have been written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, prefix=".reliefdesk-tmp-", mode="w", encoding="utf-8", delete=False) as temp:
        temp_path = Path(temp.name)
        try:
            temp.write(text)
            temp.close()
            temp_path.replace(path)
        finally:
            temp_path.unlink(missing_ok=True)


def message_record(item):
    """Read assignment-format messages and preserve their network metadata."""
    if isinstance(item, str):
        item = {"message": item, "sender": None, "time": None, "location": None}
    if not isinstance(item, dict) or not isinstance(item.get("message"), str):
        raise ValueError("Each input record must have a string message")
    return {field: item.get(field) for field in ("message", "sender", "time", "location")}


def log_post(record, posts, *, checkpoint=None):
    post = {
        "id": max((existing["id"] for existing in posts), default=0) + 1,
        **{field: record[field] for field in ("sender", "time", "location")},
        "text": "", "language": None, "route": "processing_error",
        "need_type": "other", "urgency": None, "kind": "report", "places": [],
        "needs": [], "amounts": [], "times": [], "duplicate_of": None,
        "privacy_audit": {"status": "incomplete"},
        "processing_warnings": [],
        "_private_original": record["message"],
    }
    if checkpoint:
        checkpoint(post)

    if not record["message"].strip():
        post["route"] = "unusual"
        post["privacy_audit"]["status"] = "skipped"
        return post

    stage = "language/translation"
    try:
        language = process_post(record["message"])
        english = language["english"]
        sender = record["sender"]
        sender_contacts = 0
        if isinstance(sender, str) and sender.strip() and (
            "@" in sender or len(re.findall(r"\d", sender)) >= 7
        ):
            english, sender_contacts = re.subn(r"(?<!\w)" + re.escape(sender) + r"(?!\w)",
                                               "[CONTACT]", english, flags=re.IGNORECASE)
        post["language"] = language["language"]
        stage = "privacy"
        try:
            redaction = redact(english, include_counts=True)
        except PrivacyExtractionError:
            post["text"] = recover_safe_requests(english)
            if not post["text"]:
                return post
            post["privacy_fallback"] = True
            post["privacy_audit"]["status"] = "fallback"
            triage = {"route": "incident", "place": ""}
        else:
            post["text"] = redaction["redacted_text"]
            removed_by_type = redaction["removed_by_type"]
            if sender_contacts:
                removed_by_type["sender_contacts"] = sender_contacts
            post["privacy_audit"] = {"status": "completed", "removed_by_type": removed_by_type}
            stage = "triage"
            triage = triage_post(post["text"])
    except MODEL_ERRORS as error:
        # Preserve the message ID and contact record so a person can follow up.
        # If redaction failed, text remains empty and nothing unsafe is published.
        post["_private_original"] = record["message"]
        post["processing_warnings"].append(f"{stage} ({type(error).__name__})")
        return post

    post["route"] = triage["route"]
    if post["privacy_audit"]["status"] == "completed":
        post.pop("_private_original", None)
    if post["route"] != "incident":
        return post

    try:
        post.update(sort_post(post["text"], include_all=True))
    except MODEL_ERRORS:
        post["processing_warnings"].append("sorting")
    try:
        post.update(extract_details(post["text"]))
    except MODEL_ERRORS:
        post["processing_warnings"].append("detail extraction")
    post["area"] = triage["place"]
    post["places"] = [
        place for place in post["places"]
        if "[" not in place and place.casefold() != post["area"].casefold()
    ]
    if post["area"]:
        post["places"].insert(0, post["area"])

    earlier = [
        {field: value for field, value in earlier_post.items() if field in (
            "id", "text", "need_type", "need_types", "kind", "places", "duplicate_of"
        )}
        for earlier_post in posts if earlier_post.get("route", "incident") == "incident"
    ]
    try:
        post.update(find_duplicate(
            post["text"], post["need_type"], post["kind"], post["places"], earlier,
            need_types=post.get("need_types"),
        ))
    except MODEL_ERRORS:
        # Keep the message as a standalone incident if matching fails.
        post["processing_warnings"].append("incident matching")
    return post


def handle_post(message, data_dir=RUNTIME_FOLDER):
    """Log one interactive message and refresh the two drafts."""
    return ingest([message_record(message)], data_dir)[0]


def ingest(records, data_dir):
    with writer_lock(data_dir):
        return _ingest(records, data_dir)


def reconcile_groups(posts, post):
    roots = post.pop('merge_roots', [])
    parent = post.get('duplicate_of')
    for previous in posts:
        if previous['id'] in roots and previous['id'] != parent and previous.get('kind') != 'offer':
            previous['duplicate_of'] = parent


def retry_saved_post(message_id, data_dir):
    """Retry private failed intake in place, retaining its receipt ID and metadata."""
    with writer_lock(data_dir), action_deadline():
        posts = read_posts(data_dir)
        index = next((index for index, post in enumerate(posts) if post["id"] == message_id), None)
        if index is None or not isinstance(posts[index].get("_private_original"), str):
            raise ValueError("Select a failed message ID with a privately saved original.")
        previous = posts[index]
        record = message_record(dict(message=previous["_private_original"],
                                     **{key: previous.get(key) for key in ("sender", "time", "location")}))
        with action_deadline():
            updated = log_post(record, posts[:index])
        updated["id"] = message_id
        reconcile_groups(posts, updated)
        posts[index] = updated
        write_file(data_dir / "posts.json", json.dumps(posts, ensure_ascii=False, indent=2) + "\n")
        _build_report(data_dir)
        return updated


def _ingest(records, data_dir):
    posts = read_posts(data_dir)
    added = []
    for record in records:
        with action_deadline():
            post = log_post(record, posts, checkpoint=lambda pending: write_file(
                data_dir / "posts.json", json.dumps(posts + [pending], ensure_ascii=False, indent=2) + "\n"))
        reconcile_groups(posts, post)
        posts.append(post)
        added.append(post)
        write_file(data_dir / "posts.json", json.dumps(posts, ensure_ascii=False, indent=2) + "\n")
    _build_report(data_dir)
    return added


def group_by_area(posts):
    """Group reportable messages by incident root and then by stated area."""
    incidents = {}
    by_id = {post["id"]: post for post in posts}
    for post in posts:
        if post.get("route", "incident") != "incident":
            continue
        root = post
        visited = {post["id"]}
        while (post.get("kind") != "offer" and root.get("duplicate_of") in by_id
               and root["duplicate_of"] not in visited
               and by_id[root["duplicate_of"]].get("kind") != "offer"):
            root = by_id[root["duplicate_of"]]
            visited.add(root["id"])
        incidents.setdefault(root["id"], []).append(post)

    areas = {}
    for members in incidents.values():
        named_areas = [
            post.get("area", next(iter(post.get("places", [])), ""))
            for post in members
        ]
        place = next((name for name in named_areas if name), UNKNOWN_AREA)
        areas.setdefault(" ".join(place.upper().split()), []).append(members)
    return areas


def message_references(posts):
    count = len(posts)
    label = "message" if count == 1 else "messages"
    ids = ", ".join(f"#{post['id']}" for post in posts)
    return f"({count} {label}: {ids})"


def build_report(data_dir=RUNTIME_FOLDER):
    with writer_lock(data_dir):
        return _build_report(data_dir)


def _build_report(data_dir):
    """Save and return the situation report and refresh the separate side note."""
    posts = read_posts(data_dir)
    lines = [REPORT_HEADER]
    review = [REVIEW_HEADER]
    for post in posts:
        route = post.get("route")
        if route == "review":
            review.append(f"#{post['id']} Manual plausibility review: " + " ".join(post["text"].split()))
        elif route == "processing_error":
            review.append(f"#{post['id']} Processing incomplete. See the local message log.")
        elif post.get("privacy_fallback"):
            review.append(f"#{post['id']} Privacy check incomplete. Only a limited aid request "
                          "was used. See the local message log.")
        if post.get("processing_warnings"):
            review.append(f"#{post['id']} Processing needs review: " + ", ".join(post["processing_warnings"]) + ".")
    if len(review) == 1:
        review.append("No messages flagged for review.")
    write_file(data_dir / "side_note.txt", "\n".join(review) + "\n")

    for area, incidents in group_by_area(posts).items():
        lines.extend(["", area])
        for members in incidents:
            texts = [post["text"] for post in members]
            lines.append(f"Incident {message_references(members)}")
            if members[0].get("kind") == "offer":
                lines.append("Offers: " + " ".join(texts[0].split()))
                continue
            try:
                section = write_incident(area, texts)
            except MODEL_ERRORS:
                section = fallback_incident(texts)
                review.append(f"Report selection incomplete for {message_references(members)}. Review source evidence.")
            both = [quote for quote in section.get("needs", []) if quote in section.get("damage", [])]
            for field in FIELDS:
                quotes = [quote for quote in section.get(field, []) if quote not in both]
                if quotes:
                    lines.append(f"{field.capitalize()}: " + " / ".join(quotes))
            if both:
                lines.append("Needs and damage: " + " / ".join(both))
            if not any(section.values()):
                lines.append("Source message for review: " + " ".join(texts[0].split()))
    report = "\n".join(lines) + "\n"
    write_file(data_dir / "report.txt", report)
    if len(review) > 2 and "No messages flagged for review." in review:
        review.remove("No messages flagged for review.")
    write_file(data_dir / "side_note.txt", "\n".join(review) + "\n")
    return report


def save_localized_report(report, language, data_dir):
    with writer_lock(data_dir), action_deadline():
        return _save_localized_report(report, language, data_dir)


def _save_localized_report(report, language, data_dir):
    translated = translate_report(report, language)
    path = data_dir / f"report.{language}.txt"
    source_quotes = [
        quote for line in report.splitlines()
        for label, _, text in [line.partition(": ")]
        if label in CONTENT_LABELS and text
        for quote in text.split(" / ")
    ]
    html = render_report_html(translated, language, path.name, REVIEW_LABELS[language][1],
                              source_quotes)
    write_file(path, translated)
    write_file(path.with_suffix(".html"), html)
    write_file(path.with_suffix(".meta.json"), json.dumps({
        "source_sha256": hashlib.sha256(report.encode("utf-8")).hexdigest(),
        "has_fallback": f"[{REVIEW_LABELS[language][1]}]" in translated,
    }) + "\n")
    return translated, path


def show_localized_report_files(report, path, language):
    print(f"Translated situation report: {path}")
    print(f"Browser view: {path.with_suffix('.html').resolve().as_uri()}")
    marker = f"  - [{REVIEW_LABELS[language][1]}]"
    remaining = sum(line.startswith(marker) for line in report.splitlines())
    if remaining:
        print(f"Evidence lines marked for review in English: {remaining}", file=sys.stderr)


def show_missing_details(data_dir, selection):
    posts = read_posts(data_dir)
    if not selection:
        requests = [(post, status) for post in posts if (status := request_status(post))]
        if not requests:
            print("No eligible requests. Log a request first.")
            return
        print("Select a message with 'check details ID':")
        for post, status in requests:
            label = " [verify request]" if status == "verify" else ""
            print(f"#{post['id']}{label}  {post['text'][:100]}")
        return
    if not re.fullmatch(r"#?[1-9]\d*", selection):
        print("Use 'check details' to list requests, or 'check details 11' to select one.")
        return
    message_id = int(selection.lstrip("#"))
    post = next((post for post in posts if isinstance(post, dict) and post.get("id") == message_id), None)
    if not request_status(post):
        print(f"No eligible request with ID #{message_id}. Type 'check details' to see available IDs.")
        return
    print(check_missing_details(post))


def show_privacy_audit(data_dir):
    print(format_privacy_audit(summarize_privacy_audit(read_posts(data_dir))))


def run_interactive(data_dir, default_language="english"):
    print("ReliefDesk. Type a post, demo, report, languages, check details, privacy audit, retry ID, or quit.")
    print("Choose a report language with a command like: report Haitian Creole")
    print("Nothing is sent to responders.")
    while True:
        try:
            message = input("\n> ").strip()
        except EOFError:
            return
        command = " ".join(message.lower().split())
        if command in ("quit", "exit"):
            return
        try:
            if command == "report" or (command.startswith("report ") and
                    "-".join(command[7:].split()) in (*LANGUAGES, "en", "fr", "es", "ht", "ur")):
                requested = command.removeprefix("report").strip()
                language = report_language(requested) if requested else default_language
                report_path = data_dir / "report.txt"
                report = (report_path.read_text(encoding="utf-8")
                          if language != "english" and report_path.exists()
                          else build_report(data_dir))
                if language != "english":
                    print(f"Preparing the {LANGUAGE_NAMES[language]} draft with Ollama…", flush=True)
                    report, path = save_localized_report(report, language, data_dir)
                print(report, end="")
                if language != "english":
                    show_localized_report_files(report, path, language)
            elif command == "check details" or command.startswith("check details "):
                show_missing_details(data_dir, command.removeprefix("check details").strip())
            elif command == "privacy audit":
                show_privacy_audit(data_dir)
            elif re.fullmatch(r"retry #?[1-9]\d*", command):
                post = retry_saved_post(int(command.split()[1].lstrip("#")), data_dir)
                print(f"Updated #{post['id']} ({post['route']}).")
            elif command == "languages":
                print("Report languages: " + ", ".join(LANGUAGE_NAMES.values()))
            elif command == "demo":
                cases = [message_record(case["post"]) for case in load_data("cases.json")["cases"]]
                print(f"Logged {len(ingest(cases, data_dir))} demo messages.")
            elif message:
                post = handle_post(message, data_dir)
                print(f"Logged #{post['id']} ({post['route']}).")
        except (OSError, *MODEL_ERRORS) as error:
            print(f"Could not finish: {error}", file=sys.stderr)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, nargs="?", help="JSON file containing a list of messages")
    parser.add_argument("--data-dir", type=Path, default=RUNTIME_FOLDER, help="private directory for logs and drafts")
    parser.add_argument("--privacy-audit", action="store_true", help="show the saved privacy audit and exit")
    parser.add_argument("--report-language", type=report_language,
                        choices=LANGUAGES, default="english",
                        help="language for the coordinator's situation report")
    args = parser.parse_args(argv)
    if args.privacy_audit:
        if args.input is not None:
            parser.error("--privacy-audit reads an existing log. Use --data-dir to select it.")
        try:
            show_privacy_audit(args.data_dir)
        except (OSError, ValueError) as error:
            parser.exit(1, f"Could not read the privacy audit: {error}\n")
        return 0
    if args.input is None:
        run_interactive(args.data_dir, args.report_language)
        return 0

    try:
        records = json.loads(args.input.read_text(encoding="utf-8"))
        if not isinstance(records, list) or any(not isinstance(item, dict) for item in records):
            raise ValueError("The input JSON must be a list of message objects")
        added = ingest([message_record(item) for item in records], args.data_dir)
    except (ValueError, OSError, ResponseError) as error:
        parser.exit(1, f"Could not finish: {error}\n")
    print(f"Logged {len(added)} messages.")
    print(f"Situation report: {args.data_dir / 'report.txt'}")
    print(f"Side note: {args.data_dir / 'side_note.txt'}")
    if args.report_language != "english":
        try:
            language = args.report_language
            print(f"Preparing the {LANGUAGE_NAMES[language]} draft with Ollama…", flush=True)
            report = (args.data_dir / "report.txt").read_text(encoding="utf-8")
            translated, path = save_localized_report(report, language, args.data_dir)
        except (OSError, *MODEL_ERRORS) as error:
            print(f"Could not translate the draft: {error}", file=sys.stderr)
            return 1
        show_localized_report_files(translated, path, language)
    if any(post["route"] == "processing_error" for post in added):
        print("Some messages need manual follow-up. See the side note.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
