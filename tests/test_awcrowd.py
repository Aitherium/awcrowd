"""awcrowd: sources read the real store shapes, weights come from the source, consent
removes people, answers are cited, the export is anonymous, aggregates are k-suppressed."""
from __future__ import annotations

import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest

from awcrowd import sources
from awcrowd.cli import main
from awcrowd.consent import ConsentLedger
from awcrowd.export import export, scrub
from awcrowd.federation import K_MIN, WorldPolicy, aggregate, event, sentiment
from awcrowd.model import Response
from awcrowd.query import Scope, parse_since, query, retrieve
from awcrowd.weighting import PAIR_CAP, apply_pair_caps, capped, decay, decide, tally

T0 = 1_794_000_000
G = "1561399233846972457"


def _store(tmp_path: Path) -> Path:
    path = tmp_path / "guilds.db"
    db = sqlite3.connect(path)
    db.executescript("CREATE TABLE kv (guild TEXT NOT NULL, plugin TEXT NOT NULL, "
                     "key TEXT NOT NULL, value TEXT NOT NULL, PRIMARY KEY (guild, plugin, key));")
    rows = [
        # the shape the community builtin stores for an embed poll
        (G, "community", "poll:eb0aa787", {
            "id": "eb0aa787", "question": "Rename ZeroAuthy to something more mature?",
            "choices": ["Keep ZeroAuthy", "Change to Authrizer", "Something else"],
            "votes": {"111111111111111111": 1, "222222222222222222": 1,
                      "333333333333333333": 0}, "by": "111111111111111111", "at": T0}),
        # a suggestion with one weighted vote, and a project with a roadmap item
        (G, "aitherium_feedback", "board:sugg:s1", {
            "id": "s1", "board": "suggest", "title": "Dark mode for the dashboard",
            "status": "Planned", "body": "please, my eyes", "author": "444444444444444444",
            "anonymous": True, "thread_id": "9", "created_at": T0,
            "votes": {"111111111111111111": {"sign": 1, "w": 2.0, "at": T0},
                      "222222222222222222": {"sign": -1, "w": 0.5, "at": T0}}}),
        (G, "aitherium_feedback", "board:sugg:proj", {
            "id": "proj", "board": "projects", "title": "Aerie", "status": "Scoping",
            "author": "555555555555555555", "votes": {}, "created_at": T0,
            "items": [{"id": "i1", "title": "x#1", "votes": {
                "111111111111111111": {"sign": 1, "w": 1.0, "at": T0}}}]}),
        (G, "aitherium_feedback", "board:poll:777", {
            "question": "Ship Friday?", "answers": ["yes", "no"], "channel": "5",
            "closes_at": T0, "counts": [12, 3]}),
        (G, "aitherium_feedback", "board:config", {"open": True}),
        (G, "collective-profile", "roles:111111111111111111", ["role-mod"]),
        ("other", "community", "poll:zz", {
            "id": "zz", "question": "Private thing", "choices": ["a", "b"],
            "votes": {"999": 0}, "at": T0}),
    ]
    db.executemany("INSERT INTO kv VALUES (?,?,?,?)",
                   [(g, p, k, json.dumps(v)) for g, p, k, v in rows])
    db.commit()
    db.close()
    return path


@pytest.fixture()
def store(tmp_path):
    return _store(tmp_path)


@pytest.fixture()
def responses(store):
    return sources.load_all([f"discord:{store}"], {"other": "business"})


# -- sources ---------------------------------------------------------------------------

def test_discord_store_reads_every_surface(responses):
    by = {}
    for r in responses:
        by.setdefault(r.source, []).append(r)
    assert len(by["discord.community_poll"]) == 4          # 3 in G + 1 in "other"
    assert {r.kind for r in by["feedback.board"]} == {"post", "vote"}
    native = by["discord.native_poll"]
    assert {r.choice: r.weight for r in native} == {"yes": 12.0, "no": 3.0}
    assert all(r.meta["aggregate"] for r in native)


