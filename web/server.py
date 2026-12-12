"""Local coordinator dashboard for the ReliefDesk message pipeline."""

import argparse
from collections import defaultdict
from datetime import datetime, timezone
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import sys
from threading import Lock
from urllib.parse import urlsplit

WEB_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(WEB_DIR.parent))

from web.features import (
    AUDIT_STATUSES, AUDIT_TYPES, LANGUAGES, local_tools_available,
    privacy_summary, report_variants, request_lookup, timeline,
)

UNKNOWN_AREA = "Place not given"
MODEL_LOCK = Lock()

DEMO_POSTS = [
    {"id": 1, "area": "Riverside Community Center", "need_type": "food_water",
     "urgency": "high", "duplicate_of": None, "route": "incident", "kind": "request",
     "time": "2027-01-12 08:40", "language": "English",
     "text": "We need drinking water for 30 people at Riverside Community Center.",
     "privacy_audit": {"status": "completed"}},
    {"id": 2, "area": "Riverside Community Center", "need_type": "food_water",
     "urgency": "high", "duplicate_of": 1, "route": "incident",
     "time": "2027-01-12 08:55", "language": "Spanish",
     "text": "Riverside Community Center is still waiting for drinking water.",
     "privacy_audit": {"status": "completed"}},
    {"id": 3, "area": "North Hill", "need_type": "shelter",
     "urgency": "normal", "duplicate_of": None, "route": "incident"},
    {"id": 4, "area": "Cedar Avenue", "need_type": "medical",
     "urgency": "high", "duplicate_of": None, "route": "incident"},
    {"id": 5, "route": "review"},
]

DEMO_REPORT = """DRAFT situation report, for coordinator review.

RIVERSIDE COMMUNITY CENTER
Incident (2 messages: #1, #2)
Needs: Drinking water for 30 people.

NORTH HILL
Incident (1 message: #3)
Needs: Temporary shelter for two households.

CEDAR AVENUE
Incident (1 message: #4)
Needs: Medical assistance at the community hall.
"""


def incident_id(post, by_id):
    """Resolve duplicate chains within the reportable posts."""
    if post.get("kind") == "offer":
        return post["id"]
    visited = set()
    while post["id"] not in visited:
        visited.add(post["id"])
        parent = by_id.get(post.get("duplicate_of"))
        if parent is None or parent.get("kind") == "offer":
            return post["id"]
        post = parent
    return min(visited)


def need_types(post):
    needs = post.get("need_types") or [post.get("need_type")]
    return [need for need in needs if need]


def incident_area(post):
    return post.get("area", next(iter(post.get("places") or []), ""))


def incident_details(report):
    """Index draft lines by incident root when the report has message references."""
    details = {}
    active = None
    for line in report.splitlines():
        heading = re.fullmatch(r"Incident \(\d+ messages?: (#[0-9]+(?:, #[0-9]+)*)\)", line)
        if heading:
            ids = [int(value) for value in re.findall(r"#(\d+)", heading[1])]
            active = []
            for message_id in ids:
                details[message_id] = active
        elif not line.strip():
            active = None
        elif active is not None:
            active.append(line)
    return details


def read_draft(data_dir, filename):
    path = data_dir / filename
    try:
        return path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return ""


def read_posts(data_dir):
    from llm.storage import read_posts as read_private_posts
    return read_private_posts(data_dir)


def dashboard_data(data_dir, demo=False):
    if demo:
        posts, report = DEMO_POSTS, DEMO_REPORT
        review = "DRAFT side note for coordinator review.\n\n#5 Manual plausibility review: Verify an unconfirmed bridge collapse."
    else:
        posts = read_posts(data_dir)
        report = read_draft(data_dir, "report.txt")
        review = read_draft(data_dir, "side_note.txt")
    available = not demo and local_tools_available()
    request_status = request_lookup(demo, available)

    by_id = {post["id"]: post for post in posts if post.get("route", "incident") == "incident"}
    groups = defaultdict(list)
    for post in by_id.values():
        groups[incident_id(post, by_id)].append(post)

    details = incident_details(report)
    incidents = []
    for root, members in sorted(groups.items(), reverse=True):
        incidents.append({
            "id": root,
            "area": next((incident_area(post) for post in members if incident_area(post)), UNKNOWN_AREA),
            "needs": sorted({need for post in members for need in need_types(post)}),
            "urgencies": sorted({post["urgency"] for post in members if post.get("urgency")}),
            "message_ids": [post["id"] for post in members],
            "details": details.get(root, []),
            "timeline": timeline(members, request_status),
        })
    variants = report_variants(data_dir, report, demo)
    translation_review = {}
    for language in variants.keys() - {"english"}:
        try:
            metadata = json.loads((data_dir / f"report.{language}.meta.json").read_text())
            translation_review[language] = metadata.get("has_fallback", False)
        except (OSError, ValueError):
            translation_review[language] = False
    return {
        "translation_review": translation_review,
        "printable_reports": {language: f"/reports/report.{language}.html" for language in variants
                              if language != "english" and not demo},
        "demo": demo,
        "message_count": len(posts),
        "incidents": incidents,
        "reports": variants,
        "report": report,
        "review": review,
        "languages": LANGUAGES,
        "model_actions": available,
        "privacy_audit": privacy_summary(posts, demo),
        "audit_statuses": AUDIT_STATUSES,
        "audit_types": AUDIT_TYPES,
    }


