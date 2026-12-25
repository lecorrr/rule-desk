-- Oracle stores a package that does not compile, and Flyway calls that a success with a warning. The next
-- to notice would be the engine. So a migration that leaves an error behind fails here.
DECLARE
    l_errors VARCHAR2(2000 CHAR);
BEGIN
    SELECT LISTAGG(name || ' line ' || line || ': ' || text, '; ' ON OVERFLOW TRUNCATE)
               WITHIN GROUP (ORDER BY name, sequence)
    INTO l_errors
    FROM all_errors
    WHERE owner = SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA')
      AND attribute = 'ERROR';

    IF l_errors IS NOT NULL THEN
        raise_application_error(-20001, 'the migration left broken code: ' || l_errors);
    END IF;
END;
/
