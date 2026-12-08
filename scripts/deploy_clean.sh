#!/usr/bin/env bash
# Deploy AR2PPlatform-<stage> from a fresh, detached worktree of origin/main, never from a working tree
# (readiness S8: a working tree can hold uncommitted or unmerged code that would ship to Lambda).
#
# Usage: scripts/deploy_clean.sh <stage> [-c key=value ...]
#   AWS credentials in the environment (AWS_PROFILE=ar2p AWS_REGION=us-east-2). Prod needs Jose's go and the
#   privacy context (-c privacyResponsible=… -c privacyAddress=… -c privacyContact=…).
# The stack is tagged commit=<sha>; the script prints the SHA for the deploy note.
set -euo pipefail
stage=${1:?usage: scripts/deploy_clean.sh <stage> [-c key=value ...]}
shift
root=$(git rev-parse --show-toplevel)
git -C "$root" fetch --quiet origin main
sha=$(git -C "$root" rev-parse origin/main)
dir="$(mktemp -d)/ar2p"
git -C "$root" worktree add --quiet --detach "$dir" "$sha"
trap 'git -C "$root" worktree remove --force "$dir"' EXIT  # only the temporary worktree made above

cd "$dir"
uv sync --all-packages --frozen --quiet
make check  # the CI gate, on exactly the code that ships
cd infra
npx --yes aws-cdk@2.1149.0 deploy "AR2PPlatform-$stage" -c stage="$stage" -c gitSha="$sha" "$@" \
  --require-approval broadening
echo "deployed AR2PPlatform-$stage from ar2p@$sha"
