#!/usr/bin/env bash
# The owner of the desk's own tables and the desk's user, in the registry database. Can be repeated.
# usage: registry_users.sh <database>
set -euo pipefail
database=$1
: "${ORACLE_PASSWORD:?}" "${REGISTRY_PASSWORD:?}"

sqlplus -s -L /nolog <<SQL
WHENEVER OSERROR EXIT FAILURE
WHENEVER SQLERROR EXIT SQL.SQLCODE
SET FEEDBACK OFF
CONNECT system/"${ORACLE_PASSWORD}"@//localhost/${database}
@$(dirname "$0")/profile.sql

DECLARE
    l_known PLS_INTEGER;
BEGIN
    SELECT COUNT(*) INTO l_known FROM dba_users WHERE username = 'REGISTRY';
    IF l_known = 0 THEN
        EXECUTE IMMEDIATE
            'CREATE USER registry NO AUTHENTICATION DEFAULT TABLESPACE users QUOTA UNLIMITED ON users';
    END IF;
    SELECT COUNT(*) INTO l_known FROM dba_users WHERE username = 'REGISTRY_APP';
    EXECUTE IMMEDIATE
        CASE l_known WHEN 0 THEN 'CREATE' ELSE 'ALTER' END
        || ' USER registry_app IDENTIFIED BY "${REGISTRY_PASSWORD}" PROFILE rule_desk';
    EXECUTE IMMEDIATE 'GRANT CREATE SESSION TO registry_app';
END;
/

-- Only one desk works at a time, and a lock of the database sees to that. SYS alone can grant it.
CONNECT / AS SYSDBA
ALTER SESSION SET CONTAINER = ${database};
GRANT EXECUTE ON sys.dbms_lock TO registry_app;
SQL
echo "${database}: the owner registry and the user registry_app are there"
