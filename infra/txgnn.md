# TxGNN (us-east-2)

The TxGNN stacks are separate from the Drug Explorer stack ([drug-explorer.md](drug-explorer.md)) and are
deployed by hand; nothing in this repo calls AWS for them.

| Stack | Template | What it creates |
|---|---|---|
| `txgnn-dns` | `txgnn-dns.yaml` | Public hosted zone for txgnn.org (retained), its SPF TXT record (always), and the cutover alias records (off by default) |
| `txgnn-data` | `txgnn-data.yaml` | Private, versioned bucket for the Neo4j dump (retained) |
| `txgnn-network` | `txgnn-network.yaml` | VPC over two AZs: 2 public subnets (load balancer), 2 private subnets (Neo4j, service), one NAT gateway, S3 gateway endpoint, flow logs to an existing bucket |
| `txgnn-neo4j` | `txgnn-neo4j.yaml` | Neo4j 5.26 Community on one EC2 instance from the golden AL2023 AMI, its password secret, security groups (Neo4j and the service's), private DNS name `neo4j.txgnn.internal` |
| `txgnn-service` | `txgnn-service.yaml` | ECR repository, ECS Fargate service (ARM64) in the private subnets behind an internet-facing ALB with HTTPS, optional txgnn.org certificate, CloudWatch logs |

Order: `txgnn-data` (then upload the dump), `txgnn-network`, `txgnn-neo4j`,
`txgnn-service`. `txgnn-neo4j` imports the other two stacks' exports by stack
name (`NetworkStackName`, `DataStackName`); `txgnn-service` takes the other
stacks' outputs as parameters (see "Service" below).

## Parameters

Deploy-time values live in `infra/txgnn.params.json` (gitignored), copied from
`txgnn.params.example.json`. Account IDs and ARNs only ever go there, never in
the templates or this file.

| Key | Used by | Notes |
|---|---|---|
| `DomainName` | txgnn-dns | `txgnn.org` |
| `EnableSiteRecords` | txgnn-dns | `false` until cutover (step 4 of "Deploying the service") |
| `LoadBalancerDnsName`, `LoadBalancerHostedZoneId` | txgnn-dns | txgnn-service outputs, read from the stack at cutover; default empty |
| `BucketName` | txgnn-data | Dump bucket name |
| `FlowLogBucketArn` | txgnn-network | Existing log bucket (ARN, no prefix); see below |
| `DumpObjectKey` | txgnn-neo4j | Key of the dump in the dump bucket, ending in `.dump` |
| `GoldenAmiOwnerAccountId` | AMI lookup only | The security account that owns the golden AMI |
| `GoldenAmiNamePattern` | AMI lookup only | Name filter for the golden AL2023 AMI (wildcards allowed) |
| `GoldenAmiKmsKeyArn` | txgnn-neo4j | Key that encrypts the golden AMI's snapshots |
| `LaunchRoleName` | txgnn-neo4j | Optional role that gets the golden-AMI KMS policy attached; empty to attach it yourself |
| `VpcId`, `PublicSubnetIds`, `PrivateSubnetIds` | txgnn-service | txgnn-network outputs (`deploy_service` below reads them from the stack) |
| `ServiceSecurityGroupId`, `Neo4jHostName`, `Neo4jPasswordSecretArn` | txgnn-service | txgnn-neo4j outputs (read from the stack the same way) |
| `HostedZoneId` | txgnn-service | txgnn-dns output; only with `EnableDomainCertificate=true` |
| `ImageUri` | txgnn-service | `<repository URI>@sha256:<digest>`; empty until the first image is pushed |
| `EnableDomainCertificate` | txgnn-service | `false` until txgnn.org is delegated to the txgnn-dns zone |
| `DesiredCount` | txgnn-service | Number of tasks; 1 |

## Deploying

Review each change set before executing it:

```bash
P=infra/txgnn.params.json
param() { jq -er --arg k "$1" '.[$k]' "$P"; }
TAGS="project=txgnn_migration environment=production ManagedBy=cloudformation"

# Newest available golden AMI with that name, owned by the security account
IMAGE_ID=$(aws ec2 describe-images --region us-east-2 \
  --owners "$(param GoldenAmiOwnerAccountId)" \
  --filters "Name=name,Values=$(param GoldenAmiNamePattern)" "Name=state,Values=available" \
  --query 'sort_by(Images,&CreationDate)[-1].ImageId' --output text)

aws cloudformation deploy --region us-east-2 --stack-name txgnn-network \
  --template-file infra/txgnn-network.yaml --no-execute-changeset --tags $TAGS \
  --parameter-overrides FlowLogBucketArn="$(param FlowLogBucketArn)"

aws cloudformation deploy --region us-east-2 --stack-name txgnn-neo4j \
  --template-file infra/txgnn-neo4j.yaml --capabilities CAPABILITY_IAM \
  --no-execute-changeset --tags $TAGS \
  --parameter-overrides ImageId="$IMAGE_ID" DumpObjectKey="$(param DumpObjectKey)" \
    GoldenAmiKmsKeyArn="$(param GoldenAmiKmsKeyArn)" LaunchRoleName="$(param LaunchRoleName)"
```

The instance signals CloudFormation only once Neo4j answers with a non-empty
graph; creation waits up to 30 minutes and rolls back if setup fails.

## Patching Neo4j and the OS

Patching means a new golden AMI: re-run the lookup and the `txgnn-neo4j`
deploy. The change set should show `Neo4jLaunchTemplate` modified and
`Neo4jInstance` **replaced**; check that before executing. The same happens
when `DumpObjectKey`, `Neo4jVersion` or `InstanceType` changes.

1. CloudFormation starts a new instance; the old one keeps serving.
2. The new instance installs the newest Corretto 17 and Neo4j 5.26.x (unless
   `Neo4jVersion` pins a patch), locks them with `dnf versionlock`, downloads
   and loads the dump, starts Neo4j and signals.
3. CloudFormation moves `neo4j.txgnn.internal` to the new address (TTL 60 s)
   and terminates the old instance. If step 2 fails, it rolls back and the old
   instance stays.

The database is rebuilt from the dump every time, so nothing written to
Neo4j survives a replacement (the app only reads). Stopping and starting the
instance keeps the data and does not re-run setup. The password is applied at
an instance's first boot, so a new secret value takes effect at the next
replacement.

## Flow log bucket (not changed by these templates)

Flow logs go to `<FLOW_LOG_BUCKET>/vpc-flow-logs/txgnn/` in Parquet with
hourly, Hive-compatible partitions, so objects land under
`vpc-flow-logs/txgnn/AWSLogs/aws-account-id=<TXGNN_ACCOUNT_ID>/aws-service=vpcflowlogs/aws-region=us-east-2/year=…/month=…/day=…/hour=…/`.
S3 delivery uses no IAM role; the bucket's policy must allow the log delivery
service. Add these statements to the bucket policy (in the bucket's own
account, which may be a central log account):

```json
{
  "Sid": "TxgnnFlowLogsWrite",
  "Effect": "Allow",
  "Principal": { "Service": "delivery.logs.amazonaws.com" },
  "Action": "s3:PutObject",
  "Resource": "arn:aws:s3:::<FLOW_LOG_BUCKET>/vpc-flow-logs/txgnn/AWSLogs/aws-account-id=<TXGNN_ACCOUNT_ID>/*",
  "Condition": {
    "StringEquals": {
      "aws:SourceAccount": "<TXGNN_ACCOUNT_ID>",
      "s3:x-amz-acl": "bucket-owner-full-control"
    },
    "ArnLike": { "aws:SourceArn": "arn:aws:logs:us-east-2:<TXGNN_ACCOUNT_ID>:*" }
  }
},
{
  "Sid": "TxgnnFlowLogsAclCheck",
  "Effect": "Allow",
  "Principal": { "Service": "delivery.logs.amazonaws.com" },
  "Action": ["s3:GetBucketAcl", "s3:ListBucket"],
  "Resource": "arn:aws:s3:::<FLOW_LOG_BUCKET>",
  "Condition": {
    "StringEquals": { "aws:SourceAccount": "<TXGNN_ACCOUNT_ID>" },
    "ArnLike": { "aws:SourceArn": "arn:aws:logs:us-east-2:<TXGNN_ACCOUNT_ID>:*" }
  }
}
```

If the bucket uses SSE-KMS with a customer managed key, that key's policy also
needs:

```json
{
  "Sid": "TxgnnFlowLogsUseKey",
  "Effect": "Allow",
  "Principal": { "Service": "delivery.logs.amazonaws.com" },
  "Action": ["kms:Encrypt", "kms:Decrypt", "kms:ReEncrypt*", "kms:GenerateDataKey*", "kms:DescribeKey"],
  "Resource": "*",
  "Condition": {
    "StringEquals": { "aws:SourceAccount": "<TXGNN_ACCOUNT_ID>" },
    "ArnLike": { "aws:SourceArn": "arn:aws:logs:us-east-2:<TXGNN_ACCOUNT_ID>:*" }
  }
}
```

The role that deploys `txgnn-network` needs `logs:CreateLogDelivery` and
`logs:DeleteLogDelivery`. With SSE-S3 no key statement is needed.

## Golden AMI key

The golden AMI's snapshots are encrypted with a key in the security account.
Launching from it needs permission on both sides:

- **This account**: the role that launches the instance (the deploy role, or
  a CloudFormation service role) needs the `GoldenAmiKeyPolicy` managed policy
  the stack creates. Set `LaunchRoleName` to attach it, or attach the policy
  from the `GoldenAmiKeyPolicyArn` output. IAM Identity Center roles can't take
  attachments; add the same statements to the permission set instead.
- **Security account** (if not already shared with this account), in the key
  policy:

```json
{
  "Sid": "TxgnnAccountLaunchFromGoldenAmi",
  "Effect": "Allow",
  "Principal": { "AWS": "arn:aws:iam::<TXGNN_ACCOUNT_ID>:root" },
  "Action": ["kms:DescribeKey", "kms:Decrypt", "kms:ReEncrypt*", "kms:GenerateDataKeyWithoutPlaintext", "kms:CreateGrant"],
  "Resource": "*"
}
```

## Neo4j instance

- **Access**: no public IP, no key pair, no SSH; SSM Session Manager only.
  IMDSv2 required, hop limit 1. Encrypted gp3 root volume.
- **Network**: Bolt (7687) only from the service security group (output
  `ServiceSecurityGroupId`); outbound only 443 (packages, S3, SSM, Secrets
  Manager, the CloudFormation signal). Neo4j listens on the private address
  only; HTTP/HTTPS browser ports are off. If the golden AMI's agents need
  other outbound ports, add them to `Neo4jSecurityGroup`.
- **Neo4j**: Community 5.26 on Corretto 17, both locked with `dnf versionlock`;
  no plugins (setup fails if a jar is present); auth on;
  `allow_csv_import_from_file_urls=false`; `db.transaction.timeout=30s`; usage
  reporting off. Heap 2 GiB, page cache 3 GiB, sized for the 8 GiB instance
  types the template allows (the store is 1.43 GiB).
- **Password**: generated by Secrets Manager at deploy time, never in the template, a parameter or an output. The instance
  reads it once at first boot and passes it to
  `neo4j-admin dbms set-initial-password`; it is never logged. The service
  gets the secret ARN from the `Neo4jPasswordSecretArn` output and connects to
  the `Neo4jUri` output (`neo4j://neo4j.txgnn.internal:7687`) as user `neo4j`.
- **Instance role**: `s3:GetObject` on the one dump object,
  `secretsmanager:GetSecretValue` on the one secret, and
  `AmazonSSMManagedInstanceCore`.

## Service (txgnn-service.yaml)

A standard ECS Fargate service behind an Application Load Balancer. 

- **Image**: ECR repository `txgnn-server` (scan on push, immutable tags,
  KMS-encrypted with the AWS-managed key, keeps the last 10 images; retained
  if the stack is deleted). The image must be built for ARM64.
- **Task**: Fargate ARM64, 0.5 vCPU, 1 GB, desired count 1. Port 8000.
  `NEO4J_URI=neo4j://<Neo4jHostName>:7687`, `NEO4J_USER=neo4j`;
  `NEO4J_PASSWORD` comes from the Neo4j secret through the task definition's
  `secrets` (the secret is a plain string, so the whole value). Read-only root
  filesystem, writable `/tmp` on Fargate task storage, the image's non-root
  user, all Linux capabilities dropped, not privileged. Container health check
  on `/healthz`; logs to `/ecs/txgnn-server` (90 days).
- **Roles**: the execution role can pull only from this repository, read only
  the Neo4j secret, and write only to `txgnn/*` streams in this log group. Two
  wildcards are unavoidable: `ecr:GetAuthorizationToken` has no resource-level
  permissions (`*`), and log stream names end in the task ID. The task role
  has no permissions.
- **Load balancer**: internet-facing in the public subnets; 443 and 80 from
  anywhere, 80 only redirects to HTTPS; HTTPS policy
  `ELBSecurityPolicy-TLS13-1-2-Res-PQ-2025-09` (TLS 1.2 and 1.3). Targets in the
  private subnets accept 8000 only from the load balancer's security group (a
  rule this stack adds to the service security group from `txgnn-neo4j`).
  Health check on `/healthz`.
