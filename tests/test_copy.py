"""2026-11-28: every word a reader sees on the site and feed lives in config/ota-watch.yaml (text:), once.
Fails if a text value is also typed into the code, or if a text key is never used (topic_mail.checks). The
email's footer words are topic-mail's (its text.yaml)."""
from pathlib import Path

from topic_mail import checks

from ota_watch.settings import CONFIG

ROOT = Path(__file__).resolve().parent.parent
TEXT = CONFIG["text"]
CODE = sorted((ROOT / "ota_watch").rglob("*.py"))


def test_no_text_typed_into_code():
    assert not checks.text_in_code_problems(TEXT, CODE)


def test_every_text_key_is_used():
    assert not checks.unused_text_keys(TEXT, CODE)


def test_the_name_is_typed_only_in_the_yaml():
    for p in CODE:
        assert TEXT["name"] not in p.read_text(encoding="utf-8"), p.name