def run_action(action, body, data_dir, demo):
    if action == "check-details":
        message_id = body.get("message_id")
        if type(message_id) is not int or message_id < 1:
            raise ValueError("Select a valid message ID.")
        if demo:
            if message_id != 1:
                raise ValueError("Select demo message #1.")
            return {"text": (
                "Location: Riverside Community Center\n"
                "Requested quantity: Drinking water for 30 people\n"
                "Suggested follow-up:\n- When is the drinking water needed?"
            )}
        from llm.missing_details import check_missing_details
        post = next((post for post in read_posts(data_dir) if post["id"] == message_id), None)
        status = request_lookup(False, True)
        if post is None or not timeline([post], status)[0]["details_check"]:
            raise ValueError("Select an eligible, privacy-checked request.")
        return {"text": check_missing_details(post)}

    if demo:
        raise ValueError("Open the dashboard against your team repository to use live processing.")
    if action == "translate":
        language = body.get("language")
        if not isinstance(language, str) or language not in LANGUAGES or language == "english":
            raise ValueError("Select a supported translation language.")
        from main import save_localized_report
        report = read_draft(data_dir, "report.txt")
        if not report.strip():
            raise ValueError("Generate the English situation report first.")
        translated, _ = save_localized_report(report, language, data_dir)
        return {"text": translated, "printable_url": f"/reports/report.{language}.html"}

    from main import ingest, message_record
    message = body.get("message")
    if not isinstance(message, str) or not message.strip() or len(message) > 4000:
        raise ValueError("Enter a message between 1 and 4,000 characters.")
    record = message_record({"message": message.strip(), "time": datetime.now(timezone.utc).isoformat()})
    post, = ingest([record], data_dir)
    return {"id": post["id"], "route": post["route"]}


class DashboardHandler(BaseHTTPRequestHandler):
    def __init__(self, *args, data_dir, demo, **kwargs):
        self.data_dir = data_dir
        self.demo = demo
        super().__init__(*args, **kwargs)

    def respond(self, body, content_type, status=200):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def respond_json(self, payload, status=200):
        self.respond(json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                     "application/json; charset=utf-8", status)

    def allowed_hosts(self):
        return {f"{host}:{self.server.server_port}" for host in ("127.0.0.1", "localhost")}

    def do_GET(self):
        if self.headers.get("Host") not in self.allowed_hosts():
            self.send_error(403)
            return
        try:
            route = urlsplit(self.path).path
        except ValueError:
            self.send_error(400)
            return
        if route == "/":
            self.respond((WEB_DIR / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif route == "/api/dashboard":
            try:
                payload = dashboard_data(self.data_dir, self.demo)
            except (OSError, ValueError, TypeError) as error:
                self.log_error("Reading ReliefDesk output failed: %s", error)
                self.respond_json({"error": "Could not read ReliefDesk output. Check the terminal and refresh."}, 500)
                return
            self.respond_json(payload)
        elif route.startswith("/reports/") and not self.demo:
            filename = route.removeprefix("/reports/")
            allowed = {"report.txt"}
            variants = report_variants(self.data_dir, read_draft(self.data_dir, "report.txt"), False)
            for language in variants.keys() - {"english"}:
                allowed.update((f"report.{language}.txt", f"report.{language}.html"))
            if filename not in allowed:
                self.send_error(404)
                return
            try:
                body = (self.data_dir / filename).read_bytes()
            except OSError:
                self.send_error(404)
                return
            self.respond(body, "text/html; charset=utf-8" if filename.endswith(".html") else "text/plain; charset=utf-8")
        else:
            self.send_error(404)

    def do_POST(self):
        host = self.headers.get("Host")
        if host not in self.allowed_hosts() or self.headers.get("Origin") not in (None, f"http://{host}"):
            self.send_error(403)
            return
        action = self.path.removeprefix("/api/")
        if self.path != f"/api/{action}" or action not in {"check-details", "translate", "intake"}:
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            if self.headers.get_content_type() != "application/json" or not 0 < length <= 32_000:
                raise ValueError("Send a JSON object within the request size limit.")
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError("Expected a JSON object.")
        except ValueError:
            self.respond_json({"error": "Send a valid JSON request within the size limit."}, 400)
            return
        if not self.demo and not local_tools_available():
            self.respond_json({"error": "Install the team repository requirements to use this tool."}, 503)
            return
        if not MODEL_LOCK.acquire(blocking=False):
            self.respond_json({"error": "Another ReliefDesk task is running. Try again when it finishes."}, 409)
            return
        try:
            if self.demo:
                result = run_action(action, payload, self.data_dir, self.demo)
            else:
                from llm.model import action_deadline
                with action_deadline():
                    result = run_action(action, payload, self.data_dir, self.demo)
        except BlockingIOError:
            self.respond_json({"error": "Another ReliefDesk task is writing to this data directory. Try again when it finishes."}, 409)
        except ValueError as error:
            self.respond_json({"error": str(error)}, 400)
        except Exception as error:
            self.log_error("%s failed (%s)", action, type(error).__name__)
            message = "Could not finish the local task. Check that Ollama and llama3.2 are running."
            if action == "intake":
                message += " Refresh the dashboard before resubmitting to see if the message was saved."
            self.respond_json({"error": message}, 502)
        else:
            self.respond_json(result)
        finally:
            MODEL_LOCK.release()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="show the built-in sample data")
    parser.add_argument("--data-dir", type=Path, default=WEB_DIR.parent / "data",
                        help="directory containing posts.json, report.txt and side_note.txt")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    handler = partial(DashboardHandler, data_dir=args.data_dir.resolve(), demo=args.demo)
    with ThreadingHTTPServer(("127.0.0.1", args.port), handler) as server:
        print(f"ReliefDesk dashboard: http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
