#!/usr/bin/env python3
"""Turn local ActivityWatch signals into a grounded Markdown work narrative.

Pipeline: fetch (AFK-filtered, lock-screen excluded) -> deterministic evidence
brief -> Anthropic narrative (temperature 0) -> Markdown.

The script does only light, deterministic prep. The model interprets the brief;
it is never given anything that is not a real, observed fact.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

# --- Configuration -----------------------------------------------------------

AW_HOST = "localhost"
AW_PORT = 5600

# macOS lock/idle/screensaver states can leak in as fake active time because AFK
# does not always mark them away. Hard-exclude them; their time becomes "away".
EXCLUDE_APPS = ["loginwindow", "ScreenSaverEngine", "LockScreen"]

# Buckets we never want to treat as the real primary source.
MOCK_MARKERS = ("mock", "fakedata", "test")

# Light noise/merge tuning for the timeline.
MIN_BLOCK_SECONDS = 10          # drop sub-10s slivers
MERGE_GAP_SECONDS = 60          # merge same-app blocks separated by < this

# Coarse app -> category map (substring match, case-insensitive).
CATEGORY_KEYWORDS = {
    "coding": [
        "code", "cursor", "xcode", "pycharm", "intellij", "webstorm",
        "goland", "rubymine", "phpstorm", "clion", "android studio",
        "sublime", "nvim", "vim", "emacs", "terminal", "iterm", "warp",
        "ghostty", "alacritty", "kitty",
    ],
    "browsing": [
        "chrome", "safari", "firefox", "arc", "brave", "edge", "opera",
        "chromium", "vivaldi", "dia",
    ],
    "comms": [
        "slack", "discord", "mail", "messages", "zoom", "teams", "telegram",
        "whatsapp", "outlook", "spark", "signal", "facetime",
    ],
}

BROWSER_APPS = set(CATEGORY_KEYWORDS["browsing"])
EDITOR_APPS = {"code", "cursor", "vscode"}

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"


# --- Small time helpers ------------------------------------------------------


def parse_duration(text: str) -> timedelta:
    """Parse a compact duration like '8h', '30m', '1d', '2h30m'."""
    matches = re.findall(r"(\d+)\s*([dhms])", text.strip().lower())
    if not matches:
        raise ValueError(f"Could not parse duration: {text!r} (try e.g. 8h, 1d, 90m)")
    unit = {"d": "days", "h": "hours", "m": "minutes", "s": "seconds"}
    kwargs: dict[str, int] = defaultdict(int)
    for value, suffix in matches:
        kwargs[unit[suffix]] += int(value)
    return timedelta(**kwargs)


def parse_local(text: str, tz) -> datetime:
    """Parse a local wall-clock string into a tz-aware datetime."""
    from dateutil import parser as dateparser

    dt = dateparser.parse(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt


def fmt_hms(seconds: float) -> str:
    """Human duration like '1h 20m' or '45m' or '30s'."""
    seconds = int(round(seconds))
    if seconds < 60:
        return f"{seconds}s"
    h, rem = divmod(seconds, 3600)
    m = rem // 60
    if h and m:
        return f"{h}h {m}m"
    if h:
        return f"{h}h"
    return f"{m}m"


def fmt_clock(dt: datetime, tz) -> str:
    return dt.astimezone(tz).strftime("%H:%M")


def overlap_seconds(a0: datetime, a1: datetime, b0: datetime, b1: datetime) -> float:
    lo = max(a0, b0)
    hi = min(a1, b1)
    return max(0.0, (hi - lo).total_seconds())


# --- Normalized event model --------------------------------------------------


@dataclass
class Block:
    start: datetime
    end: datetime
    app: str
    data: dict = field(default_factory=dict)
    urls: list[tuple[str, float]] = field(default_factory=list)
    files: list[tuple[str, float]] = field(default_factory=list)

    @property
    def seconds(self) -> float:
        return (self.end - self.start).total_seconds()


def _to_dt(value) -> datetime:
    if isinstance(value, datetime):
        dt = value
    else:
        from dateutil import parser as dateparser

        dt = dateparser.isoparse(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def normalize_event(ev) -> tuple[datetime, datetime, dict]:
    """Accept an aw-client Event or a raw query dict; return (start, end, data)."""
    if isinstance(ev, dict):
        ts = ev.get("timestamp")
        dur = ev.get("duration", 0) or 0
        data = ev.get("data", {}) or {}
    else:  # aw_core.models.Event
        ts = ev.timestamp
        dur = ev.duration
        data = ev.data or {}
    if isinstance(dur, timedelta):
        dur = dur.total_seconds()
    start = _to_dt(ts)
    return start, start + timedelta(seconds=float(dur)), data


# --- ActivityWatch access ----------------------------------------------------


def build_client():
    try:
        from aw_client import ActivityWatchClient
    except ImportError:
        sys.exit("aw-client is not installed. Run: pip install -r requirements.txt")
    return ActivityWatchClient("aw-summarizer", testing=False)


def pick_bucket(buckets: dict, bucket_type: str, prefer_host: str | None = None):
    """Choose the best non-mock bucket of a type, preferring the primary host."""
    candidates = []
    for bid, info in buckets.items():
        if info.get("type") != bucket_type:
            continue
        if any(m in bid.lower() for m in MOCK_MARKERS):
            continue
        candidates.append((bid, info))
    if not candidates:
        return None
    if prefer_host:
        for bid, info in candidates:
            if info.get("hostname") == prefer_host:
                return bid
    return candidates[0][0]


def collect_buckets(client) -> dict:
    """Resolve the concrete bucket ids we care about."""
    buckets = client.get_buckets()
    window = pick_bucket(buckets, "currentwindow")
    prefer_host = buckets.get(window, {}).get("hostname") if window else None
    afk = pick_bucket(buckets, "afkstatus", prefer_host)
    web = [
        bid
        for bid, info in buckets.items()
        if info.get("type") == "web.tab.current"
        and not any(m in bid.lower() for m in MOCK_MARKERS)
    ]
    vscode = [
        bid
        for bid, info in buckets.items()
        if info.get("type") == "app.editor.activity"
        and not any(m in bid.lower() for m in MOCK_MARKERS)
    ]
    return {"window": window, "afk": afk, "web": web, "vscode": vscode}


def run_active_query(client, window_id: str, afk_id: str, start: datetime, end: datetime):
    """AQL: window ∩ not-afk, with lock-screen apps excluded. Returns dict."""
    excluded = ", ".join(f'"{a}"' for a in EXCLUDE_APPS)
    query = f"""
    afk = flood(query_bucket("{afk_id}"));
    window = flood(query_bucket("{window_id}"));
    not_afk = filter_keyvals(afk, "status", ["not-afk"]);
    active = filter_period_intersect(window, not_afk);
    active = exclude_keyvals(active, "app", [{excluded}]);
    RETURN = {{"active": active, "afk": afk}};
    """
    result = client.query(query, [(start, end)])
    return result[0]


def fetch_enrichment(client, bucket_ids: list[str], start: datetime, end: datetime):
    events = []
    for bid in bucket_ids:
        try:
            events.extend(client.get_events(bid, start=start, end=end, limit=1000))
        except Exception:
            continue
    return events


# --- Brief construction ------------------------------------------------------


def merge_active(raw_events) -> list[Block]:
    """Normalize -> sort -> merge adjacent same-app -> drop sub-10s noise."""
    blocks: list[Block] = []
    for ev in raw_events:
        start, end, data = normalize_event(ev)
        app = data.get("app") or data.get("title") or "unknown"
        blocks.append(Block(start=start, end=end, app=app, data=data))
    blocks.sort(key=lambda b: b.start)

    merged: list[Block] = []
    for b in blocks:
        if (
            merged
            and merged[-1].app == b.app
            and (b.start - merged[-1].end).total_seconds() <= MERGE_GAP_SECONDS
        ):
            merged[-1].end = max(merged[-1].end, b.end)
        else:
            merged.append(Block(start=b.start, end=b.end, app=b.app, data=b.data))

    return [b for b in merged if b.seconds >= MIN_BLOCK_SECONDS]


def enrich_blocks(blocks: list[Block], web_events, vscode_events) -> None:
    """Attach top domains / files to each block by time overlap."""
    web = [normalize_event(e) for e in web_events]
    code = [normalize_event(e) for e in vscode_events]

    for b in blocks:
        app_lc = b.app.lower()
        if any(k in app_lc for k in BROWSER_APPS):
            by_domain: dict[str, float] = defaultdict(float)
            for s, e, data in web:
                ov = overlap_seconds(b.start, b.end, s, e)
                if ov <= 0:
                    continue
                url = data.get("url", "")
                host = urlparse(url).netloc or url
                if host:
                    by_domain[host] += ov
            b.urls = sorted(by_domain.items(), key=lambda kv: kv[1], reverse=True)[:3]
        if any(k in app_lc for k in EDITOR_APPS):
            by_file: dict[str, float] = defaultdict(float)
            for s, e, data in code:
                ov = overlap_seconds(b.start, b.end, s, e)
                if ov <= 0:
                    continue
                label = data.get("project") or data.get("file") or ""
                if label:
                    by_file[Path(label).name or label] += ov
            b.files = sorted(by_file.items(), key=lambda kv: kv[1], reverse=True)[:3]


def build_gap_ledger(blocks, afk_events, start, end) -> list[tuple[datetime, datetime, str]]:
    """Intervals in [start, end] not covered by active blocks -> away / no-data."""
    afk = [normalize_event(e) for e in afk_events]
    gaps = []
    cursor = start
    for b in sorted(blocks, key=lambda b: b.start):
        if b.start > cursor:
            gaps.append((cursor, b.start))
        cursor = max(cursor, b.end)
    if cursor < end:
        gaps.append((cursor, end))

    labeled = []
    for g0, g1 in gaps:
        if (g1 - g0).total_seconds() < MIN_BLOCK_SECONDS:
            continue
        has_afk_data = any(overlap_seconds(g0, g1, s, e) > 0 for s, e, _ in afk)
        labeled.append((g0, g1, "away" if has_afk_data else "no-data"))
    return labeled


def categorize(app: str) -> str:
    app_lc = app.lower()
    for category, keywords in CATEGORY_KEYWORDS.items():
        if any(k in app_lc for k in keywords):
            return category
    return "other"


def format_brief(blocks, gaps, start, end, tz) -> str:
    active_seconds = sum(b.seconds for b in blocks)
    gap_seconds = sum((g1 - g0).total_seconds() for g0, g1, _ in gaps)
    range_seconds = (end - start).total_seconds()
    coverage = (active_seconds / range_seconds * 100) if range_seconds else 0.0

    per_app: dict[str, float] = defaultdict(float)
    per_cat: dict[str, float] = defaultdict(float)
    for b in blocks:
        per_app[b.app] += b.seconds
        per_cat[categorize(b.app)] += b.seconds

    lines = []
    lines.append("# Evidence Brief")
    lines.append("")
    lines.append(
        f"Range (local): {start.astimezone(tz):%Y-%m-%d %H:%M} "
        f"to {end.astimezone(tz):%Y-%m-%d %H:%M} ({tz})"
    )
    lines.append(
        f"Range (UTC): {start.astimezone(timezone.utc):%Y-%m-%d %H:%M} "
        f"to {end.astimezone(timezone.utc):%Y-%m-%d %H:%M}"
    )
    lines.append(
        f"Coverage: {coverage:.0f}% "
        f"(active {fmt_hms(active_seconds)} of {fmt_hms(range_seconds)}; "
        f"away/unknown {fmt_hms(gap_seconds)})"
    )
    lines.append("")

    lines.append("## Timeline (observed active blocks)")
    if blocks:
        for b in sorted(blocks, key=lambda b: b.start):
            detail = ""
            if b.urls:
                detail = " | " + ", ".join(f"{d} ({fmt_hms(s)})" for d, s in b.urls)
            elif b.files:
                detail = " | " + ", ".join(f"{f} ({fmt_hms(s)})" for f, s in b.files)
            title = b.data.get("title", "")
            title = f' "{title}"' if title and not detail else ""
            lines.append(
                f"- {fmt_clock(b.start, tz)}–{fmt_clock(b.end, tz)} "
                f"({fmt_hms(b.seconds)}) {b.app}{title}{detail}"
            )
    else:
        lines.append("- (none)")
    lines.append("")

    lines.append("## Gap ledger (away / unknown — NOT work)")
    if gaps:
        for g0, g1, label in gaps:
            lines.append(
                f"- {fmt_clock(g0, tz)}–{fmt_clock(g1, tz)} "
                f"({fmt_hms((g1 - g0).total_seconds())}) {label}"
            )
    else:
        lines.append("- (none)")
    lines.append("")

    lines.append("## Totals by app")
    if per_app:
        for app, secs in sorted(per_app.items(), key=lambda kv: kv[1], reverse=True):
            lines.append(f"- {app}: {fmt_hms(secs)}")
    else:
        lines.append("- (none)")
    lines.append("")

    lines.append("## Totals by category")
    for cat in ("coding", "browsing", "comms", "other"):
        if per_cat.get(cat):
            lines.append(f"- {cat}: {fmt_hms(per_cat[cat])}")
    lines.append("")

    return "\n".join(lines)


# --- Narrative (Anthropic) ---------------------------------------------------


def load_prompt(name: str) -> str:
    return (PROMPTS_DIR / name).read_text(encoding="utf-8")


def narrate(brief: str, model: str, api_key: str) -> str:
    try:
        from anthropic import Anthropic
    except ImportError:
        sys.exit("anthropic is not installed. Run: pip install -r requirements.txt")

    system_prompt = load_prompt("narrative_system.md")
    user_prompt = load_prompt("narrative_user.tmpl").replace("{brief}", brief)

    client = Anthropic(api_key=api_key)
    message = client.messages.create(
        model=model,
        max_tokens=2000,
        temperature=0,
        system=system_prompt,
        messages=[{"role": "user", "content": user_prompt}],
    )
    return "".join(b.text for b in message.content if getattr(b, "type", "") == "text").strip()


def sanity_check(narrative: str, brief: str) -> list[str]:
    """Warn (only) if the narrative cites a domain not present in the brief."""
    domain_re = re.compile(r"\b([a-z0-9-]+(?:\.[a-z0-9-]+)+)\b", re.IGNORECASE)
    known = {m.lower() for m in domain_re.findall(brief)}
    warnings = []
    for token in domain_re.findall(narrative):
        tl = token.lower()
        if tl.endswith((".md", ".py", ".txt", ".tmpl", ".json")):
            continue  # file names, not domains
        if tl not in known:
            warnings.append(token)
    seen = []
    for w in warnings:
        if w not in seen:
            seen.append(w)
    return seen


# --- Main --------------------------------------------------------------------


def parse_args(argv=None):
    p = argparse.ArgumentParser(
        description="Summarize ActivityWatch activity into a grounded work narrative."
    )
    when = p.add_mutually_exclusive_group()
    when.add_argument("--last", metavar="DUR", help="Relative window, e.g. 8h, 1d, 90m")
    p.add_argument("--from", dest="start", metavar="TIME", help='Start, e.g. "2026-08-14 09:00"')
    p.add_argument("--to", dest="end", metavar="TIME", help='End, e.g. "2026-08-14 17:00"')
    p.add_argument("--brief-only", action="store_true", help="Print the deterministic brief; skip the model")
    p.add_argument("--out", metavar="FILE", help="Also write the output Markdown to this file")
    p.add_argument("--model", help="Override ANTHROPIC_MODEL from .env")
    return p.parse_args(argv)


def resolve_range(args, tz) -> tuple[datetime, datetime]:
    now = datetime.now(tz)
    if args.start or args.end:
        if not (args.start and args.end):
            sys.exit("Provide both --from and --to, or use --last.")
        return parse_local(args.start, tz), parse_local(args.end, tz)
    last = args.last or "8h"
    return now - parse_duration(last), now


def main(argv=None) -> int:
    args = parse_args(argv)

    try:
        from tzlocal import get_localzone

        tz = get_localzone()
    except Exception:
        tz = timezone.utc

    start, end = resolve_range(args, tz)
    if end <= start:
        sys.exit("End time must be after start time.")

    client = build_client()
    try:
        ids = collect_buckets(client)
    except Exception as exc:
        sys.exit(f"Could not reach ActivityWatch at {AW_HOST}:{AW_PORT} ({exc}).")

    if not ids["window"] or not ids["afk"]:
        sys.exit("Missing window or AFK bucket — is ActivityWatch running with its watchers?")

    data = run_active_query(client, ids["window"], ids["afk"], start, end)
    blocks = merge_active(data.get("active", []))
    enrich_blocks(
        blocks,
        fetch_enrichment(client, ids["web"], start, end),
        fetch_enrichment(client, ids["vscode"], start, end),
    )
    gaps = build_gap_ledger(blocks, data.get("afk", []), start, end)
    brief = format_brief(blocks, gaps, start, end, tz)

    if args.brief_only:
        output = brief
    else:
        from dotenv import load_dotenv

        load_dotenv()
        api_key = os.getenv("ANTHROPIC_API_KEY")
        model = args.model or os.getenv("ANTHROPIC_MODEL")
        if not api_key or not model:
            sys.exit(
                "Set ANTHROPIC_API_KEY and ANTHROPIC_MODEL in .env "
                "(or pass --model), or use --brief-only."
            )
        narrative = narrate(brief, model, api_key)
        for domain in sanity_check(narrative, brief):
            print(f"[warn] narrative cites '{domain}' which is not in the brief", file=sys.stderr)
        output = narrative

    print(output)
    if args.out:
        Path(args.out).write_text(output + "\n", encoding="utf-8")
        print(f"\n[saved] {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
