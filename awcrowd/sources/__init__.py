"""Source adapters: each READS an existing store into ``Response`` rows.

A source spec is ``<kind>:<path>``: ``discord:<guilds.db>``, ``feedback:<dir>``,
``polls:<results.json>``, ``forms:<submissions.json>``, ``discourse:<url-or-json>``.
"""
from __future__ import annotations

from ..model import Response
from . import discord_store, discourse, files

KINDS = ("discord", "feedback", "polls", "forms", "discourse")


def load(spec: str, visibility: dict[str, str] | None = None) -> list[Response]:
    kind, sep, path = spec.partition(":")
    if not sep or kind not in KINDS:
        raise ValueError(f"source must be one of {KINDS} as <kind>:<path>, got {spec!r}")
    if kind == "discord":
        return discord_store.read(path, visibility)
    if kind == "feedback":
        return files.read_feedback(path, visibility)
    if kind == "polls":
        return files.read_polls(path)
    if kind == "discourse":
        return discourse.read(path, visibility)
    return files.read_forms(path)


def load_all(specs: list[str], visibility: dict[str, str] | None = None) -> list[Response]:
    """Every source, de-duplicated by response id (latest ``at`` wins)."""
    seen: dict[str, Response] = {}
    for spec in specs:
        for r in load(spec, visibility):
            if r.id not in seen or r.at >= seen[r.id].at:
                seen[r.id] = r
    return list(seen.values())
