"""``awcrowd export --anonymized``: a labelled corpus another tool can train or score on.

Layout (the awdata convention: identifiers plus our own labels, a manifest with label
prevalences, and a deterministic held-out split):

    <out>/crowd-train.jsonl  crowd-val.jsonl  crowd-test.jsonl
    <out>/manifest.json      {schema, counts, label_prevalence, sources, salted, built_at}

Anonymised means, per row:

* the respondent becomes ``p-<hmac>`` under a salt that is NOT written anywhere in the
  output, so the same person links across rows but not back to an account;
* Discord mentions, user ids (17-20 digit snowflakes), emails and URLs in text are
  replaced with placeholders;
* the world id becomes ``w-<hmac>`` too; roles are dropped;
* withdrawn people are absent (the caller passes responses through the consent
  ledger first -- ``cli.py`` always does), and aggregate rows carry no person at all;
* anonymous board posts are exported like every other row: no author.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import time
from pathlib import Path

from .model import Response

SCHEMA = "aither.crowd.dataset.v1"
SPLITS = (("train", 80), ("val", 10), ("test", 10))
_MENTION = re.compile(r"<[@#][!&]?\d+>")
_SNOWFLAKE = re.compile(r"\b\d{17,20}\b")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_URL = re.compile(r"https?://\S+", re.IGNORECASE)


def scrub(text: str) -> str:
    text = _MENTION.sub("<mention>", text or "")
    text = _EMAIL.sub("<email>", text)
    text = _URL.sub("<url>", text)
    return _SNOWFLAKE.sub("<id>", text)


def _pseudo(salt: bytes, prefix: str, value: str) -> str:
    return prefix + hmac.new(salt, value.encode(), hashlib.sha256).hexdigest()[:12]


def split_of(key: str) -> str:
    b = int(hashlib.sha256(key.encode()).hexdigest()[:8], 16) % 100
    acc = 0
    for name, pct in SPLITS:
        acc += pct
        if b < acc:
            return name
    return SPLITS[-1][0]


def row(r: Response, salt: bytes) -> dict:
    label = r.choice or r.kind
    return {
        "id": _pseudo(salt, "x-", r.id), "kind": r.kind, "source": r.source,
        "world": _pseudo(salt, "w-", r.world),
        "topic_id": _pseudo(salt, "t-", f"{r.world}/{r.topic_id}"),
        "topic": scrub(r.topic), "text": scrub(r.text), "reason": scrub(r.reason),
        "label": label, "value": r.value,
        "respondent": None if r.meta.get("aggregate") else _pseudo(salt, "p-", r.respondent),
        "aggregate": bool(r.meta.get("aggregate")),
        "weight": r.weight, "day": time.strftime("%Y-%m-%d", time.gmtime(r.at or 0)),
        # the split is by TOPIC, so one poll never sits on both sides of the eval
        "split": split_of(f"{r.world}/{r.topic_id}"),
    }


def export(responses: list[Response], out_dir: str | os.PathLike,
           salt: bytes | None = None) -> dict:
    """Write the corpus; private and business worlds are refused, not exported."""
    salt = salt or secrets.token_bytes(32)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    rows = [row(r, salt) for r in responses if r.visibility == "public"]
    refused = sum(1 for r in responses if r.visibility != "public")
    counts: dict[str, int] = {}
    labels: dict[str, int] = {}
    for name, _ in SPLITS:
        part = [x for x in rows if x["split"] == name]
        counts[name] = len(part)
        tmp = out / f"crowd-{name}.jsonl.tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            for x in part:
                f.write(json.dumps(x, sort_keys=True) + "\n")
        os.replace(tmp, out / f"crowd-{name}.jsonl")
    for x in rows:
        labels[x["label"]] = labels.get(x["label"], 0) + 1
    n = max(1, len(rows))
    manifest = {"schema": SCHEMA, "counts": counts, "rows": len(rows),
                "refused_non_public": refused,
                "label_prevalence": {k: round(v / n, 4) for k, v in sorted(labels.items())},
                "sources": sorted({x["source"] for x in rows}), "salted": True,
                "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    mtmp = out / "manifest.json.tmp"
    mtmp.write_text(json.dumps(manifest, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(mtmp, out / "manifest.json")
    return manifest
