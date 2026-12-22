"""Infrastructure for the scanner and its API."""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

from aws_cdk import CfnOutput, Duration, RemovalPolicy, Stack
from aws_cdk import aws_apigatewayv2 as apigw
from aws_cdk import aws_apigatewayv2_authorizers as authorizers
from aws_cdk import aws_apigatewayv2_integrations as integrations
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as actions
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_scheduler as scheduler
from aws_cdk import aws_scheduler_targets as targets
from aws_cdk import aws_sns as sns
from aws_cdk import aws_sns_subscriptions as subscriptions
from aws_cdk import aws_sqs as sqs
from constructs import Construct

SOURCE = str(Path(__file__).resolve().parent.parent / "src")

# The scanner only looks. These APIs do not support limiting by resource, except log groups.
READ_ONLY = [
    "cloudwatch:GetMetricData",
    "ec2:DescribeAddresses",
    "ec2:DescribeInstances",
    "ec2:DescribeVolumes",
    "logs:DescribeLogGroups",
    "pricing:GetProducts",
]


class RightsizerStack(Stack):
    def __init__(
        self,
        scope: Construct,
        name: str,
        *,
        regions: list[str],
        email: str | None,
        **kwargs: object,
    ) -> None:
        super().__init__(scope, name, **kwargs)  # type: ignore[arg-type]

        table = dynamodb.Table(
            self,
            "Findings",
            partition_key=dynamodb.Attribute(name="id", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            point_in_time_recovery_specification=dynamodb.PointInTimeRecoverySpecification(
                point_in_time_recovery_enabled=True
            ),
            time_to_live_attribute="expires_at",
            # Dismissals are decisions people made, and a new scan cannot recreate them.
            removal_policy=RemovalPolicy.RETAIN,
        )
        table.add_global_secondary_index(
            index_name="by-status",
            partition_key=dynamodb.Attribute(name="status", type=dynamodb.AttributeType.STRING),
        )

        topic = sns.Topic(self, "Digest", enforce_ssl=True)
        if email:
            topic.add_subscription(subscriptions.EmailSubscription(email))

        scanner = self._function(
            "Scanner",
            "rightsizer.scanner.handler",
            timeout=Duration.minutes(15),
            memory=512,
            environment={
                "TABLE_NAME": table.table_name,
                "TOPIC_ARN": topic.topic_arn,
                "REGIONS": ",".join(regions),
            },
        )
        table.grant_read_write_data(scanner)
        topic.grant_publish(scanner)
        scanner.add_to_role_policy(iam.PolicyStatement(actions=READ_ONLY, resources=["*"]))

        dead_letters = sqs.Queue(
            self, "FailedStarts", enforce_ssl=True, retention_period=Duration.days(14)
        )
        scheduler.Schedule(
            self,
            "Daily",
            schedule=scheduler.ScheduleExpression.cron(hour="6", minute="20"),
            target=targets.LambdaInvoke(scanner, dead_letter_queue=dead_letters, retry_attempts=2),
        )

        api_function = self._function(
            "Api",
            "rightsizer.api.handler",
            timeout=Duration.seconds(10),
            memory=256,
            environment={"TABLE_NAME": table.table_name},
        )
        table.grant(api_function, "dynamodb:Query", "dynamodb:UpdateItem")

        api = apigw.HttpApi(
            self,
            "HttpApi",
            default_authorizer=authorizers.HttpIamAuthorizer(),
            create_default_stage=False,
        )
        integration = integrations.HttpLambdaIntegration("ApiIntegration", api_function)
        api.add_routes(path="/findings", methods=[apigw.HttpMethod.GET], integration=integration)
        api.add_routes(
            path="/findings/{id}", methods=[apigw.HttpMethod.PATCH], integration=integration
        )
        access_log = self._log_group("AccessLog")
        stage = apigw.HttpStage(
            self,
            "Stage",
            http_api=api,
            stage_name="$default",
            auto_deploy=True,
            throttle=apigw.ThrottleSettings(rate_limit=10, burst_limit=20),
        )

        # The L2 stage takes this only as an interface, which is awkward to implement in Python.
        cfn_stage = cast(apigw.CfnStage, stage.node.default_child)
        cfn_stage.access_log_settings = apigw.CfnStage.AccessLogSettingsProperty(
            destination_arn=access_log.log_group_arn,
            format=json.dumps(
                {
                    "requestId": "$context.requestId",
                    "caller": "$context.identity.caller",
                    "route": "$context.routeKey",
                    "status": "$context.status",
                }
            ),
        )

        self._alarm(
            topic,
            "ScannerErrors",
            scanner.metric_errors(period=Duration.hours(1)),
            "The scan crashed or timed out.",
        )
        self._alarm(
            topic,
            "FailedChecks",
            cloudwatch.Metric(
                namespace="Rightsizer",
                metric_name="FailedChecks",
                statistic="Maximum",
                period=Duration.hours(1),
            ),
            "A check failed. Its old findings were kept as they were.",
        )
        CfnOutput(self, "ApiUrl", value=stage.url)

    def _log_group(self, name: str) -> logs.LogGroup:
        return logs.LogGroup(
            self,
            name,
            retention=logs.RetentionDays.ONE_MONTH,
            removal_policy=RemovalPolicy.DESTROY,
        )

    def _function(
        self,
        name: str,
        handler: str,
        *,
        timeout: Duration,
        memory: int,
        environment: dict[str, str],
    ) -> lambda_.Function:
        log_group = self._log_group(f"{name}Logs")
        # A role of our own, because the default one may write to every log group.
        role = iam.Role(
            self, f"{name}Role", assumed_by=iam.ServicePrincipal("lambda.amazonaws.com")
        )
        log_group.grant_write(role)
        return lambda_.Function(
            self,
            name,
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            code=lambda_.Code.from_asset(SOURCE, exclude=["**/__pycache__"]),
            handler=handler,
            timeout=timeout,
            memory_size=memory,
            environment=environment,
            log_group=log_group,
            role=role,
        )

    def _alarm(
        self, topic: sns.Topic, name: str, metric: cloudwatch.Metric, description: str
    ) -> None:
        alarm = metric.create_alarm(
            self,
            name,
            threshold=1,
            evaluation_periods=1,
            alarm_description=description,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        alarm.add_alarm_action(actions.SnsAction(topic))
