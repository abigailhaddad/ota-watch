"""2026-12-05: a 200 reply with no entries must not read as a quiet week. collect checks each window against FPDS's own
count; digest holds a week whose collection days aren't logged."""
import datetime as dt
import json

import pytest

from ota_watch import collect, digest, fpds

D1, D2 = dt.date(2026, 11, 1), dt.date(2026, 11, 7)
ROW = {"key": "k1", "piid": "W1", "mod": "0", "first_seen": "2026-11-25T00:00:00+00:00", "signed": "2026-11-03",
       "obligated": "49400000", "vendor": "COUNTY OF OSCEOLA", "contracting_agency": "DEPT OF THE ARMY",
       "description": "ADVANCED PACKAGING PROTOTYPE FOR THE COUNTY"}


def reads(monkeypatch, *answers):
    """fpds.fetch_window returns these row lists in turn (the last repeats)."""
    seen = []

    def fetch(start, end, session=None):
        seen.append((start, end))
        return answers[min(len(seen), len(answers)) - 1]
    monkeypatch.setattr(fpds, "fetch_window", fetch)
    return seen


def test_a_window_that_matches_fpds_s_count_passes(monkeypatch):
    reads(monkeypatch, [{"key": str(i)} for i in range(5)])
    got, expected = collect.read_window(D1, D2, {}, count=lambda s, e, session=None: 5)
    assert len(got) == expected == 5


def test_an_empty_answer_when_fpds_counts_documents_fails(monkeypatch):
    seen = reads(monkeypatch, [])
    with pytest.raises(collect.CountMismatch, match="read 0, FPDS's own count is 9"):
        collect.read_window(D1, D2, {}, count=lambda s, e, session=None: 9)
    assert len(seen) == 2   # one re-read before failing


def test_a_short_answer_that_fills_in_on_the_reread_passes(monkeypatch):
    reads(monkeypatch, [{"key": "a"}], [{"key": "a"}, {"key": "b"}])
    got, expected = collect.read_window(D1, D2, {}, count=lambda s, e, session=None: 2)
    assert len(got) == 2


def test_a_window_that_is_empty_for_both_but_has_stored_documents_fails(monkeypatch):
    # a persistent empty 200: the read and FPDS's count (the same bad answer) agree on 0, but the window has a document
    reads(monkeypatch, [])
    with pytest.raises(collect.CountMismatch, match="1 stored documents are signed in that window"):
        collect.read_window(D1, D2, {"k1": ROW}, count=lambda s, e, session=None: 0)


def test_a_really_empty_window_passes(monkeypatch):
    reads(monkeypatch, [])
    assert collect.read_window(D1, D2, {"k1": {**ROW, "signed": "2026-01-01"}}, count=lambda s, e, session=None: 0) == ([], 0)


