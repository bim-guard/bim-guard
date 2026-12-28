-- Run transition_cde_state with the caller's rights.
--
-- 20261228000001 gave it the owner's rights and denied it to visitors. On
-- Supabase Postgres 17.6.1.111, calling a function you are denied crashes the
-- server, so any visitor could have taken the database down. With the caller's
-- rights there is nothing to deny: row-level security hides every project,
-- document and audit row from visitors, and the backend's service role passes it.
--
-- Do not REVOKE EXECUTE on a function in a schema that the API exposes.

ALTER FUNCTION transition_cde_state(TEXT, BIGINT, TEXT, TEXT, TEXT, TEXT, TEXT, BIGINT, JSONB)
    SECURITY INVOKER;
GRANT EXECUTE ON FUNCTION transition_cde_state(TEXT, BIGINT, TEXT, TEXT, TEXT, TEXT, TEXT, BIGINT, JSONB)
    TO anon, authenticated;
