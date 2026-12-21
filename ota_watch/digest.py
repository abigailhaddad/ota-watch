"""Build one weekly issue: the OT documents newly public in FPDS, with a few
picked out by Claude.

Which documents: those whose first_seen (data/documents.csv, a UTC
timestamp) is after the previous issue's cutoff (its build time) and on or
before this one's, so a collection run between two issues is never lost. Documents marked
first_seen = 'baseline' (already public when the project started) are never
in a weekly issue. A launch issue can instead take a signed-date window
(--signed-from/--signed-to).

What Claude does: reads one line per document and picks the few most
remarkable (an equity investment, an uncompeted award, a consortium where the
real performer is named only in the description, an odd purpose, a large
production follow-on). It writes a headline and a short explanation per pick
and quotes the record's own description.

What code does, and checks:
* every number in the issue's summary and every pick's fact line is computed
  from the records, not written by the model;
* a pick is dropped (and listed under `dropped` in the issue file) if its
  quote is not in the quoted record's description (compared ignoring case
  and whitespace), or if a dollar figure in its headline or explanation is
  not one of its records' obligations or their sum, written out in full or
  rounded as rounding.py says ($316M for $315.7M, never $315.7M);
* dollars are obligations on each action, never FPDS's "total" fields.

A second call writes the short opening on what the week's new agreements are for (opening.py), checked
sentence by sentence against the records it cites; it is left out if any check fails. A third, cheap one
(Haiku) writes the email subject for the top kept pick (subject.py), checked in code, with the top headline
shortened at a word as the fallback.

Failed calls (rule revised 2026-12-05): a failed picks call stops the run (no issue file). A failed opening or subject
call (after retries) still leaves its fallback on the page, but is recorded in the run's topic_mail.LLMCheck, saved
in the issue file under "llm" with a missing ANTHROPIC_API_KEY, and newsletter.py holds that week's email (draft
saved, exit 3). An opening the checks reject is not a failure and does not hold. This pipeline reads no per-item
upstream documents with a model, so it records no item failures or source_down.

Spending limit (spend.py): if the three calls could pass, or do pass, spend.cap_usd_per_run in
config/ota-watch.yaml, the run stops before the issue file is written and exits 4 (nothing saved or sent).

One issue per calendar week (Monday-Sunday): refuses to build one if the
newest issue is in the same week, so a rerun or a late cron does nothing.

Usage:
  uv run python -m ota_watch.digest                      # weekly (date = today, UTC)
  uv run python -m ota_watch.digest --signed-from 2026-07-15 --signed-to 2026-07-21
  uv run python -m ota_watch.digest --dry-run            # build, print, write nothing
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path
from typing import NamedTuple

from . import collect, spend
from .rounding import round_money_parts
from .settings import CONFIG

ROOT = Path(__file__).resolve().parent.parent
ISSUES = ROOT / "data" / "issues"
_CFG = CONFIG["digest"]   # config/ota-watch.yaml
MODEL = os.environ.get("OTA_MODEL", _CFG["model"])
MAX_PICKS = _CFG["max_picks"]

PROMPT = _CFG["prompt"]

SCHEMA = {
    "type": "object",
    "properties": {"picks": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "indices": {"type": "array", "items": {"type": "integer"}},
            "headline": {"type": "string"},
            "why": {"type": "string"},
            "quote_index": {"type": "integer"},
            "quote": {"type": "string"},
        },
        "required": ["indices", "headline", "why", "quote_index", "quote"],
        "additionalProperties": False}}},
    "required": ["picks"],
    "additionalProperties": False,
}


def money(x) -> str:
    """$950,000, $4.7M, $136M, $1.5B (rounding.round_money_parts; under $1M exact to the dollar)."""
    x = float(x or 0)
    if abs(x) >= 1e6:
        sign, num, unit = round_money_parts(x)
        return f"{sign}${num}{unit}"
    return f"{'-' if x < 0 else ''}${abs(x):,.0f}"


def money_for_model(x) -> str:
    """What the model reads: the rounded figure, and from $1M the exact one too, so it can total records itself
    and round the total ("$10M ($10,400,000)"; three of those total $31M, not 3 x $10M)."""
    x = float(x or 0)
    return f"{money(x)} ({'-' if x < 0 else ''}${abs(x):,.0f})" if abs(x) >= 1e6 else money(x)


def _f(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def is_new(r: dict) -> bool:
    return (r.get("mod") or "0") == "0"


def record_line(i: int, r: dict) -> str:
    desc = re.sub(r"\s+", " ", r.get("description") or "").strip()
    return (f"[{i}] {r['piid']} mod {r.get('mod') or '0'} | {r.get('action_type')} | signed {r.get('signed')}"
            f" | {r.get('contracting_agency')} / {r.get('contracting_office')} | funded by {r.get('funding_agency')}"
            f" | vendor {r.get('vendor')} | {r.get('competed')} | {r.get('agreement_type')}"
            f" | mod reason: {r.get('mod_reason') or '-'} | obligated {money_for_model(r.get('obligated'))}"
            f" | description: {desc}")


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip().casefold()


_MONEY = re.compile(r"\$\s?(-?[\d,]+(?:\.\d+)?)\s*(billion|million|thousand|[BMK])?\b", re.I)
_MULT = {"b": 1e9, "billion": 1e9, "m": 1e6, "million": 1e6, "k": 1e3, "thousand": 1e3}


class Figure(NamedTuple):
    val: float    # dollars, absolute
    num: str      # the number as written, without commas or sign: "315.7"
    unit: str     # "M", "B", "K" or "" (dollars written out)


def dollar_figures(text: str) -> list[Figure]:
    """Every $ figure in the text."""
    out = []
    for num, unit in _MONEY.findall(text or ""):
        u = (unit or "").lower()
        mult = _MULT.get(u, 1.0)
        n = num.replace(",", "").lstrip("-")
        out.append(Figure(abs(float(n)) * mult, n, {"b": "B", "billion": "B", "m": "M", "million": "M",
                                                     "k": "K", "thousand": "K"}.get(u, "")))
    return out


def fits(fig: Figure, amount: float) -> bool:
    """True when the written figure stands for this amount (2026-11-30 rule): written out in full to the dollar
    ("$315,700,000"), or in millions/billions exactly as rounding.round_money_parts rounds it ("$316M" or
    "$316 million" for $315.7M; "$315.7M" and "$300M" fail). Under $1M, as before: within half a unit of the last
    digit shown or 1% of the value, whichever is larger."""
    a = abs(amount)
    if fig.val < 1e6:
        mult = _MULT.get(fig.unit.lower(), 1.0)
        decimals = len(fig.num.split(".")[1]) if "." in fig.num else 0
        return abs(fig.val - a) <= max(0.5 * mult / (10 ** decimals), 0.01 * fig.val)
    if fig.unit == "":
        return abs(fig.val - a) <= 0.5
    if fig.unit == "K" or a < 1e6:
        return False
    _, num, unit = round_money_parts(a)
    return (fig.num, fig.unit) == (num, unit)



def pick_amounts(p: dict) -> list[float]:
    """The amounts a pick may state: each record's obligation and their sum (absolute values)."""
    recs = p.get("records") or []
    return [abs(_f(r.get("obligated"))) for r in recs] + [abs(sum(_f(r.get("obligated")) for r in recs))]


