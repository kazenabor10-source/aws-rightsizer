import json
from decimal import Decimal

import pytest

from rightsizer import api
from rightsizer.model import Confidence, Finding, Status
from tests.fakes import NOW, REGION


def finding(name, saving):
    return Finding("ebs", "kind", REGION, name, "Do it.", Confidence.HIGH, saving)


@pytest.fixture
def call(store, monkeypatch):
    monkeypatch.setattr(api, "_store", lambda: store)
    findings = [
        finding("small", Decimal("0.10")),
        finding("unknown", None),
        finding("big", Decimal("0.20")),
    ]
    store.reconcile("ebs", REGION, findings, NOW)

    def request(route, **event):
        response = api.handler({"routeKey": route, **event}, None)
        return response["statusCode"], json.loads(response["body"])

    return request


def test_list_is_sorted_and_adds_up_exactly(call):
    code, body = call("GET /findings")
    assert code == 200
    assert [f["resource"] for f in body["findings"]] == ["big", "small", "unknown"]
    # As floats this sum would be 0.30000000000000004.
    assert (body["monthly_saving"], body["without_price"]) == ("0.30", 1)


def test_unknown_status_is_a_bad_request(call):
    assert call("GET /findings", queryStringParameters={"status": "nope"})[0] == 400


def patch(call, finding_id, body):
    return call("PATCH /findings/{id}", pathParameters={"id": finding_id}, body=body)


def test_dismiss_moves_a_finding_to_another_list(call):
    target = finding("big", None).id
    assert patch(call, target, '{"status": "dismissed"}')[0] == 200
    assert call("GET /findings")[1]["count"] == 2
    listed = call("GET /findings", queryStringParameters={"status": "dismissed"})[1]
    assert [f["id"] for f in listed["findings"]] == [target]


@pytest.mark.parametrize("body", ['{"status": "resolved"}', "{}", "[]", "not json", ""])
def test_bad_changes_are_refused(call, body):
    assert patch(call, finding("big", None).id, body)[0] == 400


def test_unknown_finding(call):
    assert patch(call, "nope", json.dumps({"status": Status.DISMISSED}))[0] == 404
