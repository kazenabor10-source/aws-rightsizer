"""Idle and oversized EC2 instances."""

from __future__ import annotations

import math
from datetime import timedelta
from itertools import batched
from typing import Any

from rightsizer.model import Confidence, Context, Finding

LOOKBACK = timedelta(days=14)
HOURS = int(LOOKBACK.total_seconds() // 3600)
# With less history than this, a quiet week or a new instance would look like waste.
MIN_COVERAGE = 0.9

IDLE_CPU = 5.0
IDLE_NETWORK_BYTES = 5_000_000
# Halving the vCPUs roughly doubles CPU use, so this leaves headroom at the smaller size.
OVERSIZED_CPU = 40.0

HALF = {
    "xlarge": "large",
    "2xlarge": "xlarge",
    "4xlarge": "2xlarge",
    "8xlarge": "4xlarge",
    "16xlarge": "8xlarge",
    "24xlarge": "12xlarge",
    "32xlarge": "16xlarge",
    "48xlarge": "24xlarge",
}
# (short name, CloudWatch metric, statistic)
METRICS = (
    ("cpu", "CPUUtilization", "Maximum"),
    ("in", "NetworkIn", "Sum"),
    ("out", "NetworkOut", "Sum"),
)


def p95(values: list[float]) -> float:
    """Nearest-rank 95th percentile. A nightly job should not hide an otherwise idle server."""
    return sorted(values)[math.ceil(0.95 * len(values)) - 1]


def smaller(instance_type: str) -> str | None:
    family, _, size = instance_type.partition(".")
    # Burstable types run on CPU credits, so average use says little about the right size.
    if family.startswith("t") or size not in HALF:
        return None
    return f"{family}.{HALF[size]}"


def _instances(ctx: Context) -> list[dict[str, Any]]:
    pages = (
        ctx.client("ec2")
        .get_paginator("describe_instances")
        .paginate(Filters=[{"Name": "instance-state-name", "Values": ["running"]}])
    )
    found = [i for page in pages for r in page["Reservations"] for i in r["Instances"]]
    # Auto Scaling owns the size and number of its members. Tune the group instead.
    return [
        i
        for i in found
        if not any(t["Key"] == "aws:autoscaling:groupName" for t in i.get("Tags", []))
    ]


def _usage(ctx: Context, ids: list[str]) -> dict[str, dict[str, list[float]]]:
    """Hourly values for each instance and metric."""
    usage: dict[str, dict[str, list[float]]] = {i: {m[0]: [] for m in METRICS} for i in ids}
    cloudwatch = ctx.client("cloudwatch")
    end = ctx.now.replace(minute=0, second=0, microsecond=0)
    queries = [(i, *metric) for i in ids for metric in METRICS]
    for batch in batched(queries, 500, strict=False):  # The API limit per call.
        names = {f"m{n}": (query[0], query[1]) for n, query in enumerate(batch)}
        pages = cloudwatch.get_paginator("get_metric_data").paginate(
            StartTime=end - LOOKBACK,
            EndTime=end,
            MetricDataQueries=[
                {
                    "Id": f"m{n}",
                    "MetricStat": {
                        "Metric": {
                            "Namespace": "AWS/EC2",
                            "MetricName": metric,
                            "Dimensions": [{"Name": "InstanceId", "Value": instance}],
                        },
                        "Period": 3600,
                        "Stat": stat,
                    },
                }
                for n, (instance, _, metric, stat) in enumerate(batch)
            ],
        )
        for page in pages:
            for result in page["MetricDataResults"]:
                instance, short = names[result["Id"]]
                usage[instance][short].extend(result["Values"])
    return usage


def check(ctx: Context) -> list[Finding]:
    instances = _instances(ctx)
    if not instances:
        return []
    usage = _usage(ctx, [i["InstanceId"] for i in instances])
    findings = []

    for instance in instances:
        name, size = instance["InstanceId"], instance["InstanceType"]
        platform = instance.get("PlatformDetails", "")
        data = usage[name]
        if min(len(values) for values in data.values()) < HOURS * MIN_COVERAGE:
            continue

        cpu, network = p95(data["cpu"]), p95(data["in"]) + p95(data["out"])
        price = ctx.prices.instance(ctx.region, size, platform)
        evidence = {
            "instance_type": size,
            "p95_hourly_peak_cpu_percent": f"{cpu:.1f}",
            "p95_hourly_network_mb": f"{network / 1e6:.1f}",
            "days": str(LOOKBACK.days),
        }

        if cpu < IDLE_CPU and network < IDLE_NETWORK_BYTES:
            findings.append(
                Finding(
                    check="ec2",
                    kind="idle-instance",
                    region=ctx.region,
                    resource=name,
                    action="Confirm with the owner, then stop it. Terminate it later.",
                    confidence=Confidence.HIGH,
                    monthly_saving=price,
                    evidence=evidence,
                )
            )
            continue

        target = smaller(size)
        if cpu >= OVERSIZED_CPU or target is None:
            continue
        # No price for the smaller size usually means that this family does not offer it.
        target_price = ctx.prices.instance(ctx.region, target, platform)
        if price is None or target_price is None:
            continue
        findings.append(
            Finding(
                check="ec2",
                kind="oversized-instance",
                region=ctx.region,
                resource=name,
                action=f"Check memory use, then resize to {target}.",
                # EC2 does not report memory, and half the size has half the memory.
                confidence=Confidence.LOW,
                monthly_saving=price - target_price,
                evidence=evidence,
            )
        )
    return findings
