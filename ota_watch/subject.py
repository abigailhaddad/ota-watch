"""The email subject (2026-12-01): "<name>: <short top item>", with no date.

Written once, at issue build time, after the picks are checked (digest.py): one cheap call (the subject: stage in
config/ota-watch.yaml, Haiku) gets only the top kept pick (its checked headline and explanation, and the facts of
the records it rests on) and returns up to three subjects, longest first, without the "<name>: " prefix. The
code takes the first that passes ``check``:

* at most MAX_CHARS characters with the prefix;
* every dollar figure is one of the pick's records' obligations or their sum, in full or rounded as rounding.py says (as check_pick),
  and the headline's own figure when the headline has one;
* every other number is in the pick's text or records;
* every capitalized name or acronym after the first word is in the pick's text or records;
* no date (month names, years, "week of"); no hype words; no "?" or "!";
* the picks' own claim rules against the week's records (digest.claim_problem: "largest", "not competed",
  "new", "production", ...);
* no counts (the house rule: subjects carry none): no number words, and no number followed by what it counts
  ("6 agreements").

If none passes, or the call fails, the subject is the top headline shortened at a word (``fallback``); if that
headline breaks the date or counts rule, the topic name alone. A failed call (not a turned-down option) is also
recorded in the run's LLMCheck (digest.main), which holds the week's email (newsletter.py, 2026-12-05 rule). The result goes in the issue file under
"subject"; the email (newsletter.py) reads it there, checks it again, and makes no model call of its own.
"""
from __future__ import annotations

import json
import os
import re

from .digest import _f, money_for_model, claim_problem, dollar_figures, fits, money, norm, pick_amounts, reround
from . import spend
from .settings import CONFIG

_CFG = CONFIG["subject"]   # config/ota-watch.yaml
T = CONFIG["text"]
MAX_CHARS = 70             # the same limit as the WOAH! J&As subject (federal-ja-documents render.SUBJECT_MAX_CHARS)

SCHEMA = {"type": "object",
          "properties": {"options": {"type": "array", "items": {"type": "string"}}},
          "required": ["options"], "additionalProperties": False}

MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")
_DATE = re.compile(r"\b(?:" + "|".join(MONTHS) + r"|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept?|Oct|Nov|Dec)\b\.?"
                   r"|\bweek of\b|\b(?:19|20)\d\d\b|\b\d{1,2}/\d{1,2}\b")
_HYPE = re.compile(r"\b(?:shocking|massive|huge|stunning|whoa|woah|wow|staggering|eye-popping|jaw-dropping|"
                   r"bombshell|explosive|unprecedented|remarkable|groundbreaking|landmark)\b", re.I)
_NUMBER_WORDS = re.compile(r"\b(?:two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|dozens?|"
                           r"hundreds|thousands|several|multiple|numerous)\b", re.I)
# a number followed (within two words) by what it counts
_COUNTED = re.compile(r"(?<![$\d.,])\b\d[\d,]*\s+(?:[\w-]+\s+){0,2}?(?:agreements?|records?|awards?|orders?|vehicles?|"
                      r"modifications?|mods|firms?|vendors?|companies|projects?|prototypes?|contracts?|actions?|"
                      r"OTs|deals?|consortia|consortiums?)\b", re.I)
# Words a subject may use without the pick spelling them out: this newsletter's own vocabulary.
ALLOWED_NAMES = {"OT", "OTs", "U.S", "US", "FPDS"}
# Words a shortened headline should not end on (federal-ja-documents render._DANGLING).
_DANGLING = frozenset({"a", "an", "and", "or", "of", "the", "for", "on", "in", "to", "at", "by", "with", "under",
                       "after", "from", "as", "its", "their", "while", "amid", "up"})


def prefix() -> str:
    """'<name>: ', the subject up to the written part."""
    return T["email_subject"].format(name=T["name"], top="")


def room() -> int:
    return MAX_CHARS - len(prefix())


def card(pick: dict) -> str:
    """What the model sees: the pick's checked words and its records' fields, nothing else."""
    lines = [f"Headline: {pick['headline']}", f"Why: {pick['why']}"]
    recs = pick.get("records") or []
    if len(recs) > 1:
        lines.append(f"Total obligated on these records: {money_for_model(pick.get('obligated_total'))}")
    for r in recs[:10]:
        desc = re.sub(r"\s+", " ", r.get("description") or "")[:300]
        lines.append(f"Record {r.get('piid')} mod {r.get('mod') or '0'}: {r.get('contracting_agency')} / "
                     f"{r.get('contracting_office')}; funded by {r.get('funding_agency')}; vendor {r.get('vendor')}; "
                     f"{r.get('competed')}; {r.get('agreement_type')}; obligated {money_for_model(r.get('obligated'))}; "
                     f"description: {desc}")
    return "\n".join(lines)