def reround(text: str, amounts: list[float]) -> str:
    """Model text saved before the 2026-11-30 rule ("$100.0M", "$135.6M"), with each $ figure in millions or
    billions rewritten as rounding.round_money_parts rounds the amount it stands for ("$100M", "$136M"), in the
    same unit style ("M" or " million"). A figure stands for an amount within the tolerance the check used before
    the rule (half a unit of its last digit or 1% of the figure, whichever is larger: the model wrote "$135.6M" for
    $135,655,572.80, now "$136M"); one that matches no amount, or amounts that round differently, is left as written. Text that already
    follows the rule comes back unchanged."""
    def sub(m: re.Match) -> str:
        num, unit = m.group(1), (m.group(2) or "")
        u = unit.lower()
        if u not in ("m", "million", "b", "billion") or num.startswith("-"):
            return m.group(0)
        mult = _MULT[u]
        n = num.replace(",", "")
        val = float(n) * mult
        if val < 1e6:
            return m.group(0)
        tol = max(0.5 * mult / 10 ** (len(n.split(".")[1]) if "." in n else 0), 0.01 * val)
        new = {round_money_parts(a)[1:] for a in amounts if a >= 1e6 and abs(val - a) <= tol}
        if len(new) != 1:
            return m.group(0)
        rnum, runit = new.pop()
        word = len(u) > 1
        space = m.group(0)[m.end(1) - m.start(0):m.start(2) - m.start(0)]
        unit_out = ({"M": "million", "B": "billion"}[runit] if word else runit)
        if unit[:1].isupper() and word:
            unit_out = unit_out.capitalize()
        return f"{m.group(0)[:m.start(1) - m.start(0)]}{rnum}{space}{unit_out}"
    return _MONEY.sub(sub, text or "")


