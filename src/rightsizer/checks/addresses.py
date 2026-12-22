"""Elastic IP addresses that nothing uses."""

from __future__ import annotations

from rightsizer.model import Confidence, Context, Finding


def check(ctx: Context) -> list[Finding]:
    return [
        Finding(
            check="eip",
            kind="idle-address",
            region=ctx.region,
            resource=address["AllocationId"],
            action="Check for DNS records and allow lists that name this address, then release it.",
            confidence=Confidence.HIGH,
            monthly_saving=ctx.prices.idle_address(ctx.region),
            evidence={"public_ip": address["PublicIp"]},
        )
        for address in ctx.client("ec2").describe_addresses()["Addresses"]
        if "AssociationId" not in address
    ]
