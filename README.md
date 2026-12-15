# ScoutGPT

Scouting-data preparation and a small Next.js/PostgreSQL API over StatsBomb open
data. The current dataset is the 2018 World Cup (competition 43, season 3).
The ingestion CLI builds statistics, playing-time records and style embeddings;
the chat and model tool-calling interface is still to be implemented.

## Style search

From `ingest`, after installing `requirements.txt` into its virtual environment:

```powershell
python search.py "frequently attempts tackles and interceptions" --position "Defensive midfielder"
python search.py --like "Luka Modrić"
python search.py --like "Toni Kroos" --competition-id 43 --season-id 3
python -m pytest tests
```

Search defaults to competition 43 / season 3 and uses `READONLY_DATABASE_URL`.
Free-text queries require `OPENAI_API_KEY`; `--like` reuses a stored vector and
does not call OpenAI. Ambiguous player names must be made more specific. Position
filters are case-insensitive and repeatable. Result count is limited to 1–50.

Profiles require at least 180 elapsed minutes and compare per-90 statistics within
the same tournament and position group. Player names and teams are excluded from
the embedded text. Tackles/interceptions describe defensive activity, not
necessarily successful ball recoveries. Total xG per 90 describes shooting threat,
not the average quality of an individual shot.

## Progression definition

`is_progressive()` measures reduction in distance to the centre of the opposing
goal, using [Wyscout-style thresholds](https://dataglossary.wyscout.com/progressive_pass/)
of 30 metres within the own half, 15 metres across halves and 10 metres within the
opponent's half. StatsBomb's normalized 120×80 coordinates are mapped to an
assumed **105×68 metre reference pitch**. This is an approximation rather than
an official Wyscout metric. Missing/out-of-bounds locations do not qualify.
Progressive passes count completed passes excluding set pieces; progressive
carries use the same distance rule.

Fresh databases use `db/schema.sql`. Existing databases that used the original
progression function need `db/migrations/003_progression_metres.sql`, followed by
statistics recalculation and profile regeneration. Re-downloading events is not
required. PostgreSQL regression tests run when `SCOUTGPT_TEST_DATABASE_URL` points
to a migrated database. They read project data and use session-local temporary
tables for the rollback test; they do not change project tables.

## Known retrieval limitations

- Very short descriptions can match an unintended role. Use a full description
  with a position filter; automatic question rewriting is not implemented yet.
- Similarity returns a style shortlist. Use SQL for exact statistical rankings.
  Similar profiles can tie or have nearly identical scores.
- Goalkeeper profiles cover distribution only, so goalkeeper results are coarse.
- Small role groups produce coarse percentiles; the 180-minute cutoff does not
  remove all small-sample uncertainty.
- Main position is the most frequent event position, rather than a time-weighted
  reconstruction of tactical roles.

Data source: [StatsBomb Open Data](https://github.com/statsbomb/open-data).
