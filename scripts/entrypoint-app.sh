#!/bin/bash
set -e

BROWSER_HOST="${CDP_HOST:-browser}"
BROWSER_PORT="${CDP_PORT:-9222}"

echo "Waiting for Chrome CDP at http://${BROWSER_HOST}:${BROWSER_PORT}/json/version ..."
until curl -s -f "http://${BROWSER_HOST}:${BROWSER_PORT}/json/version" >/dev/null; do
    sleep 1
done

echo "Chrome CDP is ready. Starting dylen-pt..."
exec python -m app
