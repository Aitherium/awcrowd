# awcrowd

**Aither World Crowd** - ask your crowd, keep every answer, and ask the answers a question.

Feedback lives in many places at once: a suggestion board, a chat poll, a survey form, a
forum thread, a rating with a reason. awcrowd reads them into one model and answers
questions over them with the supporting responses cited. It keeps no counter of its own:
every tally is recomputed from the responses, so the number always traces to the votes.

```bash
pip install -e .
awcrowd --self-test
awcrowd sources --source discord:/path/to/guilds.db
awcrowd query "should we rename the product?" --source discord:guilds.db --scope guild=<id> --since 30d
awcrowd export --anonymized --out ./crowd-corpus --source discord:guilds.db
awcrowd consent withdraw --world <guild> --person <member>
awcrowd decide --yes 7 --no 2 --eligible 10      # 70% turnout + 65% yes
```

## The response model

`Response(kind, source, world, topic_id, topic, respondent, at, choice, value, text,
reason, weight, roles, ref, visibility)` where `kind` is `vote`, `answer`, `post` or
`rating`. `ref` is the citation: where to look the response up.

## Sources (read-only)

| spec | reads |
|---|---|
| `discord:<guilds.db>` | an awdiscord guild store: community polls, suggestion and project boards (weighted votes), native poll results, member roles |
| `feedback:<dir>` | feedback records (`aither.feedback.v1`): ratings with the rater's reason |
| `polls:<file.json>` | poll results JSON (per-option counts) |
| `forms:<file.json>` | form submissions JSON |
| `discourse:<url-or-file.json>` | Discourse topic/category JSON snapshot or live read-only Discourse forum URL |

## Weighting and caps

A weight the source fixed at cast time is used as is. Unweighted votes default to 1.0 and,
when the topic names an author, are capped at 3 weighted points per voter->author pair per
rolling 7 days. Self-votes count 0. Decay is a 30-day half-life.

## Consent and privacy

- A person can withdraw in a world; their responses vanish from query, aggregate and export.
- `export --anonymized` HMACs people, worlds and topics under a salt it never writes,
  scrubs mentions, ids, emails and URLs, splits by topic, and refuses non-public worlds.
- Cross-world `aggregate` returns counts, shares, sentiment and themes only, suppresses any
  group under k=10 people, and includes a world only after its admins opt in.

## The model call

`query` makes one chat completion to `AWCROWD_CHAT_URL` (default a local scheduler at
`https://127.0.0.1:8150/v1/chat/completions`) over the cited evidence only. When it cannot,
the answer is the weighted tally and `mode` says `tally`.
