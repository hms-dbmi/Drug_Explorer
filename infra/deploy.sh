#!/usr/bin/env bash
# Deploy and test the Drug Explorer static site. See infra/README.md for the order.
#
#   infra/deploy.sh check              local tests, render template, cfn-lint (no AWS)
#   infra/deploy.sh deploy             create/update the stack; prints the ACM validation CNAME
#   infra/deploy.sh validation-record  print the ACM validation CNAME again
#   infra/deploy.sh wait               wait for the stack to finish (if deploy's wait timed out)
#   infra/deploy.sh outputs            print stack outputs
#   infra/deploy.sh upload             upload site/, static/ and errors/404.html to the bucket root
#   infra/deploy.sh verify-function    compare the LIVE function code with rewrite.js
#   infra/deploy.sh test-function      aws cloudfront test-function on captured URLs
#   infra/deploy.sh browser-check      tests/browser_check.py against the CloudFront domain
#
# Uses the AWS credentials in your environment (e.g. AWS_PROFILE). Region is
# always us-east-1. STACK_NAME defaults to drug-explorer-static.
set -euo pipefail

REGION=us-east-1
STACK_NAME=${STACK_NAME:-drug-explorer-static}
INFRA=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$INFRA/.." && pwd)
APP="$REPO/apps/drug-explorer"
TEMPLATE="$INFRA/drug-explorer-static.yaml"
RENDERED="$INFRA/build/drug-explorer-static.rendered.yaml"
PARAMS="$INFRA/drug-explorer-static.params.json"
STACK_TAGS=(project=drug-explorer-migration environment=production data_classification_level=2 ManagedBy=cloudformation)

cfn() { aws cloudformation --region "$REGION" "$@"; }

output() {
  cfn describe-stacks --stack-name "$STACK_NAME" \
    --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue | [0]" --output text
}

# The FunctionArn output is arn:<partition>:cloudfront::<account>:function/<name>;
# the CloudFront CLI's --name wants the bare name, the part after "function/".
function_name() {
  local value name
  value=$(output FunctionArn)
  name=${value##*function/}
  # "None" is what --output text prints when the stack has no such output.
  if [ "$value" = None ] || ! [[ "$name" =~ ^[a-zA-Z0-9_-]{1,64}$ ]]; then
    echo "could not get a function name from stack output FunctionArn: '$value'" >&2
    exit 1
  fi
  echo "$name"
}

cfn_lint() {
  if command -v uvx >/dev/null; then uvx cfn-lint "$@"; else cfn-lint "$@"; fi
}

cmd_check() {
  (cd "$APP" && python3 capture.py --verify && python3 test_rewrite.py)
  python3 "$INFRA/render.py"
  cfn_lint "$TEMPLATE" "$RENDERED"
  echo "check passed"
}

param_overrides() {
  [ -f "$PARAMS" ] || { echo "missing $PARAMS; copy drug-explorer-static.params.example.json and fill it in" >&2; exit 1; }
  python3 - "$PARAMS" <<'EOF'
import json, sys
params = json.load(open(sys.argv[1]))
for key, value in params.items():
    if not value or "<" in value:
        sys.exit(f"{sys.argv[1]}: {key} is still a placeholder")
    print(f"{key}={value}")
EOF
}

# Prints the CNAME ACM needs, or nothing if it is not available yet.
validation_record() {
  local arn
  arn=$(cfn describe-stack-resource --stack-name "$STACK_NAME" --logical-resource-id Certificate \
          --query StackResourceDetail.PhysicalResourceId --output text 2>/dev/null || true)
  case "$arn" in
    arn:*)
      aws acm describe-certificate --region "$REGION" --certificate-arn "$arn" \
        --query "Certificate.DomainValidationOptions[0].ResourceRecord.[Name,Type,Value]" \
        --output text 2>/dev/null | awk 'NF==3 && $1!="None" {printf "  Name:  %s\n  Type:  %s\n  Value: %s\n", $1, $2, $3}'
      ;;
    *)
      # Before the ARN is recorded, CloudFormation puts the record in the event reason.
      cfn describe-stack-events --stack-name "$STACK_NAME" \
        --query "StackEvents[?LogicalResourceId=='Certificate' && contains(ResourceStatusReason || '', 'Content of DNS Record')].ResourceStatusReason | [0]" \
        --output text 2>/dev/null | grep -v '^None$' || true
      ;;
  esac
}

cmd_validation_record() {
  local rec
  rec=$(validation_record)
  if [ -n "$rec" ]; then
    echo "ACM validation record (add to the parent zone; see infra/README.md):"
    echo "$rec"
  else
    echo "No validation record yet (stack not started, or ACM has not issued the record)."
  fi
}

