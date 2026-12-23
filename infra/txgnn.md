# TxGNN (us-east-2)

TxGNN Explorer runs at https://txgnn.org: a Flask app (`apps/txgnn/server`)
on ECS Fargate behind an Application Load Balancer, reading a Neo4j graph
on one private EC2 instance. Everything is defined by the CloudFormation
templates in this folder, and production changes only through them.

```
internet ─▶ ALB (HTTPS, public subnets) ─▶ ECS Fargate task (private subnets) ─▶ Neo4j EC2 (private, Bolt 7687)
                                                                                   ▲ loads the dump from S3 at launch
```

## What's deployed

| Stack | Template | Holds | Deployed by |
|---|---|---|---|
| `txgnn-service` | `txgnn-service.yaml` | ECR repository `txgnn-server`, ECS cluster `txgnn` and service `txgnn-server` (ARM64, 0.5 vCPU, 1 GB, 1 task), the load balancer and its txgnn.org certificate, log group `/ecs/txgnn-server` (90 days) | Pipeline, automatically after a merge to `master` |
| `txgnn-neo4j` | `txgnn-neo4j.yaml` | Neo4j 5.26 Community on one instance from the golden AL2023 AMI, its password secret, the Neo4j and service security groups, private DNS name `neo4j.txgnn.internal` | Pipeline, on manual trigger |
| `txgnn-network` | `txgnn-network.yaml` | VPC over two AZs, public and private subnets, one NAT gateway, S3 endpoint, flow logs | Admin, by hand |
| `txgnn-dns` | `txgnn-dns.yaml` | Public hosted zone for txgnn.org: `txgnn.org` and `www` alias records to the load balancer, SPF TXT record | Admin, by hand |
| `txgnn-data` | `txgnn-data.yaml` | S3 bucket holding the Neo4j dump (retained if the stack is deleted) | Admin, by hand |
| `txgnn-github-oidc` | `txgnn-github-oidc.yaml` | The pipeline's deploy role, one CloudFormation execution role per pipeline stack, the permissions boundary for TxGNN roles | Admin, by hand |

All stacks are tagged `project=txgnn_migration environment=production
ManagedBy=cloudformation`.

## How a change reaches production

The workflow [`.github/workflows/txgnn-deploy.yml`](../.github/workflows/txgnn-deploy.yml)
has two jobs. Both run in the GitHub environment `txgnn-production`, so each
run waits for a required reviewer's approval. One deploy runs at a time; a
second one waits.

| Job | Starts when | Does |
|---|---|---|
| `deploy-service` | A merge to `master` changes `apps/txgnn/**` (except `.md` files) or `infra/txgnn-service.yaml`; or Run workflow with `target: service` | Runs the tests, builds the ARM64 image, pushes it to ECR tagged with the commit SHA, deploys it by digest, then checks target health, `/healthz` and `/api/diseases` |
| `deploy-neo4j` | Only Run workflow with `target: neo4j` | Finds the newest golden AMI, deploys `txgnn-neo4j` with it, then checks that the site returns diseases and predictions |

**The change-set gate.** Every deploy creates a CloudFormation change set,
writes it to the job summary, and checks it with
[`txgnn_changeset.py`](txgnn_changeset.py) before executing:

| Job | Stops on |
|---|---|
| `deploy-service` | Any removed resource; replacing the load balancer, repository, cluster or ECS service |
| `deploy-neo4j` | Any removed resource; replacing the secret, the security groups or their rules, the private zone or the Neo4j DNS record (replacing the instance is expected) |

A stopped change set isn't executed. If the change is intended, an admin
deploys it by hand (see "Manual fallback").

**Changes that need a manager role:** anything in `txgnn-network`, `txgnn-dns`,
`txgnn-data` or `txgnn-github-oidc`; anything the gate stops; and changes
outside AWS (GitHub environment settings, the policies in
[txgnn-prerequisites.md](txgnn-prerequisites.md)).

## Common tasks

Commands assume `AWS_REGION=us-east-2` and a manager's credentials.

### Deploy an app change

1. Open a pull request. The checks workflow runs the TxGNN tests and lints
   the templates.
2. Merge to `master`. `deploy-service` starts and waits for approval.
3. Approve it (Actions → TxGNN deploy → Review deployments), then read the
   change set in the job summary. For a code change it shows `TaskDefinition`
   replaced and `Service` modified.