def test_board_weight_is_the_sources_own(responses):
    w = {(r.respondent, r.topic_id): r.weight for r in responses
         if r.source == "feedback.board" and r.kind == "vote"}
    assert w[("111111111111111111", "board:s1")] == 2.0
    assert w[("222222222222222222", "board:s1")] == 0.5
    assert w[("111111111111111111", "board:proj:i1")] == 1.0


def test_store_is_opened_read_only(store):
    sources.load(f"discord:{store}")
    db = sqlite3.connect(store)
    assert db.execute("select count(*) from kv").fetchone()[0] == 7   # untouched


def test_roles_and_visibility(responses):
    mod = [r for r in responses if r.respondent == "111111111111111111"]
    assert mod and all(r.roles == ["role-mod"] for r in mod)
    assert {r.visibility for r in responses if r.world == "other"} == {"business"}


def test_unknown_source_kind_refused():
    with pytest.raises(ValueError):
        sources.load("nope:x")


def test_feedback_records_latest_wins_and_unjustified_dropped(tmp_path):
    d = tmp_path / "records"
    d.mkdir()
    recs = [
        {"kind": "rating", "turn_id": "t1", "rater": {"discord_id": "a"}, "rating": "bad",
         "why": "wrong port", "justified": True, "created_at": "2026-11-14T00:00:00Z",
         "guild_id": G, "prompt": "which port is genesis"},
        {"kind": "rating", "turn_id": "t1", "rater": {"discord_id": "a"}, "rating": "good",
         "why": "fixed now", "justified": True, "created_at": "2026-11-15T00:00:00Z",
         "guild_id": G, "prompt": "which port is genesis"},
        {"kind": "rating", "turn_id": "t2", "rater": {"discord_id": "b"}, "rating": "good",
         "why": "", "justified": False, "created_at": "2026-11-15T00:00:00Z",
         "guild_id": G},
    ]
    (d / "2026-11-15.jsonl").write_text("\n".join(json.dumps(r) for r in recs), "utf-8")
    rs = sources.load(f"feedback:{tmp_path}")
    assert [(r.topic_id, r.choice, r.reason) for r in rs] == [("t1", "good", "fixed now")]


def test_poll_and_form_json(tmp_path):
    p = tmp_path / "poll.json"
    p.write_text(json.dumps({"id": "p", "question": "Q?", "results": [
        {"label": "A", "count": 4}, {"label": "B", "count": 1}]}), "utf-8")
    f = tmp_path / "forms.json"
    f.write_text(json.dumps({"submissions": [
        {"id": "s", "form_id": "f", "data": {"what": "more docs"}}]}), "utf-8")
    rs = sources.load(f"polls:{p}") + sources.load(f"forms:{f}")
    assert {(r.kind, r.choice or r.text) for r in rs} == {
        ("vote", "A"), ("vote", "B"), ("answer", "what: more docs")}


# -- weighting -------------------------------------------------------------------------

def test_decay_half_life():
    assert decay(0, 30 * 86400) == pytest.approx(0.5)
    assert decay(100, 0) == 1.0


def test_pair_cap_matches_board_rule():
    log = [{"at": T0, "w": 2.5}]
    assert capped(log, 2.0, T0 + 10) == pytest.approx(PAIR_CAP - 2.5)
    assert capped(log, 2.0, T0 + 8 * 86400) == 2.0          # outside the 7-day window


_FB = Path(__file__).resolve().parents[3] / "Library" / "packs" / "aitherium_feedback"


@pytest.mark.skipif(not (_FB / "board.py").is_file(),
                    reason="the feedback pack is only in the monorepo checkout")
def test_parity_with_feedback_board_when_importable():
    root = _FB
    # board.py is pure (no relative imports); load the FILE, not the pack, which
    # needs the Discord runtime
    spec = importlib.util.spec_from_file_location("_fb_board", root / "board.py")
    board = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(board)
    assert board.PAIR_CAP == PAIR_CAP and board.HALF_LIFE_DAYS == 30.0
    log = [{"at": T0, "w": 1.25}]
    assert board.capped(log, 2.0, T0 + 5) == capped(log, 2.0, T0 + 5)


