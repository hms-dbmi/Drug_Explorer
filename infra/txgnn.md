# TxGNN (us-east-2)

The TxGNN stacks are separate from the Drug Explorer stack ([drug-explorer.md](drug-explorer.md)) and are
deployed by hand; nothing in this repo calls AWS for them.

| Stack | Template | What it creates |
|---|---|---|
| `txgnn-dns` | `txgnn-dns.yaml` | Public hosted zone for txgnn.org (retained) |
| `txgnn-data` | `txgnn-data.yaml` | Private, versioned bucket for the Neo4j dump (retained) |
| `txgnn-network` | `txgnn-network.yaml` | VPC over two AZs: 2 public subnets (load balancer), 2 private subnets (Neo4j, service), one NAT gateway, S3 gateway endpoint, flow logs to an existing bucket |
| `txgnn-neo4j` | `txgnn-neo4j.yaml` | Neo4j 5.26 Community on one EC2 instance from the golden AL2023 AMI, its password secret, security groups (Neo4j and the service's), private DNS name `neo4j.txgnn.internal` |

Order: `txgnn-data` (then upload the dump), `txgnn-network`, `txgnn-neo4j`.
`txgnn-neo4j` imports the other two stacks' exports by stack name
(`NetworkStackName`, `DataStackName`).

## Parameters

Deploy-time values live in `infra/txgnn.params.json` (gitignored), copied from
`txgnn.params.example.json`. Account IDs and ARNs only ever go there, never in
the templates or this file.

| Key | Used by | Notes |
|---|---|---|
| `DomainName` | txgnn-dns | `txgnn.org` |
| `BucketName` | txgnn-data | Dump bucket name |
| `FlowLogBucketArn` | txgnn-network | Existing log bucket (ARN, no prefix); see below |
| `DumpObjectKey` | txgnn-neo4j | Key of the dump in the dump bucket, ending in `.dump` |
| `GoldenAmiOwnerAccountId` | AMI lookup only | The security account that owns the golden AMI |
| `GoldenAmiNamePattern` | AMI lookup only | Name filter for the golden AL2023 AMI (wildcards allowed) |
| `GoldenAmiKmsKeyArn` | txgnn-neo4j | Key that encrypts the golden AMI's snapshots |
| `LaunchRoleName` | txgnn-neo4j | Optional role that gets the golden-AMI KMS policy attached; empty to attach it yourself |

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

