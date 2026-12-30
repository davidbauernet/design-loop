#!/usr/bin/env bash
# Inspect by default. Only the explicit operator options make API writes.
set -euo pipefail
api=repos/davidbauernet/design-loop/environments/fireworks-inference
branch=phase7-inference
legacy=phase4.5-fireworks
[[ $# -le 1 ]] || exit 2

check_policy() {
  local expected=$1
  current=$(gh api "$api")
  jq -e '.deployment_branch_policy == {"protected_branches":false,"custom_branch_policies":true}' <<<"$current" >/dev/null || {
    echo 'Selected deployment branches are required.' >&2
    exit 1
  }
  policies=$(gh api "$api/deployment-branch-policies")
  jq -e --arg branch "$expected" '
    .total_count == 1 and (.branch_policies | length) == 1 and
    .branch_policies[0].type == "branch" and .branch_policies[0].name == $branch' <<<"$policies" >/dev/null || {
    echo "Expected a single deployment branch named $expected." >&2
    exit 1
  }
}

case "${1:-}" in
  --configure)
    current=$(gh api "$api")
    jq -e '.deployment_branch_policy == null and .protection_rules == []' <<<"$current" >/dev/null || {
      echo "Existing deployment rules require manual review. Nothing changed." >&2
      exit 1
    }
    gh api --silent --method PUT "$api" -F can_admins_bypass=false \
      -F 'deployment_branch_policy[protected_branches]=false' \
      -F 'deployment_branch_policy[custom_branch_policies]=true'
    gh api --silent --method POST "$api/deployment-branch-policies" -f type=branch -f name="$branch"
    ;;
  --migrate-from-phase45)
    # Keep all protection rules, reviewer settings and the existing policy ID.
    check_policy "$legacy"
    policy_id=$(jq -er '.branch_policies[0].id | select(type == "number")' <<<"$policies")
    [[ $policy_id =~ ^[1-9][0-9]*$ ]] || exit 1
    gh api --silent --method PUT "$api/deployment-branch-policies/$policy_id" -f name="$branch"
    ;;
  "") ;;
  *) exit 2 ;;
esac
check_policy "$branch"
jq '{name,can_admins_bypass,protection_rules,deployment_branch_policy}' <<<"$current"
echo "Verified the sole deployment branch $branch."
