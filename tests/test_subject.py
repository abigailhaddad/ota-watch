"""2026-12-01: the email subject (ota_watch/subject.py): "OTA Watch: <short top item>", no date, checked like a
headline against the top pick, with the shortened headline as the fallback. One test per rule."""
import json
from pathlib import Path

import pytest

from ota_watch import digest, newsletter as N, subject as S

ROOT = Path(__file__).resolve().parent.parent
ISSUES = sorted((ROOT / "data" / "issues").glob("*.json"))
I1123 = json.loads((ROOT / "data" / "issues" / "2026-11-23.json").read_text())
TOP = I1123["picks"][0]   # Army obligates $49.4M to County of Osceola for advanced packaging, ...


def test_prefix_is_the_topic_name_and_no_date():
    assert S.prefix() == "OTA Watch: " and S.room() == 70 - len("OTA Watch: ")


def test_a_good_option_passes():
    assert S.check("Army obligates $49.4M to County of Osceola", TOP) == []


def test_too_long_is_turned_down():
    assert any("longer than" in p for p in S.check("Army obligates $49.4M to County of Osceola " * 2, TOP))


@pytest.mark.parametrize("text", ["Army obligates $49.4M, week of November 23", "Army obligates $49.4M in 2026",
                                  "Army obligates $49.4M on Nov 23", "Army obligates $49.4M on 11/23"])
def test_dates_are_turned_down(text):
    assert any("has a date" in p for p in S.check(text, TOP))


def test_dollar_figure_must_be_a_records_obligation():
    assert any("dollar figure" in p for p in S.check("Army obligates $55M to County of Osceola", TOP))
    assert S.check("Army obligates $49.4 million to County of Osceola", TOP) == []   # same figure, other form


def test_dollar_figure_must_be_the_headlines_when_it_has_one():
    i = json.loads((ROOT / "data" / "issues" / "2026-10-22.json").read_text())
    top = i["picks"][0]   # six agreements, $320.8M; Raytheon's record is $75.12M
    assert any("headline" in p for p in S.check("SDA obligates $75.1M to Raytheon for interceptors", top))
    assert S.check("SDA obligates $320.8M for interceptors", top) == []


def test_a_sum_of_the_picks_records_is_allowed():
    pick = {"headline": "x", "why": "y", "records": [{"obligated": 1_000_000, "vendor": "A"},
                                                     {"obligated": 2_500_000, "vendor": "B"}]}
    assert not any("dollar" in p for p in S.check("X gets $3.5M", pick))
    assert any("dollar" in p for p in S.check("X gets $4.5M", pick))


def test_other_numbers_must_be_in_the_pick():
    assert any("number 7" in p for p in S.check("Army obligates $49.4M for Phase 7", TOP))


def test_names_must_be_in_the_pick():
    assert any("'Pentagon'" in p for p in S.check("Army obligates $49.4M to Pentagon", TOP))
    assert S.check("Army OT obligates $49.4M to Osceola", TOP) == []   # OT is this newsletter's own word


@pytest.mark.parametrize("text", ["Six space agreements get $49.4M", "Army signs 6 agreements worth $49.4M",
                                  "Army obligates $49.4M across 12 prototype orders",
                                  "Army obligates $49.4M to several firms"])
def test_counts_are_turned_down(text):
    assert any("count" in p for p in S.check(text, TOP))


def test_a_dollar_figure_is_not_a_count():
    assert not any("count" in p for p in S.check("Army obligates $49.4M agreements", TOP))


@pytest.mark.parametrize("text", ["Army obligates a massive $49.4M", "Army obligates $49.4M?",
                                  "Army obligates $49.4M!"])
def test_hype_and_marks_are_turned_down(text):
    assert S.check(text, TOP)


def test_claims_are_checked_against_the_weeks_records():
    i = json.loads((ROOT / "data" / "issues" / "2026-11-02.json").read_text())
    top, week = i["picks"][0], i["records"]
    assert S.check("SDA obligates $344.2M to L3Harris, largest this week", top, week) == []   # L3Harris's is
    sierra = {**top, "headline": "SDA obligates $64.1M to Sierra Space", "records": top["records"][1:]}
    assert any("largest" in p for p in S.check("SDA obligates $64.1M to Sierra Space, largest this week", sierra, week))
    assert any("not competed" in p for p in S.check("SDA obligates $344.2M to L3Harris, not competed", top, week))


def test_choose_takes_the_first_option_that_passes_and_strips_a_repeated_prefix():
    text, down = S.choose(["Army obligates $99M to County of Osceola", "OTA Watch: Army obligates $49.4M."], TOP)
    assert text == "Army obligates $49.4M" and down[0]["value"].startswith("Army obligates $99M")


def test_fallback_cuts_the_headline_at_a_word_without_a_dangling_word():
    pick = {"headline": "Army obligates $49.4M to County of Osceola for advanced packaging of the things in"
                        " the place"}
    s = S.fallback(pick)
    assert len("OTA Watch: " + s) <= 70 and s.endswith("…")
    assert s[:-1].split()[-1].lower() not in S._DANGLING


