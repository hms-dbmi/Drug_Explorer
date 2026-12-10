# Drug Explorer static site: infrastructure

`drug-explorer-static.yaml` is a CloudFormation template for the static Drug
Explorer (`apps/drug-explorer/`). Deploy it in **us-east-1** in the Drug
Explorer account. A template rule refuses any other region.

## How deployment works

Don't deploy `drug-explorer-static.yaml` directly. `infra/deploy.sh deploy`
first renders it, automatically: `render.py` puts the code from
`apps/drug-explorer/rewrite.js` into `infra/build/drug-explorer-static.rendered.yaml`.
The script then runs cfn-lint on that rendered template, stops if it fails,
and deploys the rendered file. That keeps one copy of the function code,
the same file `test_rewrite.py` checks. Details are in
[The function code](#the-function-code) below.

## What the stack creates

| Resource | Notes |
|---|---|
| S3 bucket | Private: all public access blocked, SSE-S3 encryption, versioning, bucket owner enforced. Retained if the stack is deleted |
| Bucket policy | `s3:GetObject` for this distribution only (OAC, `AWS:SourceArn` condition); denies non-TLS access |
| Origin access control | sigv4, always sign |
| CloudFront Function | `apps/drug-explorer/rewrite.js`, viewer request, `cloudfront-js-2.0`, auto-published |
| Cache policy | Path only: no query strings, headers or cookies; gzip and Brotli on |
| Distribution | HTTP redirects to HTTPS, `TLSv1.2_2025`, SNI, compression, HTTP/2 and 3, IPv6, default root `index.html`, 403 → 404 (`/404.html`), alias = the domain, response headers policy `Managed-SimpleCORS` (see [CORS](#cors)) |
| ACM certificate | The domain, DNS validation in the hosted zone |
| Route 53 hosted zone | For the domain; delegated from the parent zone at cutover. Retained if the stack is deleted |
| A and AAAA records | Aliases at the zone apex to the distribution |

Tags `project=drug-explorer-migration`, `environment=production`,
`data_classification_level=2`, `ManagedBy=cloudformation` are set on the
bucket, function, hosted zone, certificate and distribution, and on the stack
itself (`--tags`). The OAC, cache policy, bucket policy and record sets
can't be tagged; those resource types have no Tags property.

### CORS

The default cache behavior uses the AWS managed response headers policy
`Managed-SimpleCORS` (ID `60669652-455b-4ae9-85a4-c4c02393f86c`), which adds
`Access-Control-Allow-Origin: *` to responses. It's there because the old
Flask app sent that header, so a page on another origin that fetched the API
keeps working.

The policy doesn't answer preflight requests. A caller that needs one (for
example a request with a custom header or a JSON `Content-Type`) would need
`Managed-CORS-With-Preflight` instead, plus `OPTIONS` in the behavior's
`AllowedMethods` (currently only `GET` and `HEAD`).

## Parameters

| Parameter | Value |
|---|---|
| `DomainName` | `drugexplorer.gehlenborglab.org` |

No account ID or ARN is hard-coded; ARNs are built from `AWS::Partition` and
`AWS::AccountId`. Put the values in `infra/drug-explorer-static.params.json`
(gitignored), copied from `drug-explorer-static.params.example.json`.
`deploy.sh` refuses a file that still has placeholders.

## The function code

`apps/drug-explorer/rewrite.js` is the only copy. The template has the
placeholder `FunctionCode: __REWRITE_JS__`, and `render.py` writes
`infra/build/drug-explorer-static.rendered.yaml` (gitignored) with the file's
exact contents in its place, as one JSON-quoted string. `deploy.sh` always
re-renders before deploying, so the deployed code is the file that
`test_rewrite.py` and `serve.py` test. Two checks back this up:

- `render.py` fails if rewrite.js is over CloudFront's 10 KB limit or the placeholder is missing or repeated.
- `deploy.sh verify-function` downloads the LIVE function code and compares it byte for byte with rewrite.js.

Changing the function means editing rewrite.js, running `test_rewrite.py`,
then deploying the stack again.

## Deploying

Use credentials for the Drug Explorer account (for example `export AWS_PROFILE=...`).
Every command runs from the repo root.

**1. Fill in the parameters and run the local checks** (no AWS calls):

```sh
cp infra/drug-explorer-static.params.example.json infra/drug-explorer-static.params.json
# edit DomainName
infra/deploy.sh check
```

`check` runs `capture.py --verify` and `test_rewrite.py`, renders the template,
and runs cfn-lint on both the template and the rendered copy (`uvx cfn-lint`
if uv is installed).

**2. Deploy the stack:**

```sh
infra/deploy.sh deploy
```

The script shows the account ID and asks for confirmation. Then it runs:

```sh
aws cloudformation deploy --region us-east-1 --stack-name drug-explorer-static \
  --template-file infra/build/drug-explorer-static.rendered.yaml \
  --parameter-overrides DomainName=<domain> \
  --tags project=drug-explorer-migration environment=production data_classification_level=2 ManagedBy=cloudformation \
  --no-fail-on-empty-changeset
```

The bucket, hosted zone, function, OAC and cache policy are created in the
first minute or two. Then the stack **waits at the certificate**: ACM checks
public DNS for its validation CNAME, and CloudFormation doesn't create the
distribution or the alias records until ACM marks the certificate *Issued*.
As soon as ACM has issued the validation record, the script prints it:

```
==== Add this CNAME in the parent zone now ====
  Name:  _<hash>.drugexplorer.gehlenborglab.org.
  Type:  CNAME
  Value: _<hash>.<random>.acm-validations.aws.
```

To print it again from another terminal: `infra/deploy.sh validation-record`.
That reads the record from ACM (`aws acm describe-certificate`), or from
the certificate's stack event while the ARN isn't recorded yet.

The record can't be a stack Output. Outputs only appear once the stack
finishes, and the stack can't finish until the record exists. Also,
`AWS::CertificateManager::Certificate` has no attribute for the record.

**3. Add the validation CNAME in the parent zone.** In the account that
holds `gehlenborglab.org`, create a CNAME record in that zone with exactly
the Name and Value printed above (TTL 300 is fine). This works without
delegation: until cutover, public DNS answers for `drugexplorer.gehlenborglab.org`
names from the parent zone. The record name begins with `_<hash>.`, so it
doesn't clash with the existing record for the live site. When the record
resolves, ACM usually issues within a few minutes. The stack then creates
the distribution (several minutes more) and the alias records, and finishes.
ACM keeps trying for up to 72 hours. After that the certificate fails and
the stack rolls back. The bucket and hosted zone are retained, and the next
deploy needs a new CNAME.

CloudFormation also writes the same CNAME into the new hosted zone, so
renewals keep working after delegation. Once the zone is delegated,
delete the parent-zone copy.

`aws cloudformation deploy` stops waiting after about an hour. If you need
longer, the stack keeps going; run `infra/deploy.sh wait` to wait again and
print the outputs.

**4. Upload the site:**

```sh
infra/deploy.sh upload
```

This checks that no file exists in both `site/` and `static/`. Then, per file
extension, it runs
`aws s3 sync apps/drug-explorer/<dir>/ s3://<BucketName>/ --exclude "*" --include "*.<ext>" --content-type <type>`
for `site/`, `static/` and `errors/` (which holds `404.html`). It uses these types:

| Extension | Content-Type |
|---|---|
| `.html` | `text/html; charset=utf-8` |
| `.css` | `text/css; charset=utf-8` |
| `.js` | `application/javascript; charset=utf-8` |
| `.json`, `.map` | `application/json` |
| `.txt` | `text/plain; charset=utf-8` |
| `.png` | `image/png` |
| `.ico` | `image/vnd.microsoft.icon` |

An extension not in this table stops the upload. `.DS_Store` files are
skipped. Afterwards the script compares the object count with the local
file count (846) and prints the Content-Type of four sample objects.

**5. Check the deployed function:**

```sh
infra/deploy.sh verify-function   # LIVE code == rewrite.js
infra/deploy.sh test-function     # aws cloudfront test-function on 10 URLs
```

`test-function` runs `python3 infra/test_function.py <function name>`, taking
the name from the `FunctionArn` output (the part after `function/`). That
builds each event with `test_rewrite.to_event()` and calls
`aws cloudfront test-function --stage LIVE`. It checks the rewritten URI for:

- `/api/diseases`
- two predictions URLs (one with a grouped ID)
- two pairs
- `/` and `/data/node_name_dict.json`
- a static asset
- an extra parameter
- a missing parameter

**6. Browser check against the CloudFront domain:**

```sh
infra/deploy.sh browser-check
```

This runs `uv run --with playwright python tests/browser_check.py https://<CloudFrontDomainName>`
(see `apps/drug-explorer/README.md`). Use the `*.cloudfront.net` domain:
until cutover the custom domain still points at the live Elastic Beanstalk site.

`infra/deploy.sh outputs` prints the outputs:

- `BucketName`
- `CloudFrontDomainName`
- `DistributionId`
- `FunctionArn`
- `HostedZoneId`
- `NameServers` (four, comma-separated)
- `CertificateArn`

## Cutover (later; not part of this stack)

1. In the parent zone, replace the existing `drugexplorer` record with an NS record listing the four `NameServers`.
   - Route 53 won't allow an NS record alongside a CNAME of the same name.
2. Remove the parent-zone validation CNAME.

## Updating content

Re-run `infra/deploy.sh upload`; `sync` only sends changed files. CloudFront
caches for up to a day (the cache policy's default TTL), so then invalidate:
`aws cloudfront create-invalidation --distribution-id <DistributionId> --paths "/*"`.
