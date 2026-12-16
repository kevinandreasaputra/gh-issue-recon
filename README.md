# gh-issue-recon

Find **repeated developer problems** in GitHub issues — deduplicated,
evidence-scored, and ranked for the smallest useful tool to build next.

Built by [Open Tools Lab](https://github.com/kevinandreasaputra) (MausBot
department for free open-source tools) as its own recon engine: a Scout
collects field evidence, this tool keeps the ledger so a problem reported
on different days and platforms accumulates proof instead of starting
from zero every morning.

## Why

One issue is one anecdote. A problem becomes worth building for when
**independent sources** report it, a concrete reproduction exists, there
is no good workaround, and nobody already owns a fix. This tool tracks
exactly that, in a plain JSON ledger you can commit, diff, and review.

## Quick start

Requires Python 3.9+. Uses the `gh` CLI if installed (authenticated),
otherwise falls back to the public GitHub HTTP API.

```bash
pip install -e .

# 1. scan fresh issues from target repos into a ledger
#    (top commented candidates also get their comments scanned for
#    existing-fix claims: --comment-limit, default 5, 0 disables)
gh-issue-recon scan --ledger ledger.json \
  --repo langchain-ai/langchain \
  --repo langchain-ai/langgraph \
  --days 14 --limit 15

# 2. import a Scout recon report (markdown table with issue links)
gh-issue-recon seed-recon recon-harian.md --ledger ledger.json

# 3. attach independent evidence (X / Threads / LinkedIn / HN / forum...)
gh-issue-recon add-source --ledger ledger.json --kind threads \
  --url https://www.threads.net/t/example \
  --quote "same QueueFull crash when closing stream" \
  --match-url https://github.com/langchain-ai/langgraph/issues/10158

# 4. ranked report: READY = b>=2 independent sources, score>=5, no existing fix
gh-issue-recon rank --ledger ledger.json --md report.md

# 5. weekly digest (status counts, top candidates, evidence from the last 7 days)
gh-issue-recon digest --ledger ledger.json --md digest.md
```

## Scoring (transparent heuristic v1)

| Signal | Points |
|---|---|
| Concrete repro (code block, traceback, expected/actual) | +2 |
| No workaround mentioned | +1 |
| Comments >= 5 | +1 |
| Reactions >= 3 | +1 |
| Reported across >=2 repos/sources | +2 |
| Someone already claims a tested fix on a fork/PR | -3 (blocks READY) |

Gate: a candidate is `READY` only with **b >= 2 independent sources**,
score >= 5, and no existing-fix claim. Everything else stays `TUNDA`.
The score is a filter, not a verdict — human/analyst review decides.

## Ledger format

`ledger.json` is versioned, diffable JSON: candidates with sources
(kind, url, date, quote), repos, issue numbers, signals, status
(`BARU → TUNDA → READY → DIBANGUN → SELESAI`, or `DITOLAK`).

## Tests

```bash
python -m pytest tests/ -q   # or: python -m unittest discover tests
```

## License

MIT — see `LICENSE`. Maintained by Kevin Andrea Saputra
([@kevinandreasaputra](https://github.com/kevinandreasaputra)).
