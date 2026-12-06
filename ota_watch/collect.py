"""Keep data/documents.csv: every OT document seen in FPDS, with the date we
first saw it.

"Newly public" is decided by our own record of what FPDS showed before, not
by signing date: Defense OT documents appear about 90 days after signing,
other agencies' within days, so each run re-reads every document signed in
the last LOOKBACK_DAYS and adds the ones not seen before with first_seen =
the run's UTC time (ISO, seconds). Documents already stored keep their first_seen; their other
fields are refreshed (FPDS records get corrected).

A document signed more than LOOKBACK_DAYS before it first appears in FPDS is
missed. Some are entered long after signing, beyond the 90-day DoD delay: on
2026-10-19..21 FPDS gained documents signed as early as 2026-01-20 (an Army
$14.85M funding action entered 9 months late). 400 days covers that; a full
400-day read is about 7,500 documents, ~12 minutes.

Checked against FPDS's own count (2026-12-05): a 200 reply with no entries used to read as a quiet window. Each
7-day window's rows must equal the count FPDS gives for it (hf.feed_count, a separate request after the read; one
re-read if they differ, since a document can land mid-run), and a window FPDS says is empty must hold no document we
already stored for it. A mismatch raises CountMismatch and the run fails before anything is saved. Every run that
passes is logged in data/collections.csv, which the digest reads: it holds the week if a day of its window has no
logged collection (digest.py, coverage_problems).

Usage:
  uv run python -m ota_watch.collect                 # daily
  uv run python -m ota_watch.collect --since 2025-10-01 --first-seen baseline
      # one-off backfill; first_seen 'baseline' marks documents that were
      # already public before this project started
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import logging
from pathlib import Path

from . import fpds

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "data" / "documents.csv"
LOOKBACK_DAYS = 400
COLUMNS = ["first_seen"] + fpds.FIELDS
LOG = ROOT / "data" / "collections.csv"
LOG_COLUMNS = ["finished_at", "since", "until", "fetched", "expected", "new", "stored"]

log = logging.getLogger(__name__)


def load(path: Path = DOCS) -> dict[str, dict]:
    if not path.exists():
        return {}
    with path.open(newline="", encoding="utf-8") as f:
        return {r["key"]: r for r in csv.DictReader(f)}


def save(docs: dict[str, dict], path: Path = DOCS) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = sorted(docs.values(), key=lambda r: (r.get("signed") or "", r["key"]))
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({c: "" if r.get(c) is None else r.get(c) for c in COLUMNS})
    tmp.replace(path)


def merge(docs: dict[str, dict], fetched: list[dict], first_seen: str) -> dict:
    """Add unseen documents (first_seen given), refresh the rest. Returns counts."""
    new = refreshed = 0
    for r in fetched:
        old = docs.get(r["key"])
        if old is None:
            docs[r["key"]] = {"first_seen": first_seen, **r}
            new += 1
        else:
            docs[r["key"]] = {"first_seen": old["first_seen"], **r}
            refreshed += 1
    return {"fetched": len(fetched), "new": new, "refreshed": refreshed}


class CountMismatch(RuntimeError):
    """What we read for a window is not what FPDS says the window holds."""


def read_window(start: dt.date, end: dt.date, docs: dict[str, dict], session=None, count=None) -> tuple[list[dict], int]:
    """(rows, FPDS's count) for one window. Raises CountMismatch when they differ after one re-read, or when FPDS
    says the window is empty but documents we stored are signed in it (documents are not withdrawn, so an empty
    answer for a window we already have rows for is a bad answer). `count` is hf.feed_count (tests pass a fake)."""
    if count is None:
        from .hf import feed_count as count   # hf imports this module, so not at the top
    stored = sum(1 for r in docs.values() if start.isoformat() <= (r.get("signed") or "") <= end.isoformat())
    for attempt in (1, 2):
        got = fpds.fetch_window(start, end, session)
        expected = count(start, end, session)
        if len(got) == expected and not (expected == 0 and stored):
            return got, expected
        log.warning("FPDS window %s..%s: read %d, FPDS counts %d (attempt %d)", start, end, len(got), expected, attempt)
    raise CountMismatch(f"FPDS OT documents signed {start}..{end}: read {len(got)}, FPDS's own count is {expected}"
                        + (f", and {stored} stored documents are signed in that window" if expected == 0 and stored else ""))


def fetch_checked(start: dt.date, end: dt.date, docs: dict[str, dict], days: int = 7, session=None, count=None
                  ) -> tuple[list[dict], int]:
    """fpds.fetch_range with read_window's check on every window: (rows, FPDS's total count over the windows)."""
    import requests
    s = session or requests.Session()
    out, total, d = [], 0, start
    while d <= end:
        e = min(d + dt.timedelta(days=days - 1), end)
        got, expected = read_window(d, e, docs, s, count)
        log.info("FPDS OT documents signed %s..%s: %d (FPDS count %d)", d, e, len(got), expected)
        out += got
        total += expected
        d = e + dt.timedelta(days=1)
    return out, total


def log_run(row: dict, path: Path | None = None) -> None:
    """Append one passed collection run to data/collections.csv."""
    path = path or LOG
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=LOG_COLUMNS)
        if new:
            w.writeheader()
        w.writerow({c: row[c] for c in LOG_COLUMNS})


def coverage_problems(after: str, cutoff: str, path: Path | None = None) -> list[str]:
    """Why a weekly window (first_seen after `after`, up to `cutoff`, UTC timestamps) may be missing documents: a day
    after the window's first day, through the cutoff's day, with no passed collection run in data/collections.csv.
    Days before the log's first entry are not asked for (the log starts when this check did). A missed day is
    caught up by the next run's 400-day read, so this holds the issue rather than losing anything."""
    path = path or LOG
    if not path.exists():
        return ["data/collections.csv does not exist: no collection run is logged"]
    with path.open(newline="", encoding="utf-8") as f:
        ran = {r["finished_at"][:10] for r in csv.DictReader(f)}
    if not ran:
        return ["data/collections.csv has no collection runs"]
    first = dt.date.fromisoformat(min(ran))
    day, last = dt.date.fromisoformat(after[:10]) + dt.timedelta(days=1), dt.date.fromisoformat(cutoff[:10])
    missing = []
    while day <= last:
        if day >= first and day.isoformat() not in ran:
            missing.append(day.isoformat())
        day += dt.timedelta(days=1)
    return [f"no passed collection run on {', '.join(missing)} (data/collections.csv); the collect step failed or never ran"] if missing else []


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="ota_watch.collect")
    p.add_argument("--since", help="signed on or after (default: today minus LOOKBACK_DAYS)")
    p.add_argument("--until", help="signed on or before (default: today)")
    p.add_argument("--first-seen", help="value for first_seen of new documents (default: now, UTC)")
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    today = dt.datetime.now(dt.timezone.utc).date()
    since = dt.date.fromisoformat(a.since) if a.since else today - dt.timedelta(days=LOOKBACK_DAYS)
    until = dt.date.fromisoformat(a.until) if a.until else today
    docs = load(DOCS)
    fetched, expected = fetch_checked(since, until, docs)   # raises CountMismatch: the run fails, nothing is saved
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()
    out = merge(docs, fetched, a.first_seen or now)
    save(docs, DOCS)
    out.update(window=[since.isoformat(), until.isoformat()], stored=len(docs), fpds_count=expected)
    log_run({"finished_at": now, "since": since, "until": until, "fetched": out["fetched"], "expected": expected,
             "new": out["new"], "stored": len(docs)})
    print(json.dumps(out))


if __name__ == "__main__":
    main()