def test_unweighted_votes_capped_per_pair():
    rs = [Response(kind="vote", source="t", world="g", topic_id=f"x{i}", topic="t",
                   respondent="v", at=T0 + i, choice="+", meta={"author": "a"})
          for i in range(5)]
    capped_rs = apply_pair_caps(rs)
    assert sum(r.weight for r in capped_rs) == pytest.approx(PAIR_CAP)
    self_vote = Response(kind="vote", source="t", world="g", topic_id="y", topic="t",
                         respondent="a", at=T0, choice="+", meta={"author": "a"})
    assert apply_pair_caps([self_vote])[0].weight == 0.0


def test_tally_uses_board_weights(responses):
    t = tally(responses, T0)
    assert t["board:s1"] == {"+": 2.0, "-": 0.5}
    assert t["poll:eb0aa787"] == {"Change to Authrizer": 2.0, "Keep ZeroAuthy": 1.0}


@pytest.mark.parametrize("yes,no,elig,passed", [
    (7, 0, 10, True), (5, 2, 10, True), (6, 0, 10, False), (4, 3, 10, False)])
def test_decision_rule(yes, no, elig, passed):
    assert decide(yes, no, elig)["passed"] is passed


# -- consent ---------------------------------------------------------------------------

def test_withdrawal_is_retroactive_and_reversible(tmp_path, responses):
    led = ConsentLedger(tmp_path / "c.jsonl")
    led.withdraw(G, "111111111111111111")
    assert not any(r.respondent == "111111111111111111" for r in led.filter(responses))
    led.grant(G, "111111111111111111")
    assert any(r.respondent == "111111111111111111" for r in led.filter(responses))


def test_opt_in_policy_defaults_to_no(tmp_path, responses):
    led = ConsentLedger(tmp_path / "c.jsonl", policy="opt_in")
    assert led.filter(responses) == []


def test_torn_ledger_line_does_not_lose_the_rest(tmp_path):
    p = tmp_path / "c.jsonl"
    led = ConsentLedger(p)
    led.withdraw("g", "u")
    with open(p, "a", encoding="utf-8") as f:
        f.write('{"broken')
    assert not led.person_allowed("g", "u")


# -- query -----------------------------------------------------------------------------

def test_query_cites_and_scopes(responses):
    ans = query("should we rename ZeroAuthy", responses, Scope(world=G), use_llm=False)
    assert ans.mode == "tally"
    assert "Change to Authrizer 2" in ans.answer
    assert ans.citations and all(c["ref"].startswith("discord://") for c in ans.citations)
    assert all(c["world"] == G for c in ans.citations)
    assert not any("111111111111111111" in json.dumps(c) for c in ans.citations)


def test_query_role_and_since(responses):
    rs = [r for r in responses if Scope(role="role-mod").admits(r)]
    assert rs and all("role-mod" in r.roles for r in rs)
    assert not [r for r in responses if Scope(since=T0 + 1).admits(r)]
    assert parse_since("7d", now=7 * 86400.0) == 0.0


def test_query_never_cites_across_worlds(responses):
    ans = query("rename zeroauthy", responses, use_llm=False)
    assert ans.mode == "refused" and ans.citations == []


def test_query_nothing_relevant(responses):
    ans = query("kubernetes autoscaling", responses, Scope(world=G), use_llm=False)
    assert ans.citations == [] and "No response" in ans.answer


def test_retrieve_keeps_whole_topics(responses):
    hits = retrieve("rename zeroauthy", [r for r in responses if r.world == G])
    assert len([r for r in hits if r.topic_id == "poll:eb0aa787"]) == 3


def test_llm_unreachable_falls_back_to_tally_and_says_so(responses):
    ans = query("rename zeroauthy", responses, Scope(world=G),
                chat_url="https://127.0.0.1:9/none")
    assert ans.mode == "tally"


# -- export ----------------------------------------------------------------------------

def test_export_is_anonymous_and_refuses_business(tmp_path, responses):
    m = export(responses, tmp_path / "out", salt=b"k")
    blob = "".join((tmp_path / "out" / f"crowd-{s}.jsonl").read_text("utf-8")
                   for s in ("train", "val", "test"))
    assert m["refused_non_public"] == 1 and "Private thing" not in blob
    for raw in ("111111111111111111", "444444444444444444", G):
        assert raw not in blob
    rows = [json.loads(x) for x in blob.splitlines()]
    assert m["rows"] == len(rows) == len([r for r in responses if r.visibility == "public"])
    assert all(r["respondent"] is None for r in rows if r["aggregate"])
    assert sum(m["counts"].values()) == m["rows"]


