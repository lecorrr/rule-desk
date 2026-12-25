#!/usr/bin/env bash
# The worst moment: bad rules have just come into production, clients lose money, and the desk, Jira,
# Bitbucket and Confluence are killed. The rules have to come back before the three do. After that
# everybody hears of it, and hears of it once.
set -euo pipefail
cd "$(dirname "$0")/.."

compose() { docker compose --progress quiet "$@"; }
# Without what it depends on: the desk has to start while the products are away.
start() { docker start "$(compose ps --all --quiet "$1")" > /dev/null; }
step() {
    compose run --rm --no-TTY --no-deps --env LAB_BEGAN="$began" \
        demo python -m lab.drill "$1" < /dev/null
}

if [[ -z $(compose ps --quiet desk) ]]; then
    echo "the lab is not running, start it with: make up" >&2
    exit 1
fi
# Also after a failed step, nothing stays switched off.
trap 'start fake-atlassian; start desk' EXIT

echo "This takes a minute and a half."
began=$(date +%s)
step change
echo "--- The desk, Jira, Bitbucket and Confluence are killed"
compose kill desk fake-atlassian
step attack
echo "--- The desk starts, the three are still away"
start desk
step rollback
echo "--- Jira, Bitbucket and Confluence start"
start fake-atlassian
step messages
