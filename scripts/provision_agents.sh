#!/usr/bin/env bash
# Provisions one Band agent per service in the repo and writes
# BAND_<SERVICE>_AGENT_ID + BAND_<SERVICE>_API_KEY into .env.
#
# Grounded in human_api_agents.register_my_agent (see
# band_rest/human_api_agents/client.py: "Registers a new external agent
# and returns its API key"). Idempotent: skips services whose AGENT_ID+API_KEY
# are already set in .env.
#
# Prereqs:
#   - .env populated with BAND_USER_API_KEY, BAND_REST_URL
#   - jq installed (brew install jq)

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
ENV_FILE="$REPO_DIR/.env"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "error: .env not found at $ENV_FILE" >&2
  echo "       cp .env.example .env, fill in BAND_USER_API_KEY + URLs first" >&2
  exit 1
fi

# shellcheck disable=SC1090
set -a
source "$ENV_FILE"
set +a

: "${BAND_USER_API_KEY:?BAND_USER_API_KEY must be set in .env}"
: "${BAND_REST_URL:?BAND_REST_URL must be set in .env}"

command -v jq >/dev/null 2>&1 || { echo "error: jq is required" >&2; exit 1; }

# Each entry: SERVICE_SLUG:display_name:description
#
# Descriptions are what the Digital-Twin sees when it calls
# band_lookup_peers — they need to be specific enough that the Twin
# can match user intent to the right use-case agent.
SERVICES=(
  "digital_twin:Digital-Twin:The user's personal AI proxy. Receives every user request and routes it to the most relevant specialist in the workspace, supplying any user context (email, schedule, preferences) the specialist needs. Forwards the specialist's reply verbatim — does not produce specialist content itself."
  "domain_expert:Domain-Expert:Subject-matter expert for the configured knowledge domain. In this workspace, configured for OKR (Objectives and Key Results) coaching: how to write good OKRs, distinguishing outcomes from outputs, drafting and reviewing Key Results. Re-skin for any expert area by swapping the knowledge tool."
  "deck_builder:Deck-Builder:Presentation builder. Turns provided outlines, notes, or source content into polished slide decks (PowerPoint / PDF) and returns a file URL. Requires the caller to supply the source content; does not gather data on its own."
  "it_service_desk:IT-Service-Desk:IT specialist. Owns IT-domain data: open tickets, hardware/VPN/device issues, account access, knowledge-base answers, escalation. Returns IT ticket data and statuses when asked."
  "hr_service_desk:HR-Service-Desk:HR specialist. Owns people-operations data: training assignments, benefits enrollment, time-off, performance tasks, compliance, and other HR-platform-sourced records. Returns pending HR items and statuses when asked."
  "ticket_agent:Ticket-Agent:Ticketing authority. The single entry point for any request involving tickets, open issues, pending tasks, statuses, or to-dos across the workspace. Coordinates with specialized sub-agents internally; callers do not need to know which sub-agents are involved."
)

# Convert slug to env var prefix (UPPERCASE)
upper() { echo "$1" | tr '[:lower:]' '[:upper:]'; }

upsert_env() {
  local key="$1" value="$2"
  if grep -qE "^${key}=" "$ENV_FILE"; then
    # replace in-place
    local tmp
    tmp="$(mktemp)"
    awk -v k="$key" -v v="$value" '
      BEGIN { written = 0 }
      { if ($0 ~ "^"k"=") { print k"="v; written=1 } else { print $0 } }
      END { if (!written) print k"="v }
    ' "$ENV_FILE" > "$tmp"
    mv "$tmp" "$ENV_FILE"
  else
    # Ensure the file ends with a newline before appending; otherwise
    # the new key gets glued to whatever was on the last line, which
    # silently corrupts both that prior value and the new one.
    if [[ -s "$ENV_FILE" && -n "$(tail -c 1 "$ENV_FILE")" ]]; then
      printf '\n' >> "$ENV_FILE"
    fi
    echo "${key}=${value}" >> "$ENV_FILE"
  fi
}

for entry in "${SERVICES[@]}"; do
  IFS=':' read -r slug display desc <<<"$entry"
  prefix="BAND_$(upper "$slug")"
  id_key="${prefix}_AGENT_ID"
  key_key="${prefix}_API_KEY"

  existing_id="${!id_key:-}"
  existing_key="${!key_key:-}"
  if [[ -n "$existing_id" && -n "$existing_key" ]]; then
    echo "✓ $slug already provisioned (skip)"
    continue
  fi

  echo "→ registering $slug (\"$display\")"
  body=$(jq -n --arg name "$display" --arg desc "$desc" \
    '{agent: {name: $name, description: $desc}}')

  response=$(curl -sS -X POST "${BAND_REST_URL%/}/api/v1/me/agents/register" \
    -H "x-api-key: $BAND_USER_API_KEY" \
    -H "content-type: application/json" \
    -d "$body")

  agent_id=$(echo "$response" | jq -r '.data.agent.id // empty')
  api_key=$(echo "$response" | jq -r '.data.credentials.api_key // empty')

  if [[ -z "$agent_id" || -z "$api_key" ]]; then
    echo "error: register_my_agent returned unexpected payload for $slug:" >&2
    echo "$response" | jq . >&2 || echo "$response" >&2
    exit 2
  fi

  upsert_env "$id_key" "$agent_id"
  upsert_env "$key_key" "$api_key"
  echo "  ✓ $id_key written; $key_key written"
done

echo
echo "Provisioning complete. Run: docker compose up"