def test_scrub():
    assert scrub("hi <@123> mail a@b.co see https://x.y 123456789012345678") == \
        "hi <mention> mail <email> see <url> <id>"


# -- federation contract ---------------------------------------------------------------

def _crowd(n, world="w1", vis="public", topic="Dark mode?"):
    return [Response(kind="vote", source="t", world=world, topic_id="d", topic=topic,
                     respondent=f"m{i}", at=T0, choice="yes" if i % 3 else "no",
                     value=1.0 if i % 3 else -1.0, visibility=vis) for i in range(n)]


def test_aggregate_needs_world_opt_in(tmp_path):
    led = ConsentLedger(tmp_path / "c.jsonl")
    assert aggregate(_crowd(20), WorldPolicy(led))["topics"] == []
    led.grant("w1")
    out = aggregate(_crowd(20), WorldPolicy(led))
    assert out["topics"][0]["people"] == 20
    led.withdraw("w1")
    assert aggregate(_crowd(20), WorldPolicy(led))["worlds"] == 0


def test_aggregate_suppresses_under_k_and_pools_worlds(tmp_path):
    led = ConsentLedger(tmp_path / "c.jsonl")
    led.grant("w1")
    led.grant("w2")
    out = aggregate(_crowd(K_MIN - 1), WorldPolicy(led))
    assert out["topics"] == [] and out["suppressed_groups"] == 1
    pooled = aggregate(_crowd(6, "w1") + _crowd(6, "w2"), WorldPolicy(led))
    assert pooled["topics"][0]["people"] == 12 and pooled["topics"][0]["worlds"] == 2


def test_aggregate_never_takes_private_or_business(tmp_path):
    led = ConsentLedger(tmp_path / "c.jsonl")
    led.grant("biz")
    assert aggregate(_crowd(30, "biz", "business"), WorldPolicy(led))["worlds"] == 0


def test_aggregate_carries_no_text_or_people(tmp_path):
    led = ConsentLedger(tmp_path / "c.jsonl")
    led.grant("w1")
    blob = json.dumps(aggregate(_crowd(15), WorldPolicy(led)))
    assert "m1" not in blob and "respondent" not in blob


def test_event_pseudonymises_per_world():
    r = _crowd(1)[0]
    a, b = event(r, b"world-a"), event(r, b"world-b")
    assert a["person"] != b["person"] and "m0" not in json.dumps(a)
    assert a["schema"] == "aither.crowd.event.v1"


def test_themes_need_k_responses(tmp_path):
    led = ConsentLedger(tmp_path / "c.jsonl")
    led.grant("w1")
    rs = _crowd(12)
    for i, r in enumerate(rs):
        r.text = "dark theme please" + (" ask alice" if i < 3 else "")
    got = aggregate(rs, WorldPolicy(led))["topics"][0]["themes"]
    assert "dark" in got and "alice" not in got


def test_sentiment():
    assert sentiment(_crowd(2)[1]) == 1.0
    r = Response(kind="post", source="t", world="w", topic_id="t", topic="t",
                 respondent="p", at=0, text="this is broken and slow")
    assert sentiment(r) == -1.0


# -- cli -------------------------------------------------------------------------------

def test_cli_self_test():
    assert main(["--self-test"]) == 0


