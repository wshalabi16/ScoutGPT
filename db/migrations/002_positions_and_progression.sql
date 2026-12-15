-- For databases created before positions and progressive actions were tracked.
-- Fresh databases get these from schema.sql and do not need it. Safe to re-run.
ALTER TABLE player_match_stats
    ADD COLUMN IF NOT EXISTS progressive_passes  INTEGER DEFAULT 0,
    ADD COLUMN IF NOT EXISTS progressive_carries INTEGER DEFAULT 0;

ALTER TABLE player_tournament_stats
    ADD COLUMN IF NOT EXISTS progressive_passes  INTEGER DEFAULT 0,
    ADD COLUMN IF NOT EXISTS progressive_carries INTEGER DEFAULT 0,
    ADD COLUMN IF NOT EXISTS primary_position    TEXT,
    ADD COLUMN IF NOT EXISTS position_group      TEXT;

-- Same definition as in schema.sql.
CREATE OR REPLACE FUNCTION is_progressive(x1 numeric, y1 numeric, x2 numeric, y2 numeric)
RETURNS boolean LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE
        WHEN x1 IS NULL OR y1 IS NULL OR x2 IS NULL OR y2 IS NULL THEN false
        WHEN NOT (x1 BETWEEN 0 AND 120 AND x2 BETWEEN 0 AND 120
                  AND y1 BETWEEN 0 AND 80 AND y2 BETWEEN 0 AND 80) THEN false
        WHEN (x1 < 60) <> (x2 < 60) THEN d.start_dist - d.end_dist >= 15
        WHEN x1 < 60              THEN d.start_dist - d.end_dist >= 30
        ELSE                           d.start_dist - d.end_dist >= 10
    END
    FROM (SELECT sqrt(((120 - x1) * 105 / 120) ^ 2 + ((40 - y1) * 68 / 80) ^ 2) AS start_dist,
                 sqrt(((120 - x2) * 105 / 120) ^ 2 + ((40 - y2) * 68 / 80) ^ 2) AS end_dist) d
$$;
