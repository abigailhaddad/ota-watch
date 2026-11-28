"""2026-11-28: every word a reader sees on the site and feed lives in config/ota-watch.yaml (text:), once.
Fails if a text value is also typed into the code, or if a text key is never used."""
import re
from pathlib import Path

from ota_watch.settings import CONFIG

ROOT = Path(__file__).resolve().parent.parent
TEXT = CONFIG["text"]
CODE = {p: p.read_text(encoding="utf-8") for p in (ROOT / "ota_watch").rglob("*.py")}


def test_every_text_key_is_used():
    code = "\n".join(CODE.values())
    for k in TEXT:
        assert re.search(rf"""T\[["']{k}["']\]|\["text"\]\[["']{k}["']\]""", code), f"text.{k} is never used"


def test_no_text_typed_into_code():
    for k, v in TEXT.items():
        head = re.split(r"\{", v)[0].strip()[:40]   # the words before the first placeholder
        if len(head) < 4:
            continue
        for p, code in CODE.items():
            # long text anywhere; a short phrase as a whole string literal; a single word ("About") as link text
            if len(head) >= 15:
                hit = head in code
            elif " " in head:
                hit = re.search(rf"""["'>]{re.escape(head)}["'<]""", code)
            else:
                hit = f">{head}<" in code
            assert not hit, f"{p.name} repeats text.{k}: {head!r}"


def test_the_name_is_typed_only_in_the_yaml():
    for p, code in CODE.items():
        assert TEXT["name"] not in code, p.name
