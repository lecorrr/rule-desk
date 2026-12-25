#!/usr/bin/env bash
# Completes .env from .env.example, with a random value for every name that is empty there.
# What .env has already stays: a database keeps the passwords it was created with.
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
touch .env

while IFS='=' read -r name value; do
    [[ $name =~ ^[A-Z_]+$ ]] || continue
    grep -q "^${name}=" .env && continue
    # Of 28 characters: Flyway's driver for Oracle refuses a password of more than 30.
    [[ -n $value ]] || value=$(od -An -N14 -tx1 /dev/urandom | tr -d ' \n')
    echo "${name}=${value}" >> .env
    echo ".env: added ${name}"
done < .env.example
