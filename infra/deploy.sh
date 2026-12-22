#!/usr/bin/env bash
# Deploy and test the Drug Explorer static site. Production deploys normally run
# from GitHub Actions (.github/workflows/drug-explorer-deploy.yml); running this
# by hand is the fallback. See infra/drug-explorer.md.
#
#   infra/deploy.sh check              local tests, render template, cfn-lint (no AWS)
#   infra/deploy.sh changeset          checks, then a change set for HEAD; prints its summary
#                                      (also to the GitHub job summary)
#   infra/deploy.sh execute            execute that change set and wait for the stack
#   infra/deploy.sh deploy             changeset, confirmation, execute
#   infra/deploy.sh validation-record  print the ACM validation CNAME again
#   infra/deploy.sh wait               wait for the stack to finish (if deploy's wait timed out)
#   infra/deploy.sh outputs            print stack outputs and the deployed commit
#   infra/deploy.sh upload             upload site/, static/ and errors/404.html, then invalidate
#   infra/deploy.sh invalidate         CloudFront invalidation of /* (waits for it to complete)
#   infra/deploy.sh verify-function    compare the LIVE function code with rewrite.js
#   infra/deploy.sh test-function      aws cloudfront test-function on captured URLs
#   infra/deploy.sh browser-check [URL]  tests/browser_check.py (default: the CloudFront domain)
#
# Options:
#   --yes             don't ask for confirmation (also when CI=true)
#   --allow-branch    run from a branch other than an up-to-date master (prints a warning)
#   --no-invalidate   upload only; skip the invalidation
#
# changeset, execute, deploy and upload refuse to run unless the working tree
# is clean (no changes, no untracked files), HEAD is the branch master, and it
# equals origin/master after a fetch. --allow-branch skips the branch checks,
# not the clean check.
#
# Uses the AWS credentials in your environment (e.g. AWS_PROFILE). Region is
# always us-east-1. STACK_NAME defaults to drug-explorer-static. If
# CFN_EXECUTION_ROLE_ARN is set, CloudFormation runs as that role (--role-arn).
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
CFN_LINT_VERSION=1.62.0     # same as .github/workflows/*.yml
PLAYWRIGHT_VERSION=1.65.3

ASSUME_YES=false
ALLOW_BRANCH=false
INVALIDATE_AFTER_UPLOAD=true
[ "${CI:-}" = true ] && ASSUME_YES=true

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

# Refuse to deploy anything but a clean, pushed master (unless --allow-branch).
require_release_state() {
  local dirty branch head remote
  dirty=$(git -C "$REPO" status --porcelain)
  if [ -n "$dirty" ]; then
    echo "refusing to $1: the working tree is not clean (commit, stash or remove these):" >&2
    echo "$dirty" >&2
    exit 1
  fi
  branch=$(git -C "$REPO" rev-parse --abbrev-ref HEAD)
  head=$(git -C "$REPO" rev-parse HEAD)
  if [ "$ALLOW_BRANCH" = true ]; then
    echo "WARNING: --allow-branch: running $1 from '$branch' at $head without checking it against origin/master." >&2
    echo "WARNING: production will serve whatever this checkout contains." >&2
    return
  fi
  if [ "$branch" != master ]; then
    echo "refusing to $1: on '$branch', not master (use --allow-branch to override)" >&2
    exit 1
  fi
  git -C "$REPO" fetch --quiet origin master
  remote=$(git -C "$REPO" rev-parse origin/master)
  if [ "$head" != "$remote" ]; then
    echo "refusing to $1: HEAD $head is not origin/master $remote (pull or push first)" >&2
    exit 1
  fi
}

confirm() {
  local answer
  if [ "$ASSUME_YES" = true ]; then
    echo "$1 yes (non-interactive)"
    return
  fi
  read -r -p "$1 [y/N] " answer
  [ "$answer" = y ] || { echo "aborted"; exit 1; }
}

