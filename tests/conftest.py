import pytest

from ota_watch import collect


@pytest.fixture(autouse=True)
def collection_days_are_logged(monkeypatch, request):
    """digest.main holds a week whose collection days aren't in data/collections.csv, which these tests don't have.
    test_collection_checks.py puts the real check back."""
    if request.module.__name__ == "test_collection_checks":
        return
    monkeypatch.setattr(collect, "coverage_problems", lambda after, cutoff, path=None: [])
