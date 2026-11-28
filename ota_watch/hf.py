"""Every OT document FPDS has ever made public, on Hugging Face.

data/documents.csv (the weekly site's table) only covers documents signed in
the last collect.LOOKBACK_DAYS. The Hugging Face dataset (config.HF_REPO_ID) holds
all of them.

Two commands:

  uv run python -m ota_watch.hf backfill DIR
      Read every OT document from FPDS, one calendar year at a time, into
      DIR/<year>.jsonl. A finished year is skipped on a rerun, so an
      interrupted backfill resumes. Each year also records FPDS's own count
      for that year (DIR/<year>.count.json) to reconcile against.

  uv run python -m ota_watch.hf publish [--history DIR]
      Build the full table and upload it with its dataset card. The table is
      the one already on Hugging Face (or DIR's backfill, if given) with
      data/documents.csv laid over it: a document in documents.csv replaces
      the older copy, and keeps its first_seen. Documents only in the history
      get first_seen = "baseline" (public before this project started).
      Run daily after collect; needs HF_TOKEN.

A document signed before that window is not re-read daily, so an FPDS
correction to one reaches the dataset only when the backfill is rerun.
"""

from __future__ import annotations

import argparse
import collections
import csv
import datetime as dt
import io
import json
import logging
import os
import re
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import requests

from . import collect, fpds
from .config import HF_REPO_ID, PROJECT_URL, SITE_HOST, SITE_URL
from .settings import CONFIG

REPO_ID = HF_REPO_ID
PARQUET = "data/ot_documents.parquet"
CSV = "data/ot_documents.csv"
MONEY = {"obligated", "total_obligated_raw", "total_all_options_raw"}
COLUMNS = collect.COLUMNS

log = logging.getLogger(__name__)

TRANSIENT_STATUS = {408, 429, 500, 502, 503, 504}


def _transient(e: Exception) -> bool:
    """A rate limit, a server error, or a dropped connection: worth another try."""
    status = getattr(getattr(e, "response", None), "status_code", None)
    if status is not None:
        return status in TRANSIENT_STATUS
    # httpx (what huggingface_hub uses) raises TransportError subclasses for timeouts and
    # dropped connections; requests raises ConnectionError / Timeout.
    return isinstance(e, (ConnectionError, TimeoutError)) or any(
        c.__name__ in ("TransportError", "ConnectionError", "Timeout") for c in type(e).__mro__)


def hf_retry(fn, *args, tries: int = 4, wait: float = 10, **kwargs):
    """fn(*args, **kwargs), tried up to `tries` times on transient errors, waiting
    wait, 2*wait, 4*wait seconds between tries. Any other error, or the last one, is raised.
    huggingface_hub retries its uploads but not the final commit call itself."""
    for attempt in range(tries):
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            if attempt == tries - 1 or not _transient(e):
                raise
            log.warning("Hugging Face: %s (try %d of %d); retrying", e, attempt + 1, tries)
            time.sleep(wait * 2 ** attempt)
    raise AssertionError("unreachable")


def feed_count(start: dt.date, end: dt.date, session=None) -> int:
    """FPDS's own count of OT documents signed start..end: the offset of the
    feed's last page plus the entries on it."""
    q = f'AWARD_TYPE:"OTHER TRANSACTION" SIGNED_DATE:[{start:%Y/%m/%d},{end:%Y/%m/%d}]'
    root = ET.fromstring(fpds._get({"FEEDNAME": "PUBLIC", "q": q, "start": 0}, session))
    last = [l.get("href") for l in root.findall("a:link", fpds.NS) if l.get("rel") == "last"]
    if not last:
        return len(root.findall("a:entry", fpds.NS))
    offset = int(re.search(r"start=(\d+)", last[0]).group(1))
    root = ET.fromstring(fpds._get({"FEEDNAME": "PUBLIC", "q": q, "start": offset}, session))
    return offset + len(root.findall("a:entry", fpds.NS))