- **Staged creation**: the HTTPS listener and the ECS service are created
  only with `EnableDomainCertificate=true` (the service also needs
  `ImageUri`). Until then the load balancer only redirects HTTP to an HTTPS
  listener that doesn't exist yet: an ALB's AWS DNS name can't get an ACM
  certificate, so there is no HTTPS before the txgnn.org certificate.

### Deploying the service

```bash
P=infra/txgnn.params.json
param() { jq -er --arg k "$1" '.[$k]' "$P"; }
out() { aws cloudformation describe-stacks --region us-east-2 --stack-name "$1" \
  --query "Stacks[0].Outputs[?OutputKey=='$2'].OutputValue" --output text; }
TAGS="project=txgnn_migration environment=production ManagedBy=cloudformation"

deploy_service() {   # extra Key=Value overrides as arguments
  aws cloudformation deploy --region us-east-2 --stack-name txgnn-service \
    --template-file infra/txgnn-service.yaml --capabilities CAPABILITY_IAM \
    --no-execute-changeset --tags $TAGS \
    --parameter-overrides \
      VpcId="$(out txgnn-network VpcId)" \
      PublicSubnetIds="$(out txgnn-network PublicSubnetAId),$(out txgnn-network PublicSubnetBId)" \
      PrivateSubnetIds="$(out txgnn-network PrivateSubnetAId),$(out txgnn-network PrivateSubnetBId)" \
      ServiceSecurityGroupId="$(out txgnn-neo4j ServiceSecurityGroupId)" \
      Neo4jHostName="$(out txgnn-neo4j Neo4jUri | sed -E 's#^neo4j://##; s#:7687$##')" \
      Neo4jPasswordSecretArn="$(out txgnn-neo4j Neo4jPasswordSecretArn)" \
      "$@"
}
```

