"""Read an awdiscord guild store (one SQLite file) READ-ONLY.

Opened with ``mode=ro``: awcrowd never writes the bot's store, never keeps a counter
of its own, and re-reads the votes every time, so the answer is always the store's.

What it reads (plugin -> key):

* ``community``          ``poll:<id>``       embed polls: one vote per member
                                              (``votes``: member -> choice index or list)
* ``aitherium_feedback`` ``board:sugg:<id>`` suggestion and project posts, with
                                              weighted up/down votes (``votes``: member ->
                                              ``{sign, w, at}``; ``w`` was fixed at cast
                                              time after the pair cap) and project
                                              roadmap items with their own votes
* ``aitherium_feedback`` ``board:poll:<id>`` native Discord polls: per-answer COUNTS only
                                              once closed (Discord never gives identities)
* ``collective-profile`` ``roles:<member>``  role ids, for ``--role`` scoping
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Iterator

from ..model import Response

NAME = "discord"


def _open(path: str | Path) -> sqlite3.Connection:
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    return sqlite3.connect(uri, uri=True)


def _rows(db: sqlite3.Connection, plugin: str, prefix: str) -> Iterator[tuple[str, str, object]]:
    # a prefix compare, not LIKE: "_" in a key is a LIKE wildcard
    cur = db.execute("SELECT guild, key, value FROM kv WHERE plugin = ? AND "
                     "substr(key, 1, ?) = ?", (plugin, len(prefix), prefix))
    for guild, key, value in cur:
        try:
            yield str(guild), str(key), json.loads(value)
        except (TypeError, ValueError):
            continue


def _roles(db: sqlite3.Connection) -> dict[tuple[str, str], list[str]]:
    out: dict[tuple[str, str], list[str]] = {}
    for guild, key, value in _rows(db, "collective-profile", "roles:"):
        if isinstance(value, list):
            out[(guild, key.split(":", 1)[1])] = [str(v) for v in value]
    return out


def read(path: str | Path, visibility: dict[str, str] | None = None) -> list[Response]:
    """Every response in the store. ``visibility`` maps a guild id to public / private /
    business (default public: a community server)."""
    visibility = visibility or {}
    db = _open(path)
    try:
        roles = _roles(db)
        out: list[Response] = []
        out += _community_polls(db, roles, visibility)
        out += _boards(db, roles, visibility)
        out += _native_polls(db, visibility)
        return out
    finally:
        db.close()


def _vis(visibility: dict[str, str], guild: str) -> str:
    return visibility.get(guild, "public")


def _community_polls(db, roles, visibility) -> list[Response]:
    out = []
    for guild, key, poll in _rows(db, "community", "poll:"):
        if not isinstance(poll, dict):
            continue
        choices = [c.get("text") if isinstance(c, dict) else str(c)
                   for c in poll.get("choices") or []]
        weights = poll.get("weights") or {}
        at = float(poll.get("at") or 0)
        for member, picked in (poll.get("votes") or {}).items():
            picks = picked if isinstance(picked, list) else [picked]
            for idx in picks:
                if not isinstance(idx, int) or not 0 <= idx < len(choices):
                    continue
                w = weights.get(member) if poll.get("weighted") else None
                out.append(Response(
                    kind="vote", source="discord.community_poll", world=guild,
                    topic_id=f"poll:{poll.get('id') or key.split(':', 1)[1]}",
                    topic=str(poll.get("question") or ""), respondent=str(member), at=at,
                    choice=str(choices[idx]), weight=None if w is None else float(w),
                    roles=roles.get((guild, str(member)), []),
                    ref=f"discord://{guild}/community/{key}",
                    visibility=_vis(visibility, guild),
                    meta={"author": str(poll.get("by") or ""), "closed": bool(
                        poll.get("closed")), "choices": choices,
                        "multi": bool(poll.get("multi"))}))
    return out


def _vote_rows(guild, key, item, topic_id, topic, roles, visibility, board) -> list[Response]:
    out = []
    for voter, v in (item.get("votes") or {}).items():
        if not isinstance(v, dict) or not v.get("sign"):
            continue
        sign = 1 if int(v["sign"]) > 0 else -1
        out.append(Response(
            kind="vote", source="feedback.board", world=guild, topic_id=topic_id,
            topic=topic, respondent=str(voter), at=float(v.get("at") or 0),
            choice="+" if sign > 0 else "-", value=float(sign), weight=float(v.get("w") or 0),
            roles=roles.get((guild, str(voter)), []), ref=f"discord://{guild}/feedback/{key}",
            visibility=_vis(visibility, guild),
            meta={"board": board, "status": item.get("status", ""),
                  "author": str(item.get("author") or "")}))
    return out


def _boards(db, roles, visibility) -> list[Response]:
    out = []
    for guild, key, item in _rows(db, "aitherium_feedback", "board:sugg:"):
        if not isinstance(item, dict):
            continue
        sid = str(item.get("id") or key.rsplit(":", 1)[-1])
        title = str(item.get("title") or "").strip("* ")
        board = str(item.get("board") or "suggest")
        at = float(item.get("created_at") or 0)
        thread = item.get("thread_id")
        ref = (f"https://discord.com/channels/{guild}/{thread}" if thread
               else f"discord://{guild}/feedback/{key}")
        out.append(Response(
            kind="post", source="feedback.board", world=guild, topic_id=f"board:{sid}",
            topic=title, respondent=str(item.get("author") or ""), at=at,
            text=f"{title}\n{item.get('body') or ''}".strip(), ref=ref,
            roles=roles.get((guild, str(item.get("author") or "")), []),
            visibility=_vis(visibility, guild),
            meta={"board": board, "status": item.get("status", ""),
                  "anonymous": bool(item.get("anonymous"))}))
        out += _vote_rows(guild, key, item, f"board:{sid}", title, roles, visibility, board)
        for ri in item.get("items") or []:
            if isinstance(ri, dict):
                out += _vote_rows(guild, key, ri, f"board:{sid}:{ri.get('id')}",
                                  f"{title}: {ri.get('title', '')}", roles, visibility,
                                  board)
    return out


def _native_polls(db, visibility) -> list[Response]:
    """Native polls give counts, never people: one AGGREGATE row per answer, marked so
    nothing downstream mistakes it for a person (it is excluded from people counts)."""
    out = []
    for guild, key, poll in _rows(db, "aitherium_feedback", "board:poll:"):
        if not isinstance(poll, dict) or not poll.get("counts"):
            continue
        mid = key.rsplit(":", 1)[-1]
        for i, (answer, n) in enumerate(zip(poll.get("answers") or [], poll["counts"])):
            out.append(Response(
                kind="vote", source="discord.native_poll", world=guild,
                topic_id=f"native:{mid}", topic=str(poll.get("question") or ""),
                respondent=f"aggregate:{i}", at=float(poll.get("closes_at") or 0),
                choice=str(answer), weight=float(n or 0),
                ref=(f"https://discord.com/channels/{guild}/{poll['channel']}/{mid}"
                     if poll.get("channel") else f"discord://{guild}/feedback/{key}"),
                visibility=_vis(visibility, guild), meta={"aggregate": True}))
    return out