def test_fallback_does_not_end_on_an_ampersand():
    s = S.fallback({"headline": "Uncompeted $25.8M production OT modification to Alvarez & Marsal for Business"})
    assert s == "Uncompeted $25.8M production OT modification to Alvarez…"


def test_fallback_with_a_count_is_the_topic_name_alone():
    pick = {"headline": "Six space-based interceptor agreements get $320.8M in one week"}
    assert S.fallback(pick) is None and S.full(None) == "OTA Watch"


def test_no_picks_says_nothing_picked_out_without_a_date():
    assert N.subject({**I1123, "picks": []}) == "OTA Watch: nothing picked out"


def test_stored_model_subject_is_used_and_checked_again():
    good = {**I1123, "subject": {"text": "Army obligates $49.4M to County of Osceola", "source": "model"}}
    assert N.subject(good) == "OTA Watch: Army obligates $49.4M to County of Osceola"
    bad = {**I1123, "subject": {"text": "Army obligates $99M, week of Nov 23", "source": "model"}}
    assert N.subject(bad) == "OTA Watch: " + S.fallback(TOP)


@pytest.mark.parametrize("f", ISSUES, ids=lambda f: f.stem)
def test_every_committed_issue_has_a_dateless_short_subject(f):
    s = N.subject(json.loads(f.read_text()))
    assert s.startswith("OTA Watch") and len(s) <= 70 and not S.rule_problems(s.removeprefix("OTA Watch: "))


class _Resp:
    def __init__(self, text):
        self.stop_reason = "end_turn"
        self.content = [type("B", (), {"type": "text", "text": text})()]
        self.usage = type("U", (), {"input_tokens": 100, "output_tokens": 20})()


class _Client:
    def __init__(self, text):
        self.calls, self.text = [], text
        self.messages = self

    def create(self, **kw):
        self.calls.append(kw)
        return _Resp(self.text)


def test_write_sends_only_the_top_pick_and_records_usage():
    c = _Client(json.dumps({"options": ["Army obligates $99M to Osceola", "Army obligates $49.4M to Osceola"]}))
    r = S.write(I1123, c)
    assert r["text"] == "Army obligates $49.4M to Osceola" and r["source"] == "model"
    assert r["usage"]["model"] == "claude-haiku-5-5" and len(r["turned_down"]) == 1
    sent = c.calls[0]["messages"][0]["content"]
    assert TOP["headline"] in sent and I1123["picks"][1]["headline"] not in sent
    assert "no date" in sent.lower() and "No counts" in sent


def test_write_never_raises_and_falls_back():
    r = S.write(I1123, _Client("not json"))
    assert r["source"] == "fallback" and r["text"] == S.fallback(TOP) and r["problems"]
    assert S.write({**I1123, "picks": []}, _Client("{}")) is None


def test_email_makes_no_model_call(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("model called")
    monkeypatch.setattr(S, "call_model", boom)
    monkeypatch.setattr(N, "send", lambda *a, **k: {"action": "fake"})
    assert N.main([str(ROOT / "data" / "issues" / "2026-11-23.json"), "--print"]) == 0
    assert N.main([str(ROOT / "data" / "issues" / "2026-11-23.json"), "--mode", "dry-run"]) == 0


def test_digest_build_stores_the_subject(monkeypatch, tmp_path):
    # digest.main: picks (faked), opening (faked), then subject.write on the top kept pick; the issue file has it
    from ota_watch import collect, opening
    monkeypatch.setattr(digest, "ISSUES", tmp_path)
    (tmp_path / "2026-11-23.json").write_text(json.dumps({"date": "2026-11-23", "window": {"first_seen_to": "2026-11-23"}}))
    row = {"key": "k1", "piid": "W1", "mod": "0", "first_seen": "2026-11-25T00:00:00+00:00", "signed": "2026-08-01",
           "obligated": "49400000", "vendor": "COUNTY OF OSCEOLA", "contracting_agency": "DEPT OF THE ARMY",
           "description": "ADVANCED PACKAGING PROTOTYPE FOR THE COUNTY"}
    monkeypatch.setattr(collect, "load", lambda: {"k1": row})
    monkeypatch.setattr(digest, "call_model", lambda rows, client=None: ([{
        "indices": [0], "headline": "Army obligates $49.4M to County of Osceola", "why": "For packaging.",
        "quote_index": 0, "quote": "advanced packaging prototype"}], {"model": "m"}))
    monkeypatch.setattr(opening, "write", lambda issue, client=None: None)
    c = _Client(json.dumps({"options": ["Army obligates $49.4M to County of Osceola"]}))
    assert digest.main(["--date", "2026-11-30"], client=c) == 0
    issue = json.loads((tmp_path / "2026-11-30.json").read_text())
    assert issue["subject"]["text"] == "Army obligates $49.4M to County of Osceola"
    assert issue["subject"]["source"] == "model" and issue["subject"]["usage"]["input_tokens"] == 100
    assert N.subject(issue) == "OTA Watch: Army obligates $49.4M to County of Osceola"
