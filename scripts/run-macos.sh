#!/usr/bin/env bash
# Cargo starts everything it runs on macOS through this script.
#
# A plain development build has no identity, so to macOS every rebuild is a new app and the Keychain
# asks again. Signed with a development certificate it stays the same app, and "Always Allow" lasts.
# Without a certificate the app runs as before.
#
# DYLEN_RIFT_SIGN_IDENTITY picks a certificate by its hash; "-" turns signing off.
set -euo pipefail

app="$1"
if [ "$(basename "$app")" = "dylen-rift" ]; then
  identity="${DYLEN_RIFT_SIGN_IDENTITY:-}"
  if [ -z "$identity" ]; then
    # Sorted, so the same certificate is picked every time.
    identity="$(security find-identity -v -p codesigning | awk '/"Apple Development: /{print $2}' | sort | head -n 1)"
  fi
  if [ -n "$identity" ] && [ "$identity" != "-" ]; then
    codesign --force --sign "$identity" --identifier app.dylen.rift --timestamp=none "$app" 2>/dev/null ||
      echo "Could not sign the app, so macOS may ask for the Keychain again." >&2
  else
    echo "No Apple Development certificate found, so macOS asks for the Keychain after every rebuild." >&2
  fi
fi

exec "$@"
