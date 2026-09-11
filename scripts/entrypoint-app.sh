#!/bin/bash
set -e

BROWSER_HOST="${CDP_HOST:-browser}"
BROWSER_PORT="${CDP_PORT:-9222}"

# Chromium's DevTools HTTP endpoint rejects a hostname Host header (only
# localhost or an IP is allowed), so resolve the browser host to its container
# IP before probing it. A hostname here would make the readiness check loop
# forever even though Chromium is up.
BROWSER_IP=$(python -c "import socket,sys; print(socket.gethostbyname(sys.argv[1]))" "$BROWSER_HOST" 2>/dev/null || true)
if [ -n "$BROWSER_IP" ]; then
    BROWSER_HOST="$BROWSER_IP"
fi

echo "Waiting for Chrome CDP at http://${BROWSER_HOST}:${BROWSER_PORT}/json/version ..."
until curl -s -f "http://${BROWSER_HOST}:${BROWSER_PORT}/json/version" >/dev/null; do
    sleep 1
done

echo "Chrome CDP is ready. Starting dylen-pt..."
exec python -m app
