"""CDK entry point. Settings come from cdk.json or `-c key=value`."""

from __future__ import annotations

import sys
from pathlib import Path

import aws_cdk as cdk
from cdk_nag import AwsSolutionsChecks

sys.path.insert(0, str(Path(__file__).resolve().parent))
from stack import RightsizerStack  # noqa: E402

# Every exception to the AWS Solutions rules needs a reason.
ACCEPTED = {
    "AwsSolutions-IAM5": "Describe and Get calls have no resource-level permissions. "
    "tests/test_stack.py checks that nothing else uses a wildcard.",
    "AwsSolutions-L1": "The runtime matches the Python version the tests run on.",
    "AwsSolutions-SQS3": "This queue is the scheduler's dead-letter queue.",
}

app = cdk.App()
stack = RightsizerStack(
    app,
    "Rightsizer",
    regions=str(app.node.get_context("regions")).split(","),
    email=app.node.try_get_context("email"),
    description="Finds AWS resources that cost more than they need to",
)

# A violation fails `cdk synth`, so it can never reach `cdk deploy`.
cdk.Validations.of(app).add_plugins(AwsSolutionsChecks(app))
for rule, reason in ACCEPTED.items():
    cdk.Validations.of(stack).acknowledge(cdk.Acknowledgment(id=rule, reason=reason))

app.synth()
