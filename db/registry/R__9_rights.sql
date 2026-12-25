-- The desk adds to the history and to the checks, and cannot change either.
GRANT READ, INSERT ON rule_sets TO registry_app;
GRANT READ, INSERT ON checks TO registry_app;
GRANT SELECT, INSERT, UPDATE (revision, record, check_digest) ON changes TO registry_app;
GRANT READ, INSERT ON events TO registry_app;
GRANT SELECT, INSERT, UPDATE (revision, state, failures, not_before, last_error)
    ON deliveries TO registry_app;
GRANT SELECT ON release_numbers TO registry_app;
