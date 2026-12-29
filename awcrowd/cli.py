"""awcrowd -- ask your crowd, keep every answer, and ask the answers a question.

    awcrowd sources  --source discord:guilds.db              what each source holds
    awcrowd query "<question>" --source ... [--scope guild=<id>] [--role <id>] [--since 7d]
    awcrowd export --anonymized --out <dir> --source ...
    awcrowd consent grant|withdraw --world <id> [--person <id>]
    awcrowd aggregate --source ... [--k 10]                   the cross-world shape
    awcrowd decide --yes 7 --no 2 --eligible 10               the community vote rule
    awcrowd --self-test

Sources can also come from ``AWCROWD_SOURCES`` (comma separated). State (the consent
ledger) lives in ``AWCROWD_HOME`` (default ``~/.awcrowd``).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

from . import __version__, sources
from .consent import ConsentLedger
from .export import export
from .federation import WorldPolicy, aggregate
from .query import Scope, parse_since, query
from .weighting import decide


def home() -> Path:
    return Path(os.environ.get("AWCROWD_HOME") or Path.home() / ".awcrowd")


def _ledger() -> ConsentLedger:
    return ConsentLedger(home() / "consent.jsonl",
                         policy=os.environ.get("AWCROWD_CONSENT_POLICY", "source_default"))


def _specs(a) -> list[str]:
    specs = list(a.source or [])
    if not specs and os.environ.get("AWCROWD_SOURCES"):
        specs = [s.strip() for s in os.environ["AWCROWD_SOURCES"].split(",") if s.strip()]
    if not specs:
        raise SystemExit("awcrowd: no source; pass --source <kind>:<path> or set "
                         "AWCROWD_SOURCES")
    return specs


def _visibility(a) -> dict[str, str]:
    out = {}
    for item in a.visibility or []:
        world, _, vis = item.partition("=")
        out[world] = vis or "private"
    return out


def _load(a):
    return _ledger().filter(sources.load_all(_specs(a), _visibility(a)))


def _scope(a) -> Scope:
    world = ""
    for item in a.scope or []:
        k, _, v = item.partition("=")
        if k in ("guild", "world", "workspace"):
            world = v
        elif k == "role":
            a.role = v
        elif k == "since":
            a.since = v
    return Scope(world=world, role=a.role or "", since=parse_since(a.since or ""))


def cmd_sources(a) -> int:
    rs = _load(a)
    by: dict[str, dict[str, int]] = {}
    for r in rs:
        by.setdefault(r.source, {}).setdefault(r.kind, 0)
        by[r.source][r.kind] += 1
    print(json.dumps({"responses": len(rs), "by_source": by}, indent=1))
    return 0


def cmd_query(a) -> int:
    ans = query(a.question, _load(a), _scope(a), use_llm=not a.no_llm)
    if a.json:
        print(json.dumps(ans.to_dict(), indent=1))
        return 0
    print(ans.answer)
    print(f"\n(mode {ans.mode}; {len(ans.citations)} cited of {ans.considered} in scope)")
    for c in ans.citations[: a.show]:
        what = c["choice"] or c["text"][:80]
        print(f"  [{c['id']}] {c['kind']:<6} {c['topic'][:60]!r} -> {what!r}  {c['ref']}")
    return 0


def cmd_export(a) -> int:
    if not a.anonymized:
        print("awcrowd: export is --anonymized only; a raw export would carry people's "
              "ids out of their world", file=sys.stderr)
        return 2
    m = export(_load(a), a.out)
    print(json.dumps(m, indent=1))
    return 0


def cmd_consent(a) -> int:
    led = _ledger()
    if a.verb == "list":
        for e in led.entries():
            print(json.dumps(e, sort_keys=True))
        return 0
    fn = led.grant if a.verb == "grant" else led.withdraw
    print(json.dumps(fn(a.world, a.person or "", by=a.by or ""), sort_keys=True))
    return 0


def cmd_aggregate(a) -> int:
    print(json.dumps(aggregate(_load(a), WorldPolicy(_ledger(), k=a.k)), indent=1))
    return 0


def cmd_decide(a) -> int:
    d = decide(a.yes, a.no, a.eligible, a.abstain)
    print(json.dumps(d, indent=1))
    return 0 if d["passed"] else 1


def self_test() -> int:
    """Prove the slice end to end on a throwaway store: read, consent, query, export,
    aggregate, decide. Exit 0 only when every check held."""
    import sqlite3

    from .model import Response

    fails: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        db = sqlite3.connect(Path(tmp) / "guilds.db")
        db.executescript("CREATE TABLE kv (guild TEXT, plugin TEXT, key TEXT, value TEXT);")
        poll = {"id": "p1", "question": "Rename the product?", "choices": ["Keep", "Change"],
                "votes": {"u1": 0, "u2": 0, "u3": 1}, "by": "u1", "at": 1_700_000_000}
        sugg = {"id": "s1", "board": "suggest", "title": "Dark mode", "status": "New",
                "author": "u9", "votes": {"u1": {"sign": 1, "w": 2.0, "at": 1_700_000_000}}}
        db.executemany("INSERT INTO kv VALUES (?,?,?,?)", [
            ("g1", "community", "poll:p1", json.dumps(poll)),
            ("g1", "aitherium_feedback", "board:sugg:s1", json.dumps(sugg))])
        db.commit()
        db.close()
        spec = f"discord:{Path(tmp) / 'guilds.db'}"
        rs = sources.load_all([spec])
        if len([r for r in rs if r.source == "discord.community_poll"]) != 3:
            fails.append("community poll votes not read")
        if not any(r.weight == 2.0 for r in rs if r.source == "feedback.board"):
            fails.append("board weight not taken from the source")
        led = ConsentLedger(Path(tmp) / "consent.jsonl")
        led.withdraw("g1", "u3")
        kept = led.filter(rs)
        if any(r.respondent == "u3" for r in kept):
            fails.append("withdrawal did not remove the person")
        ans = query("rename the product", kept, use_llm=False)
        if ans.tallies.get("poll:p1") != {"Keep": 2.0}:
            fails.append(f"tally wrong: {ans.tallies}")
        if not ans.citations or not all(c["ref"] for c in ans.citations):
            fails.append("answer not cited")
        m = export(kept, Path(tmp) / "out", salt=b"s")
        blob = "".join((Path(tmp) / "out" / f"crowd-{s}.jsonl").read_text("utf-8")
                       for s in ("train", "val", "test"))
        if m["rows"] != len(kept) or "u1" in blob or "g1" in blob:
            fails.append("export leaked an id or lost rows")
        many = [Response(kind="vote", source="t", world="g1", topic_id="x", topic="q",
                         respondent=f"m{i}", at=0, choice="a") for i in range(9)]
        led.grant("g1")
        if aggregate(many, WorldPolicy(led))["topics"]:
            fails.append("a group under k was not suppressed")
        if not decide(7.0, 2.0, 10.0)["passed"] or decide(6.0, 0.0, 10.0)["passed"]:
            fails.append("decision rule wrong")
    for f in fails:
        print(f"FAIL {f}")
    print("awcrowd self-test:", "OK" if not fails else f"{len(fails)} failure(s)")
    return 0 if not fails else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="awcrowd", description=__doc__.split("\n")[0])
    p.add_argument("--version", action="version", version=f"awcrowd {__version__}")
    p.add_argument("--self-test", action="store_true", help="prove the slice works")
    sub = p.add_subparsers(dest="cmd")

    def src(sp):
        sp.add_argument("--source", action="append", help="<kind>:<path> (repeatable)")
        sp.add_argument("--visibility", action="append",
                        help="<world>=public|private|business (default public)")
        return sp

    src(sub.add_parser("sources", help="count what each source holds")).set_defaults(
        fn=cmd_sources)
    q = src(sub.add_parser("query", help="ask the responses a question"))
    q.add_argument("question")
    q.add_argument("--scope", action="append", help="guild=<id> | role=<id> | since=7d")
    q.add_argument("--role", default="")
    q.add_argument("--since", default="")
    q.add_argument("--no-llm", action="store_true", help="tally only, no model call")
    q.add_argument("--json", action="store_true")
    q.add_argument("--show", type=int, default=12, help="citations to print")
    q.set_defaults(fn=cmd_query)
    e = src(sub.add_parser("export", help="anonymised labelled corpus"))
    e.add_argument("--anonymized", "--anonymised", action="store_true")
    e.add_argument("--out", required=True)
    e.set_defaults(fn=cmd_export)
    c = sub.add_parser("consent", help="grant or withdraw, per world or per person")
    c.add_argument("verb", choices=("grant", "withdraw", "list"))
    c.add_argument("--world", default="")
    c.add_argument("--person", default="")
    c.add_argument("--by", default="")
    c.set_defaults(fn=cmd_consent)
    g = src(sub.add_parser("aggregate", help="the cross-world aggregate (k-suppressed)"))
    g.add_argument("--k", type=int, default=10)
    g.set_defaults(fn=cmd_aggregate)
    d = sub.add_parser("decide", help="70%% turnout + 65%% yes")
    for name in ("yes", "no", "eligible", "abstain"):
        d.add_argument(f"--{name}", type=float, default=0.0)
    d.set_defaults(fn=cmd_decide)
    return p


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    if a.self_test:
        return self_test()
    if not getattr(a, "fn", None):
        build_parser().print_help()
        return 2
    if a.cmd == "consent" and a.verb != "list" and not a.world:
        print("awcrowd: consent needs --world", file=sys.stderr)
        return 2
    return int(a.fn(a))


if __name__ == "__main__":
    raise SystemExit(main())
