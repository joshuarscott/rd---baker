# ReliefDesk web dashboard

Copy the `web/` folder into the team repository root, beside `main.py` and `llm/`.

## Run the demo

```sh
python web/server.py --demo
```

Open http://127.0.0.1:8000. Expand Riverside Community Center for the timeline and sample missing-details check. Select Spanish in the situation report, or open Privacy audit. The demo uses sample data and does not need Ollama.

## Run with the team pipeline

```sh
python -m pip install -r requirements.txt
ollama pull llama3.2
python web/server.py
```

Keep Ollama running for message intake, translations, and missing-details checks. Open **Log a message** to run the same Python pipeline as the CLI. To load the team test file into a clean directory instead:

```sh
python main.py data/phase2_test.json --data-dir demo-run
python web/server.py --data-dir demo-run
```

Run those commands from the repository root. Use the same data directory in the CLI and web dashboard, and click **Refresh** after a CLI run. Finish CLI writes before starting a web write against the same directory. Use `--port 8001` if port 8000 is in use.

## How the dashboard connects

- **Intake** calls the team's message-processing pipeline and refreshes the incident list, situation report, and review note.
- **Timeline** uses the pipeline's duplicate links and receipt times. It displays redacted text only for messages with a completed privacy audit. Sender and phone-network coordinates stay in the private log.
- **Missing details** calls the team's request check for an eligible message in an incident timeline.
- **Report language** displays saved drafts and calls the team's translation function for a new French, Spanish, Haitian Creole, or Urdu draft. After the English report changes, generate the translation again.
- **Privacy audit** displays the team's aggregate counts and warnings.

The dashboard binds to localhost. The existing browser and terminal workflows use the same files under the selected data directory.
