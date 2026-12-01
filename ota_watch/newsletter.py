"""Send the week's issue as this project's topic of the Federal Data Stories newsletter (Buttondown, via topic-mail).

    BUTTONDOWN_API_KEY=... uv run python -m ota_watch.newsletter [data/issues/<date>.json] [--mode draft|send|dry-run]
        [--example] [--preview-to me@x] [--print]

The issue defaults to the newest file in data/issues/. The email is built from the issue file alone and reuses its
checked text (the picks' headlines and explanations, and the subject written at build time, subject.py); it makes
no model call. Every word of it is in text: in
config/ota-watch.yaml. topic_mail sends only to subscribers tagged with text.name, always saves and checks a draft
first, and never sends the same edition (the issue date) twice, so a rerun is safe.

--example labels the draft with text.email_example and gives it its own edition, so it never counts as the week's.
A send of an issue from an earlier week is held: it is saved as a draft, the reason goes to stderr, and the exit
code is 3 (topic_mail.HELD_EXIT) so the workflow run fails and its notify job opens an issue.

Named newsletter.py, not email.py, so it can never shadow the standard library's email package.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

from topic_mail import HELD_EXIT, footer, send

from .config import PROJECT_URL, SITE_URL
from .digest import ISSUES, same_week, shown
from .site import GROUP_LIST_MAX, T, TITLE, source_url
from .subject import for_issue as subject_for

TOPIC = TITLE   # the Buttondown tag: text.name in config/ota-watch.yaml, the same as the hub's site.yaml tag
HELD = HELD_EXIT   # 3: exit code when a send was held and saved as a draft instead


def md(s) -> str:
    return str(s or "").replace("*", "\\*").replace("_", "\\_").replace("[", "\\[").replace("]", "\\]")


def ids(p: dict, all_url: str) -> str:
    """The pick's record numbers, each linked to its FPDS record; a large group links the rest to the week's
    every-record page."""
    recs = p["records"]
    links = [f"[{md(r.get('piid'))}]({source_url(r)})" for r in recs[:GROUP_LIST_MAX]]
    out = ", ".join(dict.fromkeys(links))   # a pick can hold several records under one PIID
    rest = len(recs) - GROUP_LIST_MAX
    return out + (T["email_and_rest"].format(n=rest, records="record" if rest == 1 else "records", url=all_url)
                  if rest > 0 else "")


def subject(issue: dict) -> str:
    # 2026-12-01: "<name>: <short top item>", no date: the checked subject written at build time (subject.py),
    # else the top headline shortened; never a count (house rule). No model call here.
    return subject_for(issue)


def body(issue: dict) -> str:
    url = f"{SITE_URL}/issues/{issue['date']}"
    all_url = f"{url}-all"
    out = [T["email_lead"].format(records=f"{issue['summary']['records']:,}"), ""]
    picks = issue["picks"]
    if picks:
        top = picks[0]
        out += [f"## {T['email_top_heading']}", "", f"{ids(top, all_url)} · {md(shown(top, 'headline'))}", "", md(shown(top, "why")), ""]
    else:
        out += [T["no_picks"], ""]
    if picks[1:]:
        out += [f"## {T['email_more_heading']}", ""]
        out += [f"- {ids(p, all_url)} · {md(shown(p, 'headline'))}" for p in picks[1:]]
        out.append("")
    over = issue.get("picks_over_cap") or 0   # digest.build_issue; older issue files have no such field
    if over:
        out += [T["email_over_cap"].format(n=over, picks="pick" if over == 1 else "picks",
                                           max=issue.get("max_picks") or len(picks)), ""]
    out += [T["email_everything"].format(url=url, all_url=all_url), ""]
    # the last line: topic_mail's footer, linking this site's about page; "Written with Claude." only with picks
    out.append(footer(f"{SITE_URL}/about", PROJECT_URL, claude=bool(picks)))
    return "\n".join(out)


def newest_issue() -> Path:
    files = sorted(ISSUES.glob("*.json"))
    if not files:
        raise SystemExit(f"no issue files in {ISSUES}")
    return files[-1]


def main(argv=None, today: dt.date | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ota_watch.newsletter")
    ap.add_argument("issue", type=Path, nargs="?", help="issue file (default: the newest in data/issues/)")
    ap.add_argument("--mode", choices=("dry-run", "draft", "send"), default="draft")
    ap.add_argument("--example", action="store_true", help="a labelled draft with its own edition; never sends")
    ap.add_argument("--preview-to", action="append", default=[], metavar="EMAIL",
                    help="also email a test copy of the draft to this address (repeatable)")
    ap.add_argument("--print", action="store_true", help="print the email and exit")
    a = ap.parse_args(argv)
    if a.example and a.mode == "send":
        ap.error("--example never sends")
    issue = json.loads((a.issue or newest_issue()).read_text())
    subj, text = subject(issue), body(issue)
    if a.print:
        print(subj + "\n\n" + text)
        return 0
    mode, held = a.mode, False
    today = today or dt.datetime.now(dt.timezone.utc).date()
    if mode == "send" and not same_week(issue["date"], today.isoformat()):
        print(f"NOT SENDING; saving a draft: the newest issue is {issue['date']}, not this week's ({today})",
              file=sys.stderr)
        mode, held = "draft", True
    if a.example:
        subj = T["email_example"] + subj
    edition = issue["date"] + ("-example" if a.example else "")
    r = send(TOPIC, subj[:250], text, edition=edition, mode=mode, preview_to=a.preview_to or None)
    print(json.dumps({k: r.get(k) for k in ("action", "id", "status", "url")}))
    return HELD if held else 0


if __name__ == "__main__":
    sys.exit(main())
