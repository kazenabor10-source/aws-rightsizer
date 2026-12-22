"""HTTP API over the stored findings. Callers sign requests with IAM."""

from __future__ import annotations

import json
import os
from decimal import Decimal
from functools import lru_cache
from typing import Any

import boto3

from rightsizer.model import Status
from rightsizer.store import Store


@lru_cache(maxsize=1)
def _store() -> Store:
    return Store(boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"]))


def _reply(code: int, body: Any) -> dict[str, Any]:
    return {
        "statusCode": code,
        "headers": {"content-type": "application/json"},
        # Decimals become strings so that no client reads money as a float by accident.
        "body": json.dumps(body, default=str),
    }


def _list(store: Store, wanted: str) -> dict[str, Any]:
    try:
        status = Status(wanted)
    except ValueError:
        return _reply(400, {"error": f"status must be one of {', '.join(Status)}"})
    items = store.by_status(status)
    # Unknown savings go last.
    items.sort(key=lambda i: (i["monthly_saving"] is None, -(i["monthly_saving"] or 0)))
    known = [i["monthly_saving"] for i in items if i["monthly_saving"] is not None]
    return _reply(
        200,
        {
            "count": len(items),
            "monthly_saving": sum(known, Decimal(0)),
            "without_price": len(items) - len(known),
            "findings": items,
        },
    )


def _change(store: Store, finding_id: str, raw: str) -> dict[str, Any]:
    allowed = (Status.OPEN, Status.DISMISSED)
    try:
        status = Status(json.loads(raw)["status"])
    except (ValueError, KeyError, TypeError):
        status = Status.RESOLVED
    # Only a scan may resolve a finding, because only a scan can see that it is fixed.
    if status not in allowed:
        return _reply(400, {"error": 'body must be {"status": "open"} or {"status": "dismissed"}'})
    item = store.set_status(finding_id, status)
    return _reply(200, item) if item else _reply(404, {"error": "no active finding with that id"})


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    match event["routeKey"]:
        case "GET /findings":
            query = event.get("queryStringParameters") or {}
            return _list(_store(), query.get("status", Status.OPEN))
        case "PATCH /findings/{id}":
            return _change(_store(), event["pathParameters"]["id"], event.get("body") or "")
    return _reply(404, {"error": "not found"})
