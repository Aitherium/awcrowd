"""Consent and withdrawal, per person and per world.

An append-only JSONL ledger. The LATEST entry for a key wins, so a withdrawal is one
line and a renewed consent is another; nothing is ever edited in place, which keeps
the history auditable.

Two levels:

* ``person`` -- one member in one world. ``withdraw`` removes every response that
  person gave in that world from query, aggregate and export, retroactively.
* ``world``  -- a world's admins. ``opt_in`` allows that world's AGGREGATES to be
  federated; ``withdraw`` takes the world out again (and is retroactive the same way:
  the next aggregate simply no longer contains it). A world that never opted in is
  OUT -- the default is no.

The default for a PERSON inside their own world follows the source: a member who voted
in a poll in that world consented to that world seeing the vote. Leaving that default
is what ``withdraw`` is for, and ``policy=opt_in`` makes the default no for a world
that wants it stricter.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Iterable, Iterator

from .model import Response

GRANT, WITHDRAW = "grant", "withdraw"


class ConsentLedger:
    def __init__(self, path: str | os.PathLike, policy: str = "source_default"):
        if policy not in ("source_default", "opt_in"):
            raise ValueError("policy must be source_default or opt_in")
        self.path = Path(path)
        self.policy = policy

    # -- writing ---------------------------------------------------------------
    def _append(self, entry: dict) -> dict:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        entry = {**entry, "at": entry.get("at") or time.time()}
        with open(self.path, "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(entry, sort_keys=True) + "\n")
        return entry

    def grant(self, world: str, person: str = "", by: str = "", scope: str = "crowd") -> dict:
        return self._append({"level": "person" if person else "world", "world": str(world),
                             "person": str(person), "verb": GRANT, "scope": scope, "by": by})

    def withdraw(self, world: str, person: str = "", by: str = "",
                 scope: str = "crowd") -> dict:
        return self._append({"level": "person" if person else "world", "world": str(world),
                             "person": str(person), "verb": WITHDRAW, "scope": scope,
                             "by": by})

    # -- reading ---------------------------------------------------------------
    def entries(self) -> Iterator[dict]:
        if not self.path.is_file():
            return
        with open(self.path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    continue          # a torn last line; the rest of the ledger stands

    def _latest(self) -> dict[tuple[str, str, str], str]:
        state: dict[tuple[str, str, str], str] = {}
        for e in self.entries():
            state[(e.get("level", ""), str(e.get("world", "")), str(e.get("person", "")))] = \
                e.get("verb", "")
        return state

    def person_allowed(self, world: str, person: str,
                       state: dict | None = None) -> bool:
        state = self._latest() if state is None else state
        verb = state.get(("person", str(world), str(person)))
        if verb == WITHDRAW:
            return False
        if verb == GRANT:
            return True
        return self.policy == "source_default"

    def world_federates(self, world: str, state: dict | None = None) -> bool:
        """True only for a world whose admins opted in and have not withdrawn."""
        state = self._latest() if state is None else state
        return state.get(("world", str(world), "")) == GRANT

    def filter(self, responses: Iterable[Response]) -> list[Response]:
        """The responses a query or export may use: withdrawn people are gone."""
        state = self._latest()
        return [r for r in responses if self.person_allowed(r.world, r.respondent, state)]

    def withdrawn_people(self) -> set[tuple[str, str]]:
        return {(w, p) for (lvl, w, p), v in self._latest().items()
                if lvl == "person" and v == WITHDRAW}
