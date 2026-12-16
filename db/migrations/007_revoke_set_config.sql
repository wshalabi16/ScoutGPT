-- SQL-executing functions such as query_to_xml() can run set_config() from inside a SELECT
-- and switch scoutgpt.scope mid-query. Nested SET is rejected by PostgreSQL ("SET is not
-- allowed in a non-volatile function"), so revoking set_config() leaves the server's own
-- SET LOCAL as the only way to choose a scope. Execute is granted to PUBLIC by default and
-- every role inherits it, so revoking from scout_readonly alone would change nothing.
-- This applies to every non-superuser role in this database; the owner (superuser) is unaffected.
REVOKE EXECUTE ON FUNCTION pg_catalog.set_config(text, text, boolean) FROM PUBLIC, scout_readonly;
