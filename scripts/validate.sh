#!/usr/bin/env bash
# Runs every example against the running stack and checks each answer.
set -uo pipefail
UI_URL="${UI_URL:-http://localhost:3010}"
RUN="validate-$(date +%s)"
failed=0

check() { # label, context, prompt, expected strings...
  local label="$1" ctx="$2" prompt="$3" out missing=""
  shift 3
  out=$(curl -sS -N --max-time 180 -X POST "$UI_URL/chat" -H "content-type: application/json" \
    -d "$(jq -n --arg t "$prompt" --arg c "$RUN-$ctx" '{text:$t,contextId:$c}')")
  for needle in "$@"; do grep -qiF -- "$needle" <<<"$out" || missing="$missing '$needle'"; done
  if [[ -z "$missing" ]]; then echo "PASS  $label"
  else echo "FAIL  $label - missing$missing"; echo "$out"; failed=1; fi
}

check "tag a specialist"   a "@Domain-Expert what is an OKR?" "Key Result" "Objective"
check "follow-up to it"    a "give me an example" "Key Result"
check "automatic routing"  b "What is an OKR?" "Key Result" "Objective"
check "follow-up to it"    b "give me an example" "Key Result"
check "emails to deck"     c "Prepare a presentation from all the important emails I got today" "daily-digest-mock.pptx" "Alex Chen"
check "IT + HR fan-out"    d "Summarize my open IT tickets and pending HR tasks for this week" "INC-20431" "INC-20439" "HRP-3302" "HRP-3322"
exit $failed
