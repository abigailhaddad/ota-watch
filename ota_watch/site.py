"""Build the static site (site/dist) from data/issues/*.json.

    index.html          every weekly issue, newest first
    issues/<date>.html  one page per issue
    about.html          what this is, the caveats
    feed.xml            RSS 2.0, full content of the last FEED_ITEMS issues
    style.css, 404.html

No JavaScript, no cookies, no external assets. Every value from FPDS is
HTML-escaped; links are kept only if they are plain http(s) URLs.

Usage: uv run python -m ota_watch.site --out site/dist
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import re
import shutil
import sys
import urllib.parse
from email.utils import format_datetime
from pathlib import Path

from topic_mail.text import TEXT as TOPIC_MAIL_TEXT

from .config import DATASET_URL, HF_REPO_ID, ISSUE_URL, PROJECT_URL, SITE_URL
from .digest import ISSUES, money, shown

FPDS_URL = "https://www.fpds.gov/"
from .opening import kept_text
from .settings import CONFIG

T = CONFIG["text"]   # every word the site shows (config/ota-watch.yaml)
# the how-this-is-made line's words are the newsletter footer's, in topic-mail's text.yaml (footer:)
FOOTER = TOPIC_MAIL_TEXT["footer"]
TITLE = T["name"]
TAGLINE = T["tagline"]
FEED_ITEMS = 20


def e(s) -> str:
    return html.escape("" if s is None else str(s), quote=True)


def safe_url(u) -> str | None:
    u = str(u or "").strip()
    return u if re.match(r"^https?://[^\s<>\"']+$", u) else None


def link(u, text) -> str:
    u = safe_url(u)
    return f'<a href="{e(u)}">{e(text)}</a>' if u else e(text)


def date_label(d: str) -> str:
    x = dt.date.fromisoformat(d)
    return f"{x:%B} {x.day}, {x.year}"


def page(title: str, body: str, *, root: str = "", home: bool = False) -> str:
    past = "" if home else f'<a href="{root}index.html">{T["nav_past"]}</a> '
    past_footer = "" if home else f'<a href="{root}index.html">{T["nav_past"]}</a> · '
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(title)}</title>
<meta name="description" content="{e(TAGLINE)}">
<meta name="referrer" content="no-referrer">
<link rel="stylesheet" href="{root}style.css">
<link rel="alternate" type="application/rss+xml" title="{e(TITLE)}" href="{root}feed.xml">
</head>
<body>
<header class="site"><a class="brand" href="{root}index.html">{e(TITLE)}</a>
<nav>{past}<a href="{root}about.html">{T["nav_about"]}</a> <a href="{root}feed.xml">{T["nav_rss"]}</a></nav>
</header>
<main>
{body}
</main>
<footer class="site"><p>{T["footer"]}
<a href="{root}about.html">{T["nav_about"]}</a> · {past_footer}<a href="{root}feed.xml">{T["nav_rss"]}</a> ·
<a href="{DATASET_URL}">{T["footer_dataset"]}</a> ·
<a href="{ISSUE_URL}">{T["footer_report"]}</a></p></footer>
</body>
</html>
"""


FACT_FIELDS = ["vendor", "contracting_agency", "contracting_office", "competed", "agreement_type", "action_type"]


def facts_line(r: dict) -> str:
    bits = [r.get("vendor") or T["no_vendor"]] + [r.get(f) for f in FACT_FIELDS[1:]]
    return " · ".join(e(b) for b in bits if b)


def shared_facts(recs: list[dict]) -> str:
    """A grouped pick's fact line: only the values all its records share, and
    the number of vendors when they differ."""
    if len(recs) == 1:
        return facts_line(recs[0])
    vendors = {r.get("vendor") for r in recs}
    bits = [next(iter(vendors)) or T["no_vendor"] if len(vendors) == 1 else T["n_vendors"].format(n=len(vendors))]
    bits += [recs[0].get(f) for f in FACT_FIELDS[1:] if len({r.get(f) for r in recs}) == 1]
    return " · ".join(e(b) for b in bits if b)


def source_url(r: dict) -> str:
    """FPDS's public feed for this award number (XML: the base award and its
    modifications). The search links FPDS's own feed carries now redirect to
    SAM.gov without showing the record (checked 2026-10-22), so they are not used."""
    q = urllib.parse.quote(f'PIID:"{r.get("piid") or ""}"')
    return f"https://www.fpds.gov/ezsearch/FEEDS/ATOM?FEEDNAME=PUBLIC&q={q}"


