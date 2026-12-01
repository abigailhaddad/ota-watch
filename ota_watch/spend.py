"""The run's Claude spending limit (Abigail, Dec 1, 2026).

A digest run (the picks, the opening and the subject: the only Claude calls) may spend at most cap_usd_per_run
(config/ota-watch.yaml spend:). Before each call, check() refuses if the call's worst case (the prompt at
CHARS_PER_TOKEN characters a token, plus every output token max_tokens allows) could take the run past the limit;
after it, add() adds what the call really cost (its usage at prices:) and raises once the total has passed the limit.
Either way CapReached is raised: digest.main stops before the issue file is written, so nothing is saved, committed,
deployed or emailed; it exits CAP_EXIT and the workflow fails, and the notify job opens an issue. No partial issue.
"""
from __future__ import annotations

import math

from .settings import CONFIG

_CFG = CONFIG["spend"]   # config/ota-watch.yaml
PRICES = {m: (float(v[0]), float(v[1])) for m, v in _CFG["prices"].items()}
CAP_USD = float(_CFG["cap_usd_per_run"])
CHARS_PER_TOKEN = 3   # for the up-front estimate; FPDS record lines run nearer 4, so 3 overestimates the input
CAP_EXIT = 4          # digest.main's exit code when the limit is reached


class CapReached(RuntimeError):
    """The run's Claude spending limit was reached, or the next call could pass it."""


def price(model: str) -> tuple[float, float]:
    """USD per million tokens (input, output). A model with no price (OTA_MODEL set to something new) stops the run
    before the call: its cost could not be counted."""
    if model not in PRICES:
        raise CapReached(f"no price for model {model!r} in config/ota-watch.yaml spend.prices, so its cost can't be "
                         f"counted against the limit")
    return PRICES[model]


class Ledger:
    def __init__(self, cap: float = CAP_USD):
        self.cap, self.usd, self.calls = float(cap), 0.0, 0

    def check(self, model: str, prompt: str, max_tokens: int, what: str) -> None:
        pin, pout = price(model)
        est = (math.ceil(len(prompt) / CHARS_PER_TOKEN) * pin + max_tokens * pout) / 1e6
        if self.usd + est > self.cap:
            raise CapReached(f"{what}: the next call (worst case ${est:.3f}) could take Claude spend from "
                             f"${self.usd:.3f} past the run's limit ${self.cap:.2f}")

    def add(self, model: str, usage, what: str) -> None:
        pin, pout = price(model)
        tin = sum(int(getattr(usage, k, 0) or 0) for k in ("input_tokens", "cache_read_input_tokens",
                                                            "cache_creation_input_tokens"))
        self.usd += (tin * pin + int(getattr(usage, "output_tokens", 0) or 0) * pout) / 1e6
        self.calls += 1
        if self.usd > self.cap:
            raise CapReached(f"{what}: Claude spend ${self.usd:.3f} passed the run's limit ${self.cap:.2f} "
                             f"after {self.calls} calls")

    def as_dict(self) -> dict:
        return {"calls": self.calls, "usd": round(self.usd, 4), "cap_usd": self.cap}


LEDGER = Ledger()   # digest.main starts a new one for each run