NAME_FIELDS = ("department", "contracting_agency", "contracting_office", "funding_agency", "vendor")
_SMALL = {"OF", "THE", "AND", "FOR", "IN", "ON", "AT", "TO", "A", "AN", "&"}
# words of four letters or fewer that are words, not acronyms; any other short word stays as FPDS writes it (NIWC, SIIE)
_WORDS = {"DEPT", "NAVY", "ARMY", "AIR", "SEA", "LAND", "FORT", "BASE", "WEST", "EAST", "CITY", "NEW", "DATA", "TECH",
          "LAB", "LABS", "BOAT", "CORE", "GULF", "BAY", "HILL", "IRON", "GOLD", "BLUE", "RED", "STAR", "ONE", "TWO"}
_KEEP_CASE = {"LLC", "LLP", "LP", "USA", "US", "U.S."}
_FIRM = {"INC": "Inc", "INC.": "Inc.", "CORP": "Corp", "CORP.": "Corp.", "CO": "Co", "CO.": "Co.", "LTD": "Ltd", "LTD.": "Ltd."}


def _word_case(core: str, first: bool) -> str:
    if core.upper() in _FIRM:
        return _FIRM[core.upper()]
    if core in _KEEP_CASE or any(c.isdigit() for c in core) or not re.search(r"[AEIOUY]", core) \
            or (len(core.rstrip(".")) <= 4 and core not in _SMALL and core.rstrip(".") not in _WORDS):
        return core                                     # an acronym (WHS, PAE, NIWC, ACC-RI's parts)
    if core in _SMALL and not first:
        return core.lower()
    return core[:1] + core[1:].lower()


def name_case(name: str) -> str:
    """FPDS's all-caps name as prose writes it: "WASHINGTON HEADQUARTERS SERVICES (WHS)" -> "Washington Headquarters
    Services (WHS)", "DEPT OF THE NAVY" -> "Dept of the Navy". Words of four letters or fewer (unless in _WORDS) and
    words with no vowel are taken as acronyms and kept (WHS, PAE, NIWC, SIIE, ACC-RI); so are words with digits and
    anything in parentheses. Each part of a hyphenated word is judged on its own."""
    out = []
    for i, w in enumerate(name.split()):
        m = re.fullmatch(r"([(\[]?)(.*?)([),.;:/\]]*)", w)
        pre, core, post = m.group(1), m.group(2), m.group(3)
        if not core or not core.isupper() or pre:
            out.append(w)
            continue
        out.append(pre + "-".join(_word_case(part, i == 0) for part in core.split("-")) + post)
    return " ".join(out)


def recase_names(text: str, p: dict) -> str:
    """The model copies FPDS's all-caps agency, office and vendor names into its sentences ("The WASHINGTON
    HEADQUARTERS SERVICES (WHS) new agreement", 2026-12-21 issue); each name of the pick's records that appears
    as written is shown in name_case. Longest first, so "WASHINGTON HEADQUARTERS SERVICES (WHS)" goes before
    "WASHINGTON HEADQUARTERS SERVICES"."""
    names = {r.get(f) for r in p.get("records") or [] for f in NAME_FIELDS if r.get(f)}
    for n in sorted((n for n in names if n.isupper() and len(n.split()) >= 2), key=len, reverse=True):
        text = re.sub(r"(?<![\w])" + re.escape(n) + r"(?![\w])", lambda m: name_case(m.group(0)), text)
    return text


