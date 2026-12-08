#!/usr/bin/env bash
# alert.sh open "<message>" | alert.sh close
# One open issue per problem period: GitHub emails the mentioned owner, and repeats at most once a day.
set -euo pipefail
label=pipeline-alert
number=$(gh issue list --label "$label" --state open --json number --jq '.[0].number // empty')
run="$GITHUB_SERVER_URL/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID"
if [ "$1" = close ]; then
  if [ -n "$number" ]; then gh issue close "$number" --comment "Recovered: $run"; fi
  exit 0
fi
body="@${GITHUB_REPOSITORY_OWNER} $2

Run: $run"
if [ -z "$number" ]; then
  gh label create "$label" --color B60205 --description "VDstudio automation needs attention" 2>/dev/null || true
  gh issue create --label "$label" --title "VDstudio Shorts needs attention" --body "$body"
else
  last=$(gh issue view "$number" --json createdAt,comments --jq '[.createdAt, .comments[].createdAt] | max | fromdateiso8601')
  if [ $(( $(date +%s) - last )) -gt 72000 ]; then gh issue comment "$number" --body "$body"; fi
fi
