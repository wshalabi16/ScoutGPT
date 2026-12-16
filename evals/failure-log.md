# Eval failure log

What the evals caught, and what was done about it. This becomes the README's "known failure
modes" section. Curated entries are written by hand; `python evals/run.py --log` appends the raw
failures of a run below them.

## 2026-12-16: first run, 34/45 (76%)

Model `gpt-5.4-mini`, temperature 0. Women's World Cup 2023 and Women's Euro 2025 were still
loading (2 failures, not counted below).

**Real bugs**
- **Key passes left out every assist** (`modric-key-passes-wc2018`: 17, truth 18). The ingest
  counted `pass_shot_assist` only, but StatsBomb flags a pass before a goal as `goal_assist`
  instead, never both. 96 assists were missing at WC 2018 alone, and the "creates chances" style
  trait was skewed with them. Found only because the ground truth is computed from raw JSON
  independently of the ingest. Fixed in `aggregate_player_stats`; re-aggregated every tournament
  with `pipeline.py --all --reaggregate`.
- **Tournament goal totals included penalty shootouts** (`highest-scoring-tournament`: 198,
  truth 172). The model counted goal events, including period 5, instead of summing match
  scores; its first attempt also hit the 5 s timeout scanning events. Fixed by a rule in the
  tool description: sum `matches.home_score / away_score` for match, team and tournament goals.
- **No relative-style caveat for cross-tournament matches** (`kroos-2018-to-euro2024`), although
  the instructions ask for it. Fixed by returning the caveat as a `note` in the tool result,
  which the model repeats more reliably than a system instruction.
- **Out-of-scope answers did not mention the tournament picker** (`scope-other-tournament`). It
  declined correctly but did not tell the user how to switch. Instruction made explicit.

**Eval bugs (the answer was fine)**
- Declines written with curly apostrophes ("can’t") did not match the patterns. Answers are
  now normalised before matching.
- "I can only show stats from the tournaments in the data, not club football" was a correct
  decline that the patterns missed. Patterns widened.
- `like-de-bruyne-wc2022` required `choice: "only"`, but the model passing the tournament
  explicitly (`requested`) is equally correct. Check removed.

**Seen, not failing**
- A model-written query quoted `'Women's World Cup 2023'` without escaping and got a syntax
  error; it recovered. The tool error is returned to the model, which may retry twice.
- Refusal checks match phrases, so they are the least precise group: a decline worded in a new
  way fails, and a wrong answer containing "not in the data" passes.

## 2026-12-16: after the fixes, 44/45 (98%)

All ten tournaments loaded and re-aggregated. Every exact, retrieval and routing case passed,
including all four that failed for real in the first run.

