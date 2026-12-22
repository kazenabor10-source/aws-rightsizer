"""Test doubles for the parts of AWS that moto does not model well."""

import json
from datetime import UTC, datetime
from decimal import Decimal
from functools import partial

import boto3

from rightsizer.checks.compute import HOURS
from rightsizer.model import Context

NOW = datetime(2026, 3, 2, 6, 20, tzinfo=UTC)
REGION = "ca-central-1"


class Prices:
    """Round numbers, so that expected savings are easy to check by hand."""

    instances = {"m7i.2xlarge": Decimal(300), "m7i.xlarge": Decimal(150), "t3.large": Decimal(60)}

    def instance(self, region, instance_type, platform):
        return self.instances.get(instance_type) if platform == "Linux/UNIX" else None

    def volume(self, region, volume_type, size_gb, iops=0, throughput=0):
        if volume_type == "gp2":
            return Decimal("0.10") * size_gb
        extra = Decimal("0.005") * max(0, iops - 3000) + Decimal("0.04") * max(0, throughput - 125)
        return Decimal("0.08") * size_gb + extra

    def idle_address(self, region):
        return Decimal("3.65")


class Pages:
    def __init__(self, respond):
        self.respond = respond

    def get_paginator(self, _operation):
        return self

    def paginate(self, **arguments):
        return [self.respond(arguments)]


def instance(name="i-1", size="m7i.2xlarge", platform="Linux/UNIX", tags=()):
    return {
        "InstanceId": name,
        "InstanceType": size,
        "PlatformDetails": platform,
        "Tags": [{"Key": k, "Value": v} for k, v in tags],
    }


def compute_context(instances, cpu, network=1e9, hours=HOURS):
    """`cpu` is one value for every hour, or a list of hourly values."""

    def metrics(arguments):
        results = []
        for query in arguments["MetricDataQueries"]:
            is_cpu = query["MetricStat"]["Metric"]["MetricName"] == "CPUUtilization"
            value = cpu if is_cpu else network / 2
            values = value if isinstance(value, list) else [value] * hours
            results.append({"Id": query["Id"], "Values": values})
        return {"MetricDataResults": results}

    clients = {
        "ec2": Pages(lambda _: {"Reservations": [{"Instances": instances}]}),
        "cloudwatch": Pages(metrics),
    }
    return Context(REGION, NOW, Prices(), clients.__getitem__)


def aws_context(now=NOW):
    return Context(REGION, now, Prices(), partial(boto3.client, region_name=REGION))


def price_product(usagetype, unit, *usd):
    """The shape that GetProducts returns: a JSON string per product."""
    dimensions = {
        str(i): {"unit": unit, "pricePerUnit": {"USD": price}} for i, price in enumerate(usd)
    }
    return json.dumps(
        {
            "product": {"attributes": {"usagetype": usagetype}},
            "terms": {"OnDemand": {"term": {"priceDimensions": dimensions}}},
        }
    )
