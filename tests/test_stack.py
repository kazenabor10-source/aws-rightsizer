import re

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Match, Template
from stack import RightsizerStack


@pytest.fixture(scope="module")
def template():
    stack = RightsizerStack(cdk.App(), "Test", regions=["ca-central-1"], email="ops@example.com")
    return Template.from_stack(stack)


def statements(template):
    for policy in template.find_resources("AWS::IAM::Policy").values():
        yield from policy["Properties"]["PolicyDocument"]["Statement"]


def test_anything_allowed_on_every_resource_is_read_only(template):
    for statement in statements(template):
        resources, actions = statement["Resource"], statement["Action"]
        if "*" in (resources if isinstance(resources, list) else [resources]):
            for action in [actions] if isinstance(actions, str) else actions:
                assert re.fullmatch(r"\w+:(Describe|Get)\w+", action), action


def test_every_route_requires_iam(template):
    routes = template.find_resources("AWS::ApiGatewayV2::Route")
    assert len(routes) == 2
    assert all(r["Properties"]["AuthorizationType"] == "AWS_IAM" for r in routes.values())


def test_the_findings_table_survives_a_stack_delete(template):
    template.has_resource(
        "AWS::DynamoDB::Table",
        {
            "DeletionPolicy": "Retain",
            "Properties": {
                "PointInTimeRecoverySpecification": {"PointInTimeRecoveryEnabled": True},
                "TimeToLiveSpecification": {"AttributeName": "expires_at", "Enabled": True},
            },
        },
    )


def test_the_scan_runs_daily_and_failed_starts_are_kept(template):
    template.has_resource_properties(
        "AWS::Scheduler::Schedule",
        {
            "ScheduleExpression": "cron(20 6 * * ? *)",
            "Target": {"DeadLetterConfig": Match.any_value()},
        },
    )


def test_the_api_cannot_delete_or_insert_findings(template):
    policies = template.find_resources("AWS::IAM::Policy")
    api = next(p for name, p in policies.items() if name.startswith("ApiRole"))
    actions = set()
    for s in api["Properties"]["PolicyDocument"]["Statement"]:
        actions.update([s["Action"]] if isinstance(s["Action"], str) else s["Action"])
    assert {a for a in actions if a.startswith("dynamodb:")} == {
        "dynamodb:Query",
        "dynamodb:UpdateItem",
    }


def test_failures_raise_alarms(template):
    template.resource_count_is("AWS::CloudWatch::Alarm", 2)
