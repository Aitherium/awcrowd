"""One response model for everything a crowd says.

A poll vote, a survey/form answer, a feedback post and a rating-with-reason are the
same thing seen from four surfaces: SOMEONE, in SOME WORLD, said SOMETHING about
SOME TOPIC, at SOME TIME, and here is where to look it up. ``Response`` is that
shape and nothing more. It carries no counter: a tally is always recomputed from
the responses, so there is never a second number that can drift from the source.
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import asdict, dataclass, field
from typing import Any

SCHEMA = "aither.crowd.response.v1"
KINDS = ("vote", "answer", "post", "rating")
#: what a world is: public communities may federate aggregates; private and
#: business worlds never leave their own world (owner rule: hard isolation).
VISIBILITIES = ("public", "private", "business")


@dataclass
class Response:
    kind: str                       # vote | answer | post | rating
    source: str                     # adapter name: discord.community_poll, feedback.board, ...
    world: str                      # guild id / workspace id: the isolation boundary
    topic_id: str                   # poll id, form id, board item id, turn id
    topic: str                      # the question / title the response is about
    respondent: str                 # the person, as the SOURCE names them (never exported raw)
    at: float                       # unix seconds
    choice: str = ""                # the option picked (vote), or the rating label
    value: float | None = None      # +1/-1 for an up/down vote, a numeric rating, ...
    text: str = ""                  # the free text: an answer, a post body, a reason
    reason: str = ""                # why, when the surface asks for one
    weight: float | None = None     # the weight the SOURCE fixed at cast time; None = unweighted
    roles: list[str] = field(default_factory=list)
    ref: str = ""                   # where to look it up (store key, URL): the citation
    visibility: str = "public"
    meta: dict[str, Any] = field(default_factory=dict)
    id: str = ""

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise ValueError(f"kind must be one of {KINDS}, got {self.kind!r}")
        if self.visibility not in VISIBILITIES:
            raise ValueError(f"visibility must be one of {VISIBILITIES}")
        if not self.id:
            self.id = response_id(self.source, self.world, self.topic_id, self.respondent,
                                  self.kind)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["schema"] = SCHEMA
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Response:
        keep = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        return cls(**keep)


def response_id(source: str, world: str, topic_id: str, respondent: str, kind: str) -> str:
    """Stable id: one person's response to one topic on one source. A changed vote
    replaces the earlier one (latest wins), exactly as every source already does."""
    raw = json.dumps([source, world, topic_id, respondent, kind])
    return "r-" + hashlib.sha256(raw.encode()).hexdigest()[:12]


def now() -> float:
    return time.time()