def record_ref(r: dict) -> str:
    mod = r.get("mod") or "0"
    what = T["record_new"] if mod == "0" else T["record_mod"].format(mod=e(mod)) + (f" ({e(r['mod_reason'].lower())})" if r.get("mod_reason") else "")
    return T["record_ref"].format(piid=e(r.get('piid')), what=what, signed=e(r.get('signed')),
                                  money=e(money(r.get('obligated'))), link=link(source_url(r), T["record_link"]))


GROUP_LIST_MAX = 3  # a pick with more records than this lists them on the every-record page, not the issue page


def pick_html(n: int, p: dict, date: str | None = None) -> str:
    recs = p["records"]
    group = T["group_count"].format(n=len(recs), money=e(money(p["obligated_total"])))
    out = [f'<article class="pick"><h2><span class="rank">{n}.</span> {e(shown(p, "headline"))}</h2>',
           f'<p class="facts">{shared_facts(recs)}</p>',
           f'<p>{e(shown(p, "why"))}</p>',
           f'<blockquote><p>“{e(p["quote"])}”</p><footer>{T["quote_source"].format(piid=e(p["quote_piid"]))}</footer></blockquote>']
    if len(recs) == 1:
        out.append(f'<p class="meta">{record_ref(recs[0])}</p>')
    elif len(recs) <= GROUP_LIST_MAX:
        items = "".join(f"<li>{e(r.get('vendor'))}: {record_ref(r)}</li>" for r in recs)
        out.append(f'<p class="meta">{group}</p>'
                   f'<ul class="meta">{items}</ul>')
    else:   # a large group: its records, each with its FPDS link, are on the week's every-record page
        piids = ", ".join(e(r.get("piid")) for r in recs)
        out.append(f'<p class="meta">{group} {piids}. '
                   + T["group_on_all_page"].format(href=f"{e(date)}-all.html") + '</p>' if date else
                   f'<p class="meta">{group} {piids}.</p>')
    out.append("</article>")
    return "\n".join(out)


# A statutory or regulatory citation, with its lead-in ("PURSUANT TO 10 UNITED STATES CODE 4817(F)",
# "under 10 U.S.C. 4022(a)(1)", "FAR 6.302-1"), so a cut description does not stop in the middle of one.
_CITATION = re.compile(
    r"(?:\b(?:PURSUANT TO|UNDER|IAW|IN ACCORDANCE WITH|AUTHORIZED BY)\s+)?"
    r"(?:\b\d+\s+(?:U\.?\s?S\.?\s?C\.?|UNITED STATES CODE|C\.?F\.?R\.?)\s*(?:SEC(?:TION|\.)?\s*|§+\s*)?"
    r"|\b(?:FAR|DFARS)\s+(?:PART\s+)?|\bSECTION\s+)\d+[\w.\-]*(?:\s?\([0-9A-Za-z]{1,4}\))*", re.I)
CITATION_ROOM = 80   # how far past the cut a citation may run to finish


def cut_description(desc: str, n: int) -> str:
    """``desc`` cut to about ``n`` characters at a word boundary, ending in an ellipsis (2026-11-30; it was cut
    mid-word: "... ISSUED PURSU..."). A citation that starts before the cut runs to its end, up to CITATION_ROOM
    more characters."""
    if len(desc) <= n:
        return desc
    end = n - 1
    for m in _CITATION.finditer(desc):
        if m.start() < end < m.end() or end <= m.start() < end + 1:
            if m.end() <= n + CITATION_ROOM:
                end = m.end()
            break
    if end >= len(desc):
        return desc
    if desc[end:end + 1] not in (" ", ""):          # mid-word: back up to the last space
        end = desc.rfind(" ", 0, end + 1) if desc.rfind(" ", 0, end + 1) > 0 else end
    return desc[:end].rstrip(" ,;:-&") + "\u2026"


def row_html(r: dict, desc_chars: int = 220) -> str:
    desc = cut_description(re.sub(r"\s+", " ", r.get("description") or "").strip(), desc_chars)
    return (f"<li>{facts_line(r)}<br>{record_ref(r)}"
            + (f'<br><span class="gist">{e(desc)}</span>' if desc else "") + "</li>")