def shown(p: dict, field: str) -> str:
    """A saved pick's headline or why as the email and site show it: reround against the pick's amounts, and FPDS's
    all-caps names in name_case (recase_names)."""
    return recase_names(reround(p.get(field) or "", pick_amounts(p)), p)

# Claims about the records that the quote and dollar checks don't cover. A review of the four issues of
# 2026-10-22 to 2026-11-09 (20 picks) found every such claim right except one rank claim: "These are the
# largest obligations in this week's records" for two records ranked 1st and 4th (2026-11-02). Each rule
# drops a pick only when its wording contradicts the records; it never needs the model to say anything.
_FIELD_CLAIMS = [
    # (wording in headline or explanation, test that at least one of the pick's records must pass, label)
    (r"\b(?:un-?competed|not[\s-]+competed|non-?competitive|without competition)\b",
     lambda r: (r.get("competed") or "").upper() == "NOT COMPETED", "not competed"),
    (r"(?<!un)(?<!not )(?<!not-)\bcompeted\b",
     lambda r: (r.get("competed") or "").upper() == "COMPETED", "competed"),
    (r"\bnew\b(?![\s-]+(?:york|mexico|jersey|hampshire|orleans|england|zealand))", is_new, "new"),
    (r"\bmod(?:ification)?\s+0\b", is_new, "mod 0"),
    (r"\bproduction\s+(?:ot|ots|other transaction|agreement|order|vehicle|idv)\b",
     lambda r: (r.get("agreement_type") or "").upper() == "PRODUCTION", "production"),
    (r"\bprototype\s+(?:ot|ots|other transaction|agreement|order|vehicle|idv)\b",
     lambda r: (r.get("agreement_type") or "").upper() == "PROTOTYPE", "prototype"),
    # "an IDV", "OT IDV", "new IDV"; not a firm's name ("IDV USA Inc." in the 2026-10-22 issue)
    (r"\b(?:an?|the|new|this|ot|other transaction)\s+(?:ot\s+)?idvs?\b",
     lambda r: "IDV" in (r.get("action_type") or "").upper(), "IDV"),
    # "vehicle": an IDV, or a record whose own description says "vehicle". 2026-11-30: the week's largest record
    # (US SIIE LLC, $750.0M, 43% of the 2026-11-23 week) was picked and then dropped by this rule for "on an OT
    # vehicle", though its description says "WHILE AN OTHER TRANSACTION VEHICLE WAS USED".
    (r"\bvehicles?\b",
     lambda r: "IDV" in (r.get("action_type") or "").upper()
     or bool(re.search(r"\bvehicles?\b", r.get("description") or "", re.I)), "vehicle"),
    (r"\bletter contract|\bdefinitiz", lambda r: "LETTER" in (r.get("mod_reason") or "").upper(), "letter contract"),
    (r"\bfunding[\s-]+only\b", lambda r: "FUNDING ONLY" in (r.get("mod_reason") or "").upper(), "funding-only"),
]
_RANK = re.compile(r"\b(one of the\s+)?(?:largest|biggest)\b(?:\s+single)?(\s+new)?\s*(\w+)?", re.I)


_NOT_PLURAL = frozenset({"this", "is", "was", "as", "its", "thus", "has"})


