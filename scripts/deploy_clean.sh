#!/usr/bin/env bash
# Deploy AR2PPlatform-<stage> from a fresh, detached worktree of origin/main, never from a working tree
# (readiness S8: a working tree can hold uncommitted or unmerged code that would ship to Lambda).
#
# Usage: scripts/deploy_clean.sh <stage> [-c key=value ...]
#   AWS credentials in the environment (AWS_PROFILE=ar2p AWS_REGION=us-east-2). Prod needs Jose's go and the
#   privacy context (-c privacyResponsible=… -c privacyAddress=… -c privacyContact=…).
# Security-sensitive changes (IAM/KMS broadening) need a TTY to approve. Unattended, set CDK_REQUIRE_APPROVAL=never
# only after reading that security diff (run once without it: it prints the diff and stops).
# The stack is tagged commit=<sha>; the script prints the SHA for the deploy note.
set -euo pipefail
stage=${1:?usage: scripts/deploy_clean.sh <stage> [-c key=value ...]}
shift
for arg in "$@"; do  # the script owns these two: the stage picks the stack, gitSha must be what ships
  case "$arg" in stage=* | gitSha=*) echo "don't pass $arg; the script sets it" >&2; exit 2 ;; esac
done
root=$(git rev-parse --show-toplevel)
git -C "$root" fetch --quiet origin main
sha=$(git -C "$root" rev-parse origin/main)
tmp=$(mktemp -d)
dir="$tmp/ar2p"
git -C "$root" worktree add --quiet --detach "$dir" "$sha"
trap 'git -C "$root" worktree remove --force "$dir"; rm -rf "$tmp"' EXIT  # only what this script made

cd "$dir"
uv sync --all-packages --frozen --quiet
make check  # the CI gate, on exactly the code that ships
cd infra
npx --yes aws-cdk@2.1149.0 deploy "AR2PPlatform-$stage" -c stage="$stage" -c gitSha="$sha" "$@" \
  --require-approval "${CDK_REQUIRE_APPROVAL:-broadening}"
echo "deployed AR2PPlatform-$stage from ar2p@$sha"
