# ScoutGPT

**Ask football scouting questions in plain English, answered from real match data.**

**Live demo: [scout-gpt-psi.vercel.app](https://scout-gpt-psi.vercel.app/)**

ScoutGPT is a chat assistant over StatsBomb's free event data for every complete international
tournament it publishes. An LLM answers each question by calling two tools, SQL for exact numbers
and vector search for playing style, and the app shows every call next to its answer, so you can
check where each figure came from.

> "Who scored the most goals at the 2022 World Cup, and how did their xG compare?"
> → runs a SQL query, then: *Kylian Mbappé scored 8 from 4.23 xG, 3.77 goals above expectation.*
>
> "Which Euro 2024 players had a similar style to Toni Kroos at the 2018 World Cup?"
> → searches style profiles, with a note that styles are compared relative to each tournament's players.

## Coverage

All complete international tournaments in StatsBomb open data: every match, every team's full run.

| Men's | Matches | Women's | Matches |
|---|---|---|---|
| FIFA World Cup 2018 | 64 | Women's World Cup 2019 | 52 |
| UEFA Euro 2020 | 51 | UEFA Women's Euro 2022 | 31 |
| FIFA World Cup 2022 | 64 | Women's World Cup 2023 | 64 |
| African Cup of Nations 2023 | 52 | UEFA Women's Euro 2025 | 31 |
| UEFA Euro 2024 | 51 | | |
| Copa América 2024 | 32 | | |

That is 492 matches, 1.72M events, 3,415 players and 2,717 player style profiles.

**Not included:** club football (the free club data is partial or ends in 2015/16), World Cups
1958–1990 (only a handful of archive matches each), transfers, injuries, ages and market values.
The assistant says so instead of guessing.

A **tournament picker** limits each conversation to one tournament, all men's or all women's
tournaments. Men's and women's data are never mixed. Changing the picker starts a new conversation.

## How it works

```mermaid
flowchart LR
    U[Browser] -->|question + scope| R["/api/chat<br/>(Next.js)"]
    R <-->|tool calls| M[OpenAI model]
    R -->|queryStats: one read-only SELECT| DB[(PostgreSQL<br/>+ pgvector)]
    R -->|findSimilarPlayers: vector search| DB
    I[Python ingest] -->|events → stats → style profiles| DB
    S[StatsBomb open data] --> I
```

- **Ingest (Python):** downloads StatsBomb events, computes per-match and per-tournament stats
  (goals, xG, passes, progressive actions, playing time from period timestamps), and writes a
  text style profile for every player with 180+ minutes: per-90 percentiles against the same
  position group in the same tournament, embedded with `text-embedding-3-small`.
- **Chat (Next.js, Vercel AI SDK):** `gpt-5.4-mini` at temperature 0 with two strict tools:
  - `queryStats` runs one model-written SELECT (at most 50 rows returned). The tool description
    carries the schema and stat definitions.
  - `findSimilarPlayers` searches style profiles by a description, which the model rewrites into
    profile vocabulary with a position filter, or by a reference player (nicknames such as
    "Pedri" work).
- **Deployment:** Vercel (Portland) and Neon Postgres (Oregon), loaded from a 17 MB snapshot of the
  derived tables. The 900 MB of raw events are not needed to run the app.

## Design decisions

**The database enforces the tournament scope, not the prompt.** The model may forget a
`WHERE season_id = …`. So every request runs in a read-only transaction where the server sets the
scope, and PostgreSQL row-level security hides rows from every other tournament. An unfiltered
`SELECT SUM(goals)` under the World Cup 2022 scope returns that tournament's total. Without a scope,
queries return nothing.

**Model-written SQL gets several independent guards:**
1. A read-only database role. It cannot write even if everything else fails.
2. A read-only transaction with a 5-second statement timeout, plus a client-side cancellation
   deadline that Stop also uses.
3. A SQL check: one SELECT statement, no comments, and only functions from an allowlist of
   reporting functions. This blocks functions such as `query_to_xml()` that execute SQL hidden in
   a string.

**`set_config` and hosted Postgres.** A SQL-executing function could otherwise call
`set_config()` to switch its own scope mid-query. Migration 007 revokes that function from all
non-superuser roles, so the database itself refuses it; CI and local Docker run with that revoke.
Neon, like most managed hosts, does not allow revoking built-in functions. So in production the
function allowlist above is the guard for this one path. The trade-off was accepted on purpose:
every row is public StatsBomb data, so the scope protects answer correctness, not secrets. The
read-only role and timeouts are still enforced by the database.

**Stats stay per tournament.** Under an "all tournaments" scope the model is told to report each
player's numbers per tournament and never add them up unless asked.

**Style is relative, not absolute.** Profiles rank players against their own tournament's peers.
"Similar to Kroos in 2018" means a similar style relative to each tournament, not the same level
and not improvement over time. The tool result carries that caveat, so the model repeats it.

## Evaluation

48 questions in four groups, run against the real app: 23 exact statistics, 7 style searches,
8 tool-routing checks and 10 refusal or clarification checks. Each case checks that the right
tools ran **successfully** and that the key numbers appear in both the SQL results and the
answer, never the exact wording.

- **Independent ground truth.** [`evals/truth.py`](evals/truth.py) computes expected answers
  straight from StatsBomb's raw JSON, pinned to a fixed revision. It uses only the standard
  library and shares no code with the ingest, so ingest bugs show up as disagreements instead of
  being confirmed.
- **28 facts are also checked directly against the database**, without the model.
- **CI** ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)): every push runs Python and web
  tests, lint, types, the build, the Docker image, and database tests on the checksum-verified
  snapshot. The LLM evals run on pull requests and on demand, and fail the build below 85%.

