-- For the desk: storing rule sets and putting one of them in force. The desk has no rights on the tables
-- behind this package, so what is checked here cannot be passed by.
CREATE OR REPLACE PACKAGE rule_switching AUTHID DEFINER AS

    -- ORA-20101: other rules are in force than the caller expects.
    not_expected  CONSTANT PLS_INTEGER := -20101;
    -- ORA-20102: this release was already switched, but to other rules.
    other_rules   CONSTANT PLS_INTEGER := -20102;
    -- ORA-20103: rolling a release back brings the rules that it has replaced, and no others.
    not_replaced  CONSTANT PLS_INTEGER := -20103;

    PROCEDURE store(p_digest IN rule_sets.digest%TYPE, p_content IN rule_sets.content%TYPE);

    -- Puts a rule set in force if `p_expected` still is, and returns the number of the switch. Called
    -- again for the same release it changes nothing and returns the same number, so a caller that does
    -- not know whether its first call came through can simply repeat it.
    --
    -- Returns when no engine works with the old rules any more, and has committed by then: until a
    -- commit every engine waits, and a caller that froze right here would hold up all of them.
    FUNCTION put_in_force
    (
        p_kind       IN rule_switches.kind%TYPE,
        p_release_no IN rule_switches.release_no%TYPE,
        p_digest     IN rule_switches.digest%TYPE,
        p_expected   IN rule_switches.digest%TYPE,
        p_reason     IN rule_switches.reason%TYPE
    )
        RETURN rule_switches.no%TYPE;

END rule_switching;
/

CREATE OR REPLACE PACKAGE BODY rule_switching AS

    PROCEDURE store(p_digest IN rule_sets.digest%TYPE, p_content IN rule_sets.content%TYPE) IS
    BEGIN
        INSERT INTO rule_sets (digest, content) VALUES (p_digest, p_content);
    EXCEPTION
        WHEN DUP_VAL_ON_INDEX THEN
            NULL; -- the digest says that it is the same content
    END store;

    FUNCTION put_in_force
    (
        p_kind       IN rule_switches.kind%TYPE,
        p_release_no IN rule_switches.release_no%TYPE,
        p_digest     IN rule_switches.digest%TYPE,
        p_expected   IN rule_switches.digest%TYPE,
        p_reason     IN rule_switches.reason%TYPE
    )
        RETURN rule_switches.no%TYPE
    IS
        l_last_no     rule_switches.no%TYPE;
        l_last_digest rule_switches.digest%TYPE;
        l_replaced    rule_switches.digest%TYPE;
    BEGIN
        LOCK TABLE rule_switches IN EXCLUSIVE MODE WAIT 60;

        FOR done IN (
            SELECT no, digest FROM rule_switches WHERE release_no = p_release_no AND kind = p_kind
        ) LOOP
            IF done.digest <> p_digest THEN
                raise_application_error(
                    other_rules,
                    'release ' || p_release_no || ' was already switched (' || p_kind || ') to ' || done.digest
                );
            END IF;
            COMMIT;
            RETURN done.no;
        END LOOP;

        SELECT MAX(no), MAX(digest) KEEP (DENSE_RANK LAST ORDER BY no)
        INTO l_last_no, l_last_digest
        FROM rule_switches;

        IF NVL(l_last_digest, 'nothing') <> NVL(p_expected, 'nothing') THEN
            raise_application_error(
                not_expected,
                'in force is ' || NVL(l_last_digest, 'nothing') || ', expected was ' || NVL(p_expected, 'nothing')
            );
        END IF;

        IF p_kind = 'rollback' THEN
            SELECT MAX(b.digest)
            INTO l_replaced
            FROM rule_switches r
            JOIN rule_switches b ON b.no = r.no - 1
            WHERE r.release_no = p_release_no AND r.kind = 'rollout';

            IF NVL(l_replaced, 'nothing') <> p_digest THEN
                raise_application_error(
                    not_replaced,
                    'release ' || p_release_no || ' has replaced ' || NVL(l_replaced, 'nothing') || ', not ' || p_digest
                );
            END IF;
        END IF;

        INSERT INTO rule_switches (no, kind, digest, release_no, reason)
        VALUES (NVL(l_last_no, 0) + 1, p_kind, p_digest, p_release_no, p_reason);

        COMMIT;
        RETURN NVL(l_last_no, 0) + 1;
    END put_in_force;

END rule_switching;
/
