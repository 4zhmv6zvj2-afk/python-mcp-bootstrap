#!/usr/bin/env bash
# Fetch the tail of the first failed GitHub Actions job log in a single call.
# Works even while the parent workflow run is still in progress.
set -euo pipefail

usage() {
  cat >&2 <<'EOF'
Usage: scripts/ci_failed_log.sh [--run <run-id> | --pr <pr-number> | --branch <branch>] [--lines <n>]
EOF
  exit 2
}

RUN_ID=""
PR_NUM=""
BRANCH=""
LINES=120

while [ "$#" -gt 0 ]; do
  case "$1" in
    --run)    RUN_ID="${2:-}"; shift 2 ;;
    --pr)     PR_NUM="${2:-}"; shift 2 ;;
    --branch) BRANCH="${2:-}"; shift 2 ;;
    --lines)  LINES="${2:-}"; shift 2 ;;
    -h|--help) usage ;;
    *) echo "Unknown argument: $1" >&2; usage ;;
  esac
done

if [ -z "$RUN_ID" ]; then
  if [ -n "$PR_NUM" ]; then
    BRANCH="$(gh pr view "$PR_NUM" --json headRefName --jq '.headRefName')"
  elif [ -z "$BRANCH" ]; then
    BRANCH="$(git rev-parse --abbrev-ref HEAD)"
  fi
  RUN_ID="$(gh run list --branch "$BRANCH" --limit 5 --json databaseId,conclusion,status \
    --jq '([.[] | select(.conclusion=="failure" or .status=="in_progress")][0] // .[0]).databaseId // empty')"
fi

if [ -z "$RUN_ID" ]; then
  echo "No workflow run found." >&2
  exit 1
fi

JOB_LINE="$(gh run view "$RUN_ID" --json jobs \
  --jq '[.jobs[] | select(.conclusion=="failure")][0] | if . then "\(.databaseId)\t\(.name)" else "" end')"

if [ -z "$JOB_LINE" ]; then
  echo "No failed jobs in run ${RUN_ID}." >&2
  exit 1
fi

JOB_ID="${JOB_LINE%%	*}"
JOB_NAME="${JOB_LINE#*	}"
echo "==> run ${RUN_ID} / job ${JOB_ID}: ${JOB_NAME}" >&2
gh run view --job "$JOB_ID" --log-failed | tail -n "$LINES"