def source_text(pick: dict) -> str:
    """Everything a subject may draw on, casefolded: the pick's checked words and its records' fields."""
    parts = [pick.get("headline"), pick.get("why"), pick.get("quote")]
    for r in pick.get("records") or []:
        parts += [r.get(k) for k in ("piid", "parent_piid", "mod", "department", "contracting_agency",
                                     "contracting_office", "funding_agency", "vendor", "competed", "agreement_type",
                                     "action_type", "mod_reason", "description")]
        parts.append(money(r.get("obligated")))
    return norm(" ".join(str(p) for p in parts if p))


def names_in(text: str) -> list[str]:
    """Capitalized words and acronyms after the first word (federal-ja-documents verify.names_in)."""
    out = []
    for w in re.findall(r"[A-Za-z][\w.&'-]*", text)[1:]:
        w = w.rstrip(".'")
        if (w[:1].isupper() or any(ch.isdigit() for ch in w)) and len(w) > 1:
            out.append(w.removesuffix("'s"))
    return out


def _name_ok(name: str, src: str) -> bool:
    if name in ALLOWED_NAMES or name.casefold() in src:
        return True
    parts = [x for x in name.split("-") if x]
    return len(parts) > 1 and all(x.casefold() in src for x in parts)


def rule_problems(text: str) -> list[str]:
    """The rules that need no source: no date, no hype, no ?/!, no counts."""
    out = []
    if m := _DATE.search(text):
        out.append(f"has a date: {m.group(0)!r}")
    if m := _HYPE.search(text):
        out.append(f"hype word: {m.group(0)!r}")
    if re.search(r"[?!]", text):
        out.append("question or exclamation mark")
    if m := (_NUMBER_WORDS.search(text) or _COUNTED.search(text)):
        out.append(f"carries a count: {m.group(0)!r}")
    return out


def check(text: str, pick: dict, week: list[dict] | None = None) -> list[str]:
    """Problems with a written subject (without the prefix) for the top pick; empty list = fine. ``week``: the
    issue's records, for the picks' own claim rules (digest.claim_problem: "largest", "not competed", "new", ...)."""
    out = []
    if len(prefix() + text) > MAX_CHARS:
        out.append(f"longer than {MAX_CHARS} characters with the prefix ({len(prefix() + text)})")
    out += rule_problems(text)
    recs = pick.get("records") or []
    allowed = [abs(_f(r.get("obligated"))) for r in recs] + [abs(sum(_f(r.get("obligated")) for r in recs))]
    # 2026-12-01: when the headline has a dollar figure, the subject keeps the headline's: on the 2026-10-22 pick
    # (six agreements, $320.8M) an option named one firm's $75.1M, true but not the top item.
    # the amounts the headline's figures stand for (a figure fits an amount: digest.fits)
    head = dollar_figures(reround(pick.get("headline") or "", allowed))
    in_headline = [a for a in allowed if any(fits(h, a) for h in head)]
    for fig in dollar_figures(text):
        mine = [a for a in allowed if fits(fig, a)]
        if not mine:
            out.append(f"dollar figure {fig.val:,.0f} is not a record's obligation or their sum, rounded as the rule says")
        elif head and not set(mine) & set(in_headline):
            out.append(f"dollar figure {fig.val:,.0f} is not the headline's")
    src = source_text(pick)
    src_numbers = set(re.findall(r"\d+(?:\.\d+)?", src.replace(",", "")))
    rest = re.sub(r"\$\s?-?[\d,]+(?:\.\d+)?\s*(?:billion|million|thousand|[BMK])?\b", " ", text, flags=re.I)
    for num in re.findall(r"\d[\d,]*(?:\.\d+)?", rest):
        if num.replace(",", "") not in src_numbers:
            out.append(f"number {num} is not in the pick")
    for name in names_in(text):
        if not _name_ok(name, src):
            out.append(f"name {name!r} is not in the pick")
    rows = week if week is not None else recs
    mine = {(r.get("piid"), r.get("mod")) for r in recs}
    idx = [i for i, r in enumerate(rows) if (r.get("piid"), r.get("mod")) in mine]
    if idx and (why := claim_problem(text, idx, rows)):
        out.append(why)
    return out


def choose(options, pick: dict, week: list[dict] | None = None) -> tuple[str | None, list[dict]]:
    """(the first option that passes ``check``, or None; the options turned down, with reasons)."""
    turned_down = []
    for o in options or []:
        o = " ".join(str(o or "").split()).rstrip(".")
        if o.startswith(prefix()):
            o = o[len(prefix()):].strip()
        if not o:
            continue
        problems = check(o, pick, week)
        if not problems:
            return o, turned_down
        turned_down.append({"value": o, "reason": "; ".join(problems)})
    return None, turned_down