def claim_problem(text: str, idx: list[int], rows: list[dict]) -> str | None:
    """A claim in the pick's text that its records, or the week's records, contradict; or None."""
    picked = [rows[i] for i in idx]
    for rx, ok, label in _FIELD_CLAIMS:
        if re.search(rx, text, re.I) and not any(ok(r) for r in picked):
            return f"says {label!r} but none of its records is"
    for m in _RANK.finditer(text):
        pool = [r for r in rows if is_new(r)] if m.group(2) else rows
        ranked = sorted((abs(_f(r.get("obligated"))) for r in pool), reverse=True)
        mine = sorted((abs(_f(r.get("obligated"))) for r in picked if (is_new(r) or not m.group(2))), reverse=True)
        if not mine or not ranked:
            return "rank claim with no matching record"
        if m.group(1):                                   # "one of the largest": the pick's biggest is top 5
            if mine[0] < ranked[min(4, len(ranked) - 1)]:
                return "says 'one of the largest' but it is not in the week's top 5"
        else:
            # the word after "largest" is plural ("obligations"); 2026-12-01: not "this"/"is"/"was"/"as" ("largest
            # this week" read as plural and asked every record of a two-record pick to be top-2)
            word = (m.group(3) or "").lower()
            plural = word.endswith("s") and word not in _NOT_PLURAL and len(mine) > 1
            need = mine if plural else mine[:1]          # "the largest obligations": every one is top-N
            top = ranked[:len(need)]
            if any(x < top[-1] for x in need):
                return "says 'largest' but the week's records have larger ones"
    return None


def check_pick(p: dict, rows: list[dict]) -> str | None:
    """Why the pick must be dropped, or None."""
    idx = p.get("indices") or []
    if not idx or any(not (0 <= i < len(rows)) for i in idx) or len(set(idx)) != len(idx):
        return f"bad indices {idx}"
    if p.get("quote_index") not in idx:
        return "quote_index is not one of the pick's records"
    q = norm(p.get("quote"))
    if len(q) < 10:
        return "quote too short"
    if q not in norm(rows[p["quote_index"]].get("description")):
        return "quote not found in the record's description"
    amounts = [abs(_f(rows[i].get("obligated"))) for i in idx]
    allowed = amounts + [abs(sum(_f(rows[i].get("obligated")) for i in idx))]
    for fig in dollar_figures(f"{p.get('headline')} {p.get('why')}"):
        if not any(fits(fig, a) for a in allowed):
            return f"dollar figure {fig.val:,.0f} is not a record's obligation or their sum, rounded as the rule says"
    return claim_problem(f"{p.get('headline')} {p.get('why')}", idx, rows)


def summarize(rows: list[dict]) -> dict:
    new = [r for r in rows if is_new(r)]
    signed = sorted(r["signed"] for r in rows if r.get("signed"))
    by_dept: dict[str, int] = {}
    for r in rows:
        k = r.get("department") or "(none)"
        by_dept[k] = by_dept.get(k, 0) + 1
    return {
        "records": len(rows), "new_awards": len(new), "modifications": len(rows) - len(new),
        "new_not_competed": sum(1 for r in new if (r.get("competed") or "").upper() == "NOT COMPETED"),
        "obligated_new": round(sum(_f(r.get("obligated")) for r in new), 2),
        "obligated_all": round(sum(_f(r.get("obligated")) for r in rows), 2),
        "signed_from": signed[0] if signed else None, "signed_to": signed[-1] if signed else None,
        "by_department": dict(sorted(by_dept.items(), key=lambda kv: -kv[1])),
    }


def call_model(rows: list[dict], client=None) -> tuple[list[dict], dict]:
    from topic_mail import anthropic_client

    c = client or anthropic_client(
        default_headers={"anthropic-workspace-id": os.environ["ANTHROPIC_WORKSPACE_ID"]}
        if os.environ.get("ANTHROPIC_WORKSPACE_ID") else None)
    prompt = PROMPT.format(n=len(rows), lo=min(3, len(rows)), hi=MAX_PICKS,
                           records="\n".join(record_line(i, r) for i, r in enumerate(rows)))
    spend.LEDGER.check(MODEL, prompt, 8000, "picks")   # spend.CapReached: no call
    r = c.messages.create(model=MODEL, max_tokens=8000,
                          output_config={"format": {"type": "json_schema", "schema": SCHEMA}},
                          messages=[{"role": "user", "content": prompt}])
    spend.LEDGER.add(MODEL, r.usage, "picks")
    if r.stop_reason != "end_turn":
        raise RuntimeError(f"model stop_reason={r.stop_reason}")
    picks = json.loads(next(b.text for b in r.content if b.type == "text"))["picks"]
    return picks, {"model": MODEL, "input_tokens": r.usage.input_tokens, "output_tokens": r.usage.output_tokens}


