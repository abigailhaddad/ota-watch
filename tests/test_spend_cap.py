"""Reaching the Claude spending limit fails the run and nothing is saved or sent (Abigail, Dec 1, 2026): no issue
file, so nothing is committed, deployed or emailed, and no note. Both ways of reaching it count: the worst-case
estimate before a call (refused up front) and the running tally of what the calls cost. digest.main exits
spend.CAP_EXIT (4), so the workflow's digest step fails, the later steps (commit, site, email) don't run, and the
notify job opens an issue. No test calls the API: the client is a fake that returns fixed answers and usage."""
import json
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
import yaml

from ota_watch import collect, digest, opening, spend
from ota_watch import subject as S

ROOT = Path(__file__).resolve().parent.parent
ROW = {"key": "k1", "piid": "W1", "mod": "0", "first_seen": "2026-11-25T00:00:00+00:00", "signed": "2026-08-01",
       "obligated": "49400000", "vendor": "COUNTY OF OSCEOLA", "contracting_agency": "DEPT OF THE ARMY",
       "description": "ADVANCED PACKAGING PROTOTYPE FOR THE COUNTY"}
PICKS = {"picks": [{"indices": [0], "headline": "Army obligates $49M to County of Osceola", "why": "For packaging.",
                    "quote_index": 0, "quote": "advanced packaging prototype"}]}


class FakeClient:
    """Answers the picks, opening and subject calls in turn; `out[stage]` output tokens each (Opus 5.5 at $20 per
    million: 100,000 tokens = $2.00)."""

    def __init__(self, out=None):
        self.calls, self.out = [], {"picks": 500, "opening": 500, "subject": 200, **(out or {})}
        self.messages = self

    def create(self, *, model, max_tokens, messages, **kw):
        content = messages[0]["content"]
        stage = "subject" if "email subject line" in content else "opening" if "opening paragraph" in content else "picks"
        self.calls.append(stage)
        text = {"picks": json.dumps(PICKS), "opening": json.dumps({"sentences": []}),
                "subject": json.dumps({"options": ["Army obligates $49M to County of Osceola"]})}[stage]
        return NS(stop_reason="end_turn", content=[NS(type="text", text=text)],
                  usage=NS(input_tokens=1_000, output_tokens=self.out[stage]))


@pytest.fixture
def week(tmp_path, monkeypatch):
    monkeypatch.setattr(digest, "ISSUES", tmp_path)
    (tmp_path / "2026-11-23.json").write_text(json.dumps({"date": "2026-11-23", "window": {"first_seen_to": "2026-11-23"}}))
    monkeypatch.setattr(collect, "load", lambda: {"k1": ROW})
    return tmp_path


def test_estimate_over_the_limit_refuses_before_any_call(monkeypatch):
    monkeypatch.setattr(spend, "LEDGER", spend.Ledger(0.10))     # the picks call's worst case alone: 8,000 tokens = $0.16
    c = FakeClient()
    with pytest.raises(spend.CapReached, match="could take Claude spend"):
        digest.call_model([ROW], c)
    assert c.calls == []


def test_running_tally_over_the_limit_raises(monkeypatch):
    monkeypatch.setattr(spend, "LEDGER", spend.Ledger(1.0))
    with pytest.raises(spend.CapReached, match="passed the run's limit"):
        digest.call_model([ROW], FakeClient({"picks": 100_000}))   # the estimate lets it through; it cost $2.00
    assert spend.LEDGER.usd == pytest.approx(2.004)


def test_a_model_with_no_price_is_refused_before_the_call(monkeypatch):
    monkeypatch.setattr(digest, "MODEL", "claude-new-model")       # OTA_MODEL set to a model the table lacks
    c = FakeClient()
    with pytest.raises(spend.CapReached, match="no price"):
        digest.call_model([ROW], c)
    assert c.calls == []


def test_opening_and_subject_do_not_swallow_the_limit(monkeypatch):
    # both turn any other failure into "no opening" / "the shortened headline"; the limit goes through
    issue = digest.build_issue([ROW], PICKS["picks"], {}, date="2026-11-30", window={})
    monkeypatch.setattr(spend, "LEDGER", spend.Ledger(0.0001))
    c = FakeClient()
    with pytest.raises(spend.CapReached):
        opening.write(issue, c)
    with pytest.raises(spend.CapReached):
        S.write(issue, c)
    assert c.calls == []


@pytest.mark.parametrize("cap, out, stops_at", [
    (0.10, {}, []),                                              # refused before the picks call
    (1.00, {"picks": 100_000}, ["picks"]),                       # the picks call's real cost passes it
    (0.18, {"picks": 5_000}, ["picks"]),                         # $0.104 spent: the opening's worst case won't fit
    (1.00, {"opening": 60_000}, ["picks", "opening"]),           # the opening's real cost passes it
    (0.30, {"picks": 10_000, "opening": 4_500}, ["picks", "opening"]),   # $0.298 spent: no room for the subject
])
def test_limit_reached_saves_nothing_and_fails(week, capsys, cap, out, stops_at):
    c = FakeClient(out)
    assert digest.main(["--date", "2026-11-30", "--cap", str(cap)], client=c) == spend.CAP_EXIT == 4
    assert c.calls == stops_at
    assert sorted(p.name for p in week.iterdir()) == ["2026-11-23.json"]   # no new issue file: nothing to commit or send
    assert "::error::SPEND CAP REACHED, nothing sent" in capsys.readouterr().err


def test_under_the_limit_the_issue_records_its_spend(week):
    c = FakeClient()
    assert digest.main(["--date", "2026-11-30"], client=c) == 0
    assert c.calls == ["picks", "opening", "subject"]
    issue = json.loads((week / "2026-11-30.json").read_text())
    assert issue["spend"]["calls"] == 3 and issue["spend"]["cap_usd"] == spend.CAP_USD
    assert issue["spend"]["usd"] == pytest.approx(2 * (0.004 + 0.010) + (0.0001 + 0.0001))


def test_the_workflow_stops_at_a_failed_digest_before_commit_site_and_email():
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "weekly.yml").read_text())
    steps = wf["jobs"]["weekly"]["steps"]
    names = [s.get("name", "") for s in steps]
    i = next(n for n, s in enumerate(steps) if "ota_watch.digest" in s.get("run", ""))
    assert "continue-on-error" not in steps[i]
    for later in ("Commit data", "Build site", "Deploy to Cloudflare Pages", "Email the week's issue (Mondays only)"):
        j = names.index(later)
        assert j > i and "always()" not in str(steps[j].get("if", "")) and "failure()" not in str(steps[j].get("if", ""))
    assert wf["jobs"]["notify"]["if"] == "always()"


def test_prices_and_the_limit_against_observed_spend():
    assert spend.PRICES["claude-opus-5-5"] == (4.0, 20.0) and spend.PRICES["claude-haiku-5-5"] == (0.10, 0.50)
    assert {digest.MODEL, opening.MODEL, S._CFG["model"]} <= set(spend.PRICES)
    # every committed issue's recorded usage, priced: the limit is at least 3x the most any run cost
    most = 0.0
    for f in sorted((ROOT / "data" / "issues").glob("*.json")):
        d = json.loads(f.read_text())
        usd = 0.0
        for u in (d.get("usage"), (d.get("opening") or {}).get("usage"), (d.get("subject") or {}).get("usage")):
            if u:
                pin, pout = spend.PRICES[u["model"]]
                usd += (u["input_tokens"] * pin + u["output_tokens"] * pout) / 1e6
        most = max(most, usd)
    assert 0.45 < most < spend.CAP_USD / 3