Review and execute each change set it creates.

1. **Repository and load balancer** (no image, no certificate yet):
   `deploy_service`. This creates the repository, load balancer (HTTP
   redirect only), cluster, roles and log group, but no service.
2. **Image**: build for ARM64 and push it, then deploy with its digest:

   ```bash
   REPO=$(out txgnn-service RepositoryUri); TAG=$(git rev-parse --short HEAD)
   aws ecr get-login-password --region us-east-2 | docker login --username AWS --password-stdin "${REPO%%/*}"
   docker buildx build --platform linux/arm64 -t "$REPO:$TAG" --push apps/txgnn/server
   DIGEST=$(aws ecr describe-images --region us-east-2 --repository-name txgnn-server \
     --image-ids imageTag="$TAG" --query 'imageDetails[0].imageDigest' --output text)
   IMAGE_URI="$REPO@$DIGEST"
   ```

   The service waits for the certificate (step 3).
3. **txgnn.org certificate and service**: once the registrar's nameservers
   point at the `txgnn-dns` zone (its `NameServers` output), deploy with the
   certificate and the image:

   ```bash
   deploy_service ImageUri="$IMAGE_URI" EnableDomainCertificate=true \
     HostedZoneId="$(out txgnn-dns HostedZoneId)"
   ALB=$(out txgnn-service LoadBalancerDnsName)
   ```

   CloudFormation waits until ACM has validated the certificate through that
   zone, then creates the HTTPS listener and the service. Before adding any
   DNS records for the site, test with the real certificate by pinning the
   name to the load balancer (see "Testing the service").