def fact(r: dict) -> dict:
    """The fields shown for a record (computed, never model-written)."""
    keep = ["piid", "mod", "parent_piid", "action_type", "signed", "first_seen", "department", "contracting_agency",
            "contracting_office", "funding_agency", "vendor", "uei", "competed", "agreement_type", "mod_reason",
            "description", "fpds_link"]
    out = {k: r.get(k) or None for k in keep}
    out["obligated"] = round(_f(r.get("obligated")), 2)
    return out


def build_issue(rows: list[dict], picks: list[dict], usage: dict, *, date: str, window: dict) -> dict:
    kept, dropped, over = [], [], 0
    for p in picks:
        why_not = check_pick(p, rows)
        if why_not:
            dropped.append({**p, "dropped_because": why_not})
            continue
        if len(kept) == MAX_PICKS:   # a checked pick past the cap: counted so the email can say so (newsletter.body)
            over += 1
            dropped.append({**p, "dropped_because": f"more than {MAX_PICKS} picks"})
            continue
        recs = [fact(rows[i]) for i in p["indices"]]
        kept.append({"headline": p["headline"].strip(), "why": p["why"].strip(), "quote": p["quote"].strip(),
                     "quote_piid": rows[p["quote_index"]]["piid"], "records": recs,
                     "obligated_total": round(sum(r["obligated"] for r in recs), 2)})
    order = sorted(range(len(rows)), key=lambda i: (not is_new(rows[i]), -abs(_f(rows[i].get("obligated")))))
    return {"date": date, "window": window, "summary": summarize(rows), "picks": kept, "dropped": dropped,
            "picks_over_cap": over, "max_picks": MAX_PICKS,
            "records": [fact(rows[i]) for i in order], "usage": usage,
            "built_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}


def same_week(a: str, b: str) -> bool:
    return dt.date.fromisoformat(a).isocalendar()[:2] == dt.date.fromisoformat(b).isocalendar()[:2]


def issue_files() -> list[Path]:
    return sorted(ISSUES.glob("*.json"))


def select(docs: dict[str, dict], *, after: str | None, until: str,
           signed_from: str | None = None, signed_to: str | None = None) -> list[dict]:
    rows = list(docs.values())
    if signed_from or signed_to:
        rows = [r for r in rows if (signed_from or "") <= (r.get("signed") or "") <= (signed_to or "9999")]
    else:
        rows = [r for r in rows if r["first_seen"] != "baseline"
                and (after is None or r["first_seen"] > after) and r["first_seen"] <= until]
    return sorted(rows, key=lambda r: (r.get("signed") or "", r["key"]))


def held_and_unsent(issue: dict) -> bool:
    """True when this issue was built with a model-call problem (its email is held) and Buttondown has no sent or
    scheduled email for its edition. Anything unclear (no key, the lookup fails) is False: no rebuild, so a retry
    can never build over an issue whose email went out."""
    from topic_mail.core import DONE, find_edition

    from .newsletter import TOPIC, llm_check
    if not llm_check(issue).problems:
        return False
    try:
        return not any(e.get("status") in DONE for e in find_edition(TOPIC, issue["date"]))
    except Exception as exc:   # noqa: BLE001
        print(f"could not check Buttondown for edition {issue['date']} ({exc}); not rebuilding", file=sys.stderr)
        return False


def main(argv=None, client=None) -> int:
    p = argparse.ArgumentParser(prog="ota_watch.digest")
    p.add_argument("--date", help="issue date (default: today, UTC)")
    p.add_argument("--signed-from")
    p.add_argument("--signed-to")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--cap", type=float, help="this run's Claude spending limit in USD (default: spend.cap_usd_per_run "
                                             "in config/ota-watch.yaml)")
    a = p.parse_args(argv)
    date = a.date or dt.datetime.now(dt.timezone.utc).date().isoformat()
    files = issue_files()
    last = json.loads(files[-1].read_text()) if files else None
    rebuild = False
    if last and not a.dry_run and same_week(last["date"], date):
        if not held_and_unsent(last):
            print(f"newest issue is {last['date']}, the same week as {date}; one issue a week, nothing built")
            return 0
        # A same-day retry after a held send: this week's issue was built with a failed model call and its email
        # was never sent. Build it again over the same window, under the same date (so the same edition).
        print(f"newest issue {last['date']} was built with a failed model call and its email was not sent; "
              f"building it again")
        rebuild, date = True, last["date"]
        a.signed_from, a.signed_to = (last["window"].get("signed_from"), last["window"].get("signed_to"))
        last = {"window": {"first_seen_to": last["window"].get("first_seen_after")}}
    if not (a.signed_from or a.signed_to) and last is None:
        raise SystemExit("no previous issue: give --signed-from/--signed-to for the first one")
    after = None if (a.signed_from or a.signed_to) else last["window"]["first_seen_to"]
    cutoff = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()
    rows = select(collect.load(), after=after, until=cutoff, signed_from=a.signed_from, signed_to=a.signed_to)
    window = ({"kind": "signed", "signed_from": a.signed_from, "signed_to": a.signed_to, "first_seen_to": cutoff}
              if (a.signed_from or a.signed_to) else
              {"kind": "first_seen", "first_seen_after": after, "first_seen_to": cutoff})
    from topic_mail import HELD_EXIT, LLMCheck, quiet_exit, retry_waited

    # A week built from days the collector didn't run (or whose FPDS read failed its count check) may be missing
    # documents: hold before anything is built, saved or sent. A week with no new documents counts as quiet only
    # when this finds nothing wrong (2026-12-05).
    problems = collect.coverage_problems(after, cutoff) if after else []
    if problems and not rows:
        return quiet_exit(problems, "ota-watch")
    if problems:
        print("HELD: ota-watch: " + "; ".join(problems) + ". No issue written; the next run reads the same window.",
              file=sys.stderr)
        return HELD_EXIT
    from . import opening, subject
    llm = LLMCheck()   # a missing ANTHROPIC_API_KEY, or a failed opening or subject call, holds the email
    spend.LEDGER = spend.Ledger(spend.CAP_USD if a.cap is None else a.cap)   # this run's spending, from zero
    try:
        picks, usage = call_model(rows, client) if rows else ([], {})   # a failure here stops the run
        if rows:
            llm.ok()
        issue = build_issue(rows, picks, usage, date=date, window=window)
        # The written opening: a second, smaller call, checked sentence by sentence in code (opening.py). A failed
        # check leaves the opening out of the page, and the reasons in the issue file.
        issue["opening"] = opening.write(issue, client, llm) if rows else None
        # The email subject (subject.py): a third, cheap call for the top kept pick only, checked in code; it falls
        # back to the top headline shortened at a word.
        issue["subject"] = subject.write(issue, client, llm)
    except spend.CapReached as exc:
        # before the issue file is written: nothing saved, committed, deployed or emailed; the run fails
        print(f"::error::SPEND CAP REACHED, nothing sent: {exc}. The limit is set well above real spend "
              f"(config/ota-watch.yaml spend.cap_usd_per_run), so find out why the run cost that much before "
              f"rerunning (--cap raises it for one run).", file=sys.stderr)
        return spend.CAP_EXIT
    issue["spend"] = spend.LEDGER.as_dict()
    issue["llm"] = llm.summary() | {"retry_waited_s": round(retry_waited(), 1)}   # newsletter.py reads it: any problem holds the email
    for why in llm.problems:
        print(f"::warning::this week's email will be held: {why}", file=sys.stderr)
    print(json.dumps({k: issue[k] for k in ("date", "window", "summary")} | {
        "picks": [p["headline"] for p in issue["picks"]],
        "dropped": [(d["headline"], d["dropped_because"]) for d in issue["dropped"]], "usage": usage,
        "opening": {k: (issue["opening"] or {}).get(k) for k in ("status", "text", "problems", "usage")},
        "subject": issue["subject"], "spend": issue["spend"], "llm": issue["llm"]},
        indent=1, ensure_ascii=False), file=sys.stderr)
    if not a.dry_run:
        ISSUES.mkdir(parents=True, exist_ok=True)
        path = ISSUES / f"{date}.json"
        if path.exists() and not rebuild:
            raise SystemExit(f"{path} exists")
        path.write_text(json.dumps(issue, indent=1, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