def window_label(issue: dict) -> str:
    w, s = issue["window"], issue["summary"]
    signed = (T["window_signed"].format(start=date_label(s['signed_from']), end=date_label(s['signed_to']))
              if s.get("signed_from") else "")
    if w["kind"] == "signed":
        return T["window_launch"].format(signed=signed)
    after = date_label(w["first_seen_after"][:10]) if w.get("first_seen_after") else T["window_start"]
    return T["window_weekly"].format(after=after, until=date_label(w['first_seen_to'][:10]), signed=signed)


def issue_content(issue: dict) -> str:
    s = issue["summary"]
    lead = kept_text(issue)   # the checked opening (opening.py), if it passed
    parts = ([f'<p class="lede opening">{e(lead)}</p>'] if lead else []) + [f'<p class="lede">{e(window_label(issue))}</p>']
    if not issue["picks"]:
        parts.append(f"<p>{T['no_picks']}</p>")
    parts += [pick_html(i, p, issue["date"]) for i, p in enumerate(issue["picks"], 1)]
    # the week's counts come after the picks, with the full lists they describe
    parts.append("<p>" + T["week_counts"].format(
        records=f'{s["records"]:,}', new=f'{s["new_awards"]:,}', not_competed=f'{s["new_not_competed"]:,}',
        money_new=e(money(s["obligated_new"])), mods=f'{s["modifications"]:,}',
        money_all=e(money(s["obligated_all"]))) + "</p>")
    top, rest_new, mods = week_lists(issue)
    if top:
        parts.append(f'<section class="all"><h2>{T["top_heading"].format(n=len(top))}</h2>'
                     f'<p class="note">{T["top_note"]}</p>'
                     "<ul>" + "".join(row_html(r, SHORT_DESC) for r in top) + "</ul></section>")
    parts.append('<p class="note">' + T["not_listed"].format(
        rest=f"{rest_new:,}", mods=f"{len(mods):,}", href=f'{e(issue["date"])}-all.html') + "</p>")
    parts.append(how_line(bool(lead or issue["picks"])))
    return "\n".join(parts)


def how_line(claude_wrote: bool) -> str:
    """The last line of every issue (page and feed): a link to the about page (2026-11-28), in the email footer's
    words (topic-mail's text.yaml). "Written with Claude." only when Claude wrote something in the issue (picks or
    the opening)."""
    link = f'<a href="{e(SITE_URL)}/about">{FOOTER["how"]}</a> · <a href="{e(PROJECT_URL)}">{FOOTER["code"]}</a>'
    return f'<p class="note how">{FOOTER["claude"] if claude_wrote else ""}{link}</p>'


WEEK_TOP = 5       # the issue page lists this many new records (largest obligation first, picks left out)
SHORT_DESC = 120   # ... with their description cut at this length; the all-records page has 220


def _is_new(r: dict) -> bool:
    return (r.get("mod") or "0") == "0"


def week_lists(issue: dict) -> tuple[list[dict], int, list[dict]]:
    """(the new records the issue page lists, how many other new records it leaves out, the modifications).
    Records in a pick are not listed again. issue["records"] is already sorted new first, largest first."""
    key = lambda r: (r.get("piid"), r.get("mod"), r.get("parent_piid"))  # noqa: E731
    picked = {key(r) for p in issue.get("picks") or [] for r in p["records"]}
    new = [r for r in issue["records"] if _is_new(r)]
    others = sorted((r for r in new if key(r) not in picked), key=lambda r: -abs(r.get("obligated") or 0))
    mods = [r for r in issue["records"] if not _is_new(r)]
    return others[:WEEK_TOP], len(others) - len(others[:WEEK_TOP]), mods


def all_records_content(issue: dict) -> str:
    new = [r for r in issue["records"] if _is_new(r)]
    mods = [r for r in issue["records"] if not _is_new(r)]
    parts = [f'<p class="lede">{e(window_label(issue))}</p>',
             f'<section class="all"><h2>{T["all_new_heading"].format(n=len(new))}</h2>'
             + ("<ul>" + "".join(row_html(r) for r in new) + "</ul>" if new else f"<p>{T['all_none']}</p>") + "</section>"]
    if mods:
        parts.append(f'<section class="all"><h2>{T["all_mods_heading"].format(n=len(mods))}</h2>'
                     + "<ul>" + "".join(row_html(r) for r in mods) + "</ul></section>")
    parts.append(f'<p class="note">{T["all_note"]}</p>')
    return "\n".join(parts)


