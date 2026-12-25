#!/usr/bin/env bash
# Oracle with its four databases: users, tables, rights. Can be repeated, and does what is missing.
set -euo pipefail
cd "$(dirname "$0")/.."

give_up() {
    printf '%s\n' "$@" >&2
    exit 1
}

docker compose up --detach --wait oracle || give_up \
    "Oracle does not come up, and its log says why: docker compose logs oracle" \
    "If another program has its port, change ORACLE_PORT in .env" \
    "If its very first start was interrupted, it needs a new one: make clean up"

docker compose exec --no-TTY oracle /setup/log_in.sh || give_up \
    "Oracle keeps the password it was created with, and .env has another one." \
    "Bring the old .env back, or delete the data of the lab: make clean"

database() {
    local name=$1 schema=$2 folder=${2,,}
    docker compose exec --no-TTY oracle "/setup/${folder}_users.sh" "$name"
    DATABASE=$name SCHEMA=$schema FOLDER=$folder \
        docker compose run --rm --no-TTY --no-deps migrate -q migrate
    echo "${name}: the tables of ${folder} are up to date"
}

# CHECKS has the tables of both. The databases do not depend on each other.
# Not with && in between: Bash would go on after a failure inside of the first call.
database PRODUCTION BANK & jobs=($!)
database TEST BANK & jobs+=($!)
database REGISTRY REGISTRY & jobs+=($!)
{ database CHECKS BANK; database CHECKS REGISTRY; } & jobs+=($!)
for job in "${jobs[@]}"; do wait "$job"; done
