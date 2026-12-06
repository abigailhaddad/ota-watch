"""2026-12-05 rule: any model call that fails after its retries, or a missing ANTHROPIC_API_KEY, holds the week's
send. digest.py records the build's calls under "llm" in the issue file; newsletter.py turns that into a
topic_mail.LLMCheck and send() saves a draft and raises HeldSend instead of sending (exit 3). No network: the
draft save is faked inside topic_mail."""
import datetime as dt
import json
from pathlib import Path

import pytest
import topic_mail.core as core

from ota_watch import collect, digest, opening, subject
from ota_watch import newsletter as N

ROOT = Path(__file__).resolve().parent.parent
ISSUE = json.loads((ROOT / "data" / "issues" / "2026-11-23.json").read_text())
THIS_WEEK = dt.date(2026, 11, 24)


@pytest.fixture
def buttondown(monkeypatch):
    """The real topic_mail.send; its draft save (the only network call on a held send) is faked, and any attempt
    to really send fails the test."""
    seen = []
    real = core.send

    def fake(topic, subject, body, edition, *, mode="draft", llm=None, **kw):
        if mode == "send" and not (llm is not None and llm.problems):
            raise AssertionError("a real send was attempted")
        if mode == "draft" and llm is None:
            seen.append({"mode": mode, "edition": edition, "subject": subject})
            return {"action": "draft", "id": "em_1", "status": "draft", "url": None}
        return real(topic, subject, body, edition, mode=mode, llm=llm, **kw)
    monkeypatch.setattr(core, "send", fake)
    monkeypatch.setattr(N, "send", fake)
    return seen


def write(tmp_path, issue) -> str:
    p = tmp_path / f"{issue['date']}.json"
    p.write_text(json.dumps(issue))
    return str(p)


def test_a_failed_call_at_build_holds_the_send_and_saves_a_draft(tmp_path, buttondown, capsys):
    issue = {**ISSUE, "llm": {"calls": 3, "failed": 1, "missing_key": False,
                              "failures": ["subject: APIStatusError: overloaded"]}}
    assert N.main([write(tmp_path, issue), "--mode", "send"], today=THIS_WEEK) == N.HELD == 3
    assert buttondown == [{"mode": "draft", "edition": "2026-11-23", "subject": N.subject(issue)}]
    err = capsys.readouterr().err
    assert "NOT SENDING" in err and "subject: APIStatusError: overloaded" in err


def test_a_missing_key_at_build_holds_the_send(tmp_path, buttondown, capsys):
    issue = {**ISSUE, "llm": {"calls": 0, "failed": 0, "missing_key": True, "failures": []}}
    assert N.main([write(tmp_path, issue), "--mode", "send"], today=THIS_WEEK) == 3
    assert [c["mode"] for c in buttondown] == ["draft"] and "ANTHROPIC_API_KEY" in capsys.readouterr().err


def test_a_quiet_week_with_no_key_holds_instead_of_sending_nothing_picked(tmp_path, buttondown):
    issue = {**ISSUE, "picks": [], "records": [], "opening": None, "subject": None,
             "llm": {"calls": 0, "failed": 0, "missing_key": True, "failures": []}}
    assert N.main([write(tmp_path, issue), "--mode", "send"], today=THIS_WEEK) == 3
    assert [c["mode"] for c in buttondown] == ["draft"]


def test_an_issue_built_before_the_llm_record_holds_on_an_errored_opening(tmp_path, buttondown):
    issue = {k: v for k, v in ISSUE.items() if k != "llm"}
    issue["opening"] = {"status": "error", "text": None, "sources": [], "problems": ["RuntimeError: boom"], "usage": {}}
    assert N.main([write(tmp_path, issue), "--mode", "send"], today=THIS_WEEK) == 3


