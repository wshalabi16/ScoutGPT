-- Accent-insensitive name search ("Modric" finds "Luka Modrić").
-- Fresh databases get this from schema.sql and do not need it. Safe to re-run.
CREATE EXTENSION IF NOT EXISTS unaccent;
