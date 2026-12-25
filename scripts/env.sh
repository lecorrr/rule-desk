#!/usr/bin/env bash
# Completes .env from .env.example, with a random value for every name that is empty there and a free
# port for every port. What .env has already stays: a database keeps the passwords it was created with.
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
touch .env

# The first from this one on that neither another program has nor another name in .env.
free_port() {
    local port=$1
    while grep -q "_PORT=${port}$" .env || (exec 3<> "/dev/tcp/127.0.0.1/${port}") 2> /dev/null; do
        port=$((port + 1))
    done
    echo "$port"
}

while IFS='=' read -r name value; do
    [[ $name =~ ^[A-Z_]+$ ]] || continue
    grep -q "^${name}=" .env && continue
    # Of 28 characters: Flyway's driver for Oracle refuses a password of more than 30.
    [[ -n $value ]] || value=$(od -An -N14 -tx1 /dev/urandom | tr -d ' \n')
    [[ $name != *_PORT ]] || value=$(free_port "$value")
    echo "${name}=${value}" >> .env
    echo ".env: added ${name}"
done < .env.example