def test_a_dropped_opening_or_turned_down_subject_is_not_a_failure():
    issue = {k: v for k, v in ISSUE.items() if k != "llm"}
    issue["opening"] = {"status": "dropped", "problems": ["sentence 'x': hype word"]}
    issue["subject"] = {**(issue.get("subject") or {}), "problems": [], "turned_down": [{"value": "x", "reason": "y"}]}
    assert N.llm_check(issue).problems == []
    assert N.llm_check({**ISSUE, "llm": {"calls": 3, "failed": 0, "missing_key": False, "failures": []}}).problems == []


def test_a_clean_build_reaches_the_send_with_no_problems(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(N, "send", lambda *a, llm=None, mode=None, **k: seen.append((mode, llm.problems)) or {})
    issue = {**ISSUE, "llm": {"calls": 3, "failed": 0, "missing_key": False, "failures": []}}
    assert N.main([write(tmp_path, issue), "--mode", "send"], today=THIS_WEEK) == 0
    assert seen == [("send", [])]


def test_drafts_and_examples_still_build_after_a_failure(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(N, "send", lambda *a, llm=None, mode=None, **k: seen.append((mode, bool(llm.problems))) or {})
    issue = {**ISSUE, "llm": {"calls": 3, "failed": 1, "missing_key": False, "failures": ["opening: boom"]}}
    path = write(tmp_path, issue)
    assert N.main([path], today=THIS_WEEK) == 0
    assert N.main([path, "--example"], today=THIS_WEEK) == 0
    assert seen == [("draft", True), ("draft", True)]


ROW = {"key": "k1", "piid": "W1", "mod": "0", "first_seen": "2026-11-25T00:00:00+00:00", "signed": "2026-08-01",
       "obligated": "49400000", "vendor": "COUNTY OF OSCEOLA", "contracting_agency": "DEPT OF THE ARMY",
       "description": "ADVANCED PACKAGING PROTOTYPE FOR THE COUNTY"}
PICK = {"indices": [0], "headline": "Army obligates $49M to County of Osceola", "why": "For packaging.",
        "quote_index": 0, "quote": "advanced packaging prototype"}


class _Boom:
    """A client whose every call fails (the opening's and the subject's)."""
    def __init__(self):
        self.messages = self

    def create(self, **kw):
        raise RuntimeError("overloaded after retries")


@pytest.fixture
def week(monkeypatch, tmp_path):
    monkeypatch.setattr(digest, "ISSUES", tmp_path)
    (tmp_path / "2026-11-23.json").write_text(json.dumps({"date": "2026-11-23", "window": {"first_seen_to": "2026-11-23"}}))
    monkeypatch.setattr(collect, "load", lambda: {"k1": ROW})
    monkeypatch.setattr(digest, "call_model", lambda rows, client=None: ([PICK], {"model": "m"}))
    return tmp_path


def test_digest_records_failed_opening_and_subject_calls_and_keeps_the_fallbacks(week, monkeypatch, capsys):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    assert digest.main(["--date", "2026-11-30"], client=_Boom()) == 0
    issue = json.loads((week / "2026-11-30.json").read_text())
    assert issue["llm"]["failed"] == 2 and issue["llm"]["missing_key"] is False
    assert [f.split(":")[0] for f in issue["llm"]["failures"]] == ["opening", "subject"]
    assert issue["opening"]["status"] == "error" and issue["subject"]["source"] == "fallback"
    assert "email will be held" in capsys.readouterr().err
    assert N.llm_check(issue).problems


def test_digest_records_a_missing_key(week, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(opening, "write", lambda issue, client=None, llm=None: None)
    monkeypatch.setattr(subject, "write", lambda issue, client=None, llm=None: None)
    assert digest.main(["--date", "2026-11-30"]) == 0
    issue = json.loads((week / "2026-11-30.json").read_text())
    assert issue["llm"]["missing_key"] is True and N.llm_check(issue).problems


def test_item_failures_hold_only_past_half_and_a_source_down_holds():
    """topic-mail 0.6.0 fields in the record: this pipeline records none today, but the read-back honours them."""
    base = {"calls": 3, "failed": 0, "missing_key": False, "failures": []}
    one = {**ISSUE, "llm": {**base, "items": 10, "item_failures": ["doc 4: HTTP 404"]}}
    assert N.llm_check(one).problems == [] and N.llm_check(one).notes == ["doc 4: HTTP 404"]
    most = {**ISSUE, "llm": {**base, "items": 4, "item_failures": ["a: x", "b: x", "c: x"]}}
    assert N.llm_check(most).problems
    down = {**ISSUE, "llm": {**base, "sources_down": ["usaspending mirror: HTTP 503"]}}
    assert "couldn't be read" in N.llm_check(down).problems[0]
    api = {**ISSUE, "llm": {**base, "failed": 1, "failures": ["subject: APIStatusError: credit balance too low"]}}
    assert N.llm_check(api).problems


def test_model_calls_go_through_topic_mails_retrying_client(monkeypatch):
    import topic_mail
    built = []

    class _Fake:
        def __init__(self, **kw):
            built.append(kw)
            self.messages = self

        def create(self, **kw):
            raise RuntimeError("stop here")

    monkeypatch.setattr(topic_mail, "anthropic_client", lambda **kw: _Fake(**kw))
    monkeypatch.setenv("ANTHROPIC_WORKSPACE_ID", "wrk_1")
    for call in (lambda: digest.call_model([ROW]), lambda: opening.call_model("facts"), lambda: subject.call_model(PICK)):
        with pytest.raises(Exception):
            call()
    assert len(built) == 3 and all(b == {"default_headers": {"anthropic-workspace-id": "wrk_1"}} for b in built)


def _held_issue(day="2026-11-30"):
    return {"date": day, "window": {"kind": "first_seen", "first_seen_after": "2026-11-23", "first_seen_to": day},
            "llm": {"calls": 3, "failed": 1, "missing_key": False, "failures": ["subject: overloaded"]}}


def test_same_day_retry_rebuilds_a_held_unsent_issue_with_the_same_date_and_window(week, monkeypatch):
    (week / "2026-11-30.json").write_text(json.dumps(_held_issue()))
    monkeypatch.setattr("topic_mail.core.find_edition", lambda topic, edition, api_key=None: [{"status": "draft"}])
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(opening, "write", lambda issue, client=None, llm=None: None)
    monkeypatch.setattr(subject, "write", lambda issue, client=None, llm=None: None)
    assert digest.main(["--date", "2026-11-30"]) == 0
    issue = json.loads((week / "2026-11-30.json").read_text())
    assert issue["window"]["first_seen_after"] == "2026-11-23" and not N.llm_check(issue).problems
    assert sorted(p.name for p in week.iterdir()) == ["2026-11-23.json", "2026-11-30.json"]


def test_retry_builds_nothing_when_the_email_went_out_or_the_lookup_fails(week, monkeypatch):
    (week / "2026-11-30.json").write_text(json.dumps(_held_issue()))
    monkeypatch.setattr(digest, "call_model", lambda *a, **k: pytest.fail("built again"))
    monkeypatch.setattr("topic_mail.core.find_edition", lambda topic, edition, api_key=None: [{"status": "sent"}])
    assert digest.main(["--date", "2026-11-30"]) == 0

    def down(*a, **k):
        raise RuntimeError("no BUTTONDOWN_API_KEY")
    monkeypatch.setattr("topic_mail.core.find_edition", down)
    assert digest.main(["--date", "2026-11-30"]) == 0
    clean = _held_issue() | {"llm": {"calls": 3, "failed": 0, "missing_key": False, "failures": []}}
    (week / "2026-11-30.json").write_text(json.dumps(clean))
    monkeypatch.setattr("topic_mail.core.find_edition", lambda *a, **k: pytest.fail("looked up a clean issue"))
    assert digest.main(["--date", "2026-11-30"]) == 0