cfn_lint() {
  if command -v uvx >/dev/null; then uvx --from "cfn-lint==$CFN_LINT_VERSION" cfn-lint "$@"; else cfn-lint "$@"; fi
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
    echo "ACM validation record (add to the parent zone; see infra/drug-explorer.md):"
    echo "$rec"
  else
    echo "No validation record yet (stack not started, or ACM has not issued the record)."
  fi
}

CHANGESET_PREFIX=drug-explorer-deploy   # the deploy role may only create change sets named like this
CHANGESET_STATE="$INFRA/build/changeset.env"

stack_status() {
  local out
  if out=$(cfn describe-stacks --stack-name "$STACK_NAME" --query "Stacks[0].StackStatus" --output text 2>&1); then
    echo "$out"
  elif [[ "$out" == *"does not exist"* ]]; then
    echo NONE
  else
    echo "$out" >&2
    return 1
  fi
}

# Parameters and tags as JSON files for create-change-set (in infra/build, gitignored).
write_changeset_inputs() {
  local params
  params=$(param_overrides)
  mkdir -p "$INFRA/build"
  PARAM_LINES="$params" python3 - "$INFRA/build" "$1" "${STACK_TAGS[@]}" <<'EOF'
import json, os, sys
out, commit, tags = sys.argv[1], sys.argv[2], sys.argv[3:]
params = [dict(zip(("ParameterKey", "ParameterValue"), line.split("=", 1)))
          for line in os.environ["PARAM_LINES"].splitlines() if line]
tags = [dict(zip(("Key", "Value"), t.split("=", 1))) for t in tags]
tags.append({"Key": "DeployedCommit", "Value": commit})
json.dump(params, open(os.path.join(out, "changeset-parameters.json"), "w"), indent=2)
json.dump(tags, open(os.path.join(out, "changeset-tags.json"), "w"), indent=2)
EOF
}

# Prints the change set (resource, type, action, replacement) and, in GitHub
# Actions, appends it to the job summary. $1 = change set name, empty if none.
report_change_set() {
  local rows=""
  if [ -n "$1" ]; then
    rows=$(cfn describe-change-set --stack-name "$STACK_NAME" --change-set-name "$1" \
      --query "Changes[].ResourceChange.[LogicalResourceId,ResourceType,Action,Replacement]" --output text)
  fi
  ROWS="$rows" python3 - "$STACK_NAME" "$2" "$1" "$(git -C "$REPO" rev-parse HEAD)" <<'EOF'
import os, sys
stack, kind, name, commit = sys.argv[1:]
replacement = {"True": "Yes", "False": "No", "Conditional": "Conditional", "None": "-"}
rows = [line.split("\t") for line in os.environ["ROWS"].splitlines() if line.strip()]
rows = [(r[0], r[1], r[2], replacement.get(r[3], r[3])) for r in rows]
if not name:
    print(f"No changes: stack {stack} already matches commit {commit}.")
    md = f"### CloudFormation: no changes\n\nStack `{stack}` already matches commit `{commit}`.\n"
else:
    title = f"Change set {name} for stack {stack} ({kind}), commit {commit}"
    header = ("Resource", "Type", "Action", "Replacement")
    if rows:
        widths = [max(len(x) for x in col) for col in zip(header, *rows)]
        line = lambda r: "  ".join(x.ljust(w) for x, w in zip(r, widths)).rstrip()
        print(title, line(header), *map(line, rows), sep="\n")
    else:
        print(title, "No resource changes (stack tags or outputs only).", sep="\n")
    md = f"### CloudFormation change set ({kind})\n\nStack `{stack}`, commit `{commit}`, change set `{name}`\n\n"
    if rows:
        md += "| Resource | Type | Action | Replacement |\n|---|---|---|---|\n"
        md += "".join(f"| `{r[0]}` | `{r[1]}` | {r[2]} | {r[3]} |\n" for r in rows)
    else:
        md += "No resource changes (stack tags or outputs only).\n"
summary = os.environ.get("GITHUB_STEP_SUMMARY")
if summary:
    with open(summary, "a") as f:
        f.write(md + "\n")
EOF
}

