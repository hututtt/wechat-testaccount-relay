#!/usr/bin/env bash
# Muse hook polling script: wakes a guest-mode worker when the relay
# has pending guest messages. Install under ~/hooks/scripts/ and set
# WX_RELAY_BASE to your relay origin (edit below or export in the hook env).
set -euo pipefail
source "$HATCH_HOOK_RUNTIME"

export WX_RELAY_BASE="${WX_RELAY_BASE:-https://wx.example.com}"
CLIENT="$HOME/workspace/custom-connectors/custom.wx-relay/bin/relay_client.py"

if ! out="$(python3 "$CLIENT" pending 2>/tmp/wx-relay-err)"; then
  log "pending fetch failed" "$(jq -Rs '{error: .}' /tmp/wx-relay-err 2>/dev/null || echo '{}')"
  silent "relay unreachable" '{}'
  exit 0
fi

count="$(printf '%s' "$out" | jq '.messages | length')"
if [ "$count" -gt 0 ]; then
  wake "guest messages pending" "$(printf '%s' "$out" | jq -c '{count: (.messages|length), ids: [.messages[].id]}')"
else
  silent "no guest messages" '{}'
fi
