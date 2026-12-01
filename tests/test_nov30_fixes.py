"""Fixes from the 2026-11-30 review of the 2026-11-23 issue, one test per problem."""
import json
from pathlib import Path

from ota_watch import digest, site

ISSUE = json.loads((Path(__file__).resolve().parent.parent / "data/issues/2026-11-23.json").read_text())
SIIE = next(r for r in ISSUE["records"] if r["piid"] == "HQ0034269E124")


def test_week_counts_put_the_money_with_the_group_it_was_obligated_on():
    html = site.issue_content(ISSUE)
    # $1,179,112,975.70 is all 67 new records; 11 of them were not competed
    assert "67 new agreements, orders or vehicles, $1.18B obligated on them; 11 of the 67 not competed." in html
    assert "not competed; $" not in html and "obligated on them)" not in html


def test_a_vehicle_claim_passes_when_the_record_itself_says_vehicle():
    rows = [SIIE]
    dropped = next(d for d in ISSUE["dropped"] if "US SIIE" in d["headline"])
    pick = {k: dropped[k] for k in ("headline", "why", "quote", "quote_index")} | {"indices": [0], "quote_index": 0}
    pick["why"] = digest.reround(pick["why"], [abs(SIIE["obligated"])])   # saved "$750.0M", before the rounding rule
    assert digest.check_pick(pick, rows) is None
    # still caught when neither the action type nor the description says so
    plain = {**SIIE, "description": "EQUITY INVESTMENT AGREEMENT."}
    assert "vehicle" in digest.claim_problem("A $750M award on an OT vehicle.", [0], [plain])
    assert digest.claim_problem("A new OT IDV.", [0], [SIIE]) == "says 'IDV' but none of its records is"


def test_descriptions_are_cut_at_a_word_and_a_citation_finishes():
    d = SIIE["description"]
    short = site.cut_description(d, 120)
    assert short.endswith("ISSUED PURSUANT TO 10 UNITED STATES CODE 4817(F)…"), short
    assert "PURSU…" not in short and "..." not in short
    long_ = site.cut_description(d, 220)
    assert long_.endswith(" TYPE OF…") and long_[:-1] in d
    assert site.cut_description("A short one.", 120) == "A short one."
    cut = site.cut_description("PROTOTYPE FOR ADVANCED MANUFACTURING OF HYPERSONIC COMPONENTS", 30)
    assert cut == "PROTOTYPE FOR ADVANCED…", cut
    cfr = site.cut_description("AWARDED UNDER 10 U.S.C. 4022(a)(1) FOR A PROTOTYPE PROJECT", 25)
    assert cfr == "AWARDED UNDER 10 U.S.C. 4022(a)(1)…", cfr
    # every record on the week's every-record page ends at a word
    for r in ISSUE["records"]:
        out = site.cut_description(" ".join((r.get("description") or "").split()), 220)
        if out.endswith("…"):
            body = out[:-1]
            full = " ".join(r["description"].split())
            assert full.startswith(body) and full[len(body):len(body) + 1] in (" ", ",", ";", ":", "-", "&", ""), out