4. ECS starts the new task before stopping the old one, so there is no
   downtime. If the new task never becomes healthy, the deployment circuit
   breaker rolls back to the previous one.

To redeploy without a code change: Actions → TxGNN deploy → Run workflow,
`target: service`, from `master`. If nothing changed, nothing is deployed.

### Monthly patching (Neo4j and the OS)

After each new golden AMI: Actions → TxGNN deploy → Run workflow,
`target: neo4j`, then approve it. What to expect:

1. The change set shows `Neo4jLaunchTemplate` modified and `Neo4jInstance`
   **replaced**.
2. A new instance starts while the old one keeps serving. It installs the
   newest Corretto 17 and Neo4j 5.26.x, loads the dump from S3, and signals
   CloudFormation once the graph answers (up to 30 minutes).
3. `neo4j.txgnn.internal` moves to the new instance (TTL 60 s, so up to
   about a minute of errors) and the old one is terminated. If setup fails,
   CloudFormation rolls back and the old instance keeps serving.

If Neo4j already runs on the newest AMI, nothing is deployed. The same job
deploys a new dump: upload it to the dump bucket, set `TXGNN_DUMPOBJECTKEY`
to its key, and run it. The database is rebuilt from the dump on every
replacement; the app only reads.

### Roll back the app

- **Revert the commit** on `master` (a revert PR). Merging it deploys the
  previous code through the pipeline. Preferred.
- **Redeploy a previous image** (admin, faster). The repository keeps the
  last 10 images, tagged with their commit SHA:

  ```bash
  aws ecr describe-images --repository-name txgnn-server \
    --query 'reverse(sort_by(imageDetails,&imagePushedAt))[:5].[imagePushedAt,imageTags[0],imageDigest]' --output table
  REPO=$(aws cloudformation describe-stacks --stack-name txgnn-service \
    --query "Stacks[0].Outputs[?OutputKey=='RepositoryUri'].OutputValue" --output text)
  IMAGE_URI="$REPO@sha256:<digest>"
  ```

  Then deploy `txgnn-service` with that `IMAGE_URI` (see "Manual fallback").
  The next merge to `master` deploys the latest code again, so revert the
  bad commit too.

### Check health

```bash
curl -fsS https://txgnn.org/healthz                    # {"status":"ok"}

aws ecs describe-services --cluster txgnn --services txgnn-server \
  --query 'services[0].{running:runningCount,desired:desiredCount,rollout:deployments[].rolloutState}'

TG=$(aws ecs describe-services --cluster txgnn --services txgnn-server \
  --query 'services[0].loadBalancers[0].targetGroupArn' --output text)
aws elbv2 describe-target-health --target-group-arn "$TG" \
  --query 'TargetHealthDescriptions[].TargetHealth.State'   # ["healthy"]

aws logs tail /ecs/txgnn-server --since 30m              # gunicorn and request logs
```

To look at Neo4j itself, open a shell with SSM Session Manager (there is no
SSH): `aws ssm start-session --target <txgnn-neo4j output Neo4jInstanceId>`,
then `systemctl status neo4j`.

### Manual fallback

Used by a manager for the manager-only stacks, for a change set the pipeline
stopped, or when GitHub Actions is unavailable. Use your own credentials
(no `--role-arn`), always create the change set first, and read it before
executing.

[`cfn_overrides.py`](cfn_overrides.py) builds every template's parameters.
It takes each value from the first source that has it: `KEY=VALUE`
arguments, `TXGNN_<KEY>` environment variables, `infra/txgnn.params.json`,
then the outputs of the `txgnn-network`, `txgnn-neo4j`, `txgnn-dns` and
`txgnn-service` stacks. Anything still unset takes the template default.

```bash
TAGS="project=txgnn_migration environment=production ManagedBy=cloudformation"
ov() { uv run --with pyyaml python3 infra/cfn_overrides.py "$@"; }

deploy() {   # deploy STACK [KEY=VALUE ...]: creates a change set, doesn't execute it
  aws cloudformation deploy --stack-name "$1" --template-file "infra/$1.yaml" \
    --capabilities CAPABILITY_NAMED_IAM --no-execute-changeset --tags $TAGS \
    --parameter-overrides $(ov "infra/$1.yaml" "${@:2}")
}

# Service, with an image digest (see "Roll back the app" for IMAGE_URI)
deploy txgnn-service ImageUri="$IMAGE_URI"

# Neo4j, on the newest golden AMI
P=infra/txgnn.params.json
IMAGE_ID=$(aws ec2 describe-images --owners "$(jq -r .GoldenAmiOwnerAccountId $P)" \
  --filters "Name=name,Values=$(jq -r .GoldenAmiNamePattern $P)" Name=state,Values=available \
  --query 'sort_by(Images,&CreationDate)[-1].ImageId' --output text)
deploy txgnn-neo4j ImageId="$IMAGE_ID" LaunchRoleName=

# Manager-only stacks
deploy txgnn-network
deploy txgnn-dns          # keep EnableSiteRecords=true, or the site's records are removed
deploy txgnn-data
deploy txgnn-github-oidc
```

