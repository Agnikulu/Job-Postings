"""seen_jobs.json dedupe state: a role that stays open must never age out and
get re-notified as "new"; only roles unlisted for 90 days are pruned."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import scraper
from adapters.base import Job
from state import State
from tests.test_scraper_linkedin_queue import _setup

URL = "https://jobs.ashbyhq.com/acme/1"


def _ago(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")


def test_legacy_string_entries_load_and_prune_by_last_seen(tmp_path) -> None:
    path = tmp_path / "seen_jobs.json"
    old_first_seen = _ago(100)
    path.write_text(json.dumps({"old": old_first_seen, "recent": _ago(10)}))
    state = State.load(path)
    state.touch("old")  # still listed this run
    assert state.prune(90) == 0
    state.save()
    saved = json.loads(path.read_text())
    assert saved["old"]["first_seen"] == old_first_seen
    assert saved["old"]["last_seen"] == datetime.now(timezone.utc).date().isoformat()


def test_unlisted_entries_are_pruned_after_90_days(tmp_path) -> None:
    path = tmp_path / "seen_jobs.json"
    path.write_text(json.dumps({
        "gone": {"first_seen": _ago(200), "last_seen": _ago(91)[:10]},
        "kept": {"first_seen": _ago(200), "last_seen": _ago(89)[:10]},
    }))
    state = State.load(path)
    assert state.prune(90) == 1
    assert not state.is_seen("gone") and state.is_seen("kept")


def test_still_open_role_first_seen_over_90_days_ago_is_not_renotified(
    tmp_path, monkeypatch
) -> None:
    job = Job(
        id="1", company="Acme", title="Software Engineer, New Grad",
        location="San Francisco, CA", url=URL, posted_at=None,
        department=None, ats="ashby", category="startup",
    )
    notified: list = []
    _setup(tmp_path, monkeypatch, [{"name": "Acme", "ats": "ashby"}],
           {"ashby": lambda company: [job]})
    monkeypatch.setattr(scraper.notifier, "send_batch", lambda jobs: notified.append(jobs))
    (tmp_path / "seen_jobs.json").write_text(json.dumps({URL: _ago(95)}))

    # Two runs: the old bug dropped the entry at the end of run 1 and
    # re-notified it in run 2.
    scraper.run()
    scraper.run()

    assert notified == [[], []]
    saved = json.loads((tmp_path / "seen_jobs.json").read_text())
    assert saved[URL]["last_seen"] == datetime.now(timezone.utc).date().isoformat()