4. **Go live (cutover)**: after the tests below pass, turn on the alias A
   records for `txgnn.org` and `www.txgnn.org` in the `txgnn-dns` stack,
   with the load balancer's name and canonical hosted zone ID taken from the
   `txgnn-service` outputs:

   ```bash
   aws cloudformation deploy --region us-east-2 --stack-name txgnn-dns \
     --template-file infra/txgnn-dns.yaml --no-execute-changeset --tags $TAGS \
     --parameter-overrides DomainName="$(param DomainName)" EnableSiteRecords=true \
       LoadBalancerDnsName="$(out txgnn-service LoadBalancerDnsName)" \
       LoadBalancerHostedZoneId="$(out txgnn-service LoadBalancerHostedZoneId)"
   ```

   The change set must show exactly two additions (`ApexA`, `WwwA`) and
   nothing else; execute it. Then test with plain `curl` (no `--resolve`).

   **Rollback**: deploy the same command with `EnableSiteRecords=false`. The
   change set removes the two records and nothing else (the zone and the SPF
   TXT record are kept).
   Resolvers may keep the old answers for up to the records' TTL (60 seconds
   for load balancer aliases).

   Until cutover, `txgnn-dns` stays at `EnableSiteRecords=false` (the
   default; the load balancer parameters default to empty). The SPF TXT
   record for `txgnn.org` (`ApexSpf`, copied from Namecheap) doesn't depend on
   that setting: the first deploy of this template adds it and nothing else,
   and every later deploy keeps it, whether `EnableSiteRecords` is true or
   false. It only takes effect once the registrar's nameservers point at the
   zone.
   There are no AAAA records because the load balancer is IPv4-only.