`deploy` prints the change set's ID. Review it in the console or with
`aws cloudformation describe-change-set --change-set-name <id>`, then run
`aws cloudformation execute-change-set --change-set-name <id>`.

Leave `LaunchRoleName` empty. Set it only if your own role can't use the
golden AMI key (see [txgnn-prerequisites.md](txgnn-prerequisites.md)): the
stack then adds a KMS policy for that role, and the next pipeline run stops
on its removal until you deploy again with `LaunchRoleName=`.

## Configuration

| Name | Where | Value |
|---|---|---|
| `TXGNN_DEPLOY_ROLE_ARN` | GitHub variable | `txgnn-github-oidc` output `DeployRoleArn` |
| `TXGNN_SERVICE_CFN_ROLE_ARN` | GitHub variable | `txgnn-github-oidc` output `ServiceExecutionRoleArn` |
| `TXGNN_NEO4J_CFN_ROLE_ARN` | GitHub variable | `txgnn-github-oidc` output `Neo4jExecutionRoleArn` |
| `TXGNN_PERMISSIONSBOUNDARYARN` | GitHub variable | `txgnn-github-oidc` output `WorkloadBoundaryPolicyArn` |
| `TXGNN_GOLDENAMIOWNERACCOUNTID` | GitHub variable | Account that owns the golden AMI |
| `TXGNN_GOLDENAMINAMEPATTERN` | GitHub variable | Name filter for the golden AL2023 AMI |
| `TXGNN_GOLDENAMIKMSKEYARN` | GitHub variable | KMS key that encrypts the golden AMI |
| `TXGNN_DUMPOBJECTKEY` | GitHub variable | Key of the Neo4j dump in the dump bucket |
| `infra/txgnn.params.json` | Admin's checkout (gitignored) | The same values plus the admin-only stacks' parameters, for manual deploys; copy [`txgnn.params.example.json`](txgnn.params.example.json) |

The GitHub variables are set on the `txgnn-production` environment
(Settings → Environments), together with the required reviewers and
"Deployment branches: `master`". None are secrets, but the repo is public:
account IDs and ARNs go only in these two places, never in templates, docs
or logs.

## Security basics

- **No console edits.** Change resources only through the templates, or the
  next deploy undoes the change (or fails on drift).
- **The Neo4j password** is generated by Secrets Manager and exists only
  there: never in a template, parameter, output, image or log. The service
  receives it through the task definition's `secrets`; the instance reads it
  once at first boot.
- **Neo4j is private.** No public IP, no SSH, no key pair; SSM only. Bolt
  (7687) is open only to the service's security group, and Neo4j's HTTP
  ports are off. Auth is on and there are no plugins.
- **The app container** runs as a non-root user with a read-only root
  filesystem and all Linux capabilities dropped. Its task role has no AWS
  permissions.
- **Permissions boundary.** Every IAM role the pipeline's stacks create must
  carry the TxGNN boundary (`txgnn-workload-boundary`), which caps it at
  what TxGNN needs: pulling the image, writing its logs, reading the Neo4j
  secret and the dump, and SSM.
- **The pipeline can't change its own access.** The deploy role can only run
  change sets on `txgnn-service` and `txgnn-neo4j`, each through its own
  execution role. Those roles can manage only roles named after their stack
  that carry the boundary, can't remove a boundary, and can't create users or
  managed policies. `txgnn-github-oidc`, which defines all of this, is
  deployed only by an admin. Only the `txgnn-production` environment of this
  repo can assume the deploy role.

## Outside this repo

- **Flow-log bucket** (another account): its bucket policy must allow log
  delivery from this account.
- **Golden AMI KMS key** (security account): its key policy must let this
  account use it.

The exact policy statements are in [txgnn-prerequisites.md](txgnn-prerequisites.md).