def test_cli_query_and_export(store, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("AWCROWD_HOME", str(tmp_path / "home"))
    assert main(["query", "rename zeroauthy", "--source", f"discord:{store}", "--no-llm",
                 "--scope", f"guild={G}", "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["citations"] and doc["mode"] == "tally"
    assert main(["export", "--out", str(tmp_path / "x"), "--source", f"discord:{store}"]) == 2
    assert main(["export", "--anonymized", "--out", str(tmp_path / "x"),
                 "--source", f"discord:{store}"]) == 0


def test_cli_consent_withdraw_then_query(store, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("AWCROWD_HOME", str(tmp_path / "home"))
    for m in ("111111111111111111", "222222222222222222", "333333333333333333"):
        assert main(["consent", "withdraw", "--world", G, "--person", m]) == 0
    capsys.readouterr()
    main(["query", "rename zeroauthy", "--source", f"discord:{store}", "--no-llm", "--json",
          "--scope", f"guild={G}"])
    doc = json.loads(capsys.readouterr().out)
    assert not [c for c in doc["citations"] if c["topic"].startswith("Rename")]


def test_discourse_source_file_and_query(tmp_path, capsys, monkeypatch):
    from awcrowd.sources import load
    monkeypatch.setenv("AWCROWD_HOME", str(tmp_path / "home"))
    snap = tmp_path / "discourse.json"
    snap.write_text(
        json.dumps(
            {
                "base_url": "https://forums.aitherium.com",
                "world": "forums.aitherium.com",
                "topics": [
                    {
                        "id": 77,
                        "slug": "oidc-federation",
                        "title": "Should Discourse use AitherIdentity OIDC?",
                        "category_id": 5,
                        "accepted_answer": {"post_number": 2},
                        "post_stream": {
                            "posts": [
                                {
                                    "id": 501,
                                    "post_number": 1,
                                    "username": "david",
                                    "created_at": "2026-12-08T10:00:00Z",
                                    "cooked": "<p>Proposing core OpenID Connect.</p>",
                                    "trust_level": 4,
                                    "actions_summary": [{"id": 2, "count": 5}],
                                },
                                {
                                    "id": 502,
                                    "post_number": 2,
                                    "username": "lyra",
                                    "created_at": "2026-12-08T11:00:00Z",
                                    "raw": "Yes — wire openid_connect_discovery_document directly.",
                                    "trust_level": 3,
                                    "actions_summary": [{"id": 2, "count": 11}],
                                },
                            ]
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    rows = load(f"discourse:{snap}")
    assert len(rows) == 2
    assert rows[0].source == "discourse.post" and rows[0].value == 5.0
    assert rows[1].choice == "accepted_answer"
    assert rows[1].ref == "https://forums.aitherium.com/t/oidc-federation/77/2"

    assert main(["query", "OpenID Connect", "--source", f"discourse:{snap}", "--no-llm", "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["citations"] and any("oidc-federation/77/2" in c["ref"] for c in doc["citations"])


def test_aggregate_isolates_private_rows_inside_a_public_world(tmp_path):
    """Regression: a world with both public and private/business rows
    must never federate non-public rows.
    """
    led = ConsentLedger(tmp_path / "c.jsonl")
    led.grant("w1")
    public_rows = _crowd(10, "w1", "public", topic="Public topic")
    private_rows = _crowd(15, "w1", "private", topic="Secret topic")
    business_rows = _crowd(15, "w1", "business", topic="Client topic")
    out = aggregate(public_rows + private_rows + business_rows, WorldPolicy(led))
    topics = [t["topic"] for t in out["topics"]]
    assert topics == ["public topic"]


def test_world_policy_refuses_k_below_one(tmp_path):
    led = ConsentLedger(tmp_path / "c.jsonl")
    with pytest.raises(ValueError, match="k must be >= 1"):
        WorldPolicy(led, k=0)


def test_parse_since_preserves_timezone_offsets_and_z():
    utc_ts = parse_since("2026-12-30T15:00:00Z")
    offset_ts = parse_since("2026-12-30T10:00:00-05:00")
    assert utc_ts == pytest.approx(offset_ts)


def test_ask_scheduler_refuses_non_http_scheme():
    from awcrowd.query import ask_scheduler

    assert ask_scheduler("q", "ev", url="file:///etc/passwd") is None


def test_weighting_validation_and_uppercase_url_scrub():
    with pytest.raises(ValueError, match="half_life_days"):
        decay(0, 100, half_life_days=0)
    with pytest.raises(ValueError, match="non-negative"):
        decide(-1, 2, 10)
    assert scrub("See HTTPS://EXAMPLE.COM/secret") == "See <url>"

