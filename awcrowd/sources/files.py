"""Adapters over stores that already exist as files or JSON documents.

* ``feedback`` -- a feedback record directory (``records/*.jsonl``, schema
  ``aither.feedback.v1``): ratings of an agent's answer, each with the rater's
  reason (``why``). A bare reaction with no reason is ``justified: false`` and the
  feedback pack counts it nowhere; awcrowd keeps that rule.
* ``polls``    -- the JSON the gateway's ``poll_results`` / ``poll_list`` tools return
  (per-option counts, no identities), saved to a file.
* ``forms``    -- the JSON ``forms_list_submissions`` returns (one row per submission).

Each reads; none writes, and none keeps a count of its own.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..model import Response


def _ts(value: Any) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).timestamp()
    except ValueError:
        return 0.0


def read_feedback(root: str | Path, world_visibility: dict[str, str] | None = None
                  ) -> list[Response]:
    root = Path(root)
    files = sorted((root / "records").glob("*.jsonl")) if (root / "records").is_dir() \
        else sorted(root.glob("*.jsonl"))
    latest: dict[tuple[str, str], dict] = {}
    for path in files:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if rec.get("kind", "rating") != "rating":
                    continue
                key = (str(rec.get("turn_id")), str((rec.get("rater") or {}).get(
                    "discord_id") or ""))
                if key not in latest or _ts(rec.get("created_at")) >= _ts(
                        latest[key].get("created_at")):
                    latest[key] = rec
    out = []
    vis = world_visibility or {}
    for (turn, rater), rec in latest.items():
        # an empty rating is a withdrawal; an unjustified one teaches nothing
        if not rec.get("rating") or not rec.get("justified", True):
            continue
        guild = str(rec.get("guild_id") or "")
        out.append(Response(
            kind="rating", source="feedback.rating", world=guild, topic_id=turn,
            topic=str(rec.get("prompt") or "")[:300], respondent=rater,
            at=_ts(rec.get("created_at")), choice=str(rec["rating"]),
            reason=str(rec.get("why") or ""), text=str(rec.get("why") or ""),
            ref=f"feedback://{turn}", visibility=vis.get(guild, "public"),
            meta={"agent": rec.get("agent", ""), "tags": rec.get("tags") or []}))
    return out


def _load(path: str | Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def read_polls(path: str | Path, world: str = "veil") -> list[Response]:
    """``poll_results`` JSON (one poll or a list). Counts become AGGREGATE rows."""
    doc = _load(path)
    polls = doc if isinstance(doc, list) else doc.get("polls") or [doc]
    out = []
    for p in polls:
        if not isinstance(p, dict):
            continue
        pid = str(p.get("id") or p.get("poll_id") or "")
        question = str(p.get("question") or p.get("title") or "")
        options = p.get("results") or p.get("options") or []
        for i, o in enumerate(options):
            if not isinstance(o, dict):
                continue
            label = str(o.get("label") or o.get("text") or o.get("option") or i)
            n = float(o.get("count") or o.get("votes") or 0)
            out.append(Response(
                kind="vote", source="gateway.poll", world=str(p.get("tenant_id") or world),
                topic_id=f"poll:{pid}", topic=question, respondent=f"aggregate:{i}",
                at=_ts(p.get("closed_at") or p.get("created_at") or 0), choice=label,
                weight=n, ref=f"poll://{pid}", meta={"aggregate": True}))
    return out


def read_forms(path: str | Path, world: str = "veil") -> list[Response]:
    """``forms_list_submissions`` JSON: each submission is one ``answer``."""
    doc = _load(path)
    subs = doc if isinstance(doc, list) else doc.get("submissions") or []
    out = []
    for s in subs:
        if not isinstance(s, dict):
            continue
        fields = s.get("data") or s.get("answers") or {}
        text = "\n".join(f"{k}: {v}" for k, v in fields.items()) if isinstance(
            fields, dict) else str(fields)
        sid = str(s.get("id") or "")
        out.append(Response(
            kind="answer", source="gateway.form", world=str(s.get("tenant_id") or world),
            topic_id=f"form:{s.get('form_id') or ''}", topic=str(s.get("form_title") or ""),
            respondent=str(s.get("respondent") or s.get("user_id") or f"submission:{sid}"),
            at=_ts(s.get("submitted_at") or s.get("created_at") or 0), text=text,
            ref=f"form://{s.get('form_id')}/{sid}"))
    return out
