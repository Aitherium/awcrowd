"""The one weighting rule, the anti-gaming caps, and the community decision rule.

These are the SAME numbers the feedback boards already use (half-life 30 days, a
voter->author pair cap of 3 weighted points per rolling 7 days, staff 2.0 inside the
weight table), kept here as small pure functions so awcrowd works with nothing else
installed. ``tests/test_weighting.py`` pins them against the feedback pack's own
``board`` module whenever that module is importable, so the two cannot drift.

The rule of the whole module: a weight FIXED BY THE SOURCE at cast time is used as
is. awcrowd only fills in a weight for a source that never had one (a raw Discord
poll), and it never re-weights a vote the source already weighed.
"""
from __future__ import annotations

from typing import Callable, Iterable

from .model import Response

HALF_LIFE_DAYS = 30.0
PAIR_CAP = 3.0
PAIR_WINDOW_S = 7 * 86400
DEFAULT_WEIGHT = 1.0
#: the planned community vote: a decision needs 70% of the eligible weight to take
#: part AND 65% of the weight that took part to say yes.
TURNOUT = 0.70
YES_SHARE = 0.65

Weigher = Callable[[Response], float]


def decay(at: float, now: float, half_life_days: float = HALF_LIFE_DAYS) -> float:
    """``0.5 ** (age_days / half_life)``; a future timestamp counts as now."""
    if half_life_days <= 0:
        raise ValueError(f"half_life_days must be > 0, got {half_life_days!r}")
    age_days = max(0.0, now - float(at)) / 86400.0
    return 0.5 ** (age_days / half_life_days)


def capped(pair_log: Iterable[dict], w: float, now: float) -> float:
    """The weight one more vote may add for one voter->author pair: at most
    ``PAIR_CAP`` weighted points per rolling 7 days."""
    used = sum(abs(float(e.get("w") or 0)) for e in pair_log
               if now - float(e.get("at") or 0) < PAIR_WINDOW_S)
    return round(max(0.0, min(float(w), PAIR_CAP - used)), 4)


def effective_weight(r: Response, weigher: Weigher | None = None) -> float:
    """The weight a response counts with: the source's own weight when it fixed one,
    else ``weigher(r)``, else 1.0. Never negative."""
    if r.weight is not None:
        return max(0.0, float(r.weight))
    if weigher is not None:
        return max(0.0, float(weigher(r)))
    return DEFAULT_WEIGHT


def apply_pair_caps(responses: list[Response], weigher: Weigher | None = None) -> list[Response]:
    """Cap UNWEIGHTED votes per (voter, topic author) pair per 7 days, in cast order.

    Only responses whose source left ``weight`` empty and that name an ``author`` in
    ``meta`` are capped; a source that already capped (the boards) is left alone.
    Returns new objects; the input is not modified."""
    logs: dict[tuple[str, str], list[dict]] = {}
    out: list[Response] = []
    for r in sorted(responses, key=lambda x: x.at):
        author = str(r.meta.get("author") or "")
        if r.kind != "vote" or r.weight is not None or not author:
            out.append(r)
            continue
        key = (r.respondent, author)
        w = 0.0 if r.respondent == author else capped(logs.get(key, []), effective_weight(
            r, weigher), r.at)
        logs.setdefault(key, []).append({"at": r.at, "w": w})
        out.append(Response.from_dict({**r.to_dict(), "weight": w,
                                       "meta": {**r.meta, "capped": True}}))
    return out


def tally(responses: Iterable[Response], now: float, weigher: Weigher | None = None,
          decayed: bool = False) -> dict[str, dict[str, float]]:
    """``{topic_id: {choice: weighted total}}``. Up/down votes tally under "+"/"-"."""
    out: dict[str, dict[str, float]] = {}
    for r in responses:
        if r.kind not in ("vote", "rating"):
            continue
        choice = r.choice or ("+" if (r.value or 0) > 0 else "-" if (r.value or 0) < 0 else "")
        if not choice:
            continue
        w = effective_weight(r, weigher) * (decay(r.at, now) if decayed else 1.0)
        bucket = out.setdefault(r.topic_id, {})
        bucket[choice] = round(bucket.get(choice, 0.0) + w, 4)
    return out


def decide(yes: float, no: float, eligible: float, abstain: float = 0.0,
           turnout: float = TURNOUT, yes_share: float = YES_SHARE) -> dict:
    """The community vote rule. ``eligible`` is the total weight that MAY vote."""
    if yes < 0 or no < 0 or eligible < 0 or abstain < 0:
        raise ValueError("vote weights and eligible weight must be non-negative")
    cast = yes + no + abstain
    t = cast / eligible if eligible > 0 else 0.0
    share = yes / (yes + no) if (yes + no) > 0 else 0.0
    passed = eligible > 0 and t >= turnout and share >= yes_share
    why = ("passed" if passed else
           "no eligible weight" if eligible <= 0 else
           f"turnout {t:.0%} < {turnout:.0%}" if t < turnout else
           f"yes {share:.0%} < {yes_share:.0%}")
    return {"passed": passed, "turnout": round(t, 4), "yes_share": round(share, 4),
            "cast": round(cast, 4), "eligible": round(eligible, 4), "why": why}
