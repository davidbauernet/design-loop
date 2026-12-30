#!/usr/bin/env bash
# Read-only by default. Only configure the empty, newly provisioned environment.
set -euo pipefail
api=repos/davidbauernet/design-loop/environments/fireworks-inference
branch=phase4.5-fireworks
current=$(gh api "$api")
case "${1:-}" in
  --configure)
    jq -e '.deployment_branch_policy == null and .protection_rules == []' <<<"$current" >/dev/null || {
      echo "Existing deployment rules require manual review. Nothing changed." >&2
      exit 1
    }
    gh api --silent --method PUT "$api" -F can_admins_bypass=false \
      -F 'deployment_branch_policy[protected_branches]=false' \
      -F 'deployment_branch_policy[custom_branch_policies]=true'
    gh api --silent --method POST "$api/deployment-branch-policies" -f type=branch -f name="$branch"
    current=$(gh api "$api")
    ;;
  "") ;;
  *) exit 2 ;;
esac
jq -e '.deployment_branch_policy == {"protected_branches":false,"custom_branch_policies":true}' <<<"$current" >/dev/null || {
  echo 'Selected deployment branches are required.' >&2
  exit 1
}
gh api "$api/deployment-branch-policies" | jq -e --arg branch "$branch" '
  .total_count == 1 and (.branch_policies | length) == 1 and
  .branch_policies[0].type == "branch" and .branch_policies[0].name == $branch' >/dev/null
jq '{name,can_admins_bypass,protection_rules,deployment_branch_policy}' <<<"$current"
echo "Verified the sole deployment branch $branch."
