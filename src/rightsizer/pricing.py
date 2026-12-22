"""List prices from the AWS Price List API.

Every lookup must match exactly one price in the expected unit. Anything else returns None, so a
change in AWS's catalogue shows up as "unknown" and not as a wrong saving.
"""

from __future__ import annotations

import json
import logging
from decimal import Decimal
from functools import lru_cache
from typing import Any

log = logging.getLogger(__name__)

HOURS_PER_MONTH = 730
_OPERATING_SYSTEM = {"Linux/UNIX": "Linux", "Windows": "Windows"}


# AWS writes this unit differently from one service to another.
_SAME_UNIT = {"hours": "hrs"}


def _unit(name: str) -> str:
    return _SAME_UNIT.get(name.lower(), name.lower())


def _usd(product: dict[str, Any], unit: str) -> list[Decimal]:
    return [
        Decimal(dimension["pricePerUnit"]["USD"])
        for term in product["terms"].get("OnDemand", {}).values()
        for dimension in term["priceDimensions"].values()
        if _unit(dimension["unit"]) == _unit(unit) and "USD" in dimension["pricePerUnit"]
    ]


class AwsPriceBook:
    def __init__(self, client: Any) -> None:
        self._client = client
        # Cached per instance of this class, so prices refresh with every scan.
        self._lookup = lru_cache(maxsize=None)(self._fetch)

    def _fetch(
        self, service: str, unit: str, usage_suffix: str, filters: tuple[tuple[str, str], ...]
    ) -> Decimal | None:
        pages = self._client.get_paginator("get_products").paginate(
            ServiceCode=service,
            Filters=[{"Type": "TERM_MATCH", "Field": k, "Value": v} for k, v in filters],
        )
        products = [json.loads(p) for page in pages for p in page["PriceList"]]
        found = {
            price
            for p in products
            # An exact ending, so "VolumeUsage.gp3" does not match the multi-AZ variant.
            if p["product"]["attributes"].get("usagetype", "").endswith(usage_suffix)
            for price in _usd(p, unit)
            if price > 0
        }
        if len(found) != 1:
            log.warning("expected one price, got %d for %s %s", len(found), service, filters)
            return None
        return found.pop()

    def instance(self, region: str, instance_type: str, platform: str) -> Decimal | None:
        system = _OPERATING_SYSTEM.get(platform)
        if system is None:
            return None
        hourly = self._lookup(
            "AmazonEC2",
            "Hrs",
            f"BoxUsage:{instance_type}",
            (
                ("instanceType", instance_type),
                ("regionCode", region),
                ("operatingSystem", system),
                ("tenancy", "Shared"),
                ("preInstalledSw", "NA"),
                ("licenseModel", "No License required"),
                ("capacitystatus", "Used"),
            ),
        )
        return None if hourly is None else hourly * HOURS_PER_MONTH

    def volume(
        self, region: str, volume_type: str, size_gb: int, iops: int = 0, throughput: int = 0
    ) -> Decimal | None:
        if volume_type not in ("gp2", "gp3"):
            return None
        where = (("regionCode", region), ("volumeApiName", volume_type))
        storage = self._lookup(
            "AmazonEC2",
            "GB-Mo",
            f"VolumeUsage.{volume_type}",
            (("productFamily", "Storage"), *where),
        )
        if storage is None:
            return None
        total = storage * size_gb
        if volume_type == "gp2":
            return total

        # gp3 includes 3000 IOPS and 125 MiB/s. Only the excess is billed.
        if iops > 3000:
            each = self._lookup(
                "AmazonEC2",
                "IOPS-Mo",
                "VolumeP-IOPS.gp3",
                (("productFamily", "System Operation"), *where),
            )
            if each is None:
                return None
            total += each * (iops - 3000)
        if throughput > 125:
            per_gib = self._lookup(
                "AmazonEC2",
                "GiBps-mo",
                "VolumeP-Throughput.gp3",
                (("productFamily", "Provisioned Throughput"), *where),
            )
            if per_gib is None:
                return None
            total += per_gib * (throughput - 125) / 1024
        return total

    def idle_address(self, region: str) -> Decimal | None:
        hourly = self._lookup(
            "AmazonVPC", "Hrs", "PublicIPv4:IdleAddress", (("regionCode", region),)
        )
        return None if hourly is None else hourly * HOURS_PER_MONTH
