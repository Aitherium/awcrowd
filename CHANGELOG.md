# Changelog

All notable changes to `awcrowd` are recorded here.

## [0.1.0] - 2026-11-15

### Added

- **awcrowd**: one response model for poll votes, form answers, feedback posts and ratings with a reason, read from the stores that already hold them (a Discord bot's guild store, feedback records, poll and form JSON), with no counter of its own.
- **awcrowd**: source-fixed vote weights, a per-pair cap and a 30-day half-life; `awcrowd decide` for a 70% turnout + 65% yes community vote.
- **awcrowd**: a consent ledger (a person's withdrawal is retroactive; a world opts in before its aggregates federate).
- **awcrowd**: `awcrowd query` scoped by world, role and time, answering with the supporting responses cited, through one scheduler chat call with a tally fallback.
- **awcrowd**: `awcrowd export --anonymized` (salted pseudonyms, scrubbed text, split by topic, non-public worlds refused) and the cross-world aggregate contract (k >= 10, suppressed groups counted, no text or people).
