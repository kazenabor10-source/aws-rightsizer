"""Findings in DynamoDB, and the rules for how their status changes."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError

from rightsizer.model import Finding, Status

KEEP_RESOLVED = timedelta(days=90)
INDEX = "by-status"


def _money(value: Decimal | None) -> Decimal | None:
    return None if value is None else value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class Store:
    def __init__(self, table: Any) -> None:
        self._table = table

    def get(self, finding_id: str) -> dict[str, Any] | None:
        item: dict[str, Any] | None = self._table.get_item(Key={"id": finding_id}).get("Item")
        return item

    def by_status(self, status: Status) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        arguments: dict[str, Any] = {
            "IndexName": INDEX,
            "KeyConditionExpression": Key("status").eq(status),
        }
        while True:
            page = self._table.query(**arguments)
            items += page["Items"]
            if "LastEvaluatedKey" not in page:
                return items
            arguments["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def reconcile(
        self, check: str, region: str, findings: Iterable[Finding], now: datetime
    ) -> list[Finding]:
        """Save one check's results for one region. Returns the findings that are new.

        Call this only when the check finished. A failed check says nothing about its old
        findings, and resolving them would report savings nobody made.
        """
        findings = list(findings)
        new = []
        for finding in findings:
            known = self.get(finding.id)
            active = known is not None and known["status"] != Status.RESOLVED
            # A dismissed finding stays dismissed for as long as the resource looks the same.
            status = known["status"] if known and active else Status.OPEN
            first_seen = known["first_seen"] if known and active else now.isoformat()
            self._table.put_item(
                Item={
                    "id": finding.id,
                    "status": str(status),
                    "check": finding.check,
                    "kind": finding.kind,
                    "region": finding.region,
                    "resource": finding.resource,
                    "action": finding.action,
                    "confidence": str(finding.confidence),
                    "monthly_saving": _money(finding.monthly_saving),
                    "evidence": finding.evidence,
                    "first_seen": first_seen,
                    "last_seen": now.isoformat(),
                }
            )
            if not active:
                new.append(finding)

        current = {f.id for f in findings}
        for status in (Status.OPEN, Status.DISMISSED):
            for item in self.by_status(status):
                if (item["check"], item["region"]) == (check, region) and item["id"] not in current:
                    self._resolve(item["id"], now)
        return new

    def _resolve(self, finding_id: str, now: datetime) -> None:
        self._table.update_item(
            Key={"id": finding_id},
            UpdateExpression="SET #s = :s, resolved_at = :t, expires_at = :e",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":s": str(Status.RESOLVED),
                ":t": now.isoformat(),
                ":e": int((now + KEEP_RESOLVED).timestamp()),
            },
        )

    def set_status(self, finding_id: str, status: Status) -> dict[str, Any] | None:
        """Dismiss or reopen. Returns None if the finding is unknown or already resolved."""
        try:
            updated: dict[str, Any] = self._table.update_item(
                Key={"id": finding_id},
                UpdateExpression="SET #s = :s",
                ConditionExpression=Attr("id").exists() & Attr("status").ne(str(Status.RESOLVED)),
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={":s": str(status)},
                ReturnValues="ALL_NEW",
            )["Attributes"]
            return updated
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return None
            raise