def test_collect_main_fails_and_saves_nothing_on_a_mismatch(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(collect, "DOCS", tmp_path / "documents.csv")
    monkeypatch.setattr(collect, "LOG", tmp_path / "collections.csv")
    reads(monkeypatch, [])
    monkeypatch.setattr("ota_watch.hf.feed_count", lambda s, e, session=None: 3)
    with pytest.raises(collect.CountMismatch):
        collect.main(["--since", "2026-11-01", "--until", "2026-11-07"])
    assert not (tmp_path / "documents.csv").exists() and not (tmp_path / "collections.csv").exists()


def test_collect_main_logs_a_passed_run(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(collect, "DOCS", tmp_path / "documents.csv")
    monkeypatch.setattr(collect, "LOG", tmp_path / "collections.csv")
    reads(monkeypatch, [{"key": "a"}, {"key": "b"}])
    monkeypatch.setattr("ota_watch.hf.feed_count", lambda s, e, session=None: 2)
    collect.main(["--since", "2026-11-01", "--until", "2026-11-07"])
    out = json.loads(capsys.readouterr().out)
    assert out["fetched"] == 2 and out["fpds_count"] == 2
    lines = (tmp_path / "collections.csv").read_text().splitlines()
    assert lines[0] == ",".join(collect.LOG_COLUMNS) and lines[1].split(",")[1:5] == ["2026-11-01", "2026-11-07", "2", "2"]


# ---- the digest holds a week whose collection days aren't logged -------------------------------------------------------

def log(tmp_path, *days):
    path = tmp_path / "collections.csv"
    path.write_text(",".join(collect.LOG_COLUMNS) + "\n" + "".join(f"{d}T11:30:00+00:00,a,b,1,1,0,1\n" for d in days))
    return path


AFTER, CUTOFF = "2026-11-23T11:30:00+00:00", "2026-11-30T11:30:00+00:00"
WEEK_DAYS = [f"2026-11-{n}" for n in range(24, 31)]   # Tue 11-24 .. Mon 11-30


def test_a_week_with_every_day_logged_has_no_problem(tmp_path):
    assert collect.coverage_problems(AFTER, CUTOFF, log(tmp_path, *WEEK_DAYS)) == []


def test_a_missing_day_is_a_problem_and_names_it(tmp_path):
    p = collect.coverage_problems(AFTER, CUTOFF, log(tmp_path, *[d for d in WEEK_DAYS if d != "2026-11-27"]))
    assert len(p) == 1 and "2026-11-27" in p[0] and "2026-11-26" not in p[0]


def test_today_s_collection_must_be_logged(tmp_path):
    assert "2026-11-30" in collect.coverage_problems(AFTER, CUTOFF, log(tmp_path, *WEEK_DAYS[:-1]))[0]


def test_days_before_the_log_began_are_not_asked_for(tmp_path):
    assert collect.coverage_problems(AFTER, CUTOFF, log(tmp_path, *WEEK_DAYS[4:])) == []


def test_no_log_is_a_problem(tmp_path):
    assert collect.coverage_problems(AFTER, CUTOFF, tmp_path / "none.csv")
    assert collect.coverage_problems(AFTER, CUTOFF, log(tmp_path))


@pytest.fixture
def week(monkeypatch, tmp_path):
    """digest.main with a model that would work, and the real coverage check over a log the test sets."""
    monkeypatch.setattr(digest, "ISSUES", tmp_path / "issues")
    (tmp_path / "issues").mkdir()
    (tmp_path / "issues" / "2026-11-23.json").write_text(
        json.dumps({"date": "2026-11-23", "window": {"first_seen_to": AFTER}}))
    monkeypatch.setattr(digest, "call_model", lambda rows, client=None: ([], {"model": "m"}))
    monkeypatch.setattr(digest.dt, "datetime", type("D", (dt.datetime,), {"now": classmethod(
        lambda cls, tz=None: dt.datetime(2026, 11, 30, 11, 30, tzinfo=tz))}))
    return tmp_path


def put_log(monkeypatch, path):
    monkeypatch.setattr(collect, "LOG", path)


def test_an_empty_week_with_a_missing_collection_day_holds_instead_of_going_quiet(week, monkeypatch, capsys):
    monkeypatch.setattr(collect, "load", lambda: {})
    put_log(monkeypatch, log(week, *[d for d in WEEK_DAYS if d != "2026-11-27"]))
    assert digest.main(["--date", "2026-11-30"]) == 3
    assert "the week looks quiet, but the data may not be complete" in capsys.readouterr().err
    assert not (week / "issues" / "2026-11-30.json").exists()


def test_a_week_with_documents_and_a_missing_collection_day_holds_too(week, monkeypatch, capsys):
    monkeypatch.setattr(collect, "load", lambda: {"k1": ROW})
    put_log(monkeypatch, log(week, *WEEK_DAYS[:-1]))
    assert digest.main(["--date", "2026-11-30"]) == 3
    assert "HELD: ota-watch" in capsys.readouterr().err and not (week / "issues" / "2026-11-30.json").exists()


def test_an_empty_week_with_every_day_logged_still_writes_its_issue(week, monkeypatch):
    monkeypatch.setattr(collect, "load", lambda: {})
    put_log(monkeypatch, log(week, *WEEK_DAYS))
    assert digest.main(["--date", "2026-11-30"]) == 0
    assert json.loads((week / "issues" / "2026-11-30.json").read_text())["summary"]["records"] == 0
