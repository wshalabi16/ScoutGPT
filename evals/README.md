# Chat evaluations and CI data

The suite contains 48 questions: 23 exact statistics, 7 retrieval checks, 8 routing checks
and 10 refusal/clarification checks. Run it against a running app:

```powershell
ingest/.venv/Scripts/python.exe evals/run.py --threshold 0.85
```

Use `--base-url`, `--only <case-id>` or `--group <group>` to target another server or a
subset. Results and full tool outputs are saved under `evals/results/` (ignored by Git).
`--log` also appends failures to the committed failure log. A selected case's scope must
be loaded; incomplete coverage fails before spending on model calls.

The statistics oracle reads raw StatsBomb JSON independently of ingest and is pinned to
the Git revision in `truth.py`. Regenerate it with `python evals/truth.py`; commit both
`ground_truth.json` and `ground_truth.meta.json`. The metadata verifies the source revision,
generator and generated answers, with line endings normalized across Windows and Linux.
The 28 stored facts are also compared directly with the database in ordinary CI, without
calling an LLM. Set `SCOUTGPT_TEST_DATABASE_URL` to run these checks locally as the read-only role.

## GitHub setup

1. From Git Bash at the repository root, run `bash db/export_snapshot.sh`. It first runs
   the raw-data integrity checks, then writes `scoutgpt-data.dump` and `db/snapshot.sha256`.
   Commit the checksum and upload that exact dump as a release asset named
   `scoutgpt-data.dump` on the `data-v1` release. The dump is deliberately ignored by Git.
   Future data updates need a new release tag, updated `SNAPSHOT_TAG` and reviewed checksum.
2. Add an `OPENAI_API_KEY` repository Actions secret for the paid eval job. No API key is
   needed for unit tests, snapshot database checks, lint, types, build or Docker build.

Use the snapshot exported after the latest data and nickname changes, rather than an
earlier copy with the same filename. Before uploading, compare its SHA-256 with
`db/snapshot.sha256` (`Get-FileHash scoutgpt-data.dump -Algorithm SHA256` in PowerShell).
The release asset and the checksum in the commit being tested must match exactly.

Every push and PR to main runs the free checks. Paid evals run on same-repository PRs
to main (excluding Dependabot) and manual dispatches; fork PRs have no API secret and
skip the paid job. CI restores the checksum-verified snapshot into a fresh PostgreSQL 16
service using that container's matching PostgreSQL clients. Raw events are omitted, so
two raw-event integrity checks skip; those checks run before exporting the snapshot.

## What a passing result means

Each case requires a completed, error-free stream, its required successful tools, and its
specified facts or metadata. Exact facts must appear in SQL results as well as the answer;
multi-player and multi-tournament claims are checked within their corresponding prose
clauses or table rows. Failed tools, abnormal finishes and malformed streams fail the case.

These remain deterministic English rubrics, not a semantic proof of every sentence.
Refusal patterns can still miss paraphrases or accept a disclaimer alongside an unsupported
claim. Retrieval checks validate reference profiles, filters and returned rows; they do not
judge whether a shortlist is tactically convincing. Temperature 0 reduces sampling variation
but does not guarantee identical output. The 85% gate allows 7 failures out of 48; inspect the
failure artifact even when the job passes.
