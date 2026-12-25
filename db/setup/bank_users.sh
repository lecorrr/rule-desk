#!/usr/bin/env bash
# The owner of the bank's tables and the users that work with them, in one bank database.
# Runs inside the Oracle container and can be repeated: a user that is there gets its password again.
# usage: bank_users.sh <database>
set -euo pipefail
database=$1
: "${ORACLE_PASSWORD:?}" "${ENGINE_PASSWORD:?}" "${DESK_PASSWORD:?}" "${BANK_APP_PASSWORD:?}"

sqlplus -s -L /nolog <<SQL
WHENEVER OSERROR EXIT FAILURE
WHENEVER SQLERROR EXIT SQL.SQLCODE
SET FEEDBACK OFF
CONNECT system/"${ORACLE_PASSWORD}"@//localhost/${database}
@$(dirname "$0")/profile.sql

DECLARE
    PROCEDURE add_user(p_name VARCHAR2, p_password VARCHAR2) IS
        l_known PLS_INTEGER;
    BEGIN
        SELECT COUNT(*) INTO l_known FROM dba_users WHERE username = p_name;
        EXECUTE IMMEDIATE
            CASE l_known WHEN 0 THEN 'CREATE' ELSE 'ALTER' END
            || ' USER ' || p_name || ' IDENTIFIED BY "' || p_password || '" PROFILE rule_desk';
        EXECUTE IMMEDIATE 'GRANT CREATE SESSION TO ' || p_name;
    END;
BEGIN
    -- Nobody can log in as the owner of the tables.
    FOR missing IN (
        SELECT 1 FROM dual WHERE NOT EXISTS (SELECT 1 FROM dba_users WHERE username = 'BANK')
    ) LOOP
        EXECUTE IMMEDIATE 'CREATE USER bank NO AUTHENTICATION DEFAULT TABLESPACE users QUOTA UNLIMITED ON users';
    END LOOP;
    add_user('ENGINE', '${ENGINE_PASSWORD}');
    add_user('DESK', '${DESK_PASSWORD}');
    add_user('BANK_APP', '${BANK_APP_PASSWORD}');
END;
/
SQL
echo "${database}: the owner bank and the users engine, desk and bank_app are there"
