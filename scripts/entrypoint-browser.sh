#!/bin/bash
set -e

HEADLESS="${HEADLESS:-false}"

# Clear stale display, lock, and session-restore state so a restart never
# reopens tabs from a previous run.
rm -f /tmp/.X99-lock /tmp/.X11-unix/X99
mkdir -p /app/chrome_profile
rm -rf /app/chrome_profile/Singleton* 2>/dev/null || true

if [ "$HEADLESS" = "true" ]; then
    echo "HEADLESS=true — skipping Xvfb/VNC, Chromium runs headless."
else
    # index.html symlink so the noVNC root URL opens directly.
    if [ -f /usr/share/novnc/vnc.html ] && [ ! -f /usr/share/novnc/index.html ]; then
        ln -s /usr/share/novnc/vnc.html /usr/share/novnc/index.html
    fi

    Xvfb :99 -screen 0 1280x900x24 &
    export DISPLAY=:99

    echo "Waiting for Xvfb..."
    while [ ! -e /tmp/.X11-unix/X99 ]; do
        sleep 0.5
    done
    echo "Xvfb is ready!"

    fluxbox &
    x11vnc -display :99 -forever -shared -rfbport 5900 -localhost -nopw &

    echo "Starting noVNC web server on port 6080..."
    websockify --web /usr/share/novnc 6080 localhost:5900 &
    echo "noVNC ready at http://localhost:6080/vnc.html"
fi

# Bridge the loopback-only DevTools endpoint onto the compose network so the
# app container can drive Chromium over CDP.
pkill -f "socat TCP-LISTEN:9222" 2>/dev/null || true
echo "Starting socat DevTools proxy on 9222 -> 9223..."
socat TCP-LISTEN:9222,fork,reuseaddr TCP:127.0.0.1:9223 &

HEADLESS_FLAG=""
[ "$HEADLESS" = "true" ] && HEADLESS_FLAG="--headless=new"

echo "Starting Chromium (headless=$HEADLESS)..."
while true; do
    chromium \
        $HEADLESS_FLAG \
        --remote-debugging-port=9223 \
        --remote-allow-origins="*" \
        --user-data-dir=/app/chrome_profile \
        --no-sandbox \
        --disable-dev-shm-usage \
        --disable-preconnect \
        --dns-prefetch-disable \
        --disable-gpu \
        --log-level=3 \
        --window-size=1280,900 \
        --noerrdialogs \
        --disable-session-crashed-bubble \
        --hide-crash-restore-bubble \
        about:blank

    echo "Chromium exited. Cleaning locks and reviving in 2s..."
    rm -rf /app/chrome_profile/Singleton* 2>/dev/null || true
    sleep 2
done
