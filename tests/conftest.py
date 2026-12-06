import pytest

from charbot import handlers

REAL_PACING = (handlers.PERSON_GAP, handlers.PERSON_HOURLY_MAX)


@pytest.fixture(autouse=True)
def _no_person_pacing(monkeypatch):
    """Most tests send several items from one person at once; per-person pacing is
    switched off for them and tested on its own (see the `pacing` fixture)."""
    monkeypatch.setattr(handlers, "PERSON_GAP", 0)
    monkeypatch.setattr(handlers, "PERSON_HOURLY_MAX", 10**6)


@pytest.fixture
def pacing(monkeypatch):
    """Per-person pacing with its real values."""
    monkeypatch.setattr(handlers, "PERSON_GAP", REAL_PACING[0])
    monkeypatch.setattr(handlers, "PERSON_HOURLY_MAX", REAL_PACING[1])