Latest GitHub Actions run: **48/48**. Temperature 0 reduces but doesn't remove run-to-run
variation, so the gate is 85%, not 100%.

## Known failure modes

From the [eval failure log](evals/failure-log.md):

**Caught and fixed**
- **Key passes left out every assist.** StatsBomb marks a pass before a goal separately from one
  before a missed shot, and the ingest counted only the latter. Found by the independent ground
  truth.
- **Bench bookings counted as matches played.** An unused substitute booked on the bench got a
  0-minute appearance that counted as a match.
- **Tournament goal totals included penalty shootouts.** The model counted goal events instead of
  summing match scores, until the tool description said otherwise.
- **Team names failed with exact matches.** StatsBomb uses "Côte d'Ivoire", "England Women's",
  "Scotland W" and "WNT Finland". The model now matches names loosely and lists the names in scope
  before saying a team is missing.
- **Tool inputs were not strict.** The model sometimes left out a nullable field and the call
  failed validation. The AI SDK sends OpenAI tools as non-strict unless asked, so both tools are
  now marked strict.

**Known limitations**
- **Refusal checks match phrases.** A correct decline worded in a new way can fail, and a wrong
  answer containing "not in the data" can pass. Inspect the eval report even when CI is green.
- **Small samples.** Teams play 3–7 matches per tournament. Players under 180 minutes get no style
  profile, and small position groups make percentiles coarse.
- **Style scores are a shortlist, not a ranking.** Similarity scores are often within 0.01 of each
  other. Goalkeeper profiles cover distribution only, with no shot-stopping data.
- **Query plans under row-level security.** PostgreSQL cannot estimate how selective the scope
  check is. Typical queries take 1–150 ms, but a complex query over raw events can choose a slow
  plan and hit the 5-second timeout; the model then retries with a simpler query.
- **Positions** come from the most frequent event position, not a minute-by-minute tactical role.

## Running locally

Needs Docker Desktop, Python 3.10+, Node.js 22+ and an OpenAI API key.

```bash
cp .env.example .env              # then set OPENAI_API_KEY
docker compose up -d db           # PostgreSQL 16 + pgvector, schema applied on first start

cd ingest
python -m venv .venv && source .venv/Scripts/activate   # macOS/Linux: .venv/bin/activate
pip install -r requirements.txt
python pipeline.py --all          # all ten tournaments: about 45 minutes, under $0.05 of embeddings

cd ../web
npm install
npm run dev                       # http://localhost:3000
```

The web app reads `OPENAI_API_KEY`, `READONLY_DATABASE_URL` and optional `CHAT_MODEL` from the root
`.env`. It never loads the admin `DATABASE_URL`.

**Tests** (from the repository root). Database tests skip unless `SCOUTGPT_TEST_DATABASE_URL` is
set, and they run as the read-only role, like the app:

```bash
export SCOUTGPT_TEST_DATABASE_URL=postgresql://scout_readonly:readonly@localhost:5432/scoutgpt
(cd ingest && python -m pytest -q)     # ingest, data integrity checks
python -m pytest -q evals              # eval scorer, database vs. ground truth
(cd web && npm test)                   # web, incl. scope and SQL-guard tests
python evals/run.py --threshold 0.85   # LLM evals against the running app (a few cents per run)
```

## Deploying

1. Create an empty Postgres 16 database (e.g. Neon) and load the snapshot. This creates the
   read-only role with a random password and prints its connection string:
   ```bash
   TARGET_DATABASE_URL='postgresql://owner:…@host/db?sslmode=require' bash db/deploy_snapshot.sh
   ```
2. Import the repository into Vercel:
   - **Root directory:** `web`
   - **Install command:** `npx -y npm@11.6.2 ci`
   - **Environment variables:** `READONLY_DATABASE_URL` (from step 1) and `OPENAI_API_KEY`
3. Set the function region next to the database in [`web/vercel.json`](web/vercel.json).
4. Add a firewall rate-limit rule on `/api/chat`, and a spending limit on the OpenAI key.

**When the data changes**, re-export with `db/export_snapshot.sh`, upload it as a new GitHub
Release, update `SNAPSHOT_TAG` in the CI workflow, and commit the new `db/snapshot.sha256`. See
[`evals/README.md`](evals/README.md).

## Project layout

```
db/        schema.sql, migrations, snapshot export and deploy scripts
ingest/    StatsBomb → PostgreSQL pipeline, style profiles, tests
web/       Next.js app: chat UI, /api/chat, tools, scope handling, tests
evals/     eval cases, independent ground truth, runner, failure log
.github/   CI workflow and snapshot-restore action
```

## Stat definitions

- **Goals, shots and xG** exclude penalty shootouts. Own goals are not credited to a player.
- **Minutes** are elapsed playing time, including stoppage time, from each period's timestamps.
- **Key passes** are passes leading directly to a shot, including assists.
- **Progressive passes and carries** move the ball at least 30 m closer to goal within a team's
  own half, 15 m across halves, or 10 m within the opponent's half. This follows
  [Wyscout's thresholds](https://dataglossary.wyscout.com/progressive_pass/), with StatsBomb's
  120×80 coordinates mapped onto an assumed 105×68 m pitch, so it is an approximation, not an
  official metric. Progressive passes count completed open-play passes only.

## Data and attribution

<img src="https://raw.githubusercontent.com/hudl/open-data/4b73468fc5b0f1950f9f66fada70ad3a4f9327cb/img/SB%20-%20Icon%20Lockup%20-%20Colour%20positive.png" alt="StatsBomb" width="200">

Data source: **StatsBomb** [open data](https://github.com/statsbomb/open-data), used under
StatsBomb's open data terms. This project is not affiliated with or endorsed by StatsBomb.