def all_records_page(issue: dict) -> str:
    d = issue["date"]
    body = (f'<p class="dateline"><a href="{e(d)}.html">{T["all_back"].format(name=e(TITLE), date=e(date_label(d)))}</a></p>'
            f'<h1>{T["all_heading"].format(date=e(date_label(d)))}</h1>\n' + all_records_content(issue))
    return page(T["all_title"].format(name=TITLE, date=date_label(d)), body, root="../")


def issue_page(issue: dict, prev: str | None, nxt: str | None) -> str:
    nav = ([f'<a href="{e(prev)}.html">{T["older"]}</a>'] if prev else []) + \
          ([f'<a href="{e(nxt)}.html">{T["newer"]}</a>'] if nxt else [])
    heading = T["issue_heading"].format(name=e(TITLE), date=e(date_label(issue["date"])))
    body = (f'<p class="dateline">{e(date_label(issue["date"]))}</p><h1>{heading}</h1>\n'
            + issue_content(issue) + (f'\n<p class="pager">{" · ".join(nav)}</p>' if nav else ""))
    return page(T["issue_title"].format(name=TITLE, date=date_label(issue['date'])), body, root="../")


def index_page(issues: list[dict]) -> str:
    rows = []
    for i in reversed(issues):
        top = shown(i["picks"][0], "headline") if i["picks"] else T["index_no_picks"]
        count = T["index_count"].format(records=f'{i["summary"]["records"]:,}', picks=len(i["picks"]))
        rows.append(f'<li><span class="date">{e(date_label(i["date"]))}</span> '
                    f'<a href="issues/{e(i["date"])}.html">{e(top)}</a> '
                    f'<span class="count">{count}</span></li>')
    lst = '<ul class="weeks">' + "".join(rows) + "</ul>" if rows else f"<p>{T['index_empty']}</p>"
    return page(TITLE, f'<h1>{e(TITLE)}</h1>\n<p class="lede">{e(TAGLINE)}. '
                       f'<a href="about.html">{T["nav_about"]}</a> · <a href="feed.xml">{T["index_rss"]}</a></p>\n{lst}', home=True)


def about_page() -> str:
    # 2026-11-28: one sentence on what is covered and from where, then one link per pipeline step. Models, counts
    # and thresholds live in the linked files, not here (tests/test_about.py checks).
    src = f"{PROJECT_URL}/blob/main"
    digest, opening = f"{e(src)}/ota_watch/digest.py", f"{e(src)}/ota_watch/opening.py"
    body = f"""<h1>{T["about_heading"].format(name=e(TITLE))}</h1>
<p>{T["about_intro"].format(fpds=FPDS_URL)}</p>
<ul>
<li>{T["about_data"].format(fpds=FPDS_URL, dataset_url=e(DATASET_URL), hf_repo=e(HF_REPO_ID))}</li>
<li>{T["about_selection"].format(digest=digest)}</li>
<li>{T["about_claude"].format(config=f"{e(src)}/config/ota-watch.yaml")}</li>
<li>{T["about_checks"].format(digest=digest, opening=opening)}</li>
</ul>"""
    return page(T["about_title"].format(name=TITLE), body)


def feed_xml(issues: list[dict]) -> str:
    x = lambda s: html.escape("" if s is None else str(s), quote=False)  # noqa: E731
    newest = list(reversed(issues))[:FEED_ITEMS]
    built = max((dt.datetime.fromisoformat(i["built_at"]) for i in newest), default=dt.datetime(2026, 10, 22, tzinfo=dt.timezone.utc))
    out = ['<?xml version="1.0" encoding="UTF-8"?>', '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">',
           "<channel>", f"<title>{x(TITLE)}</title>", f"<link>{SITE_URL}/</link>",
           f"<description>{x(T['feed_description'].format(tagline=TAGLINE))}</description>",
           "<language>en-us</language>", f'<atom:link href="{SITE_URL}/feed.xml" rel="self" type="application/rss+xml"/>',
           f"<lastBuildDate>{format_datetime(built.astimezone(dt.timezone.utc), usegmt=True)}</lastBuildDate>"]
    for i in newest:
        url = f"{SITE_URL}/issues/{i['date']}"
        t = dt.datetime.fromisoformat(i["built_at"]).astimezone(dt.timezone.utc)
        out += ["<item>", f"<title>{x(T['issue_heading'].format(name=TITLE, date=date_label(i['date'])))}</title>", f"<link>{url}</link>",
                f'<guid isPermaLink="true">{url}</guid>', f"<pubDate>{format_datetime(t, usegmt=True)}</pubDate>",
                f"<description>{x(issue_content(i))}</description>", "</item>"]
    return "\n".join(out + ["</channel>", "</rss>"]) + "\n"