def shorten(s: str, n: int) -> str:
    """s cut at a word boundary to at most n characters, ending in an ellipsis, without a dangling small word or
    punctuation (or "&": "Alvarez &…", 2026-12-01) at the cut (federal-ja-documents render._shorten)."""
    s = " ".join(s.split()).rstrip(".")
    if len(s) <= n:
        return s
    words = s[:n].rsplit(" ", 1)[0].split()
    while words and (words[-1].lower().strip(",;:") in _DANGLING or words[-1] in {"—", "-", "–", "&", "/"}):
        words.pop()
    return " ".join(words).rstrip(",;:—–-") + "…"


def fallback(pick: dict) -> str | None:
    """The top headline shortened to fit, or None (the topic name alone) when it has a date or a count."""
    s = shorten(reround(pick["headline"], pick_amounts(pick)), room())
    return None if rule_problems(s) else s


def full(top: str | None) -> str:
    """The whole subject: '<name>: <top>', or the topic name alone."""
    return T["email_subject"].format(name=T["name"], top=top) if top else T["name"]


def call_model(pick: dict, client=None) -> tuple[list[str], dict]:
    from topic_mail import anthropic_client

    c = client or anthropic_client(
        default_headers={"anthropic-workspace-id": os.environ["ANTHROPIC_WORKSPACE_ID"]}
        if os.environ.get("ANTHROPIC_WORKSPACE_ID") else None)
    prompt = _CFG["prompt"].replace("<<MAX>>", str(room())).replace("<<PREFIX>>", prefix())
    content = prompt + "\n" + card(pick)
    spend.LEDGER.check(_CFG["model"], content, _CFG["max_tokens"], "subject")   # spend.CapReached: no call
    r = c.messages.create(model=_CFG["model"], max_tokens=_CFG["max_tokens"],
                          output_config={"effort": _CFG["effort"], "format": {"type": "json_schema", "schema": SCHEMA}},
                          messages=[{"role": "user", "content": content}])
    spend.LEDGER.add(_CFG["model"], r.usage, "subject")
    if r.stop_reason != "end_turn":
        raise RuntimeError(f"model stop_reason={r.stop_reason}")
    options = json.loads(next(b.text for b in r.content if b.type == "text"))["options"]
    return [str(o) for o in options], {"model": _CFG["model"], "input_tokens": r.usage.input_tokens,
                                       "output_tokens": r.usage.output_tokens}


def write(issue: dict, client=None, llm=None) -> dict | None:
    """{"text", "source": model|fallback|name, "options", "turned_down", "problems", "usage"} for the issue's top
    pick, or None with no picks. A failed call falls back to the headline and is recorded in llm (the run's
    topic_mail.LLMCheck), which holds the send; only the spending limit (spend.CapReached) raises."""
    if not issue.get("picks"):
        return None
    pick = issue["picks"][0]
    options, usage, problems = [], {}, []
    try:
        options, usage = call_model(pick, client)
        if llm is not None:
            llm.ok()
    except spend.CapReached:   # the limit stops the run (digest.main), not a fallback subject
        raise
    except Exception as exc:   # the draft keeps the shortened headline; the failure holds the send
        problems.append(f"{type(exc).__name__}: {exc}"[:300])
        if llm is not None:
            llm.failed("subject", exc)
    text, turned_down = choose(options, pick, issue.get("records"))
    source = "model"
    if text is None:
        text = fallback(pick)
        source = "fallback" if text else "name"
    return {"text": text, "source": source, "options": options, "turned_down": turned_down, "problems": problems,
            "usage": usage}


def for_issue(issue: dict) -> str:
    """The email's subject, from the issue file alone (no model call): the stored subject if it passes ``check``
    again, else the shortened top headline, else the topic name; with no picks, the topic name and
    index_no_picks."""
    picks = issue.get("picks") or []
    if not picks:
        return full(T["index_no_picks"])
    stored = issue.get("subject") or {}
    # a subject saved before the 2026-11-30 rounding rule ("$100.0M") is shown rounded ("$100M"), then checked
    text = reround(stored.get("text") or "", pick_amounts(picks[0]))
    if text and stored.get("source") == "model" and not check(text, picks[0], issue.get("records")):
        return full(text)
    return full(fallback(picks[0]))


def main(argv=None) -> int:
    """uv run python -m ota_watch.subject data/issues/<date>.json: write a subject for an existing issue and print
    it with the options turned down; writes nothing."""
    import argparse
    import sys
    from pathlib import Path

    ap = argparse.ArgumentParser(prog="ota_watch.subject")
    ap.add_argument("issue", type=Path)
    a = ap.parse_args(argv)
    issue = json.loads(a.issue.read_text())
    r = write(issue)
    print(json.dumps({"subject": full(r["text"]) if r else full(T["index_no_picks"]), **(r or {})},
                     indent=1, ensure_ascii=False), file=sys.stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
