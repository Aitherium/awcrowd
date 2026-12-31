"""The federation CONTRACT: what one world may tell another. Phase 1 = the contract
and its tests; the live transport (Flux in, Strata at rest, the gateway out) is
phase 2 -- see the plan doc.

Three pieces:

1. ``event(r)`` -- the ``aither.crowd.event.v1`` envelope a world emits for one
   response onto its OWN live stream. It still names the person (pseudonymously,
   per world) because it never leaves that world.
2. ``WorldPolicy`` -- a world's admins opted in (consent ledger, world level), its
   visibility is public, and the minimum group size ``k``.
3. ``aggregate(responses, ...)`` -- the ONLY shape that crosses a world boundary:
   counts, weighted shares, sentiment and themes per topic, with any group smaller
   than ``k`` distinct people SUPPRESSED. No text, no ids, no people. A private or
   business world contributes nothing, ever, whatever its consent says.
"""
from __future__ import annotations

import hashlib
import hmac
import re
from dataclasses import dataclass

from .consent import ConsentLedger
from .model import Response
from .weighting import effective_weight

EVENT_SCHEMA = "aither.crowd.event.v1"
AGGREGATE_SCHEMA = "aither.crowd.aggregate.v1"
K_MIN = 10

_POS = frozenset("yes love great good like keep agree helpful works useful +1 up "
                 "thanks awesome nice".split())
_NEG = frozenset("no hate bad broken dislike change disagree useless confusing slow "
                 "worse bug down -1 annoying".split())
_WORD = re.compile(r"[a-z0-9'+-]+")
_THEME_STOP = frozenset(
    "the a an and or of to in is it for on that this with be are was we i you my our "
    "they them but not so as at by from have has had do does can will would should".split())


def event(r: Response, world_salt: bytes) -> dict:
    """The live event for one response. ``world_salt`` is the world's own secret
    (Lockbox / workspace secrets in phase 2); the person id is HMAC'd under it."""
    who = hmac.new(world_salt, r.respondent.encode("utf-8"), hashlib.sha256).hexdigest()[:16]
    return {"schema": EVENT_SCHEMA, "world": r.world, "visibility": r.visibility,
            "kind": r.kind, "source": r.source, "topic_id": r.topic_id, "topic": r.topic,
            "choice": r.choice, "value": r.value, "weight": r.weight, "at": r.at,
            "person": None if r.meta.get("aggregate") else who, "response_id": r.id}


@dataclass
class WorldPolicy:
    ledger: ConsentLedger
    k: int = K_MIN

    def __post_init__(self) -> None:
        if int(self.k) < 1:
            raise ValueError(f"k must be >= 1, got {self.k!r}")
        self.k = int(self.k)

    def federates(self, world: str, visibility: str) -> bool:
        return visibility == "public" and self.ledger.world_federates(world)


def sentiment(r: Response) -> float | None:
    """-1..1 from the response itself: an up/down vote, a good/bad rating, or the
    words of a reason. ``None`` when it says nothing either way."""
    if r.value is not None and r.kind == "vote":
        return max(-1.0, min(1.0, float(r.value)))
    if r.kind == "rating" and r.choice:
        c = r.choice.lower()
        if c in ("good", "up", "helpful", "+"):
            return 1.0
        if c in ("bad", "down", "wrong", "-"):
            return -1.0
    words = set(_WORD.findall(f"{r.text} {r.reason}".lower()))
    pos, neg = len(words & _POS), len(words & _NEG)
    return None if pos == neg else (1.0 if pos > neg else -1.0)


def themes(texts: list[str], top: int = 5, min_count: int = K_MIN) -> list[str]:
    counts: dict[str, int] = {}
    for t in texts:
        for w in set(_WORD.findall(t.lower())):
            if len(w) > 3 and w not in _THEME_STOP and not w.isdigit():
                counts[w] = counts.get(w, 0) + 1
    # a theme must come from at least k responses, so a rare word (a name, a handle)
    # said by a few people never crosses the boundary inside an otherwise-large group
    return [w for w, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
            if n >= min_count][:top]


def aggregate(responses: list[Response], policy: WorldPolicy, topic_key=None) -> dict:
    """The cross-world answer. ``topic_key(r)`` groups responses (default: the topic
    text, case-folded, so the same question asked in two worlds pools)."""
    key = topic_key or (lambda r: r.topic.strip().lower())
    allowed_people = policy.ledger.filter(responses)
    # Check visibility per response (not just per world): a world with both
    # public and private/business responses must never federate its non-public rows.
    pool = [r for r in allowed_people if policy.federates(r.world, r.visibility)]
    worlds_in = sorted({r.world for r in pool})
    groups: dict[str, list[Response]] = {}
    for r in pool:
        groups.setdefault(key(r), []).append(r)
    topics, suppressed = [], 0
    for name, rs in sorted(groups.items()):
        people = {(r.world, r.respondent) for r in rs if not r.meta.get("aggregate")}
        agg_n = sum(max(0, int(r.weight or 0)) for r in rs if r.meta.get("aggregate"))
        n_people = len(people) + agg_n
        if n_people < policy.k:
            suppressed += 1
            continue
        shares: dict[str, float] = {}
        for r in rs:
            if r.choice:
                shares[r.choice] = shares.get(r.choice, 0.0) + effective_weight(r)
        total = sum(shares.values()) or 1.0
        sents = [s for s in (sentiment(r) for r in rs) if s is not None]
        topics.append({
            "topic": name[:160], "people": n_people,
            "worlds": len({r.world for r in rs}),
            "shares": {c: round(w / total, 4) for c, w in
                       sorted(shares.items(), key=lambda kv: -kv[1])},
            "sentiment": round(sum(sents) / len(sents), 4) if sents else None,
            "themes": themes([f"{r.text} {r.reason}" for r in rs], min_count=policy.k),
        })
    return {"schema": AGGREGATE_SCHEMA, "k": policy.k, "worlds": len(worlds_in),
            "topics": topics, "suppressed_groups": suppressed}