def backfill(out: Path, until: dt.date | None = None) -> None:
    out.mkdir(parents=True, exist_ok=True)
    until = until or dt.datetime.now(dt.timezone.utc).date()
    s = requests.Session()
    first = until.year
    while feed_count(dt.date(1900, 1, 1), dt.date(first - 1, 12, 31), s):
        first -= 1
    log.info("earliest year with an OT document: %d", first)
    for year in range(first, until.year + 1):
        path = out / f"{year}.jsonl"
        if path.exists():
            continue
        start, end = dt.date(year, 1, 1), min(dt.date(year, 12, 31), until)
        expected = feed_count(start, end, s)
        rows = fpds.fetch_range(start, end, session=s)
        after = feed_count(start, end, s)
        tmp = path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r) + "\n")
        (out / f"{year}.count.json").write_text(json.dumps(
            {"year": year, "feed_count_before": expected, "feed_count_after": after,
             "fetched": len(rows), "distinct_keys": len({r["key"] for r in rows}),
             "read_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}))
        tmp.replace(path)
        log.info("%d: fetched %d, FPDS count %d before / %d after", year, len(rows), expected, after)


def load_history(d: Path) -> list[dict]:
    rows = []
    for p in sorted(d.glob("*.jsonl")):
        with p.open(encoding="utf-8") as f:
            rows += [json.loads(line) for line in f]
    return rows


def _norm(r: dict) -> dict:
    out = {}
    for c in COLUMNS:
        v = r.get(c)
        if v is None or v == "":
            out[c] = None
        elif c in MONEY:
            out[c] = float(v)
        else:
            out[c] = str(v)
    return out


def merge(base: list[dict], docs: dict[str, dict]) -> tuple[list[dict], dict]:
    """base (history or the current dataset) with documents.csv laid over it."""
    table, dupes = {}, 0
    for r in base:
        if r["key"] in table:
            dupes += 1
        table[r["key"]] = {**_norm(r), "first_seen": r.get("first_seen") or "baseline"}
    replaced = sum(k in table for k in docs)
    for k, r in docs.items():
        table[k] = _norm(r)
    rows = sorted(table.values(), key=lambda r: (r["signed"] or "", r["key"]))
    return rows, {"base_rows": len(base), "base_duplicate_keys": dupes,
                  "documents_csv_rows": len(docs), "replaced_from_documents_csv": replaced,
                  "added_from_documents_csv": len(docs) - replaced, "total": len(rows)}


def fiscal_year(signed: str | None) -> str:
    if not signed:
        return "no signed date"
    d = dt.date.fromisoformat(signed)
    return str(d.year + 1 if d.month >= 10 else d.year)


def _money_b(x: float) -> str:
    return f"{'-' if x < 0 else ''}${abs(x) / 1e9:,.1f}B"


def stats(rows: list[dict]) -> dict:
    """Every figure the dataset card states, computed from the table."""
    years = collections.defaultdict(collections.Counter)
    for r in rows:
        y = years[fiscal_year(r["signed"])]
        y["documents"] += 1
        y["dod"] += r["department"] == "DEPT OF DEFENSE"
        y["dhs"] += r["department"] == "HOMELAND SECURITY, DEPARTMENT OF"
        y["consortium"] += bool(r["consortium"])
        y["production"] += r["agreement_type"] == "PRODUCTION"
    filled = lambda f: min((fy for fy, c in years.items() if c[f] and fy[0].isdigit()), default=None)  # noqa: E731
    total = sum(r["obligated"] or 0 for r in rows)
    on_idv = sum(r["obligated"] or 0 for r in rows if r["kind"] == "OtherTransactionIDV")
    neg = [r["obligated"] for r in rows if (r["obligated"] or 0) < 0]
    late = [r for r in rows if r["signed"] and r["created"]
            and (dt.date.fromisoformat(r["created"][:10]) - dt.date.fromisoformat(r["signed"])).days > 365]
    recon = [r for r in rows if re.search(r"RECONSTRUCT", r["description"] or "", re.I)]
    names = collections.defaultdict(set)
    for r in rows:
        if r["uei"]:
            names[r["uei"]].add(r["vendor"])
    mods = collections.defaultdict(set)
    for r in rows:
        if r["kind"] == "OtherTransactionAward":
            mods[(r["agency_id"], r["piid"], r["parent_piid"])].add(r["mod"])
    return {
        "years": dict(sorted(years.items())),
        "top_vendors": collections.Counter(r["vendor"] for r in rows).most_common(5),
        "first_fy_consortium": filled("consortium"), "first_fy_production": filled("production"),
        "obligated": total, "obligated_on_idv": on_idv,
        "deobligations": len(neg), "deobligated": sum(neg),
        "entered_over_a_year_late": len(late), "reconstructions": len(recon),
        "reconstructed_obligated": sum(r["obligated"] or 0 for r in recon),
        "ueis_with_several_names": sum(len(v) > 1 for v in names.values()),
        "awards_without_base": sum("0" not in m for m in mods.values()), "awards": len(mods),
        "departments": collections.Counter(r["department"] for r in rows).most_common(),
        **_idv_overlap(rows),
        "dod_days_to_public": _quantiles([
            (dt.date.fromisoformat(r["first_seen"][:10]) - dt.date.fromisoformat(r["signed"])).days
            for r in rows if r["department"] == "DEPT OF DEFENSE" and r["signed"]
            and r["first_seen"] not in (None, "", "baseline")]),
    }


def _idv_overlap(rows: list[dict]) -> dict:
    """How much money could be reported both on an OT IDV and on its orders.

    The bound: per IDV, the smaller of the money on the IDV's own documents
    and the money on its orders' documents. Also: how much of the money on
    IDVs that have orders was obligated before the IDV's first order."""
    idv, orders, first = collections.defaultdict(float), collections.defaultdict(float), {}
    idv_actions = collections.defaultdict(list)
    for r in rows:
        if r["kind"] == "OtherTransactionIDV":
            k = (r["agency_id"], r["piid"])
            idv[k] += r["obligated"] or 0
            idv_actions[k].append(r)
        elif r["action_type"] == "OTHER TRANSACTION ORDER":
            k = (r["parent_agency_id"], r["parent_piid"])
            orders[k] += r["obligated"] or 0
            if r["signed"] and (k not in first or r["signed"] < first[k]):
                first[k] = r["signed"]
    with_orders = [k for k in idv if k in orders]
    before = sum(r["obligated"] or 0 for k in with_orders for r in idv_actions[k]
                 if k in first and r["signed"] and r["signed"] < first[k])
    return {"idvs": len(idv), "idvs_with_orders": len(with_orders),
            "on_idvs_with_orders": sum(idv[k] for k in with_orders),
            "on_idvs_with_orders_before_first_order": before,
            "overlap_bound": sum(max(min(idv[k], orders[k]), 0) for k in with_orders)}


def _quantiles(xs: list[int]) -> dict | None:
    """n, 10th, 50th and 90th percentile (nearest rank) of xs, or None if empty."""
    if not xs:
        return None
    xs = sorted(xs)
    at = lambda q: xs[min(len(xs) - 1, int(q * len(xs)))]  # noqa: E731
    return {"n": len(xs), "p10": at(0.1), "p50": at(0.5), "p90": at(0.9)}


def card(rows: list[dict], built: str, dictionary: str = "") -> str:
    """The dataset card. `dictionary` is the data dictionary section from ota_watch/data_docs.py."""
    st = stats(rows)
    kinds = collections.Counter(r["kind"] for r in rows)
    newest = max((r["signed"] for r in rows if r["signed"]), default="")
    oldest = min((r["signed"] for r in rows if r["signed"]), default="")
    pct = lambda n, d: f"{100 * n / d:.0f}%" if d else ""  # noqa: E731
    fy_rows = "\n".join(
        f"| {fy} | {c['documents']:,} | {pct(c['dod'], c['documents'])} | {pct(c['dhs'], c['documents'])} "
        f"| {c['consortium']:,} | {c['production']:,} |" for fy, c in st["years"].items())
    vendors = "; ".join(f"{v} ({n:,})" for v, n in st["top_vendors"])
    depts = "; ".join(f"{d} ({n:,})" for d, n in st["departments"])
    q = st["dod_days_to_public"]
    delay = ("" if q is None else
             f" Of the {q['n']:,} Defense documents ota-watch has watched appear, the median appeared {q['p50']} "
             f"days after signing (10th-90th percentile {q['p10']}-{q['p90']}).")
    return f"""---
license: other
pretty_name: {CONFIG["text"]["name"]} - every federal Other Transaction record in FPDS
tags: [government, procurement, other-transactions, fpds, defense]
configs:
- config_name: default
  data_files: {PARQUET}
---

# Federal Other Transaction (OT) records from FPDS

Every Other Transaction document FPDS's public ATOM feed returns for the query
`AWARD_TYPE:"OTHER TRANSACTION"`: {len(rows):,} documents, signed {oldest} to {newest}.
Built {built} by [ota-watch]({PROJECT_URL}), which also runs the weekly
site [{SITE_HOST}]({SITE_URL}). Every count and dollar figure on
this page is computed from the table when it is built.

OTs are agreements made outside the Federal Acquisition Regulation for prototypes and follow-on
production. They are reported to FPDS but not to USAspending.

## Files

* `{PARQUET}`: the table. ID columns (`piid`, `agency_id`, `mod`, `uei`, `psc`, ...) are text.
* `{CSV}`: the same table as CSV. Spreadsheet programs strip leading zeros from ID columns
  and may turn some into numbers; open it as text, or use the Parquet file.

One row per FPDS document. Each document is one action: a base award or a modification. `kind` is
`OtherTransactionAward` (an agreement, or an order under an OT IDV) or `OtherTransactionIDV` (the parent
vehicle): {", ".join(f"{k} {n:,}" for k, n in sorted(kinds.items(), key=lambda kv: str(kv[0])))}. `key` is
unique per document (`kind|agency_id|piid|mod|parent_piid`; order PIIDs repeat across parent IDVs).

## By fiscal year signed

| Fiscal year | Documents | DoD | DHS | `consortium` filled in | PRODUCTION |
|---|---|---|---|---|---|
{fy_rows}

## Caveats

* **Only {len(st["departments"])} contracting departments.** Every document's contracting office is in one of:
  {depts}. Another agency shows up only as `funding_agency`, when one of these offices contracts for it.
  An agency whose OTs aren't reported to FPDS isn't here at all.
* **Use `obligated`**, the money obligated by that one action. FPDS's total and base-and-all-options values
  on OT records disagree with each other along a record chain; they are kept only as `total_obligated_raw`
  and `total_all_options_raw`.
* **The vendor is often a consortium or the organization that manages one**, not the company doing the work. The most frequent vendors:
  {vendors}. The `consortium` flag is filled in from fiscal {st["first_fy_consortium"]} (see the table), so
  a blank before then means unknown, not "no".
* **OT IDVs carry money:** {_money_b(st["obligated_on_idv"])} of the
  {_money_b(st["obligated"])} obligated is on `OtherTransactionIDV` documents. Orders under an IDV carry
  money too. {st["idvs"] - st["idvs_with_orders"]:,} of the {st["idvs"]:,} IDVs have no orders here. For the
  {st["idvs_with_orders"]:,} that do, the most that could be reported on both the IDV and its orders is
  {_money_b(st["overlap_bound"])} (per IDV, the smaller of the two), and
  {_money_b(st["on_idvs_with_orders_before_first_order"])} of the {_money_b(st["on_idvs_with_orders"])} on
  those IDVs was obligated before the IDV's first order. Whether any money is actually reported twice can't
  be told from FPDS.
* **The mix of agencies changes** (DoD and DHS columns above): early years are mostly DHS.
* **`agreement_type`** is PRODUCTION on no document before fiscal {st["first_fy_production"]}. Whether
  earlier PROTOTYPE values were recorded or filled in by default isn't known.
* **Dates.** {st["entered_over_a_year_late"]:,} documents were entered in FPDS more than a year after they
  were signed. {st["reconstructions"]:,} descriptions say the record is a "reconstruction"
  ({_money_b(st["reconstructed_obligated"])} obligated), which can fold earlier modifications into one
  document under a later date. Defense records become public months after signing, so the latest
  months are incomplete.{delay}
* **Deobligations:** {st["deobligations"]:,} documents have negative `obligated`
  ({_money_b(st["deobligated"])} in total); sums are net.
* **Names vary:** {st["ueis_with_several_names"]:,} UEIs appear under more than one vendor name; group by
  `uei`. {st["awards_without_base"]:,} of {st["awards"]:,} agreements and orders have no base document.
* **`first_seen`** is when ota-watch's daily collection first saw the document in FPDS. `baseline` means
  it didn't: it was already public when the project started, or was signed too long ago for the collection's
  {collect.LOOKBACK_DAYS}-day window. It says nothing about when FPDS published the document.
* **Refreshes.** Documents signed in the last {collect.LOOKBACK_DAYS} days are re-read from FPDS daily. Older ones are as FPDS
  showed them when the history was last read in full (`python -m ota_watch.hf backfill`).
* Only what FPDS's public feed shows. An OT never reported to FPDS is not here.

{dictionary}
Data: U.S. government data from FPDS. Code: MIT.
"""


def data_dictionary(parquet: bytes) -> str:
    """The data dictionary section for the card, from the table about to be uploaded and docs/tables.toml.
    Stops (SystemExit) if the table's columns no longer match the descriptions."""
    import sys
    import tempfile

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import data_docs

    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / PARQUET
        p.parent.mkdir(parents=True)
        p.write_bytes(parquet)
        return data_docs.markdown(d, level=2, source="the file in this dataset")


def current_rows(api, download) -> list[dict]:
    """The table now on the dataset, as a list of dicts; [] if there isn't one yet.

    Creates the dataset repo first if it doesn't exist, so the very first publish
    works. A repo with no table in it (new, or its table was removed) counts as
    empty: the publish then writes only what collect.load() has (the last
    LOOKBACK_DAYS), and `publish --history DIR` is how to start from full history.
    """
    import pyarrow.parquet as pq
    from huggingface_hub.errors import EntryNotFoundError, RepositoryNotFoundError

    hf_retry(api.create_repo, REPO_ID, repo_type="dataset", exist_ok=True)
    try:
        path = hf_retry(download, REPO_ID, PARQUET, repo_type="dataset")
    except (EntryNotFoundError, RepositoryNotFoundError):
        log.info("%s has no %s yet; starting from an empty table", REPO_ID, PARQUET)
        return []
    return pq.read_table(path).to_pylist()


def check_base(base: list[dict]) -> None:
    """Stop before replacing the full history with only documents.csv (the last LOOKBACK_DAYS).

    The daily publish lays documents.csv over the table already on Hugging Face, so it can
    only add rows -- unless that table is missing, when it would upload the last
    LOOKBACK_DAYS alone. Set ALLOW_SHRINK=1 to publish anyway (e.g. a brand-new dataset);
    `publish --history DIR` rebuilds from a backfill instead."""
    if not base and os.environ.get("ALLOW_SHRINK") != "1":
        raise SystemExit(
            f"{REPO_ID} has no {PARQUET} (or it is empty): publishing now would replace the full "
            f"history with only the last {collect.LOOKBACK_DAYS} days. Not publishing. Rebuild with "
            "`python -m ota_watch.hf publish --history DIR`, or set ALLOW_SHRINK=1 to publish anyway.")


def publish(history: Path | None) -> None:
    from huggingface_hub import HfApi, hf_hub_download
    import pyarrow as pa
    import pyarrow.parquet as pq

    api = HfApi()
    if history:
        base = load_history(history)
    else:
        base = current_rows(api, hf_hub_download)
        check_base(base)
    rows, counts = merge(base, collect.load())
    schema = pa.schema([(c, pa.float64() if c in MONEY else pa.string()) for c in COLUMNS])
    buf = io.BytesIO()
    pq.write_table(pa.Table.from_pylist(rows, schema=schema), buf, compression="zstd")
    sbuf = io.StringIO()
    w = csv.DictWriter(sbuf, fieldnames=COLUMNS)
    w.writeheader()
    for r in rows:
        w.writerow({c: "" if r[c] is None else r[c] for c in COLUMNS})
    built = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()
    dictionary = data_dictionary(buf.getvalue())
    from huggingface_hub import CommitOperationAdd
    hf_retry(api.create_repo, REPO_ID, repo_type="dataset", exist_ok=True)
    hf_retry(api.create_commit, REPO_ID, repo_type="dataset", commit_message=f"Update {built}: {len(rows):,} documents",
                      operations=[CommitOperationAdd(PARQUET, buf.getvalue()),
                                  CommitOperationAdd(CSV, sbuf.getvalue().encode("utf-8")),
                                  CommitOperationAdd("README.md", card(rows, built, dictionary).encode("utf-8"))])
    print(json.dumps(counts))


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="ota_watch.hf")
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("backfill")
    b.add_argument("dir", type=Path)
    pub = sub.add_parser("publish")
    pub.add_argument("--history", type=Path)
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if a.cmd == "backfill":
        backfill(a.dir)
    else:
        publish(a.history)


if __name__ == "__main__":
    main()
