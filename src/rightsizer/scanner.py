"""Scheduled Lambda: run every check in every region and store the results."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from functools import partial
from typing import Any

import boto3
from botocore.config import Config

from rightsizer.checks import CHECKS
from rightsizer.model import Context, Finding, PriceBook
from rightsizer.pricing import AwsPriceBook
from rightsizer.store import Store

log = logging.getLogger("rightsizer")
log.setLevel(logging.INFO)

RETRY = Config(retries={"mode": "adaptive", "max_attempts": 8})


def scan(
    regions: list[str],
    store: Store,
    prices: PriceBook,
    client: Callable[..., Any],
    now: datetime,
) -> tuple[list[Finding], list[str]]:
    """Return new findings and the checks that failed. One failure never stops the others."""
    new: list[Finding] = []
    failed: list[str] = []
    for region in regions:
        context = Context(region, now, prices, partial(client, region_name=region))
        for name, check in CHECKS.items():
            try:
                new += store.reconcile(name, region, check(context), now)
            except Exception:
                log.exception("check %s failed in %s", name, region)
                failed.append(f"{name}/{region}")
    return new, failed


def digest(new: list[Finding]) -> str:
    known = sorted(
        (f for f in new if f.monthly_saving is not None),
        key=lambda f: f.monthly_saving or Decimal(0),
        reverse=True,
    )
    total = sum((f.monthly_saving or Decimal(0) for f in known), Decimal(0))
    lines = [f"{len(new)} new findings, worth up to ${total:,.2f} a month at list price.", ""]
    for f in known[:20]:
        lines.append(f"${f.monthly_saving:,.2f}  {f.kind}  {f.resource} ({f.region})")
        lines.append(f"    {f.action}")
    unlisted = len(new) - len(known[:20])
    if unlisted:
        lines += ["", f"{unlisted} more, some without a known price, are in the API."]
    return "\n".join(lines)


def _metric(failed: int) -> str:
    """CloudWatch turns this log line into a metric, with no API call."""
    return json.dumps(
        {
            "_aws": {
                "Timestamp": int(datetime.now(UTC).timestamp() * 1000),
                "CloudWatchMetrics": [
                    {
                        "Namespace": "Rightsizer",
                        "Dimensions": [[]],
                        "Metrics": [{"Name": "FailedChecks", "Unit": "Count"}],
                    }
                ],
            },
            "FailedChecks": failed,
        }
    )


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    regions = os.environ["REGIONS"].split(",")
    client = partial(boto3.client, config=RETRY)
    store = Store(boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"]))
    # The Price List API runs in only a few regions, but answers for all of them.
    prices = AwsPriceBook(client("pricing", region_name="us-east-1"))

    new, failed = scan(regions, store, prices, client, datetime.now(UTC))
    print(_metric(len(failed)))
    if new:
        boto3.client("sns").publish(
            TopicArn=os.environ["TOPIC_ARN"],
            Subject=f"AWS savings: {len(new)} new findings",
            Message=digest(new),
        )
    return {"new": len(new), "failed": failed}
