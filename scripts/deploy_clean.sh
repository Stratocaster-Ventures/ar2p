#!/usr/bin/env bash
# Deploy AR2PPlatform-<stage> from a fresh, detached worktree of origin/main, never from a working tree
# (readiness S8: a working tree can hold uncommitted or unmerged code that would ship to Lambda).
#
# Usage: scripts/deploy_clean.sh <stage> [-c key=value ...]
#   AWS credentials in the environment (AWS_PROFILE=ar2p AWS_REGION=us-east-2). Prod needs the maintainer's go and the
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
stack="AR2PPlatform-$stage"
out="$tmp/cdk.out"
npx --yes aws-cdk@2.1149.0 synth "$stack" -c stage="$stage" -c gitSha="$sha" "$@" -o "$out" --quiet
# cdk's own S3 asset upload has stalled for over an hour (Dec 8, checkout). Upload missing zip assets with the AWS
# CLI first; cdk then finds them by key and skips publishing. The key is the source hash, so any zip of the dir works.
account=$(aws sts get-caller-identity --query Account --output text)
region=${AWS_REGION:-${AWS_DEFAULT_REGION:?set AWS_REGION}}
python3 -I -c '
import json, sys
for a in json.load(open(sys.argv[1]))["files"].values():
    if a["source"].get("packaging") == "zip":
        for d in a["destinations"].values():
            b = d["bucketName"].replace("${AWS::AccountId}", sys.argv[2]).replace("${AWS::Region}", sys.argv[3])
            print(a["source"]["path"], b, d["objectKey"])
' "$out/$stack.assets.json" "$account" "$region" | while read -r path bucket key; do
  if aws s3api head-object --bucket "$bucket" --key "$key" >/dev/null 2>&1; then continue; fi
  (cd "$out/$path" && zip -qr -X "$tmp/$key" .)
  aws s3 cp "$tmp/$key" "s3://$bucket/$key" --only-show-errors --cli-read-timeout 120
  echo "uploaded $key"
done
npx --yes aws-cdk@2.1149.0 deploy "$stack" --app "$out" --require-approval "${CDK_REQUIRE_APPROVAL:-broadening}"
echo "deployed AR2PPlatform-$stage from ar2p@$sha"
