"""2026-11-28: the OTA Watch email (ota_watch/newsletter.py), built from a committed issue file, follows the
newsletter's house rules, and hands topic_mail the right topic, edition and mode."""
import datetime as dt
import json
import re
from pathlib import Path

import pytest
from topic_mail import checks

from ota_watch import newsletter as N
from ota_watch.digest import shown
from ota_watch.rounding import misrounded

ROOT = Path(__file__).resolve().parent.parent
ISSUE = ROOT / "data" / "issues" / "2026-11-23.json"
ALL = sorted((ROOT / "data" / "issues").glob("*.json"))


@pytest.fixture
def calls(monkeypatch):
    seen = []

    def fake_send(topic, subject, body, edition, mode="draft", preview_to=None, **kw):
        seen.append({"topic": topic, "subject": subject, "body": body, "edition": edition, "mode": mode,
                     "preview_to": preview_to})
        return {"action": "fake", "id": "em_1", "status": "draft", "url": None}
    monkeypatch.setattr(N, "send", fake_send)
    return seen


def test_topic_is_the_hub_tag():
    # must equal the tag in data-stories src/data_stories/site.yaml exactly, or topic_mail refuses to send
    assert N.TOPIC == "OTA Watch"


@pytest.mark.parametrize("f", ALL, ids=lambda f: f.stem)
def test_house_rules(f):
    issue = json.loads(f.read_text())
    b = N.body(issue)
    lines = b.splitlines()
    assert not [x for x in lines if x.lstrip().startswith(">")], "no quotes"
    for p in issue["picks"]:
        assert p["quote"] not in b, "the FPDS quote stays on the web page"
    assert "## Top item" in lines
    top = shown(issue["picks"][0], "headline")
    assert b.count(N.md(top)) == 1, "the top item is not repeated below"
    lead = lines[0]
    assert len(re.findall(r"\d[\d,.]*", lead)) <= 1, "at most one number in the lead"
    assert not [x for x in lines if x.startswith("#") and re.search(r"\d", x)], "no counts in headings"
    subject = N.subject(issue)
    # 2026-11-30: dollar figures rounded by the rule ($100M, never $100.0M), also in model text saved before it
    assert not misrounded(b) and not misrounded(subject), (misrounded(b), subject)
    # 2026-12-01: no date, no count, the topic name first, at most 70 characters
    assert subject.startswith("OTA Watch") and len(subject) <= 70
    assert not re.search(r"week of|20\d\d|November|October", subject)
    assert not re.search(r"\b(?:two|three|four|five|six|seven|eight|nine|ten)\b", subject, re.I)
    # links show record numbers or short phrases, never a whole headline
    for text in re.findall(r"\[([^\]]+)\]\(", b):
        assert len(text) <= 25 and text not in top, text
    assert not checks.footer_problems(b, "https://ota-watch.abigailhaddad.com/about",
                                      "https://github.com/abigailhaddad/ota-watch", claude=True)


def test_rendered_email_from_a_committed_issue():
    b = N.body(json.loads(ISSUE.read_text()))
    assert b.startswith("479 Other Transaction records showed up in FPDS this week.")
    assert ("[W519TC2492004](https://www.fpds.gov/ezsearch/FEEDS/ATOM?FEEDNAME=PUBLIC&q=PIID%3A%22W519TC2492004%22)"
            " · Army obligates $49M to County of Osceola") in b   # saved "$49.4M", shown rounded (2026-11-30)
    assert "## Also picked out" in b and b.count("\n- [") == 2


def test_a_large_group_links_the_rest_to_the_every_record_page():
    issue = json.loads((ROOT / "data" / "issues" / "2026-11-16.json").read_text())
    big = next(p for p in issue["picks"] if len(p["records"]) > N.GROUP_LIST_MAX)
    s = N.ids(big, "https://x/all")
    rest = len(big["records"]) - N.GROUP_LIST_MAX
    assert rest == 4                                             # the Nov 16 MACH-XL group: 7 records, 3 listed
    assert s.count("](https://www.fpds.gov/") <= N.GROUP_LIST_MAX and s.endswith(" and [4 more records](https://x/all)")


def test_a_group_that_fits_says_nothing_more():
    issue = json.loads((ROOT / "data" / "issues" / "2026-11-16.json").read_text())
    small = next(p for p in issue["picks"] if len(p["records"]) <= N.GROUP_LIST_MAX)
    assert " more record" not in N.ids(small, "https://x/all")


def test_picks_past_the_cap_are_counted_in_the_email():
    issue = json.loads(ISSUE.read_text())
    assert "not shown here" not in N.body(issue)                   # no cut, no note
    b = N.body({**issue, "picks_over_cap": 2, "max_picks": 5})
    assert "The model picked 2 more picks that are not shown here (a limit of 5)." in b


def test_no_picks_has_no_top_item_and_no_claude_line():
    issue = {**json.loads(ISSUE.read_text()), "picks": []}
    b = N.body(issue)
    assert "Top item" not in b and "Nothing picked out this week." in b
    assert not checks.footer_problems(b, "https://ota-watch.abigailhaddad.com/about",
                                      "https://github.com/abigailhaddad/ota-watch", claude=False)


def test_default_is_a_draft_of_the_week(calls):
    assert N.main([str(ISSUE)]) == 0
    assert calls[0]["topic"] == "OTA Watch" and calls[0]["mode"] == "draft" and calls[0]["edition"] == "2026-11-23"
    assert calls[0]["preview_to"] is None


def test_send_of_this_weeks_issue(calls):
    assert N.main([str(ISSUE), "--mode", "send"], today=dt.date(2026, 11, 24)) == 0
    assert calls[0]["mode"] == "send"


def test_send_of_an_old_issue_is_held_as_a_draft_and_fails(calls, capsys):
    # held -> red: the draft is still saved, the run exits non-zero so notify opens an issue
    assert N.main([str(ISSUE), "--mode", "send"], today=dt.date(2026, 11, 30)) == N.HELD == 3
    assert calls[0]["mode"] == "draft"
    assert "NOT SENDING" in capsys.readouterr().err


def test_example_is_a_labelled_draft_with_its_own_edition(calls):
    assert N.main([str(ISSUE), "--example", "--preview-to", "me@example.com"], today=dt.date(2026, 12, 9)) == 0
    c = calls[0]
    assert c["subject"].startswith("[Example] OTA Watch: ") and c["mode"] == "draft"
    assert c["edition"] == "2026-11-23-example" and c["preview_to"] == ["me@example.com"]


def test_example_never_sends(calls):
    with pytest.raises(SystemExit):
        N.main([str(ISSUE), "--example", "--mode", "send"])
    assert calls == []


def test_print_sends_nothing(calls, capsys):
    assert N.main([str(ISSUE), "--print"]) == 0
    assert calls == [] and "## Top item" in capsys.readouterr().out


def test_default_issue_is_the_newest():
    assert N.newest_issue() == ALL[-1]
