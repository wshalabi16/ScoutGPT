-- Correct databases where migration 002 originally compared coordinate units
-- with metre thresholds. Safe to re-run. Recalculate stats and regenerate
-- profiles after applying; no StatsBomb download is required.
-- Normalize onto an assumed 105x68 metre pitch, matching schema.sql.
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