cmd_deploy() {
  local account params overrides=() line answer
  params=$(param_overrides)
  while IFS= read -r line; do overrides+=("$line"); done <<< "$params"
  cmd_check

  account=$(aws sts get-caller-identity --query Account --output text)
  read -r -p "Deploy stack $STACK_NAME to account $account in $REGION? [y/N] " answer
  [ "$answer" = y ] || { echo "aborted"; exit 1; }

  cfn deploy --template-file "$RENDERED" --stack-name "$STACK_NAME" \
    --parameter-overrides "${overrides[@]}" --tags "${STACK_TAGS[@]}" \
    --no-fail-on-empty-changeset &
  local pid=$! rec=""

  # The stack stops at the certificate until the CNAME resolves; show it as soon as ACM has it.
  while kill -0 "$pid" 2>/dev/null && [ -z "$rec" ]; do
    sleep 15
    rec=$(validation_record)
  done
  if [ -n "$rec" ]; then
    printf '\n==== Add this CNAME in the parent zone now ====\n%s\n' "$rec"
    printf '(The stack waits until ACM sees it. Re-print with: infra/deploy.sh validation-record)\n\n'
  fi
  if wait "$pid"; then
    cmd_outputs
  else
    echo "deploy did not finish cleanly; stack status:"
    cfn describe-stacks --stack-name "$STACK_NAME" --query "Stacks[0].StackStatus" --output text
    echo "If it is still *_IN_PROGRESS, run: infra/deploy.sh wait"
    exit 1
  fi
}

cmd_wait() {
  local status
  status=$(cfn describe-stacks --stack-name "$STACK_NAME" --query "Stacks[0].StackStatus" --output text)
  case "$status" in
    CREATE_IN_PROGRESS) cfn wait stack-create-complete --stack-name "$STACK_NAME" ;;
    UPDATE_IN_PROGRESS) cfn wait stack-update-complete --stack-name "$STACK_NAME" ;;
  esac
  cmd_outputs
}

cmd_outputs() {
  cfn describe-stacks --stack-name "$STACK_NAME" --query "Stacks[0].Outputs" --output table
}

content_type() {
  case "$1" in
    html) echo "text/html; charset=utf-8" ;;
    css)  echo "text/css; charset=utf-8" ;;
    js)   echo "application/javascript; charset=utf-8" ;;
    json) echo "application/json" ;;
    map)  echo "application/json" ;;
    txt)  echo "text/plain; charset=utf-8" ;;
    png)  echo "image/png" ;;
    ico)  echo "image/vnd.microsoft.icon" ;;
    *)    return 1 ;;
  esac
}

cmd_upload() {
  local bucket dir ext ct expected actual
  bucket=$(output BucketName)
  # site/ and static/ share the bucket root, plus 404.html for the 403->404 error page.
  python3 - "$APP" <<'EOF'
import os, sys
app = sys.argv[1]
seen = {}
for root in ["site", "static", "errors"]:
    for d, _, files in os.walk(os.path.join(app, root)):
        for f in files:
            if f == ".DS_Store":
                continue
            key = os.path.relpath(os.path.join(d, f), os.path.join(app, root))
            if key in seen:
                sys.exit(f"{key} is in both {seen[key]}/ and {root}/")
            seen[key] = root
print(f"{len(seen)} files to upload, no key collisions")
EOF
  for dir in "$APP/site" "$APP/static" "$APP/errors"; do
    for ext in $(find "$dir" -type f ! -name .DS_Store | sed -E 's/.*\.([^./]+)$/\1/' | sort -u); do
      ct=$(content_type "$ext") || { echo "no Content-Type configured for .$ext files in $dir" >&2; exit 1; }
      aws s3 sync "$dir/" "s3://$bucket/" --region "$REGION" --only-show-errors \
        --exclude "*" --include "*.$ext" --exclude "*.DS_Store" --content-type "$ct"
    done
  done
  expected=$(find "$APP/site" "$APP/static" "$APP/errors" -type f ! -name .DS_Store | wc -l | tr -d ' ')
  actual=$(aws s3 ls "s3://$bucket/" --recursive --region "$REGION" | wc -l | tr -d ' ')
  echo "uploaded: $actual objects in s3://$bucket (expected $expected)"
  for key in index.html api/diseases.json static/js/main.05eb8897.chunk.js 404.html; do
    printf '  %-40s %s\n' "$key" "$(aws s3api head-object --bucket "$bucket" --key "$key" --region "$REGION" --query ContentType --output text)"
  done
  [ "$actual" = "$expected" ] || { echo "object count differs" >&2; exit 1; }
}

cmd_verify_function() {
  local name tmp
  name=$(function_name)
  tmp=$(mktemp)
  aws cloudfront get-function --name "$name" --stage LIVE "$tmp" >/dev/null
  if cmp -s "$tmp" "$APP/rewrite.js"; then
    echo "LIVE function $name matches apps/drug-explorer/rewrite.js"
  else
    diff "$APP/rewrite.js" "$tmp" || true
    echo "LIVE function $name differs from rewrite.js; redeploy the stack" >&2
    rm -f "$tmp"; exit 1
  fi
  rm -f "$tmp"
}

cmd_test_function() {
  local name
  name=$(function_name)
  python3 "$INFRA/test_function.py" "$name"
}

cmd_browser_check() {
  local domain
  domain=$(output CloudFrontDomainName)
  (cd "$APP" && uv run --with playwright python tests/browser_check.py "https://$domain")
}

case "${1:-}" in
  check) cmd_check ;;
  deploy) cmd_deploy ;;
  validation-record) cmd_validation_record ;;
  wait) cmd_wait ;;
  outputs) cmd_outputs ;;
  upload) cmd_upload ;;
  verify-function) cmd_verify_function ;;
  test-function) cmd_test_function ;;
  browser-check) cmd_browser_check ;;
  *) sed -n '2,16p' "$0"; exit 1 ;;
esac
