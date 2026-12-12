#!/usr/bin/env bash
# data/ papkasini bot tokeni bilan shifrlab, "state" branch'ga yozadi (GitHub Actions ichida ishlaydi).
set -euo pipefail
[ -d data ] && [ -n "${STATE_KEY:-}" ] && [ -n "${STATE_PUSH_URL:-}" ] || exit 0
tmp=$(mktemp -d)
tar czf - data | openssl enc -aes-256-cbc -pbkdf2 -salt -pass env:STATE_KEY -out "$tmp/state.tar.gz.enc"
cd "$tmp"
git init -q -b state
git add state.tar.gz.enc
git -c user.name="noor-bot" -c user.email="noor-bot@users.noreply.github.com" commit -qm "state"
git push -q -f "$STATE_PUSH_URL" state
cd / && rm -rf "$tmp"
