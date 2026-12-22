# aws-rightsizer

Finds AWS resources that cost more than they need to, every day, and keeps track of what happened to each finding. Serverless and read-only, built with the AWS CDK in Python.

```mermaid
flowchart LR
  S[EventBridge<br/>Scheduler] --> L[Scanner Lambda]
  L -->|describe, metrics, prices| A[AWS APIs]
  L --> D[(DynamoDB)]
  L -->|new findings| N[SNS email]
  U[Signed request] --> G[API Gateway] --> P[API Lambda] --> D
```

This is a reference implementation. The tests use fake AWS services and prices, so compare the first real results with your bill before you act on them.

## What it finds

| Finding | Rule | Confidence |
| --- | --- | --- |
| Idle instance | 14 days with 95th percentile CPU under 5% and almost no traffic | High |
| Oversized instance | 95th percentile CPU under 40%, so half the size should do | Low: EC2 does not report memory |
| gp2 volume | gp3 at the same speed is cheaper | High |
| Unattached volume | Attached to nothing and more than 14 days old | High |
| Idle Elastic IP | Associated with nothing | High |
| Log group kept forever | No retention period and at least 1 GB stored | High, but the saving is unknown |

It skips Auto Scaling members, burstable instances when it checks for size, and anything with too little history.

## Design choices

- **It never guesses a price.** Prices come from the AWS Price List API. If a lookup does not match exactly one price in the expected unit, the saving is reported as unknown.
- **A failed check changes nothing.** If a check fails, for example on missing permissions, its old findings stay open. Marking them as resolved would report savings nobody made. An alarm fires instead.
- **Dismissed means dismissed.** People decide some findings are fine. Later scans respect that until the resource is fixed.
- **It only reads.** The scanner's wildcard permissions are limited to `Describe*` and `Get*` calls, and a test enforces that.
- **Security rules run on every synth.** A `cdk-nag` violation fails the build unless `infra/app.py` gives a reason.

## Develop

Python 3.13 and Node.js are required.

```sh
pip install -r requirements-dev.txt
ruff check . && mypy && pytest
npx aws-cdk@2 synth --quiet
```

To add a check, write a function that takes a `Context` and returns findings, then add it to `CHECKS` in `src/rightsizer/checks/__init__.py`.

## Deploy

```sh
npx aws-cdk@2 bootstrap
npx aws-cdk@2 deploy -c email=you@example.com -c regions=ca-central-1,us-east-1
```

Confirm the subscription email that AWS sends you. The scan runs daily at 06:20 UTC. To run it now, invoke the scanner function from the Lambda console.

To deploy from GitHub, create a `production` environment with required reviewers, and set the variables `AWS_DEPLOY_ROLE_ARN`, `AWS_REGION` and `DIGEST_EMAIL`.

## API

Requests are signed with IAM credentials that allow `execute-api:Invoke`.

| Request | Result |
| --- | --- |
| `GET /findings?status=open` | Findings with the largest saving first. `status` can also be `dismissed` or `resolved`. |
| `PATCH /findings/{id}` with `{"status": "dismissed"}` | Hides a finding from the open list. Use `open` to bring it back. |

```sh
curl --aws-sigv4 "aws:amz:ca-central-1:execute-api" \
  --user "$AWS_ACCESS_KEY_ID:$AWS_SECRET_ACCESS_KEY" \
  -H "x-amz-security-token: $AWS_SESSION_TOKEN" \
  "$API_URL/findings"
```

## Known limits

- Savings use on-demand list prices. With Savings Plans or Reserved Instances, the real saving is smaller.
- It scans one account. For an organization, the scanner would need to assume a role in each account.
- An unattached volume's age counts from its creation, because EC2 does not record when it was detached.
- One Lambda scans every region in turn, within a 15-minute limit. Very large accounts would need one run per region.
