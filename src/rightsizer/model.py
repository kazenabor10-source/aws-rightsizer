"""Shared types."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Protocol


class Confidence(StrEnum):
    HIGH = "high"
    # Something we cannot see, such as memory use, could make the advice wrong.
    LOW = "low"


class Status(StrEnum):
    OPEN = "open"
    DISMISSED = "dismissed"
    RESOLVED = "resolved"


@dataclass(frozen=True)
class Finding:
    check: str
    kind: str
    region: str
    resource: str
    action: str
    confidence: Confidence
    # None means the price is unknown. It is never replaced with a guess.
    monthly_saving: Decimal | None
    evidence: dict[str, str] = field(default_factory=dict)

    @property
    def id(self) -> str:
        """Stable across scans, so a repeat updates the same record."""
        key = "|".join((self.check, self.kind, self.region, self.resource))
        return hashlib.sha256(key.encode()).hexdigest()[:20]


class PriceBook(Protocol):
    """Monthly on-demand list prices in USD. None when the price cannot be determined."""

    def instance(self, region: str, instance_type: str, platform: str) -> Decimal | None: ...
    def volume(
        self, region: str, volume_type: str, size_gb: int, iops: int = 0, throughput: int = 0
    ) -> Decimal | None: ...
    def idle_address(self, region: str) -> Decimal | None: ...


@dataclass(frozen=True)
class Context:
    """What a check needs. `client` returns a boto3 client for a service in this region."""

    region: str
    now: datetime
    prices: PriceBook
    client: Any