# Creates a change set for HEAD and records it in infra/build/changeset.env for `execute`.
cmd_changeset() {
  local commit status type name reason role=()
  require_release_state "create a change set"
  commit=$(git -C "$REPO" rev-parse HEAD)
  if [ -n "${CFN_EXECUTION_ROLE_ARN:-}" ]; then
    role=(--role-arn "$CFN_EXECUTION_ROLE_ARN")
  fi
  cmd_check
  write_changeset_inputs "$commit"
  rm -f "$CHANGESET_STATE"

  status=$(stack_status)
  case "$status" in
    NONE|REVIEW_IN_PROGRESS) type=CREATE ;;
    *_IN_PROGRESS) echo "stack $STACK_NAME is $status; try again when it has finished" >&2; exit 1 ;;
    *) type=UPDATE ;;
  esac
  name="$CHANGESET_PREFIX-${commit:0:12}-$(date -u +%Y%m%d%H%M%S)"
  echo "creating change set $name ($type) for commit $commit"
  cfn create-change-set --stack-name "$STACK_NAME" --change-set-name "$name" \
    --change-set-type "$type" --template-body "file://$RENDERED" \
    --parameters "file://$INFRA/build/changeset-parameters.json" \
    --tags "file://$INFRA/build/changeset-tags.json" \
    --description "commit $commit" ${role[@]+"${role[@]}"} >/dev/null

  if ! cfn wait change-set-create-complete --stack-name "$STACK_NAME" --change-set-name "$name" 2>/dev/null; then
    reason=$(cfn describe-change-set --stack-name "$STACK_NAME" --change-set-name "$name" \
               --query StatusReason --output text)
    case "$reason" in
      *"didn't contain changes"*|*"No updates are to be performed"*)
        cfn delete-change-set --stack-name "$STACK_NAME" --change-set-name "$name"
        report_change_set "" "$type"
        printf 'NAME=\nTYPE=%s\nCOMMIT=%s\n' "$type" "$commit" > "$CHANGESET_STATE"
        return
        ;;
      *)
        echo "change set $name failed: $reason" >&2
        exit 1
        ;;
    esac
  fi
  report_change_set "$name" "$type"
  printf 'NAME=%s\nTYPE=%s\nCOMMIT=%s\n' "$name" "$type" "$commit" > "$CHANGESET_STATE"
}

# Waits for the stack after execute-change-set; $1 = CREATE or UPDATE.
wait_for_stack() {
  local waiter=stack-update-complete pid rec=""
  [ "$1" = CREATE ] && waiter=stack-create-complete
  cfn wait "$waiter" --stack-name "$STACK_NAME" &
  pid=$!
  if [ "$1" = CREATE ]; then
    # A new stack stops at the certificate until ACM sees the validation CNAME.
    while kill -0 "$pid" 2>/dev/null && [ -z "$rec" ]; do
      sleep 15
      rec=$(validation_record)
    done
    if [ -n "$rec" ]; then
      printf '\n==== Add this CNAME in the parent zone now ====\n%s\n' "$rec"
      printf '(The stack waits until ACM sees it. Re-print with: infra/deploy.sh validation-record)\n\n'
    fi
  fi
  if ! wait "$pid"; then
    echo "stack $STACK_NAME did not finish cleanly; status: $(stack_status)" >&2
    cfn describe-stack-events --stack-name "$STACK_NAME" --max-items 40 \
      --query "StackEvents[?contains(ResourceStatus, 'FAILED')].[Timestamp,LogicalResourceId,ResourceStatus,ResourceStatusReason]" \
      --output text >&2 || true
    echo "If it is still *_IN_PROGRESS, run: infra/deploy.sh wait" >&2
    exit 1
  fi
}

