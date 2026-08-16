# aw-summarizer

Simple script that turns [ActivityWatch](https://activitywatch.net/) signals into a grounded **work narrative** — not just numbers.

It reads your local ActivityWatch instance, builds a deterministic evidence brief (AFK-filtered, lock-screen noise removed), and asks Anthropic to write a short story of what you worked on. Guardrails in the brief and prompts keep the model from inventing activity in gaps between events.

## How it works

```mermaid
flowchart TD
    AW[ActivityWatch localhost:5600] --> Fetch[summarize.py fetch and filter]
    Fetch --> Brief[Evidence brief timeline gaps totals]
    Brief --> LLM[Anthropic narrative temp 0]
    LLM --> Out[Markdown work narrative]
```

1. Query window activity intersected with not-AFK time.
2. Exclude system lock/idle apps (`loginwindow`, `ScreenSaverEngine`, `LockScreen`).
3. Enrich with web and editor events when available.
4. Emit a compact evidence brief (timeline, gap ledger, coverage).
5. Send the brief to Anthropic with prompts under `prompts/`.
6. Print Markdown. Use `--brief-only` to skip the model and see only the facts.

## Prerequisites

- Python 3.10+
- [ActivityWatch](https://activitywatch.net/) running locally (default `http://localhost:5600`)
- An Anthropic API key

## Setup

```bash
git clone https://github.com/SarkarShubhdeep/aw-summarizer.git
cd aw-summarizer
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# edit .env: set ANTHROPIC_API_KEY and ANTHROPIC_MODEL
```

## Usage

```bash
python summarize.py --last 8h
python summarize.py --from "2026-08-14 09:00" --to "2026-08-14 17:00"
python summarize.py --last 1d --brief-only
```

## Project layout

```
aw-summarizer/
  summarize.py              # fetch → brief → Anthropic → Markdown
  prompts/
    narrative_system.md     # guardrail rules for the model
    narrative_user.tmpl     # wraps the evidence brief
  .env.example              # ANTHROPIC_API_KEY, ANTHROPIC_MODEL
  requirements.txt
  .github/copilot-instructions.md
  .cursor/rules/            # Cursor rules derived from Copilot instructions
```

## Guardrails (why the narrative stays honest)

- Only AFK-filtered, lock-screen-excluded events reach the model.
- Gaps (away / no-data / locked) are listed explicitly as `away`, not as work.
- Prompt rules: use only the brief; do not invent apps or tasks; label Observed vs Likely; say "unclear" when intent is ambiguous; keep it short if coverage is low.
- Anthropic is called with temperature `0`.
- `--brief-only` prints the deterministic brief with no LLM.

## Status

Implemented and working. `summarize.py`, the prompts, and the deterministic
evidence brief are in place; the brief pipeline is verified against a live
ActivityWatch instance. Add your `ANTHROPIC_API_KEY` to `.env` to enable the
narrative step (`--brief-only` works without a key). See the project plan under
`docs/plans/`.

## License

MIT — see [LICENSE](LICENSE).
