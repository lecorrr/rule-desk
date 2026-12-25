#!/usr/bin/env bash
# Logs in with the password of .env, and fails when Oracle has another one.
set -euo pipefail
sqlplus -s -L "system/\"${ORACLE_PASSWORD:?}\"@//localhost/FREE" <<< exit
