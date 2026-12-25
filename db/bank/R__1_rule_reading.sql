-- For the engine: which rules are in force, held still until its transaction ends.
CREATE OR REPLACE PACKAGE rule_reading AUTHID DEFINER AS

    -- No switch can happen between this call and the end of the caller's transaction. Many engines can
    -- hold the rules at once. While a switch waits for them, new callers queue behind it. Both results
    -- are NULL when no rules have been put in force yet.
    PROCEDURE hold(p_switch_no OUT rule_switches.no%TYPE, p_digest OUT rule_switches.digest%TYPE);

END rule_reading;
/

CREATE OR REPLACE PACKAGE BODY rule_reading AS

    PROCEDURE hold(p_switch_no OUT rule_switches.no%TYPE, p_digest OUT rule_switches.digest%TYPE) IS
    BEGIN
        LOCK TABLE rule_switches IN ROW SHARE MODE WAIT 60;

        SELECT MAX(no), MAX(digest) KEEP (DENSE_RANK LAST ORDER BY no)
        INTO p_switch_no, p_digest
        FROM rule_switches;
    END hold;

END rule_reading;
/
