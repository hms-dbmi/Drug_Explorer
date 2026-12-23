# TxGNN: policies outside this repo

Two resources that TxGNN depends on belong to other accounts and aren't
managed by these templates. Their policies must contain the statements below.
Replace `<TXGNN_ACCOUNT_ID>` and `<FLOW_LOG_BUCKET>` with the real values
(kept in `infra/txgnn.params.json`, never in this repo).

## Flow-log bucket

`txgnn-network` sends VPC flow logs to `<FLOW_LOG_BUCKET>/vpc-flow-logs/txgnn/`
(Parquet, hourly Hive-style partitions). S3 delivery uses no IAM role, so the
bucket policy, in the bucket's own account, must allow the log delivery
service:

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
needs this (with SSE-S3, nothing more is needed):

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

## Golden AMI key

The golden AMI's snapshots are encrypted with a KMS key in the security
account.

In this account, the role that launches the instance needs the same actions on
the key. The pipeline's Neo4j execution role (`txgnn-github-oidc`) has them.
For a manual deploy by a role without them, set `LaunchRoleName` to that role
and `txgnn-neo4j` attaches a policy with these actions to it.