CSS = """:root{--bg:#fbfbf8;--fg:#1d1d1f;--muted:#5f6368;--line:#e2e1da;--accent:#1d4ed8;--quote:#f1f1ec}
@media (prefers-color-scheme: dark){:root{--bg:#141414;--fg:#e8e6e1;--muted:#a3a19c;--line:#2e2d2a;--accent:#7aa2ff;--quote:#1f1e1c}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:17px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif}
header.site,main,footer.site{max-width:46rem;margin:0 auto;padding:0 16px}
header.site{display:flex;flex-wrap:wrap;gap:.5rem 1.5rem;align-items:baseline;justify-content:space-between;padding-top:1rem;padding-bottom:.75rem;border-bottom:1px solid var(--line)}
.brand{font-weight:800;font-size:1.2rem;text-decoration:none;color:var(--fg)}
nav a{margin-right:1rem;color:var(--muted)}
a{color:var(--accent);overflow-wrap:anywhere}
h1{font-size:1.6rem;line-height:1.25;margin:1.5rem 0 .75rem}
h2{font-size:1.2rem;line-height:1.3;margin:2rem 0 .5rem}
summary h2{display:inline}
summary{cursor:pointer;margin:2rem 0 .5rem}
.rank,.meta,.dateline,.note,.count,.date,.gist{color:var(--muted)}
.facts{font-weight:600;margin:.25rem 0}
.meta{font-size:.95rem}
ul.meta{padding-left:1.1rem}
.dateline{margin:1.5rem 0 0;font-size:.95rem}
blockquote{margin:.75rem 0;padding:.5rem 1rem;background:var(--quote);border-left:3px solid var(--accent)}
blockquote p{margin:0}
blockquote footer{color:var(--muted);font-size:.9rem;margin-top:.25rem}
.pick{border-bottom:1px solid var(--line);padding-bottom:1rem}
.all ul,.weeks{padding-left:1.1rem}
.all li{margin:.5rem 0;font-size:.95rem}
.weeks li{margin:.6rem 0}
.date{display:block;font-size:.9rem}
.count{font-size:.9rem;white-space:nowrap}
.note,.gist{font-size:.9rem}
.pager{margin:2rem 0}
footer.site{margin-top:3rem;padding-top:1rem;padding-bottom:2rem;border-top:1px solid var(--line);color:var(--muted);font-size:.9rem}
"""


def load_issues(d: Path = ISSUES) -> list[dict]:
    return [json.loads(p.read_text()) for p in sorted(d.glob("*.json"))]


def build(issues: list[dict], out: Path) -> list[str]:
    out = Path(out)
    if out.name != "dist":
        raise SystemExit(f"refusing to wipe {out}: the output directory must be named dist")
    issues = sorted(issues, key=lambda i: i["date"])
    if out.exists():
        shutil.rmtree(out)
    (out / "issues").mkdir(parents=True)
    files = {"index.html": index_page(issues), "about.html": about_page(), "feed.xml": feed_xml(issues),
             "style.css": CSS, "404.html": page(T["not_found_title"].format(name=TITLE),
                                                f'<h1>{T["not_found"]}</h1><p><a href="/index.html">{T["nav_past"]}</a></p>', root="/")}
    for k, i in enumerate(issues):
        prev = issues[k - 1]["date"] if k > 0 else None
        nxt = issues[k + 1]["date"] if k + 1 < len(issues) else None
        files[f"issues/{i['date']}.html"] = issue_page(i, prev, nxt)
        files[f"issues/{i['date']}-all.html"] = all_records_page(i)
    for rel, text in files.items():
        (out / rel).write_text(text, encoding="utf-8")
    return sorted(files)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="ota_watch.site")
    p.add_argument("--out", type=Path, required=True, help="output directory, wiped first (must be named dist)")
    a = p.parse_args(argv)
    files = build(load_issues(), a.out)
    print(f"site: {len(files)} files -> {a.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
