---
name: AW Activity Summarizer
overview: A single Python script that pulls ActivityWatch data over a time range, deterministically filters it (AFK + loginwindow removed) into a compact evidence brief, and lets Anthropic write the work narrative. Guardrails live mainly in the brief and prompt so the LLM cannot invent activity in the gaps. Anthropic key and model come from a .env file.
todos:
    - id: scaffold
      content: Create requirements.txt, .env.example, and prompts/ files (README already done).
      status: completed
    - id: fetch-brief
      content: In summarize.py, fetch AW data via AQL (AFK + loginwindow excluded), enrich with web/vscode, and build a compact evidence brief (timeline + gap ledger + totals + coverage).
      status: completed
    - id: narrate
      content: In summarize.py, load .env, send system+user prompts and the brief to Anthropic (temp=0), and print/save the Markdown narrative.
      status: completed
    - id: guardrails-run
      content: Harden the prompt (gaps=away, no fabrication, "insufficient data"), add a light sanity check, and verify end-to-end against the live AW instance.
      status: completed
isProject: false
---

## AW Activity Summarizer — Plan (simple)

### Checklist

#### Done
- [x] Use [SarkarShubhdeep/aw-summarizer](https://github.com/SarkarShubhdeep/aw-summarizer) as git origin and pull contents locally
- [x] Rewrite [README.md](../../README.md) for this project
- [x] Create Cursor rules from `.github/copilot-instructions.md` under `.cursor/rules/`
- [x] Move / keep this plan under [docs/plans/](.)

#### Scaffold
- [x] Add `requirements.txt` (`aw-client`, `requests`, `python-dateutil`, `tzlocal`, `python-dotenv`, `anthropic`)
- [x] Add `.env.example` with `ANTHROPIC_API_KEY` and `ANTHROPIC_MODEL`
- [x] Add `prompts/narrative_system.md` (guardrail rules: brief-only, gaps=away, Observed vs Likely, insufficient data)
- [x] Add `prompts/narrative_user.tmpl` (wraps the evidence brief for the user message)

#### `summarize.py` — fetch and evidence brief
- [x] Parse time range args (`--last`, `--from` / `--to`, `--brief-only`)
- [x] Connect to ActivityWatch at `http://localhost:5600` via `aw-client`
- [x] Run AQL active-desktop query (window ∩ not-afk)
- [x] Exclude lock/idle apps (`loginwindow`, `ScreenSaverEngine`, `LockScreen`) and count that time as away
- [x] Prefer primary host; skip mock buckets
- [x] Enrich active blocks with overlapping web / vscode events
- [x] Merge adjacent same-app events; drop sub-~10s noise
- [x] Build gap ledger (range minus active → `away` / `no-data`)
- [x] Compute coverage % and per-app / category totals
- [x] Emit compact evidence brief (timeline + gaps + totals + coverage)
- [x] Verify with `--brief-only` against the live AW instance

#### `summarize.py` — Anthropic narrative
- [x] Load `.env` (`ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL`) via `python-dotenv`
- [x] Call Anthropic with system + user prompts, temperature `0`
- [x] Print Markdown narrative (optionally save to a file)
- [x] Light sanity check: warn if narrative names apps/domains absent from the brief

#### Verify and ship
- [ ] End-to-end run (`--last 8h`) against live ActivityWatch + Anthropic _(brief path verified live; Anthropic call needs an API key in `.env`)_
- [x] Confirm gaps are labeled away/unknown and not narrated as work
- [ ] Commit and push (only after explicit approval)

### Goal

A single Python script (`summarize.py`) that takes a time range, reads your local ActivityWatch instance, and prints a Markdown **work narrative** (not just numbers). Guardrails keep the LLM from hallucinating activity in the gaps between event signals.

### Shape (kept intentionally simple)

- One script does everything: fetch -> build brief -> narrate -> print Markdown.
- The script does the light, deterministic prep (fetch + AFK/loginwindow filtering + a compact brief). **The LLM (Anthropic) does the heavy lifting of deducing the narrative** from that brief.
- No packaged/dedicated CLI: just run `python summarize.py` with a couple of simple arguments for the time range.
- Anthropic API key + model live in `.env`.

### File structure

```
AW-summarizer/
  .env.example          # ANTHROPIC_API_KEY, ANTHROPIC_MODEL
  requirements.txt
  README.md
  summarize.py          # the whole thing: fetch -> brief -> Anthropic -> Markdown
  prompts/
    narrative_system.md # guardrail rules for the model
    narrative_user.tmpl # wraps the brief for the model
```

### How to run

```
python summarize.py --last 8h
python summarize.py --from "2026-08-14 09:00" --to "2026-08-14 17:00"
python summarize.py --last 1d --brief-only   # skip the LLM, just print the facts
```

Simple arguments only (basic argparse inside the one script) — not an installable CLI.

### Data source

Talk to the AW REST API at `http://localhost:5600/api/0` (gives the AQL query engine). Use the official `aw-client` Python lib.

- Canonical "active desktop" query (window events intersected with not-afk), then drop lock-screen/idle noise:

```
window = flood(query_bucket(find_bucket("aw-watcher-window_")));
afk    = flood(query_bucket(find_bucket("aw-watcher-afk_")));
not_afk = filter_keyvals(afk, "status", ["not-afk"]);
active = filter_period_intersect(window, not_afk);
active = exclude_keyvals(active, "app", ["loginwindow", "ScreenSaverEngine", "LockScreen"]);
```

- **System-app exclusion (`loginwindow` et al.):** on macOS, `loginwindow` is the lock screen / screensaver / idle-timeout / shutdown state, and AFK does not always mark it as away, so it can leak in as fake active time. It is hard-excluded and its time is counted as `away`. The list is a constant near the top of the script (easy to edit).
- Web (`aw-watcher-web-*`) and editor (`aw-watcher-vscode_*`) events are pulled and time-intersected onto the active window blocks to add URLs/files.
- Default to the primary host (`Shubhdeeps-MacBook-Pro.local`) and skip mock buckets.

### The evidence brief (what the LLM sees)

A compact, faithful summary built deterministically so the model has only real facts to work from:

- Range (local + UTC) and **coverage %** = active_time / range_duration.
- A **timeline** of merged activity blocks: `start, end, duration, app, top titles/urls/files`.
- A **gap ledger**: every AFK / no-data / locked interval with its duration, explicitly labeled `away`.
- Totals: time per app and simple category buckets (coding, browsing, comms, other).

Merging is light (combine adjacent same-app events, drop sub-10s noise) — just enough to keep the brief compact. Deep interpretation is the model's job, not the script's.

### Guardrails (kept lean, mostly in the brief + prompt)

1. **Only real data reaches the model:** the brief is built from AFK-filtered, loginwindow-excluded events. Gaps are already removed from "active" time.
2. **Gaps are explicit facts:** the gap ledger lists away/no-data intervals so the model treats them as "away/unknown," never as work.
3. **Prompt rules (`narrative_system.md`):** use only the brief; do not invent apps/tasks not present; label `Observed` vs `Likely`; say "unclear" when intent is ambiguous; if coverage is low, say "insufficient data" and keep it short.
4. **Determinism:** call Anthropic with temperature 0.
5. **Light sanity check:** after generation, a small inline check flags if the narrative names an app/domain absent from the brief (warning only). No heavy validation module.
6. **`--brief-only` mode:** print the deterministic brief with no LLM at all — the ultimate ground-truth fallback.

### Anthropic call

- Load `.env` with `python-dotenv`; read `ANTHROPIC_API_KEY` and `ANTHROPIC_MODEL`.
- Send `narrative_system.md` as the system prompt and `narrative_user.tmpl` (brief injected) as the user message; temperature 0; print the returned Markdown (and optionally save to a file).

### Dependencies

`aw-client`, `requests`, `python-dateutil`, `tzlocal`, `python-dotenv`, `anthropic`.

### Build order

Follow the **Checklist** above top to bottom: scaffold → fetch/brief → narrate → verify/ship.