# Executes the change set `changeset` created for HEAD.
cmd_execute() {
  local key value name="" type="" cs_commit="" commit account
  require_release_state "execute a change set"
  [ -f "$CHANGESET_STATE" ] || { echo "no change set recorded; run infra/deploy.sh changeset first" >&2; exit 1; }
  while IFS='=' read -r key value; do
    case "$key" in
      NAME) name=$value ;;
      TYPE) type=$value ;;
      COMMIT) cs_commit=$value ;;
    esac
  done < "$CHANGESET_STATE"
  commit=$(git -C "$REPO" rev-parse HEAD)
  if [ "$cs_commit" != "$commit" ]; then
    echo "the recorded change set is for commit $cs_commit, but HEAD is $commit; run changeset again" >&2
    exit 1
  fi
  if [ -z "$name" ]; then
    echo "no changes to execute"
  else
    if [ "$ASSUME_YES" != true ]; then
      account=$(aws sts get-caller-identity --query Account --output text)
      confirm "Execute change set $name on stack $STACK_NAME in account $account ($REGION)?"
    fi
    echo "executing change set $name"
    cfn execute-change-set --stack-name "$STACK_NAME" --change-set-name "$name"
    wait_for_stack "$type"
  fi
  rm -f "$CHANGESET_STATE"
  cmd_outputs
}

cmd_deploy() {
  cmd_changeset
  cmd_execute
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
  echo "DeployedCommit: $(cfn describe-stacks --stack-name "$STACK_NAME" \
    --query "Stacks[0].Tags[?Key=='DeployedCommit'].Value | [0]" --output text)"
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
  require_release_state upload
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
  if [ "$INVALIDATE_AFTER_UPLOAD" = true ]; then
    cmd_invalidate
  fi
}

cmd_invalidate() {
  local dist id
  dist=$(output DistributionId)
  id=$(aws cloudfront create-invalidation --distribution-id "$dist" --paths "/*" \
         --query Invalidation.Id --output text)
  echo "invalidation $id of /* on $dist created; waiting for it to complete"
  aws cloudfront wait invalidation-completed --distribution-id "$dist" --id "$id"
  echo "invalidation $id completed"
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

# Uses uv if installed; otherwise python3 must already have playwright (CI pip-installs it).
cmd_browser_check() {
  local url=${1:-}
  [ -n "$url" ] || url="https://$(output CloudFrontDomainName)"
  if command -v uv >/dev/null; then
    (cd "$APP" && uv run --with "playwright==$PLAYWRIGHT_VERSION" python tests/browser_check.py "$url")
  else
    (cd "$APP" && python3 tests/browser_check.py "$url")
  fi
}

COMMAND=${1:-}
[ $# -gt 0 ] && shift
ARGS=()
for arg in "$@"; do
  case "$arg" in
    --yes) ASSUME_YES=true ;;
    --allow-branch) ALLOW_BRANCH=true ;;
    --no-invalidate) INVALIDATE_AFTER_UPLOAD=false ;;
    -*) echo "unknown option: $arg" >&2; exit 1 ;;
    *) ARGS+=("$arg") ;;
  esac
done
if [ ${#ARGS[@]} -gt 0 ] && [ "$COMMAND" != browser-check ]; then
  echo "$COMMAND takes no arguments: ${ARGS[*]}" >&2; exit 1
fi

case "$COMMAND" in
  check) cmd_check ;;
  changeset) cmd_changeset ;;
  execute) cmd_execute ;;
  deploy) cmd_deploy ;;
  validation-record) cmd_validation_record ;;
  wait) cmd_wait ;;
  outputs) cmd_outputs ;;
  upload) cmd_upload ;;
  invalidate) cmd_invalidate ;;
  verify-function) cmd_verify_function ;;
  test-function) cmd_test_function ;;
  browser-check) cmd_browser_check ${ARGS[@]+"${ARGS[@]}"} ;;
  *) sed -n '2,32p' "$0"; exit 1 ;;
esac