5. **New versions**: push a new image and deploy with the new `ImageUri`. The
   deployment circuit breaker rolls back a version whose tasks don't become
   healthy.

### Testing the service

Before go-live (step 3), pin txgnn.org to the load balancer so the real
certificate is checked without any DNS records:
`BASE=https://txgnn.org` and
`CURL="curl --resolve txgnn.org:443:$(dig +short "$ALB" | head -1)"`.
After go-live, use plain `curl`.

```bash
$CURL -fsS "$BASE/healthz"                                    # {"status":"ok"}
$CURL -fsS -o /dev/null -w '%{http_code}\n' "$BASE/"          # 200, front end
$CURL -fsS "$BASE/api/diseases" | head -c 200; echo           # data from Neo4j
$CURL -s -o /dev/null -w '%{http_code}\n' "$BASE/api/drug_predictions?disease_id=x%27%20OR%201=1"   # 400
$CURL -sI "$BASE/" | grep -iE 'content-security-policy|x-content-type-options|x-frame-options'
curl -sI "http://$ALB/healthz" | grep -iE '^(HTTP|location)'  # 301 to https
openssl s_client -connect "$ALB:443" -servername txgnn.org -tls1_1 </dev/null 2>&1 | grep -q 'handshake failure\|no protocols' && echo "TLS 1.1 refused"
```

And in AWS:

- `aws elbv2 describe-target-health --target-group-arn <target group>`:
  one healthy target.
- `aws ecs describe-services --cluster txgnn --services txgnn-server`: a
  steady state, no failed deployments.
- `aws ecs describe-task-definition --task-definition txgnn-server`:
  `readonlyRootFilesystem: true`, `NEO4J_PASSWORD` only under `secrets`
  (`valueFrom` is the secret's ARN), no `environment` entry for it.
- Log group `/ecs/txgnn-server`: gunicorn start-up lines, requests, no
  password or credential URI.
