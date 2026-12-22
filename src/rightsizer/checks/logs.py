"""Log groups that keep everything forever."""

from __future__ import annotations

from rightsizer.model import Confidence, Context, Finding

# Below this size the finding is not worth anyone's time.
MIN_BYTES = 1_000_000_000


def check(ctx: Context) -> list[Finding]:
    pages = ctx.client("logs").get_paginator("describe_log_groups").paginate()
    return [
        Finding(
            check="logs",
            kind="no-log-retention",
            region=ctx.region,
            resource=group["logGroupName"],
            action="Agree how long these logs are needed, then set a retention period.",
            confidence=Confidence.HIGH,
            # Depends on the retention the owner picks, so there is no honest number to give.
            monthly_saving=None,
            evidence={"stored_gb": f"{group['storedBytes'] / 1e9:.1f}"},
        )
        for page in pages
        for group in page["logGroups"]
        if "retentionInDays" not in group and group.get("storedBytes", 0) >= MIN_BYTES
    ]
