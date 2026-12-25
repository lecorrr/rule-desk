-- For the users of the engine and the desk. A session that says nothing for a minute ends, and so do its
-- locks. Otherwise an engine that froze in the middle of its work, or lost its machine, would hold up every
-- switch of rules, a rollback above all. And a desk that froze would keep the next one from taking over.
DECLARE
    l_known PLS_INTEGER;
BEGIN
    SELECT COUNT(*) INTO l_known FROM dba_profiles WHERE profile = 'RULE_DESK';
    IF l_known = 0 THEN
        EXECUTE IMMEDIATE 'CREATE PROFILE rule_desk LIMIT idle_time 1';
    END IF;
END;
/
