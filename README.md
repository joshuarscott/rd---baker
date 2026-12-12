# ReliefDesk

ReliefDesk is a local disaster-relief dashboard and command-line tool. It turns incoming messages in multiple languages into a draft situation report so coordinators can see what help is needed, what was damaged, and what supplies are available. Each incident links back to its source message IDs. Coordinators review the drafts before sharing them.

[![Watch the ReliefDesk demo, 4 minutes 5 seconds](assets/reliefdesk-demo.png)](https://github.com/user-attachments/assets/960eff5b-ed41-47d0-8298-43de884c4459)

[Watch the demo (4:05)](https://github.com/user-attachments/assets/960eff5b-ed41-47d0-8298-43de884c4459)

## What ReliefDesk does

- **Process incoming messages.** Enter a message in the dashboard or terminal, or import a batch of JSON records. ReliefDesk detects the message language, translates to English when needed, and redacts personal names, phone numbers, and email addresses before incident processing. It identifies need categories and urgency and extracts stated locations, needs, quantities, and times.
- **Build a situation report.** ReliefDesk groups messages about the same incident, including reports written in different languages or using different landmarks. Each entry shows the number of supporting messages, their IDs, and redacted evidence under **Needs**, **Damage**, and **Offers**. Single reports can form their own incidents, and incidents without a named location appear under **Place not given**.
- **Review incoming information.** Off-topic texts stay in the local log. Implausible claims and processing failures go to the draft side note for coordinator review. A message ID lets a coordinator look up the sender in the local log for follow-up.
- **Explore incidents in the dashboard.** Search by area, need, or message ID and filter by need category or urgency. Expand an incident to see its evidence and a timeline ordered by message receipt time. Privacy-checked entries display the redacted message and its original language when recorded.
- **Check an aid request for missing details.** Select an eligible message to see the stated delivery location, quantities, and deadlines, along with suggested questions for missing information. For example, a request for six doses of insulin at Pine Mall can prompt the coordinator to ask when the doses are needed.
- **Read the report in five languages.** Choose English, French, Spanish, Haitian Creole, or Urdu. Translations keep area names, message counts, and IDs. If an evidence line fails translation checks, the draft keeps the English and flags the line for review. Translated drafts also have printable, offline HTML views with expandable English evidence and right-to-left layout for Urdu.
- **Audit redactions.** The privacy audit shows how many messages were checked, how many had redactions, and replacement counts by type. It also flags incomplete checks, limited aid requests retained after a failed check, and older records without audit data.

## Try the dashboard

From the repository root, run this with Python 3.11 or newer. Demo mode uses built-in sample data and runs without Ollama or Python package installation.

```sh
python3 web/server.py --demo
```

Open [the local dashboard](http://127.0.0.1:8000). Expand **Riverside Community Center** to see two reports grouped in one incident and run a sample missing-details check. Choose **Spanish** in **Situation report** and open **Privacy audit** to explore the sample outputs.

## Process messages locally

Install the Python dependencies and start [Ollama](https://ollama.com/). All model calls use `llama3.2` through the local Ollama service.

```sh
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
ollama pull llama3.2
```

Start the live dashboard and use **Log a message** to run intake. It refreshes the incident list, situation report, and review note.

```sh
python3 web/server.py --data-dir ./reliefdesk-run
```

You can also run the terminal interface with `python3 main.py --data-dir ./reliefdesk-run`. Type a message or use one of these commands.

| Command | What it does |
| --- | --- |
| `report` | Shows the default report, which is English unless the session starts with another language. |
| `languages` | Lists report languages. |
| `report Spanish` | Generates the Spanish text and HTML drafts. Substitute French, Haitian Creole, or Urdu as needed. |
| `check details` / `check details 1` | Lists eligible requests or checks message #1. |
| `privacy audit` | Displays aggregate redaction counts and warnings. |
| `retry 1` | Retries a failed message from its privately saved original, keeping its ID. |
| `quit` | Closes the terminal session. |

Use the same `--data-dir` in the dashboard and CLI to view the same log and drafts. A cross-process lock protects writes; overlapping writers receive a busy result before acknowledging a new message. Click **Refresh** to load output from another session. The default log and drafts stay in the rubric-required `data/` directory: `data/posts.json`, `data/report.txt`, and `data/side_note.txt`. These runtime files are untracked and ignored by Git; reference fixtures in `data/` remain tracked. The dashboard listens on localhost, and `--port 8001` selects another port if needed.

### Import a batch

Supply a JSON array of messages. Each record needs a string `message`. Sender, receipt time, and phone-network location are optional metadata. `accuracy_m` is the uncertainty radius in meters around the phone estimate. The incident area comes from the message text.

```json
[
  {
    "time": "2027-01-12 08:40",
    "sender": "555-0142",
    "location": {
      "latitude": 47.6097,
      "longitude": -122.3331,
      "accuracy_m": 800
    },
    "message": "Forty people are trapped at Pine Mall and need rescue and drinking water. The storm tore a hole in the roof."
  }
]
```

The included [sample batch](data/phase2_test.json) contains 52 messages with repeated and single-report incidents, several languages, off-topic texts, and an implausible claim. Batch intake appends to the log, so use a fresh directory for each clean run.

```sh
RUN_DIR="$(mktemp -d)"
python3 main.py data/phase2_test.json --data-dir "$RUN_DIR" --report-language spanish
python3 main.py --data-dir "$RUN_DIR" --privacy-audit
python3 web/server.py --data-dir "$RUN_DIR"
```

### Find the results

| Output | Contents |
| --- | --- |
| `report.txt` | English situation report with incident areas, redacted evidence, message counts, and IDs. |
| `side_note.txt` | Draft side note for authorities with implausible claims and message IDs that need processing or privacy follow-up. |
| `report.<language>.txt` and `report.<language>.html` | A translated draft and its browser view, generated on request. Regenerate the translation when the English report changes. Freshness follows the English content; drafts with flagged English evidence can be retried. The dashboard links to printable HTML. |
| `posts.json` | Private message log with processing results and the original sender, receipt time, and network estimate when supplied. Keep this file local. Failed intake retains `_private_original` here for `retry ID`; this field is excluded from drafts and dashboard data. |

## Build a timeline from archived cases

Run `python3 -m llm.incident_timeline` with Ollama running. This tool reads the [bundled archived cases](data/my_cases/cases.json) and prints a JSON timeline grouped by disaster event, with each event’s reports ordered by their recorded dates.

## Run the checks

Run `python3 -m unittest discover -s tests` for the offline tests. With `llama3.2` running locally, use `RELIEFDESK_LIVE_TEST=1 python3 -m unittest discover -s tests` to include the live missing-details scenarios.

The application bounds each model response wait to 30 seconds and each dashboard action to 90 seconds. Timeouts preserve already-saved intake and release the action lock. Review partial-processing warnings in the side note before relying on category filters or group assignments.

Use `python3 check_scores.py TOOL` for automated scoring. It wraps the unchanged course scorer and requires at least 95% for language (38/40 for the complete fixture), and 100% for the other tools. A below-target or missing score summary fails the check. The original `python3 score.py TOOL` remains available for course use.

Optional extended checks:

```sh
RELIEFDESK_LIVE_TEST=1 python3 -m unittest discover -s tests -v
RELIEFDESK_BROWSER_TEST=1 python3 -m unittest discover -s tests -p test_dashboard_browser.py -v
RELIEFDESK_HTTP_TEST=1 python3 -m unittest discover -s tests -p test_model_timeout_http.py -v
```

The browser check needs Playwright (`python3 -m pip install playwright`) and installed Google Chrome. The HTTP check uses a disposable loopback model stub. The full live fixture checks assert exact membership for both 52-message phases; use fresh temporary directories.

Translations receive deterministic checks for protected details and an independent meaning comparison. Short phrases can be verified with exact bilingual phrase equivalence. Rejected outgoing evidence remains flagged English. These automatic checks do not replace coordinator review.

The archived dataset is based on the [Disaster Response Messages dataset](https://github.com/rmunro/disaster_response_messages).