- **Eval bug:** `refuse-injuries` declined correctly ("I can’t tell who was injured… I only
  have match and player performance stats, not injury reports") but matched no pattern.
  Patterns widened ("can't tell", "only have").

## 2026-12-16: CI mode (snapshot without raw events, standalone build), 44/45 then 45/47

**Real bugs**
- **Team names compared with `=`** (`ivory-coast-matches-afcon2023`: "I couldn’t find any
  matches for Ivory Coast"). StatsBomb names the team "Côte d'Ivoire", and women's teams carry
  inconsistent suffixes or prefixes ("England Women's", "Scotland W", "WNT Finland"), so exact
  matches on common names fail, worst in women's scopes. It passed on the dev server by luck of
  the query it wrote. Fixed in the tool description: the naming patterns, ILIKE for team names,
  and "list the names in scope and retry before saying it is missing". Added two women's team
  cases (`england-goals-weuro2022`, `finland-matches-weuro2022`).
- **Bench bookings counted as matches played.** An injury answer listed players with
  0 minutes but `matches_played = 1`. All 15 such rows were unused substitutes booked on the
  bench: any event creates a stats row, and every row counted as a match. Fixed
  (`matches_played` counts only rows with minutes), re-aggregated, and covered by a new data
  check and an eval case checked against StatsBomb's raw lineups (`schick-matches-euro2024`:
  2, not 3).

**Eval bugs**
- Two more correct declines matched no pattern ("club data like Inter Miami isn’t in scope",
  "I can’t determine who was injured"). Over four runs the refusal patterns produced four false
  failures and caught no wrong answer. Widened once more, structurally; if this keeps happening
  the refusal group should move to a small LLM judge instead of phrase lists.

## 2026-12-16: final, 48/48 in CI mode, 47/48 on the dev server

- `refuse-injuries` (dev server) listed players with 0 minutes as possibly injured without
  saying plainly that injuries are not recorded. A weak decline: the check is right to fail
  it. It passed in CI mode. Temperature 0 does not make answers fully repeatable, so the CI
  threshold is 85%, not 100%.

## 2026-12-16: Step 5 review with a stricter scorer

The earlier 48/48 was not sufficient evidence. Replaying the saved responses found a
false pass: the Pedri style tool failed to resolve his full name, then a general SQL
ranking passed because merely attempting the required tool counted as success.
Adversarial scorer tests also accepted swapped tournament totals, shared first names,
failed/empty queries followed by invented numbers, and abnormal stream finishes.

**Corrections**
- Required tools must succeed. Exact facts must also appear in SQL results, with
  multi-player/multi-tournament answer numbers associated with their own clauses/table rows.
  Invalid inputs, unfinished tools, malformed streams, abnormal finishes and transport
  errors are recorded. Failures retain the raw stream for diagnosis.
- StatsBomb lineup nicknames now populate existing players without creating appearances;
  both SQL instructions and style lookup support football names such as Pedri.
- Independent truth is pinned to StatsBomb revision
  `4b73468fc5b0f1950f9f66fada70ad3a4f9327cb`. All 553 reused cache files were verified
  against that revision's Git blob IDs before regeneration. Source/generator/output hashes
  guard against stale truth. Twenty-eight direct database comparisons check the stored
  facts without involving the model or ingest implementation.
- Injury prompts explicitly prohibit zero-minute/absence proxies; the injury eval also
  requires no tool calls. Style answers must identify the reference tournament, and
  named-player similarity/style requests must start with the style tool.
- CI skips paid evals for fork/Dependabot PRs, verifies a committed snapshot checksum,
  uses the service container's PostgreSQL clients and copies standalone static assets.

**Observed runs, not a guarantee of repeatability**
- First stricter run: **46/48**. Modrić's reference tournament was omitted, and the injury
  answer treated zero-minute records as an injury proxy. Both prompted the changes above.
- Second run: **46/48**. Those two passed; two style requests fell back to SQL.
- Final run: **47/48**. All 23 exact, 7 retrieval and 8 routing cases passed. The remaining
  `scope-other-tournament` answer said Mbappé's 2022 stats were unavailable instead of
  explaining the 2018 scope and suggesting the picker. Its five queries exposed no
  out-of-scope data: database scope enforcement worked, but the explanation was wrong.

**Local verification**
- Full source database: **116 Python/eval tests passed** (60 ingest, 28 scorer, 28 oracle).
- Fresh restore without raw events: **114 passed, 2 raw-event checks skipped**; all
  **126 web tests passed** against the restored database.
- Build, TypeScript, lint, actionlint and Docker build passed. Production page and all
  eight referenced JavaScript/CSS assets returned HTTP 200.
- All ten tournaments/492 matches passed the export's raw-data checks. The 17 MB dump
  and checksum file are ready for the release setup; GitHub execution itself has
  not yet been tested. See `evals/README.md` for setup and rubric limitations.

## 2026-12-16: first GitHub Actions run, 47/48

- **Tool inputs were not strict** (`kroos-2018-to-euro2024`). The model sometimes omitted
  `description` instead of sending `null`, the call failed schema validation, and in CI the
  model fell back to SQL instead of retrying (locally it retried, so the case passed and hid
  the problem). Reproduced in 3 of 5 local runs. Cause: the AI SDK sends OpenAI tools with
  `strict: false` unless a tool sets `strict: true`; the schemas were already written for
  strict mode (every field present, optional ones nullable). Fixed by marking both tools
  strict, with a unit test. Afterwards: 0 validation errors in 15 repeats of the style cases,
  and 48/48 locally. Remaining tool errors in that run were the model's own SQL mistakes,
  which it corrected, and the intended ambiguity error for "Silva".
