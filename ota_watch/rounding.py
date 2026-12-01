"""Dollar rounding for the newsletter and site (Federal Data Stories rule, 2026-11-30).

|x| under $9.95M: millions with one decimal, ".0" dropped ($4.7M, $5M, $9.9M). From there to under $999.5M: whole
millions ($10M, $136M from $135.6M, $999M). From $999.5M: billions with one decimal, ".0" dropped (2026-12-01)
($1B, $1.1B from $1.05B, $1.5B from $1.53B, $264.8B, $40B). Half-up on the decimal value, not float round() (1.05
would become 1.0).
Under $1M is not covered: callers keep their own format. Copied per repo (no cross-repo import).
"""
from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal


def _q(d: Decimal, places: int) -> Decimal:
    return d.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


def _s(d: Decimal) -> str:
    s = f"{d:f}"
    return s.rstrip("0").rstrip(".") if "." in s else s


def round_money_parts(x: float) -> tuple[str, str, str]:
    """(sign, number, unit) with unit "M" or "B", for |x| >= 1e6: 135.6e6 -> ("", "136", "M")."""
    sign = "-" if x < 0 else ""
    a = abs(Decimal(repr(float(x))))
    m1 = _q(a / Decimal(10**6), 1)
    if m1 < 10:
        return sign, _s(m1), "M"
    m0 = _q(a / Decimal(10**6), 0)
    if m0 < 1000:
        return sign, _s(m0), "M"
    return sign, _s(_q(a / Decimal(10**9), 1)), "B"


_FIG = re.compile(r"\$\s?([\d,]+(?:\.\d+)?)\s*(billion|million|[BM])\b", re.I)


def misrounded(text: str) -> list[str]:
    """$ figures in millions or billions whose shape breaks the rule, whatever amount they stand for: "$100.0M",
    "$315.7 million", "$5.0M", "$0.5B", "$1.50B", "$1.53B", "$1,200M". (Only quotes from documents may carry these.)"""
    out = []
    for m in _FIG.finditer(text or ""):
        num, unit = m.group(1).replace(",", ""), m.group(2).lower()[0]
        val = Decimal(num) * (10**6 if unit == "m" else 10**9)
        sign, want, wunit = round_money_parts(float(val))
        if (num, unit) != (want, wunit.lower()):
            out.append(m.group(0))
    return out
