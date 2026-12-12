"""Persistent dedupe state stored in seen_jobs.json.

Schema is a flat dict keyed by URL so lookups are O(1):

    {
      "<job url>": {
        "first_seen": "<ISO8601 timestamp we first notified about it>",
        "last_seen": "<YYYY-MM-DD of the latest run that still listed it>"
      },
      ...
    }

Entries are pruned by `last_seen`, never by `first_seen`: a posting that is
still open must stay in state, or it would be re-notified as "new" once it
ages out. `last_seen` is a date (not a timestamp) so the committed file only
changes once a day per entry instead of on every hourly run.

Legacy files mapped URL -> first-seen string; those load with
`last_seen` = the first-seen date and get refreshed on the next run that
still lists the URL.

The file is committed back to the repo by the GitHub Actions workflow,
giving us a free, durable, version-controlled state store.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(timezone.utc)


class State:
    """Wraps seen_jobs.json with load / is_seen / mark / touch / prune / save."""

    def __init__(self, path: str | os.PathLike[str] = "seen_jobs.json") -> None:
        self.path = Path(path)
        self._data: dict[str, dict[str, str]] = {}

    @classmethod
    def load(cls, path: str | os.PathLike[str] = "seen_jobs.json") -> "State":
        inst = cls(path)
        if not inst.path.exists():
            log.info("State file %s missing; starting fresh", inst.path)
            return inst
        try:
            raw = json.loads(inst.path.read_text(encoding="utf-8")) or {}
        except json.JSONDecodeError as e:
            log.error("State file %s is corrupt (%s); starting fresh", inst.path, e)
            return inst
        if not isinstance(raw, dict):
            log.error(
                "State file %s wasn't a dict (was %s); starting fresh",
                inst.path,
                type(raw).__name__,
            )
            return inst
        for url, entry in raw.items():
            if isinstance(entry, str):
                inst._data[url] = {"first_seen": entry, "last_seen": entry[:10]}
            elif isinstance(entry, dict) and entry.get("first_seen"):
                inst._data[url] = {
                    "first_seen": entry["first_seen"],
                    "last_seen": entry.get("last_seen") or entry["first_seen"][:10],
                }
        return inst

    def is_seen(self, url: str) -> bool:
        return url in self._data

    def mark_seen(self, url: str) -> None:
        now = _now()
        self._data[url] = {
            "first_seen": now.isoformat(timespec="seconds"),
            "last_seen": now.date().isoformat(),
        }

    def touch(self, url: str) -> None:
        """Record that a known URL is still listed, so prune keeps it."""
        entry = self._data.get(url)
        if entry is not None:
            entry["last_seen"] = _now().date().isoformat()

    def prune(self, max_age_days: int = 90) -> int:
        """Remove entries not listed for `max_age_days`. Returns count removed."""
        cutoff = _now().date() - timedelta(days=max_age_days)
        before = len(self._data)
        kept: dict[str, dict[str, str]] = {}
        for url, entry in self._data.items():
            try:
                last_seen = date.fromisoformat(entry["last_seen"][:10])
            except (ValueError, KeyError, TypeError):
                kept[url] = entry
                continue
            if last_seen >= cutoff:
                kept[url] = entry
        self._data = kept
        removed = before - len(self._data)
        if removed:
            log.info(
                "Pruned %d state entries not listed in %d days", removed, max_age_days
            )
        return removed

    def save(self) -> None:
        sorted_data = dict(sorted(self._data.items()))
        self.path.write_text(
            json.dumps(sorted_data, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    def __len__(self) -> int:
        return len(self._data)
