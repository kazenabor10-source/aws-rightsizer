"""Unattached volumes, and gp2 volumes that would be cheaper as gp3."""

from __future__ import annotations

from datetime import timedelta

from rightsizer.model import Confidence, Context, Finding

MIN_AGE = timedelta(days=14)


def gp3_equivalent(size_gb: int) -> tuple[int, int]:
    """IOPS and MiB/s a gp3 volume needs in order to be no slower than this gp2 volume."""
    iops = max(3000, min(16_000, 3 * size_gb))
    throughput = 125 if size_gb <= 170 else 250
    return iops, throughput


def check(ctx: Context) -> list[Finding]:
    findings = []
    for page in ctx.client("ec2").get_paginator("describe_volumes").paginate():
        for volume in page["Volumes"]:
            kind, size = volume["VolumeType"], volume["Size"]
            now = ctx.prices.volume(
                ctx.region,
                kind,
                size,
                volume.get("Iops") or 0,
                volume.get("Throughput") or 0,
            )
            evidence = {"volume_type": kind, "size_gb": str(size)}

            if volume["State"] == "available":
                age = ctx.now - volume["CreateTime"]
                if age < MIN_AGE:
                    continue
                findings.append(
                    Finding(
                        check="ebs",
                        kind="unattached-volume",
                        region=ctx.region,
                        resource=volume["VolumeId"],
                        action="Take a snapshot, then delete the volume.",
                        confidence=Confidence.HIGH,
                        monthly_saving=now,
                        evidence=evidence | {"age_days": str(age.days)},
                    )
                )
            elif kind == "gp2":
                iops, throughput = gp3_equivalent(size)
                after = ctx.prices.volume(ctx.region, "gp3", size, iops, throughput)
                saving = None if now is None or after is None else now - after
                # Matching a large gp2 volume's speed can cost more than it saves.
                if saving is not None and saving <= 0:
                    continue
                findings.append(
                    Finding(
                        check="ebs",
                        kind="gp2-volume",
                        region=ctx.region,
                        resource=volume["VolumeId"],
                        action=f"Change to gp3 with {iops} IOPS and {throughput} MiB/s. "
                        "It works while the volume is in use.",
                        confidence=Confidence.HIGH,
                        monthly_saving=saving,
                        evidence=evidence,
                    )
                )
    return findings
