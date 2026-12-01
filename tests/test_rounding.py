"""2026-11-30: Federal Data Stories dollar rule. Under $10M one decimal (".0" dropped), $10M to under $1B whole
millions, $1B and up billions with one decimal (2026-12-01); half-up. The code's figures follow it, a model figure
passes only written out in full or rounded this way, and model text saved before the rule is shown rounded."""
import pytest

from ota_watch import digest
from ota_watch.digest import Figure, dollar_figures, fits, money, reround
from ota_watch.rounding import misrounded, round_money_parts


@pytest.mark.parametrize("x,want", [
    (9_940_000, "$9.9M"), (9_949_999, "$9.9M"), (9_950_000, "$10M"),   # 9.95 rounds up to 10.0: whole millions
    (10_000_000, "$10M"), (10_400_000, "$10M"), (10_500_000, "$11M"),  # half up, not banker's
    (135_600_000, "$136M"), (135_655_572.8, "$136M"), (100_000_000, "$100M"), (5_000_000, "$5M"), (4_700_000, "$4.7M"),
    (1_000_000, "$1M"), (999_400_000, "$999M"), (999_499_999, "$999M"), (999_500_000, "$1B"), (999_600_000, "$1B"),
    (1_050_000_000, "$1.1B"),                                          # float round(1.05, 1) would give 1.0
    (1_005_000_000, "$1B"), (1_200_000_000, "$1.2B"), (63_550_000_000, "$63.6B"), (264_834_000_000, "$264.8B"),
    (1_533_124_563, "$1.5B"), (2_200_000_000, "$2.2B"), (40_000_000_000, "$40B"), (1_179_112_975.7, "$1.2B"),
    (-46_100_000, "-$46M"), (-845_200_000, "-$845M"),
    (950_000, "$950,000"), (-132_493, "-$132,493"), (0, "$0"),       # under $1M: unchanged, to the dollar
])
def test_money(x, want):
    assert money(x) == want


def test_parts():
    assert round_money_parts(315.7e6) == ("", "316", "M") and round_money_parts(-1.05e9) == ("-", "1.1", "B")


@pytest.mark.parametrize("text,amount,ok", [
    ("$316M", 315_700_000, True), ("$316 million", 315_700_000, True), ("$315,700,000", 315_700_000, True),
    ("$315.7M", 315_700_000, False), ("$300M", 315_700_000, False), ("$0.32 billion", 315_700_000, False),
    ("$315,000,000", 315_700_000, False),                              # in full means to the dollar
    ("$4.7M", 4_712_345, True), ("$4.71M", 4_712_345, False), ("$5M", 4_712_345, False),
    ("$10M", 9_950_000, True), ("$9.9M", 9_949_999, True), ("$10M", 9_949_999, False),
    ("$1 billion", 999_600_000, True), ("$1B", 999_600_000, True), ("$999.6M", 999_600_000, False),
    ("$1,000M", 999_600_000, False),
    ("$1.1 billion", 1_050_000_000, True), ("$1.0 billion", 1_050_000_000, False), ("$1.05B", 1_050_000_000, False),
    ("$1B", 1_005_000_000, True), ("$1.01 billion", 1_005_000_000, False),
    ("$1.5B", 1_533_124_563, True), ("$1.53B", 1_533_124_563, False), ("$1.50B", 1_533_124_563, False),
    ("$40B", 40e9, True), ("$40.0B", 40e9, False),
    ("$100M", 100_000_000, True), ("$100.0M", 100_000_000, False),
    ("$132,493", 132_493, True), ("$132K", 132_493, True), ("$950K", 949_000, True),   # under $1M: as before
])
def test_fits(text, amount, ok):
    (fig,) = dollar_figures(text)
    assert fits(fig, amount) is ok, (text, amount)


def test_dollar_figures_reads_unit_words_and_letters():
    assert dollar_figures("$316 million and $1.53B and $132,493 and -$46M") == [
        Figure(316e6, "316", "M"), Figure(1.53e9, "1.53", "B"), Figure(132493.0, "132493", ""), Figure(46e6, "46", "M")]


def test_reround_saved_model_text():
    # the 2026-12-01 issue's top pick, written before the rule: $100,000,000 + $17,827,786.90 + $17,827,785.90
    amounts = [100e6, 17_827_786.9, 17_827_785.9, 135_655_572.8]
    h = "WHS uses OT vehicles for three equity investments totaling $135.6M, including $100.0M uncompeted"
    assert reround(h, amounts) == "WHS uses OT vehicles for three equity investments totaling $136M, including $100M uncompeted"
    assert reround("($17.8M) and $17.8 million", amounts) == "($18M) and $18 million"
    assert reround("a -$46.1M deobligation", [46_100_000]) == "a -$46M deobligation"
    assert reround("$999.6 million", [999.6e6]) == "$1 billion"
    assert reround("$4.7M, $9.6M", [4.7e6, 9.6e6]) == "$4.7M, $9.6M"        # under $10M: unchanged
    assert reround("$55M", [49.4e6]) == "$55M"                               # stands for no amount: left as written
    assert reround("$132,493 and $1,234,567", [132_493, 1_234_567]) == "$132,493 and $1,234,567"   # no unit: as is
    already = "Army obligates $49M, $136M and $1.5B"
    assert reround("Army obligates $1.53B", [1_533_124_563]) == "Army obligates $1.5B"      # saved before 2026-12-01
    assert reround(already, [49.4e6, 135.6e6, 1_533_124_563]) == already


def test_misrounded():
    assert misrounded("$100.0M $100M $315.7 million $316 million $5.0M $4.7M $1.50B $1.5B $999.6M $1 billion $1.53B "
                      "$264.8B") == ["$100.0M", "$315.7 million", "$5.0M", "$1.50B", "$999.6M", "$1.53B"]


def test_every_saved_issue_shows_rounded_figures_on_the_site():
    from ota_watch import site
    for f in sorted(digest.ISSUES.glob("*.json")):
        import json
        issue = json.loads(f.read_text())
        html = site.issue_content(issue)
        assert not misrounded(html), (f.stem, misrounded(html))
