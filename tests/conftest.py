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


@pytest.fixture(autouse=True)
def _awake(monkeypatch):
    """Runs are tested as daytime runs, whatever the clock says; night hours have their
    own tests."""
    import charbot.__main__ as cli

    monkeypatch.setattr(cli, "is_quiet_hour", lambda now: False)


@pytest.fixture(autouse=True)
def _no_specials_in_cli_runs(monkeypatch):
    """CLI runs use the real clock, so a run on Sunday night would start the weekly
    report; special posts have their own tests (test_specials.py)."""
    import charbot.__main__ as cli
    from charbot.actions import RunStats

    monkeypatch.setattr(cli, "handle_specials", lambda *a: RunStats())


class _NoChance:
    """random() always lands past every length hint."""

    def random(self) -> float:
        return 0.999


@pytest.fixture(autouse=True)
def _no_length_hints(monkeypatch):
    """Prompts stay fixed: no random length hint unless a test asks for one."""
    from charbot import brain

    monkeypatch.setattr(brain, "new_rng", _NoChance)


@pytest.fixture(autouse=True)
def _no_original_jitter(monkeypatch):
    """Own posts go out right at their slot unless a test turns the jitter on."""
    monkeypatch.setattr(handlers, "ORIGINAL_JITTER", 0)
